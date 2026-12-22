"""Password e token: in Gestione credenziali di Windows ("Epys/<chiave>"), mai nel database o nei log."""
from __future__ import annotations

import logging
import os
import sys
import threading

log = logging.getLogger("epys")
PREFIX = "Epys/"


class Secrets:
    def put(self, key: str, value: str) -> None:
        raise NotImplementedError

    def get(self, key: str) -> str | None:
        raise NotImplementedError

    def delete(self, key: str) -> None:
        raise NotImplementedError

    @staticmethod
    def for_platform() -> "Secrets":
        if sys.platform == "win32" and os.environ.get("EPYS_SECRETS") != "memory":
            return WindowsSecrets()
        return MemorySecrets()


class MemorySecrets(Secrets):
    """Per i test e fuori da Windows (sviluppo)."""

    def __init__(self):
        self._d: dict[str, str] = {}
        self._lock = threading.Lock()

    def put(self, key, value):
        with self._lock:
            self._d[key] = value

    def get(self, key):
        with self._lock:
            return self._d.get(key)

    def delete(self, key):
        with self._lock:
            self._d.pop(key, None)


class WindowsSecrets(Secrets):
    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2
    ERROR_NOT_FOUND = 1168

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]

        class CREDENTIAL(ctypes.Structure):
            _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                        ("Comment", wintypes.LPWSTR), ("LastWritten", FILETIME),
                        ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                        ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD),
                        ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR),
                        ("UserName", wintypes.LPWSTR)]

        self._ct, self._C = ctypes, CREDENTIAL
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        self._write, self._read, self._del, self._free = adv.CredWriteW, adv.CredReadW, adv.CredDeleteW, adv.CredFree
        self._write.argtypes = [ctypes.POINTER(CREDENTIAL), wintypes.DWORD]
        self._read.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIAL))]
        self._del.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        self._free.argtypes = [ctypes.c_void_p]

    def put(self, key, value):
        ct = self._ct
        blob = value.encode("utf-16-le")
        buf = (ct.c_ubyte * len(blob)).from_buffer_copy(blob) if blob else None
        c = self._C()
        c.Type, c.Persist = self.CRED_TYPE_GENERIC, self.CRED_PERSIST_LOCAL_MACHINE
        c.TargetName, c.UserName = PREFIX + key, "Epys"
        c.CredentialBlobSize = len(blob)
        c.CredentialBlob = ct.cast(buf, ct.POINTER(ct.c_ubyte)) if buf else None
        if not self._write(ct.byref(c), 0):
            raise OSError(ct.get_last_error(), f"CredWrite non riuscito per {key}")

    def get(self, key):
        ct = self._ct
        p = ct.POINTER(self._C)()
        if not self._read(PREFIX + key, self.CRED_TYPE_GENERIC, 0, ct.byref(p)):
            if ct.get_last_error() != self.ERROR_NOT_FOUND:
                log.warning("CredRead non riuscito per %s (errore %s)", key, ct.get_last_error())
            return None
        try:
            c = p.contents
            raw = ct.string_at(c.CredentialBlob, c.CredentialBlobSize) if c.CredentialBlobSize else b""
            return raw.decode("utf-16-le")
        finally:
            self._free(p)

    def delete(self, key):
        if not self._del(PREFIX + key, self.CRED_TYPE_GENERIC, 0):
            if self._ct.get_last_error() != self.ERROR_NOT_FOUND:
                log.warning("CredDelete non riuscito per %s", key)
