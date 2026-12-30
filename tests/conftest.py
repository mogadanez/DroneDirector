"""Tests never touch the app's real folder (~/Library/Application Support/DroneDirector) and send nothing."""
import os
import tempfile

import pytest

os.environ["DD_SUPPORT_DIR"] = tempfile.mkdtemp(prefix="dronedirector-tests-")     # also when a test undoes the fixture

from dronedirector import telemetry  # noqa: E402


@pytest.fixture(autouse=True)
def support(tmp_path_factory, monkeypatch):
    d = tmp_path_factory.mktemp("support")
    monkeypatch.setenv("DD_SUPPORT_DIR", str(d))
    monkeypatch.setattr(telemetry, "event", lambda *a, **kw: None)
    monkeypatch.setattr(telemetry, "capture", lambda *a, **kw: None)
    return d
