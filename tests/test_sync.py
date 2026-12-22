import threading
import time

import pytest

from epys.providers.base import AuthRevoked, Delta, Offline, Provider
from epys.store import MailStore
from epys.sync import Syncer, SyncHub
from tests.samples import msg


class Fake(Provider):
    def __init__(self, mails):
        self.mails = dict(mails)          # pid -> raw
        self.fail = None
        self.calls = 0
        self.cursor = 0
        self.pending = Delta()

    def folders(self):
        return [{"id": "INBOX", "name": "Inbox", "kind": "system"}]

    def initial(self, limit=None):
        self.calls += 1
        if self.fail:
            raise self.fail
        self.cursor += 1
        return Delta(added=[(p, r, ["INBOX"], True) for p, r in self.mails.items()], cursor=str(self.cursor), full=True)

    def changes(self, cursor):
        self.calls += 1
        if self.fail:
            raise self.fail
        d, self.pending = self.pending, Delta()
        self.cursor += 1
        d.cursor = str(self.cursor)
        return d


@pytest.fixture
def store(tmp_path):
    s = MailStore(tmp_path / "posta.db")
    yield s
    s.close()


def acc(store, name="a@x.it"):
    return store.add_account("imap", name, name, "#fff", {})


def test_first_step_downloads_and_saves_cursor(store):
    a = acc(store)
    p = Fake({"p1": msg(oggetto="uno"), "p2": msg(oggetto="due")})
    Syncer(store, a, p, lambda *x: None).step()
    assert store.pids(a) == {"p1", "p2"} and store.get_cursor(a) == "1"
    assert store.folder_list(a)[0]["id"] == "INBOX"


def test_apply_is_idempotent_when_interrupted(store, monkeypatch):
    a = acc(store)
    p = Fake({"p1": msg(oggetto="uno"), "p2": msg(oggetto="due")})
    s = Syncer(store, a, p, lambda *x: None)
    orig = store.set_cursor
    monkeypatch.setattr(store, "set_cursor", lambda *x: (_ for _ in ()).throw(RuntimeError("corrente staccata")))
    with pytest.raises(RuntimeError):
        s.step()
    assert store.get_cursor(a) is None
    monkeypatch.setattr(store, "set_cursor", orig)
    s.step()
    assert len(store.list(a, None)) == 2 and store.get_cursor(a)


def test_changes_add_change_remove(store):
    a = acc(store)
    p = Fake({"p1": msg(oggetto="uno"), "p2": msg(oggetto="due")})
    s = Syncer(store, a, p, lambda *x: None)
    s.step()
    p.pending = Delta(added=[("p3", msg(oggetto="tre"), ["INBOX"], True)], changed={"p1": (["INBOX"], False)},
                      removed=["p2"])
    s.step()
    assert store.pids(a) == {"p1", "p3"}
    assert next(r for r in store.list(a, None) if r["subject"] == "uno")["unread"] is False


def test_full_resync_removes_missing_without_duplicates(store):
    a = acc(store)
    p = Fake({"p1": msg(oggetto="uno"), "p2": msg(oggetto="due")})
    s = Syncer(store, a, p, lambda *x: None)
    s.step()
    del p.mails["p2"]
    p.pending = p.initial()
    s.step()
    assert store.pids(a) == {"p1"} and len(store.list(a, None)) == 1


def test_revoked_sets_reconnect_others_continue(store):
    a, b = acc(store, "a@x.it"), acc(store, "b@x.it")
    pa, pb = Fake({"p1": msg()}), Fake({"q1": msg()})
    pa.fail = AuthRevoked("no")
    events = []
    sa = Syncer(store, a, pa, lambda e, d: events.append((e, d)), interval=0.05)
    sb = Syncer(store, b, pb, lambda e, d: events.append((e, d)), interval=0.05)
    sa.start(), sb.start()
    time.sleep(0.4)
    sa.stop(), sb.stop()
    assert store.account(a)["state"] == "reconnect" and pa.calls == 1
    assert store.pids(b) == {"q1"} and store.account(b)["state"] == "ok"
    assert any(e == "sync_state" and d["state"] == "reconnect" for e, d in events)


def test_offline_backoff_then_recovers(store, monkeypatch):
    a = acc(store)
    p = Fake({"p1": msg()})
    p.fail = Offline("giù")
    s = Syncer(store, a, p, lambda *x: None, interval=0.05)
    monkeypatch.setattr("epys.sync.BACKOFF", (0.05, 0.1))
    s.start()
    time.sleep(0.2)
    assert store.account(a)["state"] == "offline"
    p.fail = None
    time.sleep(0.4)
    s.stop()
    assert store.account(a)["state"] == "ok" and store.pids(a) == {"p1"}


def test_hub_builds_and_stops(store):
    a = acc(store)
    made = []

    def factory(account):
        made.append(account["id"])
        return Fake({"p1": msg()})
    hub = SyncHub(store, lambda *x: None, factory, interval=0.05)
    hub.start_all()
    time.sleep(0.2)
    hub.stop_all()
    assert made == [a] and store.pids(a) == {"p1"}


def test_big_first_sync_in_chunks_survives_interruption(store, monkeypatch):
    a = acc(store)
    p = Fake({f"p{i}": msg(oggetto=f"m{i}", quando=i) for i in range(250)})
    s = Syncer(store, a, p, lambda *x: None)
    orig = store.set_cursor
    monkeypatch.setattr(store, "set_cursor", lambda *x: (_ for _ in ()).throw(RuntimeError("spento")))
    with pytest.raises(RuntimeError):
        s.step()
    assert len(store.pids(a)) == 150          # restano i blocchi prima dell ultimo
    monkeypatch.setattr(store, "set_cursor", orig)
    s.step()
    assert len(store.list(a, None, limit=500)) == 250


class Streaming(Fake):
    """Come Fake, ma consegna le email anche a blocchi durante lo scaricamento."""
    def initial(self, limit=None):
        d = super().initial(limit)
        for i, x in enumerate(d.added, 1):
            self._tick(i, len(d.added))
            if i % 2 == 0:
                self._emit(d.added[i - 2:i])
        return d


def test_partial_blocks_appear_before_end_and_count_once(store, monkeypatch):
    a = acc(store)
    p = Streaming({f"p{i}": msg(oggetto=f"o{i}") for i in range(5)})
    events, seen_early = [], []
    s = Syncer(store, a, p, lambda k, d: events.append((k, d)))
    real = s._partial
    s._partial = p.partial = lambda items: (real(items), seen_early.append(len(store.pids(a))))
    upserts = []
    orig = store.upsert
    monkeypatch.setattr(store, "upsert", lambda *x: (upserts.append(x[1]), orig(*x))[1])
    assert s.step() == 5
    assert seen_early == [2, 4]
    assert sorted(upserts) == sorted(f"p{i}" for i in range(5))      # ognuna scritta una volta sola
    assert store.pids(a) == {f"p{i}" for i in range(5)} and store.get_cursor(a) == "1"
    prog = [d for k, d in events if k == "sync_progress"]
    assert prog[-1] == {"account": a, "done": 5, "total": 5}


def test_stop_cancels_provider_and_exits_quietly(store):
    a = acc(store)

    class Slow(Fake):
        def __init__(self):
            super().__init__({})
            import threading as th
            self.ev = th.Event()

        def initial(self, limit=None):
            from epys.providers.base import Cancelled
            self.ev.wait(30)
            raise Cancelled("fermato")

        def cancel(self):
            self.ev.set()

    events = []
    s = Syncer(store, a, Slow(), lambda k, d: events.append((k, d)))
    s.start()
    time.sleep(0.2)
    t0 = time.monotonic()
    s.stop(timeout=5)
    assert time.monotonic() - t0 < 1 and not s.running()
    assert not any(d.get("state") == "error" for k, d in events)


def test_full_delta_keeps_known_not_redownloaded(store):
    a = acc(store)
    p = Fake({"p1": msg(oggetto="uno"), "p2": msg(oggetto="due"), "p3": msg(oggetto="tre")})
    s = Syncer(store, a, p, lambda *x: None)
    s.apply(Delta(added=[("p1", p.mails["p1"], ["INBOX"], True)], cursor=""))      # come un giro interrotto
    store.set_cursor(a, "")
    s.apply(Delta(added=[(k, p.mails[k], ["INBOX"], True) for k in ("p2", "p3")], keep=["p1"], cursor="9",
                  full=True))
    assert store.pids(a) == {"p1", "p2", "p3"} and store.get_cursor(a) == "9"
