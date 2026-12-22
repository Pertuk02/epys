"""Tappa 2: l'organizzazione.

- organizzazione.db: le tue decisioni, che non si possono riscaricare: regole, correzioni, «Fatto»/«Rimanda»,
  commesse. Le email vi sono indicate con (indirizzo della casella, pid), che resta valido anche se posta.db
  viene ricostruito.
- Analyzer: in background applica rules.py a ogni email e salva in posta.db tipo, date, documenti, codici di
  commessa (si possono sempre ricalcolare).
- Viste: Oggi, Persone, Commesse, Documenti, calcolate al momento dai due database.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

from epys import mime, rules
from epys.store import MailStore

log = logging.getLogger("epys")

ORG_SCHEMA = """
CREATE TABLE IF NOT EXISTS rule(id INTEGER PRIMARY KEY, field TEXT NOT NULL, value TEXT NOT NULL, cat TEXT NOT NULL,
  created REAL NOT NULL, UNIQUE(field, value));
CREATE TABLE IF NOT EXISTS override(box TEXT NOT NULL, pid TEXT NOT NULL, cat TEXT NOT NULL, PRIMARY KEY(box, pid));
CREATE TABLE IF NOT EXISTS todo(key TEXT PRIMARY KEY, state TEXT NOT NULL, until REAL NOT NULL DEFAULT 0, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS project(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL, name TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'active', created REAL NOT NULL, UNIQUE(kind, key));
CREATE TABLE IF NOT EXISTS project_msg(project INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  box TEXT NOT NULL, pid TEXT NOT NULL, how TEXT NOT NULL, PRIMARY KEY(project, box, pid));
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""
WAIT_DAYS = 3                   # «Aspetto risposta» dopo 3 giorni
RECENT_DAYS = 30                # Oggi guarda le conversazioni dell'ultimo mese
DOC_DAYS = 14
BACKUPS_KEPT = 7


def _now() -> float:
    return time.time()


class OrgStore:
    def __init__(self, path: Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = Path(path)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=30)
        self.db.executescript("PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;")
        self.db.executescript(ORG_SCHEMA)

    def close(self):
        with self.lock:
            self.db.close()

    def q(self, sql: str, args=()) -> list[tuple]:
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def x(self, sql: str, args=()) -> int:
        with self.lock:
            return self.db.execute(sql, args).lastrowid

    # ------------------------------------------------------------------ regole e correzioni
    def rules(self) -> list[dict]:
        return [{"id": r[0], "field": r[1], "value": r[2], "cat": r[3], "created": r[4]}
                for r in self.q("SELECT id, field, value, cat, created FROM rule ORDER BY created DESC")]

    def add_rule(self, field: str, value: str, cat: str) -> int:
        if field not in ("sender", "domain", "subject") or cat not in rules.CATS or not value.strip():
            raise ValueError("Regola non valida.")
        with self.lock:
            self.db.execute("INSERT INTO rule(field, value, cat, created) VALUES(?,?,?,?) "
                            "ON CONFLICT(field, value) DO UPDATE SET cat=excluded.cat, created=excluded.created",
                            (field, value.strip().lower(), cat, _now()))
            return self.db.execute("SELECT id FROM rule WHERE field=? AND value=?", (field, value.strip().lower())).fetchone()[0]

    def delete_rule(self, rule_id: int) -> dict | None:
        r = self.q("SELECT field, value FROM rule WHERE id=?", (rule_id,))
        self.x("DELETE FROM rule WHERE id=?", (rule_id,))
        return {"field": r[0][0], "value": r[0][1]} if r else None

    def overrides(self) -> dict[tuple[str, str], str]:
        return {(r[0], r[1]): r[2] for r in self.q("SELECT box, pid, cat FROM override")}

    def set_override(self, box: str, pid: str, cat: str | None) -> None:
        if cat:
            self.x("INSERT OR REPLACE INTO override(box, pid, cat) VALUES(?,?,?)", (box, pid, cat))
        else:
            self.x("DELETE FROM override WHERE box=? AND pid=?", (box, pid))

    # ------------------------------------------------------------------ Fatto / Rimanda / Non è per me
    def todo_states(self) -> dict[str, tuple[str, float]]:
        return {r[0]: (r[1], r[2]) for r in self.q("SELECT key, state, until FROM todo")}

    def set_todo(self, key: str, state: str | None, until: float = 0) -> None:
        if state is None:
            self.x("DELETE FROM todo WHERE key=?", (key,))
        elif state in ("done", "snooze", "notmine"):
            self.x("INSERT OR REPLACE INTO todo(key, state, until, ts) VALUES(?,?,?,?)", (key, state, until, _now()))
        else:
            raise ValueError("Stato non valido.")

    # ------------------------------------------------------------------ commesse
    def projects(self, state: str | None = None) -> list[dict]:
        rows = self.q("SELECT id, kind, key, name, state, created FROM project" + (" WHERE state=?" if state else "")
                      + " ORDER BY name", (state,) if state else ())
        return [{"id": r[0], "kind": r[1], "key": r[2], "name": r[3], "state": r[4], "created": r[5]} for r in rows]

    def add_project(self, kind: str, key: str, name: str, state: str = "active") -> int:
        if kind not in ("code", "label", "manual"):
            raise ValueError("Tipo di commessa non valido.")
        with self.lock:
            self.db.execute("INSERT INTO project(kind, key, name, state, created) VALUES(?,?,?,?,?) "
                            "ON CONFLICT(kind, key) DO UPDATE SET state=excluded.state, name=excluded.name",
                            (kind, key, name.strip() or key, state, _now()))
            return self.db.execute("SELECT id FROM project WHERE kind=? AND key=?", (kind, key)).fetchone()[0]

    def rename_project(self, pid: int, name: str) -> None:
        self.x("UPDATE project SET name=? WHERE id=?", (name.strip()[:80], pid))

    def delete_project(self, pid: int) -> None:
        self.x("DELETE FROM project WHERE id=?", (pid,))

    def project_links(self, pid: int | None = None) -> list[tuple[int, str, str, str]]:
        if pid is None:
            return self.q("SELECT project, box, pid, how FROM project_msg")
        return self.q("SELECT project, box, pid, how FROM project_msg WHERE project=?", (pid,))

    def link(self, project: int, box: str, pid: str, how: str | None) -> None:
        if how is None:
            self.x("DELETE FROM project_msg WHERE project=? AND box=? AND pid=?", (project, box, pid))
        else:
            self.x("INSERT OR REPLACE INTO project_msg(project, box, pid, how) VALUES(?,?,?,?)", (project, box, pid, how))

    # ------------------------------------------------------------------ meta e backup
    def meta(self, k: str, default: str = "") -> str:
        r = self.q("SELECT v FROM meta WHERE k=?", (k,))
        return r[0][0] if r else default

    def set_meta(self, k: str, v: str) -> None:
        self.x("INSERT OR REPLACE INTO meta(k, v) VALUES(?,?)", (k, v))

    def backup(self, folder: Path) -> Path:
        """Copia coerente (API di backup di SQLite) in `folder`, una al giorno; restano le ultime 7."""
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / f"Epys-organizzazione-{date.today().isoformat()}.db"
        tmp = dest.with_suffix(".tmp")
        with self.lock:
            out = sqlite3.connect(tmp)
            try:
                self.db.backup(out)
            finally:
                out.close()
        tmp.replace(dest)
        old = sorted(folder.glob("Epys-organizzazione-*.db"))
        for f in old[:-BACKUPS_KEPT]:
            try:
                f.unlink()
            except OSError:
                pass
        self.set_meta("last_backup", json.dumps({"ts": _now(), "path": str(dest)}))
        return dest


# ======================================================================== analisi in background
class Analyzer:
    def __init__(self, store: MailStore, org: OrgStore, me: Callable[[], set[str]],
                 notify: Callable[[str, dict], None]):
        self.store, self.org, self.me, self.notify = store, org, me, notify
        self.wake = threading.Event()
        self.stop_ev = threading.Event()
        self.thread: threading.Thread | None = None
        self._known: set[str] | None = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self._loop, daemon=True, name="analyzer")
        self.thread.start()

    def stop(self) -> None:
        self.stop_ev.set()
        self.wake.set()

    def poke(self) -> None:
        self._known = None
        self.wake.set()

    def _loop(self) -> None:
        while not self.stop_ev.is_set():
            try:
                n = self.run_batch()
            except Exception:  # noqa: BLE001 - l'analisi non deve mai fermare Epys
                log.exception("analisi delle email")
                n = 0
            if n:
                self.notify("org_changed", {"analyzed": n})
                continue
            self.wake.wait(30)
            self.wake.clear()

    def known(self) -> set[str]:
        if self._known is None:
            # chi hai scritto tu, tranne gli indirizzi automatici (disiscrizioni, assistenza, abuse@...)
            self._known = {a for a in self.store.sent_to(self.me()) if not rules.is_service(a)}
        return self._known

    def analyze(self, m: dict, me: set[str], known: set[str], user_rules: list[dict],
                overrides: dict[tuple[str, str], str], box: str) -> dict:
        ics_texts = []
        if m["has_ics"]:
            got = self.store.raw(m["id"])
            if got:
                try:
                    ics_texts = mime.parse(got[0]).ics
                except Exception:  # noqa: BLE001
                    ics_texts = []
        m = dict(m, ics=bool(ics_texts))
        c = rules.categoria(m, me, known, user_rules)
        if (box, m["pid"]) in overrides:
            c = {"cat": overrides[(box, m["pid"])], "cert": "certa", "rule": "Tua correzione su questa email"}
        rif = datetime.fromtimestamp(m["date"]).date() if m["date"] else date.today()
        dates = []
        for t in ics_texts:
            ev = rules.evento_ics(t)
            if ev:
                dates.append({"day": ev["day"], "time": ev["time"], "kind": "invito",
                              "phrase": ev["title"] + (f" · {ev['place']}" if ev["place"] else "")})
                break
        if c["cat"] not in ("newsletter", "notifica"):
            dates += rules.date_nel_testo(rules.testo_nuovo(m["text"]), rif)
        asks = c["cat"] in ("richiesta", "inviata") and rules.asks_something(m["text"])
        return {"id": m["id"], "cat": c["cat"], "cert": c["cert"], "rule": c["rule"], "asks": asks,
                "ver": rules.VERSION, "dates": dates,
                "docs": rules.documenti(m["subject"], m["text"], m["att_names"]),
                "projects": rules.commesse(m["subject"], m["text"]) if c["cat"] not in ("newsletter", "notifica") else []}

    def run_batch(self, limit: int = 300) -> int:
        batch = self.store.to_analyze(rules.VERSION, limit)
        if not batch:
            return 0
        me, known = self.me(), self.known()
        user_rules, overrides = self.org.rules(), self.org.overrides()
        boxes = {a["id"]: a["address"] for a in self.store.accounts()}
        mine = set()                                   # conversazioni in cui hai scritto anche tu
        if me:
            q = ",".join("?" * len(me))
            mine = set(self.store.query(f"SELECT DISTINCT account, thread FROM message WHERE lower(from_addr) IN ({q})", list(me)))
        out = [self.analyze(dict(m, participated=(m["account"], m["thread"]) in mine), me, known, user_rules, overrides,
                            boxes.get(m["account"], "")) for m in batch]
        self.store.save_analysis(out)
        return len(out)

    def run_all(self) -> None:
        while self.run_batch():
            pass


# ======================================================================== viste
def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts).date().isoformat()


class Views:
    def __init__(self, store: MailStore, org: OrgStore, me: Callable[[], set[str]]):
        self.store, self.org, self.me = store, org, me

    # ------------------------------------------------------------------ chiavi stabili
    def _boxes(self) -> dict[int, str]:
        return {a["id"]: a["address"] for a in self.store.accounts()}

    @staticmethod
    def _hidden(key: str, states: dict, now: float) -> bool:
        st = states.get(key)
        if not st:
            return False
        return st[0] in ("done", "notmine") or (st[0] == "snooze" and st[1] > now)

    # ------------------------------------------------------------------ Oggi
    def today(self, now: float | None = None) -> dict:
        now = now or _now()
        me = self.me()
        boxes = self._boxes()
        states = self.org.todo_states()
        since = now - RECENT_DAYS * 86400
        # l'ultima email di ogni conversazione recente
        rows = self.store.query("""
            WITH last AS (SELECT m.id, m.account, m.thread, m.pid, m.subject, m.from_name, m.from_addr, m.to_json, m.date,
                                 row_number() OVER (PARTITION BY m.account, m.thread ORDER BY m.date DESC, m.id DESC) rn,
                                 count(*) OVER (PARTITION BY m.account, m.thread) n
                          FROM message m WHERE m.date >= ?)
            SELECT l.id, l.account, l.pid, l.subject, l.from_name, l.from_addr, l.to_json, l.date, l.n, an.cat, an.asks
            FROM last l LEFT JOIN analysis an ON an.id=l.id WHERE l.rn=1 ORDER BY l.date""", (since,))
        reply, wait = [], []
        for r in rows:
            mid, acc, pid, subj, fname, faddr, to_json, dt, n, cat, asks = r
            box = boxes.get(acc, "")
            if (faddr or "").lower() in me:
                if asks and now - dt >= WAIT_DAYS * 86400:
                    to = json.loads(to_json)
                    key = f"wait:{box}:{pid}"
                    if not self._hidden(key, states, now):
                        who = to[0] if to else ["", ""]
                        wait.append({"key": key, "id": mid, "subject": subj, "who": who[0] or who[1], "addr": who[1],
                                     "date": dt, "days": int((now - dt) // 86400), "n": n})
            elif cat == "richiesta":
                key = f"reply:{box}:{pid}"
                if not self._hidden(key, states, now):
                    reply.append({"key": key, "id": mid, "subject": subj, "who": fname or faddr, "addr": faddr,
                                  "date": dt, "days": int((now - dt) // 86400), "n": n})
        # date e inviti: da ieri a due mesi
        today_s = _day(now)
        lo, hi = _day(now - 86400), _day(now + 60 * 86400)
        drows = self.store.query("""
            SELECT d.message, m.account, m.pid, m.subject, m.from_name, m.from_addr, d.day, d.time, d.kind, d.phrase, m.thread
            FROM mdate d JOIN message m ON m.id=d.message LEFT JOIN analysis an ON an.id=m.id
            WHERE d.day BETWEEN ? AND ? AND d.kind IN ('scadenza', 'evento', 'invito') AND m.date >= ?
            ORDER BY d.day, d.time""", (lo, hi, now - 90 * 86400))
        dates, dseen = [], set()
        for mid, acc, pid, subj, fname, faddr, day, tm, kind, phrase, thread in drows:
            key = f"date:{boxes.get(acc, '')}:{pid}:{day}"
            if self._hidden(key, states, now) or (day < today_s and kind != "scadenza") or (acc, thread, day) in dseen:
                continue
            dseen.add((acc, thread, day))                      # la stessa data ripetuta nella conversazione: una volta
            dates.append({"key": key, "id": mid, "subject": subj, "who": fname or faddr, "addr": faddr, "day": day,
                          "time": tm, "kind": kind, "phrase": phrase, "late": day < today_s})
        # documenti arrivati di recente
        docrows = self.store.query("""
            SELECT d.message, m.account, m.pid, m.subject, m.from_name, m.from_addr, m.date, d.code, d.rev
            FROM mdoc d JOIN message m ON m.id=d.message WHERE m.date >= ? ORDER BY m.date DESC""",
                                   (now - DOC_DAYS * 86400,))
        docs, seen = [], set()
        for mid, acc, pid, subj, fname, faddr, dt, code, rev in docrows:
            if (faddr or "").lower() in me:
                continue
            key = f"doc:{boxes.get(acc, '')}:{pid}:{code}"
            if key in seen or self._hidden(key, states, now):
                continue
            seen.add(key)
            docs.append({"key": key, "id": mid, "subject": subj, "who": fname or faddr, "addr": faddr, "date": dt,
                         "code": code, "rev": rev})
        reply.sort(key=lambda x: x["date"])
        wait.sort(key=lambda x: x["date"])
        return {"reply": reply[:100], "wait": wait[:100], "dates": dates[:60], "docs": docs[:30],
                "progress": self.store.analysis_progress()}

    # ------------------------------------------------------------------ persone
    def _people_raw(self) -> dict[str, dict]:
        me = self.me()
        rows = self.store.query("""SELECT m.id, m.account, m.thread, m.subject, m.from_name, m.from_addr, m.to_json,
                                          m.cc_json, m.date, an.cat FROM message m LEFT JOIN analysis an ON an.id=m.id""")
        ppl: dict[str, dict] = {}

        def card(addr, name):
            a = (addr or "").lower()
            p = ppl.setdefault(a, {"addr": a, "names": defaultdict(int), "received": 0, "sent": 0, "human": 0,
                                   "last": 0.0, "last_subject": "", "threads": set(), "ids": []})
            if name and "@" not in name:
                p["names"][name.strip("\"' ")] += 1
            return p

        for mid, acc, thread, subj, fname, faddr, to_json, cc_json, dt, cat in rows:
            fa = (faddr or "").lower()
            if fa in me:
                for n, a in json.loads(to_json) + json.loads(cc_json):
                    if a and a.lower() not in me:
                        p = card(a, n)
                        p["sent"] += 1
                        p["threads"].add((acc, thread))
                        p["ids"].append(mid)
                        if dt > p["last"]:
                            p["last"], p["last_subject"] = dt, subj
                continue
            if not fa:
                continue
            p = card(fa, fname)
            p["received"] += 1
            p["threads"].add((acc, thread))
            p["ids"].append(mid)
            if cat in ("richiesta", "conversazione", "invito", "informativa", None):
                p["human"] += 1
            if dt > p["last"]:
                p["last"], p["last_subject"] = dt, subj
        return {a: p for a, p in ppl.items()
                if not rules.is_service(a) and (p["sent"] or p["human"])}

    @staticmethod
    def _name(p: dict) -> str:
        if not p["names"]:
            return p["addr"]
        return max(p["names"].items(), key=lambda kv: (kv[1], len(kv[0])))[0]

    @staticmethod
    def _company(addr: str) -> str:
        dom = addr.split("@")[-1]
        if dom in rules.PRIVATI:
            return ""
        parts = dom.split(".")
        return (parts[-2] if len(parts) >= 2 else dom).capitalize()

    def people(self, q: str = "") -> list[dict]:
        out = []
        ql = q.strip().lower()
        for a, p in self._people_raw().items():
            name = self._name(p)
            if ql and ql not in a and ql not in name.lower():
                continue
            out.append({"addr": a, "name": name, "company": self._company(a), "received": p["received"],
                        "sent": p["sent"], "threads": len(p["threads"]), "last": p["last"],
                        "last_subject": p["last_subject"]})
        out.sort(key=lambda x: (-(x["received"] + x["sent"] * 2), -x["last"]))
        return out

    def person(self, addr: str) -> dict | None:
        addr = addr.lower()
        p = self._people_raw().get(addr)
        if not p:
            return None
        ids = sorted(set(p["ids"]))
        q = ",".join("?" * len(ids))
        convs = self.store.query(f"""
            SELECT m.id, m.subject, m.date, m.account, m.thread FROM message m WHERE m.id IN ({q}) ORDER BY m.date DESC""", ids)
        seen, threads = set(), []
        for mid, subj, dt, acc, th in convs:
            if (acc, th) in seen:
                continue
            seen.add((acc, th))
            threads.append({"id": mid, "subject": subj, "date": dt})
        phones: list[str] = []
        for (text,) in self.store.query(f"""SELECT b.text FROM message m JOIN body b ON b.id=m.id
                                            WHERE m.id IN ({q}) AND lower(m.from_addr)=? ORDER BY m.date DESC LIMIT 5""",
                                        ids + [addr]):
            for t in rules.telefoni(text or ""):
                if t not in phones:
                    phones.append(t)
        docs = self._docs_for(ids)
        today = self.today()
        return {"addr": addr, "name": self._name(p), "company": self._company(addr), "received": p["received"],
                "sent": p["sent"], "last": p["last"], "phones": phones[:3], "threads": threads[:30],
                "docs": docs, "they_wait": [x for x in today["reply"] if x["addr"].lower() == addr],
                "you_wait": [x for x in today["wait"] if x["addr"].lower() == addr],
                "projects": [pr for pr in self.projects()["active"] if set(pr["ids"]) & set(ids)][:10]}

    # ------------------------------------------------------------------ documenti
    def _docs_for(self, ids: list[int]) -> list[dict]:
        if not ids:
            return []
        q = ",".join("?" * len(ids))
        rows = self.store.query(f"""SELECT d.code, d.rev, max(m.date), count(*) FROM mdoc d JOIN message m ON m.id=d.message
                                    WHERE d.message IN ({q}) GROUP BY d.code, d.rev ORDER BY max(m.date) DESC""", ids)
        return [{"code": r[0], "rev": r[1], "last": r[2], "n": r[3]} for r in rows]

    def docs(self, q: str = "") -> list[dict]:
        ql = "%" + q.strip().upper().replace(" ", "-") + "%"
        rows = self.store.query("""SELECT d.code, count(DISTINCT d.message), max(m.date),
                                          group_concat(DISTINCT d.rev) FROM mdoc d JOIN message m ON m.id=d.message
                                   WHERE d.code LIKE ? GROUP BY d.code ORDER BY max(m.date) DESC LIMIT 500""", (ql,))
        return [{"code": r[0], "n": r[1], "last": r[2], "revs": sorted(x for x in (r[3] or "").split(",") if x)}
                for r in rows]

    def doc(self, code: str) -> dict:
        rows = self.store.query("""SELECT m.id, m.subject, m.from_name, m.from_addr, m.date, d.rev,
                                          (SELECT group_concat(a.id || char(1) || a.name, char(2)) FROM att a WHERE a.message=m.id)
                                   FROM mdoc d JOIN message m ON m.id=d.message WHERE d.code=? ORDER BY m.date DESC""",
                                (code.upper(),))
        out = []
        for mid, subj, fname, faddr, dt, rev, atts in rows:
            files = []
            for part in (atts or "").split("\x02"):
                if "\x01" in part:
                    aid, name = part.split("\x01", 1)
                    if code.split("-")[0].lower() in name.lower() or code.lower().replace("-", "") in name.lower().replace("-", "").replace("_", ""):
                        files.append({"id": int(aid), "name": name})
            out.append({"id": mid, "subject": subj, "who": fname or faddr, "addr": faddr, "date": dt, "rev": rev,
                        "files": files})
        return {"code": code.upper(), "items": out}

    # ------------------------------------------------------------------ commesse
    def _project_ids(self, pr: dict, links: list[tuple], boxes_rev: dict[str, int]) -> list[int]:
        if pr["kind"] == "code":
            ids = {r[0] for r in self.store.query("SELECT message FROM mproj WHERE code=?", (pr["key"],))}
        elif pr["kind"] == "label":                       # chiave «casella|etichetta»: gli id Gmail sono per casella
            box, _, fid = pr["key"].partition("|")
            ids = {r[0] for r in self.store.query("""SELECT mf.message FROM msgfolder mf JOIN message m ON m.id=mf.message
                                                      JOIN account a ON a.id=m.account WHERE mf.folder=? AND a.address=?""",
                                                  (fid, box))}
        else:
            ids = set()
        for _, box, pid, how in links:
            mid = self.store.by_ref(box, pid)
            if mid is None:
                continue
            if how == "manual":
                ids.add(mid)
            elif how == "excluded":
                ids.discard(mid)
        return sorted(ids)

    def projects(self) -> dict:
        links = defaultdict(list)
        for row in self.org.project_links():
            links[row[0]].append(row)
        active = []
        for pr in self.org.projects("active"):
            ids = self._project_ids(pr, links[pr["id"]], {})
            last = self.store.query(f"SELECT max(date) FROM message WHERE id IN ({','.join('?' * len(ids))})", ids)[0][0] \
                if ids else None
            active.append({**pr, "ids": ids, "n": len(ids), "last": last or pr["created"]})
        active.sort(key=lambda x: -x["last"])
        taken = {(p["kind"], p["key"]) for p in self.org.projects()}
        proposals = []
        for code, threads, n, last in self.store.query("""
                SELECT p.code, count(DISTINCT m.account || ':' || m.thread), count(*), max(m.date)
                FROM mproj p JOIN message m ON m.id=p.message GROUP BY p.code HAVING count(DISTINCT m.account || ':' || m.thread) >= 2
                ORDER BY max(m.date) DESC LIMIT 30"""):
            if ("code", code) not in taken:
                proposals.append({"kind": "code", "key": code, "name": code, "threads": threads, "n": n, "last": last})
        for box, fid, name, n, last in self.store.query("""
                SELECT a.address, f.fid, f.name, count(DISTINCT mf.message), max(m.date) FROM folder f
                JOIN account a ON a.id=f.account
                JOIN msgfolder mf ON mf.folder=f.fid JOIN message m ON m.id=mf.message AND m.account=f.account
                WHERE f.kind='user' GROUP BY f.account, f.fid HAVING count(DISTINCT mf.message) >= 2
                ORDER BY max(m.date) DESC LIMIT 30"""):
            key = f"{box}|{fid}"
            if ("label", key) not in taken:
                proposals.append({"kind": "label", "key": key, "name": name, "threads": None, "n": n, "last": last})
        return {"active": active, "proposals": proposals}

    def project(self, project_id: int) -> dict | None:
        pr = next((p for p in self.org.projects() if p["id"] == project_id), None)
        if not pr:
            return None
        ids = self._project_ids(pr, self.org.project_links(project_id), {})
        q = ",".join("?" * len(ids)) or "NULL"
        rows = self.store.query(f"""SELECT m.id, m.subject, m.date, m.account, m.thread, m.from_name, m.from_addr
                                    FROM message m WHERE m.id IN ({q}) ORDER BY m.date DESC""", ids)
        seen, threads, people = set(), [], {}
        me = self.me()
        for mid, subj, dt, acc, th, fname, faddr in rows:
            if (faddr or "").lower() not in me and faddr:
                people.setdefault(faddr.lower(), fname or faddr)
            if (acc, th) in seen:
                continue
            seen.add((acc, th))
            threads.append({"id": mid, "subject": subj, "date": dt, "who": fname or faddr, "addr": faddr})
        dates = self.store.query(f"""SELECT d.message, d.day, d.time, d.kind, d.phrase FROM mdate d
                                     WHERE d.message IN ({q}) AND d.day >= ? ORDER BY d.day""", ids + [_day(_now())])
        return {**pr, "n": len(ids), "threads": threads[:50],
                "people": [{"addr": a, "name": n} for a, n in list(people.items())[:20]],
                "docs": self._docs_for(ids),
                "dates": [{"id": d[0], "day": d[1], "time": d[2], "kind": d[3], "phrase": d[4]} for d in dates]}

    def projects_of(self, message_id: int) -> list[int]:
        out = []
        for pr in self.projects()["active"]:
            if message_id in pr["ids"]:
                out.append(pr["id"])
        return out


# ======================================================================== backup
class Backups:
    """Backup giornaliero di organizzazione.db nella cartella scelta (Impostazioni)."""

    def __init__(self, org: OrgStore, folder: Callable[[], str], notify: Callable[[str, dict], None]):
        self.org, self.folder, self.notify = org, folder, notify
        self.stop_ev = threading.Event()

    def due(self) -> bool:
        if not self.folder():
            return False
        try:
            last = json.loads(self.org.meta("last_backup", "{}")).get("ts", 0)
        except ValueError:
            last = 0
        return _now() - last > 20 * 3600

    def run(self) -> dict:
        f = self.folder()
        if not f:
            raise ValueError("Scegli prima una cartella per i backup.")
        dest = self.org.backup(Path(f))
        return {"path": str(dest), "ts": _now()}

    def start(self) -> None:
        def loop():
            if self.stop_ev.wait(60):
                return
            while not self.stop_ev.is_set():
                if self.due():
                    try:
                        self.run()
                    except Exception as e:  # noqa: BLE001 - disco staccato, cartella sparita
                        log.warning("backup di organizzazione.db non riuscito: %s", e)
                        self.notify("backup_failed", {"detail": str(e)})
                self.stop_ev.wait(3600)
        threading.Thread(target=loop, daemon=True, name="backup").start()
