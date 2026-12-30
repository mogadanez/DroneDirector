"""Cold storage: a big, slow or often disconnected disk (NAS, USB drive) for projects that are done.

  out    project folder -> <cold storage>/<name>; then the copy on this computer is deleted
  back   <cold storage>/<name> -> project folder; the copy in cold storage stays

Both ways are the same copying job with two sides, src and dst:

1. compare   Files are compared with each other and with base.json, the state of the last transfer. Only
             what is missing or changed is copied. Changed on one side: that one wins; on both: the newer
             one. A losing clip, or any other file that is not made by DroneDirector, is never written over:
             it goes to .dronedirector/versions/<time>/ in the target. On the way out every file in cold
             storage is read again, also one that did not change: the original is about to be deleted.
             The plan and its change log are one thing and are compared by versions.py.
2. copy      Into <name>.ddpart, SHA-256 on the way; then the copy is read back from the disk, and only
             when the sum is the same it gets its real name. So a file with its real name is complete.
             transfer.jsonl has a line per finished file: after a stop, a crash or a lost disk the job goes
             on from there, inside a big file too.
3. finish    The plan last, then the list of files with sums on both sides (base.json here, cold.json there).
             Coming back, the sums also show files that went bad in cold storage.
4. clean     Only out, only when every file is safe: files are deleted here that are the same (size and
             time) as when they were checked. Anything else stays and is named in the result.

A path is not a proof: src and dst may be one folder under two names, or have another project in them
by now. Both are checked before anything is written and again before anything is deleted (apart, one_place).

Deleted files: a piece or another generated file deleted on one side is deleted on the other. Footage is
never deleted on the other side.

base.json has only what was the same on both sides: a file or a plan that is newer in one place is not in
it, or is there as it was before, so the next transfer sees which side changed.

<support>/projects/<id>/transfer.json    {way, src, dst, phase: copy | clean, started, files (clean): {path: [size,
                                         mtime]} as they were here when they were found safe}
<support>/projects/<id>/transfer.jsonl   {file, src: [size, mtime], dst: [size, mtime], sha, new}  or  {part, src}
<support>/projects/<id>/base.json        {edited, time, files: {path: [size, mtime, sha]}}
<cold project>/.dronedirector/cold.json  the same, for other computers
"""
import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
import threading
import time
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import disk, export, library, telemetry, versions
from .disk import Expected
from .jobs import Job, some
from .project import PLAN_NAME

PART = ".ddpart"
CHUNK = 4 << 20
WORKERS = 3
SPARE = 1 << 30                 # bytes left free on the target disk
JUNK = {".DS_Store", "Thumbs.db", ".localized"}
HISTORY = ".dronedirector/history.json"
SUMS = ".dronedirector/cold.json"
VERSIONS = ".dronedirector/versions/"
FULL = {errno.ENOSPC, errno.EDQUOT}
NOT_ALLOWED = {errno.EACCES, errno.EPERM, errno.EROFS}


class Stopped(Expected):
    pass


class Changed(OSError):
    """The source was written while it was being copied."""


class Damaged(OSError):
    """The copy, read back, is not the same as the source."""


# --- files -------------------------------------------------------------------------
def listing(root):
    """({path: (size, mtime)}, links): every file of a project but system junk and unfinished ones. Disks
    spell letters like é in two ways (one character or two): the paths here always use one."""
    root, files, links = Path(root), {}, []

    def failed(e):
        raise e
    for d, dirs, names in os.walk(root, onerror=failed):
        for n in [x for x in dirs if (Path(d) / x).is_symlink()]:
            dirs.remove(n)
            links.append((Path(d) / n).relative_to(root).as_posix())
        for n in names:
            f = Path(d) / n
            rel = unicodedata.normalize("NFC", f.relative_to(root).as_posix())
            if f.is_symlink():
                links.append(rel)
            elif not (n in JUNK or n.startswith("._") or n.endswith((PART, ".tmp")) or ".tmp." in n or rel == SUMS):
                st = f.stat()
                files[rel] = (st.st_size, st.st_mtime)
    return files, links


def same(a, b):
    """Size and time of two files, or of one file at two moments (disks round the time differently)."""
    return bool(a and b) and a[0] == b[0] and abs(a[1] - b[1]) < 2.1


def look(f):
    try:
        st = os.stat(f)
        return st.st_size, st.st_mtime
    except (FileNotFoundError, NotADirectoryError):
        return None


def made_by_us(rel, cuts, pieces=()):
    """Files that can be made again from the footage and the plan. Other files in the export folder, such as
    graded renders, are the user's. pieces: file names in segments.csv."""
    top, _, rest = rel.partition("/")
    if top == ".dronedirector":
        return not rel.startswith((VERSIONS, ".dronedirector/flight/"))
    return top == cuts and (rest in pieces or bool(re.fullmatch(r"segments\.csv|_preview/[^/]+\.jpg", rest)))


def one_place(a, b):
    """Whether two paths lead to the same folder: spelled in another way, a link, or one share that is
    connected twice (then only a file written to one of them shows it)."""
    try:
        if os.path.samefile(a, b):
            return True
    except FileNotFoundError:
        return False
    probe = f".dronedirector-{uuid.uuid4().hex}.tmp"
    try:
        (Path(b) / probe).write_bytes(b"")
        return (Path(a) / probe).exists()
    finally:
        (Path(b) / probe).unlink(missing_ok=True)


def _uncached(f):
    if hasattr(fcntl, "F_NOCACHE"):
        fcntl.fcntl(f, fcntl.F_NOCACHE, 1)      # read what is on the disk, not in this computer's memory


def _to_disk(f):
    f.flush()
    try:
        fcntl.fcntl(f, fcntl.F_FULLFSYNC)
    except (AttributeError, OSError):
        os.fsync(f.fileno())


# --- what is known about a project's transfers ---------------------------------------
def _read(path):
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def base(pid):
    """The state both copies had after the last transfer, or None."""
    b = _read(library.kept(pid) / "base.json")
    return b if b and "files" in b and "edited" in b else None


def pending(pid):
    """A transfer that was started and not finished, or None."""
    t = _read(library.kept(pid) / "transfer.json")
    return dict(way=t["way"], phase=t["phase"], src=t["src"], dst=t["dst"]) if t else None


def target(e, way, name=None):
    """(from, to) of a transfer; raises when there is nowhere to go."""
    if way == "out":
        root = library.cold_root()
        if not root:
            raise Expected("cold storage is off: turn it on in the settings")
        if not e["folder"]:
            raise Expected(f"{library.name(e)} is in cold storage already")
        if not disk.reachable(root, 5):
            raise disk.DiskGone(f"cold storage is not reachable: {root}")
        src = Path(e["folder"])
        if library.in_cold(src):
            raise Expected(f"{library.name(e)} is in the cold storage folder already")
        if library.inside(root, src):
            raise Expected("cold storage is inside this project")
        if src == Path.home() or src.parent == src or os.path.ismount(src):
            raise Expected(f"{src} is a whole disk or your home folder: it is not moved")
        if name is None and e["cold"] and library._in(e["cold"], root) and _free_for(Path(e["cold"]), e, src):
            return src, Path(e["cold"])
        name = (name or library.name(e)).strip()
        if not name or name.startswith(".") or "/" in name:
            raise Expected("this name cannot be a folder name")
        for n in [name] + [f"{name} {i}" for i in range(2, 100)]:
            if _free_for(root / n, e, src):
                return src, root / n
        raise Expected(f"no free name in {root}")
    if not e["cold"]:
        raise Expected(f"{library.name(e)} is not in cold storage")
    src = Path(e["cold"])
    dst = Path(name).expanduser() if name else Path(e["folder"] or e["home"] or _default_home(e))
    if not dst.is_absolute() or library.inside(dst, src) or library.inside(src, dst):
        raise Expected(f"the project cannot go to {dst}")
    if not disk.reachable(dst.parent, 5):
        raise disk.DiskGone(f"no such folder, or its disk is not reachable: {dst.parent}")
    if not _free_for(dst, e, src):
        raise Expected(f"{dst} already has something else in it. Choose another folder")
    return src, dst


def _default_home(e):
    known = [Path(p["home"] or p["folder"]).parent for p in library.load()["projects"] if p["home"] or p["folder"]]
    parent = next((p for p in known if p.is_dir()), Path.home() / "Movies")
    return parent / Path(e["cold"]).name


def _free_for(dst, e, src):
    """Whether a folder is not there, is empty, is this project, or is a copy of it that was begun by hand."""
    if not dst.exists():
        return True
    if not dst.is_dir():
        return False
    pid = library.plan_id(dst)
    if pid:
        return pid == e["id"]
    if (dst / PLAN_NAME).exists():
        return False
    have, want = listing(dst)[0], listing(src)[0]
    return not have or any(have[f][0] == want[f][0] for f in set(have) & set(want))


def _pieces(folder, cuts):
    """Names of the exported pieces, as segments.csv lists them."""
    try:
        return set(export.read_csv(folder / cuts / "segments.csv")) if cuts else set()
    except (ValueError, KeyError):
        return set()


def check(e, way, name=None):
    """What a transfer would do, for the question on the page."""
    src, dst = target(e, way, name)
    if not disk.reachable(src, 5):
        raise disk.DiskGone(f"the disk is not reachable: {src}")
    files, links = listing(src)
    have = listing(dst)[0] if dst.exists() else {}
    todo = sum(s for f, (s, _) in files.items() if not (f in have and have[f][0] == s))
    cuts = _cuts(src)
    from .project import is_clip
    other = [f for f in files if f.split("/")[0] not in (".dronedirector", cuts)
             and f != PLAN_NAME and not is_clip(Path(f)) and not f.lower().endswith((".srt", ".lrf"))]
    free = shutil.disk_usage(dst if dst.exists() else dst.parent).free
    return dict(id=e["id"], way=way, src=str(src), dst=str(dst), files=len(files), bytes=sum(s for s, _ in files.values()),
                todo=todo, free=free, enough=todo + SPARE <= free, links=links[:20], other=sorted(other)[:20],
                others=len(other))


def _cuts(folder):
    out = ((library.read_plan(folder) or {}).get("export") or {}).get("out") or "cuts"
    return None if Path(out).is_absolute() or out.startswith("~") else Path(out).parts[0]


# --- the job --------------------------------------------------------------------------
class Transfer(Job):
    def __init__(self, pid, way, src, dst, echo=False):
        super().__init__("cold", echo)
        self.pid, self.way, self.src, self.dst = pid, way, Path(src), Path(dst)
        self.name = library.name(library.entry(pid))
        self.unit = "bytes"
        self.stopping = threading.Event()
        self.dir = library.kept(pid)
        self.phase, self.records, self.parts, self.left, self.bad_there = "copy", {}, {}, [], []
        self.aside, self.clashes, self.base, self.pieces = [], {}, {}, set()
        self._mine = threading.local()      # bytes the current file added to the progress
        self.first = 0.0                    # done when this run started: not a part of its speed
        self._t = time.time()

    # --- journal ---------------------------------------------------------------------
    def begin(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        t = _read(self.dir / "transfer.json")
        if t and (t["way"], t["src"], t["dst"]) == (self.way, str(self.src), str(self.dst)):
            self.phase = t["phase"]
            try:
                lines = (self.dir / "transfer.jsonl").read_text(encoding="utf-8").splitlines()
            except OSError:
                lines = []
            for ln in lines:
                try:
                    r = json.loads(ln)
                except ValueError:              # the last line of a crash
                    continue
                if "part" in r:
                    self.parts[r["part"]] = r["src"]
                elif "file" in r:
                    self.records[r["file"]] = r
        else:
            (self.dir / "transfer.jsonl").unlink(missing_ok=True)
            self.set_phase("copy")

    def set_phase(self, phase, **more):
        self.phase = phase
        disk.replace_text(self.dir / "transfer.json", json.dumps(dict(
            way=self.way, src=str(self.src), dst=str(self.dst), phase=phase, started=self.started, **more)))

    def note(self, **r):
        with self._lock:
            with open(self.dir / "transfer.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    def end(self):
        for n in ("transfer.json", "transfer.jsonl"):
            (self.dir / n).unlink(missing_ok=True)

    # --- progress ----------------------------------------------------------------------
    def add(self, n):
        self._mine.n = getattr(self._mine, "n", 0) + n
        with self._lock:
            self.done += n
        if self.stopping.is_set():
            raise Stopped("Stopped. Press Resume to go on from here")

    def state(self):
        s = super().state()
        el = (self.finished or time.time()) - self._t
        speed = (self.done - self.first) / el if el > 1 else 0
        return dict(s, log=s["log"][-20:], id=self.pid, name=self.name, way=self.way, phase=self.phase, left=self.left,
                    speed=round(speed), eta=round((self.total - self.done) / speed) if speed > 0 and self.running else None)

    # --- one file ----------------------------------------------------------------------
    def sums(self, f):
        h = hashlib.sha256()
        with open(f, "rb", buffering=0) as fh:
            _uncached(fh)
            while b := fh.read(CHUNK):
                h.update(b)
                self.add(len(b))
        return h.hexdigest()

    def ready(self, rel):
        """The folder for a file on the target. Its project folder is made once, at the start: if it is
        gone later, so is the disk, and nothing may be written to the empty mount point."""
        if not self.dst.is_dir():
            raise OSError(errno.ENOENT, "the target folder is gone")
        d = self.dst / rel
        link = next((x for x in list(d.parents)[:len(Path(rel).parts) - 1] if x.is_symlink()), None)
        if link:                                        # what is behind it is not a part of the project
            raise Expected(f"{link} is a link to another folder: nothing is written there. "
                           "Rename or remove it and press Resume")
        d.parent.mkdir(parents=True, exist_ok=True)
        return d

    def copy(self, rel, at):
        """Copy one file, read it back, give it its name; its SHA-256. at: its size and time."""
        s, d = self.src / rel, self.ready(rel)
        part, have = d.with_name(d.name + PART), 0
        if self.parts.get(rel) and same(self.parts[rel], at) and part.exists():
            have = max(0, part.stat().st_size // CHUNK - 1) * CHUNK     # the last chunk may be torn
        else:
            self.parts[rel] = list(at)
            self.note(part=rel, src=list(at))
        h, n = hashlib.sha256(), 0
        with open(s, "rb", buffering=0) as fi, open(part, "r+b" if have else "wb", buffering=0) as fo:
            _uncached(fi)
            while n < have and (b := fi.read(min(CHUNK, have - n))):
                h.update(b)
                n += len(b)
                self.add(len(b))
            fo.truncate(have)
            fo.seek(have)
            while b := fi.read(CHUNK):
                h.update(b)
                _write_all(fo, b)
                n += len(b)
                self.add(len(b))
            _to_disk(fo)
        if n != at[0] or not same(look(s), at):
            raise Changed(f"{rel} changed while it was being copied")
        os.utime(part, (at[1], at[1]))
        if self.sums(part) != h.hexdigest():
            part.unlink()
            self.parts.pop(rel, None)
            raise Damaged(f"{rel}: the copy is not the same as the original")
        part.replace(d)
        stored = self.stored.get(rel)
        if stored and same(stored, at) and stored[2] != h.hexdigest():
            self.bad_there.append(rel)
        return h.hexdigest()

    def set_aside(self, side, rel):
        """Keep the losing one of two different files with the same name, on the target side."""
        if made_by_us(rel, self.cuts, self.pieces):
            return
        to = VERSIONS + self.when + "/" + rel
        if side == "dst":
            if not look(self.dst / rel):                # done in an earlier try
                return
            f = self.ready(to)
            (self.dst / rel).replace(f)
        else:
            d = self.ready(to)
            tmp = d.with_name(d.name + PART)
            with open(self.src / rel, "rb") as fi, open(tmp, "wb") as fo:
                shutil.copyfileobj(fi, fo, CHUNK)
                _to_disk(fo)
            if _plain_sum(tmp) != _plain_sum(self.src / rel):
                raise Damaged(f"{rel}: the copy is not the same as the original")
            tmp.replace(d)
        with self._lock:
            if rel not in self.aside:
                self.aside.append(rel)
        self.say(f"  {rel} is different on both sides: the other one is kept in {to}")

    def one(self, rel, what, s, d):
        """Bring one file up to date on the target; its record {file, src, dst, sha, new, won, same}: new = it
        was not there before, won = which side's file is on the target now, same = it was so already."""
        new, was = d is None, self.base.get(rel)
        if what == "compare":                           # the same size, and maybe the same time
            a, b = self.sums(self.src / rel), self.sums(self.dst / rel)
            if a == b:
                return dict(file=rel, src=s, dst=d, sha=a, new=False, won="src", same=True)
            what = "both"
            with self._lock:
                self.total += 2 * s[0]
                if was and same(s, d) and was[2] in (a, b):     # the same time: one of them went bad
                    what = "copy" if a == was[2] else "theirs"
                    self.bad_there += [rel] if what == "copy" and self.way == "out" else []
        if what == "both":
            what = "theirs" if s[1] < d[1] and not same(s, d) else "copy"
        if what == "theirs":
            self.set_aside("src", rel)
        elif rel in self.clashes:
            self.set_aside("dst", self.clashes[rel])
        elif d:
            self.set_aside("dst", rel)
        sha = self.sums(self.dst / rel) if what == "theirs" else self.copy(rel, s)
        return dict(file=rel, src=s, dst=look(self.dst / rel), sha=sha, new=new,
                    won="dst" if what == "theirs" else "src")

    def guarded(self, rel, what, s, d):
        """one(), again after a lost disk or a damaged copy."""
        for attempt in range(3):
            with self._lock:                            # a second try counts from the start of the file
                self.done -= getattr(self._mine, "n", 0) if attempt else 0
            self._mine.n = 0
            try:
                if self.stopping.is_set():
                    raise Stopped("Stopped. Press Resume to go on from here")
                r = self.one(rel, what, s, d)
                self.note(**r)
                return r
            except (Changed, Damaged) as e:
                self.say(f"  {e}. Trying again", status=False)
                if attempt == 2:
                    raise
                s = look(self.src / rel) or s
            except OSError as e:
                if e.errno in FULL:
                    self.stopping.set()
                    raise Expected(f"the target disk is full: {self.dst}. Free some space and press Resume") from e
                if e.errno in NOT_ALLOWED or attempt == 2:
                    raise
                self.wait(e)
                d = look(self.dst / rel)
                if d and what in ("copy", "both") and same(d, s):       # it had been renamed already
                    what = "compare"

    def wait(self, why):
        """After an error of the disk: wait until both sides are there again."""
        folders = [self.src, self.dst]
        gone = disk.missing(folders)
        if gone:
            self.say(f"The disk is not reachable: {gone}. Waiting for it…")
        for _ in range(disk.WAIT // 2):
            if self.stopping.is_set():
                raise Stopped("Stopped. Press Resume to go on from here")
            if not disk.missing(folders):
                time.sleep(1)
                return
            time.sleep(2)
        raise disk.DiskGone(f"the disk is not reachable: {disk.missing(folders) or gone}. "
                            "Reconnect it and press Resume") from why

    # --- all of it ----------------------------------------------------------------------
    def plan_work(self):
        """[(path, what, src, dst)]: what = copy | compare | both | theirs; and what is the same already."""
        src, self.links = listing(self.src)
        dst = listing(self.dst)[0]
        b = self.base = (base(self.pid) or {}).get("files") or {}
        self.src_files, work = src, []
        self.pieces = _pieces(self.src, self.cuts) | _pieces(self.dst, self.cuts)
        ours_made = lambda rel: made_by_us(rel, self.cuts, self.pieces)
        # A.MP4 there, a.mp4 here: two files, but one name for most disks
        fold = {f.casefold(): f for f in dst}
        self.clashes = {f: fold[f.casefold()] for f in src
                        if f not in dst and f.casefold() in fold and look(self.dst / f)}
        whole = library.plan_id(self.src) == self.pid        # half a project says nothing about deleted files
        used = library.plan_id(self.dst) == self.pid
        for rel in sorted(set(src) | set(dst), key=lambda r: (not r.startswith(".dronedirector"), r)):
            if rel in (PLAN_NAME, HISTORY):
                continue
            s, d, was, r = src.get(rel), dst.get(rel), b.get(rel), self.records.get(rel)
            if s and d and r and same(r["src"], s) and same(r["dst"], d):
                continue                                    # done before the stop
            self.records.pop(rel, None)
            if s and not d:
                if self.way == "back" and used and was and same(was, s) and ours_made(rel):
                    continue                                # deleted here since: it does not come back
                work.append((rel, "copy", s, d))
            elif d and not s:
                if rel in self.clashes.values():
                    pass
                elif was and same(was, d) and whole and ours_made(rel):
                    self.gone.append(rel)
                elif was and same(was, d):
                    self.records[rel] = dict(file=rel, src=None, dst=d, sha=was[2], new=False, won="src")
            else:
                ours, its = same(s, was), same(d, was)
                if ours and its and self.way == "out":
                    work.append((rel, "compare", s, d))     # it seems so, but the original will be deleted
                elif ours and its:
                    self.records[rel] = dict(file=rel, src=s, dst=d, sha=was[2], new=False, won="src")
                elif s[0] == d[0]:
                    work.append((rel, "compare", s, d))
                else:
                    work.append((rel, "copy" if its else "theirs" if ours else "both", s, d))
        return work

    def start(self):
        """The body of the job."""
        self.when = time.strftime("%Y-%m-%d %H.%M.%S")
        while any((f / VERSIONS / self.when).exists() for f in (self.src, self.dst)):
            self.when += "+"
        self.gone, self.links = [], []
        self.stored = (_read(self.src / SUMS) or {}).get("files") or {} if self.way == "back" else {}
        t = pending(self.pid)
        if t and t["phase"] == "clean":
            self.begin()
            return self.clean()
        root = library.cold_root() if self.way == "out" else self.dst.parent
        for f in (self.src, root):
            if not f or not disk.reachable(f, 5):
                raise disk.DiskGone(f"the disk is not reachable: {f}. Reconnect it and press Resume")
        self.apart()
        self.begin()
        self.cuts = _cuts(self.src)
        self.dst.mkdir(exist_ok=True)
        self.ready(HISTORY)
        self.say(f"Comparing {self.name}…")
        work = self.plan_work()
        cost = lambda what, s, d: d[0] if what == "theirs" else 2 * (s or d)[0]
        before = sum(2 * r["src"][0] for r in self.records.values() if r.get("src") and r.get("new"))
        self.total = before + sum(cost(w, s, d) for _, w, s, d in work)
        self.done = self.first = float(before)
        need = 0
        for rel, w, s, d in work:
            if w in ("copy", "both"):
                part = look((self.dst / rel).with_name(Path(rel).name + PART))
                need += s[0] - (part[0] if part else 0)
            elif w == "theirs" and not made_by_us(rel, self.cuts, self.pieces):
                need += s[0]                            # goes to the versions
        free = shutil.disk_usage(self.dst).free
        if need + SPARE > free:
            raise Expected(f"not enough space on {self.dst}: {gb(need)} are needed, {gb(max(0, free - SPARE))} can be used")
        self._t = time.time()
        again = sum(w == "compare" for _, w, _, _ in work)
        self.say(f"Copying {len(work) - again} of {len(self.src_files)} files"
                 + (f", comparing {again} that are there already" if again else ""))
        self.run_all(work)
        self.finish()

    def apart(self):
        """Stop when the two sides are not two copies of this project."""
        if one_place(self.src, self.dst):
            raise Expected(f"{self.src} and {self.dst} are the same folder: there is nothing to move, nothing is changed")
        for f in (self.src, self.dst):
            pid = library.plan_id(f)
            if pid != self.pid and (pid or f == self.src and self.way == "out" and self.phase == "copy"):
                raise Expected(f"{f} has another project in it now, nothing is changed. Look at the list of projects again")

    def run_all(self, work):
        bad, stop = [], None
        with ThreadPoolExecutor(WORKERS) as ex:
            futs = {ex.submit(self.guarded, *w): w[0] for w in work}
            for f in as_completed(futs):
                try:
                    r = f.result()
                    self.records[r["file"]] = r
                    self.say(f"  {r['file']}" + (": the same" if r.get("same") else ""), status=False)
                except Expected as e:
                    if stop is None or isinstance(stop, Stopped) and not isinstance(e, Stopped):
                        stop = e                        # the reason, not the files that stopped with it
                    self.stopping.set()
                except Exception as e:  # noqa: BLE001
                    bad.append(f"{futs[f]}: {e.strerror or e if isinstance(e, OSError) else e}")
                    self.say(f"  ERROR {bad[-1]}", status=False)
        if stop:
            raise stop
        if bad:
            raise Expected(f"{len(bad)} files are not copied, nothing is deleted: {some(bad)}. Press Resume to try again")

    def finish(self):
        """The plan, the lists with sums, and the project's new place."""
        old = base(self.pid) or {}
        seen = {rel: look(self.src / rel) for rel in (PLAN_NAME, HISTORY)}
        a, b = library.version(self.src), library.version(self.dst)
        new, other = versions.newest(a, b, old.get("edited"))
        mine = versions.read(self.dir / PLAN_NAME, self.dir / "history.json")   # changes made offline
        new, other2 = versions.newest(new, mine, library.media(self.pid).get("edited"))
        other = other2 or other
        gone = disk.missing([self.src, self.dst])
        if gone or (a is None and PLAN_NAME in self.src_files):         # not "no plan": it cannot be read now
            raise disk.DiskGone(f"the disk is not reachable: {gone or self.src}. Reconnect it and press Resume")
        if not new:
            raise Expected(f"there is no plan in {self.src}: this is not a whole project")
        for rel in self.gone:
            (self.dst / rel).unlink(missing_ok=True)
        self.merge_rows()
        versions.write(new, self.dst / PLAN_NAME, self.dst / HISTORY, other, self.pid)
        got = library.version(self.dst)
        if not got or got["state"] != new["state"]:
            raise Expected("the plan could not be written. Press Resume to try again")
        if self.way == "out":
            for rel in seen:
                if look(self.dst / rel):
                    self.records[rel] = dict(file=rel, src=seen[rel], dst=look(self.dst / rel),
                                             sha=_plain_sum(self.dst / rel), new=False, won="src")
        files = {rel: v for rel, v in (old.get("files") or {}).items()
                 if self.way == "back" and (self.records.get(rel) or {}).get("won") == "dst"}
        files.update({r["file"]: [*r["dst"], r["sha"]] for r in self.records.values()
                      if r["dst"] and (self.way == "out" or r["won"] == "src")})
        sums = dict(edited=(a or new)["edited"] if self.way == "back" else new["edited"], time=time.time(),
                    id=self.pid, files=files)
        text = json.dumps(sums, ensure_ascii=False)
        cold = self.dst if self.way == "out" else self.src
        try:
            disk.replace_text(cold / SUMS, text)
        except OSError:
            if self.way == "out":
                raise                               # back: cold storage may be read-only
        disk.replace_text(self.dir / "base.json", text)
        size = sum(r["dst"][0] for r in self.records.values() if r["dst"])
        if self.way == "out":
            self.keep_here()
            library.change(self.pid, folder=None, home=str(self.src), cold=str(self.dst), bytes=size,
                           cold_edited=new["edited"])
            # from here on the project is in cold storage
            self.set_phase("clean", files={r["file"]: r["src"] for r in self.records.values() if r["src"]})
            self.clean()
        else:
            library.change(self.pid, folder=str(self.dst), cold=str(self.src), bytes=size,
                           cold_edited=(a or new)["edited"])
            library.restore(self.pid, self.dst)
            self.end()
            self.say(f"{self.name} is on this computer again: {self.dst}" + self.notes())

    def notes(self):
        """What the user should know about a transfer that went well."""
        s = ""
        if self.bad_there:
            s += (f". Not as it was when it went to cold storage, that disk may be failing: "
                  f"{some(self.bad_there)}")
        if self.aside:
            s += (f". Different on both sides, so both are kept (the other one in {VERSIONS}): "
                  f"{some(self.aside)}")
        return s

    def keep_here(self):
        """What stays on this computer to look at the project without cold storage."""
        try:
            v = library.version(self.dst)
            versions.write(v, self.dir / PLAN_NAME, self.dir / "history.json", folder_id=self.pid)
            m = library.media(self.pid)
            m.update(edited=v["edited"], clips={c["file"]: self.records[c["file"]]["dst"][0]
                                                for c in v["plan"].get("clips") or [] if c["file"] in self.records})
            disk.replace_text(self.dir / "media.json", json.dumps(m, ensure_ascii=False, indent=1))
            out = self.src / (self.cuts or "cuts")
            if (out / "segments.csv").exists():
                shutil.copyfile(out / "segments.csv", self.dir / "segments.csv")
            library.keep_heavy(self.src, out, self.pid)
        except OSError as e:                        # only a convenience: not a reason to stop
            self.say(f"  the copy for offline work is not complete: {e}", status=False)

    def merge_rows(self):
        """segments.csv of both sides: each piece keeps the row of the side its file is from."""
        if not self.cuts:
            return
        rel = f"{self.cuts}/segments.csv"
        a, b = export.read_csv(self.src / rel), export.read_csv(self.dst / rel)
        if not a or not b or a == b:
            return
        rows = {}
        for name in set(a) | set(b):
            r = self.records.get(f"{self.cuts}/{name}")
            if not r or not r["dst"]:
                continue
            rows[name] = (a.get(name) or b.get(name)) if r["won"] == "src" else (b.get(name) or a.get(name))
        was = (self.records.get(rel) or {}).get("src")
        self.ready(rel)
        export.write_csv(self.dst / rel, rows)
        self.records[rel] = dict(file=rel, src=was, dst=look(self.dst / rel), sha=_plain_sum(self.dst / rel),
                                 new=False, won="src" if rows == a else "dst")

    def clean(self):
        """Delete the copy on this computer: only files that are safe in cold storage and did not change."""
        b = base(self.pid)
        if not b or not disk.reachable(self.dst, 5):
            raise disk.DiskGone(f"the disk is not reachable: {self.dst}. Reconnect it and press Resume")
        if self.src.is_dir():
            self.apart()
        if library.plan_id(self.dst) != self.pid:
            raise disk.DiskGone(f"the copy in {self.dst} cannot be read: nothing is deleted. Press Resume to try again")
        self.total = self.total or 1
        self.say(f"Deleting the copy in {self.src}…")
        if self.src.is_dir():
            there = listing(self.dst)[0]
            seen = (_read(self.dir / "transfer.json") or {}).get("files") or {}
            # the plan first: a folder without it is not taken for the project if this is interrupted
            for rel in sorted(listing(self.src)[0], key=lambda r: r != PLAN_NAME):
                f, safe = self.src / rel, b["files"].get(rel)
                if safe and same(there.get(rel), safe) and same(look(f), seen.get(rel)):
                    if rel == PLAN_NAME:
                        plan = f.read_bytes()
                    try:
                        f.unlink()
                    except PermissionError:         # locked in Finder: it stays and is named below
                        continue
                    if rel == PLAN_NAME and library.plan_id(self.dst) != self.pid:
                        f.write_bytes(plan)         # it went away there too, or that disk did
                        os.utime(f, (seen[rel][1],) * 2)
                        raise disk.DiskGone(f"the copy in {self.dst} cannot be read any more: nothing else is deleted")
            (self.src / SUMS).unlink(missing_ok=True)       # of an earlier copy: the new one is at the other side
            _remove_empty(self.src)
            for d, dirs, names in os.walk(self.src):        # whatever is still there is named
                names += [n for n in dirs if (Path(d) / n).is_symlink()]
                self.left += sorted((Path(d) / n).relative_to(self.src).as_posix() for n in names if n not in JUNK)
        self.done = self.total
        self.end()
        s = f"{self.name} is in cold storage: {self.dst}" + self.notes()
        if self.left:
            s += f". Left in {self.src}, changed or not a part of the copy: {some(self.left)}"
        self.say(s)

    def run(self, background=True):
        def body(job):
            ok = 0
            try:
                self.start()
                ok = 1
            except OSError as e:
                gone = disk.missing([self.src if self.phase == "copy" else self.dst, self.dst.parent])
                if not gone:
                    raise
                raise disk.DiskGone(f"the disk is not reachable: {gone}. Reconnect it and press Resume") from e
            finally:
                telemetry.event(f"cold_{self.way}", ok=ok, files=len(self.records), gb=round(self.done / 2e9, 1),
                                seconds=round(time.time() - self.started))
        return super().run(body, background=background)


def _write_all(f, b):
    m = memoryview(b)
    while m:
        m = m[f.write(m):]


def _plain_sum(f):
    h = hashlib.sha256()
    with open(f, "rb", buffering=0) as fh:
        _uncached(fh)
        while b := fh.read(CHUNK):
            h.update(b)
    return h.hexdigest()


def _remove_empty(root):
    """Remove folders with nothing but system junk in them."""
    for d, _, _ in sorted(os.walk(root), reverse=True):
        names = set(os.listdir(d))
        if names <= JUNK or all(n in JUNK or n.startswith("._") for n in names):
            for n in names:
                os.unlink(Path(d) / n)
            try:
                os.rmdir(d)
            except OSError:
                pass


def gb(n):
    return f"{n / 1e9:.1f} GB" if n >= 1e8 else f"{n / 1e6:.0f} MB"


def give_up(pid):
    """Forget an unfinished transfer: the copies it made are deleted, the project stays where it was."""
    p = pending(pid)
    if not p:
        return
    if p["phase"] == "clean":
        raise Expected("everything is copied already: press Resume to finish")
    if not disk.reachable(Path(p["dst"]).parent, 5):
        raise disk.DiskGone(f"the disk is not reachable: {p['dst']}")
    t = Transfer(pid, p["way"], p["src"], p["dst"])
    t.begin()
    if t.dst.is_dir() and not (t.src.is_dir() and one_place(t.src, t.dst)):
        for r in t.records.values():        # only copies whose original is still as it was
            if r["new"] and same(look(t.dst / r["file"]), r["dst"]) and same(look(t.src / r["file"]), r["src"]):
                (t.dst / r["file"]).unlink()
        for rel in t.parts:
            f = t.dst / rel
            f.with_name(f.name + PART).unlink(missing_ok=True)
        _remove_empty(t.dst)
    t.end()
