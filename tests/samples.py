"""Email di prova."""
from email.message import EmailMessage
from email.utils import format_datetime
from datetime import datetime, timedelta, timezone

BASE = datetime(2026, 12, 18, 10, 0, tzinfo=timezone(timedelta(hours=1)))


def msg(da="Marco Bianchi <marco@rossimecc.it>", a="ale@gmail.com", oggetto="Ciao", testo="Testo",
        html=None, quando=0, mid="auto", reply=None, extra=None, allegati=(), ics=None) -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = da, a, oggetto
    m["Date"] = format_datetime(BASE + timedelta(hours=quando))
    if mid == "auto":
        m["Message-ID"] = f"<{abs(hash((da, oggetto, quando)))}@x>"
    elif mid:
        m["Message-ID"] = mid
    if reply:
        m["In-Reply-To"] = reply
        m["References"] = reply
    for k, v in (extra or {}).items():
        m[k] = v
    m.set_content(testo)
    if html:
        m.add_alternative(html, subtype="html")
    for nome, dati in allegati:
        m.add_attachment(dati, maintype="application", subtype="pdf", filename=nome)
    if ics:
        m.add_attachment(ics.encode(), maintype="text", subtype="calendar", filename="invite.ics")
    return bytes(m)
