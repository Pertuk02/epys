"""Ciò che ogni fornitore di posta (Gmail API, IMAP) offre alla sincronizzazione."""
from __future__ import annotations

from dataclasses import dataclass, field


class ProviderError(Exception):
    """Errore del fornitore che non dipende né dall'accesso né dalla rete."""


class AuthRevoked(ProviderError):
    """L'accesso non vale più (token revocato, password cambiata): serve ricollegare l'account."""


class Offline(ProviderError):
    """Rete assente o server irraggiungibile: si riprova più tardi."""


@dataclass
class Delta:
    """Cambiamenti da applicare. added: (pid, grezzo, cartelle, non_letta); changed: pid -> (cartelle, non_letta)."""
    added: list[tuple[str, bytes, list[str], bool]] = field(default_factory=list)
    changed: dict[str, tuple[list[str], bool]] = field(default_factory=dict)
    removed: list[str] = field(default_factory=list)
    cursor: str = ""
    full: bool = False          # elenco completo: ciò che manca va tolto
    more: bool = False          # ci sono altri cambiamenti: chiedere subito di nuovo


class Provider:
    def folders(self) -> list[dict]:
        raise NotImplementedError

    def initial(self, limit: int) -> Delta:
        raise NotImplementedError

    def changes(self, cursor: str) -> Delta:
        raise NotImplementedError

    def fetch_raw(self, pid: str) -> bytes:
        raise NotImplementedError

    def close(self) -> None:
        pass
