"""A project is a folder of clips. The cutting plan is one JSON (output, and input of the next run).

<folder>/dronedirector.json         plan: params, edits, markers, pieces; folder_id (random,
                                    groups this folder's cutting-data uploads, see telemetry.py)
<folder>/.dronedirector/cache/      camera motion (npz)
<folder>/.dronedirector/proxy/      light copies for the page player
<folder>/.dronedirector/luts/       display LUT of the player proxies and previews
<folder>/.dronedirector/flight/     raw flight data of the clips (flight.py)
<folder>/cuts/                      export: <clip>_NN.mp4, segments.csv, _preview/

subfolders (plan, default off): clips are also read from subfolders (not hidden ones, not the
export folder, not folders with a segments.csv). A clip is keyed by its path from the folder
without the extension ("day1/DJI_0001_D"); a top-level clip by its name, as before.

User edits per clip (clips[].edits):
  allow    [{type, start, end}]  whitelisted markers: that detector does not cut here
  pinned   [{start, end, from?}] manual pieces (moved bounds / added), used as they are;
                                 from = [start, end] of the piece they were made from: that time
                                 stays theirs (a trimmed-off part does not come back), and an auto
                                 piece touching them outside it joins them (one piece, one file)
  excluded [{start, end}]        auto pieces not to export
  preset   strict|balanced|lenient|null   this clip's detector thresholds (null: the folder's)

"edited" in the plan is the time of the last change of params, edits or export settings (versions.py).

Offline: when the footage is away, a project can be opened from the copy library.py keeps on this
computer. Everything but analysis and export works; the changes go to that copy and are brought to the
folder when it is back.
"""
import copy
import json
import os
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from . import analyze, disk, segment, versions
from .history import History
from .export import read_csv, row_matches, starts_late, valid_bitrate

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


def is_clip(f):
    return f.suffix.lower() in VIDEO_EXT and not f.name.startswith(".")


def find_clips(folder, subfolders=False, skip=()):
    """Clips of a folder (and of its subfolders): sorted by their path from the folder."""
    folder = Path(folder)
    if not subfolders:
        return sorted(f for f in folder.iterdir() if f.is_file() and is_clip(f))
    skip = {Path(x).resolve() for x in skip}
    found = []

    def failed(e):                  # a folder without permission is skipped; a lost disk must not
        if not isinstance(e, PermissionError):          # look like a folder without clips
            raise e
    for root, dirs, files in os.walk(folder, onerror=failed):
        r = Path(root)
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "_"))
                         and (r / d).resolve() not in skip and not (r / d / "segments.csv").exists())
        found += [r / f for f in files if is_clip(Path(f))]
    return sorted(found, key=lambda f: f.relative_to(folder).as_posix())


class Project:
    def __init__(self, folder, plan_path=None, reset=False, offline=None):
        """offline: folder with the copy kept on this computer; the footage folder is not touched."""
        self.offline = Path(offline) if offline else None
        self.folder = Path(folder) if offline else Path(folder).expanduser().resolve()
        self.ws = self.offline or self.folder / ".dronedirector"
        self.plan_path = Path(plan_path).expanduser().resolve() if plan_path else \
            (self.offline or self.folder) / PLAN_NAME
        self.keeper = None          # called with this project after each save (library.py)
        self.lock = threading.RLock()
        self.params = dict(segment.DEFAULTS)
        self.export = dict(EXPORT_DEFAULTS)
        self.edits = {}
        self._sig = {}
        self.plan = None
        self.stale = False          # the plan is older than the edits: the disk was not reachable
        self.unsaved = None         # why the plan could not be written, or None
        self.new_rows = {}          # exported pieces not in segments.csv yet (it could not be written)
        self.proxy_errors = {}      # {key: why its player proxy could not be made}
        self.folder_id = None
        self.subfolders = False
        self._files = []            # clips the plan knows (offline: all there is to know)
        self.edited = None
        saved = None
        if self.plan_path.exists() and not reset:
            saved = json.loads(self.plan_path.read_text())
            self._load(saved)
        self._file_id = self.folder_id      # the id in the plan file; library.py may give a copy a new one
        self.folder_id = self.folder_id or str(uuid.uuid4())
        if not self.subfolders and not self.clips():     # clips only in subfolders: read them
            self.subfolders = bool(find_clips(self.folder, True, (self.ws, self.out)))
        hist = self.ws / "history.json" if self.plan_path.name == PLAN_NAME and \
            self.plan_path.parent in (self.folder, self.offline) \
            else self.plan_path.with_name(f"{self.plan_path.stem}.history.json")
        self.history = History(hist)
        self.edited = versions.stamp(saved, self.history.raw(), self.plan_path) if saved else time.time()
        self.history.start(self.state())

    # --- paths -----------------------------------------------------------------
    @property
    def out(self):
        o = Path(self.export["out"]).expanduser()
        return o if o.is_absolute() else self.folder / o

    def key(self, clip):
        """A clip's id in the plan: its path from the folder without the extension."""
        return Path(clip).relative_to(self.folder).with_suffix("").as_posix()

    def cache_file(self, clip):
        return self.ws / "cache" / f"{self.key(clip)}.v{analyze.VERSION}.npz"

    def proxy_file(self, clip):
        """Player proxy of a clip (a path, or its key)."""
        key = clip if isinstance(clip, str) else self.key(clip)
        return self.ws / "proxy" / f"{key}.mp4"

    def flight_file(self, clip):
        """What is known about the flight data of a clip; the data itself is next to it (flight.py)."""
        return self.ws / "flight" / f"{self.key(clip)}.json"

    def preview_file(self, name):
        return (self.offline or self.out) / "_preview" / name

    def clips(self):
        if self.offline:
            return [self.folder / f for f in self._files]
        return find_clips(self.folder, self.subfolders, (self.ws, self.out))

    def clip_by_stem(self, stem):
        for c in self.clips():
            if self.key(c) == stem:
                return c
        raise KeyError(stem)

    def bases(self, clips=None):
        """{key: base of its piece names}. Pieces of all clips go to one folder: a name that is
        in more than one subfolder gets the subfolder path in front."""
        keys = [self.key(c) for c in (clips if clips is not None else self.clips())]
        names = [k.rsplit("/", 1)[-1] for k in keys]
        return {k: piece_base(n if names.count(n) == 1 else k.replace("/", "_"))
                for k, n in zip(keys, names)}

    # --- load / save -----------------------------------------------------------
    def _load(self, data):
        self.folder_id = data.get("folder_id")
        self.subfolders = bool(data.get("subfolders", False))
        saved = data.get("params", {})
        self.params.update({k: float(v) for k, v in saved.items() if k in segment.DEFAULTS})
        if "drift_on" not in saved:     # plans before the switches: drift was on when a value > 0
            self.params["drift_on"] = float(bool(saved.get("drift") or saved.get("speed_drift")))
        self.export.update({k: v for k, v in data.get("export", {}).items() if k in EXPORT_DEFAULTS})
        if self.export["encoder"] == "x265":     # old name of the software encoder
            self.export["encoder"] = "sw"
        self._files = [c["file"] for c in data.get("clips", [])]
        for c in data.get("clips", []):
            e = empty_edits()
            e.update({k: v for k, v in (c.get("edits") or {}).items() if k in e})
            if e["preset"] not in segment.PRESETS:
                e["preset"] = None
            if any(e.values()):
                self.edits[c["stem"]] = e

    # --- change log (undo / redo) -------------------------------------------------
    def state(self):
        """What undo restores: the cutting params and the edits."""
        return dict(params=dict(self.params),
                    edits={k: copy.deepcopy(v) for k, v in sorted(self.edits.items()) if any(v.values())})

    def go(self, pos):
        """Back (or forward) to entry pos of the change log; the entry undone / redone, or None."""
        with self.lock:
            st, what = self.history.go(pos)
            if st is None:
                return None
            self.params = dict(segment.DEFAULTS)
            self.params.update(st["params"])
            self.edits = st["edits"]
            self.edited = time.time()
            self.compute()
            return dict(label=what["label"], stem=what["stem"])

    def apply(self, data):
        """Edits from the page: {params?, export?, edits?: {stem: edits}, subfolders?}."""
        with self.lock:
            before, settings = self.state(), (dict(self.export), self.subfolders)
            if "subfolders" in data:
                self.subfolders = bool(data["subfolders"])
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
            self.history.record(before, self.state())
            if (before, settings) != (self.state(), (dict(self.export), self.subfolders)):
                self.edited = time.time()
            return self.compute()

    # --- computation -----------------------------------------------------------
    def signals(self, clip):
        f = self.cache_file(clip)
        if not analyze.usable(f):
            return None
        key = (str(f), f.stat().st_mtime)
        if self._sig.get(str(f), (None,))[0] != key:
            v, inl, fps, dur = segment.load(f)
            self._sig[str(f)] = (key, segment.signals(v, inl, fps), fps, dur)
        return self._sig[str(f)][1:]

    def clip_plan(self, clip, edits, params=None, pbase=None):
        p = params or self.params
        if edits.get("preset") in segment.PRESETS:      # per-clip preset over the folder's thresholds
            p = {**p, **segment.PRESETS[edits["preset"]]}
        key = self.key(clip)
        pbase = pbase or self.bases()[key]
        sig = self.signals(clip)
        if sig is None:
            return dict(stem=key, file=clip.relative_to(self.folder).as_posix(), base=pbase,
                        analyzed=False, edits=edits, markers=[], segments=[])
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
            a = min(max(0, int(round(start * fps))), n_fr - 1)      # a piece may lie past the end of a
            b = max(a + 1, min(n_fr, int(round(end * fps))))        # clip that was replaced by a shorter one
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
                s["name"] = f"{pbase}_{n:02d}"
            s["id"] = f"{key}@{s['start']:.2f}"
        return dict(stem=key, file=clip.relative_to(self.folder).as_posix(), base=pbase,
                    analyzed=True, fps=round(fps, 3),
                    duration=round(dur, 2), edits=edits, markers=markers, segments=segs,
                    curve=[round(float(x), 4) for x in sg["speed"][::max(1, int(fps / 5))]])

    def exported_rows(self):
        return {**read_csv((self.offline or self.out) / "segments.csv"), **self.new_rows}

    def current(self):
        """The plan for the page. When the disk went away: the last known one, brought up to date
        (and saved) once the disk is back."""
        if self.plan is None:
            return self.compute()
        if (self.stale or self.unsaved) and disk.reachable(self.offline or self.folder):
            try:
                self.compute()
            except OSError:
                pass
        return self.plan

    def disk_state(self):
        """What the page says about the disk: None, or {message, offline?}."""
        if self.offline:
            return dict(offline=True, message=f"Offline: the footage is not reachable ({self.folder}). You can "
                        "review and edit; export and analysis need the footage.")
        gone = disk.missing([self.folder])
        if gone:
            return dict(message=f"The disk is not reachable: {gone}. Reconnect it and press Retry. "
                                "Until then the page shows the last known state.")
        if self.unsaved:
            return dict(message=f"Your last changes are not saved: {self.unsaved}")
        return None

    def compute(self, save=True):
        try:
            return self._compute(save)
        except OSError:
            self.stale = True
            raise

    def _compute(self, save):
        with self.lock:
            rows = self.exported_rows()
            clips, files = [], self.clips()
            bases = self.bases(files)
            for c in files:
                key = self.key(c)
                cp = self.clip_plan(c, self.edits.get(key) or empty_edits(), pbase=bases[key])
                cp["proxy"] = self.proxy_file(c).exists()
                for s in cp["segments"]:
                    s["exported"] = row_matches(rows.get(f"{s.get('name')}.mp4"), s, self.export["codec"],
                                                None if self.offline else self.out) \
                        and (bool(self.offline) or not starts_late(self.out / f"{s['name']}.mp4"))
                clips.append(cp)
            on = [s for c in clips for s in c["segments"] if s["enabled"]]
            self.plan = dict(
                version=VERSION, tool="DroneDirector", folder_id=self.folder_id, edited=self.edited,
                computed=datetime.now().isoformat(timespec="seconds"),
                folder=str(self.folder), subfolders=self.subfolders,
                params=self.params, export=self.export,
                summary=dict(clips=len(clips), pieces=len(on),
                             seconds=round(sum(s["dur"] for s in on), 1),
                             exported=sum(s["exported"] for s in on),
                             markers=sum(not m.get("off") for c in clips for m in c["markers"])),
                clips=clips)
            self.stale = False
            if save:
                try:
                    self.save()
                    self.unsaved = None
                except OSError as e:
                    self.unsaved = e.strerror or str(e)
                    print(f"the plan is not saved: {e}", flush=True)
                if self.keeper:
                    self.keeper(self)
            return self.plan

    def save(self):
        try:
            there = json.loads(self.plan_path.read_text(encoding="utf-8")).get("folder_id")
        except (FileNotFoundError, NotADirectoryError, ValueError, AttributeError):
            there = None
        if there and there not in (self.folder_id, self._file_id):      # another disk with the same name
            raise OSError(f"another project is in {self.folder} now")
        disk.replace_text(self.plan_path, json.dumps(self.plan, ensure_ascii=False, indent=1))
        self._file_id = self.folder_id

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

