"""Gmail con l'API ufficiale. In questa tappa solo lettura: nessuna modifica alla casella.

Cursore = historyId di Gmail. Se è troppo vecchio (404) si riparte da un elenco completo.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from epys.providers.base import AuthRevoked, Cancelled, Delta, Offline, Provider, ProviderError

# Le categorie di Gmail (Promozioni, Social, Aggiornamenti, Forum) restano sull'email come indizio per le regole
# della tappa 2; l'elenco delle cartelle le nasconde comunque (folders()).
HIDDEN = {"UNREAD", "CHAT", "SPAM", "TRASH", "CATEGORY_PERSONAL", "IMPORTANT", "YELLOW_STAR"}
SYSTEM_NAMES = {"INBOX": "Inbox", "SENT": "Sent", "DRAFT": "Drafts", "STARRED": "Starred"}
GONE = {"SPAM", "TRASH"}


RATE_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded", "concurrentLimitExceeded",
                "dailyLimitExceeded", "backendError"}
log = logging.getLogger("epys")


class Pacer:
    """Tiene le richieste sotto il limite di Google per utente (6000 unità al minuto, cioè 100 al secondo; anche
    le richieste rifiutate contano). Si sta al 70%: un messages.get costa 5 unità, quindi circa 14 email al
    secondo. Dopo un rifiuto per frequenza si fermano tutti i thread insieme, con attese che raddoppiano."""

    def __init__(self, rate: float = 70, burst: float = 100, clock=None, sleep=None):
        self.rate, self.burst = rate, burst
        self.clock = clock or time.monotonic
        self.stopped = threading.Event()
        self.sleep = sleep or (lambda s: self.stopped.wait(s))
        self.tokens, self.last, self.hold_until, self.pause = burst, self.clock(), 0.0, 0.0
        self.lock = threading.Lock()

    def take(self, units: float) -> None:
        while True:
            if self.stopped.is_set():
                raise Cancelled("fermato")
            with self.lock:
                now = self.clock()
                self.tokens = min(self.burst, self.tokens + (now - self.last) * self.rate)
                self.last = now
                wait = self.hold_until - now
                if wait <= 0:
                    if self.tokens >= units - 1e-6:
                        self.tokens -= units
                        return
                    wait = (units - self.tokens) / self.rate
            self.sleep(wait)

    def limited(self) -> float:
        """Google ha rifiutato per frequenza: pausa comune (5 s, 10, 20, fino a 60) e secchio svuotato."""
        with self.lock:
            now = self.clock()
            if now >= self.hold_until:              # i thread rifiutati insieme contano come un solo rifiuto
                self.pause = min(60.0, self.pause * 2 or 5.0)
                self.hold_until = now + self.pause + random.random()
            self.tokens = 0
            return self.hold_until - now

    def ok(self) -> None:
        with self.lock:
            if self.clock() >= self.hold_until:
                self.pause = 0.0


def _cost(path: str) -> int:
    return {"/history": 2, "/labels": 1, "/profile": 1}.get(path, 5)


class _NotFound(Exception):
    pass


def _reason(e: urllib.error.HTTPError) -> tuple[str, str]:
    """(motivo, messaggio) dalla risposta di errore di Google."""
    try:
        body = json.loads(e.read().decode("utf-8", "replace"))
        err = body.get("error", {})
        reasons = [x.get("reason", "") for x in err.get("errors", [])] or [err.get("status", "")]
        for d in err.get("details", []):
            if d.get("reason"):
                reasons.append(d["reason"])
        reason = next((r for r in reasons if r in RATE_REASONS), reasons[0] if reasons else "")
        return reason, str(err.get("message", ""))
    except Exception:  # noqa: BLE001
        return "", ""


def _api() -> str:
    return os.environ.get("EPYS_GMAIL_API", "https://gmail.googleapis.com/gmail/v1/users/me")


class GmailProvider(Provider):
    def __init__(self, token: Callable[[bool], str], limit: int = 1000, workers: int = 3):
        """token(force) -> access token valido (force=True: rinnova adesso); solleva AuthRevoked."""
        self._token = token
        self.limit = limit
        self.workers = workers
        self.pacer = Pacer()
        self.threads: dict[str, str] = {}      # pid -> conversazione di Gmail ("g:<threadId>")

    def cancel(self) -> None:
        self.pacer.stopped.set()
    # ------------------------------------------------------------------ http
    def _get(self, path: str, params: dict | None = None) -> dict:
        url = _api() + path + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
        force = False
        for attempt in range(8):
            self.pacer.take(_cost(path))
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._token(force)}"})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    out = json.loads(r.read().decode())
                self.pacer.ok()
                return out
            except urllib.error.HTTPError as e:
                reason, msg = _reason(e)
                if e.code == 401:
                    if force:
                        raise AuthRevoked("Google ha rifiutato l'accesso.") from e
                    force = True
                    continue
                if e.code == 404:
                    raise _NotFound(path) from e
                if e.code == 429 or (e.code == 403 and reason in RATE_REASONS):
                    wait = self.pacer.limited()
                    log.info("Gmail %s (%s): pausa di %.0f s", e.code, reason or msg[:80], wait)
                    continue
                if e.code in (500, 502, 503, 504):
                    log.info("Gmail %s: riprovo", e.code)
                    self.pacer.sleep(min(2 ** attempt, 32) + random.random())
                    continue
                if e.code == 403 and reason in ("insufficientPermissions", "forbidden") and "scope" in msg.lower():
                    raise AuthRevoked("Permessi insufficienti: ricollega l'account e lascia spuntate tutte le voci.") from e
                log.warning("Gmail %s su %s: %s %s", e.code, path.split("?")[0], reason, msg[:300])
                raise ProviderError(f"Gmail {e.code}: {msg[:160] or reason}") from e
            except (urllib.error.URLError, OSError, TimeoutError) as e:
                raise Offline(str(e)) from e
        raise ProviderError("Gmail rallenta le richieste: riprovo tra poco.")

    # ------------------------------------------------------------------ parti
    def folders(self) -> list[dict]:
        out = []
        for lab in self._get("/labels").get("labels", []):
            lid = lab["id"]
            if lid in HIDDEN or lid.startswith("CATEGORY_"):
                continue
            sys_ = lab.get("type") == "system"
            if sys_ and lid not in SYSTEM_NAMES:
                continue
            out.append({"id": lid, "name": SYSTEM_NAMES.get(lid, lab.get("name", lid)), "kind": "system" if sys_ else "user"})
        order = {k: i for i, k in enumerate(SYSTEM_NAMES)}
        return sorted(out, key=lambda f: (order.get(f["id"], 99), f["name"].lower()))

    @staticmethod
    def _labels(ids: list[str]) -> tuple[list[str], bool]:
        return [x for x in ids if x not in HIDDEN], "UNREAD" in ids

    def _raw(self, pid: str) -> tuple[bytes, list[str]] | None:
        try:
            m = self._get(f"/messages/{pid}", {"format": "raw"})
        except _NotFound:
            return None
        data = base64.urlsafe_b64decode(m["raw"] + "=" * (-len(m["raw"]) % 4))
        if m.get("threadId"):
            self.threads[pid] = "g:" + m["threadId"]
        return data, m.get("labelIds", [])

    def _fetch_many(self, pids: list[str], offset: int = 0, total: int | None = None) -> list[tuple[str, bytes, list[str], bool]]:
        total = total or len(pids)
        out, sent = [], 0
        ex = ThreadPoolExecutor(self.workers)
        try:
            for i, (pid, got) in enumerate(zip(pids, ex.map(self._raw, pids)), 1):
                self._tick(offset + i, total)
                if got is None or set(got[1]) & GONE:
                    continue
                folders, unread = self._labels(got[1])
                out.append((pid, got[0], folders, unread))
                if len(out) - sent >= self.PARTIAL:
                    self._emit(out[sent:])
                    sent = len(out)
        finally:
            ex.shutdown(wait=False, cancel_futures=True)     # un errore o una chiusura non lasciano code aperte
        return out

    def fetch_raw(self, pid: str) -> bytes:
        got = self._raw(pid)
        if got is None:
            raise ProviderError("Messaggio non più presente su Gmail.")
        return got[0]

    # ------------------------------------------------------------------ sincronizzazione
    def initial(self, limit: int | None = None) -> Delta:
        limit = limit or self.limit
        hist = str(self._get("/profile")["historyId"])
        ids, token = [], None
        while len(ids) < limit:
            params = {"maxResults": min(500, limit - len(ids))}
            if token:
                params["pageToken"] = token
            r = self._get("/messages", params)
            for m in r.get("messages", []):
                ids.append(m["id"])
                if m.get("threadId"):
                    self.threads[m["id"]] = "g:" + m["threadId"]
            token = r.get("nextPageToken")
            if not token:
                break
        have = self._known()
        keep = [i for i in ids if i in have]
        todo = [i for i in ids if i not in have]
        return Delta(added=self._fetch_many(todo, len(keep), len(ids)), cursor=hist, full=True, keep=keep)

    def changes(self, cursor: str) -> Delta:
        added, deleted, touched = [], set(), set()
        token, last = None, cursor
        try:
            while True:
                params = {"startHistoryId": cursor, "maxResults": 500}
                if token:
                    params["pageToken"] = token
                r = self._get("/history", params)
                last = str(r.get("historyId", last))
                for h in r.get("history", []):
                    for x in h.get("messagesAdded", []):
                        added.append(x["message"]["id"])
                        if x["message"].get("threadId"):
                            self.threads[x["message"]["id"]] = "g:" + x["message"]["threadId"]
                    for x in h.get("messagesDeleted", []):
                        deleted.add(x["message"]["id"])
                    for k in ("labelsAdded", "labelsRemoved"):
                        for x in h.get(k, []):
                            touched.add(x["message"]["id"])
                token = r.get("nextPageToken")
                if not token:
                    break
        except _NotFound:
            return self.initial()
        added = [p for p in dict.fromkeys(added) if p not in deleted]
        d = Delta(cursor=last, removed=sorted(deleted))
        d.added = self._fetch_many(added)
        gone_on_add = set(added) - {a[0] for a in d.added}
        d.removed += sorted(gone_on_add)
        for pid in touched - deleted - set(added):
            try:
                m = self._get(f"/messages/{pid}", {"format": "minimal"})
            except _NotFound:
                d.removed.append(pid)
                continue
            labels = m.get("labelIds", [])
            if set(labels) & GONE:
                d.removed.append(pid)
            else:
                d.changed[pid] = self._labels(labels)
        return d
