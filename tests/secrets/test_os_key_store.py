"""The data key in the OS key store, in the .NET SDK's entries and forms (MSAL's `MacKeyChain` and `LinuxKeyringAccessor`):
a generic password with the raw key on macOS, a Secret Service item with the key as base64 text on Linux.

Added for the port: .NET reaches the key store through MSAL and tests it only through `IKeyStore` fakes. These cases pin the
entries themselves, so a key one SDK wrote is the key the other reads. The live cases at the end run only where asked
(`FADENSTACK_TEST_OS_KEY_STORE=1`): they touch the OS user's real key store.
"""

from __future__ import annotations

import base64
import importlib
import os
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field

import pytest

from fadenstack.secrets import os_key_store
from fadenstack.secrets.os_key_store import (
    KeychainKeyStore,
    KeyStoreError,
    SecretServiceKeyStore,
    _SecretService,  # pyright: ignore[reportPrivateUsage]
)
from fadenstack.secrets.os_key_store_protector import OsKeyStoreProtector

KEY = bytes(range(32))
"""A key with bytes that are not UTF-8 text (0x80 and up would be; 0x00 is a NUL), as .NET's random keys are."""
DOTNET_KEY = bytes(range(0x80, 0xA0))


# -- macOS: the Keychain ------------------------------------------------------------------------------------------


class FakeKeychain:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], bytes] = {}
        self.calls: list[tuple[str, str, str]] = []
        self.forgets = False

    def get(self, service: str, account: str) -> bytes | None:
        self.calls.append(("get", service, account))
        return self.items.get((service, account))

    def add_or_update(self, service: str, account: str, data: bytes) -> None:
        self.calls.append(("add_or_update", service, account))
        if not self.forgets:
            self.items[(service, account)] = data

    def remove(self, service: str, account: str) -> bool:
        self.calls.append(("remove", service, account))
        return self.items.pop((service, account), None) is not None


def test_the_keychain_entry_is_nets_generic_password_with_the_raw_key() -> None:
    keychain = FakeKeychain()
    KeychainKeyStore(keychain).write(KEY)
    assert keychain.items == {("Fadenstack", "Fadenstack data key"): KEY}


def test_a_key_dotnet_wrote_to_the_keychain_reads_as_it_is() -> None:
    keychain = FakeKeychain()
    keychain.items[("Fadenstack", "Fadenstack data key")] = DOTNET_KEY
    assert KeychainKeyStore(keychain).read() == DOTNET_KEY


def test_no_keychain_item_or_an_empty_one_is_no_key() -> None:
    keychain = FakeKeychain()
    assert KeychainKeyStore(keychain).read() is None
    keychain.items[("Fadenstack", "Fadenstack data key")] = b""
    assert KeychainKeyStore(keychain).read() is None


def test_the_keychain_check_writes_reads_and_clears_an_item_of_its_own_as_msal_does() -> None:
    keychain = FakeKeychain()
    KeychainKeyStore(keychain).verify_persistence()
    services = {service for _call, service, _account in keychain.calls}
    (service,) = services
    assert service.startswith("Fadenstack")
    assert len(service) == len("Fadenstack") + 36
    assert [call for call, _service, _account in keychain.calls] == ["add_or_update", "get", "remove"]
    assert keychain.items == {}


def test_a_keychain_that_does_not_keep_the_test_value_fails_the_check_and_still_clears_it() -> None:
    keychain = FakeKeychain()
    keychain.forgets = True
    with pytest.raises(KeyStoreError, match="did not keep a test value"):
        KeychainKeyStore(keychain).verify_persistence()
    assert keychain.calls[-1][0] == "remove"


# -- Linux: the Secret Service ------------------------------------------------------------------------------------


@dataclass
class FakeItem:
    label: str
    attributes: dict[str, str]
    secret: bytes
    content_type: str
    deleted: bool = False

    def get_secret(self) -> bytes:
        return self.secret

    def set_secret(self, secret: bytes, content_type: str = "text/plain") -> None:
        self.secret, self.content_type = secret, content_type

    def delete(self) -> None:
        self.deleted = True


@dataclass
class FakeCollection:
    items: list[FakeItem] = field(default_factory=list[FakeItem])
    locked: bool = False
    dismisses: bool = False
    unlocks: int = 0

    def is_locked(self) -> bool:
        return self.locked

    def unlock(self) -> bool:
        self.unlocks += 1
        if self.dismisses:
            return True
        self.locked = False
        return False

    def search_items(self, attributes: dict[str, str]) -> Iterator[FakeItem]:
        live = [i for i in self.items if not i.deleted]
        return iter([i for i in live if all(i.attributes.get(k) == v for k, v in attributes.items())])

    def create_item(
        self, label: str, attributes: dict[str, str], secret: bytes, replace: bool = False, content_type: str = "text/plain"
    ) -> FakeItem:
        if replace:
            for old in self.search_items(attributes):
                if old.attributes == attributes:
                    old.deleted = True
        item = FakeItem(label, dict(attributes), secret, content_type)
        self.items.append(item)
        return item


class FakeConnection:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeSecretStorage:
    def __init__(self, collection: FakeCollection | None = None) -> None:
        self.collection = collection if collection is not None else FakeCollection()
        self.connections: list[FakeConnection] = []

    def dbus_init(self) -> FakeConnection:
        connection = FakeConnection()
        self.connections.append(connection)
        return connection

    def get_default_collection(self, connection: object) -> FakeCollection:
        assert isinstance(connection, FakeConnection)
        assert not connection.closed
        return self.collection


DOTNET_ATTRIBUTES = {"Product": "Fadenstack", "Version": "1", "xdg:schema": "com.fadenstack.sdk"}


def dotnet_item(key: bytes) -> FakeItem:
    """The item MSAL's `LinuxKeyringAccessor.Write` leaves: libsecret's `secret_password_store_sync` with the schema
    `com.fadenstack.sdk`, the label "Fadenstack data key", the key as base64 text."""
    return FakeItem("Fadenstack data key", dict(DOTNET_ATTRIBUTES), base64.b64encode(key), "text/plain")


def test_the_secret_service_item_is_nets_label_attributes_and_schema_with_the_key_as_base64_text() -> None:
    module = FakeSecretStorage()
    SecretServiceKeyStore(_SecretService(module)).write(KEY)
    (item,) = module.collection.items
    assert item.label == "Fadenstack data key"
    assert item.attributes == DOTNET_ATTRIBUTES
    assert item.secret == base64.b64encode(KEY)
    assert item.content_type == "text/plain"
    assert all(c.closed for c in module.connections)


def test_a_key_dotnet_wrote_to_the_secret_service_reads_back_as_the_key() -> None:
    module = FakeSecretStorage(FakeCollection([dotnet_item(DOTNET_KEY)]))
    assert SecretServiceKeyStore(_SecretService(module)).read() == DOTNET_KEY


def test_an_item_without_the_schema_attribute_is_found_by_its_two_attributes_as_libsecret_finds_it() -> None:
    item = dotnet_item(DOTNET_KEY)
    del item.attributes["xdg:schema"]
    module = FakeSecretStorage(FakeCollection([item]))
    assert SecretServiceKeyStore(_SecretService(module)).read() == DOTNET_KEY


def test_writing_over_dotnets_item_updates_it_in_place_and_makes_no_second_one() -> None:
    module = FakeSecretStorage(FakeCollection([dotnet_item(DOTNET_KEY)]))
    SecretServiceKeyStore(_SecretService(module)).write(KEY)
    (item,) = [i for i in module.collection.items if not i.deleted]
    assert item.secret == base64.b64encode(KEY)


@pytest.mark.parametrize("stored", [b"", b"not base64!", b"===="])
def test_a_secret_that_is_not_base64_or_is_empty_is_no_key(stored: bytes) -> None:
    item = dotnet_item(KEY)
    item.secret = stored
    module = FakeSecretStorage(FakeCollection([item]))
    assert SecretServiceKeyStore(_SecretService(module)).read() is None


def test_no_item_is_no_key() -> None:
    assert SecretServiceKeyStore(_SecretService(FakeSecretStorage())).read() is None


def test_a_locked_collection_is_opened_first_and_one_the_person_dismisses_is_an_error() -> None:
    opened = FakeSecretStorage(FakeCollection([dotnet_item(KEY)], locked=True))
    assert SecretServiceKeyStore(_SecretService(opened)).read() == KEY
    assert opened.collection.unlocks == 1

    dismissed = FakeSecretStorage(FakeCollection([dotnet_item(KEY)], locked=True, dismisses=True))
    with pytest.raises(KeyStoreError, match="stayed locked"):
        SecretServiceKeyStore(_SecretService(dismissed)).read()
    assert all(c.closed for c in dismissed.connections)


def test_the_secret_service_check_uses_its_own_test_item_and_clears_it() -> None:
    module = FakeSecretStorage(FakeCollection([dotnet_item(KEY)]))
    SecretServiceKeyStore(_SecretService(module)).verify_persistence()
    tests = [i for i in module.collection.items if i.label == "MSAL Persistence Test"]
    assert len(tests) == 1
    assert tests[0].deleted
    assert tests[0].attributes["Product"] == "test"
    assert [i for i in module.collection.items if not i.deleted] == [dotnet_item(KEY)]


def test_a_secret_service_that_does_not_keep_the_test_value_fails_the_check() -> None:
    class Forgetful(_SecretService):
        def lookup(self, attributes: Mapping[str, str]) -> bytes | None:
            return None

    with pytest.raises(KeyStoreError, match="did not keep a test value"):
        SecretServiceKeyStore(Forgetful(FakeSecretStorage())).verify_persistence()


def test_data_dotnet_protected_on_linux_opens_here_with_its_key_and_the_other_way_round() -> None:
    """.NET's `OsKeyStoreProtector` over MSAL's item and this one over the same item use the same key and layout."""
    module = FakeSecretStorage(FakeCollection([dotnet_item(DOTNET_KEY)]))
    ours = OsKeyStoreProtector(SecretServiceKeyStore(_SecretService(module)))
    theirs = OsKeyStoreProtector(SecretServiceKeyStore(_SecretService(module)))  # stands in for .NET's, same key and layout
    assert ours.unprotect(theirs.protect(b"from .NET")) == b"from .NET"
    assert [i for i in module.collection.items if not i.deleted] == [dotnet_item(DOTNET_KEY)]  # no new key was made


# -- live, only where asked ---------------------------------------------------------------------------------------

LIVE = os.environ.get("FADENSTACK_TEST_OS_KEY_STORE") == "1"


@pytest.mark.skipif(not LIVE or sys.platform != "darwin", reason="touches the real Keychain; set FADENSTACK_TEST_OS_KEY_STORE=1")
def test_live_keychain_round_trip_of_raw_bytes_under_a_service_of_its_own() -> None:
    keychain = os_key_store._Keychain()  # pyright: ignore[reportPrivateUsage]
    service = "Fadenstack live test " + os.urandom(4).hex()
    try:
        assert keychain.get(service, "Fadenstack data key") is None
        keychain.add_or_update(service, "Fadenstack data key", DOTNET_KEY)
        keychain.add_or_update(service, "Fadenstack data key", KEY)  # the update path
        assert keychain.get(service, "Fadenstack data key") == KEY
    finally:
        keychain.remove(service, "Fadenstack data key")
    assert keychain.get(service, "Fadenstack data key") is None
    KeychainKeyStore(keychain).verify_persistence()


@pytest.mark.skipif(
    not LIVE or not sys.platform.startswith("linux"), reason="touches the real Secret Service; set FADENSTACK_TEST_OS_KEY_STORE=1"
)
def test_live_secret_service_check_passes() -> None:
    module = importlib.import_module("secretstorage")
    SecretServiceKeyStore(_SecretService(module)).verify_persistence()  # pyright: ignore[reportArgumentType]
