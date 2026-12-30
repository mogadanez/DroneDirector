"""Moving projects to cold storage and back (dronedirector/cold.py)."""
import errno
import json
import os
import shutil
import stat
import threading
import time

import pytest

from dronedirector import cold, disk, library
from dronedirector.project import Project
from tests.helpers import ALLOW, allowed, make, opened, put, tree

PLAN = ("dronedirector.json", ".dronedirector/history.json")


@pytest.fixture
def place(tmp_path, monkeypatch):
    """A project "trip" on this computer and an empty cold storage."""
    monkeypatch.setattr(cold, "CHUNK", 4096)
    monkeypatch.setattr(cold, "SPARE", 0)
    monkeypatch.setattr(disk, "WAIT", 6)
    (tmp_path / "nas").mkdir()
    library.settings(on=True, path=str(tmp_path / "nas"))
    make(tmp_path / "work" / "trip")
    return tmp_path


def move(pid, way, name=None, ok=True):
    p = cold.pending(pid)
    way, src, dst = (p["way"], p["src"], p["dst"]) if p else (way, *cold.target(library.entry(pid), way, name))
    t = cold.Transfer(pid, way, src, dst).run(background=False)
    assert (t.error is None) == ok, (t.error, t.log)
    return t


def copied(t):
    return sorted(r["file"] for r in t.records.values() if r.get("sha") and f"  {r['file']}" in t.log)


def test_out_and_back(place):
    work, nas = place / "work/trip", place / "nas/trip"
    pr, e = opened(work)
    pr.apply(dict(edits={"A": ALLOW(3)}))
    before = tree(work)
    times = {f: (work / f).stat().st_mtime for f in ("A.MP4", "cuts/B_01.mp4")}
    t = move(e["id"], "out")
    assert not work.exists() and t.left == []
    assert tree(nas, PLAN) == {k: v for k, v in before.items() if k not in PLAN}
    assert allowed(nas) == 3
    assert {f: (nas / f).stat().st_mtime for f in times} == times
    e = library.entry(e["id"])
    assert (e["folder"], e["home"], e["cold"]) == (None, str(work), str(nas))
    assert cold.pending(e["id"]) is None

    t = move(e["id"], "back")
    assert tree(work, PLAN) == {k: v for k, v in before.items() if k not in PLAN}
    assert allowed(work) == 3 and nas.exists()
    e = library.entry(e["id"])
    assert (e["folder"], e["cold"]) == (str(work), str(nas))


def test_second_time_only_changes_are_copied(place):
    work, nas = place / "work/trip", place / "nas/trip"
    e = opened(work)[1]
    move(e["id"], "out")
    move(e["id"], "back")
    pr = opened(work)[0]
    pr.apply(dict(edits={"A": ALLOW(5)}))
    put(work / "cuts/A_01.mp4", 9500, "new cut")
    (work / "cuts/B_01.mp4").unlink()                       # no longer in the plan
    t = move(e["id"], "out")
    assert copied(t) == ["cuts/A_01.mp4"]
    assert allowed(nas) == 5
    assert (nas / "cuts/A_01.mp4").stat().st_size == 9500 and not (nas / "cuts/B_01.mp4").exists()
    assert not work.exists()


def test_footage_deleted_here_stays_in_cold_storage(place):
    work, nas = place / "work/trip", place / "nas/trip"
    e = opened(work)[1]
    move(e["id"], "out")
    move(e["id"], "back")
    (work / "B.MP4").unlink()
    move(e["id"], "out")
    assert (nas / "B.MP4").exists()


def test_graded_renders_are_the_users_files(place):
    work, nas = place / "work/trip", place / "nas/trip"
    put(work / "cuts/graded/A_01.mp4", 700, "render")
    e = opened(work)[1]
    move(e["id"], "out")
    move(e["id"], "back")
    shutil.rmtree(work / "cuts/graded")
    (work / "cuts/A_01.mp4").unlink()
    move(e["id"], "out")
    assert (nas / "cuts/graded/A_01.mp4").exists() and not (nas / "cuts/A_01.mp4").exists()


def test_names_spelled_in_two_ways(place):
    """é as one character here and as two on the other disk is the same file."""
    work, nas = place / "work/trip", place / "nas/trip"
    put(work / "\u00e9.txt", 10, "x")
    e = opened(work)[1]
    nas.mkdir()
    shutil.copy2(work / "\u00e9.txt", nas / "e\u0301.txt")
    shutil.copy2(work / "A.MP4", nas / "A.MP4")
    t = move(e["id"], "out")
    assert t.left == [] and not work.exists() and len(list(nas.glob("*.txt"))) == 1


def test_locked_file_stays_and_is_named(place):
    work = place / "work/trip"
    e = opened(work)[1]
    os.chflags(work / "B.MP4", stat.UF_IMMUTABLE)
    t = move(e["id"], "out")
    os.chflags(work / "B.MP4", 0)
    assert t.left == ["B.MP4"] and "B.MP4" in t.status and list(tree(work)) == ["B.MP4"]


@pytest.mark.parametrize("way", ["out", "back"])
def test_cold_storage_goes_away_at_the_last_step(place, monkeypatch, way):
    work, nas = place / "work/trip", place / "nas"
    e = opened(work)[1]
    if way == "back":
        move(e["id"], "out")
        edit(nas / "trip", 7)
    real = cold.Transfer.finish

    def lost(self):
        nas.rename(place / "unplugged")
        real(self)
    with monkeypatch.context() as m:
        m.setattr(cold.Transfer, "finish", lost)
        t = move(e["id"], way, ok=False)
    assert "not reachable" in t.error and "Resume" in t.error
    (place / "unplugged").rename(nas)
    move(e["id"], None)
    if way == "back":
        assert allowed(work) == 7
    assert work.exists() == (way == "back")


def test_stop_and_resume_inside_a_file(place, monkeypatch):
    monkeypatch.setattr(cold, "WORKERS", 1)
    work, nas = place / "work/trip", place / "nas/trip"
    e = opened(work)[1]
    src, dst = cold.target(library.entry(e["id"]), "out")
    t = cold.Transfer(e["id"], "out", src, dst)
    add = t.add

    def stop_in_a_clip(n):
        part = nas / "A.MP4.ddpart"
        if part.exists() and part.stat().st_size >= 5 * 4096:
            t.stopping.set()
        add(n)
    t.add = stop_in_a_clip
    t.run(background=False)
    assert "Resume" in t.error
    assert (work / "A.MP4").exists() and (work / "dronedirector.json").exists()       # nothing is deleted
    assert not (nas / "A.MP4").exists() and (nas / "A.MP4.ddpart").exists()
    assert not (nas / "dronedirector.json").exists()        # half a copy does not look like a project
    done = t.done

    written, write = [], cold._write_all
    monkeypatch.setattr(cold, "_write_all", lambda f, b: (written.append((f.name, len(b))), write(f, b)))
    t = move(e["id"], None)
    clip = sum(n for f, n in written if f.endswith("A.MP4.ddpart"))
    assert 0 < clip < 50_000 - 3 * 4096                     # went on from the middle
    assert t.first > 0 and t.first <= done
    assert not work.exists() and (nas / "A.MP4").stat().st_size == 50_000
    assert not list(nas.rglob("*.ddpart"))


def test_a_damaged_copy_is_made_again(place, monkeypatch):
    work, nas = place / "work/trip", place / "nas/trip"
    e = opened(work)[1]
    original, seen, real = (work / "A.MP4").read_bytes(), [], cold._to_disk

    def flip(f):
        real(f)
        if f.name.endswith("A.MP4.ddpart") and not seen:
            seen.append(1)
            f.seek(100)
            f.write(b"xxxx")
    monkeypatch.setattr(cold, "_to_disk", flip)
    move(e["id"], "out")
    assert seen and (nas / "A.MP4").read_bytes() == original


def test_nothing_is_deleted_when_one_file_cannot_be_copied(place, monkeypatch):
    work, nas = place / "work/trip", place / "nas/trip"
    e = opened(work)[1]
    before, real = tree(work), cold._to_disk

    def flip(f):
        real(f)
        if f.name.endswith("B.MP4.ddpart"):
            f.seek(100)
            f.write(b"xxxx")
    monkeypatch.setattr(cold, "_to_disk", flip)
    t = move(e["id"], "out", ok=False)
    assert "B.MP4" in t.error and "nothing is deleted" in t.error
    assert tree(work) == before and not (nas / "B.MP4").exists()
    assert library.entry(e["id"])["folder"] == str(work)
    monkeypatch.setattr(cold, "_to_disk", real)
    t = move(e["id"], None)
    assert copied(t) == ["B.MP4"] and not work.exists()


def test_disk_full(place, monkeypatch):
    work = place / "work/trip"
    e = opened(work)[1]
    before = tree(work)

    def full(f, b):
        raise OSError(errno.ENOSPC, "No space left on device")
    with monkeypatch.context() as m:
        m.setattr(cold, "_write_all", full)
        t = move(e["id"], "out", ok=False)
    assert "full" in t.error and tree(work) == before
    with monkeypatch.context() as m:
        m.setattr(shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(100, 90, 10))
        assert "not enough space" in move(e["id"], None, ok=False).error
        assert cold.check(library.entry(e["id"]), "out")["enough"] is False
    move(e["id"], None)
    assert not work.exists()


@pytest.mark.parametrize("returns", [True, False])
def test_disk_goes_away(place, monkeypatch, returns):
    monkeypatch.setattr(cold, "WORKERS", 2)
    work, nas, gone = place / "work/trip", place / "nas", place / "unplugged"
    e = opened(work)[1]
    before, real = tree(work), cold._to_disk
    unplugged = threading.Event()

    def unplug(f):
        real(f)
        if f.name.endswith("A.MP4.ddpart") and not unplugged.is_set():
            unplugged.set()
            nas.rename(gone)
            if returns:
                threading.Timer(2.5, lambda: gone.rename(nas)).start()
    monkeypatch.setattr(cold, "_to_disk", unplug)
    t = move(e["id"], "out", ok=returns)
    if not returns:
        assert "not reachable" in t.error and "Resume" in t.error
        assert tree(work) == before and not nas.exists()    # nothing was written to the empty mount point
        gone.rename(nas)
        move(e["id"], None)
    assert not work.exists()
    assert tree(nas / "trip", PLAN) == {k: v for k, v in before.items() if k not in PLAN}


def test_a_file_changed_after_the_check_is_not_deleted(place, monkeypatch):
    work = place / "work/trip"
    e = opened(work)[1]
    real = cold.Transfer.set_phase

    def late(self, phase, **more):
        real(self, phase, **more)
        if phase == "clean":
            put(work / "A.MP4", 777, "written at the last moment")
            put(work / "late.txt", 5, "x")
    monkeypatch.setattr(cold.Transfer, "set_phase", late)
    t = move(e["id"], "out")
    assert sorted(t.left) == ["A.MP4", "late.txt"]
    assert sorted(tree(work)) == ["A.MP4", "late.txt"] and "Left in" in t.status


def test_crash_while_deleting(place, monkeypatch):
    """The project is in cold storage already; half of the folder here must not count as deleted files."""
    work, nas = place / "work/trip", place / "nas/trip"
    e = opened(work)[1]
    before = tree(work)
    with monkeypatch.context() as m:
        m.setattr(cold.Transfer, "clean", lambda self: (_ for _ in ()).throw(RuntimeError("power cut")))
        move(e["id"], "out", ok=False)
    (work / "dronedirector.json").unlink()                  # the plan is deleted first
    (work / "cuts/A_01.mp4").unlink()
    e = library.entry(e["id"])
    assert e["folder"] is None and cold.pending(e["id"])["phase"] == "clean"
    with pytest.raises(disk.Expected):
        cold.give_up(e["id"])
    move(e["id"], None)
    assert not work.exists() and cold.pending(e["id"]) is None
    assert tree(nas, PLAN) == {k: v for k, v in before.items() if k not in PLAN}


# --- versions -------------------------------------------------------------------------------
def both_sides(place):
    """The project is back here and also in cold storage."""
    work, nas = place / "work/trip", place / "nas/trip"
    e = opened(work)[1]
    move(e["id"], "out")
    move(e["id"], "back")
    return work, nas, e["id"]


def edit(folder, t, edited=None):
    """Edit a copy as another computer would: without this computer's list of projects."""
    pr = Project(folder)
    pr.apply(dict(edits={"A": ALLOW(t)}))
    if edited:
        pr.edited = edited
        pr.compute()


def test_newer_in_cold_storage_wins(place):
    work, nas, pid = both_sides(place)
    edit(nas, 7)
    put(nas / "cuts/A_01.mp4", 9100, "exported on the other computer")
    move(pid, "out")
    assert allowed(nas) == 7 and (nas / "cuts/A_01.mp4").stat().st_size == 9100


def test_newer_in_cold_storage_comes_back(place):
    work, nas, pid = both_sides(place)
    edit(nas, 7)
    t = move(pid, "back")
    assert allowed(work) == 7 and copied(t) == []


def test_clocks_of_two_computers_disagree(place):
    work, nas, pid = both_sides(place)
    edit(nas, 7, edited=time.time() - 9000)                 # that computer is late; this copy was not touched
    move(pid, "back")
    assert allowed(work) == 7


def test_edited_on_both_sides(place):
    work, nas, pid = both_sides(place)
    edit(work, 4)
    edit(nas, 8)
    move(pid, "out")
    assert allowed(nas) == 8
    pr = Project(nas)
    pr.go(pr.history.pos - 1)                               # undo: the other version is one step back
    assert pr.edits["A"]["allow"][0]["start"] == 4


def test_work_done_here_is_not_lost_by_taking_the_project_again(place):
    """Back keeps what is newer here, and the next transfer still knows that it is newer."""
    work, nas, pid = both_sides(place)
    edit(work, 4)
    put(work / "cuts/A_01.mp4", 9300, "exported here")
    move(pid, "back")
    assert allowed(work) == 4 and (work / "cuts/A_01.mp4").stat().st_size == 9300
    move(pid, "out")
    assert allowed(nas) == 4 and (nas / "cuts/A_01.mp4").stat().st_size == 9300


def test_a_clip_replaced_on_both_sides_is_kept_twice(place):
    work, nas, pid = both_sides(place)
    now = time.time()
    older = put(work / "A.MP4", 333, "here", now - 500).read_bytes()
    newer = put(nas / "A.MP4", 444, "there", now - 100).read_bytes()
    move(pid, "out")
    assert (nas / "A.MP4").read_bytes() == newer
    assert [f.read_bytes() for f in (nas / ".dronedirector/versions").rglob("A.MP4")] == [older]


def test_same_size_but_other_content(place):
    """A copy made by hand: files of the same size are compared, not trusted."""
    work, nas = place / "work/trip", place / "nas/trip"
    e = opened(work)[1]
    shutil.copytree(work, nas)
    good = (work / "B.MP4").read_bytes()
    os.utime(nas / "A.MP4", (1e9, 1e9))                     # the same content, another time
    put(nas / "B.MP4", len(good), "damaged", 1e9)
    t = move(e["id"], "out")
    assert (nas / "B.MP4").read_bytes() == good and not work.exists()
    assert any("is different on both sides" in ln for ln in t.log)


def test_damage_in_cold_storage_is_noticed(place):
    work, nas = place / "work/trip", place / "nas/trip"
    e = opened(work)[1]
    move(e["id"], "out")
    st = (nas / "A.MP4").stat()
    b = bytearray((nas / "A.MP4").read_bytes())
    b[10] ^= 1
    (nas / "A.MP4").write_bytes(b)
    os.utime(nas / "A.MP4", (st.st_mtime, st.st_mtime))
    t = move(e["id"], "back")
    assert "A.MP4" in t.status and "may be failing" in t.status


# --- where to ---------------------------------------------------------------------------------
def test_names(place):
    e = opened(place / "work/trip")[1]
    put(place / "nas/trip/other.mov", 10, "someone else's folder")
    assert cold.target(library.entry(e["id"]), "out")[1].name == "trip 2"
    assert cold.target(library.entry(e["id"]), "out", "alps")[1].name == "alps"
    with pytest.raises(disk.Expected):
        cold.target(library.entry(e["id"]), "out", "../x")
    move(e["id"], "out", "alps")
    assert library.name(library.entry(e["id"])) == "alps"
    assert cold.target(library.entry(e["id"]), "back")[1] == place / "work/trip"
    put(place / "work/trip/other.mov", 10, "x")
    with pytest.raises(disk.Expected):
        cold.target(library.entry(e["id"]), "back")


def test_cancel(place, monkeypatch):
    work, nas = place / "work/trip", place / "nas/trip"
    e = opened(work)[1]
    before = tree(work)
    with monkeypatch.context() as m:
        m.setattr(cold.Transfer, "finish", lambda self: (_ for _ in ()).throw(RuntimeError("crash")))
        move(e["id"], "out", ok=False)
    assert nas.exists()
    cold.give_up(e["id"])
    assert not nas.exists() and tree(work) == before and cold.pending(e["id"]) is None


def back_again(place, clips=("A.MP4", "B.MP4")):
    """The project of place went to cold storage and came back: (work, nas, id)."""
    work, nas = place / "work/trip", place / "nas/trip"
    pid = opened(work)[1]["id"]
    move(pid, "out")
    move(pid, "back")
    return work, nas, pid


def anywhere(place, content):
    return [f.relative_to(place).as_posix() for f in place.rglob("*") if f.is_file() and f.read_bytes() == content]


def test_a_project_that_lies_in_the_cold_storage_folder_already(place):
    """It was there when cold storage was turned on: there is nothing to move."""
    nas = make(place / "nas/old")
    e = library.register(opened_plan(nas), None)
    d = library.load()
    d["projects"][0].update(folder=str(nas), cold=None)         # as in the list made from recent.json
    library._save(d)
    before = tree(nas)
    with pytest.raises(disk.Expected, match="already"):
        cold.target(library.entry(e["id"]), "out")
    library.look_in_cold()
    assert [(r["where"], r["only_cold"]) for r in library.rows()] == [("cold", True)]
    t = cold.Transfer(e["id"], "out", nas, nas).run(background=False)
    assert "same folder" in t.error and tree(nas) == before and cold.pending(e["id"]) is None


def opened_plan(folder):
    pr = Project(folder)
    pr.compute()
    return pr


@pytest.mark.parametrize("twice", [False, True])
def test_one_folder_under_two_names(place, monkeypatch, twice):
    """A link, or one share connected twice: the system does not know that it is the same folder."""
    work = place / "work/trip"
    e = opened(work)[1]
    (place / "nas/trip").symlink_to(work)
    before = tree(work)
    if twice:
        monkeypatch.setattr(cold.os.path, "samefile", lambda a, b: False)
    t = cold.Transfer(e["id"], "out", work, place / "nas/trip").run(background=False)
    assert "same folder" in t.error and tree(work) == before
    # the same for a transfer that is resumed, and for one that is cancelled
    disk.replace_text(library.kept(e["id"]) / "transfer.json", json.dumps(dict(
        way="out", src=str(work), dst=str(place / "nas/trip"), phase="clean", started=0,
        files={f: [s, m] for f, (s, m) in cold.listing(work)[0].items()})))
    disk.replace_text(library.kept(e["id"]) / "base.json", json.dumps(dict(
        edited=0, files={f: [s, m, "x"] for f, (s, m) in cold.listing(work)[0].items()})))
    t = cold.Transfer(e["id"], "out", work, place / "nas/trip").run(background=False)
    assert "same folder" in t.error and tree(work) == before


def test_the_copy_disappears_when_the_first_file_is_deleted(place, monkeypatch):
    """The last guard: nothing but the plan is deleted, and the plan is written back."""
    work, nas = place / "work/trip", place / "nas/trip"
    e = opened(work)[1]
    real = library.plan_id
    before = tree(work)
    with monkeypatch.context() as m:
        m.setattr(library, "plan_id", lambda f: real(f) if (work / PLAN[0]).exists() else None)
        t = move(e["id"], "out", ok=False)
    assert "nothing else is deleted" in t.error and tree(work) == before
    assert move(e["id"], "out").left == [] and not work.exists() and (nas / "A.MP4").exists()


def test_new_footage_with_old_names_in_the_same_project(place):
    """The folder is used again after the clips went to cold storage: DJI_0001.MP4 is another clip now."""
    work, nas, pid = back_again(place)
    old = (nas / "A.MP4").read_bytes()
    new = put(work / "A.MP4", 70_000, "new flight").read_bytes()
    t = move(pid, "out")
    assert (nas / "A.MP4").read_bytes() == new and t.aside == ["A.MP4"] and "both are kept" in t.status
    assert [p for p in anywhere(place, old) if p.startswith("nas/trip/.dronedirector/versions/")]


def test_new_footage_with_old_names_and_no_plan(place):
    """The same with a new folder: it is a new project, the one in cold storage stays as it is."""
    work, nas, pid = back_again(place)
    before = tree(nas)
    shutil.rmtree(work)
    put(work / "A.MP4", 70_000, "new flight 1")
    put(work / "B.MP4", 71_000, "new flight 2")
    e = opened(work)[1]
    assert e["id"] != pid
    library.look_in_cold()
    assert sorted((r["where"], r["id"] == pid) for r in library.rows()) == [("cold", True), ("here", False)]
    move(e["id"], "out")
    assert tree(nas) == before and (place / "nas/trip 2/A.MP4").stat().st_size == 70_000
    assert sorted(r["where"] for r in library.rows()) == ["cold", "cold"]


@pytest.mark.parametrize("way", ["out", "back"])
def test_another_project_took_the_place(place, way):
    """Between the question and the start, or before Resume."""
    work, nas, pid = back_again(place)
    src, dst = cold.target(library.entry(pid), way)
    shutil.rmtree(dst)
    other = opened_plan(make(dst, clips=("A.MP4",), size=9000))
    before = tree(place / "work"), tree(place / "nas")
    t = cold.Transfer(pid, way, src, dst).run(background=False)
    assert "another project" in t.error and (tree(place / "work"), tree(place / "nas")) == before
    assert library.plan_id(dst) == other.folder_id


@pytest.mark.parametrize("way", ["out", "back"])
def test_a_clip_cut_short_in_cold_storage(place, way):
    work, nas, pid = back_again(place)
    good = (work / "A.MP4").read_bytes()
    put(nas / "A.MP4", 5000, "A.MP4")
    move(pid, way)
    assert anywhere(place, good)


def test_a_copy_that_went_bad_in_cold_storage(place):
    """The same size and time, other bytes: found before the original is deleted."""
    work, nas, pid = back_again(place)
    good = {}
    for rel in ("A.MP4", "cuts/B_01.mp4"):
        good[rel], at = (nas / rel).read_bytes(), (nas / rel).stat().st_mtime
        put(nas / rel, len(good[rel]), "rot", at + 1)           # disks round the time
    t = move(pid, "out")
    assert not work.exists() and {rel: (nas / rel).read_bytes() for rel in good} == good
    assert sorted(t.bad_there) == sorted(good) and "may be failing" in t.status


def test_a_file_changed_here_with_the_same_size_and_time(place):
    """A tool that corrects a date inside the clip and gives the file its old time back."""
    work, nas, pid = back_again(place)
    size, at = (work / "A.MP4").stat().st_size, (work / "A.MP4").stat().st_mtime
    new = put(work / "A.MP4", size, "date corrected", at).read_bytes()
    t = move(pid, "out")
    assert not work.exists() and anywhere(place, new) and t.aside == ["A.MP4"]


def test_the_users_videos_among_the_pieces(place):
    """A name like a piece's does not make it a piece: segments.csv lists those."""
    work, nas = place / "work/trip", place / "nas/trip"
    for n in ("final_2026.mp4", "DJI_0042.mp4"):
        put(work / "cuts" / n, 700, n)
    work, nas, pid = back_again(place)
    (work / "cuts/final_2026.mp4").unlink()
    old = (nas / "cuts/DJI_0042.mp4").read_bytes()
    put(work / "cuts/DJI_0042.mp4", 800, "again")
    move(pid, "out")
    assert (nas / "cuts/final_2026.mp4").exists() and anywhere(place, old)


def test_nothing_is_written_through_a_link(place):
    work, nas, pid = back_again(place)
    shutil.rmtree(work)
    outside = put(place / "other disk/A_01.mp4", 400, "not ours").read_bytes()
    work.mkdir()
    (work / "cuts").symlink_to(place / "other disk")
    t = cold.Transfer(pid, "back", nas, work).run(background=False)
    assert "is a link" in t.error and (place / "other disk/A_01.mp4").read_bytes() == outside
    assert os.listdir(place / "other disk") == ["A_01.mp4"]


def test_names_that_differ_in_letter_case(place):
    """One name for most disks, but two clips."""
    work, nas, pid = back_again(place)
    old = (nas / "A.MP4").read_bytes()
    (work / "A.MP4").unlink()
    new = put(work / "a.mp4", 60_000, "another clip").read_bytes()
    move(pid, "out")
    assert not work.exists() and anywhere(place, old) and anywhere(place, new)


def test_cancel_keeps_a_copy_whose_original_changed(place, monkeypatch):
    work, nas = place / "work/trip", place / "nas/trip"
    pid = opened(work)[1]["id"]
    monkeypatch.setattr(cold.Transfer, "finish", lambda self: (_ for _ in ()).throw(disk.Expected("stopped")))
    move(pid, "out", ok=False)
    old = (work / "A.MP4").read_bytes()
    put(work / "A.MP4", 100, "x")
    cold.give_up(pid)
    assert (nas / "A.MP4").read_bytes() == old and not (nas / "B.MP4").exists()


def test_cancel_leaves_what_was_there_before(place, monkeypatch):
    work, nas = place / "work/trip", place / "nas/trip"
    e = opened(work)[1]
    nas.mkdir()
    shutil.copy2(work / "A.MP4", nas / "A.MP4")             # copied by hand
    with monkeypatch.context() as m:
        m.setattr(cold.Transfer, "finish", lambda self: (_ for _ in ()).throw(RuntimeError("crash")))
        move(e["id"], "out", ok=False)
    cold.give_up(e["id"])
    assert sorted(tree(nas)) == ["A.MP4"]


def test_links_and_junk(place):
    work, nas = place / "work/trip", place / "nas/trip"
    e = opened(work)[1]
    (work / ".DS_Store").write_bytes(b"x")
    (work / "cuts/.DS_Store").write_bytes(b"x")
    (work / "link").symlink_to(place)
    (work / "cuts/x.tmp.mp4").write_bytes(b"a stopped export")
    assert cold.check(library.entry(e["id"]), "out")["links"] == ["link"]
    t = move(e["id"], "out")
    assert sorted(t.left) == ["cuts/x.tmp.mp4", "link"]     # not copied, so not deleted either
    assert set(tree(work)) <= {"cuts/x.tmp.mp4", ".DS_Store", "cuts/.DS_Store"}
    assert not list(nas.rglob(".DS_Store"))


def test_sums_file(place):
    work, nas = place / "work/trip", place / "nas/trip"
    e = opened(work)[1]
    move(e["id"], "out")
    d = json.loads((nas / ".dronedirector/cold.json").read_text())
    assert d["id"] == e["id"] and set(d["files"]) == set(tree(nas))
    assert all(cold._plain_sum(nas / f) == v[2] for f, v in d["files"].items())
