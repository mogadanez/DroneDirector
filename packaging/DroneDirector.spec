# PyInstaller spec for DroneDirector.app (arm64). Run via scripts/build_app.sh.
import os
import re
from pathlib import Path

ROOT = Path(SPECPATH).parent
VERSION = re.search(r'"(.+)"', (ROOT / "dronedirector" / "__init__.py").read_text()).group(1)
FF = ROOT / "build" / "ffmpeg"
SIGN = os.environ.get("CODESIGN_IDENTITY") or None
CONFIG = ROOT / "build" / "config.json"      # telemetry keys, written by build_app.sh (may be absent)

a = Analysis(
    [str(ROOT / "packaging" / "app_main.py")],
    pathex=[str(ROOT)],
    binaries=[(str(FF / "bin" / "ffmpeg"), "bin"), (str(FF / "bin" / "ffprobe"), "bin")],
    datas=[(str(ROOT / "dronedirector" / "web"), "dronedirector/web"),
           (str(FF / "LICENSE-ffmpeg.txt"), "licenses")]
          + ([(str(CONFIG), "dronedirector")] if CONFIG.exists() else []),
    hiddenimports=["webview.platforms.cocoa"],
    excludes=["tkinter", "matplotlib", "PIL", "IPython", "pytest", "setuptools", "pip"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="DroneDirector", console=False,
          argv_emulation=False, target_arch="arm64", codesign_identity=SIGN,
          entitlements_file=str(ROOT / "packaging" / "entitlements.plist"))
coll = COLLECT(exe, a.binaries, a.datas, name="DroneDirector")
app = BUNDLE(
    coll, name="DroneDirector.app", icon=str(ROOT / "build" / "icon.icns"),
    bundle_identifier="io.github.mogadanez.dronedirector", version=VERSION,
    info_plist={
        "CFBundleName": "DroneDirector", "CFBundleDisplayName": "DroneDirector",
        "CFBundleShortVersionString": VERSION, "CFBundleVersion": VERSION,
        "LSMinimumSystemVersion": "12.0", "NSHighResolutionCapable": True,
        # what macOS shows when it asks for access to these disks
        "NSRemovableVolumesUsageDescription":
            "DroneDirector reads clips from SD cards and external disks, and keeps projects on the disks you choose.",
        "NSNetworkVolumesUsageDescription":
            "DroneDirector reads clips from network disks, and keeps projects on the disks you choose.",
        "LSApplicationCategoryType": "public.app-category.video",
        "NSHumanReadableCopyright": "DroneDirector. ffmpeg is LGPL (see Resources/licenses).",
    },
)
