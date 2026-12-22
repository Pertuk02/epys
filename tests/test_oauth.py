import json
import urllib.request

import pytest

from epys import oauth
from epys.providers.base import AuthRevoked
from tests import fake_google


@pytest.fixture
def google(monkeypatch):
    srv = fake_google.serve()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    monkeypatch.setenv("EPYS_GOOGLE_AUTH", base + "/auth")
    monkeypatch.setenv("EPYS_GOOGLE_TOKEN", base + "/token")
    yield fake_google.STATE
    srv.shutdown()


def browser(url):
    """Il 'browser' finto: segue il redirect fino alla pagina di ritorno di Epys."""
    import threading
    threading.Thread(target=lambda: urllib.request.urlopen(url, timeout=5).read(), daemon=True).start()


def client(tmp_path, kind="installed"):
    p = tmp_path / "client.json"
    p.write_text(json.dumps({kind: {"client_id": "cid.apps.googleusercontent.com", "client_secret": "sec"}}))
    return p


def test_authorize_happy_path(google, tmp_path):
    c = oauth.load_client(client(tmp_path))
    t = oauth.authorize(c, open_url=browser, timeout=10)
    assert t.access == "at1" and t.refresh == "rt1" and t.email == "ale@gmail.com" and t.expires_at > 0


def test_state_mismatch_rejected(google, tmp_path):
    google["bad_state"] = True
    with pytest.raises(oauth.OAuthError):
        oauth.authorize(oauth.load_client(client(tmp_path)), open_url=browser, timeout=10)


def test_refresh_and_invalid_grant_raises_auth_revoked(google, tmp_path):
    c = oauth.load_client(client(tmp_path))
    t = oauth.refresh(c, "rt1")
    assert t.access == "at2" and t.refresh == "rt1"
    google["revoked"].add("rt1")
    with pytest.raises(AuthRevoked):
        oauth.refresh(c, "rt1")


def test_web_client_json_rejected(tmp_path):
    with pytest.raises(oauth.OAuthError) as e:
        oauth.load_client(client(tmp_path, "web"))
    assert e.value.code == "web_client"


def test_scopes_include_send_and_calendar():
    assert "https://www.googleapis.com/auth/gmail.send" in oauth.SCOPES
    assert "https://www.googleapis.com/auth/calendar.events" in oauth.SCOPES
