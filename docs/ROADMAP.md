# Roadmap

DroneDirector turns a folder of raw drone clips into separate, ready-to-use pieces. It runs on your
computer, it is free and open source, and the final say on every cut is yours.

The next step is to make it **know how the drone flew**. DJI records position, speed and gimbal angles
inside the video file. With that data the app can tell a real change of flight from an effect of
perspective, and cut more like a person would.

A stage is finished when its check passes, not on a date. Stages can change with your feedback:
[open an issue](https://github.com/mogadanez/DroneDirector/issues) if something is missing or in the
wrong order.

## v0.2: Results you can rely on

- Automatic tests and a cutting benchmark on real footage, run before every release
- A clip replaced by another one with the same name is analyzed again
- Changing the bitrate or the encoder exports the pieces again
- Piece names stay the same when the cuts are recomputed
- Vertical and other non-16:9 footage is measured correctly
- Shooting date and camera model survive the trip through DaVinci Resolve
- D-Log M footage is recognized and shown with normal contrast in the player
- Raw flight data is kept next to the project

**Done when** the tests run in CI and recomputing a folder does not rename or needlessly re-export
its pieces.

## v0.3: Knows how the drone flew

- Reads flight data from the video file, or from an SRT file next to it
- Every marker says why it is there: the drone accelerated, it turned, or the flight was steady
- Shot types: fly-over, orbit, push-in, top-down, hover
- Fast review from the keyboard: accept, reject, next doubtful piece
- Optional: write the shooting location into exported pieces

**Done when** at least 80 % of pieces are accepted without changes on five folders from different
people. On our reference folder it is 67 % today.

## v0.4: Into any editor, without an extra encode

- DaVinci Resolve Studio projects built from the original clips
- FCPXML for Final Cut Pro and the free version of DaVinci Resolve
- XML for Premiere Pro
- Handles: spare frames around each piece, so its bounds can still be moved in the editor

**Done when** a plan with 30 or more pieces opens in all three editors with frame-accurate cuts.

## v0.5: Ready for stock

- Profiles for stock sites, with checks of length, codec, frame rate, size, colour and sound
- Warnings about exposure, sharpness and a tilted horizon; nothing is dropped automatically
- Metadata editor with CSV export
- Optional drafts of titles and keywords, with a local model or your own API key

**Done when** two stock sites accept a real set without manual changes to the CSV.

## v0.6: The best of what you shot

- Similar takes are grouped, and the best one is suggested
- Detector thresholds tuned on data that users chose to share
- Search by meaning, on your computer
- Machine-readable command line output, then an MCP server on top of it

## v1.0

The whole path, from the memory card to accepted clips, tested on a real trip. No new features
between v0.6 and v1.0.

## Not planned

- Editing pieces together into a film
- A mobile app
- Processing footage in our cloud

A Windows version depends on demand: tell us if you need it.

## Privacy

None of this changes the basic rule: your video never leaves your computer, and nothing is sent unless
you turn it on. Flight data contains your location and the drone's serial number. They are never
uploaded.
