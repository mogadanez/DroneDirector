"""Detectors and cutting into homogeneous pieces from the motion cache.

Motion is turned into the speed at which the frame edges move, in frame widths per second:
  v = (dx, dy, 0.5*rot, 0.5*logscale) * fps
Detectors (every firing is a marker on the timeline):
  jerk   - high-frequency part of v (shake, a stick or gimbal bump);
  change - motion change: the smoothed velocity changes noticeably within ~1 s;
  speed  - speed jump: speed changed by more than N times within 2 s;
  lost   - tracking lost (water / sky without detail) for over 0.5 s.
Frames under markers that are not allowed are bad; good stretches between them are candidates.
Shorter than min_len: "short" (not exported); longer than max_len: split (split marker).
An allowed (whitelisted) marker does not cut; all other thresholds stay the same.
A detector switched off (<type>_on = 0) still shows its markers, marked "off", but they do not cut.
"""
import numpy as np

DEFAULTS = dict(
    min_len=8.0,
    max_len=58.0,
    trim=0.25,
    jerk=0.020,
    jerk_rel=0.12,
    spike=3.0,
    spike_min=0.012,
    change=0.040,
    change_rel=0.60,
    speed_jump=1.6,
    speed_eps=0.004,
    speed_edge=3.0,
    drift=0.01,
    drift_rel=0.45,
    speed_drift=2.0,
    jerk_on=1,
    change_on=1,
    speed_on=1,
    drift_on=0,
)
# detector on/off switch of each params group (a checkbox in the group's title on the page)
SWITCHES = {"jerk_on": "Jerks", "change_on": "Motion change", "speed_on": "Speed", "drift_on": "Gradual drift"}

# group, label, explanation: for the page and --help
PARAM_INFO = {
    "min_len": ("Length", "min length, s", "Shorter pieces are not exported"),
    "max_len": ("Length", "max length, s", "Longer pieces are split into equal parts"),
    "trim": ("Length", "margin, s", "Margin kept away from a bad spot"),
    "jerk": ("Jerks", "threshold", "Absolute jerk threshold (RMS of the high-frequency part, frame widths/s)"),
    "jerk_rel": ("Jerks", "share of speed", "...or this share of speed: parallax noise grows with speed"),
    "spike": ("Jerks", "spike ×", "A jerk is a spike this many times above the 5 s background"),
    "spike_min": ("Jerks", "spike min", "...but not less than this"),
    "change": ("Motion change", "threshold", "Threshold for an abrupt motion change within 1 s (frame widths/s)"),
    "change_rel": ("Motion change", "share of speed", "...or this share of the current speed"),
    "speed_jump": ("Speed", "jump ×", "Speed changed by more than this factor within 2 s"),
    "speed_eps": ("Speed", "zero", "Near-zero speed (so hovering gives no false jumps)"),
    "speed_edge": ("Speed", "edge, s", "Acceleration at the start and braking at the end of a recording are not jumps"),
    "drift": ("Gradual drift", "direction", "Cut when direction drifts from the initial one by more than this (0: no)"),
    "drift_rel": ("Gradual drift", "share", "...or by this share of speed (~25°)"),
    "speed_drift": ("Gradual drift", "speed ×", "Cut when speed drifts from the initial one by more than N times (0: no)"),
    "jerk_on": ("Jerks", "on", "1: jerks cut, 0: off (markers shown, do not cut)"),
    "change_on": ("Motion change", "on", "1: motion changes cut, 0: off"),
    "speed_on": ("Speed", "on", "1: speed jumps cut, 0: off"),
    "drift_on": ("Gradual drift", "on", "1: gradual drift cuts, 0: off (default)"),
}

TYPES = {
    "jerk": dict(name="Jerk", params=["jerk", "jerk_rel", "spike", "spike_min"],
                 about="Shake or a sudden bump: fast oscillation on top of smooth motion."),
    "change": dict(name="Motion change", params=["change", "change_rel"],
                   about="Direction or kind of motion changes noticeably within ~1 s."),
    "speed": dict(name="Speed jump", params=["speed_jump", "speed_eps", "speed_edge"],
                  about="Speed rose or fell by more than speed_jump times within 2 s."),
    "lost": dict(name="Tracking lost", params=[],
                 about="Nothing to track for over 0.5 s (water, sky, fog): motion is unknown."),
    "split": dict(name="Length split", params=["max_len"],
                  about="A piece longer than max_len is split into equal parts."),
    "drift": dict(name="Gradual drift", params=["drift", "drift_rel", "speed_drift"],
                  about="Motion gradually drifted from the initial one (off by default: tick Gradual drift)."),
}

# Strictness presets: they set detector thresholds only; length params (min_len, max_len,
# trim) and gradual drift are left as they are. Balanced = the defaults. Calibrated on
# Air 3S HLG footage: strict ~25% less usable video, lenient ~15% more; all three keep the
# speed change at 26 s in clip 0442 as a cut (speed jump x1.76).
PRESETS = {
    "strict": dict(jerk=0.015, jerk_rel=0.09, spike=2.5, spike_min=0.009,
                   change=0.030, change_rel=0.45, speed_jump=1.4),
    "balanced": {k: DEFAULTS[k] for k in ("jerk", "jerk_rel", "spike", "spike_min",
                                          "change", "change_rel", "speed_jump")},
    "lenient": dict(jerk=0.028, jerk_rel=0.17, spike=4.0, spike_min=0.016,
                    change=0.055, change_rel=0.85, speed_jump=1.7),
}
PRESET_INFO = {
    "strict": ("Strict", "Only the calmest stretches: small shakes, turns and speed changes cut. "
                         "Fewer, cleaner pieces."),
    "balanced": ("Balanced", "The defaults: cuts clear jerks, turns and speed jumps, keeps gentle motion."),
    "lenient": ("Lenient", "Tolerates mild shake and softer turns: more and longer pieces, "
                           "check them on the page."),
}

MERGE_GAP = 0.5   # s: firings of one type closer than this make one marker


def smooth(x, n):
    n = max(1, int(n) | 1)
    k = np.hanning(n + 2)[1:-1]
    k /= k.sum()
    pad = n // 2
    xp = np.pad(x, ((pad, pad), (0, 0)), mode="edge")
    return np.stack([np.convolve(xp[:, i], k, mode="valid") for i in range(x.shape[1])], 1)


def fill_nan(a):
    a = a.copy()
    for i in range(a.shape[1]):
        col = a[:, i]
        bad = np.isnan(col)
        if bad.all():
            col[:] = 0
        elif bad.any():
            idx = np.arange(len(col))
            col[bad] = np.interp(idx[bad], idx[~bad], col[~bad])
    return a


def load(npz):
    z = np.load(npz)
    fps = float(z["fps"])
    v = np.stack([z["dx"], z["dy"], 0.5 * z["rot"], 0.5 * z["logs"]], 1) * fps
    return v, z["inl"], fps, float(z["duration"])


def signals(v, inl, fps):
    lost = np.isnan(v).any(1) | (inl < 20)
    vf = fill_nan(np.where(lost[:, None], np.nan, v))
    s_half = smooth(vf, fps * 0.5)              # remove high-frequency noise
    s_1 = smooth(vf, fps * 1.0)                 # the "intended" motion
    hf = vf - s_half
    jerk = np.sqrt(smooth(np.sum(hf ** 2, 1, keepdims=True), fps * 0.5)[:, 0])
    h = int(round(fps * 0.5))
    sp = np.pad(s_1, ((h, h), (0, 0)), mode="edge")
    change = np.linalg.norm(sp[2 * h:] - sp[:-2 * h], axis=1)   # over 1 s
    speed = np.linalg.norm(s_1, axis=1)
    w = int(fps * 5) | 1
    jp = np.pad(jerk, w // 2, mode="edge")
    jerk_bg = np.median(np.lib.stride_tricks.sliding_window_view(jp, w), axis=1)
    return dict(vf=vf, s=s_1, jerk=jerk, jerk_bg=jerk_bg, change=change, speed=speed,
                lost=lost, inl=inl)


def runs(mask):
    """[(start, end)) runs of True."""
    m = np.concatenate([[False], mask, [False]]).astype(int)
    d = np.diff(m)
    return list(zip(np.where(d == 1)[0], np.where(d == -1)[0]))


def merged_runs(mask, gap):
    out = []
    for a, b in runs(mask):
        if out and a - out[-1][1] <= gap:
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def label(s):
    """Rough description of camera motion from the mean velocity."""
    dx, dy, rot, zoom = s
    spd = np.linalg.norm(s)
    if spd < 0.006:
        return "static"
    parts = []
    comps = {"x": abs(dx), "y": abs(dy), "zoom": abs(zoom), "rot": abs(rot) * 0.4}
    order = sorted(comps, key=comps.get, reverse=True)
    for k in order[:2]:
        if comps[k] < 0.35 * comps[order[0]]:
            break
        if k == "x":
            parts.append("right" if dx < 0 else "left")    # image moves left -> camera moves right
        elif k == "y":
            parts.append("forward-tilt" if dy > 0 else "back-tilt")
        elif k == "zoom":
            parts.append("push-in" if zoom > 0 else "pull-out")
        else:
            parts.append("roll")
    return "+".join(parts) if parts else "slow"


def speed_ratio(speed, fps, eps):
    """How many times speed 1 s ahead differs from speed 1 s back."""
    h = int(round(fps))
    sp = np.pad(speed + eps, h, mode="edge")
    r = sp[2 * h:] / sp[:-2 * h]
    return np.maximum(r, 1 / r)


def detectors(sg, fps, p):
    """Raw firings per type: (mask, value, threshold) per frame."""
    n = len(sg["speed"])
    thr_jerk = np.minimum(np.maximum(p["jerk"], p["jerk_rel"] * sg["speed"]),
                          np.maximum(p["spike_min"], p["spike"] * sg["jerk_bg"]))
    thr_change = np.maximum(p["change"], p["change_rel"] * sg["speed"])
    sr = speed_ratio(sg["speed"], fps, p["speed_eps"])
    e = int(p["speed_edge"] * fps)
    sr[:e] = 1.0
    sr[max(n - e, 0):] = 1.0
    lost = np.zeros(n, bool)
    for a, b in runs(sg["lost"]):          # shorter than 0.5 s is tolerated (interpolated)
        if b - a > 0.5 * fps:
            lost[a:b] = True
    return {
        "jerk": (sg["jerk"] > thr_jerk, sg["jerk"], thr_jerk),
        "change": (sg["change"] > thr_change, sg["change"], thr_change),
        "speed": (sr > p["speed_jump"], sr, np.full(n, p["speed_jump"])),
        "lost": (lost, None, None),
    }


def overlaps(allow, typ, start, end, pad=0.05):
    return any(x["type"] == typ and x["start"] < end + pad and x["end"] > start - pad
               for x in allow)


def r2(x):
    return round(float(x), 2)


def describe(sg, fps, a, b):
    """Motion and jerk over frames [a, b)."""
    b = max(b, a + 1)
    return dict(motion=label(sg["s"][a:b].mean(0)),
                jerk=round(float(np.percentile(sg["jerk"][a:b], 95)), 4),
                speed=round(float(sg["speed"][a:b].mean()), 4))


def detect(sg, fps, p, allow=(), taken=()):
    """Markers and pieces of a clip. allow is the whitelist [{type, start, end}]; taken are
    [(start, end)] seconds held by manual pieces: auto pieces fill the time around them (with no
    margin at their edges), so allowing a marker next to a manual piece grows the auto piece
    up to it instead of losing it.

    Returns (markers, segments): segments are all candidates, status ok | short.
    """
    n = len(sg["speed"])
    held = np.zeros(n, bool)
    for t0, t1 in taken:
        held[max(0, int(round(t0 * fps))):min(n, int(round(t1 * fps)))] = True
    det = detectors(sg, fps, p)
    gap = int(MERGE_GAP * fps)
    markers, bad = [], np.zeros(n, bool)
    for typ, (mask, val, thr) in det.items():
        for a, b in merged_runs(mask, gap):
            m = dict(id=f"{typ}@{a / fps:.2f}", type=typ, start=r2(a / fps), end=r2(b / fps))
            if val is not None:
                ratio = val[a:b] / thr[a:b]
                i = a + int(np.argmax(ratio))
                m.update(peak=r2(i / fps), value=round(float(val[i]), 4),
                         threshold=round(float(thr[i]), 4), ratio=r2(ratio.max()))
                h = int(round(fps))
                m.update(speed_before=round(float(sg["speed"][max(i - h, 0)]), 4),
                         speed_after=round(float(sg["speed"][min(i + h, n - 1)]), 4))
            else:
                m.update(peak=r2((a + b) / 2 / fps), value=r2((b - a) / fps), threshold=0.5,
                         ratio=r2((b - a) / fps / 0.5))
            m["allowed"] = overlaps(allow, typ, m["start"], m["end"])
            m["off"] = not p.get(f"{typ}_on", 1)
            if not m["allowed"] and not m["off"]:
                bad[a:b] |= mask[a:b]
            markers.append(m)

    trim = int(round(p["trim"] * fps))
    pieces = []
    for a, b in runs(~(bad | held)):
        a, b = a + (trim if a > 0 and bad[a - 1] else 0), b - (trim if b < n and bad[b] else 0)
        start = a
        while start < b:                     # gradual drift (off by default)
            cut = np.zeros(b - start, bool)
            drift_on = bool(p.get("drift_on", 1))
            if drift_on and p["drift"] > 0:
                s = sg["s"][start:b]
                m = np.cumsum(s, 0) / np.arange(1, len(s) + 1)[:, None]
                mn = np.linalg.norm(m, axis=1, keepdims=True)
                u = m / np.maximum(mn, 1e-9)
                dev = np.linalg.norm(s - u * np.sum(s * u, 1, keepdims=True), axis=1)
                cut |= dev > np.maximum(p["drift"], p["drift_rel"] * mn[:, 0])
            if drift_on and p["speed_drift"] > 0:
                v0 = sg["speed"][start:start + int(2 * fps)].mean() + p["speed_eps"]
                vr = (sg["speed"][start:b] + p["speed_eps"]) / v0
                cut |= (vr > p["speed_drift"]) | (vr < 1 / p["speed_drift"])
            over = np.where(cut)[0]
            end = start + over[0] if len(over) else b
            if len(over):
                markers.append(dict(id=f"drift@{end / fps:.2f}", type="drift", start=r2(end / fps),
                                    end=r2(end / fps + 0.2), peak=r2(end / fps), allowed=False))
            pieces.append((start, end))
            start = end + (trim if len(over) else 0)

    segs = []
    for a, b in pieces:
        if b <= a:
            continue
        length = (b - a) / fps
        k = 1
        if length >= p["min_len"] and p["max_len"] > 0 and length > p["max_len"]:
            k = int(np.ceil(length / p["max_len"]))
            if overlaps(allow, "split", a / fps, b / fps, pad=0):
                k = 1
            edges = np.linspace(a, b, k + 1).round().astype(int)
            for e in edges[1:-1] if k > 1 else []:
                markers.append(dict(id=f"split@{e / fps:.2f}", type="split", start=r2(e / fps),
                                    end=r2(e / fps + 0.2), peak=r2(e / fps), allowed=False,
                                    value=r2(length), threshold=p["max_len"]))
            if k == 1:   # allowed split: show its marker as allowed
                markers.append(dict(id=f"split@{(a + b) / 2 / fps:.2f}", type="split",
                                    start=r2((a + b) / 2 / fps), end=r2((a + b) / 2 / fps + 0.2),
                                    peak=r2((a + b) / 2 / fps), allowed=True,
                                    value=r2(length), threshold=p["max_len"]))
        edges = np.linspace(a, b, k + 1).round().astype(int)
        for i in range(k):
            a2, b2 = edges[i], edges[i + 1]
            # cache frame i is the motion between source frames i and i+1
            start, end = round(a2 / fps, 3), round((b2 + 1) / fps, 3)
            segs.append(dict(start=start, end=end, dur=round(end - start, 2),
                             status="ok" if length >= p["min_len"] else "short",
                             **describe(sg, fps, a2, b2)))
    markers.sort(key=lambda m: m["start"])
    return markers, segs
