"""Loghi e foto dei mittenti.

Per ogni indirizzo, in quest'ordine:
1. la foto di una persona: la tua (account Google) o di un tuo contatto Google (People API);
2. il logo dell'azienda del mittente: quello ufficiale per le email (BIMI, lo stesso che usa Gmail) o, se manca,
   l'icona del suo sito;
3. niente: la pagina mostra l'iniziale su un cerchio colorato.

Gli indirizzi personali (gmail.com, libero.it, …) non hanno logo: sarebbe quello del servizio per tutti.
Tutto si scarica una volta sola e resta in una cartella; le richieste di loghi vanno solo al sito del mittente
(e al DNS del sistema per BIMI). Le foto dei contatti vengono dai server di Google, che le ha già.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import queue
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

log = logging.getLogger("epys")

PERSONAL = {
    "gmail.com", "googlemail.com", "outlook.com", "outlook.it", "hotmail.com", "hotmail.it", "live.com", "live.it",
    "msn.com", "yahoo.com", "yahoo.it", "ymail.com", "icloud.com", "me.com", "mac.com", "aol.com", "libero.it",
    "virgilio.it", "tiscali.it", "alice.it", "tim.it", "tin.it", "email.it", "inwind.it", "fastwebnet.it",
    "gmx.com", "gmx.it", "gmx.de", "gmx.net", "web.de", "proton.me", "protonmail.com", "pm.me", "yandex.com",
    "yandex.ru", "mail.ru", "zoho.com", "tutanota.com", "tuta.io", "hey.com", "pec.it", "legalmail.it",
    "postecert.it", "arubapec.it", "pec.aruba.it",
}
SECOND_LEVEL = {"co", "com", "ac", "gov", "edu", "org", "net", "or", "ne", "go"}
LOGO_OK_DAYS, LOGO_NONE_DAYS = 60, 14
IMG_MAX, PAGE_MAX = 200_000, 600_000
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
LOGO_V = 2              # cambiandolo si riprovano i domini rimasti senza logo


def org_domain(domain: str) -> str:
    """accounts.google.com -> google.com; mail.ateneo.ac.uk -> ateneo.ac.uk."""
    parts = domain.lower().strip(".").split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in SECOND_LEVEL:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def is_personal(domain: str) -> bool:
    d = domain.lower()
    return d in PERSONAL or org_domain(d) in PERSONAL or d.endswith(".pec.it")


def sniff(data: bytes) -> str | None:
    """Tipo dell'immagine dai primi byte; None se non è un'immagine che la pagina sa mostrare."""
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] == b"\x00\x00\x01\x00":
        return "image/x-icon"
    head = data[:600].lstrip().lower()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in data[:2000].lower()):
        return "image/svg+xml"
    return None


def ico_size(data: bytes) -> int:
    """Lato più grande tra le immagini di un .ico (0 nel file vuol dire 256)."""
    try:
        n = int.from_bytes(data[4:6], "little")
        return max((data[6 + 16 * i] or 256) for i in range(min(n, 32)))
    except (IndexError, ValueError):
        return 0


def http_get(url: str, limit: int, headers: dict | None = None, timeout: float = 6) -> tuple[str, str, bytes]:
    """(url finale, content-type, byte) — solo https, al massimo `limit` byte."""
    if not url.lower().startswith("https://"):
        raise ValueError("solo https")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,image/*,*/*;q=0.8",
                                              "Accept-Language": "it-IT,it;q=0.9,en;q=0.8", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if not r.geturl().lower().startswith("https://"):
            raise ValueError("redirect non https")
        data = r.read(limit + 1)
        if len(data) > limit:
            raise ValueError("troppo grande")
        return r.geturl(), r.headers.get("Content-Type", ""), data


def txt_lookup(name: str) -> list[str]:
    """Record TXT con il DNS del sistema (nslookup c'è su ogni Windows): nessun servizio esterno."""
    try:
        out = subprocess.run(["nslookup", "-type=TXT", name], capture_output=True, timeout=6,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    text = out.decode("utf-8", "replace")
    recs = []
    for block in re.findall(r'((?:"[^"]*"\s*)+)', text):
        recs.append("".join(re.findall(r'"([^"]*)"', block)))
    return recs


_LINK = re.compile(r"<link\b[^>]*>", re.I)
_ATTR = re.compile(r'([a-zA-Z-]+)\s*=\s*("[^"]*"|\'[^\']*\'|[^\s>]+)')


def icon_candidates(page: str, base: str) -> list[str]:
    """Icone dichiarate da una pagina, dalla migliore: apple-touch-icon, poi icon per dimensione, poi le altre."""
    found = []
    for tag in _LINK.findall(page[:PAGE_MAX]):
        attrs = {k.lower(): v.strip("\"'") for k, v in _ATTR.findall(tag)}
        rel, href = attrs.get("rel", "").lower(), attrs.get("href", "")
        if not href or "icon" not in rel or "mask-icon" in rel:
            continue
        sizes = [int(x) for x in re.findall(r"(\d+)x\d+", attrs.get("sizes", ""))]
        size = max(sizes) if sizes else (180 if "apple-touch" in rel else 32 if href.lower().endswith(".svg") else 16)
        score = (2 if "apple-touch" in rel else 1, min(size, 256))
        found.append((score, urllib.parse.urljoin(base, href)))
    found.sort(key=lambda x: x[0], reverse=True)
    out = []
    for _, u in found:
        if u.lower().startswith("https://") and u not in out:
            out.append(u)
    return out


def bigger_photo(url: str) -> str:
    """Le foto di Google finiscono con =s100: si chiede la versione da 128 px, ritagliata."""
    return re.sub(r"=s\d+(-c)?$", "", url) + "=s128-c"


class Avatars:
    def __init__(self, folder: Path, notify: Callable[[str, dict], None], enabled: Callable[[], bool] = lambda: True,
                 get=None, txt=None, workers: int = 3):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.notify, self.enabled = notify, enabled
        self.get = get or http_get
        self.txt = txt or txt_lookup
        self.lock = threading.RLock()
        self.index: dict[str, dict] = self._load()
        self.mem: dict[str, str] = {}                     # chiave -> data URI
        self.pending: dict[str, set[str]] = {}           # chiave in lavorazione -> indirizzi in attesa
        self.q: queue.Queue = queue.Queue()
        self.status: dict[int, str] = {}                  # account -> stato foto ("ok", "scope", "api_off", ...)
        for _ in range(workers):
            threading.Thread(target=self._work, daemon=True, name="avatars").start()

    # ------------------------------------------------------------------ indice su disco
    def _load(self) -> dict:
        try:
            return json.loads((self.dir / "index.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        with self.lock:
            tmp = self.dir / "index.tmp"
            tmp.write_text(json.dumps(self.index), encoding="utf-8")
            tmp.replace(self.dir / "index.json")

    def _uri(self, key: str) -> str:
        """Data URI dell'immagine salvata per `key`, '' se non c'è."""
        if key in self.mem:
            return self.mem[key]
        e = self.index.get(key) or {}
        uri = ""
        if e.get("f"):
            try:
                data = (self.dir / e["f"]).read_bytes()
                uri = f"data:{e['m']};base64," + base64.b64encode(data).decode()
            except OSError:
                uri = ""
        self.mem[key] = uri
        return uri

    def _store(self, key: str, data: bytes | None, mime: str = "", **extra) -> None:
        with self.lock:
            e = {"t": time.time(), **extra}
            if data:
                name = hashlib.sha1(key.encode()).hexdigest()[:20]
                (self.dir / name).write_bytes(data)
                e.update(f=name, m=mime)
            old = self.index.get(key, {})
            if "u" in old and "u" not in e:
                e["u"] = old["u"]
            self.index[key] = e
            self.mem.pop(key, None)
        self._save()

    # ------------------------------------------------------------------ richiesta dalla pagina
    def lookup(self, addrs: list[str]) -> dict[str, dict]:
        """Per ogni indirizzo già risolto: {"u": data URI o "", "k": "photo"|"logo"|""}. Gli altri si cercano in
        background e arrivano con l'evento "avatars"."""
        if not self.enabled():
            return {}
        out = {}
        for a in {str(x or "").strip().lower() for x in addrs}:
            if "@" not in a:
                continue
            got = self._resolve(a)
            if got is not None:
                out[a] = got
        return out

    def _resolve(self, addr: str) -> dict | None:
        pk = "e:" + addr
        with self.lock:
            pe = self.index.get(pk)
        if pe and pe.get("u"):
            if pe.get("f"):
                return {"u": self._uri(pk), "k": "photo"}
            self._want(pk, addr)                           # foto nota, non ancora scaricata
            return None
        domain = addr.split("@", 1)[1]
        if is_personal(domain):
            return {"u": "", "k": ""}
        dk = "d:" + org_domain(domain)
        with self.lock:
            de = self.index.get(dk)
        if de is not None:
            age = (time.time() - de.get("t", 0)) / 86400
            if age > (LOGO_OK_DAYS if de.get("f") else LOGO_NONE_DAYS) or (not de.get("f") and de.get("v", 1) < LOGO_V):
                self._want(dk, addr)
            uri = self._uri(dk)
            return {"u": uri, "k": "logo" if uri else ""}
        self._want(dk, addr)
        return None

    def _want(self, key: str, addr: str) -> None:
        with self.lock:
            if key in self.pending:
                self.pending[key].add(addr)
                return
            self.pending[key] = {addr}
        self.q.put(key)

    def _work(self) -> None:
        while True:
            key = self.q.get()
            try:
                if key.startswith("d:"):
                    data, mime = self._fetch_logo(key[2:])
                    self._store(key, data, mime, v=LOGO_V)
                else:
                    self._fetch_photo(key)
            except Exception:  # noqa: BLE001 - un logo che non arriva non deve fermare nulla
                log.debug("avatar %s non trovato", key, exc_info=True)
                if key.startswith("d:"):
                    self._store(key, None, v=LOGO_V)
            with self.lock:
                addrs = self.pending.pop(key, set())
            if addrs and self.enabled():
                got = {a: r for a in addrs if (r := self._resolve(a)) is not None}
                if got:
                    self.notify("avatars", got)

    # ------------------------------------------------------------------ loghi
    def _image(self, url: str) -> tuple[bytes, str] | None:
        try:
            _, ctype, data = self.get(url, IMG_MAX)
        except Exception:  # noqa: BLE001
            return None
        mime = sniff(data)
        if not mime or (mime == "image/x-icon" and ico_size(data) < 16):
            return None
        return data, mime

    def _fetch_logo(self, org: str) -> tuple[bytes | None, str]:
        for name in (f"default._bimi.{org}",):
            for rec in self.txt(name):
                m = re.search(r"\bl=(https://[^;\s\"]+)", rec)
                if m and "v=BIMI1" in rec.replace(" ", ""):
                    got = self._image(m.group(1))
                    if got and got[1] == "image/svg+xml":
                        return got
        tried = set()
        for site in (f"https://{org}/", f"https://www.{org}/"):
            try:
                final, ctype, page = self.get(site, PAGE_MAX)
            except Exception:  # noqa: BLE001 - sito che rifiuta i programmi: restano le icone note (sotto)
                continue
            for u in icon_candidates(page.decode("utf-8", "replace"), final) + [urllib.parse.urljoin(final, "/favicon.ico")]:
                if u in tried:
                    continue
                tried.add(u)
                got = self._image(u)
                if got:
                    return got
            break
        for base in (f"https://{org}", f"https://www.{org}"):     # anche se la pagina non si apre
            for path in ("/apple-touch-icon.png", "/favicon.ico"):
                u = base + path
                if u not in tried:
                    tried.add(u)
                    got = self._image(u)
                    if got:
                        return got
        return None, ""

    # ------------------------------------------------------------------ foto (tu e i tuoi contatti)
    def _fetch_photo(self, key: str) -> None:
        with self.lock:
            url = (self.index.get(key) or {}).get("u")
        if not url:
            return
        got = self._image(url)
        if got and got[1] != "image/x-icon":
            self._store(key, got[0], got[1], u=url)

    def set_photos(self, photos: dict[str, str]) -> None:
        """email -> url della foto (Google). Le foto cambiate si riscaricano quando servono."""
        changed = []
        with self.lock:
            for addr, url in photos.items():
                k = "e:" + addr.lower()
                old = self.index.get(k) or {}
                if old.get("u") != url:
                    self.index[k] = {"u": url, "t": time.time()}
                    self.mem.pop(k, None)
                    changed.append(addr.lower())
        if changed:
            self._save()
            if self.enabled():
                for a in changed:
                    self._want("e:" + a, a)

    def own_photo(self, addr: str) -> str:
        """Data URI della tua foto per la barra laterale ('' se non c'è ancora)."""
        k = "e:" + addr.lower()
        with self.lock:
            e = self.index.get(k) or {}
        if e.get("f"):
            return self._uri(k)
        if e.get("u") and self.enabled():
            self._want(k, addr.lower())
        return ""


# ---------------------------------------------------------------------- People API
def _people() -> str:
    return os.environ.get("EPYS_PEOPLE_API", "https://people.googleapis.com/v1")


class PeopleError(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code


def _people_get(path: str, params: dict, token: str) -> dict:
    url = _people() + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read().decode()).get("error", {})
        except ValueError:
            err = {}
        msg = str(err.get("message", ""))
        blob = json.dumps(err)
        if e.code == 403 and ("insufficient" in msg.lower() or "SCOPE_INSUFFICIENT" in blob):
            raise PeopleError("scope", msg) from e
        if e.code == 403 and ("has not been used" in msg or "disabled" in msg or "SERVICE_DISABLED" in blob):
            raise PeopleError("api_off", msg) from e
        if e.code == 401:
            raise PeopleError("scope", msg) from e
        raise PeopleError("error", f"{e.code} {msg}") from e


def _photo_of(person: dict) -> str:
    for p in person.get("photos", []):
        if p.get("url") and not p.get("default"):
            return bigger_photo(p["url"])
    return ""


def google_photos(address: str, token: str) -> dict[str, str]:
    """email -> foto: la tua, i tuoi contatti e gli «altri contatti» (chi ti ha scritto o a cui hai scritto)."""
    out: dict[str, str] = {}
    me = _people_get("/people/me", {"personFields": "photos,emailAddresses"}, token)
    mine = _photo_of(me)
    if mine:
        out[address.lower()] = mine
        for e in me.get("emailAddresses", []):
            if e.get("value"):
                out[e["value"].lower()] = mine
    for path, params in (("/people/me/connections", {"personFields": "emailAddresses,photos", "pageSize": 1000}),
                         ("/otherContacts", {"readMask": "emailAddresses,photos", "pageSize": 1000})):
        token_page = None
        for _ in range(20):
            q = dict(params, **({"pageToken": token_page} if token_page else {}))
            try:
                r = _people_get(path, q, token)
            except PeopleError as e:
                if e.code == "scope" and path == "/otherContacts":
                    break                                   # senza «altri contatti» bastano quelli in rubrica
                raise
            for person in r.get("connections", r.get("otherContacts", [])):
                url = _photo_of(person)
                if url:
                    for e in person.get("emailAddresses", []):
                        if e.get("value") and e["value"].lower() not in out:
                            out[e["value"].lower()] = url
            token_page = r.get("nextPageToken")
            if not token_page:
                break
    return out


class PeopleSync:
    """Una volta al giorno per ogni account Google: foto tua e dei contatti nell'indice dei loghi."""

    EVERY = 24 * 3600

    def __init__(self, avatars: Avatars, accounts: Callable[[], list[tuple[int, str, Callable[[bool], str]]]],
                 on_status: Callable[[int, str], None] = lambda a, s: None):
        self.av, self.accounts, self.on_status = avatars, accounts, on_status
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.last: dict[int, float] = {}

    def start(self, delay: float = 15) -> None:
        threading.Thread(target=self._loop, args=(delay,), daemon=True, name="people").start()

    def now(self) -> None:
        self.last.clear()
        self.wake.set()

    def run_once(self) -> None:
        if not self.av.enabled():
            return
        for aid, address, token in self.accounts():
            if time.time() - self.last.get(aid, 0) < self.EVERY:
                continue
            try:
                photos = google_photos(address, token(False))
                self.av.set_photos(photos)
                status = "ok"
            except PeopleError as e:
                status = e.code
                log.info("foto dei contatti (%s): %s", address, e)
            except Exception as e:  # noqa: BLE001
                status = "error"
                log.info("foto dei contatti (%s) non lette: %s", address, e)
            # riuscito o permesso mancante (si riprova quando ricolleghi): domani. API spenta o errore: tra mezz'ora,
            # così dopo averla attivata le foto arrivano senza dover riavviare
            self.last[aid] = time.time() if status in ("ok", "scope") else time.time() - self.EVERY + 1800
            self.av.status[aid] = status
            self.on_status(aid, status)

    def _loop(self, delay: float) -> None:
        if self.stop.wait(delay):
            return
        while not self.stop.is_set():
            self.run_once()
            self.wake.wait(1800)
            self.wake.clear()
