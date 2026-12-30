"""Raw flight data kept by a scan (dronedirector/flight.py). Needs ffmpeg, no footage."""
import json
import subprocess
import time

import pytest

from dronedirector import analyze, flight, jobs, server, telemetry
from dronedirector.ffbin import FFMPEG, FFPROBE
from dronedirector.project import Project


def make_clip(path, words=("one", "two", "three"), seconds=2):
    """A small clip with a "djmd" data track. ffmpeg cannot write one, so it makes a subtitle track
    and its tags are renamed in the file."""
    subs = path.with_suffix(".subs.srt")
    subs.write_text("".join(f"{i + 1}\n00:00:00,{i * 200:03d} --> 00:00:00,{i * 200 + 150:03d}\n{w}\n\n"
                            for i, w in enumerate(words)))
    video = ["-f", "lavfi", "-i", f"testsrc2=s=320x180:r=30:d={seconds}"]
    extra = ["-i", str(subs), "-map", "0:v", "-map", "1:s", "-c:s", "mov_text"] if words else []
    subprocess.run([FFMPEG, "-v", "error", "-y", *video, *extra, "-c:v", "mpeg4", str(path)], check=True)
    subs.unlink()
    if words:
        b = path.read_bytes()
        assert b.count(b"tx3g") == 1 and b.count(b"sbtl") == 1
        path.write_bytes(b.replace(b"tx3g", b"djmd").replace(b"sbtl", b"meta"))
    return path


def packets(clip):
    """(pts, bytes) of each flight data packet, read from the clip at the offsets ffprobe gives:
    not the way flight.py copies them."""
    index, _ = flight.track(clip)
    out = subprocess.run([FFPROBE, "-v", "error", "-ignore_editlist", "1", "-select_streams", str(index),
                          "-show_entries", "packet=pts,size,pos", "-of", "json", str(clip)],
                         capture_output=True, text=True, check=True)
    b = clip.read_bytes()
    return [(p["pts"], b[int(p["pos"]):int(p["pos"]) + int(p["size"])])
            for p in json.loads(out.stdout)["packets"]]


@pytest.fixture
def folder(tmp_path):
    make_clip(tmp_path / "A.MP4")
    return tmp_path


def scan(folder):
    pr = Project(folder)
    job = jobs.Job("scan")
    jobs.scan(job, pr, proxies=False)
    assert job.error is None, job.log
    return pr, job


def files(folder):
    d = folder / ".dronedirector" / "flight"
    return {f.relative_to(d).as_posix(): (f.read_bytes(), f.stat().st_mtime_ns) for f in d.rglob("*") if f.is_file()}


def test_track_is_copied_byte_for_byte(folder):
    pr, _ = scan(folder)
    clip = folder / "A.MP4"
    src = packets(clip)
    info = flight.read_info(pr.flight_file(clip))
    assert b"three" in b"".join(b for _, b in src)
    assert pr.flight_file(clip).with_suffix(".djmd").read_bytes() == b"".join(b for _, b in src)
    assert info["pts"] == [t for t, _ in src]
    assert info["sizes"] == [len(b) for _, b in src]
    assert info["records"] == info["frames"] == len(src)
    assert info["time_base"].startswith("1/")


def test_second_scan_does_nothing(folder):
    scan(folder)
    before = files(folder)
    _, job = scan(folder)
    assert files(folder) == before
    assert job.total == 0


def test_clip_without_flight_data(tmp_path):
    clip = make_clip(tmp_path / "B.MP4", words=())
    pr, _ = scan(tmp_path)
    assert flight.kept(clip, pr.flight_file(clip))              # not looked for again
    assert set(files(tmp_path)) == {"B.json"}


def test_folder_analyzed_earlier_gets_its_flight_data(folder, monkeypatch):
    pr, _ = scan(folder)
    for f in (folder / ".dronedirector" / "flight").iterdir():
        f.unlink()
    monkeypatch.setattr(analyze, "motion", lambda *a: pytest.fail("analyzed again"))
    scan(folder)
    assert set(files(folder)) == {"A.djmd", "A.json"}


def test_opening_an_old_folder_scans_it_once(folder, monkeypatch):
    make_clip(folder / "B.MP4", words=())                       # nothing to keep: must not scan every time
    monkeypatch.setattr(telemetry, "event", lambda *a, **kw: None)
    jobs.scan(jobs.Job("scan"), Project(folder))
    for f in (folder / ".dronedirector" / "flight").iterdir():
        f.unlink()
    app = server.App()
    app.project = Project(folder)
    app.autoscan()
    end = time.time() + 30
    while app.busy() and time.time() < end:
        time.sleep(0.05)
    assert app.job.error is None and not app.busy()
    assert set(files(folder)) == {"A.djmd", "A.json", "B.json"}
    app.job = None
    app.autoscan()
    assert app.job is None


def test_clip_in_a_subfolder(tmp_path):
    (tmp_path / "day1").mkdir()
    make_clip(tmp_path / "day1" / "A.MP4")
    scan(tmp_path)
    assert set(files(tmp_path)) == {"day1/A.djmd", "day1/A.json"}


def test_srt_file_added_later_and_deleted(folder):
    pr, _ = scan(folder)
    clip, srt = folder / "A.MP4", folder / "A.SRT"
    srt.write_text("1\nposition\n")
    assert not flight.kept(clip, pr.flight_file(clip))
    scan(folder)
    assert files(folder)["A.srt"][0] == b"1\nposition\n"
    assert set(files(folder)) == {"A.djmd", "A.srt", "A.json"}  # nothing set aside: the same clip
    srt.unlink()
    assert flight.kept(clip, pr.flight_file(clip))
    flight.keep(clip, pr.flight_file(clip))                     # even when it is read again
    assert "A.srt" in files(folder) and flight.kept(clip, pr.flight_file(clip))


def test_data_of_a_replaced_clip_is_not_lost(folder):
    scan(folder)
    old = files(folder)["A.djmd"][0]
    make_clip(folder / "A.MP4", words=("another", "flight"), seconds=3)
    scan(folder)
    now = files(folder)
    assert b"another" in now["A.djmd"][0]
    assert now["A.old1.djmd"][0] == old
    make_clip(folder / "A.MP4", words=(), seconds=4)            # and one without flight data
    pr, _ = scan(folder)
    assert set(files(folder)) == {"A.json", "A.old1.djmd", "A.old1.json", "A.old2.djmd", "A.old2.json"}
    assert flight.kept(folder / "A.MP4", pr.flight_file(folder / "A.MP4"))


def test_stopped_copy_leaves_nothing_behind(folder, monkeypatch):
    clip, info_file = folder / "A.MP4", Project(folder).flight_file(folder / "A.MP4")

    def broken(cmd):
        next(a for a in cmd if a.endswith(".tmp.djmd"))
        info_file.with_suffix(".tmp.djmd").write_bytes(b"half")
        raise RuntimeError("Input/output error")
    monkeypatch.setattr(flight, "run_ff", broken)
    with pytest.raises(RuntimeError):
        flight.keep(clip, info_file)
    assert files(folder) == {}
    assert not flight.kept(clip, info_file)


def test_unreadable_clip_does_not_stop_the_others(folder):
    (folder / "Z.MP4").write_bytes(b"not a video")
    job = jobs.Job("scan")
    jobs.scan(job, Project(folder), proxies=False)
    assert "Z: flight data (cannot read it" in job.error
    assert set(files(folder)) == {"A.djmd", "A.json"}
