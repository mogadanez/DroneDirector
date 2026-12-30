"""Disks: what kind of disk a folder is on, whether it is connected, and when one comes or goes (macOS).

  table()     the mounted disks, straight from the kernel: takes microseconds and never waits for a
              network disk that does not answer
  info(m)     kind and name of a mounted disk; `diskutil` is asked once per disk
  of(path)    the disk of a folder, or None when it is not connected (or this is not a Mac)
  Watch       looks at the table once a second and tells the page when it changed

Kinds: internal, card (SD card), external (USB, Thunderbolt), network, image (disk image).
"""
import ctypes
import plistlib
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import disk
from .project import find_clips

AUTOMOUNTED = 0x00400000        # flag: the system connects it when somebody looks into it, and lets it go later
VOLUMES = "/Volumes"            # where macOS shows every disk but its own
NETWORK = {"smbfs", "afpfs", "nfs", "webdav", "cifs", "ftp", "autofs"}
SYSTEM = ("/System/", "/Library/Developer/", "/private/var/", "/dev")      # come and go by themselves
READERS = re.compile(r"\bSD\b|SD[ /_-]?(XC|HC|MMC)|\bMMC\b|card ?reader", re.I)
LABELS = dict(card="SD card", external="external disk", network="network disk", image="disk image", internal="disk")
EVERY = 1.0             # s between two looks at the table
CARD_FOLDERS = 6        # folders with clips offered from one card

_info = {}
_lock = threading.Lock()


# --- the table of mounted disks ------------------------------------------------------
class _Statfs(ctypes.Structure):
    _fields_ = [("bsize", ctypes.c_uint32), ("iosize", ctypes.c_int32), ("blocks", ctypes.c_uint64),
                ("bfree", ctypes.c_uint64), ("bavail", ctypes.c_uint64), ("files", ctypes.c_uint64),
                ("ffree", ctypes.c_uint64), ("fsid", ctypes.c_int32 * 2), ("owner", ctypes.c_uint32),
                ("type", ctypes.c_uint32), ("flags", ctypes.c_uint32), ("subtype", ctypes.c_uint32),
                ("fs", ctypes.c_char * 16), ("on", ctypes.c_char * 1024), ("source", ctypes.c_char * 1024),
                ("flags_ext", ctypes.c_uint32), ("reserved", ctypes.c_uint32 * 7)]


def _getfsstat():
    lib = ctypes.CDLL(None)
    try:
        f = getattr(lib, "getfsstat$INODE64")       # Intel; on Apple Silicon there is only one
    except AttributeError:
        f = lib.getfsstat
    f.restype = ctypes.c_int
    return f


def table():
    """[{path, fs, source, id, auto}] of the mounted disks; empty when the system is not macOS."""
    if sys.platform != "darwin":
        return []
    f, nowait = _getfsstat(), 2
    room = f(None, 0, nowait) + 8
    if room <= 8:
        return []
    buf = (_Statfs * room)()
    n = f(buf, ctypes.sizeof(buf), nowait)
    text = lambda b: b.decode("utf-8", "replace")
    return [dict(path=text(m.on), fs=text(m.fs), source=text(m.source), id=tuple(m.fsid),
                 auto=bool(m.flags & AUTOMOUNTED)) for m in buf[:max(0, n)]]


def mount_of(path, mounts=None):
    """The mounted disk a path is on, or None when its disk is not connected. A path in /Volumes that no
    disk has is not on the system disk: its disk is away."""
    path, best = str(path), None
    for m in mounts if mounts is not None else table():
        p = m["path"].rstrip("/")
        if (path == p or path.startswith(p + "/")) and (best is None or len(p) > len(best["path"].rstrip("/"))):
            best = m
    return None if best and best["path"] == "/" and path.startswith(VOLUMES + "/") else best


# --- kinds -----------------------------------------------------------------------------
def _diskutil(source):
    r = subprocess.run(["/usr/sbin/diskutil", "info", "-plist", source], capture_output=True, timeout=20)
    return plistlib.loads(r.stdout) if r.returncode == 0 else {}


def kind(d, path):
    """The kind of a disk from what diskutil says about it."""
    bus = str(d.get("BusProtocol") or "")
    if bus == "Secure Digital":
        return "card"
    if bus == "Disk Image":
        return "image"
    removable = bool(d.get("RemovableMedia") or d.get("Removable"))
    if d.get("Internal") and not removable:
        return "internal"
    # a USB card reader looks like a USB stick: its name or the folder every camera makes tells them apart
    if removable and (READERS.search(f"{d.get('MediaName') or ''} {d.get('IORegistryEntryName') or ''}")
                      or disk.reachable(Path(path) / "DCIM", 5)):
        return "card"
    return "external"


def _name(path):
    """/Volumes/T7 -> T7, /Volumes/NAS/share -> NAS/share: as the user sees it, without server and login."""
    return path[len(VOLUMES) + 1:] if path.startswith(VOLUMES + "/") else Path(path).name


def info(m):
    """{kind, name, mount} of an entry of the table."""
    if m["fs"] in NETWORK:
        return dict(kind="network", name=_name(m["path"]), mount=m["path"])
    if m["path"] == "/" or m["path"].startswith("/System/Volumes/"):
        return dict(kind="internal", name="", mount=m["path"])
    key = (m["path"], m["source"], m["id"])
    with _lock:
        if key not in _info:
            try:
                d = _diskutil(m["source"])
            except (OSError, ValueError, subprocess.SubprocessError, plistlib.InvalidFileException):
                d = {}
            _info[key] = dict(kind=kind(d, m["path"]) if d else "external", name=_name(m["path"]), mount=m["path"])
        return dict(_info[key])


def of(path, mounts=None):
    m = mount_of(path, mounts)
    return info(m) if m else None


def guess(path):
    """What can be said about a disk that is not connected and was never seen: its name."""
    if not str(path).startswith(VOLUMES + "/"):
        return None
    name = str(path)[len(VOLUMES) + 1:].split("/")[0]
    return dict(kind=None, name=name, mount=f"{VOLUMES}/{name}")


def place(path, present, known=None, mounts=None):
    """Where a folder is, for the page: {kind, name, mount, connected}. present: the project is there now;
    known: what was said about its disk when it was there last time."""
    seen = of(path, mounts) if present else None
    if seen:
        return dict(seen, connected=True)
    i = known or of(path, mounts) or guess(path) or dict(kind=None, name="", mount=None)
    return dict(i, connected=present or connected(path, mounts))


def connected(path, mounts=None):
    """Whether the disk of a path is in the system and answers."""
    m = mount_of(path, mounts)
    return bool(m) and m["fs"] != "autofs" and disk.reachable(m["path"])


# --- clips on a card ---------------------------------------------------------------------
def clips_on(mount):
    """[{folder, clips}]: folders with clips on a card, newest first. Only its top folder and those in DCIM."""
    def count(f):
        clips = find_clips(f, False, ())
        return dict(folder=str(f), clips=len(clips), time=max(c.stat().st_mtime for c in clips)) if clips else None

    def run():
        root = Path(mount)
        dcim = root / "DCIM"
        folders = [root] + ([dcim, *(d for d in dcim.iterdir() if d.is_dir() and not d.name.startswith("."))]
                            if dcim.is_dir() else [])
        return sorted(filter(None, map(count, folders)), key=lambda x: -x["time"])[:CARD_FOLDERS]
    ok, found = disk.ask(("clips on", str(mount)), run, 20)
    return found if ok else []


def cards(mounts=None):
    """The memory cards that are connected, with their folders of clips."""
    out = []
    for m in mounts if mounts is not None else watched():
        if m["fs"] not in NETWORK and m["path"] != "/":
            i = info(m)
            if i["kind"] == "card":
                out.append(dict(i, folders=clips_on(m["path"])))
    return out


# --- what comes and goes --------------------------------------------------------------------
def watched():
    return [m for m in table() if not m["path"].startswith(SYSTEM) and m["fs"] not in ("autofs", "devfs", "devicefs")]


class Watch:
    """Notices disks that are connected and disconnected. serial grows with every change."""

    def __init__(self, every=EVERY):
        self.serial, self.changes, self.every = 0, [], every
        self._known, self._cond = None, threading.Condition()

    def start(self):
        if sys.platform == "darwin":
            threading.Thread(target=self._run, daemon=True).start()
        return self

    def _run(self):
        while True:
            try:
                self.look()
            except Exception as e:  # noqa: BLE001  (the page works without it)
                print(f"the list of disks is not read: {e}", flush=True)
            time.sleep(self.every)

    def look(self):
        """One look at the table; the changes since the last one are noted."""
        now = {(m["path"], m["source"], m["id"]): m for m in watched()}
        was, self._known = self._known, now
        if was is None:
            for m in now.values():                  # diskutil is slow: asked before the page needs it
                info(m)
            return
        new = [dict(info(m), connected=True, auto=m["auto"]) for k, m in now.items() if k not in was]
        # the kind of a disk that is gone is still known from the time it was here
        old = [dict(info(m), connected=False, auto=m["auto"]) for k, m in was.items() if k not in now]
        if new or old:
            with _lock:
                for k in was.keys() - now.keys():
                    _info.pop(k, None)
            with self._cond:
                self.serial += 1
                self.changes = (self.changes + [dict(c, serial=self.serial) for c in old + new])[-50:]
                self._cond.notify_all()

    def wait(self, since, timeout=25):
        """{serial, changes after since}; waits for the next change when there is none yet."""
        with self._cond:
            if since is None or since > self.serial:        # a new page, or the app was started again
                return dict(serial=self.serial, changes=[])
            self._cond.wait_for(lambda: self.serial != since, timeout)
            return dict(serial=self.serial, changes=[c for c in self.changes if c["serial"] > since])
