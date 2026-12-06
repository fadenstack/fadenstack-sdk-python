"""Finds the secret protector the OS offers: DPAPI on Windows, the Keychain or the Secret Service elsewhere. .NET:
`Fadenstack.Secrets/OsKeyStore.cs`.

The data key is kept where the .NET SDK keeps it and in the same form, so a Python app and a .NET app of one OS user share
one key and read each other's protected files. .NET reaches the key store through `Microsoft.Identity.Client.Extensions.Msal`
(`WithMacKeyChain`, `WithLinuxKeyring`); this module makes the calls that library makes:

- macOS: a generic password in the login keychain, service "Fadenstack", account "Fadenstack data key", holding the key's
  raw bytes (MSAL's `MacKeyChain`: `SecKeychainFindGenericPassword`, `SecKeychainAddGenericPassword`,
  `SecKeychainItemModifyAttributesAndData`).
- Linux: a Secret Service item (GNOME Keyring, KWallet) in the default collection, labelled "Fadenstack data key", with the
  attributes `Product=Fadenstack` and `Version=1` and the schema name `com.fadenstack.sdk`, holding the key as base64 text
  (MSAL's `LinuxKeyringAccessor`). It is found by its two attributes, not by the schema name, as libsecret does with
  `SECRET_SCHEMA_DONT_MATCH_NAME`. Reached through `secretstorage` (pure Python over D-Bus), so no system library is needed.

macOS asks the person once before a program reads an item another program created (a Python app reading a key a .NET app
created, or the other way round); "Always Allow" keeps the answer.
"""

from __future__ import annotations

import base64
import binascii
import ctypes
import importlib
import os
import sys
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing
from typing import Final, Protocol, cast

from fadenstack.secrets import plain_migration
from fadenstack.secrets.log import SecretsLog, SecretsLogger
from fadenstack.secrets.os_key_store_protector import IKeyStore, OsKeyStoreProtector
from fadenstack.secrets.secret_protection import DpapiSecretProtector, OwnerOnlyFileProtector, SecretProtector

__all__ = ["try_create", "try_create_with"]

_SERVICE: Final = "Fadenstack"
_ACCOUNT: Final = "Fadenstack data key"
_SCHEMA: Final = "com.fadenstack.sdk"
_ATTRIBUTES: Final[Mapping[str, str]] = {"Product": _SERVICE, "Version": "1"}
_CHECK_LABEL: Final = "MSAL Persistence Test"
"""The label MSAL gives its test item; the check writes, reads and clears one, as `Storage.VerifyPersistence` does."""

_IS_WINDOWS: Final = bool(sys.platform == "win32")  # a plain bool, so a type checker analyses both branches
_IS_MACOS: Final = bool(sys.platform == "darwin")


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


def _open_os_key_store() -> IKeyStore:
    """The store of this OS, checked: it raises when there is no usable one (no Secret Service, a locked collection the
    person did not open, no Keychain)."""
    if _IS_MACOS:
        store: _VerifiedKeyStore = KeychainKeyStore(_Keychain())
    else:
        store = SecretServiceKeyStore(_SecretService(cast("_SecretStorageModule", importlib.import_module("secretstorage"))))
    store.verify_persistence()
    return store


class KeyStoreError(RuntimeError):
    """The OS key store refused a call. .NET: MSAL's `InteropException` (macOS) or a libsecret `GError` (Linux)."""


class _VerifiedKeyStore(IKeyStore, Protocol):
    def verify_persistence(self) -> None: ...


# -- macOS --------------------------------------------------------------------------------------------------------


class KeychainCalls(Protocol):
    """The Keychain calls MSAL's `MacKeyChain` makes, for one generic password (service and account)."""

    def get(self, service: str, account: str) -> bytes | None:
        """The item's data, or None when there is no such item."""
        ...

    def add_or_update(self, service: str, account: str, data: bytes) -> None: ...

    def remove(self, service: str, account: str) -> bool:
        """Whether there was an item to remove."""
        ...


class KeychainKeyStore:
    """The data key as a generic password in the login keychain, as raw bytes. .NET: MSAL's `MacKeychainAccessor`."""

    def __init__(self, keychain: KeychainCalls) -> None:
        self._keychain = keychain

    def read(self) -> bytes | None:
        return self._keychain.get(_SERVICE, _ACCOUNT) or None

    def write(self, key: bytes) -> None:
        self._keychain.add_or_update(_SERVICE, _ACCOUNT, key)

    def verify_persistence(self) -> None:
        """Writes, reads and clears a test value under a service name of its own, as MSAL's `CreateForPersistenceValidation`
        does (the service name with a fresh GUID appended); raises when the Keychain does not keep it."""
        service = _SERVICE + str(uuid.uuid4())
        probe = os.urandom(16)
        self._keychain.add_or_update(service, _ACCOUNT, probe)
        try:
            if self._keychain.get(service, _ACCOUNT) != probe:
                raise KeyStoreError("The Keychain did not keep a test value.")
        finally:
            self._keychain.remove(service, _ACCOUNT)


_ERR_SEC_ITEM_NOT_FOUND: Final = -25300
_SECURITY: Final = "/System/Library/Frameworks/Security.framework/Security"
_CORE_FOUNDATION: Final = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"


class _Keychain:
    """`KeychainCalls` over Security.framework through ctypes, call for call as MSAL's `MacKeyChain.AddOrUpdate` makes
    them. Reading uses `SecKeychainFindGenericPassword`, which finds the same item MSAL's `SecItemCopyMatching` query
    (generic password, service, account, no namespace) finds."""

    def __init__(self) -> None:
        security = ctypes.CDLL(_SECURITY)
        core = ctypes.CDLL(_CORE_FOUNDATION)
        p_uint32, p_void = ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_void_p)
        self._find = security.SecKeychainFindGenericPassword
        self._find.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_char_p,
            ctypes.c_uint32,
            ctypes.c_char_p,
            p_uint32,
            p_void,
            p_void,
        ]
        self._find.restype = ctypes.c_int32
        self._add = security.SecKeychainAddGenericPassword
        self._add.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_char_p,
            ctypes.c_uint32,
            ctypes.c_char_p,
            ctypes.c_uint32,
            ctypes.c_char_p,
            p_void,
        ]
        self._add.restype = ctypes.c_int32
        self._modify = security.SecKeychainItemModifyAttributesAndData
        self._modify.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p]
        self._modify.restype = ctypes.c_int32
        self._free_content = security.SecKeychainItemFreeContent
        self._free_content.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self._free_content.restype = ctypes.c_int32
        self._delete = security.SecKeychainItemDelete
        self._delete.argtypes = [ctypes.c_void_p]
        self._delete.restype = ctypes.c_int32
        self._release = core.CFRelease
        self._release.argtypes = [ctypes.c_void_p]
        self._release.restype = None

    def get(self, service: str, account: str) -> bytes | None:
        with self._found(service, account) as (status, length, data, _item):
            if status == _ERR_SEC_ITEM_NOT_FOUND:
                return None
            _check(status, "Could not read the item")
            return ctypes.string_at(data.value, length.value) if data.value else b""

    def add_or_update(self, service: str, account: str, data: bytes) -> None:
        with self._found(service, account) as (status, _length, _data, item):
            if status == 0:
                _check(self._modify(item, None, len(data), data), "Could not update existing item")
            elif status == _ERR_SEC_ITEM_NOT_FOUND:
                s, a = service.encode("utf-8"), account.encode("utf-8")
                added = ctypes.c_void_p()
                _check(self._add(None, len(s), s, len(a), a, len(data), data, ctypes.byref(added)), "Could not create new item")
                if added.value:
                    self._release(added)
            else:
                _check(status, "Could not read the item")

    def remove(self, service: str, account: str) -> bool:
        with self._found(service, account) as (status, _length, _data, item):
            if status == _ERR_SEC_ITEM_NOT_FOUND:
                return False
            _check(status, "Could not read the item")
            _check(self._delete(item), "Could not remove the item")
            return True

    def _found(self, service: str, account: str) -> _Found:
        return _Found(self._find, self._free_content, self._release, service, account)


class _Found:
    """One `SecKeychainFindGenericPassword` call whose returned data and item are freed on leaving."""

    def __init__(
        self, find: Callable[..., int], free_content: Callable[..., int], release: Callable[..., None], service: str, account: str
    ) -> None:
        self._find, self._free_content, self._release = find, free_content, release
        self._service = service.encode("utf-8")
        self._account = account.encode("utf-8")
        self._length = ctypes.c_uint32(0)
        self._data = ctypes.c_void_p()
        self._item = ctypes.c_void_p()

    def __enter__(self) -> tuple[int, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]:
        s, a = self._service, self._account
        status = self._find(
            None, len(s), s, len(a), a, ctypes.byref(self._length), ctypes.byref(self._data), ctypes.byref(self._item)
        )
        return status, self._length, self._data, self._item

    def __exit__(self, *_: object) -> None:
        if self._data.value:
            self._free_content(None, self._data)
        if self._item.value:
            self._release(self._item)


def _check(status: int, what: str) -> None:
    if status != 0:
        raise KeyStoreError(f"{what} (OSStatus {status}).")


# -- Linux --------------------------------------------------------------------------------------------------------


class _SecretItem(Protocol):
    def get_secret(self) -> bytes: ...

    def set_secret(self, secret: bytes, content_type: str = ...) -> None: ...

    def delete(self) -> None: ...


class _SecretCollection(Protocol):
    def is_locked(self) -> bool: ...

    def unlock(self) -> bool: ...

    def search_items(self, attributes: dict[str, str]) -> Iterator[_SecretItem]: ...

    def create_item(
        self, label: str, attributes: dict[str, str], secret: bytes, replace: bool = ..., content_type: str = ...
    ) -> _SecretItem: ...


class _Connection(Protocol):
    def close(self) -> None: ...


class _SecretStorageModule(Protocol):
    def dbus_init(self) -> _Connection: ...

    def get_default_collection(self, connection: _Connection) -> _SecretCollection: ...


class SecretServiceCalls(Protocol):
    """The libsecret calls MSAL's `LinuxKeyringAccessor` makes, for the item its attributes name."""

    def lookup(self, attributes: Mapping[str, str]) -> bytes | None:
        """The item's secret, or None when there is no such item."""
        ...

    def store(self, label: str, attributes: Mapping[str, str], secret: bytes) -> None: ...

    def clear(self, attributes: Mapping[str, str]) -> None: ...


class SecretServiceKeyStore:
    """The data key as a Secret Service item, as base64 text. .NET: MSAL's `LinuxKeyringAccessor`."""

    def __init__(self, service: SecretServiceCalls) -> None:
        self._service = service

    def read(self) -> bytes | None:
        stored = self._service.lookup(_ATTRIBUTES)
        if not stored:
            return None
        try:
            data = base64.b64decode(stored, validate=True)
        except (binascii.Error, ValueError):
            return None
        return data or None

    def write(self, key: bytes) -> None:
        self._service.store(_ACCOUNT, _ATTRIBUTES, base64.b64encode(key))

    def verify_persistence(self) -> None:
        """Writes, reads and clears a test item labelled as MSAL labels its own; raises when the Secret Service does not keep
        it."""
        # PARITY: MSAL's test item has the attribute values "test" and "test"; here the second is unique per check, so two
        # processes checking at once cannot read each other's value and fall back to plain files.
        attributes = {"Product": "test", "Version": str(uuid.uuid4())}
        probe = base64.b64encode(os.urandom(16))
        self._service.store(_CHECK_LABEL, attributes, probe)
        try:
            if self._service.lookup(attributes) != probe:
                raise KeyStoreError("The Secret Service did not keep a test value.")
        finally:
            self._service.clear(attributes)


class _SecretService:
    """`SecretServiceCalls` over `secretstorage`: the default collection, opened if it is locked (the desktop may ask for
    the person's password), one D-Bus connection per call."""

    def __init__(self, module: _SecretStorageModule) -> None:
        self._module = module

    def lookup(self, attributes: Mapping[str, str]) -> bytes | None:
        with closing(self._module.dbus_init()) as connection:
            item = next(iter(self._collection(connection).search_items(dict(attributes))), None)
            return None if item is None else item.get_secret()

    def store(self, label: str, attributes: Mapping[str, str], secret: bytes) -> None:
        with closing(self._module.dbus_init()) as connection:
            collection = self._collection(connection)
            item = next(iter(collection.search_items(dict(attributes))), None)
            if item is not None:
                item.set_secret(secret, content_type="text/plain")
            else:
                # libsecret adds the schema name as `xdg:schema` to what it stores; so does this.
                stored = {**attributes, "xdg:schema": _SCHEMA}
                collection.create_item(label, stored, secret, replace=True, content_type="text/plain")

    def clear(self, attributes: Mapping[str, str]) -> None:
        with closing(self._module.dbus_init()) as connection:
            for item in list(self._collection(connection).search_items(dict(attributes))):
                item.delete()

    def _collection(self, connection: _Connection) -> _SecretCollection:
        collection = self._module.get_default_collection(connection)
        if collection.is_locked() and collection.unlock():  # True: the person dismissed the prompt
            raise KeyStoreError("The Secret Service collection stayed locked.")
        return collection
