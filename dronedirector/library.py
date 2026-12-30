"""Projects: the footage folders DroneDirector knows, and where each of them is now.

A project is a folder with clips; its plan, analysis and exported pieces stay in it (project.py), so it
can be moved or copied as one thing. Known by folder_id in the plan, not by its path. Kept here:

<support>/projects.json       cold: {on, path}; keep_player; projects: [{
                                id, opened, clips, bytes,
                                folder   where the project is on this computer (null: in cold storage only)
                                home     where it was before it went to cold storage
                                cold     its folder in cold storage, or null
                                disk, cold_disk   the disks of the two, {kind, name, mount} (volumes.py), as
                                         they were when last seen: said about a disk that is not connected
                                cold_edited   "edited" of the plan there, when last looked at}]
<support>/projects/<id>/      copy for work without the footage: dronedirector.json, history.json,
                              segments.csv, cache/, proxy/, _preview/ (hard links on the same disk);
                              media.json: edited (of the folder's plan when it was last the same as this
                              copy), clips {file: size}
                              base.json, transfer.json, transfer.jsonl: see cold.py

projects.json is made from recent.json (0.1.10 and older) the first time; recent.json is left as it is.
"""
import copy
import json
import os
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import disk, versions, volumes
from .project import PLAN_NAME, Project, empty_edits, is_clip
from .recent import count_clips, support_dir

HEAVY = ("cache", "proxy", "_preview")      # what is copied file by file
FIND_DEPTH = 4                              # how deep Find media looks into the chosen folder
FIND_TIME = 60                              # s
NEW = dict(version=1, cold=dict(on=False, path=None), keep_player=True, projects=[])

_lock = threading.RLock()
_keeping = threading.Lock()


# --- the list ---------------------------------------------------------------------
def _file():
    return support_dir() / "projects.json"


def _save(d):
    disk.replace_text(_file(), json.dumps(d, ensure_ascii=False, indent=1))


def load():
    with _lock:
        try:
            d = json.loads(_file().read_text(encoding="utf-8"))
            return {**copy.deepcopy(NEW), **d}
        except FileNotFoundError:
            pass
        except (ValueError, TypeError):             # never written over: it may be repaired by hand
            _file().replace(_file().with_name(f"projects.broken-{int(time.time())}.json"))
        d = _from_recent()
        _save(d)
        return d


def _new(folder=None, pid=None, **kw):
    e = dict(id=pid or str(uuid.uuid4()), folder=folder, home=None, cold=None, opened=0, clips=None, bytes=None)
    return {**e, **kw}


def name(e):
    return Path(e["cold"] or e["folder"]).name


def _from_recent():
    """The list of recent folders of 0.1.10 and older, as projects."""
    d = copy.deepcopy(NEW)
    try:
        items = [(str(it["folder"]), it.get("opened", 0)) for it in
                 json.loads((support_dir() / "recent.json").read_text())]
    except (OSError, ValueError, KeyError, TypeError):
        return d
    end = time.time() + disk.PROBE
    for folder, opened in items:
        ok, pid = disk.ask(("id", folder), lambda f=folder: plan_id(f), end - time.time())
        if not any(e["id"] == pid for e in d["projects"] if ok and pid):
            d["projects"].append(_new(folder, pid if ok else None, opened=opened))
    return d


def change(pid, **kw):
    """Change fields of one project; the entry, or None when it is not in the list."""
    with _lock:
        d = load()
        e = next((e for e in d["projects"] if e["id"] == pid), None)
        if e:
            e.update(kw)
            _save(d)
        return e


def entry(pid):
    return next((e for e in load()["projects"] if e["id"] == pid), None)


def kept(pid):
    """The folder with the copy kept on this computer."""
    return support_dir() / "projects" / str(uuid.UUID(pid))     # an id is a folder name: nothing else gets in


def remove(pid):
    """Forget a project: the list entry and the copy kept here. The project itself is not touched."""
    with _lock:
        d = load()
        d["projects"] = [e for e in d["projects"] if e["id"] != pid]
        _save(d)
    with _keeping:                              # keep_heavy stops when the entry is gone
        shutil.rmtree(kept(pid), ignore_errors=True)


def _rename_id(d, e, pid):
    """An entry turned out to have another id (its plan could not be read before, or is new)."""
    if e["id"] == pid:
        return
    old = kept(e["id"])
    d["projects"] = [x for x in d["projects"] if x["id"] != pid or x is e]
    e["id"] = pid
    if old.is_dir() and not kept(pid).exists():
        old.rename(kept(pid))


def settings(on=None, path=None, keep_player=None):
    """Cold storage settings; raises RuntimeError with the reason when the folder is no good."""
    with _lock:
        d = load()
        if path is not None:
            p = Path(path).expanduser()
            if not p.is_absolute() or not disk.reachable(p, 5):
                raise RuntimeError(f"no such folder, or its disk is not reachable: {p}")
            p = p.resolve()
            if (p / PLAN_NAME).exists():
                raise RuntimeError(f"{p} is a project itself. Pick the folder that holds the projects in cold storage")
            inside = next((e for e in d["projects"] if e["folder"] and _in(p, e["folder"])), None)
            if inside:
                raise RuntimeError(f"{p} is inside the project {name(inside)}")
            if not os.access(p, os.W_OK):
                raise RuntimeError(f"no permission to write to {p}")
            if d["cold"]["path"] != str(p):
                d["cold"].pop("disk", None)
            d["cold"]["path"] = str(p)
        if on is not None:
            if on and not d["cold"]["path"]:
                raise RuntimeError("pick a folder for cold storage first")
            d["cold"]["on"] = bool(on)
        if keep_player is not None:
            d["keep_player"] = bool(keep_player)
        _save(d)
        return d["cold"]


def cold_root():
    c = load()["cold"]
    return Path(c["path"]) if c["on"] and c["path"] else None


def _in(path, folder):
    return Path(path) == Path(folder) or Path(folder) in Path(path).parents


def inside(path, folder):
    """_in, also when the same folder is spelled in another way (letter case, a link)."""
    def same():
        for p in (Path(path), *Path(path).parents):
            try:
                if os.path.samefile(p, folder):
                    return True
            except FileNotFoundError:
                pass
        return False
    if _in(path, folder):
        return True
    ok, yes = disk.ask(("inside", str(path), str(folder)), same)
    return bool(ok and yes)


def in_cold(path):
    r = load()["cold"]["path"]
    return bool(r) and inside(Path(path).parent, r)


# --- one project ---------------------------------------------------------------------
def read_plan(folder):
    try:
        d = json.loads((Path(folder) / PLAN_NAME).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return None


def plan_id(folder):
    try:
        return str(uuid.UUID((read_plan(folder) or {}).get("folder_id")))
    except (ValueError, TypeError, AttributeError):
        return None


def version(folder):
    """The version of a project folder, or of the kept copy (versions.py)."""
    f = Path(folder)
    return versions.read(f / PLAN_NAME, (f / ".dronedirector" if (f / ".dronedirector").is_dir() else f) / "history.json")


def media(pid):
    try:
        return json.loads((kept(pid) / "media.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def places(e):
    """Folders of a project, the working one first."""
    return [Path(p) for p in (e.get("folder"), e.get("cold")) if p]


def holds(e, folder):
    """Whether a known path still has this project, and not another disk with the same name or new footage
    in a folder that is used again: by the id in the plan; without a plan by the names and sizes of the clips."""
    pid = plan_id(folder)
    if pid:
        return pid == e["id"] or not version(kept(e["id"]))     # never opened: the id in the list is made up
    want = media(e["id"]).get("clips") or {}
    return not want or any(_has(Path(folder) / c, size) for c, size in want.items())


def _ask(folder, e, timeout):
    """(whether the disk answered in time, whether the project is in this folder). An empty folder that was
    left behind does not count. Without e: whether any project is there."""
    f = Path(folder)
    return disk.ask(("there", str(f), e and e["id"]), lambda: f.is_dir() and (
        (f / PLAN_NAME).exists() or bool(count_clips(f))) and (e is None or holds(e, f)), timeout)


def there(folder, timeout=disk.PROBE, e=None):
    ok, yes = _ask(folder, e, timeout)
    return bool(ok and yes)


def gone(folder, e=None):
    """The disk answered that the project is not there. A disk that does not answer in time is not "gone"."""
    ok, yes = _ask(folder, e, disk.PROBE)
    return ok and not yes


def active(e, timeout=5):
    """The folder to open: the working one, else the one in cold storage; None when neither is there."""
    return next((p for p in places(e) if there(p, timeout, e)), None)


def match(folder):
    """The entry of a folder that is about to be opened, or None: by its path, if it is still the same project,
    else by the id in its plan.
    A known project at a new path was moved there by hand. If the old one is there as well, the new one
    is a separate copy: it gets an id of its own when it is opened (register)."""
    f, pid = str(folder), plan_id(folder)
    with _lock:
        d = load()
        e = next((e for e in d["projects"] if f in (e["folder"], e["cold"]) and holds(e, f)), None)
        if e:
            if pid and pid != e["id"]:
                _rename_id(d, e, pid)
                _save(d)
            return e
        e = next((e for e in d["projects"] if pid and e["id"] == pid), None) or _by_old_path(d, folder)
        if not e:
            return None
        if in_cold(f):
            if e["cold"] and there(e["cold"], e=e):
                return None
            e["cold"] = f
        elif e["folder"] and there(e["folder"], e=e):
            return None
        else:
            e["folder"] = f
        if pid:
            _rename_id(d, e, pid)
        _save(d)
        return e


def _by_old_path(d, folder):
    """An entry from recent.json whose folder is gone: the plan still says where it was."""
    old = (read_plan(folder) or {}).get("folder")
    return next((e for e in d["projects"] if old and e["folder"] == old and not media(e["id"])
                 and not there(old)), None)


def from_scratch(folder, e=None):
    """The project of a folder without a plan. A known one (e) stays the same project: its plan was deleted
    to start again, or the clips came back without it. So the last known edits are one step back in History."""
    pr = Project(folder)
    if e and not plan_id(folder):
        pr.folder_id = e["id"]
        mine = version(kept(e["id"]))
        if mine and not versions.untouched(mine):
            state = versions.undo_state(mine)
            if all(x["state"] != state for x in pr.history.items):
                pr.history.put_before(mine["edited"], "Before the plan was deleted", state)
    return pr


def unsaved(pid):
    """Whether the kept copy has edits that never got to the project folder (made offline)."""
    mine, at = version(kept(pid)), media(pid).get("edited")
    return bool(mine) and (at is None or mine["edited"] > at + versions.SAME)


def register(project, e=None):
    """Put an opened project into the list and keep its copy up to date from now on."""
    with _lock:
        d = load()
        f = str(project.folder)
        if e:
            e = next((x for x in d["projects"] if x["id"] == e["id"]), None)
        if not e:
            if any(x["id"] == project.folder_id for x in d["projects"]):     # a copy made by hand
                project.folder_id = str(uuid.uuid4())
                project.compute()
            e = _new(None if in_cold(f) else f, project.folder_id, cold=f if in_cold(f) else None)
            d["projects"].append(e)
        elif not project.offline:
            _rename_id(d, e, project.folder_id)
        e["opened"] = time.time()
        e["clips"] = len(project.plan["clips"]) if project.plan else e["clips"]
        _save(d)
    if not project.offline:
        project.keeper = lambda pr: keep(pr, e["id"])
        keep(project, e["id"], sizes=True)
    return e


def open_offline(e, project=None):
    """The project from the copy kept here, or None when there is none. project: the same project, open
    while its disk went away: its last changes may not have been written anywhere yet."""
    k = kept(e["id"])
    if project and project.plan and k.is_dir():
        mine = versions.read(k / PLAN_NAME, k / "history.json")
        if not mine or project.edited > mine["edited"] + versions.SAME:
            clips = [dict(c, edits=project.edits.get(c["stem"]) or empty_edits()) for c in project.plan["clips"]]
            plan = dict(project.plan, params=project.params, export=project.export, clips=clips)
            versions.write(dict(plan=plan, history=project.history.raw(), edited=project.edited),
                           k / PLAN_NAME, k / "history.json")
    if not (k / PLAN_NAME).exists():
        return None
    return Project(e["folder"] or e["cold"], offline=k)


# --- the copy kept on this computer ------------------------------------------------------
def keep(project, pid, sizes=False):
    """Copy the plan, the change log and the list of exported pieces (after every save)."""
    if project.offline:
        return
    try:
        k, m = kept(pid), media(pid)
        k.mkdir(parents=True, exist_ok=True)
        versions.write(dict(plan=project.plan, history=project.history.raw(), edited=project.edited),
                       k / PLAN_NAME, k / "history.json")
        if not project.unsaved:             # else the folder is behind: this copy is the newer one
            m["edited"] = project.edited
            m["clips"] = {**(m.get("clips") or {})}
            if sizes:
                m["clips"] = {c.relative_to(project.folder).as_posix(): c.stat().st_size for c in project.clips()}
            rows = project.out / "segments.csv"
            if rows.exists():
                shutil.copyfile(rows, k / "segments.csv")
            disk.replace_text(k / "media.json", json.dumps(m, ensure_ascii=False, indent=1))
    except OSError as e:
        print(f"the copy for offline work is not updated: {e}", flush=True)


def _same(a, b):
    """Two files with the same size and time (times of network and USB disks are rounded)."""
    try:
        x, y = os.stat(a), os.stat(b)
    except OSError:
        return False
    return x.st_size == y.st_size and abs(x.st_mtime - y.st_mtime) < 2.1


def _link(src, dst):
    """dst becomes the same file as src: a hard link, or a copy when it is another disk."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.unlink(missing_ok=True)
    try:
        os.link(src, tmp)
    except OSError:
        shutil.copy2(src, tmp)
    tmp.replace(dst)


def _files(root):
    """{path: file} of a folder; raises when it cannot be read to the end (its disk went away)."""
    def failed(e):
        raise e
    out = {}
    if Path(root).is_dir():
        for d, _, names in os.walk(root, onerror=failed):
            out.update({(Path(d) / n).relative_to(root).as_posix(): Path(d) / n for n in names
                        if ".tmp" not in n and not n.startswith(".")})
    return out


def keep_heavy(folder, out, pid):
    """Bring the kept analysis, player copies and previews up to date with a project folder."""
    player = load()["keep_player"]
    with _keeping:
        for what in HEAVY:
            src = (Path(out) if what == "_preview" else Path(folder) / ".dronedirector") / what
            have, want = _files(kept(pid) / what), _files(src) if player or what == "cache" else {}
            if not (Path(folder) / PLAN_NAME).exists():         # the disk went away: that is not "no files"
                raise FileNotFoundError(f"the project folder is gone: {folder}")
            for rel, f in want.items():
                if not entry(pid):
                    return
                if rel not in have or not _same(f, have[rel]):
                    _link(f, kept(pid) / what / rel)
            for rel in set(have) - set(want):
                have[rel].unlink()


def restore(pid, folder):
    """Give a folder back what is kept here and missing there: the newer plan and change log, and the
    analysis and player copies of the clips it has (footage moved by hand often comes without them)."""
    folder, k = Path(folder), kept(pid)
    mine, m = versions.read(k / PLAN_NAME, k / "history.json"), media(pid)
    if not mine:
        return False
    theirs, known = version(folder), plan_id(folder) == pid
    if theirs and not known and versions.untouched(theirs):     # made just by opening the folder
        new, other = mine, None if mine["state"] == theirs["state"] else theirs
    else:                                                       # another plan has no moment when both were the same
        new, other = versions.newest(theirs, mine, m.get("edited") if known else None)
    ws = folder / ".dronedirector"
    if new is mine or other or not known:
        versions.write(new, folder / PLAN_NAME, ws / "history.json", other, pid)
    clips = {}
    for c in m.get("clips") or {}:
        f = folder / c
        if f.is_file() and f.stat().st_size == m["clips"][c]:
            clips[Path(c).with_suffix("").as_posix()] = c
    with _keeping:
        for what in ("cache", "proxy"):
            for rel, f in _files(k / what).items():
                key = rel.removesuffix(".mp4") if what == "proxy" else rel.rsplit(".v", 1)[0]
                if key in clips and not (ws / what / rel).exists():
                    _link(f, ws / what / rel)
    return new is mine or bool(other)


# --- find media ------------------------------------------------------------------------
def find_media(e, root):
    """Look for a project in a folder and its subfolders: {folder, found, of, missing, same} (same: its own
    plan is there) or None. The folder with the most of its clips wins."""
    want, best, end = media(e["id"]).get("clips") or {}, None, time.time() + FIND_TIME
    if not want:                    # never opened by a version that keeps the list with sizes
        plan = read_plan(kept(e["id"])) or {}
        want = {c["file"]: None for c in plan.get("clips") or []}
    queue = [(Path(root).expanduser().resolve(), 0)]
    while queue and time.time() < end:
        d, depth = queue.pop(0)
        try:
            items = sorted(os.scandir(d), key=lambda x: x.name)
        except OSError:
            if depth == 0:
                raise
            continue
        names = {x.name for x in items}
        same = False
        if PLAN_NAME in names:
            plan = read_plan(d) or {}
            same = plan.get("folder_id") == e["id"] or (not want and plan.get("folder") == e["folder"])
            if same and not want:
                want = {c["file"]: None for c in plan.get("clips") or []}
        if same or any(is_clip(Path(n)) for n in names) or any("/" in w and w.split("/")[0] in names for w in want):
            miss = [w for w, size in want.items() if not _has(d / w, size)]
            hit = dict(folder=str(d), found=len(want) - len(miss), of=len(want), missing=miss, same=same)
            if (same or hit["found"]) and (not best or (hit["found"], same) > (best["found"], best["same"])):
                best = hit
            if best is hit and not miss:
                return best
        if depth < FIND_DEPTH:
            queue += [(Path(x.path), depth + 1) for x in items
                      if x.is_dir(follow_symlinks=False) and not x.name.startswith((".", "_"))]
    return best


def _has(f, size):
    try:
        return f.is_file() and (size is None or f.stat().st_size == size)
    except OSError:
        return False


def _forget_lost(d):
    """A project that is here, and whose copy in cold storage was deleted or moved: it has no copy."""
    for e in d["projects"]:
        if e["folder"] and e["cold"] and disk.reachable(Path(e["cold"]).parent) and gone(e["cold"], e):
            e["cold"] = None


def relink(pid, folder):
    """The project is in this folder now (found by hand)."""
    folder = str(folder)
    with _lock:
        d = load()
        e = next(x for x in d["projects"] if x["id"] == pid)
        pid_there = plan_id(folder)
        d["projects"] = [x for x in d["projects"]
                         if x is e or folder not in (x["folder"], x["cold"]) or not holds(x, folder)]
        if in_cold(folder):
            e["cold"] = folder
            if e["folder"] and not there(e["folder"], e=e):
                e["home"], e["folder"] = e["folder"], None
        else:
            e["folder"] = folder
            _forget_lost(d)
        if pid_there and not version(kept(pid)):        # nothing kept here: the plan there is the project
            _rename_id(d, e, pid_there)
        _save(d)
    restore(e["id"], folder)
    return e


# --- cold storage: what is there ----------------------------------------------------------
def look_in_cold():
    """Projects in the cold storage folder: new ones are added to the list, known ones get their place."""
    root = cold_root()
    if not root or not disk.reachable(root, 5):
        return False
    with _lock:
        d = load()
        for e in d["projects"]:             # found in another folder that was cold storage before, never moved
            if e["cold"] and not e["folder"] and not e["home"] and not in_cold(e["cold"]):
                e["folder"], e["cold"] = e["cold"], None
        for e in d["projects"]:             # it was there already when cold storage was turned on
            if e["folder"] and in_cold(e["folder"]) and (e["cold"] in (None, e["folder"]) or gone(e["cold"], e)):
                e["cold"], e["folder"] = e["folder"], None
        _forget_lost(d)
        _save(d)
    for f in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        plan = read_plan(f)
        if not plan or not plan_id(f):
            continue
        pid, path = plan_id(f), str(f)
        with _lock:
            d = load()
            e = (next((x for x in d["projects"] if x["id"] == pid), None) or _by_old_path(d, f)
                 or next((x for x in d["projects"] if x["cold"] == path and holds(x, f)), None))
            if not e:
                e = _new(None, pid, cold=path)
                d["projects"].append(e)
            _rename_id(d, e, pid)
            if e["cold"] != path and (not e["cold"] or gone(e["cold"], e)):
                e["cold"] = path
            if e["cold"] != path:
                continue
            if e["folder"] and e["folder"] != path and disk.reachable(root) and gone(e["folder"], e) \
                    and Path(e["folder"]).parent.is_dir():      # moved to cold storage by hand
                e["home"], e["folder"] = e["folder"], None
            e["cold_edited"] = (version(f) or {}).get("edited")
            e["clips"] = len(plan.get("clips") or []) if e["clips"] is None else e["clips"]
            _save(d)
    return True


# --- for the page ------------------------------------------------------------------------
def where_is(e, here, away, mounts=None):
    """The disk of a project, where it is now or was last time (volumes.place)."""
    side = "disk" if here or (e["folder"] and not away) else "cold_disk"
    return dict(volumes.place(e["folder"] if side == "disk" else e["cold"], here or away, e.get(side), mounts), side=side)


def remember_disks(out):
    """Keep what is known about the disks for the time when they are not connected."""
    with _lock:
        d, changed = load(), False
        for r in out:
            side, now = r["disk"].pop("side"), {k: r["disk"][k] for k in ("kind", "name", "mount")}
            e = next((e for e in d["projects"] if e["id"] == r["id"]), None)
            if e and r["where"] != "offline" and now["kind"] and e.get(side) != now:
                e[side], changed = now, True
        if changed:
            _save(d)


def remember_cold(at):
    """The same for the disk of cold storage."""
    now = {k: at[k] for k in ("kind", "name", "mount")}
    with _lock:
        d = load()
        if at["connected"] and now["kind"] and d["cold"].get("disk") != now:
            d["cold"]["disk"] = now
            _save(d)


def on_cards():
    """Memory cards that are connected, with the folders of clips that are not projects yet."""
    known = load()["projects"]
    return [dict(c, folders=[f for f in c["folders"]
                             if not any(f["folder"] in (e["folder"], e["cold"]) and holds(e, f["folder"]) for e in known)])
            for c in volumes.cards()]


def rows():
    """The projects for the start screen, last opened first."""
    from . import cold
    d, mounts = load(), volumes.table()
    ends = time.time() + disk.PROBE

    def look(e):
        left = lambda: ends - time.time()
        here = bool(e["folder"]) and there(e["folder"], left(), e)
        away = bool(e["cold"]) and there(e["cold"], left(), e)
        ok, n = disk.ask(("clips", e["folder"]), lambda: count_clips(e["folder"]), left()) if here else (False, None)
        m, b, k = media(e["id"]), cold.base(e["id"]), kept(e["id"])
        where = "here" if here else "cold" if away else "offline"
        newer = None
        if here and e["cold"] and b:
            mine = abs((m.get("edited") or b["edited"]) - b["edited"]) > versions.SAME
            theirs = abs((e.get("cold_edited") or b["edited"]) - b["edited"]) > versions.SAME
            newer = {(True, True): "both", (True, False): "here", (False, True): "cold"}.get((mine, theirs))
        return dict(id=e["id"], name=name(e), opened=e["opened"], bytes=e["bytes"],
                    clips=n if ok and n is not None else e["clips"], where=where,
                    path=e["folder"] if here else e["cold"] if away else (e["folder"] or e["cold"]),
                    disk=where_is(e, here, away, mounts),
                    cold=e["cold"], stored=bool(e["cold"]), only_cold=not e["folder"], newer=newer,
                    kept=(k / PLAN_NAME).exists(), player=(k / "proxy").is_dir(),
                    transfer=cold.pending(e["id"]))
    with ThreadPoolExecutor(12) as ex:
        out = list(ex.map(look, d["projects"]))
    remember_disks(out)
    return sorted(out, key=lambda r: -r["opened"])
