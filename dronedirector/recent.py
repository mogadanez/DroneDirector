"""Recently opened footage folders (for the start screen)."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .project import VIDEO_EXT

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
    try:
        return sum(1 for f in Path(folder).iterdir()
                   if f.suffix.lower() in VIDEO_EXT and not f.name.startswith("."))
    except OSError:
        return None


def load():
    """[{folder, name, opened, clips, exists, plan}] newest first."""
    out = []
    for it in _read():
        p = Path(it["folder"])
        ok = p.is_dir()
        out.append(dict(folder=str(p), name=p.name, opened=it.get("opened", 0), exists=ok,
                        clips=count_clips(p) if ok else None,
                        plan=ok and (p / "dronedirector.json").exists()))
    return out


def add(folder):
    folder = str(Path(folder).resolve())
    items = [it for it in _read() if it["folder"] != folder]
    _write([dict(folder=folder, opened=time.time())] + items)


def remove(folder):
    _write([it for it in _read() if it["folder"] != str(folder)])


def pick_folder_osascript(start=None):
    """Native macOS folder dialog for the browser mode (dd ui). None when cancelled."""
    if sys.platform != "darwin":
        return None
    loc = f' default location (POSIX file "{start}")' if start and Path(start).is_dir() else ""
    script = f'POSIX path of (choose folder with prompt "Folder with drone clips"{loc})'
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return r.stdout.strip() or None if r.returncode == 0 else None
