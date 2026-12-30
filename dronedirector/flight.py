"""Raw flight data of the clips, kept next to the project.

DJI records a data track (tag "djmd") in the video file: position, speed, drone and gimbal angles,
camera settings, one protobuf message per frame. Exported pieces do not have it (ffmpeg cannot write
it to mp4), so it would be gone with the original clip. A scan copies it, byte for byte: what is not
understood yet can be read later. Nothing is parsed here.

<folder>/.dronedirector/flight/<clip>.djmd   the packets of the track, one after another
<folder>/.dronedirector/flight/<clip>.srt    copy of the clip's SRT file, if there is one
<folder>/.dronedirector/flight/<clip>.json   what was found (also when nothing was):
  source_size, srt_size  - size of the clip and of its SRT file when they were read
  track                  - "djmd" or null
  records, frames        - packets copied, packets the clip says it has
  time_base, pts, sizes  - time (pts x time_base = s) and size in bytes of every packet

The data holds the location and the drone's serial number: it stays on this computer (PRIVACY.md).
"""
import filecmp
import json
import shutil
import subprocess
from pathlib import Path

from . import disk
from .export import run_ff
from .ffbin import FFMPEG, FFPROBE

VERSION = 1
TAG = "djmd"
ALL = ["-ignore_editlist", "1"]     # also the records a trim done without re-encoding hides


def track(clip):
    """(stream index, number of packets or None) of the clip's flight data track, or None."""
    r = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "stream=index,codec_tag_string,nb_frames",
                        "-of", "json", str(clip)], capture_output=True, text=True, errors="replace")
    streams = json.loads(r.stdout or "{}").get("streams")
    if r.returncode or not streams:
        why = (r.stderr.strip().splitlines() or ["no streams in it"])[-1].removeprefix(f"{clip}: ")
        raise RuntimeError(f"cannot read it: {why[-200:]}")
    for s in streams:                       # by the tag: its place in the file is not fixed
        if s.get("codec_tag_string") == TAG:
            n = str(s.get("nb_frames", ""))
            return s["index"], int(n) if n.isdigit() else None
    return None


def srt_file(clip):
    return next((f for f in (clip.with_suffix(".SRT"), clip.with_suffix(".srt")) if f.is_file()), None)


def read_info(info_file):
    try:
        info = json.loads(Path(info_file).read_text())
        return info if info.get("version") == VERSION else None
    except (FileNotFoundError, ValueError, AttributeError):
        return None


def kept(clip, info_file):
    """Whether the flight data of this clip was already looked for, and what was found is still there."""
    info = read_info(info_file)
    if info is None or info["source_size"] != clip.stat().st_size:
        return False
    srt = srt_file(clip)                    # an SRT file deleted later does not matter: its copy stays
    if srt and srt.stat().st_size != info["srt_size"]:
        return False
    data = info_file.with_suffix(".djmd")
    return info["track"] is None or (data.is_file() and data.stat().st_size == sum(info["sizes"]))


def parse_packets(framecrc):
    """time_base, pts and sizes from ffmpeg's framecrc listing."""
    tb, pts, sizes = None, [], []
    for ln in framecrc.splitlines():
        if ln.startswith("#tb"):
            tb = ln.split(":", 1)[1].strip()
        elif ln and not ln.startswith("#"):
            _, _, t, _, size, *_ = ln.split(",")
            pts.append(int(t))
            sizes.append(int(size))
    return dict(time_base=tb, pts=pts, sizes=sizes)


def set_aside(info_file):
    """Rename what was kept for another clip of the same name: that clip may be gone for good."""
    n = 1
    while info_file.with_suffix(f".old{n}.json").exists() or info_file.with_suffix(f".old{n}.djmd").exists():
        n += 1
    for ext in (".djmd", ".srt", ".json"):
        f = info_file.with_suffix(ext)
        if f.exists():
            f.replace(info_file.with_suffix(f".old{n}{ext}"))


def keep(clip, info_file):
    """Copy the flight data track and the SRT file of a clip. Returns the info that was written."""
    clip, info_file = Path(clip), Path(info_file)
    info_file.parent.mkdir(parents=True, exist_ok=True)
    old, size = read_info(info_file), clip.stat().st_size
    same_clip = old is not None and old["source_size"] == size
    info = dict(version=VERSION, source_size=size, srt_size=old["srt_size"] if same_clip else None,
                track=None, records=0, frames=0)
    new = {}                                # kept file: its new copy, not in place yet
    found, srt = track(clip), srt_file(clip)
    try:
        if found:
            index, frames = found
            tmp = new[info_file.with_suffix(".djmd")] = info_file.with_suffix(".tmp.djmd")
            one = ["-map", f"0:{index}", "-c", "copy"]
            packets = parse_packets(run_ff([FFMPEG, "-v", "error", "-y", "-discard:v", "all", *ALL, "-i", str(clip),
                                            *one, "-f", "data", str(tmp), *one, "-f", "framecrc", "-"]))
            if sum(packets["sizes"]) != tmp.stat().st_size:
                raise RuntimeError("the copy of the flight data is not complete")
            n = len(packets["sizes"])
            info.update(track=TAG, records=n, frames=frames if frames is not None else n, **packets)
        if srt:
            tmp = new[info_file.with_suffix(".srt")] = info_file.with_suffix(".tmp.srt")
            shutil.copyfile(srt, tmp)
            info["srt_size"] = tmp.stat().st_size
        others = [f for f in (info_file.with_suffix(".djmd"), info_file.with_suffix(".srt")) if f.exists()
                  and (not filecmp.cmp(f, new[f], shallow=False) if f in new else not same_clip)]
        if others:
            set_aside(info_file)
        for f, tmp in new.items():
            tmp.replace(f)
    finally:
        for tmp in new.values():
            tmp.unlink(missing_ok=True)
    disk.replace_text(info_file, json.dumps(info, separators=(",", ":")))     # last: marks it as done
    return info


def describe(info):
    """What was kept, for the job log."""
    what = []
    if info["track"]:
        n, of = info["records"], info["frames"]
        what.append(f"{n} records" if n == of else f"only {n} of {of} records can be read")
    if info["srt_size"] is not None:
        what.append("SRT file")
    return ", ".join(what) or "none in this clip"
