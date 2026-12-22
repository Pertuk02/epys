import re

from epys import mime
from tests.samples import msg

EVIL = """<html><head><base href="http://evil/"><style>body{background:url(http://t.co/x.png)}</style>
<script>alert(1)</script></head><body onload="x()"><p onclick="y()">Ciao <b>Ale</b></p>
<a href="javascript:alert(1)">qui</a> <a href="https://ok.it/a?b=1">sito</a>
<img src="https://track.er/p.gif" width=1 height=1><img src="cid:logo">
<form action="https://evil/"><input name=p></form><iframe src="https://x"></iframe><object data=x></object>
<svg><script>z()</script></svg></body></html>"""


def test_parse_plain_and_html():
    p = mime.parse(msg(testo="Buongiorno", html="<p>Buon<b>giorno</b></p>", allegati=[("WPS-114.pdf", b"%PDF")]))
    assert p.subject == "Ciao" and p.from_ == ("Marco Bianchi", "marco@rossimecc.it")
    assert p.text.strip() == "Buongiorno" and "giorno" in p.html
    assert p.attachments[0].name == "WPS-114.pdf" and p.attachments[0].size == 4
    assert p.date and p.date.tzinfo


def test_no_message_id_gets_stable_id():
    raw = msg(mid=None)
    a, b = mime.parse(raw), mime.parse(raw)
    assert a.message_id == b.message_id and a.message_id.endswith("@epys>")


def test_bad_charset_does_not_raise():
    raw = (b"From: x@y.it\r\nSubject: =?bogus?Q?ciao?=\r\nContent-Type: text/plain; charset=nonexistent\r\n\r\n"
           b"caf\xe8 \xff\xfe")
    p = mime.parse(raw)
    assert "caf" in p.text


def test_html_only_gets_text():
    raw = b"From: x@y.it\r\nSubject: s\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<p>Ciao<br>Ale</p><script>x</script>"
    p = mime.parse(raw)
    assert "Ciao" in p.text and "Ale" in p.text and "x" not in p.text.replace("Ale", "")


def test_big_attachment_listed_not_kept():
    p = mime.parse(msg(allegati=[("big.pdf", b"0" * 30_000_000)]))
    assert p.attachments[0].size == 30_000_000
    assert not hasattr(p.attachments[0], "data")


def test_safe_html_strips_scripts_forms_handlers_js_links():
    h = mime.safe_html(EVIL, show_images=False)
    low = h.lower()
    for bad in ("<script", "onload", "onclick", "javascript:", "<form", "<iframe", "<object", "<base", "<input"):
        assert bad not in low, bad
    assert "Ciao" in h and 'href="https://ok.it/a?b=1"' in h


def test_safe_html_blocks_remote_images_by_default():
    csp = re.search(r'Content-Security-Policy" content="([^"]+)"', mime.safe_html(EVIL, False)).group(1)
    assert "default-src 'none'" in csp and "https:" not in csp and "script-src" not in csp
    csp2 = re.search(r'Content-Security-Policy" content="([^"]+)"', mime.safe_html(EVIL, True)).group(1)
    assert "img-src data: cid: https:" in csp2


def test_has_remote_images():
    assert mime.has_remote_images(EVIL) and not mime.has_remote_images("<p>x</p><img src='cid:a'>")


def test_snippet_skips_quotes():
    t = "Va bene, a domani.\n\nIl giorno mer 17 dic, Marco ha scritto:\n> vecchio"
    assert mime.snippet(t) == "Va bene, a domani."


def test_no_nested_document_tags():
    h = mime.safe_html("<html><head><title>T</title></head><body><p>x</p></body></html>", False)
    assert h.count("<body") == 1 and h.count("<html") == 1 and ">T<" not in h


def test_inline_images_become_data_uri():
    from email.message import EmailMessage
    m = EmailMessage()
    m["From"], m["Subject"] = "a@b.it", "s"
    m.set_content("x")
    m.add_alternative('<p><img src="cid:logo1"></p>', subtype="html")
    m.get_payload()[1].add_related(b"\x89PNG....", maintype="image", subtype="png", cid="<logo1>")
    raw = bytes(m)
    p = mime.parse(raw)
    out = mime.inline_images(raw, p.html)
    assert "data:image/png;base64," in out and "cid:logo1" not in out
