"""Quello che si capisce senza AI, con regole di programma: tipo dell'email, date e scadenze nel testo, inviti,
codici dei documenti, codici di commessa, telefoni nella firma. Ogni risultato dice quale regola l'ha prodotto.

Viene dalla prova di dicembre 2026 (MailProva/regole.py): 72% delle email classificate con certezza, 25% probabili.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

VERSION = 2             # cambiandolo, tutte le email vengono rianalizzate

# --------------------------------------------------------------------------------------------- testo nuovo
_CITA = re.compile(
    r"^\s*(?:il\s.{3,120}\sha\s+scritto:|on\s.{3,160}\swrote:|-{2,}\s*(?:messaggio originale|original message)"
    r"|from:\s.+|da:\s.+\s+inviato:)\s*$", re.I | re.M)
_FIRMA = re.compile(r"^\s*(?:--\s*$|cordiali saluti|distinti saluti|un saluto|saluti|best regards|kind regards|"
                    r"regards|grazie e saluti|buona giornata)\b.*$", re.I | re.M)


def testo_nuovo(corpo: str) -> str:
    """Solo la parte scritta in questo messaggio: senza le citazioni delle email precedenti."""
    corpo = corpo or ""
    m = _CITA.search(corpo)
    t = corpo[:m.start()] if m else corpo
    return "\n".join(r for r in t.splitlines() if not r.lstrip().startswith(">")).strip()


def firma(corpo: str) -> str:
    t = testo_nuovo(corpo)
    m = None
    for m in _FIRMA.finditer(t):
        pass
    return t[m.start():][:600] if m else "\n".join(t.splitlines()[-6:])


TEL = re.compile(r"(?:\+39\s?)?(?:\(?0\d{1,3}\)?[\s./-]?\d{5,8}|3\d{2}[\s./-]?\d{3}[\s./-]?\d{3,4})")


def telefoni(corpo: str) -> list[str]:
    return [t.strip() for t in TEL.findall(firma(corpo)) if len(re.sub(r"\D", "", t)) >= 9]


# --------------------------------------------------------------------------------------------- tipo dell'email
NOREPLY = re.compile(r"(?:^|[._-])(?:no-?reply|do-?not-?reply|notifications?|notify|alerts?|mailer-daemon|"
                     r"postmaster|bounces?|automated|system|info|news(?:letter)?|marketing|promo|hello|hi|team|"
                     r"announcements?|confirm(?:ation)?|service|support|assistenza|customer(?:care|service)?|"
                     r"kundendienst|billing|orders?|account|accounts|security|updates?|digest|community|"
                     r"members?|welcome|contact|feedback|reply|mailer|post|sales|shop|store)(?:[._+-]|@)", re.I)
# sottodomini da invii di massa: hello@news.railway.app, hello@announcement.deliveroo.it, temu@consumer.temu.com
MASS_SUB = re.compile(r"@(?:[\w-]+\.)*(?:news|newsletter|mail|mails|email|emails|e|em|mkt|marketing|info|promo|"
                      r"comms|updates?|notifications?|notify|announcements?|consumer|service|send|mailer|"
                      r"messages?|engage|campaign|reply|hello)\.[\w-]+\.[\w.-]+$", re.I)
TRANSAZ = re.compile(r"\b(?:codice di verifica|verification code|password|accesso|sign[- ]?in|login|ordine|order|"
                     r"spedizione|shipped|consegna|delivery|ricevuta|receipt|fattura|invoice|pagamento|payment|"
                     r"abbonamento|subscription|conferma|confirm|security alert|avviso di sicurezza|otp|acquisto|"
                     r"riepilogo|prenotazione|booking|biglietto|ticket|terms|termini|condizioni|privacy|"
                     r"aggiornamento|update|newsletter|welcome|benvenut[oa]|iscritt[oa]|registrazione)\b", re.I)
RICHIESTA = re.compile(
    r"\b(?:potresti|potreste|potrebbe|potrebbero|potete|puoi|può|vorrei chiedere|volevo chiedere|sapresti|saprebbe|"
    r"riesci|riuscite|riusciresti|ti chiedo|vi chiedo|ti chiederei|le chiedo|"
    r"mi mandi|mi invii|mi invieresti|inviami|mandami|inviarmi|mandarmi|fammi sapere|fatemi sapere|mi faccia sapere|"
    r"attendo|aspetto (?:tue|vostre|un|il|la)|mi serve|ci serve|servirebbe|avrei bisogno|abbiamo bisogno|per favore|"
    r"cortesemente|gentilmente|ti ricordo|vi ricordo|dovresti|bisogna|è necessario|"
    r"could you|can you|would you|please|let me know|i need|we need|kindly|remind)\b", re.I)
PRIVATI = {"gmail.com", "googlemail.com", "outlook.com", "outlook.it", "hotmail.com", "hotmail.it", "live.com",
           "live.it", "yahoo.com", "yahoo.it", "icloud.com", "me.com", "libero.it", "virgilio.it", "tiscali.it",
           "alice.it", "tim.it", "fastwebnet.it", "proton.me", "protonmail.com", "pm.me", "email.it", "inwind.it"}
SERVIZI = re.compile(r"(?:^|\.)(?:google|facebookmail|linkedin|github|amazon|paypal|apple|microsoft|instagram|"
                     r"discord|steampowered|spotify|netflix|ebay|zalando|aruba|poste|unicredit|intesasanpaolo|"
                     r"satispay|revolut|n26|booking|airbnb|trenitalia|italo|ryanair|notion|dropbox|slack|zoom|"
                     r"accounts|mail\.notion|robertsspaceindustries|pinterest|ollama)\.", re.I)

CATS = ["richiesta", "conversazione", "invito", "informativa", "notifica", "newsletter", "inviata"]
PRINCIPALE = {"richiesta", "conversazione", "invito", "inviata"}
PERSONE = {"richiesta", "conversazione"}


def is_service(addr: str) -> bool:
    dom = addr.split("@")[-1]
    return bool(NOREPLY.search(addr) or SERVIZI.search(dom + ".") or MASS_SUB.search(addr))


def _is_reply(m: dict) -> bool:
    """Risposta in una conversazione a cui hai partecipato (o con oggetto «Re:» da un indirizzo non automatico).
    Attenzione: con Gmail ogni email ha un codice di conversazione, anche se è da sola: non basta quello."""
    if m.get("participated"):
        return True
    return bool(re.match(r"\s*(re|r|aw|sv)\s*:", m["subject"] or "", re.I)) and not is_service(m["from_addr"] or "")


def _to_me(m: dict, me: set[str]) -> bool:
    return any(a.lower() in me for _, a in (m.get("to") or []) + (m.get("cc") or []))


def user_rule(m: dict, rules: list[dict]) -> dict | None:
    """Le tue regole vincono: prima l'indirizzo esatto, poi il dominio, poi una parola nell'oggetto."""
    addr = (m["from_addr"] or "").lower()
    dom = addr.split("@")[-1]
    subj = (m["subject"] or "").lower()
    order = {"sender": 0, "domain": 1, "subject": 2}
    for r in sorted(rules, key=lambda r: order.get(r["field"], 9)):
        v = r["value"].lower()
        if (r["field"] == "sender" and addr == v) or (r["field"] == "domain" and (dom == v or dom.endswith("." + v))) \
                or (r["field"] == "subject" and v and v in subj):
            label = {"sender": "mittente", "domain": "dominio", "subject": "oggetto"}[r["field"]]
            return {"cat": r["cat"], "cert": "certa", "rule": f"Tua regola: {label} «{r['value']}»", "user": True}
    return None


def categoria(m: dict, me: set[str], known: set[str], rules: list[dict] | None = None) -> dict:
    """{cat, cert: certa|probabile|da_capire, rule}. `m`: from_addr, subject, text, headers, to, cc, thread, msgid,
    folders (etichette Gmail, comprese CATEGORY_*), ics (bool)."""
    da = (m["from_addr"] or "").lower()
    if da in me:
        return {"cat": "inviata", "cert": "certa", "rule": "Mittente: sei tu"}
    got = user_rule(m, rules or [])
    if got:
        return got
    h = {k.lower(): str(v) for k, v in (m.get("headers") or {}).items()}
    dom = da.split("@")[-1]
    nuovo = testo_nuovo(m.get("text") or "")
    folders = set(m.get("folders") or [])
    if m.get("ics"):
        return {"cat": "invito", "cert": "certa", "rule": "Contiene un invito di calendario (.ics)"}
    if h.get("list-unsubscribe") or h.get("list-id") or h.get("precedence", "").lower() in ("bulk", "list") \
            or h.get("feedback-id") or h.get("x-campaign") or h.get("x-sg-eid") or h.get("x-mailgun-tag"):
        if da in known:
            return {"cat": "informativa", "cert": "probabile", "rule": "Inviata a una lista, ma da qualcuno a cui scrivi"}
        if TRANSAZ.search(m["subject"] or "") and not h.get("list-id"):
            return {"cat": "notifica", "cert": "probabile", "rule": "Invio di massa con oggetto da servizio"}
        return {"cat": "newsletter", "cert": "certa", "rule": "Ha il link per disiscriversi (List-Unsubscribe)"}
    if h.get("auto-submitted", "no").lower() != "no":
        return {"cat": "notifica", "cert": "certa", "rule": "Inviata da un sistema automatico (Auto-Submitted)"}
    if is_service(da) and da not in known:
        return {"cat": "notifica", "cert": "certa", "rule": "Mittente automatico (noreply, servizio noto)"}
    if "CATEGORY_PROMOTIONS" in folders and da not in known:
        return {"cat": "newsletter", "cert": "probabile", "rule": "Gmail la mette in Promozioni"}
    if folders & {"CATEGORY_UPDATES", "CATEGORY_SOCIAL", "CATEGORY_FORUMS"} and da not in known:
        return {"cat": "notifica", "cert": "probabile", "rule": "Gmail la mette in Aggiornamenti o Social"}
    if da in known or (_is_reply(m) and _to_me(m, me)):
        if RICHIESTA.search(nuovo) or ("?" in nuovo and len(nuovo) < 2500):
            return {"cat": "richiesta", "cert": "probabile", "rule": "Persona che conosci, con una domanda o una richiesta"}
        if len(nuovo) < 400:
            return {"cat": "conversazione", "cert": "probabile", "rule": "Persona che conosci, messaggio breve"}
        return {"cat": "conversazione", "cert": "da_capire", "rule": "Persona che conosci, messaggio lungo"}
    if TRANSAZ.search(m["subject"] or "") and not (dom in PRIVATI and RICHIESTA.search(nuovo)):
        return {"cat": "notifica", "cert": "probabile", "rule": "Oggetto da servizio (ordine, codice, fattura...)"}
    if dom in PRIVATI and _to_me(m, me) and (RICHIESTA.search(nuovo) or "?" in nuovo):
        return {"cat": "richiesta", "cert": "da_capire", "rule": "Persona nuova che ti chiede qualcosa"}
    return {"cat": "informativa", "cert": "da_capire", "rule": "Mittente nuovo: le regole non bastano"}


def asks_something(text: str) -> bool:
    t = testo_nuovo(text)
    return bool(RICHIESTA.search(t) or "?" in t)


# --------------------------------------------------------------------------------------------- date
MESI = {"gennaio": 1, "febbraio": 2, "marzo": 3, "aprile": 4, "maggio": 5, "giugno": 6, "luglio": 7, "agosto": 8,
        "settembre": 9, "ottobre": 10, "novembre": 11, "dicembre": 12,
        "gen": 1, "feb": 2, "mar": 3, "apr": 4, "mag": 5, "giu": 6, "lug": 7, "ago": 8, "set": 9, "ott": 10,
        "nov": 11, "dic": 12,
        "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7, "august": 8,
        "september": 9, "october": 10, "november": 11, "december": 12,
        "jan": 1, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "dec": 12}
GIORNI = {"lunedi": 0, "lunedì": 0, "martedi": 1, "martedì": 1, "mercoledi": 2, "mercoledì": 2, "giovedi": 3,
          "giovedì": 3, "venerdi": 4, "venerdì": 4, "sabato": 5, "domenica": 6,
          "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6}
_M = "|".join(sorted(MESI, key=len, reverse=True))
_G = "|".join(sorted(GIORNI, key=len, reverse=True))
SCAD = re.compile(r"\b(?:entro|per|prima d[ie]l?l?[a'o]?|non oltre|scadenza|scade|by|before|due|deadline)\s*"
                  r"(?:il|la|lo|l'|the|on)?\s*$", re.I)
EVENTO = re.compile(r"\b(?:riunione|incontro|call|meeting|appuntamento|ci vediamo|vediamoci|colloquio|visita|"
                    r"sopralluogo|audit|esame|lezione|presentazione|webinar|conference|teams|zoom|meet)\b", re.I)
ORA = re.compile(r"\b(?:alle|ore|dalle|at|h)\s*(\d{1,2})(?:[:.](\d{2}))?\b", re.I)
_PAT = [
    ("dmy", re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b")),
    ("dmy", re.compile(r"\b(\d{1,2})-(\d{1,2})-(\d{2,4})\b")),
    ("dmy", re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{2,4})\b")),
    ("dm_nome", re.compile(rf"\b(\d{{1,2}})(?:°|º)?\s+({_M})\.?(?:\s+(\d{{4}}))?\b", re.I)),
    ("m_nome_d", re.compile(rf"\b({_M})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", re.I)),
    ("rel", re.compile(r"\b(oggi|stasera|domani|dopodomani|today|tonight|tomorrow)\b", re.I)),
    ("gs", re.compile(rf"\b(?:(prossimo|next)\s+)?({_G})(?:\s+(prossimo|prossima))?\b", re.I)),
    ("fine", re.compile(r"\b(?:fine|end of (?:the )?)\s*(settimana|mese|week|month)\b", re.I)),
    ("tra", re.compile(r"\b(?:tra|fra|in)\s+(\d{1,2})\s+(giorni|days|settimane|weeks)\b", re.I)),
]


def _anno(a: str | None, rif: date, m: int, d: int) -> int | None:
    if a:
        y = int(a)
        return y + 2000 if y < 100 else y
    y = rif.year
    try:
        if date(y, m, d) < rif - timedelta(days=60):     # "10/01" scritto a dicembre: è gennaio prossimo
            y += 1
    except ValueError:
        return None
    return y


def date_nel_testo(testo: str, rif: date) -> list[dict]:
    """[{day: 'YYYY-MM-DD', time, kind: scadenza|evento|data, phrase}] trovate nel testo, relative a `rif`."""
    out, seen = [], set()
    for tipo, pat in _PAT:
        for mt in pat.finditer(testo or ""):
            g = None
            try:
                if tipo == "dmy":
                    d, m = int(mt.group(1)), int(mt.group(2))
                    if not (1 <= d <= 31 and 1 <= m <= 12):
                        continue
                    y = _anno(mt.group(3), rif, m, d)
                    g = date(y, m, d) if y else None
                elif tipo == "dm_nome":
                    d, m = int(mt.group(1)), MESI[mt.group(2).lower()]
                    y = _anno(mt.group(3), rif, m, d)
                    g = date(y, m, d) if y else None
                elif tipo == "m_nome_d":
                    if mt.group(1).lower() in ("mar", "may", "set", "mag") and not mt.group(3):
                        continue                         # "mar 3", "set 2": troppo ambiguo senza anno
                    m, d = MESI[mt.group(1).lower()], int(mt.group(2))
                    y = _anno(mt.group(3), rif, m, d)
                    g = date(y, m, d) if y else None
                elif tipo == "rel":
                    g = rif + timedelta(days={"oggi": 0, "stasera": 0, "today": 0, "tonight": 0, "domani": 1,
                                              "tomorrow": 1, "dopodomani": 2}[mt.group(1).lower()])
                elif tipo == "gs":
                    wd = GIORNI[mt.group(2).lower()]
                    g = rif + timedelta(days=(wd - rif.weekday()) % 7 or 7)
                elif tipo == "fine":
                    if mt.group(1).lower() in ("settimana", "week"):
                        g = rif + timedelta(days=(4 - rif.weekday()) % 7)
                    else:
                        g = date(rif.year + (rif.month == 12), rif.month % 12 + 1, 1) - timedelta(days=1)
                elif tipo == "tra":
                    n = int(mt.group(1)) * (7 if mt.group(2).lower() in ("settimane", "weeks") else 1)
                    g = rif + timedelta(days=n)
            except (ValueError, KeyError):
                continue
            if g is None or abs((g - rif).days) > 400 or g.isoformat() in seen:
                continue
            prima = testo[max(0, mt.start() - 40):mt.start()]
            dopo = testo[mt.end():mt.end() + 30]
            intorno = testo[max(0, mt.start() - 120):mt.end() + 80]
            o = ORA.search(dopo)
            ora = f"{int(o.group(1)):02d}:{o.group(2) or '00'}" if o and int(o.group(1)) < 24 else None
            kind = "scadenza" if SCAD.search(prima) else "evento" if (EVENTO.search(intorno) or ora) else "data"
            seen.add(g.isoformat())
            phrase = re.sub(r"\s+", " ", testo[max(0, mt.start() - 60):mt.end() + 40]).strip()
            out.append({"day": g.isoformat(), "time": ora, "kind": kind, "phrase": phrase})
    return sorted(out, key=lambda x: x["day"])


def evento_ics(testo: str) -> dict | None:
    """Titolo, inizio e luogo di un invito .ics (il primo evento)."""
    t = re.sub(r"\r?\n[ \t]", "", testo or "")

    def campo(nome):
        m = re.search(rf"^{nome}(?:;[^:\r\n]*)?:(.*)$", t, re.M)
        return m.group(1).strip() if m else ""
    m = re.match(r"(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2}))?", campo("DTSTART"))
    if not m:
        return None
    return {"title": campo("SUMMARY").replace("\\,", ",") or "(senza titolo)",
            "day": f"{m.group(1)}-{m.group(2)}-{m.group(3)}",
            "time": f"{m.group(4)}:{m.group(5)}" if m.group(4) else None,
            "place": campo("LOCATION").replace("\\,", ",")}


# --------------------------------------------------------------------------------------------- documenti e commesse
DOC_PREFIX = ("WPS", "PQR", "WPQR", "WI", "IO", "PO", "PR", "MOD", "SPEC", "DWG", "TAV", "ODL", "ODP", "DDT", "NC",
              "RNC", "RDA", "RDO", "OFF", "ORD", "CERT", "PRG", "IST", "REP", "RP")
CODICE = re.compile(r"\b((?:" + "|".join(DOC_PREFIX) + r")[-_ ]?\d{2,6}(?:[-_.]\d{1,4})?)\b"
                    r"(?:[^\n]{0,20}?\b(rev(?:isione)?\.?\s*[A-Z0-9]{1,3}))?", re.I)
# «C-018» sì, «C 30» no (gradi, taglie): la sola C vuole il trattino
COMMESSA = re.compile(r"\b((?:C[-_]|(?:COM|COMM|CM|JOB|PRJ|PROG|CMS)[-_ ]?)\d{2,5}(?:[-_/]\d{2,4})?)\b", re.I)


def documenti(subject: str, text: str, att_names: list[str]) -> list[dict]:
    """Codici di documento (WPS-114, WI 032, DDT 1234...) con l'eventuale revisione."""
    out, seen = [], set()
    for f in [subject or "", testo_nuovo(text)] + list(att_names or []):
        for mt in CODICE.finditer(f):
            cod = re.sub(r"[-_ ]+", "-", mt.group(1).upper())
            rev = re.sub(r"(?i)rev(?:isione)?\.?\s*", "rev. ", mt.group(2)).strip() if mt.group(2) else None
            if (cod, rev) not in seen:
                seen.add((cod, rev))
                out.append({"code": cod, "rev": rev})
    return out


def commesse(subject: str, text: str) -> list[str]:
    """Codici di commessa (C-018, COM 2024/15...) nell'oggetto e nel testo nuovo."""
    out = []
    for f in (subject or "", testo_nuovo(text)[:5000]):
        for mt in COMMESSA.finditer(f):
            c = re.sub(r"[-_ /]+", "-", mt.group(1).upper())
            if c not in out:
                out.append(c)
    return out
