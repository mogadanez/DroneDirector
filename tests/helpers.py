"""Projects made of small files with random bytes: moving them does not need real video."""
import os
import random

from dronedirector import library
from dronedirector.project import Project

ALLOW = lambda t: dict(allow=[dict(type="jerk", start=float(t), end=t + 1.0)], pinned=[], excluded=[], preset=None)


def put(path, size, seed, mtime=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(random.Random(seed).randbytes(size))
    if mtime:
        os.utime(path, (mtime, mtime))
    return path


def make(folder, clips=("A.MP4", "B.MP4"), size=50_000):
    """A project folder with clips, analysis, player copies and exported pieces."""
    for i, c in enumerate(clips):
        put(folder / c, size + i, c)
        stem = c.rsplit(".", 1)[0]
        put(folder / f".dronedirector/cache/{stem}.v0.npz", 300, stem + "c")
        put(folder / f".dronedirector/proxy/{stem}.mp4", 2000, stem + "p")
        put(folder / f"cuts/{stem}_01.mp4", 9000, stem + "e")
        put(folder / f"cuts/_preview/{stem}_01.jpg", 200, stem + "j")
    (folder / "cuts/segments.csv").write_text("file,start,end\n" + "".join(
        f"{c.rsplit('.', 1)[0]}_01.mp4,0,9\n" for c in clips))
    return folder


def opened(folder):
    """Open a folder the way the page does: (project, its entry in the list)."""
    e = library.match(folder)
    if e and library.plan_id(folder):
        library.restore(e["id"], folder)
    pr = Project(folder)
    pr.compute()
    e = library.register(pr, e)
    library.keep_heavy(pr.folder, pr.out, e["id"])
    return pr, e


def tree(root, skip=()):
    """{path: bytes} of every file, without what a transfer adds."""
    return {f.relative_to(root).as_posix(): f.read_bytes() for f in root.rglob("*")
            if f.is_file() and f.name != "cold.json" and f.relative_to(root).as_posix() not in skip}


def allowed(folder):
    """Start of the marker allowed in clip A, as the plan in a folder says."""
    pr = Project(folder)
    e = pr.edits.get("A")
    return e["allow"][0]["start"] if e and e["allow"] else None
