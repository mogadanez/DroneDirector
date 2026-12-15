"""A project is a folder of clips. The cutting plan is one JSON (output, and input of the next run).

<folder>/dronedirector.json         plan: params, edits, markers, pieces; folder_id (random,
                                    groups this folder's cutting-data uploads, see telemetry.py)
<folder>/.dronedirector/cache/      camera motion (npz)
<folder>/.dronedirector/proxy/      light copies for the page player
<folder>/.dronedirector/luts/       display LUT of the player proxies and previews
<folder>/cuts/                      export: <clip>_NN.mp4, segments.csv, _preview/

User edits per clip (clips[].edits):
  allow    [{type, start, end}]  whitelisted markers: that detector does not cut here
  pinned   [{start, end, from?}] manual pieces (moved bounds / added), used as they are;
                                 from = [start, end] of the piece they were made from: that time
                                 stays theirs (a trimmed-off part does not come back), and an auto
                                 piece touching them outside it joins them (one piece, one file)
  excluded [{start, end}]        auto pieces not to export
  preset   strict|balanced|lenient|null   this clip's detector thresholds (null: the folder's)
"""
import json
import threading
import uuid
from datetime import datetime
from pathlib import Path

from . import analyze, segment
from .export import read_csv, row_matches, valid_bitrate

VIDEO_EXT = {".mp4", ".mov"}
PLAN_NAME = "dronedirector.json"
VERSION = 1
EXPORT_DEFAULTS = dict(out="cuts", codec="source", encoder="auto", bitrate="source", crf=16, jobs=3)


def empty_edits():
    # preset: strict | balanced | lenient for this clip's detector thresholds, None = the folder's params
    return dict(allow=[], pinned=[], excluded=[], preset=None)


def overlap(a0, a1, b0, b1):
    return max(0.0, min(a1, b1) - max(a0, b0))


def pin_from(pin):
    """(start, end) of the piece a manual piece was made from, or None."""
    f = pin.get("from")
    if isinstance(f, (list, tuple)) and len(f) == 2 and all(isinstance(x, (int, float)) for x in f):
        return float(min(f)), float(max(f))
    return None


def piece_base(stem):
    return stem.removesuffix("_D")


class Project:
    def __init__(self, folder, plan_path=None, reset=False):
        self.folder = Path(folder).expanduser().resolve()
        self.ws = self.folder / ".dronedirector"
        self.plan_path = Path(plan_path).expanduser().resolve() if plan_path else self.folder / PLAN_NAME
        self.lock = threading.RLock()
        self.params = dict(segment.DEFAULTS)
        self.export = dict(EXPORT_DEFAULTS)
        self.edits = {}
        self._sig = {}
        self.plan = None
        self.folder_id = None
        if self.plan_path.exists() and not reset:
            self._load(json.loads(self.plan_path.read_text()))
        self.folder_id = self.folder_id or str(uuid.uuid4())

    # --- paths -----------------------------------------------------------------
    @property
    def out(self):
        o = Path(self.export["out"]).expanduser()
        return o if o.is_absolute() else self.folder / o

    def cache_file(self, clip):
        return self.ws / "cache" / f"{Path(clip).stem}.v{analyze.VERSION}.npz"

    def proxy_file(self, clip):
        return self.ws / "proxy" / f"{Path(clip).stem}.mp4"

    def clips(self):
        return sorted(f for f in self.folder.iterdir()
                      if f.suffix.lower() in VIDEO_EXT and not f.name.startswith("."))

    def clip_by_stem(self, stem):
        for c in self.clips():
            if c.stem == stem:
                return c
        raise KeyError(stem)

    # --- load / save -----------------------------------------------------------
    def _load(self, data):
        self.folder_id = data.get("folder_id")
        saved = data.get("params", {})
        self.params.update({k: float(v) for k, v in saved.items() if k in segment.DEFAULTS})
        if "drift_on" not in saved:     # plans before the switches: drift was on when a value > 0
            self.params["drift_on"] = float(bool(saved.get("drift") or saved.get("speed_drift")))
        self.export.update({k: v for k, v in data.get("export", {}).items() if k in EXPORT_DEFAULTS})
        if self.export["encoder"] == "x265":     # old name of the software encoder
            self.export["encoder"] = "sw"
        for c in data.get("clips", []):
            e = empty_edits()
            e.update({k: v for k, v in (c.get("edits") or {}).items() if k in e})
            if e["preset"] not in segment.PRESETS:
                e["preset"] = None
            if any(e.values()):
                self.edits[c["stem"]] = e

    def apply(self, data):
        """Edits from the page: {params?, export?, edits?: {stem: edits}}."""
        with self.lock:
            if "params" in data:
                self.params = dict(segment.DEFAULTS)
                self.params.update({k: float(v) for k, v in data["params"].items()
                                    if k in segment.DEFAULTS})
            if "export" in data:
                ex = dict(self.export)
                ex.update({k: v for k, v in data["export"].items() if k in EXPORT_DEFAULTS})
                ex["jobs"], ex["crf"] = int(ex["jobs"]), int(ex["crf"])
                ex["bitrate"] = str(ex["bitrate"]).strip() or "source"
                if not valid_bitrate(ex["bitrate"]):
                    raise ValueError(f"bitrate: 'source' or a number like 100M, not {ex['bitrate']!r}")
                self.export = ex
            for stem, e in (data.get("edits") or {}).items():
                ee = empty_edits()
                ee.update({k: v for k, v in e.items() if k in ee})
                if ee["preset"] not in segment.PRESETS:
                    ee["preset"] = None
                self.edits[stem] = ee
            return self.compute()

    # --- computation -----------------------------------------------------------
    def signals(self, clip):
        f = self.cache_file(clip)
        if not f.exists():
            return None
        key = (str(f), f.stat().st_mtime)
        if self._sig.get(clip.stem, (None,))[0] != key:
            v, inl, fps, dur = segment.load(f)
            self._sig[clip.stem] = (key, segment.signals(v, inl, fps), fps, dur)
        return self._sig[clip.stem][1:]

    def clip_plan(self, clip, edits, params=None):
        p = params or self.params
        if edits.get("preset") in segment.PRESETS:      # per-clip preset over the folder's thresholds
            p = {**p, **segment.PRESETS[edits["preset"]]}
        sig = self.signals(clip)
        if sig is None:
            return dict(stem=clip.stem, file=clip.name, analyzed=False, edits=edits,
                        markers=[], segments=[])
        sg, fps, dur = sig
        froms, base = [], None
        for pin in edits["pinned"]:
            f = pin_from(pin)
            if f is None:       # made before 0.1.6: the auto pieces it covers with no marker allowed
                if base is None:
                    base = segment.detect(sg, fps, p)[1]
                f = (pin["start"], pin["end"])
                for s in base:
                    if overlap(s["start"], s["end"], pin["start"], pin["end"]) > 0.3:
                        f = (min(f[0], s["start"]), max(f[1], s["end"]))
            froms.append((round(float(f[0]), 3), round(float(f[1]), 3)))
        taken = [(pin["start"], pin["end"]) for pin in edits["pinned"]] + froms
        markers, auto = segment.detect(sg, fps, p, edits["allow"], taken)
        n_fr = len(sg["speed"])

        def piece(start, end, **kw):
            a, b = max(0, int(round(start * fps))), min(n_fr, int(round(end * fps)))
            s, e = round(float(start), 3), round(float(end), 3)
            return dict(start=s, end=e, dur=round(e - s, 2), **kw, **segment.describe(sg, fps, a, b))

        excluded = lambda s: any(overlap(s["start"], s["end"], x["start"], x["end"]) >= 0.5 * s["dur"]
                                 for x in edits["excluded"])
        auto = [s for s in auto if s["end"] > s["start"]]
        segs = []
        for i, pin in enumerate(edits["pinned"]):
            start, end, joined = pin["start"], pin["end"], False
            touch = 2.0 / fps
            while True:                     # auto pieces touching it (outside its time) join it
                near = [s for s in auto if not excluded(s) and
                        (abs(s["start"] - end) <= touch or abs(s["end"] - start) <= touch)]
                if not near:
                    break
                for s in near:
                    auto.remove(s)
                    start, end = min(start, s["start"]), max(end, s["end"])
                joined = True
            segs.append(piece(start, end, status="ok", kind="pinned", pin=i, enabled=True,
                              origin=list(froms[i]), **({"joined": True} if joined else {})))
        for s in auto:                      # built around the manual pieces (taken)
            s["kind"] = "auto"
            s["enabled"] = s["status"] == "ok" and not excluded(s)
            segs.append(s)
        segs.sort(key=lambda s: s["start"])
        n = 0
        for s in segs:
            if s["enabled"]:
                n += 1
                s["name"] = f"{piece_base(clip.stem)}_{n:02d}"
            s["id"] = f"{clip.stem}@{s['start']:.2f}"
        return dict(stem=clip.stem, file=clip.name, analyzed=True, fps=round(fps, 3),
                    duration=round(dur, 2), edits=edits, markers=markers, segments=segs,
                    curve=[round(float(x), 4) for x in sg["speed"][::max(1, int(fps / 5))]])

    def exported_rows(self):
        return read_csv(self.out / "segments.csv")

    def compute(self, save=True):
        with self.lock:
            rows = self.exported_rows()
            clips = []
            for c in self.clips():
                cp = self.clip_plan(c, self.edits.get(c.stem) or empty_edits())
                cp["proxy"] = self.proxy_file(c).exists()
                for s in cp["segments"]:
                    s["exported"] = row_matches(rows.get(f"{s.get('name')}.mp4"), s,
                                                self.export["codec"], self.out)
                clips.append(cp)
            on = [s for c in clips for s in c["segments"] if s["enabled"]]
            self.plan = dict(
                version=VERSION, tool="DroneDirector", folder_id=self.folder_id,
                computed=datetime.now().isoformat(timespec="seconds"),
                folder=str(self.folder), params=self.params, export=self.export,
                summary=dict(clips=len(clips), pieces=len(on),
                             seconds=round(sum(s["dur"] for s in on), 1),
                             exported=sum(s["exported"] for s in on),
                             markers=sum(not m.get("off") for c in clips for m in c["markers"])),
                clips=clips)
            if save:
                self.save()
            return self.plan

    def save(self):
        tmp = self.plan_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.plan, ensure_ascii=False, indent=1))
        tmp.replace(self.plan_path)

    def whatif(self, stem, marker_id):
        """What changes if a marker is allowed (or disallowed again)."""
        with self.lock:
            clip = self.clip_by_stem(stem)
            edits = self.edits.get(stem) or empty_edits()
            cur = self.clip_plan(clip, edits)
            m = next((x for x in cur["markers"] if x["id"] == marker_id), None)
            if m is None:
                return dict(error="marker not found")
            e2 = json.loads(json.dumps(edits))
            if m["allowed"]:
                e2["allow"] = [x for x in e2["allow"] if not (
                    x["type"] == m["type"] and x["start"] < m["end"] + 0.05 and x["end"] > m["start"] - 0.05)]
            else:
                e2["allow"].append(dict(type=m["type"], start=m["start"], end=m["end"]))
            new = self.clip_plan(clip, e2)
            key = lambda s: (round(s["start"], 1), round(s["end"], 1))
            a = {key(s): s for s in cur["segments"] if s["enabled"]}
            b = {key(s): s for s in new["segments"] if s["enabled"]}
            # other markers at the same spot that still cut
            others = [x for x in cur["markers"] if x["id"] != m["id"] and not x["allowed"]
                      and x["start"] < m["end"] + segment.DEFAULTS["trim"]
                      and x["end"] > m["start"] - segment.DEFAULTS["trim"]]
            return dict(added=[b[k] for k in b if k not in a],
                        removed=[a[k] for k in a if k not in b],
                        blocking=others, allow=e2["allow"])

