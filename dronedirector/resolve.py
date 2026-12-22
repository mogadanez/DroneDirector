"""Prepare for DaVinci: the exported pieces in a DaVinci Resolve Studio project, graded, with
render jobs queued.

  - a new project (named after the folder), one timeline with every exported piece in plan order
  - optionally, each piece gets the grade of a .drx template (a still exported from Resolve's
    Gallery); without one the pieces come as they are, for grading in Resolve
  - one render job per piece, named as the piece, into <export folder>/graded; the jobs are only
    queued: render from the Deliver page after checking the grade

Needs DaVinci Resolve Studio with Preferences > System > General > External scripting = Local.
Resolve is started when it is not running. Settings (template, render format) are kept in the
app's support folder (resolve.json), the same for every footage folder.
"""
import importlib.machinery
import importlib.util
import json
import subprocess
import time
from pathlib import Path

from . import export

APP = Path("/Applications/DaVinci Resolve/DaVinci Resolve.app")
LIB = APP / "Contents/Libraries/Fusion/fusionscript.so"

# render presets shown on the page: key -> (label, Resolve format, Resolve codec, bitrate kind)
PRESETS = {
    "h264": ("H.264 MP4", "mp4", "H264", "h264"),
    "hevc": ("HEVC MP4", "mp4", "H265", "hevc"),
    "prores": ("ProRes 422 HQ MOV", "mov", "ProRes422HQ", None),
}
DEFAULTS = dict(template="", preset="h264", bitrate="source",
                color_tag="Same as Project", out="graded")


# --- settings --------------------------------------------------------------------
def _settings_file():
    from .recent import support_dir
    return support_dir() / "resolve.json"


def settings():
    s = dict(DEFAULTS)
    try:
        s.update({k: v for k, v in json.loads(_settings_file().read_text()).items() if k in DEFAULTS})
    except (OSError, ValueError, AttributeError):
        pass
    return s


def save_settings(upd):
    s = settings()
    s.update({k: v for k, v in upd.items() if k in DEFAULTS})
    if s["preset"] not in PRESETS:
        raise ValueError(f"unknown render preset {s['preset']!r}")
    s["bitrate"] = str(s["bitrate"]).strip() or "source"
    if not export.valid_bitrate(s["bitrate"]):
        raise ValueError(f"bitrate: 'source' or a number like 100M, not {s['bitrate']!r}")
    _settings_file().write_text(json.dumps(s, indent=1))
    return s


def state():
    return dict(installed=LIB.exists(), settings=settings(),
                presets={k: v[0] for k, v in PRESETS.items()})


# --- Resolve ---------------------------------------------------------------------
_module = None


def _fusionscript():
    global _module
    if _module is None:
        if not LIB.exists():
            raise RuntimeError("DaVinci Resolve is not installed in /Applications")
        loader = importlib.machinery.ExtensionFileLoader("fusionscript", str(LIB))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("fusionscript", loader))
        loader.exec_module(mod)
        _module = mod
    return _module


def _running():
    return subprocess.run(["pgrep", "-x", "Resolve"], capture_output=True).returncode == 0


def connect(job, wait=240):
    fs = _fusionscript()
    r = fs.scriptapp("Resolve")
    if r and r.GetProjectManager():
        return r
    if _running():
        # running but not answering: give it a moment (it may be starting), then explain
        for _ in range(10):
            time.sleep(2)
            r = fs.scriptapp("Resolve")
            if r and r.GetProjectManager():
                return r
        raise RuntimeError("DaVinci Resolve does not answer scripts: it needs Resolve Studio with "
                           "Preferences > System > General > External scripting using = Local")
    job.say("starting DaVinci Resolve…")
    subprocess.Popen(["open", "-a", str(APP)])
    t0 = time.time()
    while time.time() - t0 < wait:
        time.sleep(3)
        r = fs.scriptapp("Resolve")
        if r and r.GetProjectManager():
            time.sleep(2)                      # let it finish opening the project manager
            return r
    raise RuntimeError("DaVinci Resolve did not answer: it needs Resolve Studio with Preferences > "
                       "System > General > External scripting using = Local")


def _unique(pm, name):
    have = set(pm.GetProjectListInCurrentFolder() or [])
    n, i = name, 2
    while n in have:
        n, i = f"{name} {i}", i + 1
    return n


def _fps_setting(fps):
    for v in ("23.976", "24", "25", "29.97", "30", "47.952", "48", "50", "59.94", "60", "100", "119.88", "120"):
        if abs(float(v) - fps) < 0.01:
            return v
    return f"{fps:.3f}"


def pieces(project):
    """[(name, file, fps)] of the plan's exported pieces, in plan order."""
    plan = project.plan or project.compute()
    out = []
    for c in plan["clips"]:
        for s in c["segments"]:
            if s["enabled"] and s.get("exported"):
                out.append((s["name"], project.out / f"{s['name']}.mp4", c["fps"]))
    return out


def prepare(job, project, opts):
    """The job: project + timeline + grade + queued render jobs."""
    s = save_settings(opts)
    template = Path(s["template"]).expanduser() if s["template"] else None
    if template and not template.is_file():
        raise RuntimeError(f"the grade template is gone: {template}. Choose it again, or clear it")
    todo = pieces(project)
    if not todo:
        raise RuntimeError("no exported pieces: export first")
    missing = [n for n, f, _ in todo if not f.exists()]
    if missing:
        raise RuntimeError(f"exported files are missing: {', '.join(missing[:5])}: export again")
    label, fmt, codec, kind = PRESETS[s["preset"]]
    out_dir = Path(s["out"]).expanduser()
    out_dir = out_dir if out_dir.is_absolute() else project.out / out_dir
    job.total, job.unit = len(todo) * 2 + 2, "steps"

    resolve = connect(job)
    job.done += 1
    pm = resolve.GetProjectManager()
    if not pm.GetCurrentDatabase():         # started with the Project Manager open: no database yet
        dbs = pm.GetDatabaseList() or []
        if dbs:
            pm.SetCurrentDatabase(dbs[0])
    name = _unique(pm, project.folder.name)
    rp, end = pm.CreateProject(name), time.time() + 30
    while not rp and time.time() < end:     # just started, it can refuse for a while
        job.say("waiting for DaVinci Resolve… (close any dialog it shows)")
        time.sleep(3)
        rp = pm.CreateProject(name)
    if not rp:
        raise RuntimeError(f"Resolve could not create the project {name!r}: close any dialog in Resolve "
                           "and try again")
    rp.SetSetting("timelineFrameRate", _fps_setting(todo[0][2]))
    mp = rp.GetMediaPool()
    items = {Path(i.GetClipProperty("File Path")).name: i
             for i in mp.ImportMedia([str(f) for _, f, _ in todo]) or []}
    first = items.get(todo[0][1].name)
    res = (first.GetClipProperty("Resolution") if first else "") or "3840x2160"
    if "x" in res:
        w, h = res.split("x", 1)
        rp.SetSetting("timelineResolutionWidth", w.strip())
        rp.SetSetting("timelineResolutionHeight", h.strip())
    tl = mp.CreateEmptyTimeline(name)
    rp.SetCurrentTimeline(tl)
    order = [(n, f, items[f.name]) for n, f, _ in todo if f.name in items]
    added = mp.AppendToTimeline([it for _, _, it in order]) or []
    job.done += 1
    job.say(f"project {name!r}: {len(added)} of {len(todo)} pieces on the timeline")
    if len(added) != len(order):
        raise RuntimeError("Resolve did not put every piece on the timeline")

    if template:
        ok = 0
        for ti in added:
            for attempt in range(3):            # Resolve now and then refuses one; again works
                if ti.GetNodeGraph().ApplyGradeFromDRX(str(template), 0):
                    ok += 1
                    break
                time.sleep(0.5)
            job.done += 1
        job.say(f"grade {template.name}: applied to {ok} of {len(added)} pieces")
        if ok < len(added):
            raise RuntimeError("Resolve did not apply the template to every piece: is it a grade still "
                               "(.drx) exported from Resolve?")
    else:
        job.done += len(added)
        job.say("no grade template: the pieces are as exported, grade them in Resolve")

    out_dir.mkdir(parents=True, exist_ok=True)
    rp.SetCurrentRenderMode(1)
    if not rp.SetCurrentRenderFormatAndCodec(fmt, codec):
        raise RuntimeError(f"Resolve cannot render {label} here")
    queued = 0
    for (pname, f, _), ti in zip(order, added):
        rs = dict(SelectAllFrames=False, MarkIn=int(ti.GetStart()), MarkOut=int(ti.GetEnd()) - 1,
                  TargetDir=str(out_dir), CustomName=pname, UseUniqueFilenames=False,
                  ExportVideo=True, ExportAudio=False,
                  ColorSpaceTag=s["color_tag"], GammaTag=s["color_tag"])
        if kind:
            src_codec = export.source_video(f).get("codec_name")
            br = export.resolve_bitrate(f, kind, s["bitrate"], src_codec)
            rs["VideoQuality"] = int(float(br.rstrip("Mm")) * 1000)          # kbit/s
        if not rp.SetRenderSettings(rs) or not rp.AddRenderJob():
            raise RuntimeError(f"Resolve refused the render job for {pname}")
        queued += 1
        job.done += 1
    pm.SaveProject()
    resolve.OpenPage("deliver")
    job.say(f"Resolve project {name!r}: {queued} render jobs queued ({label}, colour tags: {s['color_tag']}) "
            f"to {out_dir}. Check the grade, then Render All on the Deliver page.")
