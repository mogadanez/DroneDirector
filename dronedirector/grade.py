#!/usr/bin/env python3
"""Color: HLG (BT.2100, BT.2020) -> SDR Rec.709 + gentle auto correction.

The whole chain is baked into a 3D LUT (.cube) for ffmpeg lut3d:
  HLG signal -> scene linear -> BT.2020->BT.709 -> exposure / white balance
  -> soft highlight shoulder -> Rec.709 OETF -> black point, S-curve, saturation
"""
import subprocess
from dataclasses import dataclass, asdict

import numpy as np

from .ffbin import FFMPEG

# --- HLG ---------------------------------------------------------------------
_A, _B, _C = 0.17883277, 0.28466892, 0.55991073
HLG_REF_WHITE = 0.2647  # scene linear at 75% HLG signal

M2020_709 = np.array([[1.6605, -0.5876, -0.0728],
                      [-0.1246, 1.1329, -0.0083],
                      [-0.0182, -0.1006, 1.1187]])
LUMA709 = np.array([0.2126, 0.7152, 0.0722])


def hlg_inv_oetf(v):
    v = np.clip(v, 0.0, 1.0)
    return np.where(v <= 0.5, v * v / 3.0, (np.exp((v - _C) / _A) + _B) / 12.0)


def oetf709(l):
    l = np.clip(l, 0.0, 1.0)
    return np.where(l < 0.018, 4.5 * l, 1.099 * np.power(l, 0.45) - 0.099)


def gamut_compress(rgb):
    """Move out-of-709 colors towards grey of the same luma, no negatives."""
    y = rgb @ LUMA709
    mn = rgb.min(axis=-1)
    t = np.where(mn < 0, y / np.maximum(y - mn, 1e-9), 1.0)
    t = np.clip(t, 0.0, 1.0)[..., None]
    return np.maximum(y[..., None] + t * (rgb - y[..., None]), 0.0)


def shoulder(x, k=0.72):
    """Linear up to k, then a smooth roll-off to 1.0 (continuous derivative)."""
    return np.where(x <= k, x, k + (1 - k) * (1 - np.exp(-(x - k) / (1 - k))))


# --- correction params -------------------------------------------------------
@dataclass
class Grade:
    exposure: float = 0.80 / HLG_REF_WHITE  # scene-linear multiplier
    wb: tuple = (1.0, 1.0, 1.0)               # R,G,B multipliers
    black: float = 0.0                        # black point in the signal
    contrast: float = 0.10                    # S-curve strength
    saturation: float = 0.92

    def to_dict(self):
        d = asdict(self)
        d["wb"] = [round(float(x), 4) for x in self.wb]
        for k in ("exposure", "black", "contrast", "saturation"):
            d[k] = round(float(d[k]), 4)
        return d


def apply(rgb_hlg, g: Grade, stage="full"):
    """rgb_hlg: (...,3) HLG signal 0..1 (full range). Returns a 709 signal 0..1."""
    lin = hlg_inv_oetf(rgb_hlg) @ M2020_709.T
    lin = gamut_compress(lin)
    lin = lin * g.exposure * np.asarray(g.wb)
    if stage == "linear":
        return lin
    v = oetf709(shoulder(lin))
    v = np.clip((v - g.black) / (1.0 - g.black), 0.0, 1.0)
    s = v * v * (3 - 2 * v)                     # smoothstep as the S-curve
    v = v + g.contrast * (s - v)
    y = (v @ LUMA709)[..., None]
    v = y + g.saturation * (v - y)
    return np.clip(v, 0.0, 1.0)


# --- auto correction from frames ---------------------------------------------
def sample_frames(src, times, w=480, h=270):
    """Downscaled source frames as HLG RGB 0..1 (float)."""
    out = []
    for t in times:
        raw = subprocess.run(
            [FFMPEG, "-v", "error", "-ss", f"{t:.3f}", "-i", str(src),
             "-map", "0:v:0", "-frames:v", "1",
             "-vf", f"scale={w}:{h}:in_color_matrix=bt2020:in_range=tv:out_range=pc,format=rgb48le",
             "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
        if len(raw) == w * h * 6:
            out.append(np.frombuffer(raw, "<u2").reshape(h, w, 3) / 65535.0)
    return np.stack(out)


def auto_grade(frames_hlg, strength=0.5):
    g = Grade()
    lin = apply(frames_hlg, g, stage="linear").reshape(-1, 3)
    y = lin @ LUMA709
    lo, hi = np.percentile(y, [1, 99])
    mid = y[(y > lo) & (y < hi)]
    # exposure: pull the log-average luma towards 0.18, halfway and by at most ±0.5 stop
    key = np.exp(np.mean(np.log(np.maximum(mid, 1e-5))))
    stops = np.clip(strength * np.log2(0.18 / key), -0.5, 0.5)
    g.exposure *= 2 ** stops
    # white balance: grey world on midtones, weak (a warm sunset stays warm)
    m = (y > np.percentile(y, 20)) & (y < np.percentile(y, 90))
    means = lin[m].mean(axis=0)
    gray = means @ LUMA709
    wb = (gray / np.maximum(means, 1e-6)) ** (strength * 0.5)
    g.wb = tuple(np.clip(wb / (wb @ LUMA709), 0.95, 1.05))
    # black point: remove haze but keep a little air
    v = apply(frames_hlg, g).reshape(-1, 3) @ LUMA709
    g.black = float(np.clip(np.percentile(v, 0.3) - 0.02, 0.0, 0.04))
    return g, {"key": float(key), "stops": float(stops)}


# --- LUT ---------------------------------------------------------------------
def write_cube(path, g: Grade, size=65):
    r = np.linspace(0, 1, size)
    # .cube order: R changes fastest
    b, gg, rr = np.meshgrid(r, r, r, indexing="ij")
    grid = np.stack([rr, gg, b], axis=-1).reshape(-1, 3)
    out = apply(grid, g)
    with open(path, "w") as f:
        f.write(f"TITLE \"HLG to Rec709 auto\"\nLUT_3D_SIZE {size}\n")
        f.write("DOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1\n")
        np.savetxt(f, out, fmt="%.6f")
