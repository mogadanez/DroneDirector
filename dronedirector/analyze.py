"""Frame-by-frame camera motion (OpenCV optical flow), cached.

<folder>/.dronedirector/cache/<clip>.npz:
  dx, dy  - shift of the frame centre, in frame widths per frame
  rot     - frame rotation, rad per frame
  logs    - log of scale (push-in > 0), per frame
  inl     - number of RANSAC inlier points (how reliable the estimate is)
  fps, duration
"""
import subprocess
import time
from pathlib import Path

import cv2
import numpy as np

from .ffbin import FFMPEG, FFPROBE

W, H = 960, 540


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
    M, inl = cv2.estimateAffinePartial2D(pts[ok], nxt[ok], method=cv2.RANSAC,
                                         ransacReprojThreshold=1.5)
    if M is None:
        return None
    a, b = M[0, 0], M[1, 0]
    cx, cy = W / 2, H / 2
    c = M @ np.array([cx, cy, 1.0])
    return ((c[0] - cx) / W, (c[1] - cy) / W, np.arctan2(b, a),
            np.log(np.hypot(a, b)), int(inl.sum()))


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
