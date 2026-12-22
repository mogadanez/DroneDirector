"""Opt-in telemetry: usage events (Google Analytics 4), error reports and feedback (Sentry),
cutting-data uploads (see docs/ingest-api.md).

Nothing is sent unless both hold:
  * the build has the keys: dronedirector/config.json in the app bundle (written by
    scripts/build_app.sh from DD_* variables), DD_* environment variables at run time, or, when
    running from the source tree, telemetry.env in the repository root (git-ignored);
  * the user turned the matching option on (start screen). Default: off.
Feedback is sent only when the user presses Send.

State: ~/Library/Application Support/DroneDirector/settings.json
  install_id  random uuid of this installation
  usage       usage statistics + automatic error reports
  data        cutting-data uploads after an export
  uploads     {folder_id: hash of the last uploaded data}
Failed uploads wait in .../outbox/ and are retried on the next start.
"""
import base64
import gzip
import hashlib
import json
import platform
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, analyze, disk, recent

PRIVACY_URL = "https://github.com/mogadanez/DroneDirector/blob/main/PRIVACY.md"
GA_URL = "https://www.google-analytics.com/mp/collect"
ENV = dict(ga_id="DD_GA_ID", ga_secret="DD_GA_SECRET", sentry_dsn="DD_SENTRY_DSN",
           upload_url="DD_UPLOAD_URL", upload_key="DD_UPLOAD_KEY")
SIGNALS = ("dx", "dy", "rot", "logs", "inl")
VIDEO_TAGS = ("encoder", "com.apple.quicktime.model", "model", "make")   # never location tags
OUTBOX_MAX = 20

_lock = threading.RLock()
_settings = None
_config = None
_session = int(time.time())
_explicit = threading.local()      # set while sending something the user asked for (feedback)
_sentry = False
_meta_cache = {}


# --- config and settings -------------------------------------------------------
def config():
    global _config
    if _config is None:
        import os
        c = {}
        f = Path(__file__).resolve().parent / "config.json"
        if f.exists():
            try:
                c = {k: str(v) for k, v in json.loads(f.read_text()).items() if k in ENV and v}
            except (OSError, ValueError):
                pass
        local = Path(__file__).resolve().parent.parent / "telemetry.env"
        if not getattr(sys, "frozen", False) and local.exists():
            c.update(_read_env(local))
        for k, var in ENV.items():
            if os.environ.get(var):
                c[k] = os.environ[var]
        _config = c
    return _config


def _read_env(path):
    """KEY=value lines (optional 'export', quotes, # comments) -> {config key: value}."""
    names = {v: k for k, v in ENV.items()}
    out = {}
    for line in path.read_text().splitlines():
        line = line.strip().removeprefix("export ").strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        var, val = (x.strip() for x in line.split("=", 1))
        val = val.split(" #")[0].strip().strip("'\"")
        if var in names and val:
            out[names[var]] = val
    return out


def available():
    c = config()
    return dict(usage=bool(c.get("ga_id") and c.get("ga_secret")) or bool(c.get("sentry_dsn")),
                data=bool(c.get("upload_url") and c.get("upload_key")),
                feedback=bool(c.get("sentry_dsn")))


def _file():
    return recent.support_dir() / "settings.json"


def settings():
    global _settings
    with _lock:
        if _settings is None:
            s = {}
            try:
                s = json.loads(_file().read_text())
            except (OSError, ValueError):
                pass
            s.setdefault("install_id", str(uuid.uuid4()))
            s.setdefault("usage", False)
            s.setdefault("data", False)
            s.setdefault("uploads", {})
            s.setdefault("updates", True)        # daily new-version check (updates.py)
            _settings = s
            _save()
        return _settings


def _save():
    f = _file()
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(_settings, indent=1))
    tmp.replace(f)


def on(kind):
    """Is this kind of sending ("usage" / "data") both configured and allowed by the user?"""
    return available()[kind] and bool(settings().get(kind))


def state():
    s = settings()
    return dict(available=available(), usage=bool(s["usage"]), data=bool(s["data"]),
                updates=bool(s["updates"]), install_id=s["install_id"], privacy=PRIVACY_URL)


def set_consent(usage=None, data=None, updates=None):
    with _lock:
        s = settings()
        was = s["usage"]
        if updates is not None:
            s["updates"] = bool(updates)
        if usage is not None:
            s["usage"] = bool(usage)
        if data is not None:
            s["data"] = bool(data)
        _save()
    if s["usage"] and not was:
        _init_sentry()
        event("telemetry_on")
    return state()


# --- http ------------------------------------------------------------------------
def _ssl():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _post(url, body, headers, timeout=20):
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "User-Agent": user_agent(), **headers})
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl()) as r:
        return r.status, r.read()


def user_agent():
    return f"DroneDirector/{__version__} (macOS {platform.mac_ver()[0]}; {platform.machine()})"


def _bg(fn, *a):
    threading.Thread(target=fn, args=a, daemon=True).start()


# --- usage events (GA4 Measurement Protocol) ----------------------------------------
def event(name, **params):
    """Send one usage event in the background (only with the usage option on)."""
    c = config()
    if not (on("usage") and c.get("ga_id") and c.get("ga_secret")):
        return
    params = {k[:40]: (v if isinstance(v, (int, float)) else str(v)[:100])
              for k, v in params.items() if v is not None}
    params.update(session_id=_session, engagement_time_msec=100)
    body = json.dumps(dict(
        client_id=settings()["install_id"],
        user_properties=dict(app_version=dict(value=__version__),
                             os_version=dict(value=platform.mac_ver()[0] or platform.system())),
        events=[dict(name=name[:40], params=params)])).encode()
    import os
    url = f"{os.environ.get('DD_GA_URL') or GA_URL}?measurement_id={c['ga_id']}&api_secret={c['ga_secret']}"

    def send():
        try:
            _post(url, body, {"Content-Type": "application/json"}, timeout=10)
        except Exception as e:  # noqa: BLE001
            print(f"telemetry: GA event {name} not sent: {e}", flush=True)
    _bg(send)


# --- errors and feedback (Sentry) ---------------------------------------------------
def _scrub(obj):
    home = str(Path.home())
    if isinstance(obj, str):
        return obj.replace(home, "~")
    if isinstance(obj, dict):
        return {k: _scrub(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub(v) for v in obj]
    return obj


def _before_send(ev, hint):
    if not (getattr(_explicit, "on", False) or on("usage")):
        return None
    ev.pop("server_name", None)
    return _scrub(ev)


def _init_sentry():
    global _sentry
    dsn = config().get("sentry_dsn")
    if _sentry or not dsn:
        return
    try:
        import sentry_sdk
    except ImportError:
        return
    sentry_sdk.init(dsn=dsn, release=f"dronedirector@{__version__}",
                    environment="app" if getattr(sys, "frozen", False) else "dev",
                    data_collection=dict(user_info=False, stack_frame_variables=False),
                    server_name="mac",
                    before_send=_before_send, traces_sample_rate=0)
    sentry_sdk.set_user(dict(id=settings()["install_id"]))
    _sentry = True


def capture(exc):
    """Report an exception (only with the usage option on)."""
    if _sentry and on("usage"):
        import sentry_sdk
        sentry_sdk.capture_exception(exc)


def report_js(message, stack="", url=""):
    """An error from the page (window.onerror)."""
    if not (_sentry and on("usage")):
        return
    import sentry_sdk
    with sentry_sdk.new_scope() as scope:
        scope.set_tag("source", "page")
        scope.set_context("page", dict(stack=str(stack)[:8000], url=str(url)[:300]))
        sentry_sdk.capture_message(f"page: {str(message)[:300]}", level="error")


def feedback(text, email="", attach_log=True, log_file=None):
    """User feedback, sent right away (the user pressed Send). Returns the Sentry event id."""
    if not config().get("sentry_dsn"):
        raise RuntimeError("feedback is not available in this build")
    text = str(text).strip()
    if not text:
        raise RuntimeError("write something first")
    _init_sentry()
    import sentry_sdk
    _explicit.on = True
    try:
        with sentry_sdk.new_scope() as scope:
            scope.set_tag("kind", "feedback")
            scope.set_context("feedback", dict(message=text[:5000], email=str(email)[:200]))
            if attach_log and log_file and Path(log_file).exists():
                data = Path(log_file).read_bytes()[-200_000:]
                scope.add_attachment(bytes=_scrub(data.decode("utf-8", "replace")).encode(),
                                     filename="dronedirector.log", content_type="text/plain")
            eid = sentry_sdk.capture_message(f"Feedback: {text[:80]}", level="info")
        sentry_sdk.flush(10)
    finally:
        _explicit.on = False
    return eid


# --- cutting data ---------------------------------------------------------------------
def video_meta(clip):
    key = str(clip)
    if key not in _meta_cache:
        from .ffbin import FFPROBE
        m = {}
        try:
            out = subprocess.run(
                [FFPROBE, "-v", "error", "-select_streams", "v:0", "-of", "json", "-show_entries",
                 "stream=width,height,codec_name,color_transfer:format_tags", str(clip)],
                capture_output=True, text=True, timeout=30).stdout
            j = json.loads(out or "{}")
            st = (j.get("streams") or [{}])[0]
            tags = (j.get("format") or {}).get("tags") or {}
            m = dict(width=st.get("width"), height=st.get("height"), codec=st.get("codec_name"),
                     transfer=st.get("color_transfer"),
                     model=next((tags[t] for t in VIDEO_TAGS if tags.get(t)), None))
        except Exception:  # noqa: BLE001
            pass
        _meta_cache[key] = m
    return _meta_cache[key]


def _preset(params):
    from . import segment
    for name, vals in segment.PRESETS.items():
        full = {**segment.DEFAULTS, **vals}
        if all(abs(float(params.get(k, 0)) - float(v)) < 1e-9 for k, v in full.items()):
            return name
    if all(abs(float(params.get(k, 0)) - float(v)) < 1e-9 for k, v in segment.DEFAULTS.items()):
        return "balanced"
    return None


def _signals(cache_file, sample=False):
    import numpy as np
    z = np.load(cache_file)
    out = dict(n=int(len(z["dx"])), dtype="float32-le", encoding="base64")
    for k in SIGNALS:
        a = np.asarray(z[k], dtype="<f4")
        out[k] = ("[" + ", ".join(f"{x:.4g}" for x in a[:4]) + ", …]") if sample \
            else base64.b64encode(a.tobytes()).decode()
    return out


def cuts_payload(project, trigger="export", sample=False):
    """What a cutting-data upload contains (sample=True: signals shortened, for showing)."""
    plan = project.plan or project.compute(save=False)
    clips = []
    files = {project.key(c): c for c in project.clips()}
    for idx, c in enumerate(plan["clips"]):
        if not c.get("analyzed") or c["stem"] not in files:
            continue
        f = files[c["stem"]]
        clips.append(dict(
            idx=idx, fps=c["fps"], duration=c["duration"], video=video_meta(f),
            edits=c["edits"],
            markers=[{k: v for k, v in m.items() if k != "id"} for m in c["markers"]],
            pieces=[{k: v for k, v in s.items() if k not in ("id", "name", "pin")}
                    for s in c["segments"]],
            signals=_signals(project.cache_file(f), sample)))
    ex = project.export
    return dict(schema=1, upload_id=str(uuid.uuid4()), install_id=settings()["install_id"],
                folder_id=project.folder_id,
                created=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                trigger=trigger,
                app=dict(version=__version__, analysis=analyze.VERSION, os=f"macOS {platform.mac_ver()[0]}",
                         arch=platform.machine()),
                params=plan["params"], preset=_preset(plan["params"]),
                export=dict(codec=ex["codec"], encoder=ex["encoder"], bitrate=ex["bitrate"]),
                clips=clips)


def _outbox():
    d = recent.support_dir() / "outbox"
    d.mkdir(exist_ok=True)
    return d


def _send_upload(body, timeout=60):
    """HTTP status of the upload; raises only when the server was not reached."""
    c = config()
    try:
        code, _ = _post(c["upload_url"], body, {"Content-Type": "application/json",
                                                "Content-Encoding": "gzip",
                                                "X-DD-Key": c["upload_key"]}, timeout=timeout)
        return code
    except urllib.error.HTTPError as e:
        return e.code


def _retry_later(code):
    return code == 429 or code >= 500


def _upload(project, trigger, timeout=60):
    """Build, dedupe and send one upload; a failure that may pass leaves it in the outbox."""
    try:
        p = cuts_payload(project, trigger)
        if not p["clips"]:
            return
        core = {k: v for k, v in p.items() if k not in ("upload_id", "created", "trigger")}
        digest = hashlib.sha256(json.dumps(core, sort_keys=True).encode()).hexdigest()
        if settings()["uploads"].get(project.folder_id) == digest:
            return
        body = gzip.compress(json.dumps(p, separators=(",", ":")).encode())
        try:
            code = _send_upload(body, timeout)
        except Exception as e:  # noqa: BLE001
            code, why = None, str(e)
        if code is None or _retry_later(code):
            (_outbox() / f"{p['upload_id']}.json.gz").write_bytes(body)
            print(f"telemetry: upload failed ({code or why}), kept for later", flush=True)
            return
        print(f"telemetry: cutting data upload ({trigger}): {len(body) // 1024} KB, HTTP {code}",
              flush=True)
        if code >= 300:
            return
        with _lock:
            settings()["uploads"][project.folder_id] = digest
            _save()
        return True
    except Exception as e:  # noqa: BLE001
        print(f"telemetry: upload skipped: {e}", flush=True)
        capture(e)


def upload_folder(project, trigger="export"):
    """Upload the folder's cutting data in the background if the option is on and it changed."""
    if not on("data"):
        return

    def run():
        if _upload(project, trigger):
            flush_outbox()
    _bg(run)


def worked_on(project):
    """Did the user do anything worth sending in this folder: corrections or an export?"""
    plan = project.plan or {}
    return any(any(e.values()) for e in project.edits.values()) or \
        bool((plan.get("summary") or {}).get("exported"))


def on_close(project, timeout=8):
    """The window closed: send what changed since the last upload (waits at most ~timeout s;
    if the server is slow or offline the upload stays in the outbox for the next start)."""
    if project is not None and on("data") and worked_on(project) and disk.reachable(project.folder):
        _upload(project, "close", timeout)
    if _sentry:
        import sentry_sdk
        sentry_sdk.flush(2)


def flush_outbox():
    if not on("data"):
        return
    files = sorted(_outbox().glob("*.json.gz"), key=lambda f: f.stat().st_mtime)
    for f in files[:-OUTBOX_MAX]:
        f.unlink(missing_ok=True)
    for f in files[-OUTBOX_MAX:]:
        try:
            code = _send_upload(f.read_bytes())
        except Exception:  # noqa: BLE001
            return          # offline: try again next time
        if _retry_later(code):
            return
        f.unlink(missing_ok=True)


# --- app lifecycle ----------------------------------------------------------------------
def start(gui=False):
    """Called once when the app starts."""
    settings()
    if on("usage"):
        _init_sentry()
    event("app_open", gui=int(gui))
    if on("data"):
        _bg(flush_outbox)
