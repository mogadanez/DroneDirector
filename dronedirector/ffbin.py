"""Which ffmpeg to use.

Order: $DRONEDIRECTOR_FFMPEG_DIR, the copy bundled with the app, native arm64 Homebrew
(/opt/homebrew), then PATH. A native arm64 ffmpeg can encode with VideoToolbox (hardware
H.264 / HEVC 10-bit); an x86 build under Rosetta cannot (VTCompressionSession -12908).
"""
import functools
import os
import shutil
import subprocess
import sys
from pathlib import Path


def _dirs():
    if os.environ.get("DRONEDIRECTOR_FFMPEG_DIR"):
        yield Path(os.environ["DRONEDIRECTOR_FFMPEG_DIR"]).absolute()
    if getattr(sys, "frozen", False):                 # PyInstaller app: <bundle>/Contents/Frameworks/bin
        yield Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "bin"
    yield Path("/opt/homebrew/bin")


def _find(name):
    for d in _dirs():
        if (d / name).exists():
            return str(d / name)
    return shutil.which(name) or name


FFMPEG = _find("ffmpeg")
FFPROBE = _find("ffprobe")

_VT_TEST = {
    "hevc": ["-vf", "format=p010le", "-c:v", "hevc_videotoolbox", "-profile:v", "main10"],
    "h264": ["-vf", "format=nv12", "-c:v", "h264_videotoolbox", "-profile:v", "high"],
}


@functools.cache
def has_vt(codec="hevc"):
    """Whether the hardware encoder for codec actually opens (test-encodes 2 frames)."""
    r = subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30",
                        "-frames:v", "2", *_VT_TEST[codec], "-f", "null", "-"], capture_output=True)
    return r.returncode == 0


@functools.cache
def has_encoder(name):
    r = subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True)
    return f" {name} " in r.stdout


def has_vt_hevc():
    return has_vt("hevc")
