import time

import pytest

from epys.api import Api
from tests.fake_imap import Box
from tests.samples import msg


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("EPYS_SECRETS", "memory")
    a = Api()
    a._hub.interval = 0.05
    yield a
    a.shutdown()


def wait(cond, t=3):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_add_imap_checks_login_before_saving(api):
    b = Box()
    api._imap_connect = b.client
    r = api.add_imap("ale@esempio.it", "sbagliata", "imap.esempio.it", 993)
    assert not r["ok"] and r["code"] == "auth" and api.state()["accounts"] == []
    b.add("INBOX", msg(oggetto="Benvenuto"))
    r = api.add_imap("ale@esempio.it", b.password, "imap.esempio.it", 993)
    assert r["ok"]
    assert wait(lambda: api.messages()["items"])
    assert api.messages()["items"][0]["subject"] == "Benvenuto"
    assert api._secrets.get(f"acc/{r['id']}/password") == b.password


def test_remove_account_deletes_secret_and_mail(api):
    b = Box()
    b.add("INBOX", msg())
    api._imap_connect = b.client
    aid = api.add_imap("ale@esempio.it", b.password, "imap.esempio.it")["id"]
    assert wait(lambda: api.messages()["items"])
    assert api.remove_account(aid)["ok"]
    assert api.messages()["items"] == [] and api._secrets.get(f"acc/{aid}/password") is None


def test_open_link_rejects_javascript_and_file(api):
    opened = []
    api._open_url = opened.append
    assert not api.open_link("javascript:alert(1)")["ok"]
    assert not api.open_link("file:///C:/Windows/system32/calc.exe")["ok"]
    assert api.open_link("https://example.com")["ok"] and opened == ["https://example.com"]


def test_message_html_is_safe_and_images_on_request(api):
    b = Box()
    b.add("INBOX", msg(html='<p>Ciao</p><img src="https://track.er/x.gif"><script>x()</script>'))
    api._imap_connect = b.client
    api.add_imap("ale@esempio.it", b.password, "imap.esempio.it")
    assert wait(lambda: api.messages()["items"])
    mid = api.messages()["items"][0]["id"]
    m = api.message(mid)["message"]
    assert "<script" not in m["html_safe"] and m["images_blocked"] is True and "https:" not in m["html_safe"].split("Content-Security-Policy")[1][:120]
    m2 = api.message(mid, show_images=True)["message"]
    assert m2["images_blocked"] is False and "img-src data: cid: https:" in m2["html_safe"]
    assert api.messages()["items"][0]["unread"] is False


def test_attachment_bytes(api):
    b = Box()
    b.add("INBOX", msg(allegati=[("WPS-114.pdf", b"%PDF-1.7 dati")]))
    api._imap_connect = b.client
    api.add_imap("ale@esempio.it", b.password, "imap.esempio.it")
    assert wait(lambda: api.messages()["items"])
    m = api.message(api.messages()["items"][0]["id"])["message"]
    name, data = api._attachment_bytes(m["attachments"][0]["id"])
    assert name == "WPS-114.pdf" and data == b"%PDF-1.7 dati"


def test_search_and_state(api):
    b = Box()
    b.add("INBOX", msg(oggetto="Revisione WPS-114"))
    api._imap_connect = b.client
    api.add_imap("ale@esempio.it", b.password, "imap.esempio.it")
    assert wait(lambda: api.search("wps")["items"])
    st = api.state()
    assert st["accounts"][0]["address"] == "ale@esempio.it" and st["accounts"][0]["folders"][0]["id"] == "INBOX"
    assert "config" not in st["accounts"][0]


def test_conversation_groups_replies_and_marks_all_read(api):
    b = Box()
    b.add("INBOX", msg(oggetto="Preventivo telaio", mid="<p1@x>", quando=1))
    b.add("INBOX", msg(oggetto="Re: Preventivo telaio", mid="<p2@x>", reply="<p1@x>", quando=2))
    b.add("INBOX", msg(oggetto="Altro", mid="<a1@x>", quando=3))
    api._imap_connect = b.client
    api.add_imap("ale@esempio.it", b.password, "imap.esempio.it")
    assert wait(lambda: len(api.messages()["items"]) == 2)
    rows = api.messages()["items"]
    conv = next(r for r in rows if r["n"] == 2)
    assert conv["subject"] == "Re: Preventivo telaio" and conv["unread"]
    got = api.conversation(conv["id"])
    assert [m["subject"] for m in got["items"]] == ["Preventivo telaio", "Re: Preventivo telaio"]
    assert len(got["was_unread"]) == 2
    assert not next(r for r in api.messages()["items"] if r["n"] == 2)["unread"]


def test_avatars_endpoint_and_toggle(api):
    assert api.avatars(["amico@gmail.com", "nonemail"])["map"] == {"amico@gmail.com": {"u": "", "k": ""}}
    api.set("sender_pics", False)
    assert api.avatars(["amico@gmail.com"])["map"] == {}
    assert api.state()["accounts"] == [] and api.state()["settings"]["sender_pics"] is False
