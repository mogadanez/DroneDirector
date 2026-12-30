"""Long-running jobs: analysis + proxies, export. Shared by the CLI and the page."""
import functools
import glob
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import analyze, disk, export, ffbin, flight, telemetry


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
                if not isinstance(e, disk.DiskGone):       # not a bug: nothing to report
                    traceback.print_exc(file=sys.stderr)
                    telemetry.capture(e)
            finally:
                self.running, self.finished = False, time.time()
        if background:
            threading.Thread(target=body, daemon=True).start()
        else:
            body()
        return self


class Guard:
    """Runs the steps of a job over a disk that may drop out: a step that failed because of it waits
    for the disk and is done again; when the disk stays away the steps that are left give up."""

    def __init__(self, job, project, *folders):
        self.job, self.folders = job, [project.folder, *folders]
        self.gone = threading.Event()
        self._lock, self._said = threading.Lock(), 0.0

    def back(self):
        """Wait for the disk; False when it stays away."""
        if self.gone.is_set():
            return False
        lost = disk.missing(self.folders)
        with self._lock:                        # said once, not by every piece that waits
            say = lost and time.time() - self._said > disk.WAIT
            if say:
                self._said = time.time()
        if say:
            self.job.say(f"  the disk is not reachable: {lost}. Waiting for it…")
        if disk.wait_for(self.folders):
            return True
        self.gone.set()
        return False

    def run(self, fn, *args):
        for last in (False, False, True):
            if self.gone.is_set():
                raise disk.DiskGone
            try:
                return fn(*args)
            except Exception as e:  # noqa: BLE001
                if disk.missing(self.folders):
                    if not self.back():
                        raise disk.DiskGone from e
                elif last or not disk.is_io_error(e):
                    raise
                if last:
                    raise

    def lost(self, what):
        """The error that ends the job: what = how far it got and how to go on."""
        return disk.DiskGone(f"the disk is not reachable ({disk.missing(self.folders) or self.folders[0]}). {what}")


def needs_disk(fn):
    """A job that stumbles over a missing disk outside its guarded steps ends with a clear message."""
    @functools.wraps(fn)
    def run(job, project, *args, **kw):
        try:
            return fn(job, project, *args, **kw)
        except OSError as e:
            if disk.missing([project.folder]):
                project.stale = True
                raise disk.DiskGone(f"the disk is not reachable ({project.folder}). Reconnect it and "
                                    "try again") from e
            raise
    return run


def recompute(project, guard):
    """Bring the plan up to date after a job; False when the disk is away (the page does it later)."""
    for _ in range(3):
        try:
            project.compute()
            return True
        except OSError:
            if not guard.back():
                break
    project.stale = True
    return False


@needs_disk
def scan(job, project, proxies=True, force=False):
    """Motion analysis of new clips, their raw flight data and player proxies, then recompute the plan."""
    clips = project.clips()
    for c in clips:                   # caches of an older analysis version
        for f in project.cache_file(c).parent.glob(f"{glob.escape(c.stem)}.*npz"):
            if f != project.cache_file(c):
                f.unlink()
    todo = [c for c in clips if force or not analyze.usable(project.cache_file(c))]
    ptodo = [c for c in clips if proxies and not project.proxy_file(c).exists()]
    ftodo = [c for c in clips if not flight.kept(c, project.flight_file(c))]
    job.total, job.unit = len(ftodo) + len(todo) + len(ptodo), "clips"
    job.say(f"motion analysis: {len(clips)} clips, {len(todo)} {'to re-analyze' if force else 'new'}; "
            f"flight data: {len(ftodo)}; player proxies: {len(ptodo)}")

    def one_analysis(c):
        sec = analyze.analyze(c, project.cache_file(c), force=force)
        return f"  analyzed {project.key(c)}: {sec:.0f} s"

    def one_flight(c):
        info = flight.keep(c, project.flight_file(c))
        return f"  flight data {project.key(c)}: {flight.describe(info)}"

    def one_proxy(c):
        t0 = time.time()
        export.make_proxy(c, project.proxy_file(c), project.ws / "luts")
        return f"  proxy {project.key(c)}: {time.time() - t0:.0f} s"

    guard, bad = Guard(job, project), []
    with ThreadPoolExecutor(4) as ex:
        futs = {ex.submit(guard.run, one_flight, c): (c, "flight data") for c in ftodo}    # quick: first
        futs.update({ex.submit(guard.run, one_analysis, c): (c, "analysis") for c in todo})
        futs.update({ex.submit(guard.run, one_proxy, c): (c, "player proxy") for c in ptodo})
        for f in as_completed(futs):
            c, what = futs[f]
            key = project.key(c)
            try:
                job.say(f.result())
            except disk.DiskGone:
                continue
            except Exception as e:  # noqa: BLE001
                bad.append(f"{key}: {what} ({e})")
                job.say(f"  ERROR {key}, {what}: {e}")
                if what == "player proxy":
                    project.proxy_errors[key] = str(e)
            else:
                if what == "player proxy":
                    project.proxy_errors.pop(key, None)
            job.done += 1
    if guard.gone.is_set() or not recompute(project, guard):
        project.stale = True
        raise guard.lost(f"{job.done:.0f} of {job.total} steps are done; reconnect it and press "
                         "Rescan folder to go on")
    if bad:
        job.error = some(bad)
    s = project.plan["summary"]
    job.say(f"cutting: {s['pieces']} pieces, {s['seconds']:.0f} s of video, {s['markers']} markers")


def some(items, n=3):
    return "; ".join(items[:n]) + (f"; and {len(items) - n} more" if len(items) > n else "")


@needs_disk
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
    rows = project.exported_rows()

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
    guard = Guard(job, project, out)
    t0, bad, ready = time.time(), [], 0

    def save_rows():
        """segments.csv after each piece; rows that could not be written are kept for later."""
        try:
            export.write_csv(csv_path, rows)
            project.new_rows = {}
        except OSError as e:
            job.say(f"  segments.csv is not written yet: {e}")
    with ThreadPoolExecutor(int(ex["jobs"])) as pool:
        futs = {pool.submit(guard.run, export.export_one, src, seg, name, out, project.ws / "luts",
                            encs[tcodec[src]], ex["crf"], ex["bitrate"], codec): (name, seg)
                for src, seg, name in tasks}
        for f in as_completed(futs):
            name, seg = futs[f]
            try:
                row, note = f.result()
            except disk.DiskGone:
                continue
            except Exception as e:  # noqa: BLE001
                bad.append(f"{name}: {e}")
                job.say(f"  ERROR {name}: {e}")
                continue
            ready += 1
            rows[row["file"]] = project.new_rows[row["file"]] = row
            save_rows()
            if note:
                job.say(f"  note {name}: {note}")
            job.done += seg["dur"]
            el = time.time() - t0
            eta = el / job.done * (left - job.done) if job.done else 0
            job.say(f"  done {name} ({seg['dur']:.0f} s, {seg['motion']}, {row['bitrate']})  "
                    f"[{job.done:.0f}/{left:.0f} s, elapsed {fmt(el)}, left ≈ {fmt(eta)}]")
    if guard.gone.is_set():
        project.stale = True
        raise guard.lost(f"{ready} of {len(tasks)} pieces are exported; reconnect it and press Export to go on")
    up_to_date = recompute(project, guard)
    if up_to_date and project.new_rows:
        save_rows()
    if bad:
        job.error = f"{len(bad)} of {len(tasks)} pieces: {some(bad)}"
    job.say(f"Done: {ready} pieces in {out}"
            + ("" if up_to_date else ". The disk is not reachable now: the page catches up when it is back"))
