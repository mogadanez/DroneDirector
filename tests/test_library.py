"""The list of projects, migration from recent folders, work without the footage, Find media."""
import json
import shutil
import time

import pytest

from dronedirector import cold, disk, jobs, library, server
from dronedirector.project import Project
from tests.helpers import ALLOW, allowed, make, opened, put, tree


def row(pid):
    return next(r for r in library.rows() if r["id"] == pid)


def recent(support, *folders):
    (support / "recent.json").write_text(json.dumps(
        [dict(folder=str(f), opened=1000.0 + i) for i, f in enumerate(folders)]))


# --- migration ------------------------------------------------------------------------------
def test_recent_folders_become_projects(tmp_path, support):
    a = make(tmp_path / "a")
    pr = Project(a)                                 # opened by 0.1.10: a plan without "edited"
    pr.apply(dict(edits={"A": ALLOW(3)}))
    plan = json.loads((a / "dronedirector.json").read_text())
    del plan["edited"]
    (a / "dronedirector.json").write_text(json.dumps(plan))
    recent(support, a, tmp_path / "gone")
    before = (support / "recent.json").read_bytes()
    rows = library.rows()
    assert [(r["name"], r["where"], r["opened"]) for r in rows] == [("gone", "offline", 1001.0), ("a", "here", 1000.0)]
    assert rows[1]["id"] == pr.folder_id and rows[1]["clips"] == 2
    assert (support / "recent.json").read_bytes() == before
    e = opened(a)[1]
    assert e["id"] == pr.folder_id and len(library.rows()) == 2
    assert allowed(a) == 3


def test_edited_of_an_old_plan_is_its_last_change_not_its_last_opening(tmp_path):
    a = make(tmp_path / "a")
    pr = Project(a)
    pr.apply(dict(edits={"A": ALLOW(3)}))
    when = pr.history.items[-1]["t"]
    plan = json.loads((a / "dronedirector.json").read_text())
    del plan["edited"]
    (a / "dronedirector.json").write_text(json.dumps(plan))
    pr = Project(a)
    pr.compute()
    assert pr.edited == when
    assert json.loads((a / "dronedirector.json").read_text())["edited"] == when


@pytest.mark.parametrize("left", [False, True])
def test_a_project_moved_by_hand_to_cold_storage_before_the_migration(tmp_path, support, left):
    """0.1.10 knew only the path; the folder is in cold storage now, under another name."""
    work = make(tmp_path / "video")
    pid = Project(work)
    pid.compute()
    recent(support, work)
    (tmp_path / "nas").mkdir()
    shutil.move(work, tmp_path / "nas/coast")
    if left:
        put(work / ".DS_Store", 9, "x")
    assert row(library.load()["projects"][0]["id"])["where"] == "offline"
    library.settings(on=True, path=str(tmp_path / "nas"))
    library.look_in_cold()
    rows = library.rows()
    assert [(r["name"], r["where"], r["id"]) for r in rows] == [("coast", "cold", pid.folder_id)]
    assert library.entry(pid.folder_id)["home"] == str(work)
    assert cold.target(library.entry(pid.folder_id), "back")[1] == work


def test_broken_list_is_kept_aside(tmp_path, support):
    opened(make(tmp_path / "a"))
    (support / "projects.json").write_text("{broken")
    assert library.rows() == []
    assert [f.read_text() for f in support.glob("projects.broken-*.json")] == ["{broken"]


# --- the same project at another path ----------------------------------------------------------
def test_folder_renamed_by_hand(tmp_path):
    e = opened(make(tmp_path / "a"))[1]
    (tmp_path / "a").rename(tmp_path / "b")
    e2 = opened(tmp_path / "b")[1]
    assert e2["id"] == e["id"] and e2["folder"] == str(tmp_path / "b") and len(library.rows()) == 1


def test_folder_copied_by_hand_is_a_project_of_its_own(tmp_path):
    e = opened(make(tmp_path / "a"))[1]
    shutil.copytree(tmp_path / "a", tmp_path / "b")
    e2 = opened(tmp_path / "b")[1]
    assert e2["id"] != e["id"] and library.plan_id(tmp_path / "b") == e2["id"]
    assert library.plan_id(tmp_path / "a") == e["id"] and len(library.rows()) == 2


def test_deleted_plan_means_from_scratch(tmp_path):
    pr, e = opened(make(tmp_path / "a"))
    pr.apply(dict(edits={"A": ALLOW(3)}))
    (tmp_path / "a/dronedirector.json").unlink()
    shutil.rmtree(tmp_path / "a/.dronedirector")
    pr = library.from_scratch(tmp_path / "a", e)
    pr.compute()
    assert pr.edits == {} and pr.folder_id == e["id"] and len(library.rows()) == 1
    pr.go(pr.history.pos - 1)                       # a mistake: the edits are one step back
    assert allowed(tmp_path / "a") == 3


# --- without the footage --------------------------------------------------------------------
def test_offline_copy_costs_no_space_on_the_same_disk(tmp_path):
    e = opened(make(tmp_path / "a"))[1]
    k = library.kept(e["id"])
    for f in ("proxy/A.mp4", "cache/A.v0.npz"):
        assert (k / f).stat().st_ino == (tmp_path / "a/.dronedirector" / f).stat().st_ino
    (tmp_path / "a/.dronedirector/proxy/A.mp4").unlink()
    library.keep_heavy(tmp_path / "a", tmp_path / "a/cuts", e["id"])
    assert not (k / "proxy/A.mp4").exists()


def test_kept_player_copies_survive_a_lost_disk(tmp_path):
    e = opened(make(tmp_path / "a"))[1]
    (tmp_path / "a").rename(tmp_path / "unplugged")
    with pytest.raises(OSError):
        library.keep_heavy(tmp_path / "a", tmp_path / "a/cuts", e["id"])
    assert (library.kept(e["id"]) / "proxy/A.mp4").exists()


def test_an_edit_does_not_bring_back_a_folder_that_was_moved(tmp_path):
    pr = opened(make(tmp_path / "a"))[0]
    (tmp_path / "a").rename(tmp_path / "b")
    with pytest.raises(OSError):
        pr.apply(dict(edits={"A": ALLOW(3)}))
    assert not (tmp_path / "a").exists()


def test_offline_edits_come_back_to_the_folder(tmp_path):
    e = opened(make(tmp_path / "a"))[1]
    (tmp_path / "a").rename(tmp_path / "unplugged")
    assert row(e["id"])["where"] == "offline" and row(e["id"])["kept"] and row(e["id"])["player"]
    off = library.open_offline(library.entry(e["id"]))
    plan = off.compute()
    assert [c["file"] for c in plan["clips"]] == ["A.MP4", "B.MP4"] and all(c["proxy"] for c in plan["clips"])
    assert off.disk_state()["offline"]
    off.apply(dict(edits={"A": ALLOW(6)}))
    assert not (tmp_path / "a").exists()
    (tmp_path / "unplugged").rename(tmp_path / "a")
    pr = opened(tmp_path / "a")[0]
    assert allowed(tmp_path / "a") == 6
    pr.go(pr.history.pos - 1)
    assert allowed(tmp_path / "a") is None                  # undo works across the two


def test_offline_edits_and_edits_on_another_computer(tmp_path):
    e = opened(make(tmp_path / "a"))[1]
    (tmp_path / "a").rename(tmp_path / "unplugged")
    off = library.open_offline(library.entry(e["id"]))
    off.compute()
    off.apply(dict(edits={"A": ALLOW(6)}))
    Project(tmp_path / "unplugged").apply(dict(edits={"A": ALLOW(9)}))
    (tmp_path / "unplugged").rename(tmp_path / "a")
    pr = opened(tmp_path / "a")[0]
    assert allowed(tmp_path / "a") == 9
    pr.go(pr.history.pos - 1)
    assert allowed(tmp_path / "a") == 6


def test_offline_in_cold_storage(tmp_path):
    (tmp_path / "nas").mkdir()
    library.settings(on=True, path=str(tmp_path / "nas"))
    pr, e = opened(make(tmp_path / "a"))
    pr.apply(dict(edits={"A": ALLOW(2)}))
    cold.Transfer(e["id"], "out", tmp_path / "a", tmp_path / "nas/a").run(background=False)
    (tmp_path / "nas").rename(tmp_path / "off")
    r = row(e["id"])
    assert (r["where"], r["only_cold"], r["kept"], r["player"]) == ("offline", True, True, True)
    off = library.open_offline(library.entry(e["id"]))
    off.compute()
    off.apply(dict(edits={"A": ALLOW(4)}))
    (tmp_path / "off").rename(tmp_path / "nas")
    cold.Transfer(e["id"], "back", tmp_path / "nas/a", tmp_path / "a").run(background=False)
    assert allowed(tmp_path / "a") == 4


def test_newer_hint(tmp_path):
    (tmp_path / "nas").mkdir()
    library.settings(on=True, path=str(tmp_path / "nas"))
    e = opened(make(tmp_path / "a"))[1]
    for way in (("out", "a", "nas/a"), ("back", "nas/a", "a")):
        t = cold.Transfer(e["id"], way[0], tmp_path / way[1], tmp_path / way[2]).run(background=False)
        assert t.error is None, t.error
    pr = opened(tmp_path / "a")[0]
    assert row(e["id"])["newer"] is None and row(e["id"])["stored"]
    pr.apply(dict(edits={"A": ALLOW(2)}))
    assert row(e["id"])["newer"] == "here"
    Project(tmp_path / "nas/a").apply(dict(edits={"A": ALLOW(3)}))
    library.look_in_cold()
    assert row(e["id"])["newer"] == "both"


# --- find media --------------------------------------------------------------------------------
def test_find_media_in_a_parent_folder(tmp_path):
    e = opened(make(tmp_path / "a"))[1]
    (tmp_path / "disk/2025/summer").mkdir(parents=True)
    make(tmp_path / "disk/other", clips=("C.MP4",))
    (tmp_path / "a").rename(tmp_path / "disk/2025/summer/italy")
    hit = library.find_media(e, tmp_path / "disk")
    assert hit["folder"].endswith("disk/2025/summer/italy") and hit["same"] and hit["found"] == hit["of"] == 2
    library.relink(e["id"], hit["folder"])
    assert row(e["id"])["where"] == "here"


def test_find_clips_without_the_plan(tmp_path):
    """Only the clips were moved: the plan, analysis and player copies come from the copy kept here."""
    pr, e = opened(make(tmp_path / "a"))
    pr.apply(dict(edits={"A": ALLOW(5)}))
    (tmp_path / "new").mkdir()
    for c in ("A.MP4", "B.MP4"):
        (tmp_path / "a" / c).rename(tmp_path / "new" / c)
    shutil.rmtree(tmp_path / "a")
    hit = library.find_media(e, tmp_path / "new")
    assert (hit["found"], hit["same"]) == (2, False)
    library.relink(e["id"], hit["folder"])
    assert allowed(tmp_path / "new") == 5
    assert (tmp_path / "new/.dronedirector/proxy/A.mp4").exists()
    assert opened(tmp_path / "new")[1]["id"] == e["id"]


def test_find_some_or_none(tmp_path):
    e = opened(make(tmp_path / "a"))[1]
    put(tmp_path / "x/A.MP4", 50_000, "A.MP4")
    put(tmp_path / "x/B.MP4", 12, "another clip with this name")
    put(tmp_path / "y/A.MP4", 12, "another clip with this name")
    hit = library.find_media(e, tmp_path / "x")
    assert (hit["found"], hit["of"], hit["missing"]) == (1, 2, ["B.MP4"])
    assert library.find_media(e, tmp_path / "y") is None


def test_a_project_moved_out_of_cold_storage_by_hand(tmp_path):
    (tmp_path / "nas").mkdir()
    library.settings(on=True, path=str(tmp_path / "nas"))
    e = opened(make(tmp_path / "a"))[1]
    cold.Transfer(e["id"], "out", tmp_path / "a", tmp_path / "nas/a").run(background=False)
    (tmp_path / "nas/a").rename(tmp_path / "b")
    library.relink(e["id"], library.find_media(library.entry(e["id"]), tmp_path)["folder"])
    e = library.entry(e["id"])
    assert (e["folder"], e["cold"]) == (str(tmp_path / "b"), None)
    t = cold.Transfer(e["id"], "out", tmp_path / "b", tmp_path / "nas/b").run(background=False)
    assert t.error is None and sorted(tmp_path.glob("nas/b/*.MP4")) and not (tmp_path / "b").exists()


# --- settings ---------------------------------------------------------------------------------
def test_cold_storage_folder_is_checked(tmp_path):
    e = opened(make(tmp_path / "a"))[1]
    (tmp_path / "a/inside").mkdir()
    for bad in (tmp_path / "none", tmp_path / "a", tmp_path / "a/inside"):
        with pytest.raises(RuntimeError):
            library.settings(on=True, path=str(bad))
    with pytest.raises(RuntimeError):
        library.settings(on=True)
    assert library.cold_root() is None
    library.settings(on=True, path=str(tmp_path))
    with pytest.raises(RuntimeError):               # the project is in the root itself, not moved into itself
        cold.target(dict(library.entry(e["id"]), folder=str(tmp_path)), "out")


# --- a path is not a proof ----------------------------------------------------------------
@pytest.mark.parametrize("plan", [False, True])
def test_another_disk_with_the_same_name(tmp_path, plan):
    """Two cards, the same volume and folder names. Edits made without the first one wait for it."""
    app = server.App()
    app.autoscan = lambda: None
    card = make(tmp_path / "DJI/DCIM")
    app.open(str(card))
    one = app.pid
    app.edit(lambda pr: pr.apply(dict(edits={"A": ALLOW(3)})))
    (tmp_path / "DJI").rename(tmp_path / "card 1")
    app.follow()
    app.edit(lambda pr: pr.apply(dict(edits={"A": ALLOW(8)})))
    assert app.project.offline
    make(card, clips=("C.MP4", "A.MP4"), size=33_000)
    if plan:
        two = Project(card)
        two.apply(dict(edits={"C": ALLOW(1)}))
    before = tree(card)
    app.follow()
    assert app.project.offline and app.pid == one and tree(card) == before
    assert [r["where"] for r in library.rows()] == ["offline"]
    app.open(str(card))                             # the second card is a project of its own
    assert app.pid != one and not app.project.edits.get("A")
    assert sorted(r["where"] for r in library.rows()) == ["here", "offline"]
    (tmp_path / "DJI").rename(tmp_path / "card 2")
    (tmp_path / "card 1").rename(tmp_path / "DJI")
    app.open(pid=one)
    assert not app.project.offline and allowed(card) == 8


def test_another_disk_takes_the_place_while_the_project_is_open(tmp_path):
    """An edit right after that, before the page asked anything."""
    app = server.App()
    app.autoscan = lambda: None
    card = make(tmp_path / "DJI/DCIM")
    app.open(str(card))
    (tmp_path / "DJI").rename(tmp_path / "card 1")
    make(card, clips=("C.MP4",), size=33_000)
    before = tree(card)
    app.edit(lambda pr: pr.apply(dict(edits={"A": ALLOW(8)})))
    assert app.project.offline and tree(card) == before


def test_find_media_after_the_new_folder_was_opened(tmp_path):
    """Opening it made an empty plan there: the edits of the project win, and nothing is lost."""
    old, new = make(tmp_path / "old"), tmp_path / "new"
    pr, e = opened(old)
    pr.apply(dict(edits={"A": ALLOW(5)}))
    new.mkdir()
    for c in ("A.MP4", "B.MP4"):
        (old / c).rename(new / c)
    shutil.rmtree(old)
    opened(new)
    assert len(library.rows()) == 2
    library.relink(e["id"], new)
    assert allowed(new) == 5 and library.plan_id(new) == e["id"]
    assert [(r["id"], r["where"]) for r in library.rows()] == [(e["id"], "here")]


def test_find_media_after_the_new_folder_was_edited(tmp_path):
    old, new = make(tmp_path / "old"), tmp_path / "new"
    pr, e = opened(old)
    pr.apply(dict(edits={"A": ALLOW(5)}))
    old.rename(new)
    (new / "dronedirector.json").unlink()
    shutil.rmtree(new / ".dronedirector")
    opened(new)[0].apply(dict(edits={"A": ALLOW(7)}))
    library.relink(e["id"], new)
    pr = Project(new)
    assert allowed(new) == 7 and pr.folder_id == e["id"]
    pr.go(pr.history.pos - 1)
    assert allowed(new) == 5


def test_find_media_in_the_cold_storage_folder(tmp_path):
    (tmp_path / "nas").mkdir()
    library.settings(on=True, path=str(tmp_path / "nas"))
    e = opened(make(tmp_path / "trip"))[1]
    shutil.move(tmp_path / "trip", tmp_path / "nas/other name")
    e = library.relink(e["id"], tmp_path / "nas/other name")
    assert (e["folder"], e["home"], e["cold"]) == (None, str(tmp_path / "trip"), str(tmp_path / "nas/other name"))


def test_a_sleeping_disk_is_not_an_empty_one(tmp_path, monkeypatch):
    """No answer in time: the project keeps its place."""
    (tmp_path / "nas").mkdir()
    library.settings(on=True, path=str(tmp_path / "nas"))
    e = opened(make(tmp_path / "usb/trip"))[1]
    shutil.copytree(tmp_path / "usb/trip", tmp_path / "nas/trip")
    library.look_in_cold()
    monkeypatch.setattr(disk, "PROBE", 0.2)
    monkeypatch.setattr(library, "holds", lambda e, f: time.sleep(0.6) or True)
    library.look_in_cold()
    now = library.entry(e["id"])
    assert (now["folder"], now["cold"]) == (str(tmp_path / "usb/trip"), str(tmp_path / "nas/trip"))


def test_projects_that_lie_in_the_cold_storage_folder(tmp_path, support):
    """From the list of 0.1.10, also deeper than one level: they are in cold storage, not on this computer."""
    a, b = make(tmp_path / "nas/a"), make(tmp_path / "nas/2025/b")
    for f in (a, b):
        Project(f).compute()
    recent(support, a, b)
    library.settings(on=True, path=str(tmp_path / "nas"))
    library.look_in_cold()
    assert sorted((r["name"], r["where"], r["only_cold"]) for r in library.rows()) == [
        ("a", "cold", True), ("b", "cold", True)]


@pytest.mark.parametrize("offline_edit", [True, False])
def test_the_clips_come_back_without_the_plan(tmp_path, offline_edit):
    """A new disk with the same name, filled from a backup of the clips."""
    app = server.App()
    app.autoscan = lambda: None
    folder = make(tmp_path / "usb/trip")
    app.open(str(folder))
    pid = app.pid
    app.edit(lambda pr: pr.apply(dict(edits={"A": ALLOW(3)})))
    (tmp_path / "usb").rename(tmp_path / "old disk")
    app.follow()
    if offline_edit:
        app.edit(lambda pr: pr.apply(dict(edits={"A": ALLOW(8)})))
    folder.mkdir(parents=True)
    for c in ("A.MP4", "B.MP4"):
        shutil.copy2(tmp_path / "old disk/trip" / c, folder / c)
    app.follow()
    assert not app.project.offline and app.pid == pid and library.plan_id(folder) == pid
    if not offline_edit:
        assert app.project.edits == {}
        app.history("undo")
    assert allowed(folder) == (8 if offline_edit else 3)


def test_another_disk_during_a_job(tmp_path):
    """The list and the open project follow the disk only after the job; nothing is written to the other one."""
    app = server.App()
    app.autoscan = lambda: None
    card = make(tmp_path / "DJI/DCIM")
    app.open(str(card))
    app.edit(lambda pr: pr.apply(dict(edits={"A": ALLOW(3)})))
    app.job = jobs.Job("scan")
    app.job.running = True
    (tmp_path / "DJI").rename(tmp_path / "card 1")
    Project(make(card, clips=("C.MP4", "A.MP4"), size=33_000)).apply(dict(edits={"C": ALLOW(1)}))
    before = tree(card)
    with pytest.raises(RuntimeError, match="another project"):
        app.edit(lambda pr: pr.apply(dict(edits={"A": ALLOW(8)})))
    app.project.compute()                           # what a job does at its end
    assert "another project" in app.project.unsaved and tree(card) == before
    app.job.running = False
    app.follow()
    assert app.project.offline and app.project.edits["A"]["allow"][0]["start"] == 3


def test_a_wrong_cold_storage_folder_was_picked_first(tmp_path):
    folder = make(tmp_path / "movies/trip")
    opened(folder)
    (tmp_path / "nas").mkdir()
    where = []
    for root in ("movies", "nas"):
        library.settings(on=True, path=str(tmp_path / root))
        library.look_in_cold()
        where += [r["where"] for r in library.rows()]
    assert where == ["cold", "here"]
    assert cold.target(library.load()["projects"][0], "out") == (folder, tmp_path / "nas/trip")
