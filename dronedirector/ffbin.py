"""Which ffmpeg to use.

A native arm64 ffmpeg (/opt/homebrew) can do hardware HEVC 10-bit (VideoToolbox);
an x86 build from /usr/local under Rosetta cannot (VTCompressionSession -12908), only x265.
"""
import functools
import shutil
import subprocess
from pathlib import Path

_NATIVE = Path("/opt/homebrew/bin")

FFMPEG = str(_NATIVE / "ffmpeg") if (_NATIVE / "ffmpeg").exists() else (shutil.which("ffmpeg") or "ffmpeg")
FFPROBE = str(_NATIVE / "ffprobe") if (_NATIVE / "ffprobe").exists() else (shutil.which("ffprobe") or "ffprobe")


@functools.cache
def has_vt_hevc():
    """Whether hardware HEVC Main10 actually opens (test-encodes 2 frames)."""
    r = subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30",
                        "-frames:v", "2", "-vf", "format=p010le", "-c:v", "hevc_videotoolbox",
                        "-profile:v", "main10", "-f", "null", "-"], capture_output=True)
    return r.returncode == 0
