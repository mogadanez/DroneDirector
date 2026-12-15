"""Frame-by-frame camera motion (OpenCV optical flow), cached.

<folder>/.dronedirector/cache/<clip>.v<VERSION>.npz (another version is analyzed again):
  dx, dy  - shift of the frame centre, in frame widths per frame
  rot     - frame rotation, rad per frame
  logs    - log of scale (push-in > 0), per frame
  inl     - number of points the fit used (how reliable the estimate is)
  fps, duration
"""
import subprocess
import time
from pathlib import Path

import cv2
import numpy as np

from .ffbin import FFMPEG, FFPROBE

W, H = 960, 540
# 3: robust least squares instead of RANSAC. With parallax (close rooftops under a push-in) RANSAC
# picks a different depth layer from frame to frame (its inliers' centre jumped 64 px): false
# shake. Now: LMedS for a rough fit, points off by more than OUTLIER_PX dropped (moving things,
# bad tracks), then a Huber-weighted fit over all the rest, which averages the depth layers
# smoothly. On Air 3S footage false jerks fell 5-10x, real ones measure the same.
VERSION = 3
OUTLIER_PX = 4.0
HUBER_PX = 1.0


def probe(path):
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=r_frame_rate:format=duration",
         "-of", "default=nw=1", str(path)],
        capture_output=True, text=True, check=True).stdout
    vals = dict(l.split("=", 1) for l in out.strip().splitlines())
    num, den = vals["r_frame_rate"].split("/")
    return float(num) / float(den), float(vals["duration"])


def frames(path):
    cmd = [FFMPEG, "-v", "error", "-hwaccel", "videotoolbox", "-i", str(path),
           "-map", "0:v:0", "-vf", f"scale={W}:{H}", "-pix_fmt", "gray",
           "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    n = W * H
    try:
        while True:
            buf = p.stdout.read(n)
            if len(buf) < n:
                break
            yield np.frombuffer(buf, np.uint8).reshape(H, W)
    finally:
        p.stdout.close()
        p.wait()


def motion(prev, cur):
    pts = cv2.goodFeaturesToTrack(prev, maxCorners=800, qualityLevel=0.005,
                                  minDistance=14, blockSize=7)
    if pts is None or len(pts) < 15:
        return None
    nxt, st, _ = cv2.calcOpticalFlowPyrLK(prev, cur, pts, None,
                                          winSize=(21, 21), maxLevel=3)
    ok = st.ravel() == 1
    if ok.sum() < 15:
        return None
    p0, p1 = pts[ok][:, 0], nxt[ok][:, 0]
    M, _ = cv2.estimateAffinePartial2D(p0, p1, method=cv2.LMEDS)
    if M is None:
        return None
    keep = np.hypot(*(p0 @ M[:, :2].T + M[:, 2] - p1).T) < OUTLIER_PX
    if keep.sum() < 15:
        return None
    a, b, tx, ty = similarity(p0[keep], p1[keep])
    return tx / W, ty / W, np.arctan2(b, a), np.log(np.hypot(a, b)), int(keep.sum())


def similarity(p0, p1, iters=8):
    """Huber-weighted least-squares similarity about the frame centre:
    x' = a x - b y + tx, y' = b x + a y + ty (centred coordinates). Returns a, b, tx, ty."""
    x, y = p0[:, 0] - W / 2, p0[:, 1] - H / 2
    u, v = p1[:, 0] - W / 2, p1[:, 1] - H / 2
    n = len(x)
    one, zero = np.ones(n), np.zeros(n)
    A = np.concatenate([np.stack([x, -y, one, zero], 1), np.stack([y, x, zero, one], 1)])
    rhs = np.concatenate([u, v])
    w = np.ones(2 * n)
    for _ in range(iters):
        sol = np.linalg.lstsq(A * w[:, None], rhs * w, rcond=None)[0]
        r = A @ sol - rhs
        d = np.hypot(r[:n], r[n:])
        wt = np.sqrt(np.where(d < HUBER_PX, 1.0, HUBER_PX / np.maximum(d, 1e-9)))
        w = np.concatenate([wt, wt])
    return sol


def analyze(clip, cache_file, force=False):
    """Compute clip motion into cache_file (unless it exists). Returns seconds spent."""
    cache_file = Path(cache_file)
    if cache_file.exists() and not force:
        return 0.0
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    fps, dur = probe(clip)
    rows, prev, t0 = [], None, time.time()
    for f in frames(clip):
        if prev is not None:
            m = motion(prev, f)
            rows.append(m if m is not None else (np.nan,) * 4 + (0,))
        prev = f
    a = np.array(rows, dtype=float).reshape(-1, 5)
    tmp = cache_file.with_suffix(".tmp.npz")
    np.savez(tmp, dx=a[:, 0], dy=a[:, 1], rot=a[:, 2], logs=a[:, 3],
             inl=a[:, 4], fps=fps, duration=dur)
    tmp.replace(cache_file)
    return time.time() - t0
