import threading

from epys import mime
from epys.store import MailStore
from tests.samples import msg


def _st(tmp_path):
    s = MailStore(tmp_path / "posta.db")
    a = s.add_account("imap", "ale@gmail.com", "Ale", "#e07a4a", {"host": "imap.gmail.com"})
    return s, a


def _put(s, a, pid, **kw):
    raw = msg(**kw)
    return s.upsert(a, pid, mime.parse(raw), raw, kw.pop("folders", ["INBOX"]) if "folders" in kw else ["INBOX"], True)


def test_upsert_twice_one_row(tmp_path):
    s, a = _st(tmp_path)
    i1 = _put(s, a, "p1", oggetto="Uno")
    i2 = _put(s, a, "p1", oggetto="Uno")
    assert i1 == i2 and len(s.list(a, None)) == 1 and s.pids(a) == {"p1"}


def test_remove_cleans_fts_and_attachments(tmp_path):
    s, a = _st(tmp_path)
    i = _put(s, a, "p1", oggetto="Preventivo telaio", allegati=[("WPS-114.pdf", b"%PDF")])
    assert s.get(i)["attachments"][0]["name"] == "WPS-114.pdf"
    s.remove(a, "p1")
    assert s.search("telaio") == [] and s.get(i) is None
    assert s.db.execute("SELECT count(*) FROM att").fetchone()[0] == 0


def test_list_newest_first_paginates(tmp_path):
    s, a = _st(tmp_path)
    for n in range(5):
        _put(s, a, f"p{n}", oggetto=f"m{n}", quando=n)
    rows = s.list(a, None, limit=3)
    assert [r["subject"] for r in rows] == ["m4", "m3", "m2"]
    more = s.list(a, None, limit=3, before=(rows[-1]["date"], rows[-1]["id"]))
    assert [r["subject"] for r in more] == ["m1", "m0"]


def test_folder_filter_and_unread(tmp_path):
    s, a = _st(tmp_path)
    raw = msg(oggetto="inviata")
    s.upsert(a, "s1", mime.parse(raw), raw, ["SENT"], False)
    _put(s, a, "i1", oggetto="arrivata")
    assert [r["subject"] for r in s.list(a, "SENT")] == ["inviata"]
    assert s.accounts()[0]["unread"] == 1
    s.set_folders(a, "i1", ["INBOX"], unread=False)
    assert s.accounts()[0]["unread"] == 0


def test_search_accents_and_prefix(tmp_path):
    s, a = _st(tmp_path)
    _put(s, a, "p1", oggetto="Preventivo", testo="perché serve entro venerdì")
    assert len(s.search("preventiv")) == 1
    assert len(s.search("perche")) == 1
    assert len(s.search("marco")) == 1          # mittente


def test_search_quotes_user_input(tmp_path):
    s, a = _st(tmp_path)
    _put(s, a, "p1", oggetto="WPS-114 rev. B")
    for q in ('WPS-114', '"', 'a OR', 'NEAR(', '*', '  '):
        s.search(q)
    assert len(s.search("WPS-114")) == 1


def test_remove_account_removes_everything(tmp_path):
    s, a = _st(tmp_path)
    _put(s, a, "p1")
    s.remove_account(a)
    assert s.accounts() == [] and s.search("Ciao") == []


def test_two_threads_write_safely(tmp_path):
    s, a = _st(tmp_path)
    b = s.add_account("imap", "b@x.it", "B", "#3fb07d", {})

    def work(acc, pre):
        for n in range(40):
            _put(s, acc, f"{pre}{n}", oggetto=f"{pre}{n}", quando=n)
    ts = [threading.Thread(target=work, args=(a, "a")), threading.Thread(target=work, args=(b, "b"))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(s.list(None, None, limit=500)) == 80


def _putc(s, a, pid, thread, folders=("INBOX",), unread=True, **kw):
    raw = msg(**kw)
    return s.upsert(a, pid, mime.parse(raw), raw, list(folders), unread, thread)


def test_conversations_group_like_gmail(tmp_path):
    s, a = _st(tmp_path)
    _putc(s, a, "s1", "g:sec", oggetto="Avviso di sicurezza", quando=1, unread=False, da="Google <no-reply@accounts.google.com>")
    _putc(s, a, "s2", "g:sec", oggetto="Avviso di sicurezza", quando=5, unread=True, da="Google <no-reply@accounts.google.com>")
    _putc(s, a, "x1", "g:x", oggetto="Preventivo", quando=3, unread=False)
    _putc(s, a, "x2", "g:x", oggetto="Re: Preventivo", quando=7, folders=("SENT",), unread=False, da="Ale <ale@gmail.com>")
    rows = s.conversations(None, "INBOX")
    assert [(r["subject"], r["n"], r["unread"]) for r in rows] == [("Preventivo", 2, False), ("Avviso di sicurezza", 2, True)]
    assert rows[0]["date"] > rows[1]["date"]          # ordine per l'ultima email, anche la tua risposta in Inviata
    sent = s.conversations(None, "SENT")
    assert [(r["subject"], r["n"]) for r in sent] == [("Re: Preventivo", 2)]
    conv = s.conversation(rows[1]["id"])
    assert len(conv) == 2 and conv[0]["date"] < conv[1]["date"] and not conv[0]["unread"] and conv[1]["unread"]


def test_conversations_paginate(tmp_path):
    s, a = _st(tmp_path)
    for n in range(7):
        _putc(s, a, f"p{n}", f"g:{n}", oggetto=f"m{n}", quando=n)
    first = s.conversations(a, None, limit=3)
    nxt = s.conversations(a, None, limit=3, before=(first[-1]["date"], first[-1]["id"]))
    assert [r["subject"] for r in first + nxt] == ["m6", "m5", "m4", "m3", "m2", "m1"]


def test_set_thread_and_v1_migration_resets_gmail_cursor(tmp_path):
    s, a = _st(tmp_path)
    g = s.add_account("gmail_api", "x@gmail.com", "x", "#fff", {})
    s.set_cursor(a, "c1")
    s.set_cursor(g, "c2")
    _putc(s, g, "p1", None, oggetto="uno")
    s.set_thread(g, "p1", "g:abc")
    assert s.db.execute("SELECT thread FROM message").fetchone()[0] == "g:abc"
    s.db.execute("PRAGMA user_version=1")
    s.close()
    s2 = MailStore(tmp_path / "posta.db")
    assert s2.get_cursor(a) == "c1" and s2.get_cursor(g) is None
    s2.close()
    s3 = MailStore(tmp_path / "posta.db")              # solo una volta
    s3.set_cursor(g, "c3")
    s3.close()
    assert MailStore(tmp_path / "posta.db").get_cursor(g) == "c3"
