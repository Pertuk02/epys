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


def test_gmail_rate_limit_403_retries(gmail):
    from epys.providers.gmail import Pacer
    gmail.add("m1", msg())
    gmail.S["rate_left"] = 3
    p = GmailProvider(token_ok)
    c = Clock()
    p.pacer = Pacer(clock=c, sleep=c.sleep)
    assert len(p.initial().added) == 1
    assert c.t >= 5 + 10 + 20                    # ha davvero aspettato, con pause crescenti


def test_gmail_other_403_reports_message(gmail, caplog):
    gmail.S["forbid"] = "Gmail API has not been used in project 123 before or it is disabled."
    with pytest.raises(Exception) as e:
        GmailProvider(token_ok).initial()
    assert "has not been used" in str(e.value)
    assert any("has not been used" in r.getMessage() for r in caplog.records)


def test_gmail_progress_and_partial_blocks(gmail):
    for i in range(5):
        gmail.add(f"m{i}", msg(oggetto=f"o{i}"))
    p = GmailProvider(token_ok)
    p.PARTIAL = 2
    ticks, blocks = [], []
    p.progress = lambda d, t: ticks.append((d, t))
    p.partial = lambda items: blocks.append([x[0] for x in items])
    d = p.initial()
    assert ticks[-1] == (5, 5) and [t for _, t in ticks] == [5] * 5
    assert [len(b) for b in blocks] == [2, 2] and len(d.added) == 5


def test_imap_progress_counts_all_folders():
    b = Box()
    for i in range(3):
        b.add("INBOX", msg(oggetto=f"i{i}"))
    b.add("Sent", msg(oggetto="inviata"), seen=True)
    p = imap(b)
    ticks = []
    p.progress = lambda d, t: ticks.append((d, t))
    p.initial()
    assert ticks == [(1, 4), (2, 4), (3, 4), (4, 4)]


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_pacer_keeps_under_google_limit():
    from epys.providers.gmail import Pacer
    c = Clock()
    p = Pacer(clock=c, sleep=c.sleep)
    for _ in range(1000):                       # 1000 messages.get da 5 unità
        p.take(5)
    assert (5000 - 100) / c.t <= 70.5           # oltre lo scatto iniziale, mai sopra 70 unità al secondo (Google: 100)
    assert c.t < 75                             # e senza rallentare inutilmente


def test_pacer_shared_pause_grows_and_resets():
    from epys.providers.gmail import Pacer
    c = Clock()
    p = Pacer(clock=c, sleep=c.sleep)
    first = p.limited()
    assert 5 <= first < 6 and 5 <= p.limited() < 6        # due thread rifiutati insieme: una sola pausa
    c.t += 6
    assert 10 <= p.limited() < 11                          # rifiuto dopo la pausa: raddoppia
    c.t += 11
    p.ok()
    assert 5 <= p.limited() < 6                            # dopo una risposta buona si riparte da 5 s
    t0 = c.t
    p.take(5)
    assert c.t >= t0 + 5                                   # nessuno parte durante la pausa


def test_gmail_cancel_stops_download_quickly(gmail):
    import threading
    import time as _t
    from epys.providers.base import Cancelled
    for i in range(300):
        gmail.add(f"m{i}", msg(oggetto=f"o{i}"))
    gmail.S["rate_left"] = 10 ** 6                     # Google rifiuta sempre: senza cancel durerebbe minuti
    p = GmailProvider(token_ok)
    err = []
    th = threading.Thread(target=lambda: err.append(pytest.raises(Cancelled, p.initial)))
    before = threading.active_count()
    th.start()
    _t.sleep(0.5)
    t0 = _t.monotonic()
    p.cancel()
    th.join(5)
    assert not th.is_alive() and _t.monotonic() - t0 < 2
    _t.sleep(0.3)
    assert threading.active_count() <= before          # nessun thread del download rimasto vivo
    gmail.S["rate_left"] = 0


def test_gmail_resumed_initial_skips_known(gmail):
    for i in range(6):
        gmail.add(f"m{i}", msg(oggetto=f"o{i}"))
    p = GmailProvider(token_ok)
    p.known = lambda: {"m0", "m1", "m2", "m3"}
    ticks = []
    p.progress = lambda d, t: ticks.append((d, t))
    gmail.S["calls"].clear()
    d = p.initial()
    assert sorted(a[0] for a in d.added) == ["m4", "m5"] and sorted(d.keep) == ["m0", "m1", "m2", "m3"]
    assert sorted(c.rsplit("/", 1)[1] for c in gmail.S["calls"] if "/messages/m" in c) == ["m4", "m5"]  # solo le mancanti
    assert ticks[-1] == (6, 6)


def test_imap_resumed_initial_skips_known_but_updates_flags():
    b = Box()
    for i in range(3):
        b.add("INBOX", msg(oggetto=f"i{i}"), seen=False)
    p = imap(b)
    first = p.initial()
    have = {a[0] for a in first.added[:2]}
    p.known = lambda: have
    d = p.initial()
    assert [a[0] for a in d.added] == [first.added[2][0]]
    assert set(d.changed) == have and all(v == (["INBOX"], True) for v in d.changed.values())


def test_gmail_and_imap_report_conversations(gmail):
    gmail.add("m1", msg(oggetto="a"), thread="T1")
    gmail.add("m2", msg(oggetto="b"), thread="T1")
    p = GmailProvider(token_ok)
    p.known = lambda: {"m1"}
    p.initial()
    assert p.threads == {"m1": "g:T1", "m2": "g:T1"}
    b = Box(gmail=True)
    b.add("[Gmail]/Tutti i messaggi", msg(oggetto="x"), thrid=777)
    ip = ImapProvider("imap.gmail.com", 993, "ale@gmail.com", lambda: "abcd abcd abcd abcd", connect=b.client)
    d = ip.initial()
    assert ip.threads[d.added[0][0]] == "g:777"
