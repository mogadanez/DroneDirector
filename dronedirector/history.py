"""Change log of a folder's cutting params and edits, for undo / redo.

Each entry holds the state after a change: {t, label, stem, state: {params, edits}}; the first
one is the state when the log started. pos is the entry the plan is at now: undo goes to
pos - 1, redo to pos + 1, a new change drops the entries after pos. Export settings and the
subfolders option are settings, not edits: they are not logged.
"""
import copy
import json
import re
import time
from pathlib import Path

from . import segment

MAX = 200


def short(stem):
    """Clip number of a DJI name (as on the page), else the file name."""
    m = re.search(r"_(\d{8})(\d{6})_(\d{4})", stem)
    return m.group(3) if m else stem.rsplit("/", 1)[-1]


def _t(x):
    return f"{x['start']:.1f}–{x['end']:.1f} s"


def _num(v):
    return f"{v:g}"


def _params_change(a, b):
    changed = [k for k in b if b[k] != a.get(k)]
    if not changed:
        return None
    if all(b[k] == v for k, v in segment.DEFAULTS.items()):
        return "Default params"
    for name, vals in segment.PRESETS.items():
        if set(changed) <= set(vals) and all(b[k] == v for k, v in vals.items()):
            return f"Preset: {segment.PRESET_INFO[name][0]}"
    parts = []
    for k in changed:
        if k in segment.SWITCHES:
            parts.append(f"{segment.SWITCHES[k]} {'on' if b[k] else 'off'}")
        else:
            parts.append(f"{k} {_num(a.get(k, 0))} → {_num(b[k])}")
    return ", ".join(parts[:3]) + (f" and {len(parts) - 3} more" if len(parts) > 3 else "")


def _clip_change(a, b):
    """What changed in one clip's edits, in words."""
    if not (b["allow"] or b["pinned"] or b["excluded"]) and (a["allow"] or a["pinned"] or a["excluded"]) \
            and (a.get("preset") == b.get("preset") or not b.get("preset")):
        return "reset clip edits"
    out = []
    if a.get("preset") != b.get("preset"):
        p = b.get("preset")
        out.append(f"clip preset {segment.PRESET_INFO[p][0] if p in segment.PRESET_INFO else 'folder'}")
    tname = lambda x: segment.TYPES.get(x.get("type"), {}).get("name", x.get("type", "marker")).lower()
    out += [f"allowed {tname(x)} at {x['start']:.1f} s" for x in b["allow"] if x not in a["allow"]]
    out += [f"cut again at {tname(x)} {x['start']:.1f} s" for x in a["allow"] if x not in b["allow"]]
    pa, pb = a["pinned"], b["pinned"]
    if len(pa) == len(pb):
        out += [f"bounds {_t(x)} → {_t(y)}" for x, y in zip(pa, pb) if x != y]
    else:
        out += [f"manual piece {_t(x)}" for x in pb if x not in pa]
        out += [f"removed manual piece {_t(x)}" for x in pa if x not in pb]
    out += [f"do not export {_t(x)}" for x in b["excluded"] if x not in a["excluded"]]
    out += [f"export {_t(x)} again" for x in a["excluded"] if x not in b["excluded"]]
    return ", ".join(out[:3]) + (f" and {len(out) - 3} more" if len(out) > 3 else "") or "edits"


def describe(a, b):
    """(label, stem of the clip it is about or None) of the change from state a to state b."""
    from .project import empty_edits
    parts, stem = [], None
    p = _params_change(a["params"], b["params"])
    if p:
        parts.append(p)
    ea, eb = a["edits"], b["edits"]
    diff = sorted(k for k in set(ea) | set(eb) if ea.get(k, empty_edits()) != eb.get(k, empty_edits()))
    if len(diff) == 1:
        stem = diff[0]
        parts.append(f"{short(stem)}: {_clip_change(ea.get(stem, empty_edits()), eb.get(stem, empty_edits()))}")
    elif diff:
        cleared = all(not any(eb.get(k, empty_edits()).values()) for k in diff)
        parts.append(f"{'Reset edits' if cleared else 'Edits'} in {len(diff)} clips")
    return "; ".join(parts) or "Change", stem


class History:
    def __init__(self, path):
        self.path = Path(path)
        self.items, self.pos = [], -1
        try:
            d = json.loads(self.path.read_text())
            self.items, self.pos = d["items"], int(d["pos"])
            if not 0 <= self.pos < len(self.items):
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError):
            self.items, self.pos = [], -1

    def raw(self):
        return dict(pos=self.pos, items=self.items)

    def current(self):
        return self.items[self.pos]["state"] if self.items else None

    def start(self, state):
        """Called on open: log the plan's state when the log is new or the plan changed elsewhere."""
        if not self.items:
            self._add(state, "Opened", None)
        elif self.current() != state:
            self._add(state, "Changed outside DroneDirector", None)

    def record(self, before, after):
        if before == after:
            return
        label, stem = describe(before, after)
        self._add(after, label, stem)

    def _add(self, state, label, stem):
        self.items = self.items[:self.pos + 1]
        self.items.append(dict(t=time.time(), label=label, stem=stem, state=copy.deepcopy(state)))
        if len(self.items) > MAX:
            self.items = self.items[-MAX:]
        self.pos = len(self.items) - 1
        self.save()

    def put_before(self, t, label, state):
        """An entry one step before the current one: undo goes to it."""
        self.items.insert(self.pos, dict(t=t, label=label, stem=None, state=copy.deepcopy(state)))
        self.pos += 1
        self.save()

    def go(self, pos):
        """The state at entry pos and the entry that says what changed (undone or redone)."""
        if not self.items or not 0 <= pos < len(self.items) or pos == self.pos:
            return None, None
        what = self.items[max(pos, self.pos)]
        self.pos = pos
        self.save()
        return copy.deepcopy(self.items[pos]["state"]), what

    def view(self):
        return dict(pos=self.pos, items=[dict(t=round(x["t"]), label=x["label"], stem=x["stem"])
                                         for x in self.items])

    def save(self):
        try:
            self.path.parent.mkdir(exist_ok=True)       # not its parents: a project folder that went away
                                                        # must not come back empty
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(pos=self.pos, items=self.items), ensure_ascii=False))
            tmp.replace(self.path)
        except OSError:
            pass                                    # a read-only folder: undo still works this session
