"""Export of pieces, colour untouched: the source's colour (HLG / BT.2020 for DJI HLG footage)
and its tags stay as they are, in the source's codec and bit depth (codec "source", default) or
H.264 8-bit / HEVC 10-bit (hardware VideoToolbox with a native ffmpeg, otherwise x264 / x265 if
the ffmpeg has them). Container metadata (camera model, shooting time + piece start) is kept.
Grading to Rec.709 is not done here (coming later): every grade is a matter of taste.

Player proxies and piece previews are converted to Rec.709 for display only (grade.py).
"""
import csv
import io
import re
import subprocess
import threading
from datetime import datetime, timedelta
from pathlib import Path

from . import disk, ffbin, grade
from .ffbin import FFMPEG, FFPROBE

CSV_FIELDS = ["file", "source", "start", "end", "dur", "motion", "codec", "format", "color", "bitrate"]
CODECS = {"source": "Same as source", "h264": "H.264 8-bit", "hevc": "HEVC 10-bit"}
SW_ENCODER = {"h264": "libx264", "hevc": "libx265"}
PROXY_CUBE = "_proxy.cube"
COLOR_KEYS = ("color_primaries", "color_transfer", "color_space", "color_range")
TRANSFER_NAMES = {"arib-std-b67": "HLG", "smpte2084": "PQ", "bt709": "Rec.709"}


# bitrate "source": source video bitrate x factor. In the same codec the source's own bitrate, like
# Gyroflow (measured on Air 3S HLG: PSNR 44.4 dB at x1.0, 45.4 at x1.2: no visible difference, 20 %
# bigger files). H.264 needs ~1.5-2x the bits of HEVC for the same quality.
SAME_CODEC_FACTOR = 1.0
TO_H264_FACTOR = 1.7
BITRATE_MIN, BITRATE_MAX = 20, 200            # Mbit/s (H.264 High level 5.2 allows 240)
BITRATE_RE = re.compile(r"^\d+(\.\d+)?[kKmM]?$")


def run_ff(cmd, cwd=None):
    """Run ffmpeg and return its output; RuntimeError with its own words when it fails. A source that
    stops answering is a failure too: ffmpeg then ends early with exit code 0 and leaves a short file."""
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors="replace")
    lines = [ln.strip() for ln in r.stderr.splitlines() if ln.strip()]
    broken = [ln for ln in lines if disk.IO_ERROR.search(ln)]
    if r.returncode or broken:
        why = broken[-1] if broken else " / ".join(lines[-2:])
        raise RuntimeError(why[-300:] or f"ffmpeg stopped with exit code {r.returncode}")
    return r.stdout


def video_length(path):
    """Length of the video stream in s; 0 when there is none."""
    out = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=duration", "-of", "default=nw=1:nk=1", str(path)],
                         capture_output=True, text=True).stdout
    try:
        return float(out.split()[0])
    except (ValueError, IndexError):
        return 0.0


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


_late = {}


def starts_late(path):
    """True when the video of a file starts after 0: pieces exported before 0.1.8 could start one
    frame late (an empty first frame, black in DaVinci Resolve). Cached by file size and time."""
    try:
        st = Path(path).stat()
    except OSError:
        return False
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key not in _late:
        _late[key] = _starts_late(path)
    return _late[key]


def _starts_late(path):
    out = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=start_time", "-of", "default=nw=1:nk=1", str(path)],
                         capture_output=True, text=True).stdout
    try:
        return float(out.split()[0]) > 0.001
    except (ValueError, IndexError):
        return False


def source_video(src):
    """Codec, bit depth and colour tags of the source's first video stream."""
    out = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-of", "default=nw=1",
                          "-show_entries", "stream=codec_name,pix_fmt," + ",".join(COLOR_KEYS),
                          str(src)], capture_output=True, text=True).stdout
    v = dict(l.split("=", 1) for l in out.strip().splitlines() if "=" in l)
    v = {k: x for k, x in v.items() if x and x != "unknown"}
    v["bits"] = 10 if "10" in v.get("pix_fmt", "") else 8
    return v


def target(codec, src_v):
    """(codec, bits) actually written for the setting h264|hevc|source and the source stream."""
    if codec == "source":
        c = "hevc" if src_v.get("codec_name") == "hevc" else "h264"
        return c, (src_v["bits"] if c == "hevc" else 8)
    return codec, (10 if codec == "hevc" else 8)


def color_label(src_v):
    t = src_v.get("color_transfer")
    return TRANSFER_NAMES.get(t, t or "untagged") + (" BT.2020" if src_v.get("color_primaries") == "bt2020" else "")


def resolve_bitrate(src, codec, setting, src_codec=None):
    """The -b:v value for the hardware encoder: a fixed one as is, 'source' from the source file."""
    if setting != "source":
        return str(setting)
    b = source_bitrate(src)
    if not b:
        return "100M"
    factor = SAME_CODEC_FACTOR if codec == (src_codec or codec) else \
        (TO_H264_FACTOR if codec == "h264" else 1.0)
    mbit = round(b / 1e6 * factor)
    return f"{min(BITRATE_MAX, max(BITRATE_MIN, mbit))}M"


def row_matches(row, seg, codec, out):
    """Whether an exported row is this piece: same bounds and codec setting, file present.
    Rows written before the codec column existed were HEVC. out None: the file cannot be looked at."""
    return bool(row and (out is None or (out / row["file"]).exists())
                and (row.get("codec") or "hevc") == codec
                and abs(float(row["start"]) - seg["start"]) < 0.05
                and abs(float(row["end"]) - seg["end"]) < 0.05)


def camera_tags(src):
    """-metadata options with the camera make / model as QuickTime keys. DJI writes the model only
    as the 'encoder' tag, which ffmpeg always replaces with its own name."""
    out = subprocess.run([FFPROBE, "-v", "error", "-of", "default=nw=1", "-show_entries",
                          "format_tags=encoder,com.apple.quicktime.make,com.apple.quicktime.model",
                          str(src)], capture_output=True, text=True).stdout
    t = {k.removeprefix("TAG:"): v for k, v in (l.split("=", 1) for l in out.strip().splitlines() if "=" in l)}
    make, model = t.get("com.apple.quicktime.make"), t.get("com.apple.quicktime.model")
    enc = t.get("encoder", "")
    if not model and enc.startswith("DJI"):
        make, model = "DJI", enc
    res = []
    if make:
        res += ["-metadata", f"com.apple.quicktime.make={make}"]
    if model:
        res += ["-metadata", f"com.apple.quicktime.model={model}"]
    return res


def creation_time(src):
    out = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format_tags=creation_time",
                          "-of", "default=nw=1:nk=1", str(src)],
                         capture_output=True, text=True).stdout.strip()
    try:
        return datetime.strptime(out[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def to709_filter(size="", fmt="p010le"):
    """HLG -> Rec.709 through the display LUT: for display only (player proxies, previews). ffmpeg
    has to run in the LUT folder: a path inside a filter breaks on an apostrophe or a colon."""
    sc = f"scale={size}:" if size else "scale="
    return (f"{sc}in_color_matrix=bt2020:in_range=tv:out_range=pc,format=gbrp16le,"
            f"lut3d=file={PROXY_CUBE}:interp=tetrahedral,"
            f"scale=out_color_matrix=bt709:in_range=pc:out_range=tv,format={fmt},"
            "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv")


COLOR_TAGS = ["-color_primaries", "bt709", "-color_trc", "bt709",
              "-colorspace", "bt709", "-color_range", "tv"]


def source_color_tags(src_v):
    """ffmpeg output options that carry the source's colour tags over unchanged."""
    m = dict(color_primaries="-color_primaries", color_transfer="-color_trc",
             color_space="-colorspace", color_range="-color_range")
    out = []
    for k, opt in m.items():
        if src_v.get(k):
            out += [opt, src_v[k]]
    return out


def encode_args(codec, bits, encoder, crf, bitrate, src_v):
    """(pixel format, encoder args) for codec h264|hevc, bit depth and encoder vt|sw."""
    if codec == "h264":
        if encoder == "vt":
            return "nv12", ["-c:v", "h264_videotoolbox", "-profile:v", "high", "-b:v", bitrate]
        return "yuv420p", ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-profile:v", "high"]
    if encoder == "vt":
        if bits == 10:
            return "p010le", ["-c:v", "hevc_videotoolbox", "-profile:v", "main10", "-b:v", bitrate,
                              "-tag:v", "hvc1"]
        return "nv12", ["-c:v", "hevc_videotoolbox", "-profile:v", "main", "-b:v", bitrate, "-tag:v", "hvc1"]
    vui = ":".join(f"{x}={src_v[k]}" for x, k in (("colorprim", "color_primaries"),
                                                  ("transfer", "color_transfer"),
                                                  ("colormatrix", "color_space")) if src_v.get(k))
    return ("yuv420p10le" if bits == 10 else "yuv420p"), [
        "-c:v", "libx265", "-preset", "fast", "-crf", str(crf), "-tag:v", "hvc1",
        "-x265-params", "log-level=error" + (f":{vui}" if vui else "")]


def write_preview(dst, name, out, luts, src_v, dur):
    """Three frames of the finished piece (dur: its real length) side by side, HLG shown as Rec.709."""
    prev = out / "_preview" / f"{name}.jpg"
    prev.parent.mkdir(exist_ok=True)
    inputs = []
    for t in (min(0.2, dur / 4), dur / 2, max(dur * 0.75, dur - 0.4)):
        inputs += ["-ss", f"{t:.2f}", "-i", str(dst)]
    cwd = None
    if src_v.get("color_transfer") == "arib-std-b67":
        cwd = proxy_cube(luts).parent
        conv = [f"[{i}:v]" + to709_filter(size="640:-2", fmt="yuv420p") + f"[{c}]"
                for i, c in enumerate("abc")]
    else:
        conv = [f"[{i}:v]scale=640:-2[{c}]" for i, c in enumerate("abc")]
    run_ff([FFMPEG, "-v", "error", "-y", *inputs, "-filter_complex",
            ";".join(conv) + ";[a][b][c]hstack=3", "-frames:v", "1", "-q:v", "3", str(prev)], cwd)


def export_one(src, seg, name, out, luts, encoder="vt", crf=16, bitrate="source", codec="source"):
    """One piece, colour as in the source. Returns its segments.csv row and a note (what is not
    perfect about a piece that is fine otherwise) or None."""
    dst = out / f"{name}.mp4"
    src_v = source_video(src)
    if not src_v.get("codec_name"):            # going on would write the wrong codec and colour tags
        raise OSError(f"cannot read {Path(src).name}")
    tcodec, bits = target(codec, src_v)
    bitrate = resolve_bitrate(src, tcodec, bitrate, src_v.get("codec_name")) if encoder == "vt" else ""
    fmt, enc_args = encode_args(tcodec, bits, encoder, crf, bitrate, src_v)
    cmd = [FFMPEG, "-v", "error", "-y", "-hwaccel", "videotoolbox",
           "-ss", f"{seg['start']:.3f}", "-i", str(src),
           "-t", f"{seg['end'] - seg['start']:.3f}", "-map", "0:v:0", "-vf", f"setpts=PTS-STARTPTS,format={fmt}",
           *enc_args, *source_color_tags(src_v), "-an",
           # container and stream tags, camera make / model; the DJI data tracks (djmd / dbgi)
           # are not carried: ffmpeg cannot write them to mp4
           "-map_metadata", "0", "-map_metadata:s:v", "0:s:v", *camera_tags(src),
           "-movflags", "+faststart+use_metadata_tags"]
    ct = creation_time(src)
    if ct:
        cmd += ["-metadata", "creation_time="
                + (ct + timedelta(seconds=seg["start"])).strftime("%Y-%m-%dT%H:%M:%S.000000Z")]
    tmp = dst.with_suffix(".tmp.mp4")          # a stopped export leaves no half-written piece
    run_ff(cmd + [str(tmp)])
    want, got = seg["end"] - seg["start"], video_length(tmp)
    if got <= 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"no video in {Path(src).name} from {seg['start']:.1f} s")
    note = None
    if got < want - 0.5:
        note = f"{got:.1f} s instead of {want:.1f} s: {Path(src).name} has no more video there"
    tmp.replace(dst)
    try:                                       # the piece is done: a preview is only for the page
        write_preview(dst, name, out, luts, src_v, got)
    except (RuntimeError, OSError) as e:
        note = f"{note}; " if note else ""
        note += f"exported, but without a preview picture ({e})"
    row = dict(file=dst.name, source=Path(src).name, start=seg["start"], end=seg["end"],
                dur=seg["dur"], motion=seg["motion"], codec=codec,
                format=f"{CODECS[tcodec].split()[0]} {bits}-bit", color=color_label(src_v),
                bitrate=bitrate or f"crf {crf}")
    return row, note


_cube_lock = threading.Lock()


def proxy_cube(luts):
    cube = luts / PROXY_CUBE
    with _cube_lock:                           # several proxies / previews start at once
        if not cube.exists():
            luts.mkdir(parents=True, exist_ok=True)
            tmp = cube.with_suffix(".tmp")
            grade.write_cube(tmp, grade.Grade(), size=33)
            tmp.replace(cube)
    return cube


def make_proxy(src, dst, luts):
    """960x540 H.264 shown as Rec.709, frequent keyframes (fast seeking). Display only:
    HLG goes through the display LUT, anything else is only scaled."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp.mp4")
    src_v, cwd = source_video(src), None
    if not src_v.get("codec_name"):
        raise OSError(f"cannot read {Path(src).name}")
    if src_v.get("color_transfer") == "arib-std-b67":
        cwd = proxy_cube(luts).parent
        vf = to709_filter(size="960:540", fmt="yuv420p")
    else:
        vf = "scale=960:540,format=yuv420p"
    base = [FFMPEG, "-v", "error", "-y", "-hwaccel", "videotoolbox", "-i", str(src),
            "-map", "0:v:0", "-vf", vf]
    tail = ["-g", "15", *COLOR_TAGS, "-an", "-map_metadata", "-1", "-movflags", "+faststart", str(tmp)]
    try:
        run_ff(base + ["-c:v", "h264_videotoolbox", "-b:v", "2M"] + tail, cwd)
    except RuntimeError as e:
        if disk.is_io_error(e) or not ffbin.has_encoder("libx264"):
            raise
        run_ff(base + ["-c:v", "libx264", "-preset", "veryfast", "-crf", "24"] + tail, cwd)
    tmp.replace(dst)


def choose_encoder(enc, codec="hevc"):
    """'vt' (hardware) or 'sw' (x264 / x265) for encoder auto|vt|sw ('x265' = old name of sw)
    and the codec actually written (h264|hevc)."""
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
        # rows of the old graded export are dropped: those pieces are exported again
        return {r["file"]: r for r in csv.DictReader(f) if not r.get("grade")}


def write_csv(path, rows):
    f = io.StringIO(newline="")
    w = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
    w.writeheader()
    w.writerows(sorted(rows.values(), key=lambda r: r["file"]))
    disk.replace_text(path, f.getvalue())
