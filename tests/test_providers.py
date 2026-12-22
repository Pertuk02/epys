import pytest

from epys.providers.base import AuthRevoked, Offline
from epys.providers.gmail import GmailProvider
from epys.providers.imap import ImapProvider
from tests import fake_gmail
from tests.fake_imap import Box
from tests.samples import msg


@pytest.fixture
def gmail(monkeypatch):
    srv = fake_gmail.serve()
    monkeypatch.setenv("EPYS_GMAIL_API", f"http://127.0.0.1:{srv.server_address[1]}")
    yield fake_gmail
    srv.shutdown()


def token_ok(force=False):
    return "good"


def test_gmail_initial_and_incremental(gmail):
    for i in range(5):
        gmail.add(f"m{i}", msg(oggetto=f"s{i}", quando=i))
    p = GmailProvider(token_ok, limit=3)
    d = p.initial()
    assert d.full and len(d.added) == 3 and d.added[0][2] == ["INBOX"] and d.added[0][3] is True
    folders = [f["id"] for f in p.folders()]
    assert folders[:2] == ["INBOX", "SENT"] and "Label_1" in folders and "CATEGORY_SOCIAL" not in folders
    gmail.add("m9", msg(oggetto="nuova"))
    gmail.delete("m4")
    gmail.relabel("m3", ["INBOX"])
    d2 = p.changes(d.cursor)
    assert [a[0] for a in d2.added] == ["m9"] and "m4" in d2.removed and d2.changed["m3"] == (["INBOX"], False)
    assert not d2.full and int(d2.cursor) > int(d.cursor)


def test_gmail_trash_counts_as_removed(gmail):
    gmail.add("m1", msg())
    p = GmailProvider(token_ok)
    d = p.initial()
    gmail.relabel("m1", ["TRASH"])
    assert "m1" in p.changes(d.cursor).removed


def test_gmail_history_expired_triggers_full(gmail):
    gmail.add("m1", msg())
    p = GmailProvider(token_ok)
    d = p.initial()
    gmail.S["min_hist"] = 10 ** 9
    d2 = p.changes(d.cursor)
    assert d2.full and [a[0] for a in d2.added] == ["m1"]


def test_gmail_401_refresh_then_revoked(gmail):
    gmail.add("m1", msg())
    calls = []

    def tok(force=False):
        calls.append(force)
        return "good" if force else "stale"
    assert len(GmailProvider(tok).initial().added) == 1 and True in calls

    def bad(force=False):
        return "nope"
    with pytest.raises(AuthRevoked):
        GmailProvider(bad).initial()


def test_gmail_offline(monkeypatch):
    monkeypatch.setenv("EPYS_GMAIL_API", "http://127.0.0.1:9")
    with pytest.raises(Offline):
        GmailProvider(token_ok).initial()


def imap(box, **kw):
    return ImapProvider("imap.esempio.it", 993, "ale", lambda: box.password, connect=box.client, **kw)


def test_imap_initial_new_and_deleted(monkeypatch):
    b = Box()
    for i in range(4):
        b.add("INBOX", msg(oggetto=f"i{i}"), seen=i % 2 == 0)
    b.add("Sent", msg(oggetto="inviata"), seen=True)
    p = imap(b)
    d = p.initial()
    assert d.full and len(d.added) == 5
    assert {a[2][0] for a in d.added} == {"INBOX", "SENT"}
    assert [f["id"] for f in p.folders()] == ["INBOX", "SENT"]
    u = b.add("INBOX", msg(oggetto="nuova"))
    d2 = p.changes(d.cursor)
    assert [a[0] for a in d2.added] == [f"INBOX:7:{u}"] and not d2.full
    del b.folders["INBOX"]["msgs"][1]
    monkeypatch.setattr("epys.providers.imap.FULL_CHECK", -1)
    d3 = p.changes(d2.cursor)
    assert d3.full and "INBOX:7:1" not in d3.changed and "INBOX:7:2" in d3.changed
    assert d3.changed["INBOX:7:2"] == (["INBOX"], True)


def test_imap_no_new_mail_returns_nothing():
    b = Box()
    b.add("INBOX", msg())
    p = imap(b)
    d = p.initial()
    assert p.changes(d.cursor).added == []


def test_imap_uidvalidity_change_full():
    b = Box()
    b.add("INBOX", msg())
    p = imap(b)
    d = p.initial()
    b.folders["INBOX"]["uidv"] = 99
    d2 = p.changes(d.cursor)
    assert d2.full and d2.added[0][0].startswith("INBOX:99:")


def test_imap_never_selects_writable():
    b = Box()
    b.add("INBOX", msg())
    p = imap(b)
    p.changes(p.initial().cursor)
    p.fetch_raw("INBOX:7:1")
    assert b.writable_selects == 0


def test_imap_login_failure_is_auth_revoked():
    b = Box()
    p = ImapProvider("h", 993, "ale", lambda: "sbagliata", connect=b.client)
    with pytest.raises(AuthRevoked):
        p.initial()


def test_imap_network_down_is_offline():
    b = Box()
    b.down = True
    with pytest.raises(Offline):
        imap(b).initial()


def test_gmail_imap_labels_and_msgid():
    b = Box(gmail=True)
    b.add("[Gmail]/Tutti i messaggi", msg(oggetto="a"), labels=("\\Inbox", '"Commesse/C-018"'))
    b.add("[Gmail]/Tutti i messaggi", msg(oggetto="b"), seen=True, labels=("\\Sent",))
    p = ImapProvider("imap.gmail.com", 993, "ale@gmail.com", lambda: "abcd abcd abcd abcd", connect=b.client)
    d = p.initial()
    got = {a[0]: (a[2], a[3]) for a in d.added}
    assert got["9001"] == (["INBOX", "Commesse/C-018"], True) and got["9002"] == (["SENT"], False)
    assert p.fetch_raw("9002").startswith(b"From")
