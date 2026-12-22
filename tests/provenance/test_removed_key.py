"""After "Remove my data" no record is signed with the removed key: the local backend reads the key again when its file is gone
or was replaced, and a key in memory ends with the removal (OWASP ASVS 5.0 V14.2.7). .NET: `LocalProvenanceTests.cs`."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents import person_folders as person_folders_of
from fadenstack.client.storage import paths
from fadenstack.provenance import device_store, local_backend
from fadenstack.provenance.device_signer import DeviceSigner
from fadenstack.provenance.local_backend import LocalProvenanceBackend, LocalProvenanceOptions


class XorProtector:
    """What the OS key store is, here: a reversible scramble that says it encrypts."""

    encrypts = True

    def protect(self, data: bytes) -> bytes:
        return bytes(b ^ 0x5A for b in data)

    def unprotect(self, data: bytes) -> bytes:
        return bytes(b ^ 0x5A for b in data)


class PlainProtector:
    encrypts = False

    def protect(self, data: bytes) -> bytes:
        return data

    def unprotect(self, data: bytes) -> bytes:
        return data


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def own_ai() -> str:
    return paths.user_folder(paths.STANDALONE_USER_ID)


async def test_after_the_own_ais_data_was_removed_the_next_record_gets_a_new_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_backend, "default_protector", XorProtector)
    backend = LocalProvenanceBackend()
    first = await backend.signer()
    assert first.persisted
    assert await backend.signer() is first  # kept while its file is the one it came from

    person_folders_of.remove_whole(own_ai(), [])
    assert not os.path.exists(device_store.default_key_file())  # noqa: ASYNC240

    after = await backend.signer()
    assert after.key_id != first.key_id
    assert os.path.isfile(device_store.default_key_file())  # noqa: ASYNC240


async def test_a_key_file_another_app_replaced_is_read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_backend, "default_protector", XorProtector)
    backend = LocalProvenanceBackend()
    first = await backend.signer()
    file = device_store.default_key_file()
    os.remove(file)
    theirs = DeviceSigner.for_installation(file, XorProtector())  # what another app made after its own removal

    assert (await backend.signer()).key_id == theirs.key_id != first.key_id


async def test_a_key_in_memory_ends_with_the_removal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_backend, "default_protector", PlainProtector)
    backend = LocalProvenanceBackend()
    first = await backend.signer()
    assert not first.persisted
    assert await backend.signer() is first

    os.makedirs(own_ai(), exist_ok=True)
    person_folders_of.remove_whole(own_ai(), [])

    after = await backend.signer()
    assert not after.persisted
    assert after.key_id != first.key_id


async def test_an_apps_own_signer_is_kept_whatever_was_removed() -> None:
    own = DeviceSigner.ephemeral()
    backend = LocalProvenanceBackend(LocalProvenanceOptions(signer=own))
    os.makedirs(own_ai(), exist_ok=True)
    person_folders_of.remove_whole(own_ai(), [])
    assert await backend.signer() is own
