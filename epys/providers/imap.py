"""Caselle IMAP, compresa Gmail con la password per le app. Sola lettura: EXAMINE e BODY.PEEK.

pid: X-GM-MSGID su Gmail (stesso id in tutte le etichette), altrove "cartella:uidvalidity:uid".
Cursore (JSON): {cartella: [uidvalidity, ultimo_uid]} + "_check": ora dell'ultimo controllo completo.
"""
from __future__ import annotations

import imaplib
import json
import re
import socket
import ssl
import time
from typing import Callable

from epys.providers.base import AuthRevoked, Cancelled, Delta, Offline, Provider, ProviderError

BIG = 25 * 1024 * 1024
FULL_CHECK = 15 * 60
GM_LABELS = {"\\Inbox": "INBOX", "\\Sent": "SENT", "\\Draft": "DRAFT", "\\Starred": "STARRED",
             "\\Important": None, "\\Spam": None, "\\Trash": None}
_FETCH_HEAD = re.compile(rb"UID (\d+)")
_FLAGS = re.compile(rb"FLAGS \(([^)]*)\)")
_GMID = re.compile(rb"X-GM-MSGID (\d+)")
_GMTHR = re.compile(rb"X-GM-THRID (\d+)")
_GMLAB = re.compile(rb"X-GM-LABELS \(((?:[^()\"]|\"(?:[^\"\\]|\\.)*\")*)\)")
_SIZE = re.compile(rb"RFC822\.SIZE (\d+)")


def _labels(blob: bytes) -> list[str]:
    out = []
    for tok in re.findall(rb'"((?:[^"\\]|\\.)*)"|(\S+)', blob):
        s = (tok[0] or tok[1]).decode("utf-8", "replace").replace('\\"', '"').replace("\\\\", "\\")
        if s in GM_LABELS:
            if GM_LABELS[s]:
                out.append(GM_LABELS[s])
        else:
            out.append(s)
    return out


class ImapProvider(Provider):
    def __init__(self, host: str, port: int, user: str, password: Callable[[], str], gmail: bool = False,
                 limit: int = 1000, connect: Callable | None = None):
        self.host, self.port, self.user, self._password = host, int(port), user, password
        self.gmail = gmail or host.lower().endswith("gmail.com")
        self.limit = limit
        self._connect = connect or (lambda: imaplib.IMAP4_SSL(self.host, self.port, timeout=60,
                                                               ssl_context=ssl.create_default_context()))
        self._c = None
        self._done = self._total = 0                            # avanzamento dello scaricamento iniziale
        self._cancelled = False
        self.threads: dict[str, str] = {}                       # pid -> conversazione Gmail (X-GM-THRID)
        self._folders: list[tuple[str, str]] | None = None     # (nome IMAP, id cartella in Epys)

    # ------------------------------------------------------------------ connessione
    def _conn(self):
        if self._c is not None:
            try:
                self._c.noop()
                return self._c
            except Exception:  # noqa: BLE001
                self._c = None
        try:
            c = self._connect()
        except (OSError, socket.timeout, ssl.SSLError) as e:
            raise Offline(f"{self.host}: {e}") from e
        try:
            c.login(self.user, self._password().replace(" ", "") if self.gmail else self._password())
        except imaplib.IMAP4.error as e:
            raise AuthRevoked(f"Accesso rifiutato da {self.host}.") from e
        except (OSError, socket.timeout) as e:
            raise Offline(str(e)) from e
        self._c = c
        return c

    def cancel(self):
        self._cancelled = True

    def close(self):
        if self._c is not None:
            try:
                self._c.logout()
            except Exception:  # noqa: BLE001
                pass
            self._c = None

    def _do(self, fn):
        try:
            return fn(self._conn())
        except (imaplib.IMAP4.abort, OSError, socket.timeout) as e:
            self._c = None
            raise Offline(str(e)) from e
        except imaplib.IMAP4.error as e:
            raise ProviderError(str(e)) from e

    # ------------------------------------------------------------------ cartelle
    def _special(self, c, flag: str) -> str | None:
        typ, rows = c.list()
        for r in rows or []:
            s = r.decode("utf-8", "replace") if isinstance(r, bytes) else str(r)
            if flag in s:
                m = re.search(r'"([^"]+)"\s*$', s) or re.search(r"\s(\S+)\s*$", s)
                if m:
                    return m.group(1)
        return None

    def _plan(self, c) -> list[tuple[str, str]]:
        if self._folders is None:
            if self.gmail:
                self._folders = [(self._special(c, "\\All") or "INBOX", "*")]
            else:
                sent = self._special(c, "\\Sent")
                self._folders = [("INBOX", "INBOX")] + ([(sent, "SENT")] if sent else [])
        return self._folders

    def folders(self) -> list[dict]:
        if self.gmail:
            return [{"id": "INBOX", "name": "Inbox", "kind": "system"}, {"id": "SENT", "name": "Sent", "kind": "system"},
                    {"id": "STARRED", "name": "Starred", "kind": "system"}]
        plan = self._do(self._plan)
        return [{"id": fid, "name": {"INBOX": "Inbox", "SENT": "Sent"}.get(fid, fid), "kind": "system"} for _, fid in plan]

    @staticmethod
    def _examine(c, name: str) -> int:
        typ, _ = c.select(f'"{name}"', readonly=True)
        if typ != "OK":
            raise ProviderError(f"Cartella non apribile: {name}")
        v = c.response("UIDVALIDITY")[1]
        return int((v[-1] if v and v[-1] else b"0"))

    # ------------------------------------------------------------------ scaricamento
    def _items(self, c, uids: list[bytes], name: str, fid: str, uidv: int, have: set[str] | None = None,
               changed: dict | None = None) -> list[tuple[str, bytes, list[str], bool]]:
        """Scarica le email `uids`. Quelle in `have` (già in locale) non si riscaricano: le loro cartelle e lo
        stato di lettura, che arrivano gratis con FLAGS, vanno in `changed`."""
        if not uids:
            return []
        extra = " X-GM-MSGID X-GM-THRID X-GM-LABELS" if self.gmail else ""
        sizes = {}
        for i in range(0, len(uids), 300):
            typ, rows = c.uid("FETCH", b",".join(uids[i:i + 300]), f"(RFC822.SIZE FLAGS{extra})")
            for r in rows or []:
                head = r if isinstance(r, bytes) else r[0]
                u, s = _FETCH_HEAD.search(head), _SIZE.search(head)
                if u:
                    sizes[u.group(1)] = (int(s.group(1)) if s else 0, head)
        out, sent = [], 0
        for k, u in enumerate(uids, 1):
            if self._cancelled:
                raise Cancelled("fermato")
            self._done += 1
            self._tick(*((self._done, self._total) if self._total else (k, len(uids))))
            size, head = sizes.get(u, (0, b""))
            flags = (_FLAGS.search(head).group(1) if _FLAGS.search(head) else b"").split()
            unread = b"\\Seen" not in flags
            if self.gmail:
                gm = _GMID.search(head)
                lab = _GMLAB.search(head)
                if not gm:
                    continue
                pid, labels = gm.group(1).decode(), (_labels(lab.group(1)) if lab else [])
                thr = _GMTHR.search(head)
                if thr:
                    self.threads[pid] = "g:" + thr.group(1).decode()
            else:
                pid, labels = f"{fid}:{uidv}:{u.decode()}", [fid]
            if have is not None and pid in have:
                if changed is not None:
                    changed[pid] = (labels, unread)
                continue
            part = "BODY.PEEK[HEADER]" if size > BIG else "BODY.PEEK[]"
            typ, rows = c.uid("FETCH", u, f"({part})")
            raw = next((r[1] for r in rows or [] if isinstance(r, tuple)), None)
            if raw is None:
                continue
            out.append((pid, raw, labels, unread))
            if len(out) - sent >= self.PARTIAL:
                self._emit(out[sent:])
                sent = len(out)
        return out

    def _search(self, c, crit: str) -> list[bytes]:
        typ, data = c.uid("SEARCH", None, crit)
        return [int(x) for x in (data[0] or b"").split()] if typ == "OK" else []

    def initial(self, limit: int | None = None) -> Delta:
        limit = limit or self.limit

        def run(c):
            cur, added, plan, changed, have = {}, [], [], {}, self._known()
            for name, fid in self._plan(c):                     # prima si conta, così l'avanzamento ha un totale
                uidv = self._examine(c, name)
                uids = sorted(self._search(c, "ALL"))
                share = limit if fid in ("*", "INBOX") else max(50, limit // 4)
                plan.append((name, fid, uidv, uids, [str(u).encode() for u in uids[-share:]]))
            self._done, self._total = 0, sum(len(p[4]) for p in plan)
            for name, fid, uidv, uids, pick in plan:
                if self._examine(c, name) != uidv:
                    raise ProviderError("La cartella è cambiata durante lo scaricamento: riprovo.")
                added += self._items(c, pick, name, fid, uidv, have, changed)
                cur[name] = [uidv, uids[-1] if uids else 0]
            cur["_check"] = time.time()
            return Delta(added=added, changed=changed, cursor=json.dumps(cur), full=True)
        return self._do(run)

    def changes(self, cursor: str) -> Delta:
        try:
            cur = json.loads(cursor)
        except ValueError:
            return self.initial()

        def run(c):
            self._done = self._total = 0
            d = Delta()
            full_check = time.time() - cur.get("_check", 0) > FULL_CHECK
            for name, fid in self._plan(c):
                uidv = self._examine(c, name)
                prev = cur.get(name)
                if not prev or prev[0] != uidv:
                    return None                                   # UIDVALIDITY cambiato: tutto da capo
                last = prev[1]
                new = [u for u in self._search(c, f"UID {last + 1}:*") if u > last]
                d.added += self._items(c, [str(u).encode() for u in sorted(new)], name, fid, uidv)
                if new:
                    cur[name] = [uidv, max(new)]
                if full_check:
                    self._check(c, name, fid, uidv, d)
            if full_check:
                cur["_check"] = time.time()
            d.cursor = json.dumps(cur)
            return d
        out = self._do(run)
        return self.initial() if out is None else out

    def _check(self, c, name: str, fid: str, uidv: int, d: Delta) -> None:
        """Ogni 15 minuti: letto/non letto ed etichette degli ultimi `limit` messaggi. Il Delta diventa
        "completo": ciò che in locale non compare più (cancellato o spostato) verrà tolto."""
        uids = sorted(self._search(c, "ALL"))[-self.limit:]
        d.full = True
        if not uids:
            return
        extra = " X-GM-MSGID X-GM-LABELS" if self.gmail else ""
        typ, rows = c.uid("FETCH", f"{uids[0]}:*".encode(), f"(FLAGS{extra})")
        for r in rows or []:
            head = r if isinstance(r, bytes) else r[0]
            u = _FETCH_HEAD.search(head)
            if not u:
                continue
            fl = _FLAGS.search(head)
            unread = b"\\Seen" not in (fl.group(1) if fl else b"")
            if self.gmail:
                gm, lab = _GMID.search(head), _GMLAB.search(head)
                if gm:
                    d.changed[gm.group(1).decode()] = (_labels(lab.group(1)) if lab else [], unread)
            else:
                d.changed[f"{fid}:{uidv}:{u.group(1).decode()}"] = ([fid], unread)

    def fetch_raw(self, pid: str) -> bytes:
        def run(c):
            if self.gmail:
                name = self._plan(c)[0][0]
                self._examine(c, name)
                uids = self._search(c, f"X-GM-MSGID {pid}")
            else:
                fid, uidv, uid = pid.split(":")
                name = next(n for n, f in self._plan(c) if f == fid)
                if self._examine(c, name) != int(uidv):
                    raise ProviderError("Messaggio non più presente.")
                uids = [int(uid)]
            if not uids:
                raise ProviderError("Messaggio non più presente.")
            typ, rows = c.uid("FETCH", str(uids[0]).encode(), "(BODY.PEEK[])")
            raw = next((r[1] for r in rows or [] if isinstance(r, tuple)), None)
            if raw is None:
                raise ProviderError("Messaggio non più presente.")
            return raw
        return self._do(run)
