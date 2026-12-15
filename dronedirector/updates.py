"""New-version check: once a day the app asks GitHub for the latest release (a plain GET to
api.github.com with no data about you). The toolbar then shows a link to it if it is newer.
Off with the "Check for new versions" option (⚙).

Cache: ~/Library/Application Support/DroneDirector/updates.json  {checked, latest, url}
"""
import json
import re
import threading
import time
import urllib.request

from . import __version__, recent, telemetry

REPO = "mogadanez/DroneDirector"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES = f"https://github.com/{REPO}/releases/latest"
EVERY = 24 * 3600

_lock = threading.Lock()


def _file():
    return recent.support_dir() / "updates.json"


def _cache():
    try:
        return json.loads(_file().read_text())
    except (OSError, ValueError):
        return {}


def version_tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v))[:3])


def enabled():
    return bool(telemetry.settings().get("updates", True))


def check(force=False):
    """Ask GitHub for the latest release unless it was done within a day."""
    if not enabled():
        return
    with _lock:
        c = _cache()
        if not force and time.time() - c.get("checked", 0) < EVERY:
            return
        try:
            req = urllib.request.Request(API, headers={"User-Agent": telemetry.user_agent(),
                                                       "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=10, context=telemetry._ssl()) as r:
                rel = json.loads(r.read())
            c = dict(checked=time.time(), latest=str(rel.get("tag_name", "")).lstrip("v"),
                     url=rel.get("html_url") or RELEASES)
            _file().write_text(json.dumps(c))
        except Exception as e:  # noqa: BLE001
            print(f"update check failed: {e}", flush=True)


def state():
    """{current, latest, url, newer} from the last check."""
    c = _cache() if enabled() else {}
    latest = c.get("latest")
    newer = bool(latest) and version_tuple(latest) > version_tuple(__version__)
    return dict(current=__version__, latest=latest, url=c.get("url") or RELEASES, newer=newer)


def start():
    threading.Thread(target=check, daemon=True).start()
