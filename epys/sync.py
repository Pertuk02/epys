"""Sincronizzazione: un thread per account, che porta i cambiamenti del fornitore in posta.db.

Regola d'oro: il cursore si salva nella stessa transazione dell'ultimo blocco di cambiamenti. Se il PC si
spegne a metà, al giro dopo si ripete lo stesso passo: gli upsert sono idempotenti, quindi niente doppioni.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from epys import mime
from epys.providers.base import AuthRevoked, Cancelled, Delta, Offline, Provider, ProviderError
from epys.store import MailStore

log = logging.getLogger("epys")
CHUNK = 100
BACKOFF = (30, 60, 120, 300, 600)
FOLDERS_EVERY = 3600


class Syncer:
    def __init__(self, store: MailStore, account_id: int, provider: Provider, notify: Callable[[str, dict], None],
                 interval: float = 60):
        self.store, self.account, self.provider, self.notify = store, account_id, provider, notify
        self.interval = interval
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._folders_at = 0.0
        self._prog_at = 0.0
        self._stored: set[str] = set()      # email già salvate a blocchi durante questo giro
        self._early_new = 0
        provider.progress = self._progress
        provider.partial = self._partial
        provider.known = lambda: self.store.pids(self.account)

    # ------------------------------------------------------------------ controllo
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name=f"sync-{self.account}", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5) -> None:
        self._stop.set()
        self._wake.set()
        try:
            self.provider.cancel()            # interrompe subito download e attese in corso
        except Exception:  # noqa: BLE001
            pass
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout)
        try:
            self.provider.close()
        except Exception:  # noqa: BLE001
            pass

    def now(self) -> None:
        self._wake.set()

    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    # ------------------------------------------------------------------ stato
    def _state(self, state: str, detail: str = "", **extra) -> None:
        self.store.set_account_state(self.account, state, detail)
        self.notify("sync_state", {"account": self.account, "state": state, "detail": detail, **extra})

    def _progress(self, done: int, total: int) -> None:
        """Avanzamento dello scaricamento, al massimo 4 volte al secondo (e sempre l'ultimo)."""
        now = time.monotonic()
        if done < total and now - self._prog_at < 0.25:
            return
        self._prog_at = now
        self.notify("sync_progress", {"account": self.account, "done": done, "total": total})

    def _partial(self, items: list[tuple[str, bytes, list[str], bool]]) -> None:
        """Salva subito un blocco di email scaricate, senza cursore: se il giro si interrompe si ripete
        uguale (gli upsert sono idempotenti). A fine giro `apply` non le riscrive."""
        if self._stop.is_set():
            return
        parsed = self._parse(items)
        known = self.store.pids(self.account)
        with self.store.tx():
            for pid, p, raw, folders, unread in parsed:
                self.store.upsert(self.account, pid, p, raw, folders, unread, self._conv(pid))
        self._early_new += sum(1 for x in parsed if x[0] not in known)
        self._stored.update(x[0] for x in parsed)
        self.notify("mail_changed", {"account": self.account, "new": 0})

    def _conv(self, pid: str) -> str | None:
        return (getattr(self.provider, "threads", None) or {}).get(pid)

    def _parse(self, items):
        out = []
        for pid, raw, folders, unread in items:
            try:
                out.append((pid, mime.parse(raw), raw, folders, unread))
            except Exception:  # noqa: BLE001 - un messaggio illeggibile non blocca gli altri
                log.exception("account %s: messaggio %s non leggibile", self.account, pid)
        return out

    def _loop(self) -> None:
        fails = 0
        while not self._stop.is_set():
            started = time.time()
            try:
                self._state("syncing")
                n = self.step()
                self._state("ok", count=n)
                fails = 0
                wait = self.interval
            except Cancelled:
                return
            except AuthRevoked as e:
                log.warning("account %s: accesso da ricollegare (%s)", self.account, e)
                self._state("reconnect", str(e))
                return
            except Offline as e:
                wait = BACKOFF[min(fails, len(BACKOFF) - 1)]
                fails += 1
                self._state("offline", str(e))
            except Exception as e:  # noqa: BLE001 - un errore imprevisto non deve fermare le altre caselle
                log.exception("account %s: errore di sincronizzazione", self.account)
                wait = BACKOFF[min(fails, len(BACKOFF) - 1)]
                fails += 1
                self._state("error", str(e)[:300])
            self._wake.wait(max(0.0, wait - (time.time() - started)) if wait == self.interval else wait)
            self._wake.clear()

    # ------------------------------------------------------------------ un giro
    def step(self) -> int:
        """Un giro completo; restituisce quante email nuove sono arrivate."""
        if time.time() - self._folders_at > FOLDERS_EVERY:
            try:
                self.store.set_folder_list(self.account, self.provider.folders())
                self._folders_at = time.time()
            except (Offline, AuthRevoked):
                raise
            except ProviderError:
                log.warning("account %s: cartelle non lette", self.account)
        total = 0
        self._stored, self._early_new = set(), 0
        while True:
            cursor = self.store.get_cursor(self.account)
            delta = self.provider.initial() if not cursor else self.provider.changes(cursor)
            total += self.apply(delta)
            if not delta.more or self._stop.is_set():
                return total

    def apply(self, d: Delta) -> int:
        early = self._stored
        keep_all = {x[0] for x in d.added} | set(d.keep)
        parsed = self._parse([x for x in d.added if x[0] not in early])
        known = self.store.pids(self.account)
        new = sum(1 for p in parsed if p[0] not in known) + self._early_new
        self._stored, self._early_new = set(), 0
        head, tail = parsed[:-CHUNK] if len(parsed) > CHUNK else [], parsed[-CHUNK:] if len(parsed) > CHUNK else parsed
        for i in range(0, len(head), CHUNK):                      # blocchi senza cursore: si possono ripetere
            with self.store.tx():
                for pid, p, raw, folders, unread in head[i:i + CHUNK]:
                    self.store.upsert(self.account, pid, p, raw, folders, unread, self._conv(pid))
        with self.store.tx():                                     # ultimo blocco + cursore, insieme
            for pid, p, raw, folders, unread in tail:
                self.store.upsert(self.account, pid, p, raw, folders, unread, self._conv(pid))
            for pid, (folders, unread) in d.changed.items():
                self.store.set_folders(self.account, pid, folders, unread)
            for pid in set(d.keep) | set(d.changed):             # conversazione per le email già in locale
                if self._conv(pid):
                    self.store.set_thread(self.account, pid, self._conv(pid))
            for pid in d.removed:
                self.store.remove(self.account, pid)
            if d.full:
                keep = keep_all | set(d.changed)
                for pid in self.store.pids(self.account) - keep:
                    self.store.remove(self.account, pid)
            self.store.set_cursor(self.account, d.cursor)
        if parsed or early or d.changed or d.removed:
            self.notify("mail_changed", {"account": self.account, "new": new})
        return new


class SyncHub:
    """Tutti i Syncer: uno per account. `factory(account_dict) -> Provider`."""

    def __init__(self, store: MailStore, notify: Callable[[str, dict], None], factory: Callable[[dict], Provider],
                 interval: float = 60):
        self.store, self.notify, self.factory, self.interval = store, notify, factory, interval
        self.syncers: dict[int, Syncer] = {}
        self._lock = threading.Lock()

    def start_all(self) -> None:
        for a in self.store.accounts():
            self.add(a["id"])

    def add(self, account_id: int) -> None:
        with self._lock:
            old = self.syncers.pop(account_id, None)
        if old:
            old.stop()
        acc = self.store.account(account_id)
        if not acc:
            return
        try:
            provider = self.factory(acc)
        except AuthRevoked as e:
            self.store.set_account_state(account_id, "reconnect", str(e))
            self.notify("sync_state", {"account": account_id, "state": "reconnect", "detail": str(e)})
            return
        s = Syncer(self.store, account_id, provider, self.notify, self.interval)
        with self._lock:
            self.syncers[account_id] = s
        s.start()

    def remove(self, account_id: int) -> None:
        with self._lock:
            s = self.syncers.pop(account_id, None)
        if s:
            s.stop()

    def now(self, account_id: int | None = None) -> None:
        with self._lock:
            targets = [self.syncers[account_id]] if account_id in self.syncers else list(self.syncers.values()) \
                if account_id is None else []
        for s in targets:
            s.now()

    def stop_all(self) -> None:
        with self._lock:
            items = list(self.syncers.values())
            self.syncers.clear()
        for s in items:
            s.stop(timeout=3)
