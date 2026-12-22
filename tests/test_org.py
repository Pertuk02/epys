import time
from datetime import date, datetime, timedelta

import pytest

from epys import mime, rules
from epys.organizer import Analyzer, OrgStore, Views
from epys.store import MailStore
from tests.samples import msg

ME = "ale@gmail.com"


@pytest.fixture
def env(tmp_path):
    s = MailStore(tmp_path / "posta.db")
    o = OrgStore(tmp_path / "organizzazione.db")
    a = s.add_account("gmail_api", ME, "Ale", "#fff", {})
    me = lambda: {ME}
    an = Analyzer(s, o, me, lambda *x: None)
    v = Views(s, o, me)
    yield s, o, a, an, v
    s.close()
    o.close()


def put(s, acc, pid, thread=None, folders=("INBOX",), days_ago=0.0, **kw):
    raw = msg(**kw)
    p = mime.parse(raw)
    mid = s.upsert(acc, pid, p, raw, list(folders), True, thread)
    ts = time.time() - days_ago * 86400
    s.db.execute("UPDATE message SET date=? WHERE id=?", (ts, mid))
    return mid


def cat_of(s, mid):
    return s.cats_for([mid])[mid][0]


# ---------------------------------------------------------------------- regole pure
def test_categoria_basics():
    base = {"subject": "Preventivo", "text": "Ciao", "headers": {}, "to": [["", ME]], "cc": [], "thread": "x", "msgid": "x"}
    me, known = {ME}, {"marco@rossimecc.it"}
    assert rules.categoria({**base, "from_addr": ME}, me, known)["cat"] == "inviata"
    assert rules.categoria({**base, "from_addr": "news@shop.it", "headers": {"list-unsubscribe": "<x>"}}, me, known)["cat"] == "newsletter"
    assert rules.categoria({**base, "from_addr": "no-reply@accounts.google.com"}, me, known)["cat"] == "notifica"
    r = rules.categoria({**base, "from_addr": "marco@rossimecc.it", "text": "Mi mandi la WPS-114 entro venerdì?"}, me, known)
    assert r["cat"] == "richiesta" and r["cert"] == "probabile"
    assert rules.categoria({**base, "from_addr": "x@promo.it", "folders": ["CATEGORY_PROMOTIONS"]}, me, set())["cat"] == "newsletter"
    rule = [{"field": "domain", "value": "rossimecc.it", "cat": "notifica"}]
    got = rules.categoria({**base, "from_addr": "marco@rossimecc.it"}, me, known, rule)
    assert got["cat"] == "notifica" and "Tua regola" in got["rule"]


def test_text_helpers():
    t = "Ciao, mi mandi il DDT?\n\nIl giorno 3 dic 2026 Marco ha scritto:\n> vecchio testo 12/12"
    assert rules.testo_nuovo(t) == "Ciao, mi mandi il DDT?"
    assert rules.telefoni("ok\n\nCordiali saluti\nMarco Bianchi\nTel. 071 2204567\ncell 333 123 4567") == ["071 2204567", "333 123 4567"]
    d = rules.date_nel_testo("La riunione è il 15/01 alle 9:30, consegna entro il 20 gennaio", date(2026, 12, 22))
    assert [(x["day"], x["kind"], x["time"]) for x in d] == [("2027-01-15", "evento", "09:30"), ("2027-01-20", "scadenza", None)]
    assert rules.evento_ics("BEGIN:VEVENT\nSUMMARY:Audit saldatura\nDTSTART:20270112T090000\nLOCATION:Officina 2\nEND:VEVENT") == \
        {"title": "Audit saldatura", "day": "2027-01-12", "time": "09:00", "place": "Officina 2"}


# ---------------------------------------------------------------------- analisi e Oggi
def test_analyzer_and_today(env):
    s, o, a, an, v = env
    sent = put(s, a, "s1", "g:t1", folders=("SENT",), days_ago=5, da=f"Ale <{ME}>", a="Marco <marco@rossimecc.it>",
               oggetto="WPS saldature", testo="Mi mandi la WPS-114 aggiornata?")
    req = put(s, a, "r1", "g:t2", days_ago=1, oggetto="C-018 telaio", testo="Potresti controllare il disegno entro venerdì?",
              da="Marco Bianchi <marco@rossimecc.it>")
    news = put(s, a, "n1", "g:t3", oggetto="Offerte", extra={"List-Unsubscribe": "<mailto:x@y>"}, da="Shop <news@shop.it>")
    put(s, a, "d1", "g:t4", days_ago=2, oggetto="Re: C-018 revisione", allegati=[("WPS-114 rev B.pdf", b"%PDF")],
        da="Luca <luca@rossimecc.it>", testo="Ecco la WPS-114 rev. B, riunione il 15/01 alle 10")
    an.run_all()
    assert cat_of(s, sent) == "inviata" and cat_of(s, req) == "richiesta" and cat_of(s, news) == "newsletter"
    t = v.today()
    assert [x["subject"] for x in t["reply"]] == ["C-018 telaio"]
    assert [x["subject"] for x in t["wait"]] == ["WPS saldature"] and t["wait"][0]["days"] == 5
    assert any(d["kind"] == "scadenza" for d in t["dates"]) and any(d["time"] == "10:00" for d in t["dates"])
    assert [d["code"] for d in t["docs"]] == ["WPS-114"]
    # Fatto e Rimanda nascondono; il Rimanda ricompare dopo
    o.set_todo(t["reply"][0]["key"], "done")
    o.set_todo(t["wait"][0]["key"], "snooze", time.time() + 3600)
    t2 = v.today()
    assert t2["reply"] == [] and t2["wait"] == []
    assert v.today(now=time.time() + 7200)["wait"] != []
    # filtri dell'elenco
    rows = s.conversations(a, None, cats=rules.PERSONE)
    assert {r["subject"] for r in rows} == {"C-018 telaio", "Re: C-018 revisione"}
    assert [r["subject"] for r in s.conversations(a, None, cats={"newsletter"})] == ["Offerte"]


def test_people_projects_docs(env):
    s, o, a, an, v = env
    put(s, a, "1", "g:a", days_ago=3, oggetto="C-018 telaio", da="Marco Bianchi <marco@rossimecc.it>",
        testo="Ciao, serve il disegno.\n\nCordiali saluti\nMarco Bianchi\nTel 071 2204567")
    put(s, a, "2", "g:b", days_ago=2, oggetto="Re: commessa C-018", da="Luca <luca@rossimecc.it>", testo="ok")
    put(s, a, "3", "g:c", days_ago=1, oggetto="Codice di verifica", da="no-reply@accounts.google.com", testo="123456")
    put(s, a, "4", "g:d", folders=("SENT",), da=f"Ale <{ME}>", a="Marco Bianchi <marco@rossimecc.it>", oggetto="Re: C-018 telaio",
        testo="Ecco WI 032")
    an.run_all()
    ppl = v.people()
    assert [p["addr"] for p in ppl][:2] == ["marco@rossimecc.it", "luca@rossimecc.it"]
    assert all("google" not in p["addr"] for p in ppl)
    card = v.person("marco@rossimecc.it")
    assert card["name"] == "Marco Bianchi" and card["company"] == "Rossimecc" and card["phones"] == ["071 2204567"]
    assert card["sent"] == 1 and card["received"] == 1
    pr = v.projects()
    assert [p["key"] for p in pr["proposals"]] == ["C-018"] and pr["active"] == []
    pid = o.add_project("code", "C-018", "Telaio Rossi")
    got = v.projects()
    assert got["proposals"] == [] and got["active"][0]["n"] == 3
    other = put(s, a, "5", "g:e", oggetto="Trasporto", da="x@trasporti.it")
    o.link(pid, ME, "5", "manual")
    o.link(pid, ME, "2", "excluded")
    card = v.project(pid)
    assert {t["subject"] for t in card["threads"]} == {"C-018 telaio", "Re: C-018 telaio", "Trasporto"}
    assert other in v._project_ids(o.projects()[0], o.project_links(pid), {}) and card["n"] == 3
    assert "luca@rossimecc.it" not in [p["addr"] for p in card["people"]]
    docs = v.docs("wi")
    assert [d["code"] for d in docs] == ["WI-032"]
    assert v.doc("WI-032")["items"][0]["subject"] == "Re: C-018 telaio"


def test_user_rule_and_override_survive_reanalysis(env):
    s, o, a, an, v = env
    m1 = put(s, a, "1", "g:a", da="Bot <robot@fornitore.it>", oggetto="Stato ordine", testo="info")
    m2 = put(s, a, "2", "g:b", da="Anna <anna@fornitore.it>", oggetto="Domanda", testo="Puoi chiamarmi?")
    an.run_all()
    o.add_rule("domain", "fornitore.it", "notifica")
    o.set_override(ME, "2", "richiesta")
    s.invalidate_analysis()
    an.run_all()
    assert cat_of(s, m1) == "notifica" and cat_of(s, m2) == "richiesta"


def test_backup_keeps_seven(env, tmp_path):
    s, o, a, an, v = env
    o.add_rule("sender", "x@y.it", "notifica")
    folder = tmp_path / "bk"
    folder.mkdir()
    for i in range(9):
        (folder / f"Epys-organizzazione-2026-01-0{i + 1}.db").write_bytes(b"x")
    dest = o.backup(folder)
    assert dest.exists() and len(list(folder.glob("Epys-organizzazione-*.db"))) == 7
    import sqlite3
    assert sqlite3.connect(dest).execute("SELECT value FROM rule").fetchone()[0] == "x@y.it"
