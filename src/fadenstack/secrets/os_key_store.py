"""Finds the secret protector the OS offers: DPAPI on Windows, the Keychain or the Secret Service elsewhere. .NET:
`Fadenstack.Secrets/OsKeyStore.cs`.
"""

from __future__ import annotations

import base64
import binascii
import importlib
import os
import sys
import uuid
from collections.abc import Callable
from typing import Final, Protocol, cast

from fadenstack.secrets import plain_migration
from fadenstack.secrets.log import SecretsLog, SecretsLogger
from fadenstack.secrets.os_key_store_protector import IKeyStore, OsKeyStoreProtector
from fadenstack.secrets.secret_protection import DpapiSecretProtector, OwnerOnlyFileProtector, SecretProtector

__all__ = ["try_create", "try_create_with"]

_SERVICE: Final = "Fadenstack"
_ACCOUNT: Final = "Fadenstack data key"
_CHECK_ACCOUNT: Final = "Fadenstack key store check"
_IS_WINDOWS: Final = bool(sys.platform == "win32")  # a plain bool, so a type checker analyses both branches


def try_create(logger: SecretsLogger | None = None, *, data_root: str | os.PathLike[str]) -> tuple[bool, SecretProtector]:
    """Windows: DPAPI, as before (existing data stays readable). macOS and Linux: AES-GCM with a data key kept in the Keychain
    or the Secret Service (GNOME Keyring, KWallet), when that store works. Otherwise False and the protector is the owner-only
    file protector: a headless Linux without a Secret Service. Returns `(encrypts, protector)`. .NET: `OsKeyStore.TryCreate`
    (an `out` parameter there).

    `data_root` is the folder of the SDK's personal data (`fadenstack.client.storage.data_root()`): the secrets package sits
    below the client and cannot ask for it.
    """
    if _IS_WINDOWS:
        return True, DpapiSecretProtector()
    encrypts, protector = try_create_with(logger, _open_os_key_store)
    if encrypts and isinstance(protector, OsKeyStoreProtector):
        # Once per OS user: the owner-only files from before are encrypted, then plain data is refused.
        plain_migration.run(protector, data_root, logger)
    return encrypts, protector


def try_create_with(logger: SecretsLogger | None, open_key_store: Callable[[], IKeyStore]) -> tuple[bool, SecretProtector]:
    """The same with the key store given (tests; no move of plain files). .NET: the internal `TryCreate` overload."""
    try:
        return True, OsKeyStoreProtector(open_key_store())
    except Exception as error:  # any failure of the key store means "no usable key store"
        if logger is not None:
            SecretsLog.no_key_store(logger, type(error).__name__)
        return False, OwnerOnlyFileProtector()


class _Keyring(Protocol):
    def get_password(self, service_name: str, username: str) -> str | None: ...

    def set_password(self, service_name: str, username: str, password: str) -> None: ...

    def delete_password(self, service_name: str, username: str) -> None: ...


class _KeyringKeyStore:
    """The data key in the OS key store through `keyring`: the Keychain on macOS, the Secret Service on Linux. The key is kept
    as base64 text."""

    def __init__(self, keyring: _Keyring) -> None:
        self._keyring = keyring

    def read(self) -> bytes | None:
        stored = self._keyring.get_password(_SERVICE, _ACCOUNT)
        if not stored:
            return None
        try:
            data = base64.b64decode(stored, validate=True)
        except (binascii.Error, ValueError):
            return None
        return data or None

    def write(self, key: bytes) -> None:
        self._keyring.set_password(_SERVICE, _ACCOUNT, base64.b64encode(key).decode("ascii"))


def _open_os_key_store() -> IKeyStore:
    # PARITY: .NET reaches the key store through Microsoft.Identity.Client.Extensions.Msal, which uses its own item
    # (macOS: service "Fadenstack", account "Fadenstack data key"; Linux: libsecret schema "com.fadenstack.sdk" with
    # attributes Product=Fadenstack, Version=1) and its own value encoding. `keyring` cannot name a libsecret schema, so on
    # Linux a Python app and a .NET app each get a data key of their own and cannot read each other's protected files; on
    # macOS the item is the same one but the value encoding (base64 text here) is unverified against MSAL's.
    keyring = cast("_Keyring", importlib.import_module("keyring"))
    _verify_persistence(keyring)
    return _KeyringKeyStore(keyring)


def _verify_persistence(keyring: _Keyring) -> None:
    """Writes, reads and clears a test value; raises when there is no usable key store (a fail or null backend)."""
    probe = uuid.uuid4().hex
    keyring.set_password(_SERVICE, _CHECK_ACCOUNT, probe)
    try:
        if keyring.get_password(_SERVICE, _CHECK_ACCOUNT) != probe:
            raise RuntimeError("The OS key store did not keep a test value.")
    finally:
        keyring.delete_password(_SERVICE, _CHECK_ACCOUNT)
