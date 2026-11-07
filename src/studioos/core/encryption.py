"""Encryption providers for backups.

Only maintained, OS-provided cryptography is used; nothing here implements a cipher. The default provider is Windows DPAPI
(`CryptProtectData`, current-user scope, authenticated by the OS), reached through `ctypes` so no package has to be installed. A
provider with an AEAD library (AES-GCM from `cryptography`) can be added behind `EncryptionProvider` once that dependency is
approved; it is deliberately NOT built from hashlib/hmac primitives.

Consequences to understand (see docs/BACKUP_RESTORE.md): a DPAPI backup can only be decrypted by the same Windows user profile
(normally on the same machine). The key never exists as a file or a string, so none can be committed or logged; equally it cannot be
exported, so losing the profile means losing the encrypted backups."""
from __future__ import annotations

import sys
from abc import ABC, abstractmethod

from .exceptions import ConfigurationError, StudioOSError


class EncryptionError(StudioOSError):
    """Encryption or decryption failed (wrong user/key, corrupted data, provider unavailable)."""


class EncryptionProvider(ABC):
    name: str = "abstract"
    scope: str = ""

    @abstractmethod
    def encrypt(self, data: bytes) -> bytes: ...

    @abstractmethod
    def decrypt(self, blob: bytes) -> bytes:
        """Raise EncryptionError for a wrong key or damaged data; never return garbage."""

    def available(self) -> tuple[bool, str]:
        return True, "available"


class DpapiProvider(EncryptionProvider):
    """Windows Data Protection API, current-user scope. `entropy` is an optional extra secret mixed into the key (application
    binding); a different entropy cannot decrypt, which is also how the wrong-key path is tested."""
    name = "windows-dpapi"
    scope = "current Windows user"
    _UI_FORBIDDEN = 0x1

    def __init__(self, entropy: bytes = b"StudioOS backup v1"):
        self._entropy = bytes(entropy)

    def available(self) -> tuple[bool, str]:
        if sys.platform != "win32":
            return False, "Windows DPAPI is only available on Windows"
        return True, "available"

    @staticmethod
    def _api():
        import ctypes
        from ctypes import wintypes

        class Blob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        args = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                wintypes.DWORD, ctypes.POINTER(Blob)]
        crypt32.CryptProtectData.argtypes = args
        crypt32.CryptProtectData.restype = wintypes.BOOL
        unprotect_args = [ctypes.POINTER(Blob), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(Blob), ctypes.c_void_p,
                          ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        crypt32.CryptUnprotectData.argtypes = unprotect_args
        crypt32.CryptUnprotectData.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        return ctypes, Blob, crypt32, kernel32

    def _run(self, data: bytes, protect: bool) -> bytes:
        ok, why = self.available()
        if not ok:
            raise ConfigurationError(why)
        ctypes, Blob, crypt32, kernel32 = self._api()

        def blob_of(raw: bytes):
            buf = ctypes.create_string_buffer(raw, max(len(raw), 1))
            return Blob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))), buf
        src, keep1 = blob_of(data)
        ent, keep2 = blob_of(self._entropy)
        out = Blob()
        if protect:
            done = crypt32.CryptProtectData(ctypes.byref(src), "StudioOS backup", ctypes.byref(ent), None, None,
                                            self._UI_FORBIDDEN, ctypes.byref(out))
        else:
            done = crypt32.CryptUnprotectData(ctypes.byref(src), None, ctypes.byref(ent), None, None,
                                              self._UI_FORBIDDEN, ctypes.byref(out))
        if not done:
            code = ctypes.get_last_error()
            raise EncryptionError(f"{'encryption' if protect else 'decryption'} failed (Windows error {code}): "
                                  + ("the data was damaged or belongs to a different user/key"
                                     if not protect else "the key store refused the request"))
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))
            del keep1, keep2

    def encrypt(self, data: bytes) -> bytes:
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise EncryptionError("nothing to encrypt")
        return self._run(bytes(data), True)

    def decrypt(self, blob: bytes) -> bytes:
        if not isinstance(blob, (bytes, bytearray)) or not blob:
            raise EncryptionError("nothing to decrypt")
        return self._run(bytes(blob), False)


def default_provider() -> EncryptionProvider:
    """The provider used when none is injected. Raises if the platform has no OS-provided one."""
    p = DpapiProvider()
    ok, why = p.available()
    if not ok:
        raise ConfigurationError(f"no encryption provider is available: {why}. Backups are refused rather than written unencrypted.")
    return p
