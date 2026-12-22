import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from epys import avatars as av

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100
SVG = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"></svg>'
ICO16 = b"\x00\x00\x01\x00\x01\x00" + bytes([16, 16]) + b"\x00" * 14
ICO48 = b"\x00\x00\x01\x00\x02\x00" + bytes([16, 16]) + b"\x00" * 14 + bytes([48, 48]) + b"\x00" * 14


def test_domains():
    assert av.org_domain("accounts.google.com") == "google.com"
    assert av.org_domain("mail.ateneo.ac.uk") == "ateneo.ac.uk"
    assert av.org_domain("univpm.it") == "univpm.it"
    assert av.is_personal("gmail.com") and av.is_personal("libero.it") and av.is_personal("studio.pec.it")
    assert not av.is_personal("rossimecc.it") and not av.is_personal("accounts.google.com")


def test_sniff_and_ico():
    assert av.sniff(PNG) == "image/png" and av.sniff(SVG) == "image/svg+xml" and av.sniff(b"<html>") is None
    assert av.sniff(ICO48) == "image/x-icon" and av.ico_size(ICO48) == 48 and av.ico_size(ICO16) == 16


def test_icon_candidates_prefers_big_ones():
    page = """<head><link rel="icon" href="/f16.png" sizes="16x16"><link rel="shortcut icon" href="favicon.ico">
      <link rel="apple-touch-icon" href="/apple.png"><link rel="icon" sizes="192x192" href="https://cdn.x.it/i192.png">
      <link rel="mask-icon" href="/mask.svg"><link rel="icon" href="http://insicuro.it/i.png"></head>"""
    got = av.icon_candidates(page, "https://www.rossi.it/home")
    assert got[0] == "https://www.rossi.it/apple.png" and got[1] == "https://cdn.x.it/i192.png"
    assert "https://www.rossi.it/mask.svg" not in got and not any(u.startswith("http://") for u in got)


class Web:
    """Siti finti: url -> byte (o eccezione)."""

    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def __call__(self, url, limit, headers=None, timeout=6):
        self.calls.append(url)
        if url not in self.pages:
            raise OSError("404")
        return url, "", self.pages[url]


def make(tmp_path, pages, txt=None, enabled=True):
    events = []
    ev = threading.Event()

    def notify(kind, d):
        events.append((kind, d))
        ev.set()
    a = av.Avatars(tmp_path / "loghi", notify, enabled=lambda: enabled, get=Web(pages), txt=txt or (lambda n: []))
    return a, events, ev


def wait_for(events, ev, n=1):
    end = time.time() + 5
    while len(events) < n and time.time() < end:
        ev.wait(0.1)
        ev.clear()
    return events


def test_bimi_logo_first(tmp_path):
    txt = lambda n: ['v=BIMI1; l=https://bimi.paypal.com/logo.svg; a=;'] if n == "default._bimi.paypal.com" else []
    a, events, ev = make(tmp_path, {"https://bimi.paypal.com/logo.svg": SVG}, txt)
    assert a.lookup(["Servizio@Mail.PayPal.com", "amico@gmail.com"]) == {"amico@gmail.com": {"u": "", "k": ""}}
    got = wait_for(events, ev)[0]
    assert got[0] == "avatars" and got[1]["servizio@mail.paypal.com"]["k"] == "logo"
    assert got[1]["servizio@mail.paypal.com"]["u"].startswith("data:image/svg+xml;base64,")
    # salvato: la volta dopo è pronto subito, anche dopo un riavvio
    b = av.Avatars(tmp_path / "loghi", lambda *x: None, get=Web({}), txt=lambda n: [])
    assert b.lookup(["altro@paypal.com"])["altro@paypal.com"]["k"] == "logo"


def test_site_icon_when_no_bimi_and_none_cached(tmp_path):
    pages = {"https://rossimecc.it/": b'<link rel="apple-touch-icon" href="/a.png">', "https://rossimecc.it/a.png": PNG}
    a, events, ev = make(tmp_path, pages)
    a.lookup(["marco@rossimecc.it"])
    assert wait_for(events, ev)[0][1]["marco@rossimecc.it"]["u"].startswith("data:image/png")
    a2, events2, ev2 = make(tmp_path / "x", {})                     # sito irraggiungibile: niente logo
    a2.lookup(["x@nessuno.it"])
    assert wait_for(events2, ev2)[0][1] == {"x@nessuno.it": {"u": "", "k": ""}}
    calls = len(a2.get.calls)
    assert a2.lookup(["y@nessuno.it"]) == {"y@nessuno.it": {"u": "", "k": ""}}   # ricordato: nessuna nuova richiesta
    time.sleep(0.2)
    assert len(a2.get.calls) == calls


def test_tiny_icons_and_non_images_skipped(tmp_path):
    pages = {"https://x.it/": b'<link rel="icon" href="/p.html">', "https://x.it/p.html": b"<html>",
             "https://x.it/favicon.ico": ICO48}
    a, events, ev = make(tmp_path, pages)
    a.lookup(["a@x.it"])
    assert wait_for(events, ev)[0][1]["a@x.it"]["u"].startswith("data:image/x-icon")


def test_disabled_does_nothing(tmp_path):
    a, events, ev = make(tmp_path, {}, enabled=False)
    assert a.lookup(["a@x.it"]) == {}
    time.sleep(0.2)
    assert a.get.calls == [] and events == []


def test_contact_photo_wins_over_logo(tmp_path):
    pages = {"https://lh3.googleusercontent.com/abc=s128-c": PNG}
    a, events, ev = make(tmp_path, pages)
    a.set_photos({"Marco@RossiMecc.it": "https://lh3.googleusercontent.com/abc=s128-c"})
    got = wait_for(events, ev)[0][1]
    assert got["marco@rossimecc.it"]["k"] == "photo"
    assert a.own_photo("marco@rossimecc.it").startswith("data:image/png")


# ---------------------------------------------------------------------- People API finta
class P(BaseHTTPRequestHandler):
    mode = "ok"

    def log_message(self, *a):
        pass

    def do_GET(self):
        def j(code, obj):
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.end_headers()
            self.wfile.write(raw)
        if P.mode == "off":
            return j(403, {"error": {"code": 403, "message": "People API has not been used in project 1 before or it is disabled."}})
        if P.mode == "scope":
            return j(403, {"error": {"code": 403, "message": "Request had insufficient authentication scopes.",
                                     "details": [{"reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}]}})
        if self.path.startswith("/people/me?"):
            return j(200, {"photos": [{"url": "https://lh3.googleusercontent.com/me=s100"}],
                           "emailAddresses": [{"value": "ale@gmail.com"}]})
        if self.path.startswith("/people/me/connections"):
            if "pageToken" not in self.path:
                return j(200, {"connections": [
                    {"emailAddresses": [{"value": "Marco@rossimecc.it"}], "photos": [{"url": "https://lh3.googleusercontent.com/m=s100"}]},
                    {"emailAddresses": [{"value": "senza@foto.it"}], "photos": [{"url": "https://x/def=s100", "default": True}]}],
                    "nextPageToken": "2"})
            return j(200, {"connections": [{"emailAddresses": [{"value": "luca@x.it"}], "photos": [{"url": "https://lh3.googleusercontent.com/l"}]}]})
        if self.path.startswith("/otherContacts"):
            return j(200, {"otherContacts": [{"emailAddresses": [{"value": "chi@scrive.it"}], "photos": [{"url": "https://lh3.googleusercontent.com/c=s100"}]}]})
        j(404, {})


@pytest.fixture
def people(monkeypatch):
    P.mode = "ok"
    srv = ThreadingHTTPServer(("127.0.0.1", 0), P)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("EPYS_PEOPLE_API", f"http://127.0.0.1:{srv.server_address[1]}")
    yield P
    srv.shutdown()


def test_google_photos_reads_me_contacts_and_others(people):
    got = av.google_photos("ale@gmail.com", "tok")
    assert got == {"ale@gmail.com": "https://lh3.googleusercontent.com/me=s128-c",
                   "marco@rossimecc.it": "https://lh3.googleusercontent.com/m=s128-c",
                   "luca@x.it": "https://lh3.googleusercontent.com/l=s128-c",
                   "chi@scrive.it": "https://lh3.googleusercontent.com/c=s128-c"}


@pytest.mark.parametrize("mode", ["off", "scope"])
def test_people_sync_reports_what_is_missing(people, tmp_path, mode):
    people.mode = mode
    a, events, ev = make(tmp_path, {})
    seen = []
    s = av.PeopleSync(a, lambda: [(1, "ale@gmail.com", lambda f: "tok")], on_status=lambda aid, st: seen.append((aid, st)))
    s.run_once()
    assert seen == [(1, {"off": "api_off", "scope": "scope"}[mode])] and a.status[1] == seen[0][1]
    s.run_once()                                   # subito dopo non insiste
    assert len(seen) == 1
    s.last[1] -= 1801                              # mezz'ora dopo: riprova solo se l'API era spenta
    s.run_once()
    assert len(seen) == (2 if mode == "off" else 1)
