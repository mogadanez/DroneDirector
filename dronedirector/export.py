"""Export of pieces: HLG -> Rec.709 with auto correction, H.264 8-bit or HEVC 10-bit
(hardware VideoToolbox with a native ffmpeg, otherwise x264 / x265 if the ffmpeg has them),
and player proxies.
"""
import csv
import json
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from . import ffbin, grade
from .ffbin import FFMPEG, FFPROBE

CSV_FIELDS = ["file", "source", "start", "end", "dur", "motion", "codec", "bitrate", "grade", "exposure_stops"]
CODECS = {"h264": "H.264 8-bit", "hevc": "HEVC 10-bit"}
SW_ENCODER = {"h264": "libx264", "hevc": "libx265"}


# bitrate "source": source video bitrate x factor. H.264 needs ~1.5-2x the bits of HEVC for the same
# quality, and a re-encode needs some headroom even in the same codec.
SOURCE_FACTOR = {"h264": 1.7, "hevc": 1.2}
BITRATE_MIN, BITRATE_MAX = 20, 200            # Mbit/s (H.264 High level 5.2 allows 240)
BITRATE_RE = re.compile(r"^\d+(\.\d+)?[kKmM]?$")


def valid_bitrate(v):
    return v == "source" or bool(BITRATE_RE.match(str(v)))


def source_bitrate(src):
    """Video stream bitrate of the source in bit/s (format bitrate as a fallback), or None."""
    for entries in ("stream=bit_rate", "format=bit_rate"):
        out = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", entries,
                              "-of", "default=nw=1:nk=1", str(src)], capture_output=True, text=True).stdout
        try:
            return int(out.split()[0])
        except (ValueError, IndexError):
            continue
    return None


def resolve_bitrate(src, codec, setting):
    """The -b:v value for the hardware encoder: a fixed one as is, 'source' from the source file."""
    if setting != "source":
        return str(setting)
    b = source_bitrate(src)
    if not b:
        return "100M"
    mbit = round(b / 1e6 * SOURCE_FACTOR[codec])
    return f"{min(BITRATE_MAX, max(BITRATE_MIN, mbit))}M"


def row_matches(row, seg, codec, out):
    """Whether an exported row is this piece: same bounds and codec, file present.
    Rows written before the codec column existed were HEVC."""
    return bool(row and (out / row["file"]).exists()
                and (row.get("codec") or "hevc") == codec
                and abs(float(row["start"]) - seg["start"]) < 0.05
                and abs(float(row["end"]) - seg["end"]) < 0.05)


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


def encode_args(codec, encoder, crf, bitrate):
    """(pixel format after the LUT, encoder args) for codec h264|hevc and encoder vt|sw."""
    if codec == "h264":
        if encoder == "vt":
            return "nv12", ["-c:v", "h264_videotoolbox", "-profile:v", "high", "-b:v", bitrate]
        return "yuv420p", ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-profile:v", "high"]
    if encoder == "vt":
        return "p010le", ["-c:v", "hevc_videotoolbox", "-profile:v", "main10", "-b:v", bitrate, "-tag:v", "hvc1"]
    return "yuv420p10le", ["-c:v", "libx265", "-preset", "fast", "-crf", str(crf), "-tag:v", "hvc1",
                           "-x265-params", "log-level=error:colorprim=bt709:transfer=bt709:colormatrix=bt709"]


def export_one(src, seg, name, out, luts, encoder="vt", crf=16, bitrate="100M", codec="hevc"):
    dst = out / f"{name}.mp4"
    times = np.linspace(seg["start"] + 0.3, seg["end"] - 0.3, 6)
    g, info = grade.auto_grade(grade.sample_frames(src, times))
    luts.mkdir(parents=True, exist_ok=True)
    cube = luts / f"{name}.cube"
    grade.write_cube(cube, g)
    bitrate = resolve_bitrate(src, codec, bitrate) if encoder == "vt" else ""
    fmt, enc_args = encode_args(codec, encoder, crf, bitrate)
    vf = to709_filter(cube, fmt=fmt)
    cmd = [FFMPEG, "-v", "error", "-y", "-hwaccel", "videotoolbox",
           "-ss", f"{seg['start']:.3f}", "-i", str(src),
           "-t", f"{seg['end'] - seg['start']:.3f}", "-map", "0:v:0", "-vf", vf, *enc_args, *COLOR_TAGS, "-an", "-map_metadata", "-1", "-movflags", "+faststart"]
    ct = creation_time(src)
    if ct:
        cmd += ["-metadata", "creation_time="
                + (ct + timedelta(seconds=seg["start"])).strftime("%Y-%m-%dT%H:%M:%S.000000Z")]
    tmp = dst.with_suffix(".tmp.mp4")          # a stopped export leaves no half-written piece
    subprocess.run(cmd + [str(tmp)], check=True)
    tmp.replace(dst)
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
                dur=seg["dur"], motion=seg["motion"], codec=codec, bitrate=bitrate or f"crf {crf}", grade=json.dumps(g.to_dict()),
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
        if not ffbin.has_encoder("libx264"):
            raise RuntimeError(r.stderr.decode(errors="replace").strip()[-300:] or "proxy encode failed")
        subprocess.run(base + ["-c:v", "libx264", "-preset", "veryfast", "-crf", "24"] + tail, check=True)
    tmp.replace(dst)


def choose_encoder(enc, codec="hevc"):
    """'vt' (hardware) or 'sw' (x264 / x265) for encoder auto|vt|sw ('x265' = old name of sw)."""
    enc = "sw" if enc == "x265" else enc
    if enc == "auto":
        enc = "vt" if ffbin.has_vt(codec) else "sw"
    if enc == "vt" and not ffbin.has_vt(codec):
        raise RuntimeError(f"hardware {CODECS[codec]} is not available in {ffbin.FFMPEG} "
                           "(needs a native arm64 ffmpeg on Apple Silicon)")
    if enc == "sw" and not ffbin.has_encoder(SW_ENCODER[codec]):
        raise RuntimeError(f"{SW_ENCODER[codec]} is not in {ffbin.FFMPEG}: use the hardware encoder")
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
