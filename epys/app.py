"""Epys: finestra pywebview (cornice nativa come Kelya) + istanza unica.

Epys.exe           apre (o porta davanti quella già aperta)
Epys.exe --quit    chiede a Epys di fermare la sincronizzazione e chiudersi (Fabrica, aggiornamenti)
"""
from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
from pathlib import Path

if __package__ in (None, ""):                      # PyInstaller / "python epys/app.py"
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from epys import paths  # noqa: E402
from epys.api import Api  # noqa: E402
from epys.platform import winframe  # noqa: E402
from epys import atrium_link  # noqa: E402
from epys.version import VERSION  # noqa: E402

log = logging.getLogger("epys")
MIN_SIZE = (1000, 640)
BG_COLOR = "#101114"
_EDGES = {"n", "s", "e", "w", "ne", "nw", "se", "sw"}


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="epys")
    ap.add_argument("--quit", action="store_true")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--selftest", action="store_true", help="print {\"version\": ...} and exit (Atrium, after installing)")
    return ap.parse_args(argv)


# ------------------------------------------------------------------ single instance
def _port_file() -> Path:
    return paths.data_dir() / "instance.port"


def send_to_running(msg: str) -> bool:
    try:
        port = int(_port_file().read_text())
        with socket.create_connection(("127.0.0.1", port), timeout=0.8) as s:
            s.sendall(b"EPYS:" + msg.encode())
            s.settimeout(3)
            return s.recv(2) == b"OK"
    except Exception:  # noqa: BLE001
        return False


def resize_rect(start, edge, dx, dy, min_size=MIN_SIZE):
    x, y, w, h = start
    mw, mh = min_size
    if "e" in edge:
        w = max(mw, w + dx)
    if "s" in edge:
        h = max(mh, h + dy)
    if "w" in edge:
        nw = max(mw, w - dx)
        x, w = x + (w - nw), nw
    if "n" in edge:
        nh = max(mh, h - dy)
        y, h = y + (h - nh), nh
    return x, y, w, h


# ------------------------------------------------------------------ controller
class Controller:
    def __init__(self, api: Api):
        self.api = api
        self.window = None
        self.force = False
        self._maximized = False
        self._grip = None
        self._grip_rect = None
        api._ctl = self

    def _native(self):
        return getattr(self.window, "native", None)

    def on_maximized(self):
        self._maximized = True
        self.api._notify("maxstate", {"max": True})

    def on_restored(self):
        self._maximized = False
        self.api._notify("maxstate", {"max": self.is_maximized()})

    def is_maximized(self) -> bool:
        z = winframe.is_zoomed(self._native())
        return self._maximized if z is None else z

    def on_before_show(self):
        winframe.install(self._native(), maximize=True)

    def toggle_max(self) -> bool:
        if self.is_maximized():
            self.window.restore()
            return False
        self.window.maximize()
        return True

    def begin_resize(self, edge, x, y, w, h) -> bool:
        self._grip = None
        if self.is_maximized() or edge not in _EDGES:
            return False
        if winframe.start_resize(self._native(), edge):
            return True
        start = (int(x), int(y), max(int(w), 1), max(int(h), 1))
        self._grip, self._grip_rect = (edge, start), start
        return False

    def resize_by(self, dx, dy):
        if not self._grip:
            return
        edge, start = self._grip
        rect = resize_rect(start, edge, int(dx), int(dy))
        if rect == self._grip_rect:
            return
        prev, self._grip_rect = self._grip_rect, rect
        try:
            if rect[2:] != prev[2:]:
                self.window.resize(rect[2], rect[3])
            if rect[:2] != prev[:2]:
                self.window.move(rect[0], rect[1])
        except Exception:  # noqa: BLE001
            pass

    def end_resize(self):
        self._grip = None

    def show(self):
        w = self.window
        if not w:
            return
        try:
            w.show()
            if not self._maximized:
                w.restore()
        except Exception:  # noqa: BLE001
            pass
        if sys.platform == "win32":
            try:
                import ctypes
                hwnd = winframe._hwnd(self._native())
                if hwnd:
                    ctypes.windll.user32.ShowWindow(hwnd, 9 if not self.is_maximized() else 3)
                    ctypes.windll.user32.SetForegroundWindow(hwnd)
            except Exception:  # noqa: BLE001
                pass

    def on_closing(self):
        """Alt+F4 / barra delle applicazioni: stessa strada del pulsante X."""
        if self.force:
            return True
        threading.Thread(target=self.api.request_close, daemon=True).start()
        return False

    def quit(self):
        self.force = True
        try:
            _port_file().unlink(missing_ok=True)
        except OSError:
            pass
        try:
            self.window.destroy()
        except Exception:  # noqa: BLE001
            os._exit(0)


def serve_instance(ctl: Controller):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    _port_file().write_text(str(srv.getsockname()[1]))

    def loop():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            with c:
                msg = c.recv(256).decode(errors="ignore")
                if not msg.startswith("EPYS:"):
                    continue
                c.sendall(b"OK")
                if msg[5:] == "quit":
                    threading.Thread(target=ctl.api.request_close, kwargs={"force_quit": True}, daemon=True).start()
                    continue
                ctl.show()
    threading.Thread(target=loop, daemon=True).start()


def main(argv=None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.selftest:
        atrium_link.print_selftest(VERSION)
        return 0
    logging.basicConfig(filename=str(paths.log_dir() / "epys.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if args.quit:
        send_to_running("quit")
        return 0
    if send_to_running("show"):
        return 0

    import webview

    api = Api()
    ctl = Controller(api)
    web = paths.app_root() / "epys" / "web" / "index.html"
    ctl.window = webview.create_window(
        "Epys", str(web), js_api=api, width=1360, height=860, min_size=MIN_SIZE,
        frameless=False, easy_drag=False, background_color=BG_COLOR, text_select=True)
    api.attach(ctl.window)
    ev = ctl.window.events
    ev.closing += ctl.on_closing
    ev.before_show += ctl.on_before_show
    for name, h in (("maximized", ctl.on_maximized), ("restored", ctl.on_restored)):
        e = getattr(ev, name, None)
        if e is not None:
            e += h
    serve_instance(ctl)
    from epys import suite
    try:
        door = suite.Endpoint("epys", VERSION, {
            "app.show": lambda p, s: (threading.Thread(target=ctl.show, daemon=True).start(), {})[1]}).start()
    except Exception:  # noqa: BLE001
        log.exception("porta della suite non aperta")
        door = None
    api.start_sync()                                  # in background: la finestra si apre subito
    log.info("Epys %s avviata", VERSION)
    # una porta tutta sua: con la 42001 fissa di pywebview si aprirebbe la pagina di un'altra app della suite
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    webview.start(debug=args.debug, private_mode=False, storage_path=str(paths.sub("webview")), http_port=port)
    api.shutdown()
    if door is not None:
        door.stop()
    try:
        _port_file().unlink(missing_ok=True)
    except OSError:
        pass
    return 0


def _exit_now(code: int) -> None:
    """Uscita garantita. Le scritture su posta.db sono transazioni già chiuse a questo punto; senza questo, un
    download in corso (thread di rete in attesa di Google) può tenere vivo il processo per minuti e Fabrica
    crede che Epys non si sia chiuso."""
    logging.shutdown()
    os._exit(code)


if __name__ == "__main__":
    _exit_now(main() or 0)
