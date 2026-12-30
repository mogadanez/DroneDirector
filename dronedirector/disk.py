"""Footage on a disk that comes and goes: network shares (NAS, SMB), USB drives.

A share that dropped out either has no mount point any more (ENOENT) or answers every call with
"Operation timed out" after a long wait, so whether a folder is there is asked in a side thread
with a time limit, and reads and writes that matter are tried again.
"""
import re
import threading
import time
from pathlib import Path

WAIT = 60           # s an export or analysis waits for the disk to come back
PROBE = 2.0         # s a folder may take to answer

IO_ERROR = re.compile(r"input/output error|timed out|device not configured|stale nfs|no such file or directory|"
                      r"host is down|network is (down|unreachable)|not connected|resource busy", re.I)

_probes = {}
_lock = threading.Lock()


class Expected(RuntimeError):
    """A job ended for a reason that is not a bug: said to the user, not reported."""


class DiskGone(Expected):
    """The folder is not reachable: nothing is wrong with the footage or the app."""


def ask(key, fn, timeout=PROBE):
    """fn() in a side thread: (True, result), or (False, None) when it fails with OSError or takes
    too long. A question that still hangs is not asked again: the next call waits for the same one."""
    with _lock:
        p = _probes.get(key)
        if p is None:
            p = _probes[key] = dict(done=threading.Event(), ok=False, value=None)

            def run():
                try:
                    p["value"], p["ok"] = fn(), True
                except OSError:
                    pass
                finally:
                    with _lock:
                        _probes.pop(key, None)
                    p["done"].set()
            threading.Thread(target=run, daemon=True).start()
    p["done"].wait(max(0.0, timeout))
    return (p["ok"], p["value"]) if p["done"].is_set() else (False, None)


def reachable(folder, timeout=PROBE):
    ok, is_dir = ask(("dir", str(folder)), Path(folder).is_dir, timeout)
    return ok and is_dir


def missing(folders):
    """The first of the folders that is not reachable, or None."""
    return next((f for f in folders if not reachable(f)), None)


def wait_for(folders, seconds=WAIT, step=2.0):
    """Wait until all folders are reachable; False when they are not in time."""
    end = time.time() + seconds
    while missing(folders):
        if time.time() >= end:
            return False
        time.sleep(step)
    return True


def is_io_error(e):
    """Whether a failure looks like the disk (worth one more try), not like the footage."""
    return isinstance(e, OSError) or bool(IO_ERROR.search(str(e)))


def retry_io(fn, tries=3, delay=0.7):
    """fn(), tried again when it fails with OSError; the last error is raised."""
    for i in range(tries):
        try:
            return fn()
        except OSError:
            if i == tries - 1:
                raise
            time.sleep(delay)


def replace_text(path, text):
    """Write a file through a temporary one, so that an interrupted write leaves the old file."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")

    def write():
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    retry_io(write)
