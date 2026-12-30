"""Kinds of disks, their status and what comes and goes (dronedirector/volumes.py). No real disks are needed."""
import http.client
import json
import shutil
import sys
import threading
import time

import pytest

from dronedirector import library, server, volumes
from tests.helpers import make, opened


def m(path, fs="apfs", source="/dev/disk9s1", n=1, auto=False):
    return dict(path=str(path), fs=fs, source=source, id=(n, 0), auto=auto)


@pytest.fixture
def disks(tmp_path, monkeypatch):
    """Disks made of folders: connect(name, **what diskutil says), disconnect(name)."""
    root = tmp_path / "Volumes"
    root.mkdir()
    now, said = [m("/", source="/dev/disk3s1")], {}
    monkeypatch.setattr(volumes, "VOLUMES", str(root))
    monkeypatch.setattr(volumes, "SYSTEM", ("/System/",))
    monkeypatch.setattr(volumes, "table", lambda: list(now))
    monkeypatch.setattr(volumes, "_diskutil", lambda source: said[source])
    monkeypatch.setattr(volumes, "_info", {})

    class Disks:
        path = root

        def connect(self, name, fs="exfat", auto=False, **what):
            source = f"/dev/{name}"
            said[source] = what
            if (tmp_path / "away" / name).exists():
                (tmp_path / "away" / name).rename(root / name)
            (root / name).mkdir(exist_ok=True)
            now.append(m(root / name, fs, source, len(now), auto))
            return root / name

        def disconnect(self, name):
            (tmp_path / "away").mkdir(exist_ok=True)
            (root / name).rename(tmp_path / "away" / name)
            now[:] = [x for x in now if x["path"] != str(root / name)]
    return Disks()


CARD = dict(BusProtocol="Secure Digital", Internal=True, RemovableMedia=True)
USB = dict(BusProtocol="USB", Internal=False, RemovableMedia=False, MediaName="PSSD T7")


@pytest.mark.parametrize("said, kind", [
    (dict(BusProtocol="Apple Fabric", Internal=True, RemovableMedia=False), "internal"),
    (CARD, "card"),                                                                             # built-in reader
    (dict(BusProtocol="USB", Internal=False, RemovableMedia=True, MediaName="SD Card Reader"), "card"),
    (dict(BusProtocol="USB", Internal=False, RemovableMedia=True, MediaName="Generic MassStorageClass"), "external"),
    (USB, "external"),
    (dict(BusProtocol="Thunderbolt", Internal=False, RemovableMedia=False), "external"),
    (dict(BusProtocol="Disk Image", Internal=False, RemovableMedia=True), "image"),
    ({}, "external"),
])
def test_kinds(tmp_path, said, kind):
    assert volumes.kind(said, tmp_path) == kind


def test_a_camera_makes_a_card_of_a_usb_reader_without_a_name(tmp_path):
    (tmp_path / "DCIM").mkdir()
    reader = dict(BusProtocol="USB", RemovableMedia=True, MediaName="STORAGE DEVICE")
    assert volumes.kind(reader, tmp_path) == "card"
    assert volumes.kind(USB, tmp_path) == "external"            # a copy of a card on an ordinary disk


def test_the_disk_of_a_path():
    t = [m("/"), m("/Volumes/NAS", "autofs"), m("/Volumes/NAS/share", "smbfs"), m("/Volumes/T7"), m("/System/Volumes/Data")]
    at = lambda p: (volumes.mount_of(p, t) or {}).get("path")
    assert at("/Users/me/video") == "/"
    assert at("/Volumes/T7/a") == "/Volumes/T7" and at("/Volumes/T7") == "/Volumes/T7"
    assert at("/Volumes/T70/a") is None                         # not the system disk: its disk is away
    assert at("/Volumes/NAS/share/a") == "/Volumes/NAS/share" and at("/Volumes/NAS/b") == "/Volumes/NAS"
    assert volumes.info(t[2]) == dict(kind="network", name="NAS/share", mount="/Volumes/NAS/share")
    assert not volumes.connected("/Volumes/NAS/b", t)           # the server is known, the share is not connected


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
def test_the_real_table():
    t = volumes.table()
    assert any(x["path"] == "/" and x["fs"] == "apfs" for x in t)
    assert volumes.of("/") == dict(kind="internal", name="", mount="/")


def test_other_systems(monkeypatch, tmp_path):
    monkeypatch.setattr(volumes.sys, "platform", "linux")
    assert volumes.table() == []
    opened(make(tmp_path / "a"))
    assert [(r["where"], r["disk"]["kind"], r["disk"]["connected"]) for r in library.rows()] == [("here", None, True)]


def test_status_in_the_list(disks):
    """The kind of a disk is remembered while it is away; a folder that is gone is not a disk that is gone."""
    t7 = disks.connect("T7", **USB)
    e = opened(make(t7 / "trip"))[1]
    status = lambda: [(r["where"], r["disk"]["kind"], r["disk"]["name"], r["disk"]["connected"]) for r in library.rows()]
    assert status() == [("here", "external", "T7", True)]
    disks.disconnect("T7")
    assert status() == [("offline", "external", "T7", False)]
    disks.connect("T7", **USB)
    assert status() == [("here", "external", "T7", True)]
    shutil.move(t7 / "trip", t7 / "other name")
    assert status() == [("offline", "external", "T7", True)]
    library.relink(e["id"], t7 / "other name")
    assert status() == [("here", "external", "T7", True)]


def test_never_seen_disk_has_at_least_a_name(disks):
    assert volumes.place(disks.path / "Old/trip", False) == dict(
        kind=None, name="Old", mount=str(disks.path / "Old"), connected=False)


def test_a_project_in_cold_storage_on_a_disk_that_is_away(disks):
    nas = disks.connect("NAS", fs="smbfs")
    library.settings(on=True, path=str(nas))
    opened(make(nas / "trip"))
    app = server.App()
    assert app.projects()["cold"]["disk"]["kind"] == "network"
    disks.disconnect("NAS")
    p = app.projects()
    assert (p["cold"]["disk"]["name"], p["cold"]["disk"]["connected"]) == ("NAS", False)
    assert [(r["where"], r["only_cold"], r["disk"]["kind"], r["disk"]["connected"]) for r in p["projects"]] == [
        ("offline", True, "network", False)]


def test_clips_on_a_card_are_offered_until_they_are_a_project(disks):
    card = disks.connect("DJI", **CARD)
    make(card / "DCIM/DJI_001")
    make(card / "DCIM/DJI_002", clips=("C.MP4",))
    (card / "DCIM/EMPTY").mkdir()
    make(disks.connect("T7", **USB) / "DCIM/DJI_001")            # not a card: nobody asked to look there
    names = lambda: [(c["name"], sorted((f["folder"].split("/")[-1], f["clips"]) for f in c["folders"]))
                     for c in library.on_cards()]
    assert names() == [("DJI", [("DJI_001", 2), ("DJI_002", 1)])]
    opened(card / "DCIM/DJI_001")
    assert names() == [("DJI", [("DJI_002", 1)])]
    disks.disconnect("DJI")
    assert names() == []


def test_the_page_is_told_at_once(disks):
    app = server.App()
    app.watch.every = 0.05
    app.watch.look()
    threading.Thread(target=app.watch._run, daemon=True).start()
    httpd = server.make_server(app, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def ask(since=None):
        c = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=10)
        c.request("GET", "/api/disks" + ("" if since is None else f"?since={since}"))
        return json.loads(c.getresponse().read())
    first = ask()
    assert first == dict(serial=0, changes=[])
    threading.Timer(0.3, lambda: disks.connect("DJI", **CARD)).start()
    t = time.time()
    r = ask(0)
    assert 0.2 < time.time() - t < 3
    assert [(c["kind"], c["name"], c["connected"]) for c in r["changes"]] == [("card", "DJI", True)]
    disks.disconnect("DJI")
    r = ask(r["serial"])
    assert [(c["kind"], c["name"], c["connected"]) for c in r["changes"]] == [("card", "DJI", False)]
    assert ask(99) == dict(serial=2, changes=[])                # a page from before the app was started again
    httpd.shutdown()


def test_another_card_with_the_same_name(disks):
    """Both are "DJI": the disk is asked again, not taken from memory."""
    w = volumes.Watch()
    w.look()
    disks.connect("DJI", **CARD)
    w.look()
    disks.disconnect("DJI")
    w.look()
    disks.connect("DJI", **USB)
    w.look()
    assert [(c["kind"], c["connected"]) for c in w.changes] == [("card", True), ("card", False), ("external", True)]
