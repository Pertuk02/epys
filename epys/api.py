"""Metodi chiamati dalla pagina (js_api di pywebview). Ogni metodo restituisce un dict JSON."""
from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import threading
import webbrowser
from email import message_from_bytes, policy
from pathlib import Path

from epys import mime, oauth, paths
from epys.avatars import Avatars, PeopleSync
from epys.organizer import Analyzer, Backups, OrgStore, Views
from epys import rules
from epys.providers.base import AuthRevoked, Offline, ProviderError
from epys.providers.gmail import GmailProvider
from epys.providers.imap import ImapProvider
from epys.secrets import Secrets
from epys.settings import Settings
from epys.store import MailStore
from epys.sync import SyncHub
from epys.version import AUTH_DOMAIN, HOMEPAGE, PRIVACY, VERSION

log = logging.getLogger("epys")
COLORS = ["#f2a33c", "#4a9be0", "#3fb07d", "#c86ad8", "#e0b84a", "#4ac7c0", "#e05a7a", "#8a8fe0"]
GOOGLE_CLIENT = "google_client.json"


def _ok(**kw) -> dict:
    return {"ok": True, **kw}


def _err(code: str, detail: str = "") -> dict:
    return {"ok": False, "code": code, "detail": detail}


def _guard(fn):
    def wrap(self, *a, **kw):
        try:
            return fn(self, *a, **kw)
        except AuthRevoked as e:
            return _err("auth", str(e))
        except Offline as e:
            return _err("offline", str(e))
        except (ProviderError, oauth.OAuthError, ValueError, OSError) as e:
            log.warning("%s: %s", fn.__name__, e)
            return _err(getattr(e, "code", "error"), str(e))
        except Exception as e:  # noqa: BLE001
            log.exception("%s", fn.__name__)
            return _err("error", str(e))
    wrap.__name__ = fn.__name__
    return wrap


class Api:
    _imap_connect = None            # i test lo sostituiscono con un server finto
    _open_url = staticmethod(webbrowser.open)

    def __init__(self):
        self._window = None
        self._ctl = None
        self._closing = threading.Lock()
        self._settings = Settings(paths.data_dir() / "settings.json")
        self._secrets = Secrets.for_platform()
        self._store = MailStore(paths.data_dir() / "posta.db")
        self._hub = SyncHub(self._store, self._notify, self._provider)
        self._shown: set[int] = set()
        self._avatars = Avatars(paths.cache_dir() / "loghi", self._notify, enabled=lambda: bool(self._settings.get("sender_pics")))
        self._org = OrgStore(paths.data_dir() / "organizzazione.db")
        self._views = Views(self._store, self._org, self._me)
        self._analyzer = Analyzer(self._store, self._org, self._me, self._notify)
        self._backups = Backups(self._org, lambda: str(self._settings.get("backup_dir") or ""), self._notify)
        self._people = PeopleSync(self._avatars, self._google_accounts,
                                  on_status=lambda aid, st: self._notify("photos_status", {"account": aid, "status": st}))

    # ------------------------------------------------------------ collegamenti con la finestra
    def attach(self, window):
        self._window = window

    def _me(self) -> set[str]:
        return {a["address"].lower() for a in self._store.accounts()}

    def _notify(self, kind: str, data: dict) -> None:
        if kind == "mail_changed" and getattr(self, "_analyzer", None):
            self._analyzer.poke()
        if self._window:
            try:
                self._window.evaluate_js(f"window.Epys && Epys.on({json.dumps(kind)}, {json.dumps(data)})")
            except Exception:  # noqa: BLE001
                pass

    def js_log(self, level, msg):
        log.log(logging.ERROR if level == "error" else logging.INFO, "JS: %s", str(msg)[:2000])
        return True

    # ------------------------------------------------------------ finestra
    def win_minimize(self):
        self._window.minimize()

    def win_toggle_max(self):
        return self._ctl.toggle_max()

    def begin_resize(self, edge, x, y, w, h):
        return self._ctl.begin_resize(edge, x, y, w, h)

    def resize_by(self, dx, dy):
        self._ctl.resize_by(dx, dy)

    def end_resize(self):
        self._ctl.end_resize()

    def win_close(self):
        threading.Thread(target=self.request_close, daemon=True).start()

    def request_close(self, force_quit=False):
        if not self._closing.acquire(blocking=False):
            return
        self.shutdown()
        if self._ctl:
            self._ctl.quit()

    # ------------------------------------------------------------ ciclo di vita
    def start_sync(self) -> None:
        threading.Thread(target=self._hub.start_all, daemon=True).start()
        self._people.start()
        self._analyzer.start()
        self._backups.start()

    def _google_accounts(self):
        return [(a["id"], a["address"], self._token_getter(a["id"])) for a in self._store.accounts()
                if a["kind"] == "gmail_api" and a["state"] != "reconnect"]

    def shutdown(self) -> None:
        self._analyzer.stop()
        self._backups.stop_ev.set()
        self._hub.stop_all()

    # ------------------------------------------------------------ fornitori
    def _client(self) -> oauth.Client:
        return oauth.load_client(paths.data_dir() / GOOGLE_CLIENT)

    def _tokens_key(self, account_id: int) -> str:
        return f"acc/{account_id}/tokens"

    def _token_getter(self, account_id: int):
        lock = threading.Lock()

        def get(force: bool = False) -> str:
            with lock:
                raw = self._secrets.get(self._tokens_key(account_id))
                if not raw:
                    raise AuthRevoked("Accesso Google mancante.")
                t = oauth.Tokens.from_json(raw)
                if force or not t.valid():
                    t = oauth.refresh(self._client(), t.refresh)
                    self._secrets.put(self._tokens_key(account_id), t.to_json())
                return t.access
        return get

    def _provider(self, acc: dict):
        limit = int(self._settings.get("initial_limit") or 1000)
        if acc["kind"] == "gmail_api":
            return GmailProvider(self._token_getter(acc["id"]), limit=limit)
        cfg = acc["config"]
        key = f"acc/{acc['id']}/password"

        def password():
            p = self._secrets.get(key)
            if not p:
                raise AuthRevoked("Password mancante.")
            return p
        return ImapProvider(cfg.get("host", "imap.gmail.com"), int(cfg.get("port", 993)), cfg.get("user") or acc["address"],
                            password, gmail=acc["kind"] == "gmail_imap", limit=limit, connect=self._imap_connect)

    def _next_color(self) -> str:
        used = {a["color"] for a in self._store.accounts()}
        return next((c for c in COLORS if c not in used), COLORS[len(used) % len(COLORS)])

    # ------------------------------------------------------------ stato
    def _accounts(self) -> list[dict]:
        out = []
        for a in self._store.accounts():
            a = dict(a)
            a.pop("config", None)
            a["folders"] = self._store.folder_list(a["id"])
            a["photo"] = self._avatars.own_photo(a["address"]) if self._settings.get("sender_pics") else ""
            a["photos"] = self._avatars.status.get(a["id"], "")
            out.append(a)
        return out

    def state(self):
        return _ok(version=VERSION, settings=dict(self._settings), max=bool(self._ctl and self._ctl.is_maximized()),
                   accounts=self._accounts(), google_client=(paths.data_dir() / GOOGLE_CLIENT).is_file(),
                   pages={"home": HOMEPAGE, "privacy": PRIVACY, "domain": AUTH_DOMAIN})

    def accounts(self):
        return _ok(accounts=self._accounts())

    def set(self, key, value):
        self._settings.save({key: value})
        if key == "sender_pics" and value:
            self._people.now()
        return _ok(settings=dict(self._settings))

    # ------------------------------------------------------------ account
    def pick_client_json(self):
        import webview
        got = self._window.create_file_dialog(webview.OPEN_DIALOG, file_types=("JSON (*.json)",))
        if not got:
            return _err("cancelled")
        return self.use_client_json(got[0])

    @_guard
    def use_client_json(self, path):
        oauth.load_client(path)                      # controlla che sia un client "App desktop"
        shutil.copyfile(path, paths.data_dir() / GOOGLE_CLIENT)
        return _ok()

    def add_gmail_google(self, account_id=None):
        """Apre il browser per l'accesso Google; il risultato arriva con l'evento account_added / account_error."""
        try:
            client = self._client()
        except oauth.OAuthError as e:
            return _err("no_client", e.detail)

        def run():
            try:
                t = oauth.authorize(client, open_url=self._open_url)
                existing = next((a for a in self._store.accounts()
                                 if a["kind"] == "gmail_api" and (a["id"] == account_id or a["address"] == t.email)), None)
                if existing:
                    aid = existing["id"]
                else:
                    aid = self._store.add_account("gmail_api", t.email, t.email.split("@")[0], self._next_color(), {})
                self._secrets.put(self._tokens_key(aid), t.to_json())
                self._store.set_account_state(aid, "ok")
                self._hub.add(aid)
                self._people.last.pop(aid, None)
                self._people.now()
                self._notify("account_added", {"id": aid, "address": t.email})
            except Exception as e:  # noqa: BLE001
                log.warning("accesso Google non riuscito: %s", e)
                self._notify("account_error", {"code": getattr(e, "code", "error"), "detail": str(e)})
        threading.Thread(target=run, daemon=True).start()
        return _ok(pending=True)

    @_guard
    def add_imap(self, address, password, host="", port=993, user="", kind="imap", account_id=None):
        address = (address or "").strip().lower()
        if "@" not in address or not password:
            return _err("missing", "Indirizzo e password sono necessari.")
        if kind == "gmail_imap":
            host, port, user = "imap.gmail.com", 993, address
        if not host:
            return _err("missing", "Server IMAP mancante.")
        cfg = {"host": host.strip(), "port": int(port or 993), "user": (user or address).strip()}
        probe = ImapProvider(cfg["host"], cfg["port"], cfg["user"], lambda: password, gmail=kind == "gmail_imap",
                             connect=self._imap_connect)
        try:
            probe.folders()                            # accesso verificato prima di salvare
        finally:
            probe.close()
        if account_id:
            aid = int(account_id)
            self._store.update_account(aid, config=cfg)
        else:
            aid = self._store.add_account(kind, address, address.split("@")[0], self._next_color(), cfg)
        self._secrets.put(f"acc/{aid}/password", password)
        self._store.set_account_state(aid, "ok")
        self._hub.add(aid)
        return _ok(id=aid)

    @_guard
    def reconnect(self, account_id, password=None):
        acc = self._store.account(int(account_id))
        if not acc:
            return _err("not_found")
        if acc["kind"] == "gmail_api":
            return self.add_gmail_google(account_id=acc["id"])
        return self.add_imap(acc["address"], password, acc["config"].get("host", ""), acc["config"].get("port", 993),
                             acc["config"].get("user", ""), acc["kind"], account_id=acc["id"])

    @_guard
    def remove_account(self, account_id):
        aid = int(account_id)
        self._hub.remove(aid)
        self._store.remove_account(aid)
        for k in (self._tokens_key(aid), f"acc/{aid}/password"):
            self._secrets.delete(k)
        return _ok()

    @_guard
    def rename_account(self, account_id, name, color=None):
        self._store.update_account(int(account_id), name=str(name)[:60], **({"color": color} if color else {}))
        return _ok()

    def copy_text(self, text):
        """Copia negli appunti (i link da incollare in Google Cloud)."""
        try:
            import subprocess
            subprocess.run(["clip"], input=str(text).encode("utf-16-le"), check=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return _ok()
        except Exception as e:  # noqa: BLE001
            return _err("error", str(e))

    def sync_now(self, account_id=None):
        self._hub.now(int(account_id) if account_id is not None else None)
        return _ok()

    # ------------------------------------------------------------ posta
    @_guard
    def messages(self, account_id=None, folder=None, before=None, filter=None):
        b = (float(before[0]), int(before[1])) if before else None
        cats, unknown = {"main": (rules.PRINCIPALE, True), "people": (rules.PERSONE, False),
                         "notif": ({"notifica"}, False), "news": ({"newsletter"}, False)}.get(filter or "", (None, False))
        rows = self._store.conversations(int(account_id) if account_id not in (None, "") else None, folder or None, 200, b,
                                         cats=cats, with_unknown=unknown)
        return _ok(items=rows)

    @_guard
    def conversation(self, message_id):
        """Le email della conversazione, dalla più vecchia; aprirla la segna tutta come letta (solo in Epys)."""
        items = self._store.conversation(int(message_id))
        unread = [m["id"] for m in items if m["unread"]]
        if unread:
            self._store.mark_read_many(unread)
        for m in items:
            m["unread"] = False
        return _ok(items=items, was_unread=unread)

    def avatars(self, addrs):
        """Loghi e foto già pronti per questi indirizzi; gli altri arrivano con l'evento "avatars"."""
        try:
            return _ok(map=self._avatars.lookup(list(addrs or [])[:500]))
        except Exception as e:  # noqa: BLE001
            log.warning("avatars: %s", e)
            return _ok(map={})

    @_guard
    def search(self, q):
        return _ok(items=self._store.search(str(q or "")[:300]))

    def _html(self, m: dict, show: bool) -> tuple[str, bool]:
        if not m["html"]:
            return mime.plain_html(m["text"]), False
        h = m["html"]
        if "cid:" in h:
            got = self._store.raw(m["id"])
            if got:
                h = mime.inline_images(got[0], h)
        remote = mime.has_remote_images(h)
        return mime.safe_html(h, show), remote and not show

    @_guard
    def message(self, message_id, show_images=False):
        mid = int(message_id)
        m = self._store.get(mid)
        if not m:
            return _err("not_found")
        if show_images:
            self._shown.add(mid)
        show = mid in self._shown or self._settings.get("show_images") == "always"
        m["html_safe"], m["images_blocked"] = self._html(m, show)
        c = self._store.cats_for([mid]).get(mid)
        m["cat"], m["cert"], m["rule"] = c if c else ("", "", "")
        m["projects"] = self._views.projects_of(mid)
        m.pop("html", None)
        if m["unread"]:
            self._store.mark_read(mid)                  # solo in Epys: in questa tappa niente modifiche al provider
        return _ok(message=m)

    @_guard
    def open_link(self, url):
        u = str(url or "").strip()
        if not u.lower().startswith(("http://", "https://", "mailto:")):
            return _err("blocked", "Link non consentito.")
        self._open_url(u)
        return _ok()

    def _attachment_bytes(self, att_id: int) -> tuple[str, bytes]:
        a = self._store.attachment(att_id)
        if not a:
            raise ValueError("Allegato non trovato.")
        got = self._store.raw(a["message"])
        raw = got[0] if got else b""
        if not got or got[1]:                          # grezzo troppo grande, non conservato: si scarica ora
            m = self._store.get(a["message"])
            acc = self._store.account(m["account"])
            raw = self._provider(acc).fetch_raw(m["pid"])
        msg = message_from_bytes(raw, policy=policy.default)
        parts = [p for p in msg.walk() if not p.is_multipart() and (p.get_filename() or (p.get_content_disposition() or "") in ("attachment", "inline"))
                 and not (p.get_content_type().startswith("text/") and not p.get_filename())]
        named = [p for p in parts if (p.get_filename() or "(senza nome)") == a["name"]]
        part = named[0] if named else (parts[a["idx"]] if a["idx"] < len(parts) else None)
        if part is None:
            raise ValueError("Allegato non trovato nel messaggio.")
        return a["name"], part.get_payload(decode=True) or b""

    @_guard
    def save_attachment(self, att_id):
        import webview
        name, data = self._attachment_bytes(int(att_id))
        got = self._window.create_file_dialog(webview.SAVE_DIALOG, save_filename=_safe_name(name))
        if not got:
            return _err("cancelled")
        dest = got if isinstance(got, str) else got[0]
        Path(dest).write_bytes(data)
        return _ok(path=dest)

    @_guard
    def open_attachment(self, att_id):
        name, data = self._attachment_bytes(int(att_id))
        d = paths.cache_dir() / "allegati" / str(int(att_id))
        d.mkdir(parents=True, exist_ok=True)
        f = d / _safe_name(name)
        f.write_bytes(data)
        if sys.platform == "win32":
            os.startfile(str(f))  # noqa: S606 - apre con il programma predefinito (Folio per i PDF)
        return _ok(path=str(f))


    # ------------------------------------------------------------ tappa 2: organizzazione
    @_guard
    def today(self):
        return _ok(**self._views.today())

    @_guard
    def todo(self, key, state, days=None):
        until = 0.0
        if state == "snooze":
            from datetime import datetime, timedelta
            start = datetime.now().replace(hour=7, minute=0, second=0, microsecond=0)
            until = (start + timedelta(days=int(days or 1))).timestamp()
        self._org.set_todo(str(key), state or None, until)
        return _ok()

    @_guard
    def correct(self, message_id, cat, scope="one"):
        """Cambia il tipo di un'email. scope: one (solo questa), sender, domain (regola per le prossime)."""
        mid = int(message_id)
        if cat not in rules.CATS:
            return _err("bad_cat")
        m = self._store.get(mid)
        ref = self._store.ref(mid)
        if not m or not ref:
            return _err("not_found")
        if scope == "one":
            self._org.set_override(ref[0], ref[1], cat)
            self._store.set_category([mid], cat, "certa", "Tua correzione su questa email")
            n = 1
        else:
            field = "sender" if scope == "sender" else "domain"
            value = m["from_addr"].lower() if field == "sender" else m["from_addr"].lower().split("@")[-1]
            if field == "domain" and value in rules.PRIVATI:
                return _err("private_domain", "Per gli indirizzi personali la regola vale solo per il mittente.")
            self._org.add_rule(field, value, cat)
            me = self._me()
            ids = self._store.ids_where(field, value)
            label = {"sender": "mittente", "domain": "dominio"}[field]
            overrides = self._org.overrides()
            keep = []
            for i in ids:
                r = self._store.ref(i)
                g = self._store.get(i)
                if not r or not g or (r[0], r[1]) in overrides or g["from_addr"].lower() in me:
                    continue
                keep.append(i)
            self._store.set_category(keep, cat, "certa", f"Tua regola: {label} «{value}»")
            n = len(keep)
        self._notify("org_changed", {"corrected": n})
        return _ok(changed=n)

    @_guard
    def rules_list(self):
        return _ok(rules=self._org.rules())

    @_guard
    def rule_delete(self, rule_id):
        r = self._org.delete_rule(int(rule_id))
        if r:
            self._store.invalidate_analysis(self._store.ids_where(r["field"], r["value"]))
            self._analyzer.poke()
        return _ok()

    @_guard
    def people(self, q=""):
        return _ok(items=self._views.people(str(q or "")))

    @_guard
    def person(self, addr):
        p = self._views.person(str(addr))
        return _ok(person=p) if p else _err("not_found")

    @_guard
    def projects(self):
        got = self._views.projects()
        for p in got["active"]:
            p.pop("ids", None)
        return _ok(**got)

    @_guard
    def project(self, project_id):
        p = self._views.project(int(project_id))
        return _ok(project=p) if p else _err("not_found")

    @_guard
    def project_confirm(self, kind, key, name=""):
        return _ok(id=self._org.add_project(kind, key, name or key, "active"))

    @_guard
    def project_dismiss(self, kind, key):
        self._org.add_project(kind, key, key, "dismissed")
        return _ok()

    @_guard
    def project_new(self, name):
        name = str(name or "").strip()
        if not name:
            return _err("missing", "Serve un nome.")
        import secrets as _s
        return _ok(id=self._org.add_project("manual", _s.token_hex(6), name, "active"))

    @_guard
    def project_rename(self, project_id, name):
        self._org.rename_project(int(project_id), str(name or ""))
        return _ok()

    @_guard
    def project_delete(self, project_id):
        self._org.delete_project(int(project_id))
        return _ok()

    @_guard
    def project_assign(self, message_id, project_id, on=True):
        """Aggiunge o toglie a mano un'email (tutta la sua conversazione) da una commessa."""
        pid = int(project_id)
        conv = self._store.conversation(int(message_id))
        for m in conv:
            ref = self._store.ref(m["id"])
            if ref:
                self._org.link(pid, ref[0], ref[1], None)      # si riparte dalla regola automatica
        ids = next((p["ids"] for p in self._views.projects()["active"] if p["id"] == pid), [])
        for m in conv:
            ref = self._store.ref(m["id"])
            if not ref:
                continue
            if on and m["id"] not in ids:
                self._org.link(pid, ref[0], ref[1], "manual")
            elif not on and m["id"] in ids:
                self._org.link(pid, ref[0], ref[1], "excluded")
        return _ok(projects=self._views.projects_of(int(message_id)))

    @_guard
    def docs(self, q=""):
        return _ok(items=self._views.docs(str(q or "")))

    @_guard
    def doc(self, code):
        return _ok(**self._views.doc(str(code)))

    def backup_pick(self):
        import webview
        got = self._window.create_file_dialog(webview.FOLDER_DIALOG)
        if not got:
            return _err("cancelled")
        folder = got if isinstance(got, str) else got[0]
        self._settings.save({"backup_dir": folder})
        return self.backup_now()

    @_guard
    def backup_now(self):
        r = self._backups.run()
        return _ok(**r, settings=dict(self._settings))

    def backup_info(self):
        try:
            last = json.loads(self._org.meta("last_backup", "{}"))
        except ValueError:
            last = {}
        return _ok(folder=self._settings.get("backup_dir") or "", last=last)


def _safe_name(name: str) -> str:
    keep = "".join(c if c.isalnum() or c in " ._-()" else "_" for c in (name or "allegato")).strip(" .")
    return keep[:150] or "allegato"
