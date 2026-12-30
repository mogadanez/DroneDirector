# Privacy

DroneDirector works offline. Your video never leaves your computer, and nothing about you or your footage is
sent anywhere unless you turn it on. **⚙** in the toolbar (also on the start screen) has two sharing options,
both **off by default**, and **What exactly is sent** next to them shows the real data before you decide. The
only request made by default is the daily new-version check (below), which sends no data.

## Anonymous usage statistics and error reports

When on:

- **Usage events** go to Google Analytics 4: the app was opened, a folder was opened or scanned, an
  export finished, a project was moved to or from cold storage, params, presets or export settings were
  changed, a marker was allowed or a piece was edited. Each event carries only counts, timings and setting names (for example: 21 clips, 26 pieces,
  8.6 minutes of video, codec h264). The events are linked by a random install id, plus the app and macOS
  versions.
- **Error reports** go to Sentry: the error message and the stack trace, the app and macOS versions and
  the install id. Your home folder is replaced by `~`. The computer name and local variables are not sent.

No file names, folder paths, video, frames, GPS or personal data are sent.

## Cutting data

When on, the app uploads the folder's cutting data after each export and when you close it (if you
exported or corrected something in that folder) to Pack4Back
([pack4back.com](https://pack4back.com)), where it is used only to tune DroneDirector's detectors and presets.
It contains:

- the per-frame camera motion measured by the analysis (shift, rotation, zoom, tracking quality);
- the markers the detectors found, the pieces and your corrections: allowed markers, moved, added and
  excluded pieces;
- the params, the preset and the export settings;
- per clip: frame rate, duration, resolution, codec, colour transfer and the camera model tag (for
  example "DJI Air3s");
- the install id, a random id of the folder and the app and macOS versions.

It contains no video, frames, file names, folder paths, capture times or GPS. Data that has not changed since
the last upload is not sent again. If the upload fails, it waits on your computer and is retried the next time
the app starts.

## Flight data

DJI drones record flight data in the video file: position, speed, drone and gimbal angles, camera settings,
time and the drone's serial number. Exported pieces do not have it, so the app copies it, and the clip's SRT
file if there is one, to the hidden `.dronedirector/flight` folder next to your clips. That way it is not lost
when you delete the original clips.

It stays on your computer. None of the options above sends it. If you give someone the footage folder, the
hidden folder goes with it and shows where you flew, just as the original clips do: delete
`.dronedirector/flight` first if you do not want that.

## Projects and cold storage

The list of your projects, with their folders, and a copy of each project's plan, analysis and player copies (small
versions of the clips) are kept on this computer in `~/Library/Application Support/DroneDirector`. They are not sent
anywhere. Removing a project from the list deletes its copy there. Cold storage is a folder you pick: the app copies
projects only to it and back.

To show what each project is on, the app looks at the list of connected disks and asks macOS for their kind. On SD
cards it looks for clips in the top folder and in `DCIM`, to offer them. The kind and name of a disk are kept in the
list of projects and are not sent anywhere. macOS may ask you to allow access to such a disk.

## New-version check

Once a day the app asks GitHub (`api.github.com`) for the latest DroneDirector release and shows a link when
there is a newer one. The request carries nothing about you or your footage; GitHub sees your IP address, as
with any web request. It is on by default; turn it off with **Check for new versions** in ⚙.

## Feedback

**Send feedback** (start screen and the help panel) sends your message to the developer through Sentry, with
the email address if you enter one, and the last part of the app log if you leave that box ticked (the log has
no video; your home folder is replaced by `~`).

## Your data

Turn either option off at any time; nothing more is sent. To have your cutting data deleted, open an issue at
[github.com/mogadanez/DroneDirector](https://github.com/mogadanez/DroneDirector/issues) with the install id shown
on the start screen.

Builds made from this source code without the project's keys send nothing at all and do not show these
options.
