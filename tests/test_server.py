"""The page's server: projects, transfers and offline work over HTTP."""
import http.client
import json
import threading
import time

import pytest

from dronedirector import cold, library, server
from tests.helpers import ALLOW, allowed, make


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(server.App, "autoscan", lambda self: None)       # the clips are not real video
    monkeypatch.setattr(cold, "SPARE", 0)
    app = server.App(picker=lambda start: None)
    httpd = server.make_server(app, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def call(path, body=None, want=200, **headers):
        c = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=30)
        head = {"Content-Type": "application/json", **{k.replace("_", "-"): v for k, v in headers.items()}}
        c.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), head)
        r = c.getresponse()
        d = json.loads(r.read())
        assert r.status == want, d
        return d
    call.app, call.tmp = app, tmp_path
    yield call
    httpd.shutdown()


def finished(site):
    end = time.time() + 20
    while time.time() < end:
        m = site("/api/cold/job")
        if not m["running"]:
            return m
        time.sleep(0.05)
    raise AssertionError("the transfer hangs")


def test_whole_way(site):
    work, nas = make(site.tmp / "trip"), site.tmp / "nas"
    nas.mkdir()
    site("/api/open", dict(folder=str(work)))
    pid = site("/api/projects")["open"]
    site("/api/plan", dict(edits={"A": ALLOW(3)}))
    assert site("/api/cold", dict(on=True, path=str(nas)))["cold"]["on"]
    c = site("/api/cold/check", dict(id=pid, way="out"))
    assert c["files"] > 10 and c["enough"] and c["dst"] == str(nas / "trip") and c["other"] == []
    site("/api/cold/move", dict(id=pid, way="out"))
    m = finished(site)
    assert m["error"] is None and m["done"] == m["total"]
    p = site("/api/projects")
    assert p["open"] is None and [r["where"] for r in p["projects"]] == ["cold"]
    assert site("/api/plan")["plan"] is None                    # the page shows the start screen
    assert site("/api/open", dict(id=pid))["plan"]["folder"] == str(nas / "trip")
    site("/api/cold/move", dict(id=pid, way="back"))
    assert finished(site)["error"] is None
    r = site("/api/projects")["projects"][0]
    assert (r["where"], r["stored"], r["newer"]) == ("here", True, None) and allowed(work) == 3


def test_move_a_project_that_was_never_opened(site, support):
    work, nas = make(site.tmp / "trip"), site.tmp / "nas"
    nas.mkdir()
    (support / "recent.json").write_text(json.dumps([dict(folder=str(work), opened=1)]))
    pid = site("/api/cold", dict(on=True, path=str(nas)))["projects"][0]["id"]
    site("/api/cold/move", dict(id=pid, way="out"))
    assert finished(site)["error"] is None and not work.exists()
    r = site("/api/projects")["projects"]
    assert [(x["where"], x["clips"]) for x in r] == [("cold", 2)] and library.plan_id(nas / "trip") == r[0]["id"]


def test_disk_goes_away_while_the_project_is_open(site):
    work = make(site.tmp / "trip")
    site("/api/open", dict(folder=str(work)))
    site("/api/plan", dict(edits={"A": ALLOW(3)}))
    work.rename(site.tmp / "unplugged")
    d = site("/api/plan", dict(edits={"A": ALLOW(8)}))          # the very first change after the disk went
    assert d["disk"]["offline"] and d["plan"]["clips"][0]["edits"]["allow"][0]["start"] == 8
    d = site("/api/undo", {})
    assert d["did"]["action"] == "undo" and d["plan"]["clips"][0]["edits"]["allow"][0]["start"] == 3
    site("/api/plan", dict(edits={"A": ALLOW(5)}))
    assert "Find media" in site("/api/export", {}, 409)["error"]
    assert not work.exists()
    (site.tmp / "unplugged").rename(work)
    d = site("/api/plan")
    assert d["disk"] is None and d["plan"]["clips"][0]["edits"]["allow"][0]["start"] == 5 and allowed(work) == 5


def test_find_media(site):
    work = make(site.tmp / "trip")
    pid = site("/api/open", dict(folder=str(work)))["pid"]
    (site.tmp / "disk").mkdir()
    work.rename(site.tmp / "disk/renamed")
    assert "no clips" in site("/api/find", dict(id=pid, folder=str(site.tmp / "nowhere")), 409)["error"] \
        if (site.tmp / "nowhere").mkdir() is None else True
    d = site("/api/find", dict(id=pid, folder=str(site.tmp / "disk")))
    assert d["plan"]["folder"] == str(site.tmp / "disk/renamed") and d["pid"] == pid and d["disk"] is None


def test_find_media_asks_when_clips_are_missing(site):
    work = make(site.tmp / "trip")
    pid = site("/api/open", dict(folder=str(work)))["pid"]
    (site.tmp / "part").mkdir()
    (work / "A.MP4").rename(site.tmp / "part/A.MP4")
    work.rename(site.tmp / "unplugged")
    d = site("/api/find", dict(id=pid, folder=str(site.tmp / "part")))
    assert d["partial"]["found"] == 1 and d["partial"]["missing"] == ["B.MP4"]
    assert library.entry(pid)["folder"] == str(work)            # not until the user agrees
    d = site("/api/find", dict(id=pid, folder=str(site.tmp / "part"), accept=True))
    assert d["plan"]["folder"] == str(site.tmp / "part") and len(d["plan"]["clips"]) == 1


def test_remove_does_not_touch_the_project(site):
    work = make(site.tmp / "trip")
    pid = site("/api/open", dict(folder=str(work)))["pid"]
    assert len(site("/api/projects/remove", dict(id=pid))["projects"]) == 1     # it is open
    site.app.project = site.app.pid = None
    assert site("/api/projects/remove", dict(id=pid))["projects"] == []
    assert (work / "dronedirector.json").exists() and not library.kept(pid).exists()


def test_other_sites_cannot_use_the_server(site):
    site("/api/projects", None, 403, Host="evil.example")
    site("/api/projects/remove", dict(id="x"), 403, Content_Type="text/plain")
    site("/api/projects", None, 200, Host="localhost:1")
