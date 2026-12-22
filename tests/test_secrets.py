import logging

from epys.secrets import MemorySecrets, Secrets


def test_memory_roundtrip():
    s = MemorySecrets()
    s.put("acc/1", "segreto è")
    assert s.get("acc/1") == "segreto è"
    s.put("acc/1", "nuovo")
    assert s.get("acc/1") == "nuovo"


def test_delete_missing_is_silent():
    s = MemorySecrets()
    s.delete("niente")
    assert s.get("niente") is None


def test_value_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    s = Secrets.for_platform()
    s.put("acc/x", "PASSWORD-SEGRETA")
    s.get("acc/x")
    s.delete("acc/x")
    assert all("PASSWORD-SEGRETA" not in r.getMessage() for r in caplog.records)
