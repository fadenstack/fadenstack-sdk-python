"""Encrypts with AES-256-GCM under a random data key that lives in the OS key store. .NET:
`Fadenstack.Secrets/OsKeyStoreProtector.cs` (`IKeyStore`, `OsKeyStoreProtector`).
"""

from __future__ import annotations

import os
import threading
from typing import Final, Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from fadenstack.secrets.secret_protection import SecretProtectionError

__all__ = ["IKeyStore", "OsKeyStoreProtector"]

_KEY_SIZE: Final = 32
_NONCE_SIZE: Final = 12
_TAG_SIZE: Final = 16
_HEADER: Final = bytes((0xFA, 0xDE, 0x01))


class IKeyStore(Protocol):
    """Where the data key is kept: the OS key store, or a fake in a test. .NET: `IKeyStore`."""

    def read(self) -> bytes | None:
        """The stored key, or None when there is none yet."""
        ...

    def write(self, key: bytes) -> None: ...


class OsKeyStoreProtector:
    """Encrypts with AES-256-GCM under a random data key that lives in the OS key store (Keychain, Secret Service), one key
    per OS user. Layout: `0xFA 0xDE version(1) nonce(12) tag(16) ciphertext`; the header is authenticated. Data without the
    header is refused (OWASP ASVS 5.0 V8, V14): someone able to write the person's files could otherwise plant a plain "always
    allow". It is read as it is only during the one move of the files `OwnerOnlyFileProtector` wrote before the key store was
    on (`plain_migration`, recorded once per OS user). (0xFA never starts UTF-8 text, so clear JSON cannot be mistaken for the
    header.) .NET: `OsKeyStoreProtector`.

    `cryptography` returns ciphertext and tag together; this class puts the tag in front of the ciphertext, so the bytes on
    disk are the .NET ones and each reads the other's files (given the same data key).
    """

    def __init__(self, keys: IKeyStore) -> None:
        self._keys = keys
        self._gate = threading.Lock()
        self._key: bytes | None = None
        self.accepts_plain: bool = False
        """Plain data is read as it is: only while `plain_migration` moves the owner-only files, once. .NET: `AcceptsPlain`."""

    @property
    def encrypts(self) -> bool:
        return True

    def protect(self, data: bytes) -> bytes:
        key = self._data_key()
        nonce = os.urandom(_NONCE_SIZE)
        sealed = AESGCM(key).encrypt(nonce, data, _HEADER)  # ciphertext, then the 16-byte tag
        ciphertext, tag = sealed[:-_TAG_SIZE], sealed[-_TAG_SIZE:]
        return _HEADER + nonce + tag + ciphertext

    def unprotect(self, data: bytes) -> bytes:
        if len(data) == 0:
            return data  # nothing kept: nothing to plant
        if not self.is_encrypted(data):
            if self.accepts_plain:
                return data  # the one move of the owner-only files from before the key store was on
            raise SecretProtectionError("The data is not protected; plain data is not read once the key store is on.")
        if len(data) < len(_HEADER) + _NONCE_SIZE + _TAG_SIZE:
            raise SecretProtectionError("The protected data is truncated.")
        if data[2] != _HEADER[2]:
            raise SecretProtectionError(f"The protected data has an unknown version ({data[2]}).")
        nonce = data[len(_HEADER) : len(_HEADER) + _NONCE_SIZE]
        tag = data[len(_HEADER) + _NONCE_SIZE : len(_HEADER) + _NONCE_SIZE + _TAG_SIZE]
        ciphertext = data[len(_HEADER) + _NONCE_SIZE + _TAG_SIZE :]
        try:
            return AESGCM(self._data_key()).decrypt(nonce, ciphertext + tag, _HEADER)
        except InvalidTag:
            raise SecretProtectionError("The protected data could not be authenticated.") from None

    @staticmethod
    def is_encrypted(data: bytes) -> bool:
        return len(data) >= 2 and data[0] == _HEADER[0] and data[1] == _HEADER[1]

    def _data_key(self) -> bytes:
        with self._gate:
            if self._key is not None:
                return self._key
            stored = self._keys.read()
            if stored is None or len(stored) != _KEY_SIZE:
                self._keys.write(os.urandom(_KEY_SIZE))
                # Read back: if another process of this user created a key meanwhile, both end up on the stored one.
                stored = self._keys.read()
            if stored is None or len(stored) != _KEY_SIZE:
                raise SecretProtectionError("The OS key store did not keep the data key.")
            self._key = stored
            return stored
