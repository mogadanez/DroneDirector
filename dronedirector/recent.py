"""The app's own folder, native dialogs and a quick look at a folder (the list of projects: library.py)."""
import json
import os
import subprocess
import sys
from pathlib import Path

from .project import PLAN_NAME, find_clips


def support_dir():
    if os.environ.get("DD_SUPPORT_DIR"):          # tests
        d = Path(os.environ["DD_SUPPORT_DIR"])
    elif sys.platform == "darwin":
        d = Path.home() / "Library" / "Application Support" / "DroneDirector"
    else:
        d = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "dronedirector"
    d.mkdir(parents=True, exist_ok=True)
    return d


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
