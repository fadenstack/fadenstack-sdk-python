"""The default protector is process-wide state: these tests reset it around each case. .NET:
`Fadenstack.Secrets.Tests/SecretProtectionUseTests.cs`.

Not ported: `Use_sets_the_default_and_stores_created_afterwards_take_it` needs the token store (`FileTokenStore`), which is not
ported yet; the first half (the default is the protector given) is kept here.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.secrets import (
    DpapiSecretProtector,
    OwnerOnlyFileProtector,
    default_protector,
    use_os_key_store,
    use_protector,
)
from fadenstack.secrets.os_key_store_protector import OsKeyStoreProtector
from fadenstack.secrets.secret_protection import SecretProtector, reset_for_tests

from .fakes import FakeKeyStore


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    reset_for_tests()
    yield
    reset_for_tests()


def test_use_sets_the_default() -> None:
    protector = OsKeyStoreProtector(FakeKeyStore())
    use_protector(protector)
    assert default_protector() is protector


def test_a_second_use_is_refused() -> None:
    use_protector(OwnerOnlyFileProtector())
    with pytest.raises(RuntimeError, match="already chosen"):
        use_protector(OwnerOnlyFileProtector())


def test_use_after_the_default_was_read_is_refused_and_the_default_does_not_change() -> None:
    first = default_protector()
    with pytest.raises(RuntimeError, match="already chosen"):
        use_protector(OwnerOnlyFileProtector())
    assert default_protector() is first


def test_use_refuses_none() -> None:
    with pytest.raises(TypeError):
        use_protector(None)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]


def test_the_default_is_dpapi_on_windows_and_owner_only_files_elsewhere() -> None:
    expected: type[SecretProtector] = DpapiSecretProtector if sys.platform == "win32" else OwnerOnlyFileProtector
    assert isinstance(default_protector(), expected)


@pytest.mark.skipif(sys.platform != "win32", reason="elsewhere it would touch the real Keychain or Secret Service")
def test_use_os_key_store_makes_the_factorys_protector_the_default_when_it_works(tmp_path: Path) -> None:
    assert use_os_key_store(data_root=tmp_path)
    assert isinstance(default_protector(), DpapiSecretProtector)
