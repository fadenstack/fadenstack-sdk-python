"""Encrypts what the SDK keeps on disk (tokens, local sessions) for the current user, and the file helpers that go with it.

.NET: `Fadenstack.Client/Auth/SecretProtection.cs` (`ISecretProtector`, `DpapiSecretProtector`, `OwnerOnlyFileProtector`,
`SecretProtection`). TypeScript: `@fadenstack/agents` `secretProtection.ts` (`SecretProtector`; a browser keeps a WebCrypto key
instead, so its `protect` also takes a `context`; the files here bind by their path, as in .NET).

In Python the secrets package sits below the client, so the protector lives here, not beside the client's auth code.
`SecretProtection.DataDirectory` is not here: it needs the data root, which is the client's (`fadenstack.client.storage`).
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import os
import random
import stat
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Final, Protocol, runtime_checkable

__all__ = [
    "DpapiSecretProtector",
    "OwnerOnlyFileProtector",
    "SecretProtectionError",
    "SecretProtector",
    "can_read",
    "default_protector",
    "owner_only",
    "owner_only_failed",
    "read_kept",
    "read_shared",
    "require_owner_only",
    "use_protector",
    "write_new_owner_only",
    "write_owner_only",
]


class SecretProtectionError(Exception):
    """Data that cannot be protected or unprotected: not this protector's, changed, truncated, or refused. The message never
    carries the data. TypeScript: `SecretProtectionError`. .NET: `CryptographicException`."""


@runtime_checkable
class SecretProtector(Protocol):
    """Encrypts what the SDK keeps on disk (tokens, local sessions) for the current user. TypeScript: `SecretProtector`.
    .NET: `ISecretProtector`."""

    @property
    def encrypts(self) -> bool:
        """Whether the data is encrypted at rest (DPAPI), or only kept to the user's own file. .NET: `Encrypts`."""
        ...

    def protect(self, data: bytes) -> bytes: ...

    def unprotect(self, data: bytes) -> bytes: ...


_ENTROPY: Final = b"Fadenstack SDK v1"
"""The optional entropy of DPAPI: the text as UTF-8, as .NET's `"Fadenstack SDK v1"u8` is."""

_CRYPTPROTECT_UI_FORBIDDEN: Final = 0x1


class _DataBlob(ctypes.Structure):
    _fields_ = (("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte)))


def _dpapi(protect: bool, data: bytes) -> bytes:
    """CryptProtectData or CryptUnprotectData, current-user scope, with the SDK's entropy, no user interface."""
    if sys.platform != "win32":
        raise SecretProtectionError("DPAPI is available on Windows only.")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    blob_pointer = ctypes.POINTER(_DataBlob)
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    function.argtypes = (
        blob_pointer,
        ctypes.c_wchar_p if protect else ctypes.c_void_p,
        blob_pointer,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        blob_pointer,
    )
    function.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel32.LocalFree.restype = ctypes.c_void_p

    source = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    entropy = (ctypes.c_ubyte * len(_ENTROPY)).from_buffer_copy(_ENTROPY)
    blob_in = _DataBlob(len(data), ctypes.cast(source, ctypes.POINTER(ctypes.c_ubyte)))
    blob_entropy = _DataBlob(len(_ENTROPY), ctypes.cast(entropy, ctypes.POINTER(ctypes.c_ubyte)))
    blob_out = _DataBlob()
    ok = function(
        ctypes.byref(blob_in),
        None,
        ctypes.byref(blob_entropy),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        # The kind of failure only, never the data (OWASP ASVS 5.0 V14.2, V16.5).
        verb = "protected" if protect else "unprotected"
        raise SecretProtectionError(f"The data could not be {verb} (Windows error {ctypes.get_last_error()}).")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


class DpapiSecretProtector:
    """DPAPI, current-user scope: only this Windows user on this machine can read it. Windows only. .NET:
    `DpapiSecretProtector`."""

    @property
    def encrypts(self) -> bool:
        return True

    def protect(self, data: bytes) -> bytes:
        return _dpapi(True, data)

    def unprotect(self, data: bytes) -> bytes:
        return _dpapi(False, data)


class OwnerOnlyFileProtector:
    """No encryption: the data goes to a file only its owner may read (mode 0600). The default on macOS and Linux until the
    host turns on the OS key store (`fadenstack.secrets.use_os_key_store`). .NET: `OwnerOnlyFileProtector`."""

    @property
    def encrypts(self) -> bool:
        return False

    def protect(self, data: bytes) -> bytes:
        return data

    def unprotect(self, data: bytes) -> bytes:
        return data


_gate = threading.Lock()
_default: SecretProtector | None = None
_chosen = False


def _create() -> SecretProtector:
    return DpapiSecretProtector() if sys.platform == "win32" else OwnerOnlyFileProtector()


def default_protector() -> SecretProtector:
    """The protector the stores use unless given one: DPAPI on Windows, else what the host chose with `use_protector`, else
    owner-only files. Reading it fixes the choice: a store created now keeps this protector. .NET:
    `SecretProtection.Default`."""
    global _default, _chosen  # noqa: PLW0603
    with _gate:
        _chosen = True
        if _default is None:
            _default = _create()
        return _default


def use_protector(protector: SecretProtector) -> None:
    """Makes `protector` the default, once. Call it at start-up, before the first store or agent is created: they keep the
    protector they were created with, and data one protector wrote another may not read. Raises `RuntimeError` if the default
    was already chosen or read, `TypeError` for None. .NET: `SecretProtection.Use` (`InvalidOperationException`,
    `ArgumentNullException`)."""
    global _default, _chosen  # noqa: PLW0603
    if protector is None:  # pyright: ignore[reportUnnecessaryComparison]
        raise TypeError("protector must not be None.")
    with _gate:
        if _chosen:
            raise RuntimeError(
                "The secret protector was already chosen or used; call use_protector before the first store is created."
            )
        _default = protector
        _chosen = True


def reset_for_tests() -> None:
    """Forgets the choice, so a test can make it again. .NET: `SecretProtection.ResetForTests` (internal)."""
    global _default, _chosen  # noqa: PLW0603
    with _gate:
        _default = None
        _chosen = False


_REPLACE_FOR: Final = 10.0
"""How long, in seconds, the last step is tried while another process holds the file (Windows: a plain reader, a virus scanner,
or another writer's rename at the same moment). Two seconds were too short for six writers at once on a busy machine."""

_READ_ATTEMPTS: Final = 3
_OWNER_FILE_MODE: Final = stat.S_IRUSR | stat.S_IWUSR


def write_owner_only(path: str | os.PathLike[str], data: bytes, owner_only_step: Callable[[str], None] | None = None) -> None:
    """Writes a file only the current user may read, atomically: a reader finds the old file or the new one, never a torn
    one, and writers at the same time never clash (the last one wins). On macOS and Linux the file is made owner-only (0600)
    while it is still empty, before the data goes in; when that fails, nothing is written, the old file stays and an `OSError`
    names the kind of failure, never the path (OWASP ASVS 5.0 V14.2, data at rest). .NET: `SecretProtection.WriteOwnerOnly`.

    `owner_only_step` is the step that makes the empty file owner-only (default `require_owner_only`); tests simulate its
    failure with it.
    """
    step = require_owner_only if owner_only_step is None else owner_only_step
    target = Path(os.path.abspath(path))
    # A name of its own for every write, in the same folder, so the last step is a rename on one volume.
    temporary = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    try:
        _create_empty(temporary)
        step(str(temporary))
        with open(temporary, "r+b") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())  # on disk before the rename, so a crash leaves the old file or the new one
        _replace(temporary, target)
    except BaseException:
        _try_delete(temporary)
        raise


def write_new_owner_only(path: str | os.PathLike[str], data: bytes, owner_only_step: Callable[[str], None] | None = None) -> bool:
    """`write_owner_only` for a file that must not be there yet, such as a key: False, and nothing written, when there is one. Of
    several writers at the same time, in one process or in several, exactly one gets True. A kept file is never written over
    here (ASVS 5.0 V14.2, data at rest). .NET: `SecretProtection.WriteNewOwnerOnly`."""
    step = require_owner_only if owner_only_step is None else owner_only_step
    target = Path(os.path.abspath(path))
    temporary = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    try:
        _create_empty(temporary)
        step(str(temporary))
        with open(temporary, "r+b") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            _move_new(temporary, target)
        except OSError:
            if target.exists():
                _try_delete(temporary)
                return False
            raise
        return True
    except BaseException:
        _try_delete(temporary)
        raise


def _move_new(temporary: Path, target: Path) -> None:
    """Windows refuses an existing target itself. Elsewhere a rename would replace it, and a look first leaves a moment in which
    two writers both succeed: a hard link is refused by the system when the name is taken."""
    if sys.platform != "win32":
        try:
            os.link(temporary, target)
        except OSError as error:
            if isinstance(error, FileExistsError) or target.exists():
                raise FileExistsError(target.name) from None
            # A file system without hard links (exFAT, some network folders): the look and the rename are all there is.
        else:
            _try_delete(temporary)
            return
    os.rename(temporary, target)


def can_read(protector: SecretProtector, just_protected: bytes) -> bool:
    """Whether `protector` can decrypt just now what it has just encrypted. Asked before a kept file that cannot be read is
    written over: with a key store that is locked or was denied, the file is fine and only has to be read later. Each key store
    says so with an exception of its own kind, so any of them is a no. .NET: `SecretProtection.CanRead`."""
    try:
        protector.unprotect(just_protected)
    except Exception:
        return False
    return True


def _create_empty(path: Path) -> None:
    # Created 0600 (the umask can only narrow it), so there is not even an empty moment with a wider mode. On Windows the mode
    # is ignored.
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    os.close(descriptor)


def _replace(temporary: Path, target: Path) -> None:
    attempt = 1
    deadline = time.monotonic() + _REPLACE_FOR
    while True:
        try:
            os.replace(temporary, target)  # rename(2) on macOS and Linux; MoveFileEx on Windows
        except OSError:
            if time.monotonic() >= deadline:
                raise
            # A little at random on top, so writers that met do not try again in step.
            time.sleep((min(10 * attempt, 150) + random.randint(0, 20)) / 1000)  # noqa: S311 - not for secrets
            attempt += 1
        else:
            return


def _try_delete(path: Path) -> None:
    # left behind when it cannot go; it holds the protected bytes only, with the file's own mode
    with contextlib.suppress(OSError):
        path.unlink()


def read_shared(path: str | os.PathLike[str]) -> bytes:
    """Reads a file `write_owner_only` wrote, sharing it so that a writer's rename goes ahead meanwhile (on Windows a plain
    read holds it up); this read keeps the bytes it opened. .NET: `SecretProtection.ReadShared`."""
    if sys.platform == "win32":
        return _read_shared_windows(os.fspath(path))
    with open(path, "rb") as stream:
        return stream.read()


def _read_shared_windows(path: str) -> bytes:
    if sys.platform != "win32":  # read by the type checker, too: the rest is Windows only
        raise OSError("Windows only")
    import msvcrt  # noqa: PLC0415

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = (
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    )
    create.restype = ctypes.c_void_p
    generic_read, share_all, open_existing, normal = 0x80000000, 0x7, 3, 0x80  # share read, write and delete
    handle = create(path, generic_read, share_all, None, open_existing, normal, None)
    if handle is None or handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY)
    with os.fdopen(descriptor, "rb") as stream:
        return stream.read()


async def read_kept(path: str | os.PathLike[str]) -> bytes | None:
    """Reads a kept file the way `read_shared` does, trying again for a moment while another process holds it (a scanner, a
    backup). None when there is no such file or folder; an `OSError` when it stays unreadable, which the stores read as
    "nothing kept". .NET: `SecretProtection.ReadKeptAsync`."""
    attempt = 1
    while True:
        try:
            return read_shared(path)
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError:
            if attempt >= _READ_ATTEMPTS:
                raise
            await asyncio.sleep(0.05 * attempt)
            attempt += 1


def require_owner_only(file: str | os.PathLike[str]) -> None:
    """Makes a file owner-only (0600) on macOS and Linux, and checks that it is: a file system that cannot (a FAT or SMB
    mount) fails the write instead of leaving the file readable by others. .NET: `SecretProtection.RequireOwnerOnly`."""
    if sys.platform == "win32":
        return  # the user profile is the user's; DPAPI encrypts
    try:
        os.chmod(file, _OWNER_FILE_MODE)
    except OSError as error:
        raise owner_only_failed(type(error).__name__) from None
    if stat.S_IMODE(os.stat(file).st_mode) & ~_OWNER_FILE_MODE:
        raise owner_only_failed("the file system keeps a wider mode")


def owner_only_failed(kind: str) -> OSError:
    """The error when a file cannot be made owner-only: the kind of failure, never the path (it names the user). .NET:
    `SecretProtection.OwnerOnlyFailed`."""
    return OSError(f"A file only its owner may read could not be made ({kind}); nothing was written.")


def owner_only(path: str | os.PathLike[str], *, directory: bool) -> None:
    """Best effort: tightens a folder (0700) or a file (0600) on macOS and Linux, and says nothing when it cannot. .NET:
    `SecretProtection.OwnerOnly`."""
    if sys.platform == "win32":
        return  # the user profile is the user's; DPAPI encrypts
    with contextlib.suppress(OSError):
        os.chmod(path, 0o700 if directory else 0o600)
