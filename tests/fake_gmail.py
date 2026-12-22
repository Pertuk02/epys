"""Server finto dell'API Gmail (solo ciò che Epys legge)."""
import base64
import json
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

S = {}


def reset():
    S.clear()
    S.update(msgs={}, order=[], hist=100, events=[], tokens={"good"}, min_hist=0, labels=[
        {"id": "INBOX", "name": "INBOX", "type": "system"}, {"id": "SENT", "name": "SENT", "type": "system"},
        {"id": "UNREAD", "name": "UNREAD", "type": "system"}, {"id": "CATEGORY_SOCIAL", "name": "x", "type": "system"},
        {"id": "Label_1", "name": "Commesse/C-018", "type": "user"}], calls=[])


def add(mid, raw, labels=("INBOX", "UNREAD")):
    S["hist"] += 1
    S["msgs"][mid] = (raw, list(labels))
    S["order"].insert(0, mid)
    S["events"].append((S["hist"], {"messagesAdded": [{"message": {"id": mid}}]}))


def delete(mid):
    S["hist"] += 1
    S["msgs"].pop(mid, None)
    S["order"].remove(mid)
    S["events"].append((S["hist"], {"messagesDeleted": [{"message": {"id": mid}}]}))


def relabel(mid, labels):
    S["hist"] += 1
    S["msgs"][mid] = (S["msgs"][mid][0], list(labels))
    S["events"].append((S["hist"], {"labelsAdded": [{"message": {"id": mid}}]}))


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _j(self, code, obj):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        S["calls"].append(u.path)
        tok = self.headers.get("Authorization", "").replace("Bearer ", "")
        if tok not in S["tokens"]:
            return self._j(401, {"error": {"code": 401}})
        p = u.path
        if p == "/profile":
            return self._j(200, {"emailAddress": "ale@gmail.com", "historyId": str(S["hist"])})
        if p == "/labels":
            return self._j(200, {"labels": S["labels"]})
        if p == "/messages":
            start = int(q.get("pageToken", 0))
            n = int(q.get("maxResults", 100))
            ids = S["order"][start:start + n]
            r = {"messages": [{"id": i} for i in ids]}
            if start + n < len(S["order"]):
                r["nextPageToken"] = str(start + n)
            return self._j(200, r)
        m = re.match(r"/messages/(\w+)$", p)
        if m:
            if m.group(1) not in S["msgs"]:
                return self._j(404, {})
            raw, labels = S["msgs"][m.group(1)]
            r = {"id": m.group(1), "labelIds": labels}
            if q.get("format") == "raw":
                r["raw"] = base64.urlsafe_b64encode(raw).decode().rstrip("=")
            return self._j(200, r)
        if p == "/history":
            start = int(q["startHistoryId"])
            if start < S["min_hist"]:
                return self._j(404, {})
            ev = [{"id": str(h), **e} for h, e in S["events"] if h > start]
            return self._j(200, {"history": ev, "historyId": str(S["hist"])})
        self._j(404, {})


def serve():
    reset()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
