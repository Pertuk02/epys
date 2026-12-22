"""Ciò che ogni fornitore di posta (Gmail API, IMAP) offre alla sincronizzazione."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable


class ProviderError(Exception):
    """Errore del fornitore che non dipende né dall'accesso né dalla rete."""


class AuthRevoked(ProviderError):
    """L'accesso non vale più (token revocato, password cambiata): serve ricollegare l'account."""


class Offline(ProviderError):
    """Rete assente o server irraggiungibile: si riprova più tardi."""


class Cancelled(ProviderError):
    """La sincronizzazione è stata fermata (chiusura di Epys, account rimosso)."""


@dataclass
class Delta:
    """Cambiamenti da applicare. added: (pid, grezzo, cartelle, non_letta); changed: pid -> (cartelle, non_letta)."""
    added: list[tuple[str, bytes, list[str], bool]] = field(default_factory=list)
    changed: dict[str, tuple[list[str], bool]] = field(default_factory=dict)
    removed: list[str] = field(default_factory=list)
    cursor: str = ""
    full: bool = False          # elenco completo: ciò che manca va tolto
    more: bool = False          # ci sono altri cambiamenti: chiedere subito di nuovo
    keep: list[str] = field(default_factory=list)   # con full: già in locale e ancora presenti, non riscaricate


class Provider:
    #: chiamata dalla sincronizzazione durante gli scaricamenti lunghi: progress(fatte, totale)
    progress: Callable[[int, int], None] | None = None

    #: chiamata con le email già scaricate, a blocchi, perché compaiano prima della fine dello scaricamento
    partial: Callable[[list[tuple[str, bytes, list[str], bool]]], None] | None = None
    PARTIAL = 100

    #: email già salvate in locale per questo account: uno scaricamento iniziale ripreso le salta
    known: Callable[[], set[str]] | None = None

    def _known(self) -> set[str]:
        try:
            return set(self.known()) if self.known else set()
        except Exception:  # noqa: BLE001
            return set()

    def _emit(self, items: list[tuple[str, bytes, list[str], bool]]) -> None:
        if self.partial and items:
            self.partial(items)

    def _tick(self, done: int, total: int) -> None:
        if self.progress and total:
            try:
                self.progress(done, total)
            except Exception:  # noqa: BLE001 - l'avanzamento non deve mai fermare lo scaricamento
                pass

    def folders(self) -> list[dict]:
        raise NotImplementedError

    def initial(self, limit: int) -> Delta:
        raise NotImplementedError

    def changes(self, cursor: str) -> Delta:
        raise NotImplementedError

    def fetch_raw(self, pid: str) -> bytes:
        raise NotImplementedError

    def cancel(self) -> None:
        """Ferma al più presto il lavoro in corso; chiamata da un altro thread."""

    def close(self) -> None:
        pass
