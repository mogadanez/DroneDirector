"""DroneDirector: cut drone clips into homogeneous pieces for stock footage.

  dd scan [folder]     motion analysis + cutting -> <folder>/dronedirector.json (no export)
  dd ui [folder]       moderation page in the browser (no folder: start screen to pick one)
  dd app [folder]      the same page in a native window (needs pywebview)
  dd export [folder]   export pieces from the plan (including edits made on the page)
  dd cut [folder]      scan + export in one go

The plan (dronedirector.json) is both output and input: the next run takes its params
and edits (whitelisted markers, manual bounds, excluded pieces) and recomputes.
Command-line params override the plan's; --reset starts from scratch.
"""
import argparse
import sys
from pathlib import Path

from . import jobs, segment
from .project import Project


def add_common(sp, params=False):
    sp.add_argument("folder", nargs="?", default=".", help="folder with clips (default .)")
    sp.add_argument("--plan", help="plan file (default <folder>/dronedirector.json)")
    sp.add_argument("--reset", action="store_true", help="ignore the plan's params and edits")
    sp.add_argument("--subfolders", action=argparse.BooleanOptionalAction, default=None,
                    help="also read clips from subfolders (default: from the plan; on when the folder "
                         "itself has no clips)")
    if params:
        g = sp.add_argument_group("cutting params (default: from the plan)")
        g.add_argument("--preset", choices=list(segment.PRESETS),
                       help="strictness preset for detector thresholds; single flags below override it")
        for k, v in segment.DEFAULTS.items():
            grp, short, about = segment.PARAM_INFO[k]
            g.add_argument(f"--{k.replace('_', '-')}", type=float, default=None,
                           help=f"{grp}: {about} (default {v})")


def add_export(sp):
    sp.add_argument("--out", help="where to put pieces (default <folder>/cuts)")
    sp.add_argument("--jobs", type=int, help="parallel exports (3)")
    sp.add_argument("--codec", choices=["source", "h264", "hevc"],
                    help="source: the source's codec and bit depth (default), h264: H.264 8-bit, "
                         "hevc: HEVC 10-bit; colour is never changed")
    sp.add_argument("--encoder", choices=["auto", "vt", "sw", "x265"],
                    help="auto: hardware (VideoToolbox) when available, sw: x264 / x265")
    sp.add_argument("--bitrate", help="hardware encoder bitrate: source (default: from the source file, "
                                      "the same in the same codec, x1.7 from HEVC to H.264) or a number like 100M")
    sp.add_argument("--crf", type=int, help="x264 / x265 quality (16)")
    sp.add_argument("--force", action="store_true", help="re-export pieces that are already done")


def open_project(a):
    pr = Project(a.folder, a.plan, reset=a.reset)
    upd = {}
    if getattr(a, "subfolders", None) is not None:
        upd["subfolders"] = a.subfolders
    params = {k: getattr(a, k, None) for k in segment.DEFAULTS}
    preset = segment.PRESETS.get(getattr(a, "preset", None) or "", {})
    if preset or any(v is not None for v in params.values()):
        upd["params"] = {**pr.params, **preset, **{k: v for k, v in params.items() if v is not None}}
    ex = {k: getattr(a, k, None) for k in ("out", "jobs", "codec", "encoder", "bitrate", "crf")}
    if any(v is not None for v in ex.values()):
        upd["export"] = {k: v for k, v in ex.items() if v is not None}
    if upd:
        pr.apply(upd)
    return pr


def print_plan(plan):
    for c in plan["clips"]:
        on = [s for s in c["segments"] if s["enabled"]]
        mark = lambda s: ("✓" if s["exported"] else "") + ("✎" if s["kind"] == "pinned" else "")
        print(f"  {c['file']}: " + (", ".join(
            f"{s['start']:.1f}-{s['end']:.1f}{mark(s)}" for s in on) or "—"))
    s = plan["summary"]
    print(f"cutting: {s['pieces']} pieces, {s['seconds']:.0f} s of video ({s['exported']} exported), "
          f"{s['markers']} markers")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="dd", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("scan", help="analysis + cutting into the plan, no export")
    add_common(sp, params=True)
    sp.add_argument("--proxies", action="store_true", help="also make player proxies for the page")
    sp.add_argument("--force-analysis", action="store_true", help="redo motion analysis")
    sp = sub.add_parser("ui", help="moderation page")
    add_common(sp, params=True)
    sp.add_argument("--port", type=int, default=8765)
    sp.add_argument("--no-open", action="store_true", help="do not open the browser")
    sp = sub.add_parser("app", help="moderation page in a native window")
    sp.add_argument("folder", nargs="?", help="folder with clips (default: start screen)")
    sp = sub.add_parser("export", help="export from the plan")
    add_common(sp)
    add_export(sp)
    sp = sub.add_parser("cut", help="scan + export")
    add_common(sp, params=True)
    add_export(sp)
    sp.add_argument("--dry-run", action="store_true", help="only show the cuts")
    a = ap.parse_args(argv)

    if a.cmd == "app":
        from .gui import main as gui_main
        return gui_main([a.folder] if a.folder else [])
    if a.cmd == "ui" and a.folder == "." and not any(
            f.suffix.lower() in (".mp4", ".mov") for f in Path(".").iterdir()):
        from .server import serve
        return serve(None, a.port, not a.no_open)     # start screen: pick a folder on the page
    pr = open_project(a)
    if not pr.clips():
        sys.exit(f"no clips found in {pr.folder}")
    if a.cmd in ("scan", "cut"):
        jobs.Job("scan", echo=True).run(jobs.scan, pr, getattr(a, "proxies", False),
                                        getattr(a, "force_analysis", False), background=False)
        print_plan(pr.plan)
        print(f"plan: {pr.plan_path}")
        if a.cmd == "scan" or a.dry_run:
            return
    if a.cmd in ("export", "cut"):
        j = jobs.Job("export", echo=True).run(jobs.export_all, pr, a.force, background=False)
        sys.exit(1 if j.error else 0)
    if a.cmd == "ui":
        from .server import serve
        serve(pr, a.port, not a.no_open)
