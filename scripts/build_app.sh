#!/bin/zsh
# Build dist/DroneDirector.app and dist/DroneDirector-<version>.dmg (Apple Silicon).
#
#   scripts/build_app.sh                       ad-hoc signed: runs on this Mac
#   CODESIGN_IDENTITY="Developer ID Application: Name (TEAMID)" \
#   NOTARY_PROFILE=dronedirector scripts/build_app.sh
#                                              signed, notarized and stapled: runs anywhere
#
# NOTARY_PROFILE is a keychain profile made once with
#   xcrun notarytool store-credentials dronedirector --apple-id <id> --team-id <TEAMID>
set -euo pipefail
ROOT=${0:A:h:h}
cd $ROOT
VER=$(sed -nE 's/__version__ = "(.*)"/\1/p' dronedirector/__init__.py)
PY=$ROOT/.venv-build/bin/python
UV=${UV:-$(command -v uv || echo /opt/homebrew/bin/uv)}

[[ -x build/ffmpeg/bin/ffmpeg ]] || scripts/build_ffmpeg.sh
if [[ ! -x $PY ]]; then $UV venv .venv-build --python 3.12; fi
$UV pip install -q --python $PY -r requirements-app.txt
$PY packaging/make_icon.py

rm -rf dist/DroneDirector dist/DroneDirector.app
$PY -m PyInstaller --noconfirm --clean --log-level WARN \
    --distpath dist --workpath build/pyinstaller packaging/DroneDirector.spec
APP=dist/DroneDirector.app
rm -rf dist/DroneDirector                       # the bare folder; the .app is what ships

ENT=packaging/entitlements.plist
if [[ -n ${CODESIGN_IDENTITY:-} ]]; then
  # sign inside-out: every Mach-O, then the bundle, hardened runtime + timestamp
  find $APP/Contents -type f \( -perm -u+x -o -name '*.so' -o -name '*.dylib' \) -print0 |
    xargs -0 -n1 codesign --force --timestamp --options runtime --entitlements $ENT -s "$CODESIGN_IDENTITY"
  codesign --force --timestamp --options runtime --entitlements $ENT -s "$CODESIGN_IDENTITY" $APP
else
  codesign --force --deep -s - $APP
fi
codesign --verify --strict $APP && echo "signature ok: ${CODESIGN_IDENTITY:-ad-hoc}"

DMG=dist/DroneDirector-$VER.dmg
STAGE=build/dmg
rm -rf $STAGE $DMG && mkdir -p $STAGE
cp -R $APP $STAGE/ && ln -s /Applications $STAGE/Applications
hdiutil create -quiet -volname "DroneDirector $VER" -srcfolder $STAGE -ov -format UDZO $DMG
[[ -n ${CODESIGN_IDENTITY:-} ]] && codesign --force --timestamp -s "$CODESIGN_IDENTITY" $DMG

if [[ -n ${NOTARY_PROFILE:-} ]]; then
  xcrun notarytool submit $DMG --keychain-profile $NOTARY_PROFILE --wait
  xcrun stapler staple $DMG
  xcrun stapler staple $APP
fi
du -sh $APP $DMG
