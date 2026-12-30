"""Local server for the moderation page (127.0.0.1 only)."""
import json
import mimetypes
import re
import socketserver
import threading
import time
import webbrowser
from urllib.parse import unquote
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import analyze, disk, export, ffbin, flight, jobs, recent, resolve, segment, telemetry, updates
from .project import EXPORT_DEFAULTS, Project

WEB = Path(__file__).resolve().parent / "web"


class NoFolder(RuntimeError):
    pass


class App:
    """State of the page server: the open folder (may be none: start screen) and the job."""

    def __init__(self, project=None, picker=None, gui=False):
        self.project = project
        self.picker = picker or recent.pick_folder_osascript
        self.file_picker = recent.pick_file_osascript
        self.gui = gui
        self.job = None
        self.lock = threading.Lock()
        if project:
            recent.add(project.folder)

    def meta(self):
        pr = self.project
        return dict(defaults=segment.DEFAULTS, export_defaults=EXPORT_DEFAULTS,
                    params=segment.PARAM_INFO, switches=segment.SWITCHES, types=segment.TYPES,
                    presets=segment.PRESETS, preset_info=segment.PRESET_INFO,
                    codecs=export.CODECS, gui=self.gui,
                    plan_path=str(pr.plan_path) if pr else None, out=str(pr.out) if pr else None,
                    ffmpeg=ffbin.FFMPEG, home=str(Path.home()))

    def need(self):
        if not self.project:
            raise NoFolder("no folder is open")
        return self.project

    def payload(self, plan=None):
        pr = self.project
        return dict(plan=(plan or pr.current()) if pr else None, recent=recent.load(),
                    disk=pr.disk_state() if pr else None,
                    proxy_errors=pr.proxy_errors if pr else {},
                    history=pr.history.view() if pr else None, resolve=resolve.state(), meta=self.meta(),
                    job=self.job.state() if self.job else None,
                    telemetry=telemetry.state(), update=updates.state())

    def busy(self):
        return bool(self.job and self.job.running)

    def open(self, folder):
        """Switch to another footage folder; refuses while a job runs."""
        f = Path(folder).expanduser()
        if not disk.reachable(f, 5):
            raise RuntimeError(f"no such folder, or its disk is not reachable: {f}")
        if recent.count_clips(f) == 0:
            raise RuntimeError(f"no .mp4 / .mov clips in {f}")
        with self.lock:
            if self.busy():
                raise RuntimeError(f"wait until {self.job.kind} finishes")
            pr = Project(f)
            pr.compute()
            self.project, self.job = pr, None
        recent.add(pr.folder)
        s = pr.plan["summary"]
        telemetry.event("folder_opened", clips=s["clips"], pieces=s["pieces"],
                        analyzed=sum(c["analyzed"] for c in pr.plan["clips"]))
        self.autoscan()

    def autoscan(self):
        """Analyze new clips, keep their flight data and make missing proxies in the background."""
        pr = self.project
        try:
            if pr and any(not analyze.usable(pr.cache_file(c)) or not pr.proxy_file(c).exists()
                          or not flight.kept(c, pr.flight_file(c)) for c in pr.clips()):
                self.start("scan", jobs.scan, True, False)
        except OSError as e:
            print(f"no scan, the disk is not reachable: {e}", flush=True)

    def start(self, kind, fn, *args):
        def body(job, pr, *a):
            t, err = time.time(), None
            try:
                fn(job, pr, *a)
            except Exception as e:
                err = e
                raise
            finally:
                job_done(kind, pr, time.time() - t, err)
        with self.lock:
            if self.job and self.job.running:
                raise RuntimeError(f"already running: {self.job.kind}")
            self.job = jobs.Job(kind, echo=True).run(body, self.need(), *args)
            return self.job.state()

    def apply(self, data):
        """Edits from the page, with usage events for what changed."""
        pr = self.need()
        old_p, old_x = dict(pr.params), dict(pr.export)
        def counts(stem):
            e = pr.edits.get(stem, {})
            return {k: len(v) for k, v in e.items() if isinstance(v, list)}, e.get("preset")
        old_e = {stem: counts(stem) for stem in (data.get("edits") or {})}
        old_sub = pr.subfolders
        plan = pr.apply(data)
        if pr.subfolders != old_sub:
            telemetry.event("subfolders", on=int(pr.subfolders))
            self.autoscan()
        changed = sorted(k for k in pr.params if pr.params[k] != old_p.get(k))
        if changed:
            telemetry.event("params_changed", names=",".join(changed)[:100], count=len(changed),
                            preset=telemetry._preset(pr.params) or "custom")
        if pr.export != old_x:
            telemetry.event("export_settings", codec=pr.export["codec"], encoder=pr.export["encoder"],
                            bitrate="source" if pr.export["bitrate"] == "source" else "fixed")
        for stem, (before, preset) in old_e.items():
            now, now_preset = counts(stem)
            for k, n in now.items():
                if n != before.get(k, 0):
                    telemetry.event("edit", kind=k, delta=n - before.get(k, 0))
            if now_preset != preset:
                telemetry.event("clip_preset", preset=now_preset or "folder")
        return plan

    def history(self, action, pos=None):
        """undo / redo / goto: the payload and what was undone or redone (None: nothing to do)."""
        pr = self.need()
        cur = pr.history.pos
        target = {"undo": cur - 1, "redo": cur + 1}.get(action, pos)
        what = pr.go(int(target)) if target is not None else None
        if what:
            telemetry.event("history", action=action, steps=abs(int(target) - cur))
        return dict(self.payload(), did=dict(action=action, **what) if what else None)


def job_done(kind, pr, elapsed, err):
    s = (pr.plan or {}).get("summary") or {}
    telemetry.event(f"{kind}_done", ok=int(err is None), seconds=round(elapsed),
                    clips=s.get("clips"), pieces=s.get("pieces"), exported=s.get("exported"),
                    video_min=round(s.get("seconds", 0) / 60, 1),
                    codec=pr.export["codec"] if kind == "export" else None,
                    encoder=pr.export["encoder"] if kind == "export" else None)
    if kind == "export" and err is None and s.get("exported"):
        telemetry.upload_folder(pr, "export")


def log_file():
    from .gui import LOG_DIR
    f = LOG_DIR / "dronedirector.log"
    return f if f.exists() else None


def make_handler(app):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json; charset=utf-8"):
            if not isinstance(body, (bytes, bytearray)):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def file(self, path):
            size = path.stat().st_size
            ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
            start, end = 0, size - 1
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:
                    start = size - int(m.group(2))
                end = min(end, size - 1)
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            with open(path, "rb") as f:
                f.seek(start)
                left = end - start + 1
                try:
                    while left > 0:
                        chunk = f.read(min(1 << 20, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        def failed(self, e):
            """500, or 503 without a report when the footage disk is away."""
            pr = app.project
            if isinstance(e, OSError) and pr and disk.missing([pr.folder]):
                return self.send(503, dict(error=f"the disk is not reachable: {pr.folder}", disk=True))
            if not isinstance(e, NoFolder):
                telemetry.capture(e)
            self.send(500, dict(error=str(e)))

        def do_GET(self):
            p = self.path.split("?")[0]
            try:
                if p == "/":
                    return self.file(WEB / "index.html")
                if p in ("/app.js", "/style.css", "/help.html", "/kofi.svg"):
                    return self.file(WEB / p[1:])
                if p == "/api/plan":
                    return self.send(200, app.payload())
                if p == "/api/job":
                    return self.send(200, app.job.state() if app.job else None)
                if p == "/api/update":
                    return self.send(200, updates.state())
                if p == "/api/telemetry/sample":    # what exactly would be sent
                    pr = app.project
                    return self.send(200, dict(
                        usage=dict(name="export_done", params=dict(
                            ok=1, seconds=212, clips=21, pieces=26, exported=26, video_min=8.6,
                            codec="h264", encoder="auto")),
                        data=telemetry.cuts_payload(pr, sample=True) if pr else None))
                m = re.fullmatch(r"/video/(.+)\.mp4", unquote(p))
                if m and "" not in m.group(1).split("/") and ".." not in m.group(1).split("/"):
                    f = app.need().proxy_file(m.group(1))
                    if f.exists():
                        return self.file(f)
                    return self.send(404, dict(error="proxy is not ready yet"))
                m = re.fullmatch(r"/preview/([\w.-]+\.jpg)", p)
                if m and app.project and (app.project.out / "_preview" / m.group(1)).exists():
                    return self.file(app.project.out / "_preview" / m.group(1))
                self.send(404, dict(error="not found"))
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:  # noqa: BLE001
                self.failed(e)

        def do_POST(self):
            p = self.path.split("?")[0]
            try:
                data = self.body()
                if p == "/api/pick":          # native folder dialog -> {folder: path | null}
                    start = data.get("start") or (str(app.project.folder.parent) if app.project else None)
                    return self.send(200, dict(folder=app.picker(start)))
                if p == "/api/open":
                    app.open(data["folder"])
                    return self.send(200, app.payload())
                if p == "/api/recent/remove":
                    recent.remove(data["folder"])
                    return self.send(200, dict(recent=recent.load()))
                if p == "/api/plan":          # params and edits -> recompute and write the JSON
                    return self.send(200, app.payload(app.apply(data)))
                if p == "/api/telemetry":     # consent from the start screen / settings
                    st = telemetry.set_consent(data.get("usage"), data.get("data"), data.get("updates"))
                    if data.get("updates"):
                        threading.Thread(target=updates.check, args=(True,), daemon=True).start()
                    return self.send(200, st)
                if p == "/api/feedback":
                    eid = telemetry.feedback(data.get("text", ""), data.get("email", ""),
                                             bool(data.get("log", True)), log_file())
                    return self.send(200, dict(id=eid))
                if p == "/api/error":         # window.onerror of the page
                    telemetry.report_js(data.get("message", ""), data.get("stack", ""),
                                        data.get("url", ""))
                    return self.send(200, {})
                if p in ("/api/undo", "/api/redo", "/api/history"):
                    return self.send(200, app.history(p.rsplit("/", 1)[1] if p != "/api/history" else "goto",
                                                      data.get("pos")))
                if p == "/api/whatif":
                    return self.send(200, app.need().whatif(data["stem"], data["marker"]))
                if p == "/api/export":
                    if data.get("export"):
                        app.need().apply(dict(export=data["export"]))
                    return self.send(200, app.start("export", jobs.export_all,
                                                    bool(data.get("force"))))
                if p == "/api/resolve/settings":
                    return self.send(200, dict(resolve.state(), settings=resolve.save_settings(data)))
                if p == "/api/resolve/pick":  # native file dialog for the grade template
                    s = resolve.settings()
                    start = str(Path(s["template"]).parent) if s["template"] else str(Path.home())
                    return self.send(200, dict(file=app.file_picker(start, "drx")))
                if p == "/api/resolve":
                    return self.send(200, app.start("resolve", resolve.prepare, data))
                if p == "/api/scan":
                    return self.send(200, app.start("scan", jobs.scan, True,
                                                    bool(data.get("force"))))
                self.send(404, dict(error="not found"))
            except RuntimeError as e:
                self.send(409, dict(error=str(e)))
            except Exception as e:  # noqa: BLE001
                self.failed(e)

    return H


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):
        # HTTPServer.server_bind resolves the host name (socket.getfqdn): a reverse DNS / mDNS
        # lookup that can hang for a long time inside an app. Not needed for 127.0.0.1.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def make_server(app, port=8765):
    """HTTP server on 127.0.0.1: the given port or the next free one (0: any free port)."""
    for p in ([0] if port == 0 else range(port, port + 20)):
        try:
            return Server(("127.0.0.1", p), make_handler(app))
        except OSError:
            continue
    raise SystemExit("no free port")


def serve(project, port=8765, open_browser=True):
    app = App(project)
    telemetry.start(gui=False)
    updates.start()
    if project:
        project.compute()
        app.autoscan()
    httpd = make_server(app, port)
    url = f"http://127.0.0.1:{httpd.server_port}/"
    print(f"DroneDirector: {url}  ({f'plan: {project.plan_path}' if project else 'no folder yet'}; "
          "Ctrl+C to quit)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
