"""Atrium and this app (identical file in Folio, Atelier, Lumen, Arca, like suite.py).

* managed()    -- True when Atrium installed this copy: the signed manifest ``atrium-manifest.json`` sits
                  next to the executable (Windows, frozen). Then the app does not check or download its own
                  updates (Atrium does, while the app is closed) and does not register itself in Windows
                  (Atrium wrote what the manifest lists). Copies built by Fabrica and copies installed with
                  the old Setup are not managed: for them nothing changes.
* declare()    -- tells Atrium about something the app created (or removed) outside the folders its
                  manifest lists, e.g. a desktop shortcut: Atrium removes it on uninstall. The line goes to
                  ``<Suite>\\pending\\<id>.jsonl``; Atrium reads it at start and before an uninstall.
* open_atrium()-- starts (or shows) Atrium: the app's "Updates" section points there.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

MARKER = "atrium-manifest.json"
ENV_MANAGED = "ATRIUM_MANAGED"            # tests: "1" / "0" force the answer
KINDS = ("dir", "file", "regkey", "regvalue", "shortcut")
_DETACHED = 0x00000008 | 0x00000200       # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


def managed() -> bool:
    forced = os.environ.get(ENV_MANAGED)
    if forced in ("0", "1"):
        return forced == "1"
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    return (Path(sys.executable).resolve().parent / MARKER).is_file()


def _suite_dir() -> Path:
    base = os.environ.get("SUITE_DIR")
    if base:
        return Path(base)
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Suite"
    return Path.home() / ".local" / "share" / "Suite"


def declare(app_id: str, op: str, kind: str, path: str, role: str | None = None) -> bool:
    """Append one {op, kind, path, role?} line for Atrium. Only for managed copies; never raises."""
    if not managed() or op not in ("created", "removed") or kind not in KINDS or not path:
        return False
    line = {"op": op, "kind": kind, "path": str(path)}
    if role:
        line["role"] = role
    try:
        d = _suite_dir() / "pending"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / f"{app_id}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
        return True
    except OSError:
        return False


def atrium_exe() -> Path | None:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    exe = Path(local) / "Programs" / "Atrium" / "Atrium.exe"
    return exe if exe.is_file() else None


def open_atrium() -> bool:
    exe = atrium_exe()
    if exe is None:
        return False
    try:
        subprocess.Popen([str(exe)], cwd=str(exe.parent), close_fds=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=_DETACHED if sys.platform == "win32" else 0)
        return True
    except OSError:
        return False


def selftest(version: str) -> str:
    """What ``<App>.exe --selftest`` prints: Atrium checks the version before switching to it."""
    return json.dumps({"version": version})


def print_selftest(version: str) -> None:
    """Print the selftest line even from the windowed exe (no console: sys.stdout is None, the handle a pipe)."""
    line = selftest(version) + "\n"
    if sys.stdout is not None:
        sys.stdout.write(line)
        sys.stdout.flush()
        return
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        k.GetStdHandle.restype = wintypes.HANDLE
        h = k.GetStdHandle(-11)                          # STD_OUTPUT_HANDLE
        if h and h != wintypes.HANDLE(-1).value:
            data = line.encode("utf-8")
            k.WriteFile(h, data, len(data), ctypes.byref(wintypes.DWORD()), None)
