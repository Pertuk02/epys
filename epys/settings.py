"""Impostazioni (settings.json nella cartella dati)."""
from __future__ import annotations

import json
import threading
from pathlib import Path

DEFAULTS = {"lang": "auto", "theme": "dark", "show_images": "never", "initial_limit": 1000,
            "sidebar_w": 240, "list_w": 420, "sender_pics": True, "backup_dir": ""}


class Settings(dict):
    def __init__(self, file: Path):
        super().__init__(DEFAULTS)
        self._file = Path(file)
        self._lock = threading.Lock()
        try:
            saved = json.loads(self._file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        self.update({k: v for k, v in saved.items() if k in DEFAULTS})

    def save(self, patch: dict | None = None) -> None:
        with self._lock:
            if patch:
                self.update({k: v for k, v in patch.items() if k in DEFAULTS})
            self._file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._file.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(self), indent=1, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._file)
