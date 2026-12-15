"""Export of pieces: HLG -> Rec.709 with auto correction, HEVC 10-bit
(hardware VideoToolbox with a native ffmpeg, otherwise x265), and player proxies.
"""
import csv
import json
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from . import ffbin, grade
from .ffbin import FFMPEG, FFPROBE

CSV_FIELDS = ["file", "source", "start", "end", "dur", "motion", "grade", "exposure_stops"]


def creation_time(src):
    out = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format_tags=creation_time",
                          "-of", "default=nw=1:nk=1", str(src)],
                         capture_output=True, text=True).stdout.strip()
    try:
        return datetime.strptime(out[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def to709_filter(cube, size="", fmt="p010le"):
    sc = f"scale={size}:" if size else "scale="
    return (f"{sc}in_color_matrix=bt2020:in_range=tv:out_range=pc,format=gbrp16le,"
            f"lut3d=file='{cube}':interp=tetrahedral,"
            f"scale=out_color_matrix=bt709:in_range=pc:out_range=tv,format={fmt},"
            "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv")


COLOR_TAGS = ["-color_primaries", "bt709", "-color_trc", "bt709",
              "-colorspace", "bt709", "-color_range", "tv"]


def export_one(src, seg, name, out, luts, encoder="vt", crf=16, bitrate="100M"):
    dst = out / f"{name}.mp4"
    times = np.linspace(seg["start"] + 0.3, seg["end"] - 0.3, 6)
    g, info = grade.auto_grade(grade.sample_frames(src, times))
    luts.mkdir(parents=True, exist_ok=True)
    cube = luts / f"{name}.cube"
    grade.write_cube(cube, g)
    vf = to709_filter(cube, fmt="p010le" if encoder == "vt" else "yuv420p10le")
    if encoder == "vt":   # hardware HEVC Main10
        codec = ["-c:v", "hevc_videotoolbox", "-profile:v", "main10", "-b:v", bitrate]
    else:                 # software x265
        codec = ["-c:v", "libx265", "-preset", "fast", "-crf", str(crf), "-pix_fmt", "yuv420p10le",
                 "-x265-params", "log-level=error:colorprim=bt709:transfer=bt709:colormatrix=bt709"]
    cmd = [FFMPEG, "-v", "error", "-y", "-hwaccel", "videotoolbox",
           "-ss", f"{seg['start']:.3f}", "-i", str(src),
           "-t", f"{seg['end'] - seg['start']:.3f}", "-map", "0:v:0", "-vf", vf, *codec,
           "-tag:v", "hvc1", *COLOR_TAGS, "-an", "-map_metadata", "-1", "-movflags", "+faststart"]
    ct = creation_time(src)
    if ct:
        cmd += ["-metadata", "creation_time="
                + (ct + timedelta(seconds=seg["start"])).strftime("%Y-%m-%dT%H:%M:%S.000000Z")]
    subprocess.run(cmd + [str(dst)], check=True)
    # preview: three frames from the finished file
    prev = out / "_preview" / f"{name}.jpg"
    prev.parent.mkdir(exist_ok=True)
    d = seg["end"] - seg["start"]
    inputs = []
    for t in (0.2, d / 2, d - 0.4):
        inputs += ["-ss", f"{t:.2f}", "-i", str(dst)]
    subprocess.run([FFMPEG, "-v", "error", "-y", *inputs, "-filter_complex",
                    "[0:v]scale=640:-2[a];[1:v]scale=640:-2[b];[2:v]scale=640:-2[c];[a][b][c]hstack=3",
                    "-frames:v", "1", "-q:v", "3", str(prev)], check=True)
    return dict(file=dst.name, source=Path(src).name, start=seg["start"], end=seg["end"],
                dur=seg["dur"], motion=seg["motion"], grade=json.dumps(g.to_dict()),
                exposure_stops=round(info["stops"], 2))


def make_proxy(src, dst, luts):
    """960x540 H.264 with the base grade and frequent keyframes (fast seeking)."""
    cube = luts / "_proxy.cube"
    if not cube.exists():
        luts.mkdir(parents=True, exist_ok=True)
        grade.write_cube(cube, grade.Grade(), size=33)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp.mp4")
    vf = to709_filter(cube, size="960:540", fmt="yuv420p")
    base = [FFMPEG, "-v", "error", "-y", "-hwaccel", "videotoolbox", "-i", str(src),
            "-map", "0:v:0", "-vf", vf]
    tail = ["-g", "15", *COLOR_TAGS, "-an", "-map_metadata", "-1", "-movflags", "+faststart", str(tmp)]
    r = subprocess.run(base + ["-c:v", "h264_videotoolbox", "-b:v", "2M"] + tail, capture_output=True)
    if r.returncode:
        subprocess.run(base + ["-c:v", "libx264", "-preset", "veryfast", "-crf", "24"] + tail, check=True)
    tmp.replace(dst)


def choose_encoder(enc):
    if enc == "auto":
        return "vt" if ffbin.has_vt_hevc() else "x265"
    if enc == "vt" and not ffbin.has_vt_hevc():
        raise RuntimeError(f"hardware HEVC is not available in {ffbin.FFMPEG} (needs a native arm64 ffmpeg)")
    return enc


def read_csv(path):
    if not path.exists():
        return {}
    with open(path) as f:
        return {r["file"]: r for r in csv.DictReader(f)}


def write_csv(path, rows):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        w.writerows(sorted(rows.values(), key=lambda r: r["file"]))
