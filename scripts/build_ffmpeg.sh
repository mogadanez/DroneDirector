#!/bin/zsh
# Static arm64 ffmpeg + ffprobe for the app bundle: LGPL only (no --enable-gpl, no
# external libraries), VideoToolbox for hardware H.264 / HEVC decode and encode.
# Result: build/ffmpeg/bin/{ffmpeg,ffprobe} + build/ffmpeg/LICENSE-ffmpeg.txt
set -euo pipefail
VER=${FFMPEG_VERSION:-9.1}
ROOT=${0:A:h:h}
B=$ROOT/build/ffmpeg
SRC=$B/src/ffmpeg-$VER
mkdir -p $B/src
if [[ ! -d $SRC ]]; then
  curl -fL --retry 3 -o $B/src/ffmpeg-$VER.tar.xz https://ffmpeg.org/releases/ffmpeg-$VER.tar.xz
  tar -xJf $B/src/ffmpeg-$VER.tar.xz -C $B/src
fi
cd $SRC
export MACOSX_DEPLOYMENT_TARGET=12.0
FLAGS=(
  --prefix=$B/stage --arch=arm64 --cc=clang
  --enable-static --disable-shared --pkg-config-flags=--static
  --disable-autodetect --enable-videotoolbox --enable-audiotoolbox --enable-pthreads
  --disable-network --disable-ffplay --disable-doc --disable-debug
  --extra-cflags=-mmacosx-version-min=12.0 --extra-ldflags=-mmacosx-version-min=12.0
)
./configure "${FLAGS[@]}"
make -j$(sysctl -n hw.ncpu)
make install
mkdir -p $B/bin
cp $B/stage/bin/ffmpeg $B/stage/bin/ffprobe $B/bin/
strip $B/bin/ffmpeg $B/bin/ffprobe
{
  echo "ffmpeg $VER, https://ffmpeg.org, licensed under the GNU LGPL v2.1 or later."
  echo "Source: https://ffmpeg.org/releases/ffmpeg-$VER.tar.xz"
  echo "Built unmodified with: ./configure ${FLAGS[*]//$B/<build>}"
  echo; cat COPYING.LGPLv2.1
} > $B/LICENSE-ffmpeg.txt
$B/bin/ffmpeg -hide_banner -version | head -1
otool -L $B/bin/ffmpeg
