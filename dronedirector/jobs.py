"""Long-running jobs: analysis + proxies, export. Shared by the CLI and the page."""
import glob
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import analyze, export, ffbin, telemetry


def fmt(sec):
    m, s = divmod(int(sec), 60)
    return f"{m}:{s:02d}"


class Job:
    def __init__(self, kind, echo=False):
        self.kind, self.echo = kind, echo
        self.running, self.error = True, None
        self.done, self.total, self.unit = 0.0, 0.0, ""
        self.status, self.log = "", []
        self.started, self.finished = time.time(), None
        self._lock = threading.Lock()

    def say(self, msg, status=True):
        with self._lock:
            self.log.append(msg)
            del self.log[:-300]
            if status:
                self.status = msg
        if self.echo:
            print(msg, flush=True)

    def state(self):
        with self._lock:
            return dict(kind=self.kind, running=self.running, error=self.error, done=self.done,
                        total=self.total, unit=self.unit, status=self.status, log=self.log[-80:],
                        elapsed=round((self.finished or time.time()) - self.started, 1))

    def run(self, fn, *args, background=True):
        def body():
            try:
                fn(self, *args)
            except Exception as e:  # noqa: BLE001
                self.error = str(e)
                self.say(f"ERROR: {e}")
                traceback.print_exc(file=sys.stderr)
                telemetry.capture(e)
            finally:
                self.running, self.finished = False, time.time()
        if background:
            threading.Thread(target=body, daemon=True).start()
        else:
            body()
        return self


def scan(job, project, proxies=True, force=False):
    """Motion analysis of new clips and player proxies, then recompute the plan."""
    clips = project.clips()
    for c in clips:                   # caches of an older analysis version
        for f in project.cache_file(c).parent.glob(f"{glob.escape(c.stem)}.*npz"):
            if f != project.cache_file(c):
                f.unlink()
    todo = [c for c in clips if force or not project.cache_file(c).exists()]
    ptodo = [c for c in clips if proxies and not project.proxy_file(c).exists()]
    job.total, job.unit = len(todo) + len(ptodo), "clips"
    job.say(f"motion analysis: {len(clips)} clips, {len(todo)} {'to re-analyze' if force else 'new'}; "
            f"player proxies: {len(ptodo)}")

    def one_analysis(c):
        sec = analyze.analyze(c, project.cache_file(c), force=force)
        return f"  analyzed {project.key(c)}: {sec:.0f} s"

    def one_proxy(c):
        t0 = time.time()
        export.make_proxy(c, project.proxy_file(c), project.ws / "luts")
        return f"  proxy {project.key(c)}: {time.time() - t0:.0f} s"

    with ThreadPoolExecutor(4) as ex:
        futs = [ex.submit(one_analysis, c) for c in todo] + [ex.submit(one_proxy, c) for c in ptodo]
        for f in as_completed(futs):
            job.done += 1
            try:
                job.say(f.result())
            except Exception as e:  # noqa: BLE001
                job.say(f"  ERROR: {e}")
    plan = project.compute()
    s = plan["summary"]
    job.say(f"cutting: {s['pieces']} pieces, {s['seconds']:.0f} s of video, {s['markers']} markers")


def export_all(job, project, force=False):
    """Export every enabled piece of the plan (ones already done with the same bounds are skipped)."""
    plan = project.compute()
    ex = dict(plan["export"])
    out = project.out
    tasks = []
    for c in plan["clips"]:
        src = project.folder / c["file"]
        for s in c["segments"]:
            if s["enabled"]:
                tasks.append((src, s, s["name"]))
    out.mkdir(parents=True, exist_ok=True)
    for f in out.glob("*.tmp.mp4"):            # left by a stopped export
        f.unlink()
    csv_path = out / "segments.csv"
    rows = export.read_csv(csv_path)

    # pieces of these clips that are no longer in the plan (thresholds/edits changed): delete
    wanted = {name for _, _, name in tasks}
    stale = []
    for c in plan["clips"]:
        stale += [f for f in out.glob(f"{glob.escape(c['base'])}_[0-9][0-9].mp4") if f.stem not in wanted]
    for f in stale:
        f.unlink()
        (out / "_preview" / f"{f.stem}.jpg").unlink(missing_ok=True)
        rows.pop(f.name, None)
    if stale:
        export.write_csv(csv_path, rows)
        job.say(f"  removed stale pieces: {', '.join(f.name for f in stale)}")

    codec = ex["codec"]

    def same(name, seg):
        return export.row_matches(rows.get(f"{name}.mp4"), seg, codec, out) \
            and not export.starts_late(out / f"{name}.mp4")

    if not force:
        done = [same(t[2], t[1]) for t in tasks]
        skipped = [t for t, d in zip(tasks, done) if d]
        tasks = [t for t, d in zip(tasks, done) if not d]
        if skipped:
            job.say(f"  already done, skipping: {len(skipped)}")
    left = sum(t[1]["dur"] for t in tasks)
    # codec actually written per source ("source" follows each clip) and the encoder for it
    src_v = {src: export.source_video(src) for src in {t[0] for t in tasks}}
    tcodec = {src: export.target(codec, v)[0] for src, v in src_v.items()}
    encs = {c: export.choose_encoder(ex["encoder"], c) for c in set(tcodec.values())}
    hw = all(e == "vt" for e in encs.values())
    speed = 1.3 if hw else 10    # minutes of work per minute of video
    kinds = sorted({f"{export.CODECS[tcodec[s]].split()[0]} {export.target(codec, v)[1]}-bit "
                    f"{export.color_label(v)}" for s, v in src_v.items()})
    what = (", ".join(kinds) + ", colour as in the source, "
            + (f"hardware, bitrate {ex['bitrate']}" if hw else f"CRF {ex['crf']}"))
    job.total, job.unit = round(left, 1), "s of video"
    job.say(f"exporting to {out}: {len(tasks)} pieces, {left:.0f} s of video, {what} "
            f"(≈ {fmt(left * speed)})  [{ffbin.FFMPEG}]")
    lock = threading.Lock()
    t0, errors = time.time(), 0
    with ThreadPoolExecutor(int(ex["jobs"])) as pool:
        futs = {pool.submit(export.export_one, src, seg, name, out, project.ws / "luts",
                            encs[tcodec[src]], ex["crf"], ex["bitrate"], codec): (name, seg)
                for src, seg, name in tasks}
        for f in as_completed(futs):
            name, seg = futs[f]
            try:
                row = f.result()
            except Exception as e:  # noqa: BLE001
                errors += 1
                job.say(f"  ERROR {name}: {e}")
                continue
            with lock:
                rows[row["file"]] = row
                export.write_csv(csv_path, rows)
            job.done += seg["dur"]
            el = time.time() - t0
            eta = el / job.done * (left - job.done) if job.done else 0
            job.say(f"  done {name} ({seg['dur']:.0f} s, {seg['motion']}, {row['bitrate']})  "
                    f"[{job.done:.0f}/{left:.0f} s, elapsed {fmt(el)}, left ≈ {fmt(eta)}]")
    project.compute()
    job.say(f"Done: {len(tasks) - errors} pieces in {out}" + (f", errors: {errors}" if errors else ""))
    if errors:
        job.error = f"errors: {errors}"
