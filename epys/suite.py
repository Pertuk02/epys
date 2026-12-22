"""Suite: how Folio, Atelier, Kelya, Arca, Locus, Epys and Atrium find each other and talk to each other.

The same file is in every app (keep the copies identical: each app's tests compare it with the protocol version).

- Each running app writes ``%LOCALAPPDATA%\\Suite\\apps\\<app>.json`` (pid, port, token, how to start it,
  what it can do). The file stays when the app closes (pid 0): the others still know how to start it.
- An app asks another one for something with ``send(app, intent, payload)``: if the other app is closed it is
  started and the request waits for it (``launch=True``).
- Requests go to ``POST http://127.0.0.1:<port>/suite/intent`` with the ``X-Suite-Token`` header: only
  processes that can read the user's own registry folder know the token. No password ever travels here:
  Arca asks for it in its own window.

- An entry may carry more fields, kept up to date with ``Endpoint.update``: ``recent`` ([{path, title, at}], for
  Atrium and Locus), ``actions`` ([{name, label}]) and, for Arca, ``protected`` ([{path, locked, at}]).
- The list of apps is open: one this copy has never heard of is accepted as soon as it writes its own entry.

Standard library only (Arca has no Flask).
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

PROTOCOL = 1
ENV_DIR = "SUITE_DIR"
MAX_BODY = 1 << 20
APPS = ("folio", "atelier", "musa", "sigillo", "locus", "atrium", "epys")
NAMES = {"folio": "Folio", "atelier": "Atelier", "musa": "Kelya", "sigillo": "Arca", "locus": "Locus", "atrium": "Atrium", "epys": "Epys"}
OLD_NAMES = {"musa": ("Lumen",)}          # earlier names of an app (its Setup may still have installed it there)

Handler = Callable[[dict, str], dict]
_ID = re.compile(r"[a-z][a-z0-9_-]{1,30}")
BACKGROUND = {"sigillo": ["--background"], "locus": ["--hidden"]}      # started only to answer: no window


class SuiteError(Exception):
    """``code``: not_installed, not_running, start_failed, unreachable, refused, unknown_intent, failed."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code, self.detail = code, detail


# ------------------------------------------------------------------ registry
def suite_dir() -> Path:
    base = os.environ.get(ENV_DIR)
    if base:
        p = Path(base)
    elif sys.platform == "win32":
        p = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Suite"
    else:
        p = Path.home() / ".local" / "share" / "Suite"
    (p / "apps").mkdir(parents=True, exist_ok=True)
    return p


def _entry_file(app: str) -> Path:
    if not isinstance(app, str) or not _ID.fullmatch(app):
        raise SuiteError("unknown_app", app)
    return suite_dir() / "apps" / f"{app}.json"


def known() -> tuple[str, ...]:
    """The apps of the suite: the ones named here plus any other that has registered itself on this PC."""
    try:
        more = sorted(f.stem for f in (suite_dir() / "apps").glob("*.json") if _ID.fullmatch(f.stem) and f.stem not in APPS)
    except OSError:
        more = []
    return APPS + tuple(more)


def _write(app: str, data: dict) -> None:
    target = _entry_file(app)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def read(app: str) -> dict | None:
    try:
        data = json.loads(_entry_file(app).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def pid_alive(pid) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def running(app: str) -> dict | None:
    """The registry entry of ``app`` when it is running now, else None."""
    e = read(app)
    if not e or not e.get("port") or not e.get("token") or not pid_alive(e.get("pid")):
        return None
    return e


def apps() -> dict[str, dict]:
    """Every app of the suite known on this PC: entry + ``running`` + ``installed``."""
    out = {}
    for a in known():
        e = read(a) or {}
        cmd = e.get("cmd") or default_cmd(a)
        out[a] = {"app": a, "name": NAMES.get(a) or str(e.get("name") or a), "version": e.get("version", ""),
                  "running": running(a) is not None, "installed": bool(cmd),
                  "capabilities": list(e.get("capabilities") or [])}
    return out


def can(app: str, intent: str) -> bool:
    e = read(app)
    return bool(e) and intent in (e.get("capabilities") or [])


def default_cmd(app: str) -> list[str] | None:
    """Where the Setup installs the app (per user), when it never wrote its entry."""
    if sys.platform != "win32":
        return None
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    if app not in NAMES:
        return None
    names = (NAMES[app], *OLD_NAMES.get(app, ()))
    for folder in names:
        for name in names:
            for base in (Path(local) / "Programs" / folder, Path(os.environ.get("ProgramFiles", "C:/Program Files")) / folder):
                exe = base / f"{name}.exe"
                if exe.is_file():
                    return [str(exe)]
    return None


def own_cmd() -> list[str]:
    """How to start this very process again (installed exe, or the source copy)."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    main = sys.modules.get("__main__")
    spec = getattr(main, "__spec__", None)
    if spec is not None and spec.name and spec.name != "__main__":
        return [sys.executable, "-m", spec.name.removesuffix(".__main__")]
    f = getattr(main, "__file__", None)
    return [sys.executable, str(Path(f).resolve())] if f else []


# ------------------------------------------------------------------ server side
class Endpoint:
    """The suite door of one app: a tiny local HTTP server plus its registry entry."""

    def __init__(self, app: str, version: str, handlers: dict[str, Handler], *, cmd: list[str] | None = None,
                 cwd: str | None = None):
        self.app, self.version = app, version
        self.handlers = dict(handlers)
        self.handlers.setdefault("app.ping", lambda p, s: {"app": app, "version": version})
        self.cmd = cmd if cmd is not None else own_cmd()
        self.cwd = cwd if cwd is not None else (None if getattr(sys, "frozen", False) else os.getcwd())
        self.token = secrets.token_urlsafe(24)
        self.port = 0
        self.extra: dict = {}
        self._lock = threading.Lock()
        self._srv: ThreadingHTTPServer | None = None

    def capabilities(self) -> list[str]:
        return sorted(self.handlers)

    def handle(self, intent: str, payload: dict, sender: str) -> tuple[int, dict]:
        fn = self.handlers.get(intent)
        if fn is None:
            return 404, {"ok": False, "error": "unknown_intent"}
        try:
            res = fn(payload if isinstance(payload, dict) else {}, sender or "")
        except SuiteError as e:
            return 400, {"ok": False, "error": e.code, "detail": e.detail}
        except Exception as e:  # noqa: BLE001
            return 500, {"ok": False, "error": "failed", "detail": str(e)}
        res = dict(res or {})
        res.setdefault("ok", True)
        return 200, res

    def start(self) -> "Endpoint":
        ep = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # quiet
                pass

            def _reply(self, code: int, data: dict):
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = -1
                if n <= 0 or n > MAX_BODY:
                    self.close_connection = True
                    return self._reply(400, {"ok": False, "error": "bad_request"})
                # the body is always read first: answering before it would make Windows reset the connection
                raw = self.rfile.read(n)
                # a web page cannot use this door: no Origin allowed, token required
                if self.headers.get("Origin") or not hmac.compare_digest(
                        self.headers.get("X-Suite-Token", ""), ep.token):
                    return self._reply(403, {"ok": False, "error": "refused"})
                if self.path != "/suite/intent":
                    return self._reply(404, {"ok": False, "error": "not_found"})
                try:
                    msg = json.loads(raw.decode("utf-8"))
                except ValueError:
                    return self._reply(400, {"ok": False, "error": "bad_request"})
                if not isinstance(msg, dict) or not isinstance(msg.get("intent"), str):
                    return self._reply(400, {"ok": False, "error": "bad_request"})
                code, res = ep.handle(msg["intent"], msg.get("payload") or {}, str(msg.get("from") or ""))
                self._reply(code, res)

            def do_GET(self):
                self._reply(405, {"ok": False, "error": "post_only"})

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self._srv.daemon_threads = True
        self.port = self._srv.server_address[1]
        threading.Thread(target=self._srv.serve_forever, name=f"suite-{self.app}", daemon=True).start()
        self.publish()
        return self

    def update(self, **fields) -> None:
        """Change the optional fields of the entry (``recent``, ``actions``, ``protected``); never raises."""
        if all(self.extra.get(k) == v for k, v in fields.items()):
            return
        self.extra.update(fields)
        if self._srv is not None:
            try:
                self.publish()
            except OSError:
                pass

    def publish(self) -> None:
        with self._lock:
            self._publish()

    def _publish(self) -> None:
        _write(self.app, {**self.extra, "protocol": PROTOCOL, "app": self.app, "name": NAMES.get(self.app, self.app), "version": self.version,
                          "pid": os.getpid(), "port": self.port, "token": self.token, "cmd": self.cmd,
                          "cwd": self.cwd, "capabilities": self.capabilities(), "since": time.time()})

    def stop(self) -> None:
        if self._srv is not None:
            self._srv.shutdown()
            self._srv.server_close()
            self._srv = None
        e = read(self.app)
        if e and e.get("pid") == os.getpid():      # another copy may have taken over meanwhile
            e.update(pid=0, port=0, token="")
            try:
                _write(self.app, e)
            except OSError:
                pass


# ------------------------------------------------------------------ client side
def _post(entry: dict, intent: str, payload: dict, sender: str, timeout: float) -> dict:
    raw = json.dumps({"intent": intent, "payload": payload or {}, "from": sender}).encode("utf-8")
    req = urllib.request.Request(f"http://127.0.0.1:{entry['port']}/suite/intent", data=raw, method="POST",
                                 headers={"Content-Type": "application/json", "X-Suite-Token": entry["token"]})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # never through a proxy
    try:
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            data = json.loads(e.read().decode("utf-8"))
        except ValueError:
            data = {}
        raise SuiteError(data.get("error") or "failed", data.get("detail", "")) from None
    except (OSError, ValueError) as e:
        raise SuiteError("unreachable", str(e)) from None


def launch(app: str, args: list[str] | None = None) -> bool:
    """Start ``app`` (closed) the way it was last started, or from its Setup folder."""
    e = read(app) or {}
    cmd = e.get("cmd") or default_cmd(app)
    if not cmd:
        return False
    cwd = e.get("cwd") if e.get("cwd") and Path(e["cwd"]).is_dir() else None
    flags = 0
    if sys.platform == "win32":
        flags = 0x00000008 | 0x00000200          # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(list(cmd) + list(args or []), cwd=cwd, creationflags=flags, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    return True


def send(app: str, intent: str, payload: dict | None = None, *, sender: str = "", launch_if_closed: bool = True,
         wait: float = 40.0, timeout: float = 10.0, _sleep=time.sleep, _clock=time.monotonic) -> dict:
    """Ask ``app`` to do ``intent``. Starts it if needed. Returns its answer or raises SuiteError."""
    entry = running(app)
    if entry is None:
        if not launch_if_closed:
            raise SuiteError("not_running", app)
        if not launch(app, BACKGROUND.get(app)):
            raise SuiteError("not_installed", app)
        end = _clock() + wait
        while entry is None:
            if _clock() > end:
                raise SuiteError("start_failed", app)
            _sleep(0.25)
            entry = running(app)
    res = _post(entry, intent, payload or {}, sender, timeout)
    if not res.get("ok", False):
        raise SuiteError(res.get("error") or "failed", res.get("detail", ""))
    return res


def send_async(app: str, intent: str, payload: dict | None = None, *, sender: str = "",
               done: Callable[[dict | None, SuiteError | None], None] | None = None, **kw) -> None:
    """``send`` in a background thread (starting another app takes seconds)."""
    def run():
        try:
            res, err = send(app, intent, payload, sender=sender, **kw), None
        except SuiteError as e:
            res, err = None, e
        if done:
            done(res, err)
    threading.Thread(target=run, name=f"suite-send-{app}", daemon=True).start()


def broadcast(intent: str, payload: dict | None = None, *, sender: str = "", timeout: float = 3.0) -> dict[str, dict]:
    """Tell every running app that handles ``intent`` (never starts anyone). {app: answer or {ok: False}}."""
    out = {}
    for a in known():
        if a == sender or not can(a, intent):
            continue
        e = running(a)
        if e is None:
            continue
        try:
            out[a] = _post(e, intent, payload or {}, sender, timeout)
        except SuiteError as err:
            out[a] = {"ok": False, "error": err.code}
    return out


def same_path(a: str | os.PathLike, b: str | os.PathLike) -> bool:
    """Same file or folder (case-insensitive on Windows, slashes ignored)."""
    pa, pb = os.path.normpath(os.path.abspath(str(a))), os.path.normpath(os.path.abspath(str(b)))
    return os.path.normcase(pa) == os.path.normcase(pb)


def inside(path: str | os.PathLike, folder: str | os.PathLike) -> bool:
    """``path`` is ``folder`` or something in it."""
    p = os.path.normcase(os.path.normpath(os.path.abspath(str(path))))
    f = os.path.normcase(os.path.normpath(os.path.abspath(str(folder))))
    return p == f or p.startswith(f.rstrip("\\/") + os.sep)


# ------------------------------------------------------------------ optional registry fields (Atrium home)
def recents(app: str) -> list[dict]:
    """The app's recent items ``[{path, title, at}]`` from its registry entry; absent or garbage -> []."""
    e = read(app) if _ID.fullmatch(app) else None
    items = (e or {}).get("recent")
    if not isinstance(items, list):
        return []
    return [{"path": i["path"], "title": i.get("title") if isinstance(i.get("title"), str) else "",
             "at": i.get("at")}
            for i in items if isinstance(i, dict) and isinstance(i.get("path"), str) and i["path"]]


def actions(app: str) -> list[dict]:
    """The app's quick actions ``[{name, label: {it, en}}]`` from its registry entry; absent or garbage -> []."""
    e = read(app) if _ID.fullmatch(app) else None
    items = (e or {}).get("actions")
    if not isinstance(items, list):
        return []
    out = []
    for i in items:
        if not (isinstance(i, dict) and isinstance(i.get("name"), str) and i["name"]):
            continue
        lab = i.get("label")
        lab = {k: v for k, v in lab.items() if k in ("it", "en") and isinstance(v, str)} if isinstance(lab, dict) else {}
        out.append({"name": i["name"], "label": lab})
    return out
