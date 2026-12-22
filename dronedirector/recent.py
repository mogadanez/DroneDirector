"""Recently opened footage folders (for the start screen)."""
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import disk
from .project import PLAN_NAME, find_clips

MAX = 12


def support_dir():
    if os.environ.get("DD_SUPPORT_DIR"):          # tests
        d = Path(os.environ["DD_SUPPORT_DIR"])
    elif sys.platform == "darwin":
        d = Path.home() / "Library" / "Application Support" / "DroneDirector"
    else:
        d = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "dronedirector"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _file():
    return support_dir() / "recent.json"


def _read():
    try:
        return json.loads(_file().read_text())
    except (OSError, ValueError):
        return []


def _write(items):
    tmp = _file().with_suffix(".tmp")
    tmp.write_text(json.dumps(items[:MAX], indent=1))
    tmp.replace(_file())


def count_clips(folder):
    """Clips of a folder: with its subfolders when its plan says so or it has none of its own."""
    f = Path(folder)
    try:
        sub = json.loads((f / PLAN_NAME).read_text()).get("subfolders", False)
    except (OSError, ValueError, AttributeError):
        sub = False
    try:
        n = len(find_clips(f, sub, (f / ".dronedirector", f / "cuts")))
        return n or (0 if sub else len(find_clips(f, True, (f / ".dronedirector", f / "cuts"))))
    except OSError:
        return None


def load():
    """[{folder, name, opened, clips, exists, plan}] newest first."""
    def look(p):
        ok = p.is_dir()
        return dict(exists=ok, clips=count_clips(p) if ok else None,
                    plan=ok and (p / PLAN_NAME).exists())
    items = [(it, Path(it["folder"])) for it in _read()]
    # all at once and with one time limit: a network disk that is away must not hold up the page
    end = time.time() + disk.PROBE
    with ThreadPoolExecutor(MAX) as ex:
        seen = list(ex.map(lambda x: disk.ask(("recent", str(x[1])), lambda: look(x[1]),
                                              end - time.time()), items))
    return [dict(folder=str(p), name=p.name, opened=it.get("opened", 0),
                 **(v if ok else dict(exists=False, clips=None, plan=False)))
            for (it, p), (ok, v) in zip(items, seen)]


def add(folder):
    folder = str(Path(folder).resolve())
    items = [it for it in _read() if it["folder"] != folder]
    _write([dict(folder=folder, opened=time.time())] + items)


def remove(folder):
    _write([it for it in _read() if it["folder"] != str(folder)])


def pick_file_osascript(start=None, ext=None):
    """Native macOS file dialog for the browser mode. None when cancelled."""
    if sys.platform != "darwin":
        return None
    loc = f' default location (POSIX file "{start}")' if start and Path(start).is_dir() else ""
    typ = f' of type {{"{ext}"}}' if ext else ""
    script = f'POSIX path of (choose file with prompt "Grade template"{typ}{loc})'
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return r.stdout.strip() or None if r.returncode == 0 else None


def pick_folder_osascript(start=None):
    """Native macOS folder dialog for the browser mode (dd ui). None when cancelled."""
    if sys.platform != "darwin":
        return None
    loc = f' default location (POSIX file "{start}")' if start and Path(start).is_dir() else ""
    script = f'POSIX path of (choose folder with prompt "Folder with drone clips"{loc})'
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return r.stdout.strip() or None if r.returncode == 0 else None
