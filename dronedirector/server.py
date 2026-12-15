"""Local server for the moderation page (127.0.0.1 only)."""
import json
import mimetypes
import re
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import ffbin, jobs, segment
from .project import EXPORT_DEFAULTS

WEB = Path(__file__).resolve().parent / "web"


class App:
    def __init__(self, project):
        self.project = project
        self.job = None
        self.lock = threading.Lock()

    def meta(self):
        return dict(defaults=segment.DEFAULTS, export_defaults=EXPORT_DEFAULTS,
                    params=segment.PARAM_INFO, types=segment.TYPES,
                    presets=segment.PRESETS, preset_info=segment.PRESET_INFO,
                    plan_path=str(self.project.plan_path), out=str(self.project.out),
                    ffmpeg=ffbin.FFMPEG)

    def payload(self, plan=None):
        return dict(plan=plan or self.project.plan or self.project.compute(),
                    meta=self.meta(), job=self.job.state() if self.job else None)

    def start(self, kind, fn, *args):
        with self.lock:
            if self.job and self.job.running:
                raise RuntimeError(f"already running: {self.job.kind}")
            self.job = jobs.Job(kind, echo=True).run(fn, self.project, *args)
            return self.job.state()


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

        def do_GET(self):
            p = self.path.split("?")[0]
            try:
                if p == "/":
                    return self.file(WEB / "index.html")
                if p in ("/app.js", "/style.css", "/help.html"):
                    return self.file(WEB / p[1:])
                if p == "/api/plan":
                    return self.send(200, app.payload())
                if p == "/api/job":
                    return self.send(200, app.job.state() if app.job else None)
                m = re.fullmatch(r"/video/([\w.-]+)\.mp4", p)
                if m:
                    f = app.project.proxy_file(m.group(1))
                    if f.exists():
                        return self.file(f)
                    return self.send(404, dict(error="proxy is not ready yet"))
                m = re.fullmatch(r"/preview/([\w.-]+\.jpg)", p)
                if m and (app.project.out / "_preview" / m.group(1)).exists():
                    return self.file(app.project.out / "_preview" / m.group(1))
                self.send(404, dict(error="not found"))
            except Exception as e:  # noqa: BLE001
                self.send(500, dict(error=str(e)))

        def do_POST(self):
            p = self.path.split("?")[0]
            try:
                data = self.body()
                if p == "/api/plan":          # params and edits -> recompute and write the JSON
                    return self.send(200, app.payload(app.project.apply(data)))
                if p == "/api/whatif":
                    return self.send(200, app.project.whatif(data["stem"], data["marker"]))
                if p == "/api/export":
                    if data.get("export"):
                        app.project.apply(dict(export=data["export"]))
                    return self.send(200, app.start("export", jobs.export_all,
                                                    bool(data.get("force"))))
                if p == "/api/scan":
                    return self.send(200, app.start("scan", jobs.scan, True,
                                                    bool(data.get("force"))))
                self.send(404, dict(error="not found"))
            except RuntimeError as e:
                self.send(409, dict(error=str(e)))
            except Exception as e:  # noqa: BLE001
                self.send(500, dict(error=str(e)))

    return H


def serve(project, port=8765, open_browser=True):
    app = App(project)
    project.compute()
    missing = [c for c in project.clips()
               if not project.cache_file(c).exists() or not project.proxy_file(c).exists()]
    if missing:
        app.start("scan", jobs.scan, True, False)
    for p in range(port, port + 20):
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", p), make_handler(app))
            break
        except OSError:
            continue
    else:
        raise SystemExit("no free port")
    url = f"http://127.0.0.1:{httpd.server_port}/"
    print(f"DroneDirector: {url}  (plan: {project.plan_path}; Ctrl+C to quit)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
