"""IMAP finto in memoria, con le estensioni di Gmail se gmail=True."""
import imaplib
import re


class Box:
    def __init__(self, gmail=False):
        self.gmail = gmail
        self.password = "abcdabcdabcdabcd"
        self.folders = {"INBOX": {"uidv": 7, "next": 1, "msgs": {}}, "Sent": {"uidv": 7, "next": 1, "msgs": {}}}
        if gmail:
            self.folders = {"[Gmail]/Tutti i messaggi": {"uidv": 3, "next": 1, "msgs": {}}}
        self.writable_selects = 0
        self.down = False
        self.gmid = 9000

    def add(self, folder, raw, seen=False, labels=("\\Inbox",), thrid=None):
        f = self.folders[folder]
        uid = f["next"]
        f["next"] += 1
        self.gmid += 1
        f["msgs"][uid] = {"raw": raw, "seen": seen, "gmid": self.gmid, "labels": list(labels),
                          "thrid": thrid or self.gmid}
        return uid

    def client(self):
        if self.down:
            raise OSError("rete giù")
        return Conn(self)


class Conn:
    def __init__(self, box):
        self.b, self.cur = box, None

    def login(self, u, p):
        if p != self.b.password:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")

    def noop(self):
        if self.b.down:
            raise imaplib.IMAP4.abort("socket")
        return "OK", [b""]

    def logout(self):
        pass

    def list(self):
        if self.b.gmail:
            return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\All \\HasNoChildren) "/" "[Gmail]/Tutti i messaggi"']
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Sent) "/" "Sent"']

    def select(self, name, readonly=False):
        if not readonly:
            self.b.writable_selects += 1
        self.cur = name.strip('"')
        return "OK", [str(len(self.b.folders[self.cur]["msgs"])).encode()]

    def response(self, code):
        return code, [str(self.b.folders[self.cur]["uidv"]).encode()]

    def _uids(self, spec):
        msgs = self.b.folders[self.cur]["msgs"]
        out = []
        for part in spec.split(b","):
            if b":" in part:
                lo, hi = part.split(b":")
                lo = int(lo)
                hi = max(msgs) if hi == b"*" and msgs else (int(hi) if hi != b"*" else lo)
                out += [u for u in msgs if lo <= u <= hi]
            elif int(part) in msgs:
                out.append(int(part))
        return sorted(set(out))

    def uid(self, cmd, *a):
        msgs = self.b.folders[self.cur]["msgs"]
        if cmd == "SEARCH":
            crit = a[-1]
            if crit == "ALL":
                found = sorted(msgs)
            elif crit.startswith("UID "):
                lo = int(crit[4:].split(":")[0])
                found = [u for u in sorted(msgs) if u >= lo] or ([max(msgs)] if msgs else [])
            elif crit.startswith("X-GM-MSGID"):
                g = int(crit.split()[1])
                found = [u for u, m in msgs.items() if m["gmid"] == g]
            return "OK", [b" ".join(str(u).encode() for u in found)]
        spec, what = a
        spec = spec if isinstance(spec, bytes) else spec.encode()
        rows = []
        for u in self._uids(spec):
            m = msgs[u]
            head = f"{u} (UID {u} FLAGS ({'\\Seen' if m['seen'] else ''})".encode()
            if "RFC822.SIZE" in what:
                head += f" RFC822.SIZE {len(m['raw'])}".encode()
            if "X-GM" in what:
                labs = " ".join(m["labels"])
                head += f" X-GM-MSGID {m['gmid']} X-GM-THRID {m.get('thrid', m['gmid'])} X-GM-LABELS ({labs})".encode()
            if "BODY.PEEK" in what:
                raw = m["raw"] if "HEADER" not in what else m["raw"].split(b"\r\n\r\n")[0]
                rows.append((head + b" BODY[] {%d}" % len(raw), raw))
                rows.append(b")")
            else:
                rows.append(head + b")")
        return "OK", rows
