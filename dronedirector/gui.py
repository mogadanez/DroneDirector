"""DroneDirector as a desktop app: the moderation page in a native window (pywebview, WKWebView).

The page server runs on a free 127.0.0.1 port inside this process. Closing the window stops
the server and any running ffmpeg. In the packaged app the output goes to
~/Library/Logs/DroneDirector/dronedirector.log.
"""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

LOG_DIR = Path.home() / "Library" / "Logs" / "DroneDirector"


def setup_logs():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    f = LOG_DIR / "dronedirector.log"
    if f.exists() and f.stat().st_size > 5_000_000:
        f.replace(LOG_DIR / "dronedirector.1.log")
    fh = open(f, "a", buffering=1, encoding="utf-8")   # noqa: SIM115 (lives as long as the app)
    sys.stdout = sys.stderr = fh
    print(f"\n=== DroneDirector {time.strftime('%Y-%m-%d %H:%M:%S')}  pid {os.getpid()}", flush=True)


def kill_children():
    """Stop ffmpeg processes started by this app (they are its direct children)."""
    subprocess.run(["pkill", "-TERM", "-P", str(os.getpid())], capture_output=True)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if getattr(sys, "frozen", False) or "--log" in argv:
        setup_logs()
    import webview

    from . import ffbin, recent, telemetry, updates
    from .project import Project
    from .server import App, make_server

    print(f"ffmpeg: {ffbin.FFMPEG}", flush=True)
    folder = next((a for a in argv if not a.startswith("-")), None)
    project = None
    if folder and Path(folder).is_dir() and recent.count_clips(folder):
        project = Project(folder)
        project.compute()
    app = App(project, gui=True)
    telemetry.start(gui=True)
    updates.start()
    httpd = make_server(app, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    app.autoscan()
    url = f"http://127.0.0.1:{httpd.server_port}/"
    print(f"page: {url}", flush=True)

    window = webview.create_window("DroneDirector", url, width=1480, height=940, min_size=(900, 600),
                                   background_color="#15171a", text_select=True)

    def picker(start=None):
        res = window.create_file_dialog(webview.FileDialog.FOLDER, directory=start or "")
        return res[0] if res else None
    app.picker = picker

    def file_picker(start=None, ext=None):
        types = (f"DaVinci grade still (*.{ext})",) if ext else ()
        res = window.create_file_dialog(webview.FileDialog.OPEN, directory=start or "", file_types=types)
        return res[0] if res else None
    app.file_picker = file_picker

    def on_closing():
        # ask before quitting only while an export or scan runs
        window.confirm_close = app.busy()
        return True
    window.events.closing += on_closing

    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    webview.start(localization={
        "global.quitConfirmation": "An export or scan is still running. Quit and stop it?",
        "global.quit": "Quit", "global.cancel": "Cancel"})
    # window closed
    print("window closed: stopping", flush=True)
    httpd.shutdown()
    kill_children()
    telemetry.on_close(app.project)
    os._exit(0)


if __name__ == "__main__":
    main()
