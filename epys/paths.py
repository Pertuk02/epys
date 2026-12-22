"""Cartelle di Epys. Ogni funzione crea la cartella se manca."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ENV_OVERRIDE = "EPYS_DATA"


def data_dir() -> Path:
    override = os.environ.get(ENV_OVERRIDE)
    if override:
        base = Path(override)
    elif sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Epys"
    else:
        base = Path.home() / ".local" / "share" / "Epys"
    base.mkdir(parents=True, exist_ok=True)
    return base


def sub(name: str) -> Path:
    d = data_dir() / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_dir() -> Path:
    return sub("logs")


def cache_dir() -> Path:
    return sub("cache")


def app_root() -> Path:
    """Cartella del codice (sorgente) o _internal dell'eseguibile."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent


def install_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent
