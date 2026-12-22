"""Accesso Google per app desktop: browser di sistema, ritorno su una porta locale, PKCE.

Il client è quello "App desktop" creato in Google Cloud (file JSON scaricato). Il segreto di un client
desktop non è davvero segreto (Google lo sa): la sicurezza viene da PKCE e dal ritorno solo su 127.0.0.1.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from epys.providers.base import AuthRevoked, Offline

SCOPES = ["https://www.googleapis.com/auth/gmail.modify", "https://www.googleapis.com/auth/gmail.send",
          "https://www.googleapis.com/auth/calendar.events", "openid", "email", "profile",
          # foto dei mittenti: i tuoi contatti e gli «altri contatti» (chi ti scrive), solo lettura
          "https://www.googleapis.com/auth/contacts.readonly", "https://www.googleapis.com/auth/contacts.other.readonly"]


def _auth_url() -> str:
    return os.environ.get("EPYS_GOOGLE_AUTH", "https://accounts.google.com/o/oauth2/v2/auth")


def _token_url() -> str:
    return os.environ.get("EPYS_GOOGLE_TOKEN", "https://oauth2.googleapis.com/token")


class OAuthError(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code, self.detail = code, detail


@dataclass
class Client:
    id: str
    secret: str


@dataclass
class Tokens:
    access: str
    refresh: str
    expires_at: float
    email: str = ""

    def to_json(self) -> str:
        return json.dumps(self.__dict__)

    @staticmethod
    def from_json(s: str) -> "Tokens":
        return Tokens(**json.loads(s))

    def valid(self, margin: float = 120) -> bool:
        return bool(self.access) and time.time() < self.expires_at - margin


def load_client(path) -> Client:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise OAuthError("bad_client_file", str(e)) from e
    if "installed" not in d:
        raise OAuthError("web_client" if "web" in d else "bad_client_file",
                         "Serve un client OAuth di tipo «App desktop».")
    c = d["installed"]
    if not c.get("client_id"):
        raise OAuthError("bad_client_file", "client_id mancante")
    return Client(c["client_id"], c.get("client_secret", ""))


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _post(url: str, data: dict, timeout: float = 30) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode())
        except ValueError:
            body = {"error": f"http_{e.code}"}
        if body.get("error") in ("invalid_grant", "unauthorized_client"):
            raise AuthRevoked(body.get("error_description") or body["error"]) from e
        raise OAuthError(body.get("error", "token_error"), body.get("error_description", "")) from e
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise Offline(str(e)) from e


def _email_from_id_token(tok: str) -> str:
    try:
        payload = tok.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload)).get("email", "")
    except (IndexError, ValueError):
        return ""


PAGE_OK = ("<!DOCTYPE html><meta charset=utf-8><title>Epys</title><body style=\"font:16px 'Segoe UI',sans-serif;"
           "background:#101114;color:#e9e9ee;display:grid;place-items:center;height:90vh\"><div>"
           "<h2>Fatto · Done</h2><p>Puoi chiudere questa scheda e tornare a Epys.<br>"
           "You can close this tab and go back to Epys.</p></div>")


def authorize(client: Client, open_url=webbrowser.open, timeout: float = 300) -> Tokens:
    verifier = _b64(secrets.token_bytes(48))
    challenge = _b64(hashlib.sha256(verifier.encode()).digest())
    state = _b64(secrets.token_bytes(16))
    got: dict = {}
    done = threading.Event()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
            if "code" not in q and "error" not in q:
                self.send_response(404)
                self.end_headers()
                return
            got.update(q)
            raw = PAGE_OK.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(raw)
            done.set()

    srv = HTTPServer(("127.0.0.1", 0), H)
    srv.timeout = 0.5
    redirect = f"http://127.0.0.1:{srv.server_address[1]}"
    url = _auth_url() + "?" + urllib.parse.urlencode({
        "client_id": client.id, "redirect_uri": redirect, "response_type": "code", "scope": " ".join(SCOPES),
        "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
        "access_type": "offline", "prompt": "consent"})
    try:
        open_url(url)
        end = time.time() + timeout
        while not done.is_set() and time.time() < end:
            srv.handle_request()
    finally:
        srv.server_close()
    if not done.is_set():
        raise OAuthError("timeout", "Accesso non completato in tempo.")
    if got.get("error"):
        raise OAuthError("denied" if got["error"] == "access_denied" else got["error"])
    if got.get("state") != state:
        raise OAuthError("state", "Risposta non attesa (state diverso).")
    r = _post(_token_url(), {"code": got["code"], "client_id": client.id, "client_secret": client.secret,
                             "redirect_uri": redirect, "grant_type": "authorization_code", "code_verifier": verifier})
    if not r.get("refresh_token"):
        raise OAuthError("no_refresh", "Google non ha dato un token di rinnovo.")
    return Tokens(r["access_token"], r["refresh_token"], time.time() + int(r.get("expires_in", 3600)),
                  _email_from_id_token(r.get("id_token", "")))


def refresh(client: Client, refresh_token: str) -> Tokens:
    r = _post(_token_url(), {"client_id": client.id, "client_secret": client.secret,
                             "refresh_token": refresh_token, "grant_type": "refresh_token"})
    return Tokens(r["access_token"], r.get("refresh_token") or refresh_token,
                  time.time() + int(r.get("expires_in", 3600)), _email_from_id_token(r.get("id_token", "")))


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p
