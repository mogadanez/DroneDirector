# DroneDirector

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/U7U7CK6R1)

Cuts raw drone clips (DJI, HLG) into **separate homogeneous pieces** for stock footage: drops jerks,
cuts at direction and speed changes and exports every piece as its own file, colour untouched and
in the source's format (or H.264 / HEVC 10-bit). Nothing is stitched together: one piece, one file.

Cutting decisions can be reviewed and fixed on the **moderation page**: per-clip timelines with
markers, a video player, a marker whitelist, draggable piece bounds, params, recompute and export
right from the page.

![DroneDirector: presets and allowing a marker on the moderation page](docs/demo.gif)

## Mac app (Apple Silicon)

**[Download the latest release](https://github.com/mogadanez/DroneDirector/releases/latest)** (dmg:
open it and drag DroneDirector to Applications).

Requirements:

- a Mac with Apple Silicon (M1 or newer), macOS 12 Monterey or newer; no Intel build;
- footage from a drone that records **HLG**: made and tested with the DJI Air 3S (HEVC 10-bit HLG).
  Other DJI drones should work. Clips in Normal (Rec.709) or D-Log M are cut and exported too, colour
  untouched, as in HLG;
- disk space: the analysis, the player proxies and the flight data live in a hidden `.dronedirector` folder
  next to the clips (about 5 % of the footage size); exported pieces go to `cuts/`.

`DroneDirector.app` has everything inside: Python, the page in a native window and its own ffmpeg.
Open it, pick a folder with clips (it joins the list of projects on the start screen), review, export.
It tells you when a new version is out. Logs: `~/Library/Logs/DroneDirector/dronedirector.log`.

Build it yourself:

```bash
scripts/build_app.sh         # -> dist/DroneDirector.app and dist/DroneDirector-<version>.dmg
```

The script builds a static LGPL ffmpeg once (`scripts/build_ffmpeg.sh`, VideoToolbox, no external
libraries), sets up an arm64 Python 3.12 environment with [uv](https://docs.astral.sh/uv/) in
`.venv-build`, draws the icon and runs PyInstaller. Without a certificate the app is ad-hoc signed
and runs on the Mac that built it. To sign and notarize for other Macs:

```bash
# once: App Store Connect -> Users and Access -> Integrations -> App Store Connect API -> Team key
xcrun notarytool store-credentials dronedirector --key AuthKey_<KEYID>.p8 --key-id <KEYID> --issuer <issuer id>
CODESIGN_IDENTITY="Developer ID Application: <Name> (<TEAMID>)" NOTARY_PROFILE=dronedirector scripts/build_app.sh
```

### Releases

`.github/workflows/release.yml` builds the app on a GitHub macOS runner. Bump `__version__` in
`dronedirector/__init__.py`, commit, then:

```bash
git tag v0.1.0 && git push origin v0.1.0
```

The workflow builds, signs and notarizes the dmg and publishes it as a GitHub Release
([latest](https://github.com/mogadanez/DroneDirector/releases/latest)). Signing needs the repository
secrets `MACOS_CERT_P12`, `MACOS_CERT_PASSWORD`, `ASC_KEY_P8`, `ASC_KEY_ID`, `ASC_ISSUER_ID`
(see the workflow header); without them the release is an ad-hoc signed pre-release. "Run workflow"
in the Actions tab builds without releasing (the dmg is kept as an artifact for 14 days).

### Telemetry (opt-in)

Usage statistics (Google Analytics 4), error reports and feedback (Sentry) and cutting-data uploads
(to Pack4Back, [docs/ingest-api.md](docs/ingest-api.md)) are each off until the user turns them on, and
are compiled in only when their keys exist: repository secrets `DD_GA_ID`, `DD_GA_SECRET`,
`DD_SENTRY_DSN`, `DD_UPLOAD_URL`, `DD_UPLOAD_KEY` (or the same environment variables for a local build
or `dd ui`). A build without them sends nothing and hides the options. What is collected:
[PRIVACY.md](PRIVACY.md). The only request made by default is a daily new-version check against
the GitHub releases API (no data sent; off in ⚙).

ffmpeg inside the app is LGPL 2.1+, unmodified; its license and build flags are in
`DroneDirector.app/Contents/Resources/licenses/`.

## Projects, cold storage and work without the footage

Every folder you open is a **project**. Its plan, analysis and exported pieces stay in the folder, so it can be
moved or copied as one thing; the app knows it by an id in the plan, not by its path.

**Cold storage** is a big or slow disk (NAS, USB drive) for finished projects. Turn it on in Settings and pick a
folder; the list of projects then shows where each one is and gets two buttons:

- **Move to cold storage** copies the whole folder, reads every file back from that disk and compares its SHA-256.
  Only when all files are the same, the copy on this computer is deleted (at once, not to the Trash).
- **Take back** copies the project to this computer the same way. The copy in cold storage stays.

A transfer shows its progress and can be stopped. After a stop, a crash, a full disk or a lost connection
**Resume** goes on from the same place, inside a big file too. **Cancel** deletes what was copied so far.

When a project is in both places, only what changed is copied, and **the newer version wins**: a plan is as new as
its last edit, not its last opening. Edits made on both sides are both kept: the older version is one step back in
**History**. A clip, or any other file of yours, that is different on both sides is kept twice: the other one goes to
`.dronedirector/versions/`. Footage deleted on one side is never deleted on the other. Files that did not change are
read again in cold storage before the copy on this computer is deleted, so moving a project there for the second time
is not much faster than the first. Finder tags, comments and creation dates of files are not copied.

Projects put into the cold storage folder by hand or by another computer, and those that were there before you turned
it on, show up in the list by themselves. A path is not a proof: another disk with the same name, or new footage in a
folder you use again, is not taken for the old project.

**Offline.** When the disk of a project is away, the project still opens: you can play the clips and edit the cuts,
only analysis and export wait for the footage. The changes go to the folder when it is back. For that the app keeps the
plan, the analysis and the player copies on this computer (about 3 % of the footage size; no extra space while the
project is on the same disk; can be turned off in Settings).

**Disks.** An icon shows what each project is on: this computer, an SD card, an external or a network disk. When that
disk is not in the system the project says **Disconnected** (and **Not found** when the disk is there but the folder is
not). The app notices within a second or two when a disk is connected or disconnected: an open project goes offline
and comes back by itself, and the clips on an SD card that are not a project yet are offered on the start screen (macOS
only).

**Find media.** If you moved or renamed a folder, press **Find media…** and pick the new place, or any folder above it:
the project is looked for four folders deep, by its id or by the names and sizes of its clips.

The list of recent folders of 0.1.10 and older becomes the list of projects at the first start.

## Command line (macOS)

```bash
brew install ffmpeg          # native arm64 (/opt/homebrew): hardware H.264 / HEVC via VideoToolbox
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

## Commands

```bash
./dd scan   ~/Footage/trip     # motion analysis + cutting -> ~/Footage/trip/dronedirector.json, no export
./dd ui     ~/Footage/trip     # moderation page (http://127.0.0.1:8765); no folder: start screen
./dd app    ~/Footage/trip     # the same page in a native window (pip install pywebview)
./dd export ~/Footage/trip     # export pieces from the plan -> ~/Footage/trip/cuts/
./dd cut    ~/Footage/trip     # scan + export in one go (--dry-run only shows the cuts)
```

Strictness presets set all detector thresholds at once: `--preset strict | balanced | lenient`
(balanced is the default; length params are not touched). On the page they are buttons above the params.

Single cutting params can be set with flags (`./dd scan --min-len 6 --speed-jump 1.8`), export ones with
`--codec hevc --bitrate 130M --jobs 4 --force`. `./dd <command> -h` lists all flags.

Tests: `.venv/bin/pip install -r requirements-dev.txt && .venv/bin/python -m pytest`.

## The plan: one JSON, both output and input

`<folder>/dronedirector.json` is written by every run and every edit on the page:

```jsonc
{
  "params":  { "min_len": 8, "jerk": 0.02, ... },        // detector thresholds
  "export":  { "out": "cuts", "codec": "source", "encoder": "auto", "bitrate": "source", "jobs": 3 },
  "summary": { "pieces": 27, "seconds": 504.4, "exported": 27, "markers": 198 },
  "clips": [{
    "file": "DJI_..._0454_D.MP4", "duration": 17.5,
    "edits": {                                            // user edits
      "allow":    [{ "type": "speed", "start": 11.44, "end": 12.65 }],  // whitelisted markers
      "pinned":   [{ "start": 8.1, "end": 17.48 }],                      // manual bounds
      "excluded": [{ "start": 3.7, "end": 16.9 }]                        // do not export
    },
    "markers":  [{ "type": "speed", "start": 11.44, "end": 12.65, "value": 2.88, "threshold": 1.6, "allowed": true, ... }],
    "segments": [{ "start": 8.1, "end": 17.48, "status": "ok", "kind": "pinned", "enabled": true,
                   "name": "DJI_..._0454_01", "exported": false, "motion": "left+pull-out", ... }]
  }]
}
```

The next run (`scan`, `ui`, `export`, `cut`) takes params and edits from the plan and recomputes
markers and pieces. Command-line flags override the plan's params; `--reset` starts from scratch;
`--plan other.json` uses another plan.

- **An allowed marker** does not cut, and only that marker changes: all other thresholds stay the
  same. The allowance is tied to the place and the detector type, so it survives recomputing with
  other params.
- **Manual bounds** (dragged edge, typed time, "Take it anyway", "+ piece") are used as they are
  and replace the auto piece at that spot.
- **Do not export** turns an auto piece off; on export its file is deleted from `cuts/`.

## Moderation page

- Top: cutting params (changed ones are highlighted; Enter or leaving the field recomputes),
  export settings, "Export N pieces", "Rescan folder" (new clips), "Re-analyze all" (every clip from
  scratch) and "Reset edits" (all allowed markers, manual and excluded pieces) buttons, progress.
- Left: one row per clip with ▶, a timeline with the speed curve, detector markers (jerk, motion
  change, speed jump, tracking lost, length split) and pieces (to export, manual, short, do not
  export, ✓ exported). Clicking an empty spot seeks the player.
- Right: the player (light 960×540 proxies from `.dronedirector/proxy`) and everything about the
  selection:
  - **marker**: time, value and threshold, the params behind it, *what would change if it were
    allowed* (or which markers still cut here), an "Allow marker" button;
  - **piece**: bounds (field, "← from player", I / O keys, dragging edges with the edge frame
    shown in the player), length, motion, file and preview after export, "Do not export" /
    "Back to auto bounds".
- Keys: Space play/pause, ← → ±1 s (Shift ±5 s), I / O set piece start / end.

## How it cuts

OpenCV optical flow (960×540) gives per-frame camera shift, rotation and scale; from that, the
speed at which the frame edges move. Detectors:

| Marker | Fires when | Params |
|---|---|---|
| Jerk | fast oscillation on top of smooth motion exceeds a threshold (absolute, a share of speed, or a spike over the 5 s background) | `jerk`, `jerk_rel`, `spike`, `spike_min` |
| Motion change | the smoothed velocity changes by more than a threshold within 1 s | `change`, `change_rel` |
| Speed jump | speed changes by more than `speed_jump` times within 2 s (except acceleration/braking at the recording edges) | `speed_jump`, `speed_eps`, `speed_edge` |
| Tracking lost | nothing to track for over 0.5 s (water, sky) | — |
| Length split | a piece longer than `max_len` is split into equal parts | `max_len` |

Good stretches between markers, with a `trim` margin, become pieces; those shorter than `min_len`
are not exported. Gradual drift of direction/speed (`drift`, `speed_drift`) is off by default.

## Color and encoding

- **Colour is never changed.** Pieces keep the source's colour and its tags: DJI HLG footage stays
  HLG / BT.2020, ready for your own grade. Grading to Rec.709 is coming later (every grade is a matter
  of taste). The page's player and the previews convert HLG to Rec.709 for viewing only.
- `codec`: **source** (default) keeps the source's codec and bit depth (HEVC Main10 for DJI HLG);
  **H.264** High 8-bit when a stock site asks for H.264 (8 bits leave less room to grade HLG);
  **HEVC** Main10. Each piece keeps the camera make and model (QuickTime tags) and `creation_time` =
  shooting time + piece start; no audio. DJI's per-frame data tracks (`djmd`, `dbgi`) are not carried:
  ffmpeg cannot write them to mp4.
- **Flight data is kept.** A scan copies the `djmd` track (position, speed, drone and gimbal angles, camera
  settings; about 0.5 MB per minute) and the clip's SRT file to `.dronedirector/flight/`, so they are not lost
  with the original clip. `dbgi` is not kept. The data contains the location and the drone's serial number and is
  never uploaded ([PRIVACY.md](PRIVACY.md)).
- Quality: a re-encode, not a lossless cut (DJI puts a keyframe every second, so a stream copy could not
  cut where the piece starts). HEVC 10-bit at `source` bitrate measures PSNR ≈ 44 dB, SSIM ≈ 0.99 against
  the source: no visible difference.
- `bitrate: source` (default) takes the source clip's bitrate as is in the same codec (like Gyroflow) or
  ×1.7 from HEVC to H.264, within 20–200 Mbit/s (a 75 Mbit/s Air 3S clip → 75M HEVC, ≈ 128M H.264); a fixed value
  like `100M` is used as is. The value used is written to `segments.csv`.
- Encoding is hardware (VideoToolbox): ≈ 1.3 min of work per minute of video with 3 jobs.
  `encoder: sw` uses x264 / x265 (CRF 16) when the ffmpeg has them (Homebrew's does, the app's
  LGPL build does not). macOS gives no hardware encoder to an x86 ffmpeg under Rosetta.
- A piece counts as exported when a file with the same bounds and codec setting is in `cuts/`;
  changing the codec re-exports everything, and so do pieces from the old graded export.

## Where things live

```
<folder>/dronedirector.json        the plan
<folder>/.dronedirector/cache/     per-frame camera motion (npz)
<folder>/.dronedirector/proxy/     player proxies for the page
<folder>/.dronedirector/luts/      display LUT for the player and previews
<folder>/.dronedirector/flight/    raw DJI flight data of each clip (djmd, SRT; json: packet times and sizes)
<folder>/.dronedirector/versions/  clips that were different here and in cold storage: the older ones
<folder>/.dronedirector/cold.json  in cold storage: size, time and SHA-256 of every file
~/Library/Application Support/DroneDirector/projects.json  the list of projects and the settings of cold storage
~/Library/Application Support/DroneDirector/projects/      what is kept of each project for work without its footage
<folder>/cuts/                     <clip>_NN.mp4, segments.csv, _preview/
~/Library/Application Support/DroneDirector/   recent folders, settings (data-sharing choices), outbox, update check
~/Library/Logs/DroneDirector/                  app log
```

## License

[MIT](LICENSE). The app bundles an LGPL build of [FFmpeg](https://ffmpeg.org).

<sub>Powered by [Pack4Back](https://pack4back.com).</sub>
