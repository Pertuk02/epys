"""atrium_link (identical in every app of the suite)."""
import json

import pytest

from epys import atrium_link as al


@pytest.fixture
def suite(tmp_path, monkeypatch):
    monkeypatch.setenv("SUITE_DIR", str(tmp_path / "Suite"))
    return tmp_path / "Suite"


def test_not_managed_outside_atrium(monkeypatch):
    monkeypatch.delenv(al.ENV_MANAGED, raising=False)
    assert al.managed() is False                     # source / tests: never managed


def test_declare_only_when_managed(suite, monkeypatch):
    monkeypatch.setenv(al.ENV_MANAGED, "0")
    assert al.declare("epys", "created", "shortcut", "C:\\x.lnk") is False
    assert not (suite / "pending").exists()
    monkeypatch.setenv(al.ENV_MANAGED, "1")
    assert al.declare("epys", "created", "shortcut", "C:\\x.lnk")
    assert al.declare("epys", "removed", "shortcut", "C:\\x.lnk")
    assert al.declare("epys", "created", "nonsense", "C:\\x") is False
    lines = [json.loads(x) for x in (suite / "pending" / "epys.jsonl").read_text(encoding="utf-8").splitlines()]
    assert lines == [{"op": "created", "kind": "shortcut", "path": "C:\\x.lnk"},
                     {"op": "removed", "kind": "shortcut", "path": "C:\\x.lnk"}]


def test_selftest_line(capsys):
    assert json.loads(al.selftest("1.2.3")) == {"version": "1.2.3"}
    al.print_selftest("1.2.3")
    assert json.loads(capsys.readouterr().out) == {"version": "1.2.3"}


def test_open_atrium_without_atrium(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert al.atrium_exe() is None and al.open_atrium() is False
