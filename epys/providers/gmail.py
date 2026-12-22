"""Gmail con l'API ufficiale. In questa tappa solo lettura: nessuna modifica alla casella.

Cursore = historyId di Gmail. Se è troppo vecchio (404) si riparte da un elenco completo.
"""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from epys.providers.base import AuthRevoked, Delta, Offline, Provider, ProviderError

HIDDEN = {"UNREAD", "CHAT", "SPAM", "TRASH", "CATEGORY_PERSONAL", "CATEGORY_SOCIAL", "CATEGORY_PROMOTIONS",
          "CATEGORY_UPDATES", "CATEGORY_FORUMS", "IMPORTANT", "YELLOW_STAR"}
SYSTEM_NAMES = {"INBOX": "Inbox", "SENT": "Sent", "DRAFT": "Drafts", "STARRED": "Starred"}
GONE = {"SPAM", "TRASH"}


class _NotFound(Exception):
    pass


def _api() -> str:
    return os.environ.get("EPYS_GMAIL_API", "https://gmail.googleapis.com/gmail/v1/users/me")


class GmailProvider(Provider):
    def __init__(self, token: Callable[[bool], str], limit: int = 1000, workers: int = 6):
        """token(force) -> access token valido (force=True: rinnova adesso); solleva AuthRevoked."""
        self._token = token
        self.limit = limit
        self.workers = workers

    # ------------------------------------------------------------------ http
    def _get(self, path: str, params: dict | None = None) -> dict:
        url = _api() + path + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
        force = False
        for attempt in range(5):
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._token(force)}"})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return json.loads(r.read().decode())
            except urllib.error.HTTPError as e:
                if e.code == 401:
                    if force:
                        raise AuthRevoked("Google ha rifiutato l'accesso.") from e
                    force = True
                    continue
                if e.code == 404:
                    raise _NotFound(path) from e
                if e.code == 403 and b"insufficient" in e.read().lower():
                    raise AuthRevoked("Permessi insufficienti: ricollega l'account.") from e
                if e.code in (429, 500, 502, 503, 504):
                    time.sleep(min(2 ** attempt, 20))
                    continue
                raise ProviderError(f"Gmail HTTP {e.code}") from e
            except (urllib.error.URLError, OSError, TimeoutError) as e:
                raise Offline(str(e)) from e
        raise ProviderError("Gmail non risponde (troppi tentativi).")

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
        return data, m.get("labelIds", [])

    def _fetch_many(self, pids: list[str]) -> list[tuple[str, bytes, list[str], bool]]:
        out = []
        with ThreadPoolExecutor(self.workers) as ex:
            for pid, got in zip(pids, ex.map(self._raw, pids)):
                if got is None or set(got[1]) & GONE:
                    continue
                folders, unread = self._labels(got[1])
                out.append((pid, got[0], folders, unread))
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
            ids += [m["id"] for m in r.get("messages", [])]
            token = r.get("nextPageToken")
            if not token:
                break
        return Delta(added=self._fetch_many(ids), cursor=hist, full=True)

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
