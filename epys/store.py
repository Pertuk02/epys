"""posta.db: account, messaggi, cartelle, allegati, grezzi e indice di ricerca.

Si può ricostruire scaricando di nuovo la posta. Le scritture passano da un solo lock: i thread di
sincronizzazione e la finestra condividono la stessa connessione (WAL).
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import zlib
from pathlib import Path

from epys.mime import Parsed, snippet

SCHEMA_VERSION = 3
RAW_MAX = 25 * 1024 * 1024
SCHEMA = """
CREATE TABLE IF NOT EXISTS account(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, address TEXT NOT NULL, name TEXT NOT NULL DEFAULT '',
  color TEXT NOT NULL DEFAULT '', config TEXT NOT NULL DEFAULT '{}', state TEXT NOT NULL DEFAULT 'ok',
  detail TEXT NOT NULL DEFAULT '', cursor TEXT, last_sync REAL NOT NULL DEFAULT 0, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS message(
  id INTEGER PRIMARY KEY, account INTEGER NOT NULL REFERENCES account(id) ON DELETE CASCADE, pid TEXT NOT NULL,
  msgid TEXT NOT NULL, thread TEXT NOT NULL, subject TEXT NOT NULL, from_name TEXT NOT NULL, from_addr TEXT NOT NULL,
  to_json TEXT NOT NULL, cc_json TEXT NOT NULL, date REAL NOT NULL, snippet TEXT NOT NULL,
  unread INTEGER NOT NULL DEFAULT 0, has_att INTEGER NOT NULL DEFAULT 0, headers TEXT NOT NULL DEFAULT '{}',
  UNIQUE(account, pid));
CREATE INDEX IF NOT EXISTS message_date ON message(date DESC, id DESC);
CREATE INDEX IF NOT EXISTS message_acc_date ON message(account, date DESC, id DESC);
CREATE INDEX IF NOT EXISTS message_thread ON message(thread);
CREATE INDEX IF NOT EXISTS message_acc_thread ON message(account, thread, date);
CREATE TABLE IF NOT EXISTS msgfolder(message INTEGER NOT NULL REFERENCES message(id) ON DELETE CASCADE,
  folder TEXT NOT NULL, PRIMARY KEY(message, folder));
CREATE INDEX IF NOT EXISTS msgfolder_folder ON msgfolder(folder, message);
CREATE TABLE IF NOT EXISTS body(id INTEGER PRIMARY KEY REFERENCES message(id) ON DELETE CASCADE,
  text TEXT NOT NULL, html TEXT);
CREATE TABLE IF NOT EXISTS raw(id INTEGER PRIMARY KEY REFERENCES message(id) ON DELETE CASCADE, data BLOB NOT NULL,
  partial INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS att(id INTEGER PRIMARY KEY, message INTEGER NOT NULL REFERENCES message(id) ON DELETE CASCADE,
  idx INTEGER NOT NULL, name TEXT NOT NULL, ctype TEXT NOT NULL, size INTEGER NOT NULL, cid TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS att_message ON att(message);
CREATE TABLE IF NOT EXISTS folder(account INTEGER NOT NULL REFERENCES account(id) ON DELETE CASCADE, fid TEXT NOT NULL,
  name TEXT NOT NULL, kind TEXT NOT NULL DEFAULT '', PRIMARY KEY(account, fid));
CREATE TABLE IF NOT EXISTS analysis(id INTEGER PRIMARY KEY REFERENCES message(id) ON DELETE CASCADE,
  cat TEXT NOT NULL, cert TEXT NOT NULL, rule TEXT NOT NULL, asks INTEGER NOT NULL DEFAULT 0, ver INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS analysis_cat ON analysis(cat);
CREATE TABLE IF NOT EXISTS mdate(message INTEGER NOT NULL REFERENCES message(id) ON DELETE CASCADE, day TEXT NOT NULL,
  time TEXT, kind TEXT NOT NULL, phrase TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS mdate_day ON mdate(day);
CREATE INDEX IF NOT EXISTS mdate_message ON mdate(message);
CREATE TABLE IF NOT EXISTS mdoc(message INTEGER NOT NULL REFERENCES message(id) ON DELETE CASCADE, code TEXT NOT NULL, rev TEXT);
CREATE INDEX IF NOT EXISTS mdoc_code ON mdoc(code);
CREATE INDEX IF NOT EXISTS mdoc_message ON mdoc(message);
CREATE TABLE IF NOT EXISTS mproj(message INTEGER NOT NULL REFERENCES message(id) ON DELETE CASCADE, code TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS mproj_code ON mproj(code);
CREATE INDEX IF NOT EXISTS mproj_message ON mproj(message);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(subject, sender, body, atts,
  tokenize='unicode61 remove_diacritics 2', prefix='2 3');
"""
LIST_COLS = ("m.id, m.account, m.subject, m.from_name, m.from_addr, m.date, m.snippet, m.unread, m.has_att, "
             "m.thread, a.color, a.address")


def _row(r) -> dict:
    return {"id": r[0], "account": r[1], "subject": r[2], "from_name": r[3], "from_addr": r[4], "date": r[5],
            "snippet": r[6], "unread": bool(r[7]), "has_att": bool(r[8]), "thread": r[9], "color": r[10],
            "account_address": r[11]}


def fts_query(q: str) -> str:
    """Testo dell'utente -> query FTS5 sicura: ogni parola tra virgolette, con prefisso, tutte richieste."""
    words = re.findall(r"[\w@.+-]+", q or "", flags=re.UNICODE)
    parts = []
    for w in words:
        w = w.strip(".-+")
        if w:
            parts.append('"' + w.replace('"', '""') + '"*')
    return " ".join(parts)


class MailStore:
    def __init__(self, path: Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=30)
        self.db.executescript("PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA synchronous=NORMAL;")
        old = self.db.execute("PRAGMA user_version").fetchone()[0]
        self.db.executescript(SCHEMA)
        if 0 < old < 2:
            # 2: conversazioni di Gmail. Un giro iniziale (solo elenchi, le email già scaricate non si riscaricano)
            # porta il codice di conversazione anche alle email già in locale.
            self.db.execute("UPDATE account SET cursor=NULL WHERE kind IN ('gmail_api', 'gmail_imap')")
        self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def close(self):
        with self.lock:
            self.db.close()

    # ------------------------------------------------------------------ transazioni
    def tx(self):
        store = self

        class _Tx:
            def __enter__(self):
                store.lock.acquire()
                store.db.execute("BEGIN IMMEDIATE")
                return store

            def __exit__(self, et, ev, tb):
                try:
                    store.db.execute("ROLLBACK" if et else "COMMIT")
                finally:
                    store.lock.release()
                return False
        return _Tx()

    # ------------------------------------------------------------------ account
    def add_account(self, kind: str, address: str, name: str, color: str, config: dict | None = None) -> int:
        with self.lock:
            cur = self.db.execute("INSERT INTO account(kind, address, name, color, config, created) VALUES(?,?,?,?,?,?)",
                                  (kind, address.lower(), name, color, json.dumps(config or {}), time.time()))
            return cur.lastrowid

    def accounts(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT a.id, a.kind, a.address, a.name, a.color, a.config, a.state, a.detail, a.last_sync, "
                "(SELECT count(*) FROM message m JOIN msgfolder f ON f.message=m.id AND f.folder='INBOX' "
                " WHERE m.account=a.id AND m.unread=1), (SELECT count(*) FROM message m WHERE m.account=a.id) "
                "FROM account a ORDER BY a.id").fetchall()
        return [{"id": r[0], "kind": r[1], "address": r[2], "name": r[3], "color": r[4], "config": json.loads(r[5]),
                 "state": r[6], "detail": r[7], "last_sync": r[8], "unread": r[9], "count": r[10]} for r in rows]

    def account(self, account_id: int) -> dict | None:
        return next((a for a in self.accounts() if a["id"] == account_id), None)

    def set_account_state(self, account_id: int, state: str, detail: str = "") -> None:
        with self.lock:
            self.db.execute("UPDATE account SET state=?, detail=? WHERE id=?", (state, detail, account_id))

    def update_account(self, account_id: int, **fields) -> None:
        allowed = {"name", "color", "address"}
        with self.lock:
            for k, v in fields.items():
                if k in allowed:
                    self.db.execute(f"UPDATE account SET {k}=? WHERE id=?", (v, account_id))
                elif k == "config":
                    self.db.execute("UPDATE account SET config=? WHERE id=?", (json.dumps(v), account_id))

    def get_cursor(self, account_id: int) -> str | None:
        with self.lock:
            r = self.db.execute("SELECT cursor FROM account WHERE id=?", (account_id,)).fetchone()
        return r[0] if r else None

    def set_cursor(self, account_id: int, cursor: str | None) -> None:
        with self.lock:
            self.db.execute("UPDATE account SET cursor=?, last_sync=? WHERE id=?", (cursor, time.time(), account_id))

    def remove_account(self, account_id: int) -> None:
        with self.tx():
            ids = [r[0] for r in self.db.execute("SELECT id FROM message WHERE account=?", (account_id,))]
            self.db.executemany("DELETE FROM fts WHERE rowid=?", [(i,) for i in ids])
            self.db.execute("DELETE FROM account WHERE id=?", (account_id,))

    def set_folder_list(self, account_id: int, folders: list[dict]) -> None:
        with self.tx():
            self.db.execute("DELETE FROM folder WHERE account=?", (account_id,))
            self.db.executemany("INSERT OR REPLACE INTO folder(account, fid, name, kind) VALUES(?,?,?,?)",
                                [(account_id, f["id"], f["name"], f.get("kind", "")) for f in folders])

    def folder_list(self, account_id: int) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT fid, name, kind FROM folder WHERE account=? ORDER BY rowid", (account_id,)).fetchall()
        return [{"id": r[0], "name": r[1], "kind": r[2]} for r in rows]

    # ------------------------------------------------------------------ messaggi
    def upsert(self, account: int, pid: str, p: Parsed, raw: bytes, folders: list[str], unread: bool,
               thread: str | None = None) -> int:
        """Idempotente su (account, pid): la stessa email arrivata due volte resta una riga.
        `thread`: la conversazione secondo il fornitore (Gmail); senza, la si ricava dalle intestazioni."""
        thread = thread or (p.references[:1] or p.in_reply_to[:1] or [p.message_id])[0]
        date = p.date.timestamp() if p.date else time.time()
        sender = p.from_[0] or p.from_[1]
        own = self.lock._is_owned() if hasattr(self.lock, "_is_owned") else False
        ctx = _Nop() if own else self.tx()
        with ctx:
            r = self.db.execute("SELECT id FROM message WHERE account=? AND pid=?", (account, pid)).fetchone()
            vals = (p.message_id, thread, p.subject, p.from_[0], p.from_[1], json.dumps(p.to), json.dumps(p.cc), date,
                    snippet(p.text), int(unread), int(bool(p.attachments)), json.dumps(p.headers))
            if r:
                mid = r[0]
                self.db.execute("UPDATE message SET msgid=?, thread=?, subject=?, from_name=?, from_addr=?, to_json=?, "
                                "cc_json=?, date=?, snippet=?, unread=?, has_att=?, headers=? WHERE id=?", vals + (mid,))
                self.db.execute("DELETE FROM att WHERE message=?", (mid,))
                self.db.execute("DELETE FROM fts WHERE rowid=?", (mid,))
                for t in ("analysis WHERE id", "mdate WHERE message", "mdoc WHERE message", "mproj WHERE message"):
                    self.db.execute(f"DELETE FROM {t}=?", (mid,))       # contenuto cambiato: da rianalizzare
            else:
                mid = self.db.execute("INSERT INTO message(msgid, thread, subject, from_name, from_addr, to_json, cc_json, "
                                      "date, snippet, unread, has_att, headers, account, pid) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                      vals + (account, pid)).lastrowid
            self.db.execute("INSERT OR REPLACE INTO body(id, text, html) VALUES(?,?,?)", (mid, p.text, p.html))
            partial = len(raw) > RAW_MAX
            data = raw.split(b"\r\n\r\n", 1)[0] if partial else raw
            self.db.execute("INSERT OR REPLACE INTO raw(id, data, partial) VALUES(?,?,?)", (mid, zlib.compress(data, 6), int(partial)))
            self.db.executemany("INSERT INTO att(message, idx, name, ctype, size, cid) VALUES(?,?,?,?,?,?)",
                                [(mid, i, a.name, a.ctype, a.size, a.content_id) for i, a in enumerate(p.attachments)])
            self._set_folders(mid, folders)
            self.db.execute("INSERT INTO fts(rowid, subject, sender, body, atts) VALUES(?,?,?,?,?)",
                            (mid, p.subject, f"{sender} {p.from_[1]}", p.text[:200_000],
                             " ".join(a.name for a in p.attachments)))
        return mid

    def _set_folders(self, mid: int, folders: list[str]) -> None:
        self.db.execute("DELETE FROM msgfolder WHERE message=?", (mid,))
        self.db.executemany("INSERT OR IGNORE INTO msgfolder(message, folder) VALUES(?,?)", [(mid, f) for f in folders])

    def set_folders(self, account: int, pid: str, folders: list[str], unread: bool | None = None) -> None:
        with self.lock:
            r = self.db.execute("SELECT id FROM message WHERE account=? AND pid=?", (account, pid)).fetchone()
            if not r:
                return
            self._set_folders(r[0], folders)
            if unread is not None:
                self.db.execute("UPDATE message SET unread=? WHERE id=?", (int(unread), r[0]))

    def set_thread(self, account: int, pid: str, thread: str) -> None:
        with self.lock:
            self.db.execute("UPDATE message SET thread=? WHERE account=? AND pid=? AND thread<>?",
                            (thread, account, pid, thread))

    def remove(self, account: int, pid: str) -> None:
        with self.lock:
            r = self.db.execute("SELECT id FROM message WHERE account=? AND pid=?", (account, pid)).fetchone()
            if r:
                self.db.execute("DELETE FROM fts WHERE rowid=?", (r[0],))
                self.db.execute("DELETE FROM message WHERE id=?", (r[0],))

    def pids(self, account: int) -> set[str]:
        with self.lock:
            return {r[0] for r in self.db.execute("SELECT pid FROM message WHERE account=?", (account,))}

    # ------------------------------------------------------------------ lettura
    def list(self, account: int | None, folder: str | None, limit: int = 200,
             before: tuple[float, int] | None = None) -> list[dict]:
        sql = f"SELECT {LIST_COLS} FROM message m JOIN account a ON a.id=m.account"
        where, args = [], []
        if folder:
            sql += " JOIN msgfolder f ON f.message=m.id AND f.folder=?"
            args.append(folder)
        if account is not None:
            where.append("m.account=?")
            args.append(account)
        if before:
            where.append("(m.date < ? OR (m.date = ? AND m.id < ?))")
            args += [before[0], before[0], before[1]]
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY m.date DESC, m.id DESC LIMIT ?"
        args.append(limit)
        with self.lock:
            return [_row(r) for r in self.db.execute(sql, args)]

    def conversations(self, account: int | None, folder: str | None, limit: int = 200,
                      before: tuple[float, int] | None = None, cats: set[str] | None = None,
                      with_unknown: bool = False) -> list[dict]:
        """Una riga per conversazione, come Gmail. La conversazione compare se almeno una sua email è nella
        vista (cartella/account); la riga mostra l'ultima email della vista, la data è quella dell'ultima
        email della conversazione, `n` le conta tutte (anche le tue risposte), `unread` se ce n'è una da leggere.
        Paginazione su (data, id della riga)."""
        hit, args = "SELECT DISTINCT m.account, m.thread FROM message m", []
        if folder:
            hit += " JOIN msgfolder f ON f.message=m.id AND f.folder=?"
            args.append(folder)
        if account is not None:
            hit += " WHERE m.account=?"
            args.append(account)
        vis = "SELECT m.id, m.account, m.thread, m.date FROM message m LEFT JOIN analysis an ON an.id=m.id"
        vargs, vwhere = [], []
        if folder:
            vis += " JOIN msgfolder f ON f.message=m.id AND f.folder=?"
            vargs.append(folder)
        if account is not None:
            vwhere.append("m.account=?")
            vargs.append(account)
        if cats:
            q = ",".join("?" * len(cats))
            vwhere.append(f"(an.cat IN ({q})" + (" OR an.cat IS NULL)" if with_unknown else ")"))
            vargs += sorted(cats)
        if vwhere:
            vis += " WHERE " + " AND ".join(vwhere)
        sql = f"""
        WITH hit AS ({hit}),
        conv AS (SELECT m.account, m.thread, max(m.date) last, count(*) n, max(m.unread) unread
                 FROM message m JOIN hit h ON h.account=m.account AND h.thread=m.thread GROUP BY m.account, m.thread),
        vis AS (SELECT v.id, v.account, v.thread,
                       row_number() OVER (PARTITION BY v.account, v.thread ORDER BY v.date DESC, v.id DESC) rn
                FROM ({vis}) v),
        top AS (SELECT vis.id, conv.last, conv.n, conv.unread FROM vis JOIN conv ON conv.account=vis.account
                AND conv.thread=vis.thread WHERE vis.rn=1)
        SELECT {LIST_COLS}, top.last, top.n, top.unread FROM top JOIN message m ON m.id=top.id
        JOIN account a ON a.id=m.account"""
        allargs = args + vargs
        if before:
            sql += " WHERE (top.last < ? OR (top.last = ? AND m.id < ?))"
            allargs += [before[0], before[0], before[1]]
        sql += " ORDER BY top.last DESC, m.id DESC LIMIT ?"
        allargs.append(limit)
        with self.lock:
            rows = self.db.execute(sql, allargs).fetchall()
        out = []
        for r in rows:
            d = _row(r)
            d.update(date=r[12], n=r[13], unread=bool(r[14]))
            out.append(d)
        return self.with_cats(out)

    def with_cats(self, rows: list[dict]) -> list[dict]:
        got = self.cats_for([r["id"] for r in rows])
        for r in rows:
            c = got.get(r["id"])
            r["cat"], r["cert"] = (c[0], c[1]) if c else ("", "")
        return rows

    def conversation(self, message_id: int) -> list[dict]:
        """Tutte le email della conversazione di `message_id`, dalla più vecchia."""
        with self.lock:
            rows = self.db.execute(f"SELECT {LIST_COLS} FROM message m JOIN account a ON a.id=m.account "
                                   "JOIN message x ON x.id=? AND x.account=m.account AND x.thread=m.thread "
                                   "ORDER BY m.date, m.id", (message_id,)).fetchall()
        return self.with_cats([_row(r) for r in rows])

    def mark_read_many(self, ids: list[int]) -> None:
        with self.lock:
            self.db.executemany("UPDATE message SET unread=0 WHERE id=?", [(i,) for i in ids])

    # ------------------------------------------------------------------ analisi (regole della tappa 2)
    def to_analyze(self, version: int, limit: int = 300) -> list[dict]:
        """Email senza analisi o analizzate con regole vecchie, dalla più recente."""
        with self.lock:
            rows = self.db.execute(
                "SELECT m.id, m.account, m.pid, m.thread, m.msgid, m.subject, m.from_name, m.from_addr, m.to_json, "
                "m.cc_json, m.date, m.headers, b.text, "
                "(SELECT group_concat(folder, char(1)) FROM msgfolder f WHERE f.message=m.id), "
                "(SELECT group_concat(name, char(1)) FROM att WHERE att.message=m.id), "
                "(SELECT count(*) FROM att WHERE att.message=m.id AND (ctype='text/calendar' OR lower(name) LIKE '%.ics')) "
                "FROM message m LEFT JOIN body b ON b.id=m.id LEFT JOIN analysis an ON an.id=m.id "
                "WHERE an.id IS NULL OR an.ver < ? ORDER BY m.date DESC LIMIT ?", (version, limit)).fetchall()
        return [{"id": r[0], "account": r[1], "pid": r[2], "thread": r[3], "msgid": r[4], "subject": r[5],
                 "from_name": r[6], "from_addr": r[7], "to": json.loads(r[8]), "cc": json.loads(r[9]), "date": r[10],
                 "headers": json.loads(r[11] or "{}"), "text": r[12] or "", "folders": (r[13] or "").split("\x01") if r[13] else [],
                 "att_names": (r[14] or "").split("\x01") if r[14] else [], "has_ics": bool(r[15])} for r in rows]

    def save_analysis(self, results: list[dict]) -> None:
        """results: {id, cat, cert, rule, asks, ver, dates: [...], docs: [...], projects: [...]}."""
        with self.tx():
            for r in results:
                if not self.db.execute("SELECT 1 FROM message WHERE id=?", (r["id"],)).fetchone():
                    continue                                    # cancellata nel frattempo
                self.db.execute("INSERT OR REPLACE INTO analysis(id, cat, cert, rule, asks, ver) VALUES(?,?,?,?,?,?)",
                                (r["id"], r["cat"], r["cert"], r["rule"], int(r.get("asks", 0)), r["ver"]))
                for t in ("mdate", "mdoc", "mproj"):
                    self.db.execute(f"DELETE FROM {t} WHERE message=?", (r["id"],))
                self.db.executemany("INSERT INTO mdate(message, day, time, kind, phrase) VALUES(?,?,?,?,?)",
                                    [(r["id"], d["day"], d.get("time"), d["kind"], d.get("phrase", "")) for d in r.get("dates", [])])
                self.db.executemany("INSERT INTO mdoc(message, code, rev) VALUES(?,?,?)",
                                    [(r["id"], d["code"], d.get("rev")) for d in r.get("docs", [])])
                self.db.executemany("INSERT INTO mproj(message, code) VALUES(?,?)",
                                    [(r["id"], c) for c in r.get("projects", [])])

    def set_category(self, ids: list[int], cat: str, cert: str, rule: str) -> None:
        with self.lock:
            self.db.executemany("UPDATE analysis SET cat=?, cert=?, rule=? WHERE id=?", [(cat, cert, rule, i) for i in ids])

    def invalidate_analysis(self, ids: list[int] | None = None) -> None:
        with self.lock:
            if ids is None:
                self.db.execute("UPDATE analysis SET ver=0")
            else:
                self.db.executemany("UPDATE analysis SET ver=0 WHERE id=?", [(i,) for i in ids])

    def analysis_progress(self) -> tuple[int, int]:
        with self.lock:
            done = self.db.execute("SELECT count(*) FROM analysis").fetchone()[0]
            total = self.db.execute("SELECT count(*) FROM message").fetchone()[0]
        return done, total

    def sent_to(self, me: set[str]) -> dict[str, int]:
        """Indirizzo -> quante email gli hai scritto (da qualsiasi tua casella)."""
        out: dict[str, int] = {}
        if not me:
            return out
        q = ",".join("?" * len(me))
        with self.lock:
            rows = self.db.execute(f"SELECT to_json, cc_json FROM message WHERE lower(from_addr) IN ({q})", list(me)).fetchall()
        for to, cc in rows:
            for _, a in json.loads(to) + json.loads(cc):
                a = (a or "").lower()
                if a and a not in me:
                    out[a] = out.get(a, 0) + 1
        return out

    def ids_where(self, field: str, value: str) -> list[int]:
        """Email che una tua regola riguarda: mittente esatto, dominio, parola nell'oggetto."""
        v = value.lower()
        with self.lock:
            if field == "sender":
                rows = self.db.execute("SELECT id FROM message WHERE lower(from_addr)=?", (v,))
            elif field == "domain":
                rows = self.db.execute("SELECT id FROM message WHERE lower(from_addr) LIKE ? OR lower(from_addr) LIKE ?",
                                       (f"%@{v}", f"%.{v}"))
            else:
                rows = self.db.execute("SELECT id FROM message WHERE instr(lower(subject), ?) > 0", (v,))
            return [r[0] for r in rows]

    def cats_for(self, ids: list[int]) -> dict[int, tuple[str, str, str]]:
        out = {}
        with self.lock:
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                q = ",".join("?" * len(part))
                for r in self.db.execute(f"SELECT id, cat, cert, rule FROM analysis WHERE id IN ({q})", part):
                    out[r[0]] = (r[1], r[2], r[3])
        return out

    def ref(self, message_id: int) -> tuple[str, str] | None:
        """(indirizzo della casella, pid): il riferimento stabile che usa organizzazione.db."""
        with self.lock:
            r = self.db.execute("SELECT a.address, m.pid FROM message m JOIN account a ON a.id=m.account WHERE m.id=?",
                                (message_id,)).fetchone()
        return (r[0], r[1]) if r else None

    def by_ref(self, address: str, pid: str) -> int | None:
        with self.lock:
            r = self.db.execute("SELECT m.id FROM message m JOIN account a ON a.id=m.account WHERE a.address=? AND m.pid=?",
                                (address, pid)).fetchone()
        return r[0] if r else None

    def query(self, sql: str, args=()) -> list[tuple]:
        """Lettura libera per le viste della tappa 2 (organizer.py)."""
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def get(self, message_id: int) -> dict | None:
        with self.lock:
            r = self.db.execute(f"SELECT {LIST_COLS}, m.to_json, m.cc_json, b.text, b.html, m.pid, m.headers, m.msgid "
                                "FROM message m JOIN account a ON a.id=m.account LEFT JOIN body b ON b.id=m.id "
                                "WHERE m.id=?", (message_id,)).fetchone()
            if not r:
                return None
            atts = self.db.execute("SELECT id, idx, name, ctype, size, cid FROM att WHERE message=? ORDER BY idx",
                                   (message_id,)).fetchall()
            folders = [x[0] for x in self.db.execute("SELECT folder FROM msgfolder WHERE message=?", (message_id,))]
        d = _row(r)
        d.update(to=json.loads(r[12]), cc=json.loads(r[13]), text=r[14] or "", html=r[15], pid=r[16],
                 headers=json.loads(r[17]), msgid=r[18], folders=folders,
                 attachments=[{"id": a[0], "idx": a[1], "name": a[2], "ctype": a[3], "size": a[4], "cid": a[5]} for a in atts])
        return d

    def raw(self, message_id: int) -> tuple[bytes, bool] | None:
        with self.lock:
            r = self.db.execute("SELECT data, partial FROM raw WHERE id=?", (message_id,)).fetchone()
        return (zlib.decompress(r[0]), bool(r[1])) if r else None

    def attachment(self, att_id: int) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT message, idx, name, ctype, size FROM att WHERE id=?", (att_id,)).fetchone()
        return {"message": r[0], "idx": r[1], "name": r[2], "ctype": r[3], "size": r[4]} if r else None

    def search(self, q: str, limit: int = 200) -> list[dict]:
        fq = fts_query(q)
        if not fq:
            return []
        with self.lock:
            try:
                rows = self.db.execute(f"SELECT {LIST_COLS} FROM fts JOIN message m ON m.id=fts.rowid "
                                       "JOIN account a ON a.id=m.account WHERE fts MATCH ? "
                                       "ORDER BY m.date DESC LIMIT ?", (fq, limit)).fetchall()
            except sqlite3.OperationalError:
                return []
        return self.with_cats([_row(r) for r in rows])

    def mark_read(self, message_id: int) -> None:
        with self.lock:
            self.db.execute("UPDATE message SET unread=0 WHERE id=?", (message_id,))


class _Nop:
    def __enter__(self):
        return None

    def __exit__(self, *a):
        return False
