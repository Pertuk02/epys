"""Server finto per l'accesso Google (autorizzazione e token)."""
import base64
import hashlib
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {"codes": {}, "revoked": set(), "email": "ale@gmail.com", "bad_state": False, "n": 0}


def _jwt(payload):
    b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{b({'alg': 'none'})}.{b(payload)}.sig"


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        assert q["response_type"] == "code" and q["code_challenge_method"] == "S256" and q["access_type"] == "offline"
        STATE["n"] += 1
        code = f"code{STATE['n']}"
        STATE["codes"][code] = q["code_challenge"]
        st = "sbagliato" if STATE["bad_state"] else q["state"]
        self.send_response(302)
        self.send_header("Location", f"{q['redirect_uri']}?code={code}&state={st}")
        self.end_headers()

    def do_POST(self):
        body = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        if body["grant_type"] == "authorization_code":
            ch = STATE["codes"].pop(body["code"], None)
            ver = base64.urlsafe_b64encode(hashlib.sha256(body["code_verifier"].encode()).digest()).rstrip(b"=").decode()
            if ch != ver:
                return self._json(400, {"error": "invalid_grant"})
            return self._json(200, {"access_token": "at1", "refresh_token": "rt1", "expires_in": 3599,
                                    "id_token": _jwt({"email": STATE["email"]})})
        if body["grant_type"] == "refresh_token":
            if body["refresh_token"] in STATE["revoked"]:
                return self._json(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."})
            return self._json(200, {"access_token": "at2", "expires_in": 3599})
        self._json(400, {"error": "unsupported"})


def serve():
    STATE.update(codes={}, revoked=set(), bad_state=False, n=0)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
