"""Frame-by-frame camera motion (OpenCV optical flow), cached.

<folder>/.dronedirector/cache/<clip>.v<VERSION>.npz (another version is analyzed again):
  dx, dy  - shift of the frame centre, in frame widths per frame
  rot     - frame rotation, rad per frame
  logs    - log of scale (push-in > 0), per frame
  inl     - number of points the fit used (how reliable the estimate is)
  fps, duration
  complete - 1: the clip was read to its end
"""
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

import cv2
import numpy as np

from . import disk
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
    r = subprocess.run(
        [FFPROBE, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=r_frame_rate:format=duration",
         "-of", "default=nw=1", str(path)],
        capture_output=True, text=True)
    vals = dict(l.split("=", 1) for l in r.stdout.strip().splitlines())
    try:
        num, den = vals["r_frame_rate"].split("/")
        return float(num) / float(den), float(vals["duration"])
    except (KeyError, ValueError, ZeroDivisionError):
        why = (r.stderr.strip().splitlines() or ["no video in it"])[-1].removeprefix(f"{path}: ")
        raise RuntimeError(f"cannot read it: {why[-200:]}") from None


def frames(path):
    """Grey frames of a clip. Raises when the source stopped answering or cannot be decoded at all:
    a cut-off reading must not pass for a short clip."""
    cmd = [FFMPEG, "-v", "error", "-hwaccel", "videotoolbox", "-i", str(path),
           "-map", "0:v:0", "-vf", f"scale={W}:{H}", "-pix_fmt", "gray",
           "-f", "rawvideo", "-"]
    err = tempfile.TemporaryFile()
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err)
    n, count = W * H, 0
    try:
        while True:
            buf = p.stdout.read(n)
            if len(buf) < n:
                break
            count += 1
            yield np.frombuffer(buf, np.uint8).reshape(H, W)
        p.wait()
        err.seek(0)
        lines = [ln.strip() for ln in err.read().decode(errors="replace").splitlines() if ln.strip()]
        broken = [ln for ln in lines if disk.IO_ERROR.search(ln)]
        if broken or count < 2:
            raise RuntimeError((broken or lines or ["no video frames"])[-1][-300:])
    finally:
        p.stdout.close()
        p.wait()
        err.close()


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


_usable = {}


def usable(cache_file):
    """Whether a clip has its analysis. Caches made before 0.1.10 have no "complete" mark and may be
    cut off (the disk dropped out while reading): one much shorter than its clip is made again."""
    try:
        st = Path(cache_file).stat()
    except FileNotFoundError:
        return False
    key = (str(cache_file), st.st_mtime_ns, st.st_size)
    if key not in _usable:
        try:
            with np.load(cache_file) as z:
                n = len(z["dx"])
                whole = "complete" in z or n / float(z["fps"]) > 0.9 * float(z["duration"])
                _usable[key] = n > 0 and whole
        except (ValueError, KeyError, EOFError, zipfile.BadZipFile):
            _usable[key] = False
    return _usable[key]


def analyze(clip, cache_file, force=False):
    """Compute clip motion into cache_file (unless it is there). Returns seconds spent."""
    cache_file = Path(cache_file)
    if not force and usable(cache_file):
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
             inl=a[:, 4], fps=fps, duration=dur, complete=1)
    tmp.replace(cache_file)
    return time.time() - t0
