"""Da un messaggio RFC 822 ai campi che servono a Epys, e HTML reso sicuro per la lettura.

`parse` non solleva mai per un messaggio malformato: al peggio restituisce testo vuoto.
`safe_html` ricostruisce l'HTML tenendo solo tag e attributi innocui; la Content-Security-Policy
del documento blocca comunque script, form e (salvo richiesta) immagini remote.
"""
from __future__ import annotations

import email
import email.policy
import email.utils
import hashlib
import html as _html
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser


@dataclass
class Att:
    name: str
    ctype: str
    size: int
    content_id: str = ""


@dataclass
class Parsed:
    message_id: str
    in_reply_to: list[str]
    references: list[str]
    subject: str
    from_: tuple[str, str]
    to: list[tuple[str, str]]
    cc: list[tuple[str, str]]
    date: datetime | None
    text: str
    html: str | None
    attachments: list[Att] = field(default_factory=list)
    headers: dict = field(default_factory=dict)
    ics: list[str] = field(default_factory=list)


KEEP_HEADERS = ("list-unsubscribe", "list-id", "precedence", "auto-submitted", "feedback-id", "x-campaign",
                "x-mailgun-tag", "x-sg-eid", "reply-to", "return-path")


# ------------------------------------------------------------------------------------------------ campi
def _addrs(value) -> list[tuple[str, str]]:
    if not value:
        return []
    try:
        pairs = email.utils.getaddresses([str(value)])
    except Exception:  # noqa: BLE001
        return []
    return [(n.strip().strip('"'), a.strip().lower()) for n, a in pairs if a and "@" in a]


def _date(msg) -> datetime | None:
    try:
        d = email.utils.parsedate_to_datetime(str(msg.get("Date", "")))
    except (TypeError, ValueError, IndexError):
        return None
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _ids(value) -> list[str]:
    return re.findall(r"<[^<>\s]+>", str(value or ""))


def _header(msg, name) -> str:
    try:
        return str(msg.get(name, "") or "")
    except Exception:  # noqa: BLE001 - intestazione codificata male
        raw = msg.get_all(name, failobj=[""])
        return str(raw[0]) if raw else ""


def _content(part) -> str:
    try:
        return part.get_content()
    except Exception:  # noqa: BLE001 - charset sconosciuto o codifica rotta
        payload = part.get_payload(decode=True) or b""
        cs = part.get_content_charset() or "utf-8"
        try:
            return payload.decode(cs, "replace")
        except LookupError:
            return payload.decode("latin-1", "replace")


def parse(raw: bytes) -> Parsed:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    text, html, atts, ics = "", "", [], []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        try:
            nome = part.get_filename()
        except Exception:  # noqa: BLE001
            nome = None
        disp = (part.get_content_disposition() or "").lower()
        if ctype == "text/calendar" or (nome or "").lower().endswith(".ics"):
            ics.append(_content(part))
            if nome:
                atts.append(Att(nome, ctype, len(part.get_payload(decode=True) or b"")))
            continue
        if nome or disp == "attachment" or not ctype.startswith("text/"):
            payload = part.get_payload(decode=True) or b""
            if nome or disp in ("attachment", "inline"):
                atts.append(Att(nome or "(senza nome)", ctype, len(payload),
                                str(part.get("Content-ID", "") or "").strip("<> ")))
            continue
        if ctype == "text/plain" and not text:
            text = _content(part)
        elif ctype == "text/html" and not html:
            html = _content(part)
    if not text.strip() and html:
        text = html_to_text(html)
    mid = (_ids(_header(msg, "Message-ID")) or [None])[0]
    if not mid:
        mid = f"<{hashlib.sha1(raw[:20000]).hexdigest()}@epys>"
    sender = _addrs(_header(msg, "From"))
    return Parsed(
        message_id=mid, in_reply_to=_ids(_header(msg, "In-Reply-To")), references=_ids(_header(msg, "References")),
        subject=_header(msg, "Subject").strip(), from_=sender[0] if sender else ("", ""),
        to=_addrs(_header(msg, "To")), cc=_addrs(_header(msg, "Cc")), date=_date(msg),
        text=text.replace("\r\n", "\n"), html=html or None, attachments=atts,
        headers={k: _header(msg, k) for k in KEEP_HEADERS if msg.get(k) is not None}, ics=ics)


# ------------------------------------------------------------------------------------------------ html -> testo
class _Text(HTMLParser):
    SKIP = {"script", "style", "head", "title"}
    BREAK = {"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        if tag in self.BREAK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag in self.BREAK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_to_text(h: str) -> str:
    p = _Text()
    try:
        p.feed(h)
        p.close()
    except Exception:  # noqa: BLE001
        pass
    t = "".join(p.out).replace("\xa0", " ")
    t = re.sub(r"[ \t]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n\n", t).strip()


# ------------------------------------------------------------------------------------------------ anteprima
_QUOTE = re.compile(r"^\s*(?:il\s.{3,120}\sha\s+scritto:|on\s.{3,160}\swrote:|-{2,}\s*(?:messaggio originale|original message)"
                    r"|from:\s.+|da:\s.+\s+inviato:)\s*$", re.I | re.M)


def new_text(text: str) -> str:
    """Solo ciò che è scritto in questo messaggio, senza la storia citata."""
    m = _QUOTE.search(text)
    t = text[:m.start()] if m else text
    return "\n".join(r for r in t.splitlines() if not r.lstrip().startswith(">")).strip()


def snippet(text: str, n: int = 120) -> str:
    s = re.sub(r"\s+", " ", new_text(text)).strip()
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


# ------------------------------------------------------------------------------------------------ html sicuro
ALLOWED = {"a", "abbr", "b", "blockquote", "br", "caption", "center", "code", "col", "colgroup", "dd", "del", "div",
           "dl", "dt", "em", "font", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "ins", "li", "ol", "p",
           "pre", "q", "s", "small", "span", "strike", "strong", "style", "sub", "sup", "table", "tbody", "td",
           "tfoot", "th", "thead", "tr", "tt", "u", "ul", "html", "body", "head", "title", "section", "article",
           "header", "footer", "main", "figure", "figcaption", "big", "wbr", "label", "mark"} - {"html", "body", "head", "title"}
DROP_WITH_CONTENT = {"script", "noscript", "iframe", "object", "embed", "applet", "frame", "frameset", "template",
                     "textarea", "select", "button", "svg", "math", "canvas", "video", "audio", "title"}
VOID = {"br", "hr", "img", "col", "wbr"}
ATTRS = {"href", "src", "alt", "title", "width", "height", "align", "valign", "bgcolor", "color", "face", "size",
         "border", "cellpadding", "cellspacing", "colspan", "rowspan", "style", "class", "dir", "lang", "span",
         "start", "type", "background", "nowrap"}
URL_ATTRS = {"href", "src", "background"}
_BAD_URL = re.compile(r"^\s*(?:javascript|vbscript|data(?!:image/)|file|about|blob)\s*:", re.I)


class _Clean(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.drop = 0
        self.in_style = False

    def _attrs(self, tag, attrs) -> str:
        parts = []
        for k, v in attrs:
            k = k.lower()
            if k not in ATTRS or k.startswith("on") or v is None and k in URL_ATTRS:
                continue
            v = v or ""
            if k in URL_ATTRS and _BAD_URL.match(re.sub(r"[\x00-\x20]", "", v)):
                continue
            if k == "style" and re.search(r"expression\s*\(|behavior\s*:|-moz-binding", v, re.I):
                continue
            parts.append(f' {k}="{_html.escape(v, quote=True)}"')
        if tag == "a":
            href = next((v for k, v in attrs if k.lower() == "href" and v), "")
            if href and not _BAD_URL.match(href):
                parts.append(' target="_blank" rel="noopener noreferrer"')
                if not any(k.lower() == "title" for k, _ in attrs):
                    parts.append(f' title="{_html.escape(href, quote=True)}"')
        return "".join(parts)

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if self.drop or tag in DROP_WITH_CONTENT:
            if tag not in VOID:
                self.drop += 1
            return
        if tag not in ALLOWED:
            return
        if tag == "style":
            self.in_style = True
        self.out.append(f"<{tag}{self._attrs(tag, attrs)}>")

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if self.drop or tag in DROP_WITH_CONTENT or tag not in ALLOWED:
            return
        self.out.append(f"<{tag}{self._attrs(tag, attrs)}>")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in DROP_WITH_CONTENT and self.drop:
            self.drop -= 1
            return
        if self.drop or tag not in ALLOWED or tag in VOID:
            return
        if tag == "style":
            self.in_style = False
        self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if self.drop:
            return
        if self.in_style:
            self.out.append(re.sub(r"</?\s*style", "", data, flags=re.I).replace("<", ""))
        else:
            self.out.append(_html.escape(data, quote=False))


_REMOTE = re.compile(r"""(?:src|background)\s*=\s*["']?\s*https?:|url\(\s*["']?\s*https?:""", re.I)
BASE_CSS = ("html{color-scheme:light}body{margin:0;padding:16px;font:14px/1.5 'Segoe UI',system-ui,sans-serif;"
            "color:#1c1b22;background:#fff;word-wrap:break-word}img{max-width:100%;height:auto}"
            "pre{white-space:pre-wrap}a{color:#2459c7}")


def has_remote_images(h: str) -> bool:
    return bool(_REMOTE.search(h or ""))


def safe_html(h: str, show_images: bool) -> str:
    """Documento completo per un iframe senza script. Le immagini remote si caricano solo con show_images."""
    c = _Clean()
    try:
        c.feed(h or "")
        c.close()
    except Exception:  # noqa: BLE001
        pass
    body = "".join(c.out)
    img = "img-src data: cid: https: http:" if show_images else "img-src data: cid:"
    csp = f"default-src 'none'; style-src 'unsafe-inline'; {img}; font-src data:; form-action 'none'"
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{csp}">'
            f'<style>{BASE_CSS}</style></head><body>{body}</body></html>')


def inline_images(raw: bytes, h: str, max_bytes: int = 3_000_000) -> str:
    """Le immagini incorporate (cid:) diventano data: URI, così l'iframe le mostra senza rete."""
    if "cid:" not in (h or ""):
        return h
    import base64
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    found = {}
    for part in msg.walk():
        cid = str(part.get("Content-ID", "") or "").strip().strip("<>")
        if cid and part.get_content_maintype() == "image":
            data = part.get_payload(decode=True) or b""
            if len(data) <= max_bytes:
                found[cid] = f"data:{part.get_content_type()};base64,{base64.b64encode(data).decode()}"
    return re.sub(r"cid:([^\s\"'>)]+)", lambda m: found.get(m.group(1), m.group(0)), h)


def plain_html(text: str) -> str:
    """Un messaggio solo testo, come documento con i link cliccabili."""
    esc = _html.escape(text or "")
    esc = re.sub(r"(https?://[^\s<>&\"']+)", r'<a href="\1" target="_blank" rel="noopener noreferrer">\1</a>', esc)
    return safe_html(f"<pre style=\"font:inherit\">{esc}</pre>", False)
