import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_selftest_prints_version():
    from epys.version import VERSION
    out = subprocess.run([sys.executable, str(ROOT / "epys" / "app.py"), "--selftest"], capture_output=True, text=True,
                         timeout=60, cwd=ROOT)
    assert json.loads(out.stdout.strip().splitlines()[-1]) == {"version": VERSION}


def test_atrium_manifest_valid():
    m = json.loads((ROOT / "atrium.json").read_text(encoding="utf-8"))
    assert m["id"] == "epys" and m["entry"]["exe"] == "Epys.exe" and m["entry"]["quit_args"] == ["--quit"]
    roles = {d["role"] for d in m["data"]}
    assert roles <= {"content", "cache", "logs", "heavy"} and "content" in roles
    assert all(d["path"].startswith("{localappdata}\\Epys") for d in m["data"])


@pytest.mark.skipif(sys.platform != "win32", reason="Gestione credenziali solo su Windows")
def test_windows_credentials_roundtrip():
    from epys.secrets import WindowsSecrets
    s = WindowsSecrets()
    s.put("test/prova", "è segreto")
    assert s.get("test/prova") == "è segreto"
    s.delete("test/prova")
    assert s.get("test/prova") is None
