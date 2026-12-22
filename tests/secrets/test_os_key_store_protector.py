"""The AES-GCM protector with its data key in the OS key store, the one move of the plain files, and the key-store factory.
.NET: `Fadenstack.Secrets.Tests/OsKeyStoreProtectorTests.cs` (`OsKeyStoreProtectorTests`, `OsKeyStoreTests`).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from fadenstack.secrets import os_key_store, plain_migration
from fadenstack.secrets.log import SecretsLogEvent
from fadenstack.secrets.os_key_store_protector import OsKeyStoreProtector
from fadenstack.secrets.secret_protection import DpapiSecretProtector, OwnerOnlyFileProtector, SecretProtectionError

from .fakes import FakeKeyStore, ForgetfulKeyStore, ListLogger

PLAIN = b'{"secret":"transcript"}'


def make(keys: FakeKeyStore | None = None) -> OsKeyStoreProtector:
    return OsKeyStoreProtector(keys if keys is not None else FakeKeyStore())


def test_data_round_trips_and_the_clear_text_is_not_in_the_output() -> None:
    protector = make()
    protected = protector.protect(PLAIN)
    assert protector.encrypts
    assert protector.unprotect(protected) == PLAIN
    assert b"transcript" not in protected


def test_the_layout_is_header_nonce_tag_ciphertext_with_a_version_byte() -> None:
    protected = make().protect(PLAIN)
    assert protected[:3] == bytes([0xFA, 0xDE, 0x01])
    assert len(protected) == 3 + 12 + 16 + len(PLAIN)


def test_every_call_uses_a_fresh_nonce() -> None:
    protector = make()
    first = protector.protect(PLAIN)
    second = protector.protect(PLAIN)
    assert first[3:15] != second[3:15]
    assert first != second


@pytest.mark.parametrize("index", [5, 20, 40, 2])  # nonce, tag, ciphertext, version
def test_a_changed_byte_is_detected(index: int) -> None:
    protector = make()
    protected = bytearray(protector.protect(PLAIN))
    protected[index] ^= 0x01
    with pytest.raises(SecretProtectionError):
        protector.unprotect(bytes(protected))


def test_truncated_data_is_refused() -> None:
    protector = make()
    with pytest.raises(SecretProtectionError):
        protector.unprotect(protector.protect(PLAIN)[:10])


def test_the_key_is_created_once_and_a_second_protector_reads_the_same_one() -> None:
    keys = FakeKeyStore()
    protected = make(keys).protect(PLAIN)
    make(keys).protect(PLAIN)
    assert keys.writes == 1
    assert keys.key is not None
    assert len(keys.key) == 32
    assert make(keys).unprotect(protected) == PLAIN


def test_another_key_cannot_read_the_data() -> None:
    protected = make().protect(PLAIN)
    with pytest.raises(SecretProtectionError):
        make().unprotect(protected)


def test_a_key_store_that_keeps_nothing_fails_loudly() -> None:
    protector = OsKeyStoreProtector(ForgetfulKeyStore())
    with pytest.raises(SecretProtectionError):
        protector.protect(PLAIN)


def test_clear_text_is_refused_except_during_the_one_move_of_the_owner_only_files() -> None:
    keys = FakeKeyStore()
    protector = make(keys)
    old = OwnerOnlyFileProtector().protect(PLAIN)

    with pytest.raises(SecretProtectionError):
        protector.unprotect(old)  # a plain "always allow" planted later is never read

    protector.accepts_plain = True
    assert protector.unprotect(old) == PLAIN
    assert keys.writes == 0  # reading old data needs no key
    protector.accepts_plain = False
    rewritten = protector.protect(PLAIN)
    assert rewritten != old
    assert protector.unprotect(rewritten) == PLAIN


def test_the_move_encrypts_the_owner_only_files_once_and_records_it(tmp_path: Path) -> None:
    root = tmp_path

    def plant(relative: str) -> None:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(PLAIN)

    plant("tokens/abc.token")
    plant("approvals/docs.json")
    plant("users/u-1/approvals/docs.json")
    plant("users/u-1/approvals/approvals-seal.key")
    plant("users/u-1/sessions/docs/s1.jsonl")  # sessions are never written in the clear: not the move's
    protector = make()

    assert plain_migration.run(protector, root)

    for moved in (
        "tokens/abc.token",
        "approvals/docs.json",
        "users/u-1/approvals/docs.json",
        "users/u-1/approvals/approvals-seal.key",
    ):
        data = (root / moved).read_bytes()
        assert OsKeyStoreProtector.is_encrypted(data), moved
        assert protector.unprotect(data) == PLAIN
    assert (root / "users/u-1/sessions/docs/s1.jsonl").read_bytes() == PLAIN
    assert (root / "keystore" / plain_migration.MARKER_NAME).is_file()
    assert not protector.accepts_plain

    plant("users/u-1/approvals/planted.json")  # after the move: refused, and the move does not run again
    assert plain_migration.run(protector, root)
    with pytest.raises(SecretProtectionError):
        protector.unprotect((root / "users/u-1/approvals/planted.json").read_bytes())


def test_the_move_logs_how_many_files_it_encrypted_and_when_it_fails(tmp_path: Path) -> None:
    (tmp_path / "tokens").mkdir()
    (tmp_path / "tokens" / "a.token").write_bytes(PLAIN)
    logger = ListLogger()
    assert plain_migration.run(make(), tmp_path, logger)
    assert logger.messages == ["The OS key store is on: 1 plain files were encrypted, once; plain data is refused from now on"]

    broken = tmp_path / "other"
    (broken / "tokens").mkdir(parents=True)
    (broken / "tokens" / "a.token").write_bytes(PLAIN)
    (broken / "keystore").write_bytes(b"a file where the folder must go")
    failing = ListLogger()
    assert not plain_migration.run(make(), broken, failing)
    assert failing.messages
    assert failing.messages[0].startswith("The plain files could not all be encrypted (")


def test_empty_old_content_is_read_as_empty() -> None:
    assert make().unprotect(b"") == b""


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI is Windows only")
def test_on_windows_the_factory_returns_dpapi_and_existing_data_stays_readable(tmp_path: Path) -> None:
    encrypts, protector = os_key_store.try_create(data_root=tmp_path)
    assert encrypts
    assert isinstance(protector, DpapiSecretProtector)
    assert protector.unprotect(DpapiSecretProtector().protect(bytes([1, 2, 3]))) == bytes([1, 2, 3])


def test_a_working_key_store_gives_the_encrypting_protector() -> None:
    encrypts, protector = os_key_store.try_create_with(None, FakeKeyStore)
    assert encrypts
    assert isinstance(protector, OsKeyStoreProtector)
    assert protector.encrypts


def test_when_the_key_store_fails_verification_the_factory_says_false_and_hands_back_owner_only_files() -> None:
    logs = ListLogger()

    def failing() -> FakeKeyStore:
        raise RuntimeError("no Secret Service")

    encrypts, protector = os_key_store.try_create_with(logs, failing)
    assert not encrypts
    assert isinstance(protector, OwnerOnlyFileProtector)
    assert not protector.encrypts
    (entry,) = logs.messages
    assert "no Secret Service" not in entry
    assert "RuntimeError" in entry


def test_the_log_entries_keep_the_net_ids_names_and_levels() -> None:
    events: list[SecretsLogEvent] = []

    class Collect:
        def log(self, event: SecretsLogEvent) -> None:
            events.append(event)

    def failing() -> FakeKeyStore:
        raise ValueError

    os_key_store.try_create_with(Collect(), failing)
    (event,) = events
    assert (event.category, event.event_id, event.event_name, event.level) == (
        "Fadenstack.Secrets",
        5000,
        "NoKeyStore",
        "warning",
    )


def test_the_move_leaves_set_aside_and_shared_folders_unopened(tmp_path: Path) -> None:
    def plant(relative: str) -> None:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(PLAIN)

    plant("users/u-1/approvals/docs.json")
    plant("users/aside.20261201T000000Z.u-2/approvals/docs.json")
    plant("users/u-3/approvals/docs.json")
    plant("users/u-3/shared-folder.marker")

    assert plain_migration.run(make(), tmp_path)

    assert OsKeyStoreProtector.is_encrypted((tmp_path / "users/u-1/approvals/docs.json").read_bytes())
    assert (tmp_path / "users/aside.20261201T000000Z.u-2/approvals/docs.json").read_bytes() == PLAIN
    assert (tmp_path / "users/u-3/approvals/docs.json").read_bytes() == PLAIN
