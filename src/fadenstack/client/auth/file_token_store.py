"""An agent's sign-in kept in a file on this device, and the lock that lets one process at a time renew it. Not in TypeScript (a
browser extension keeps its sign-in in `chrome.storage`; PORTING.md section 1 sends a desktop store to the .NET SDK's file).
.NET: `Fadenstack.Client/Auth/TokenStore.cs` (`FileTokenStore`, `ITokenStoreLock`), with `TokenSet.cs` for the JSON inside.

A Python app and a .NET app on one device share the sign-ins: the same folder (the data root's `tokens`), the same file name
for a key (the first 16 bytes of the SHA-256 of the key's UTF-8 as 32 lower-case hex digits, then `.token`), the same protected
bytes (DPAPI on Windows), the same JSON inside (snake_case names, nulls left out, dates as ISO 8601 with their offset) and the
same lock file (`<file>.lock`).
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import hashlib
import json
import os
import re
import sys
import time
import uuid
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Final, Protocol, cast

from fadenstack.client.auth.tokens import SignedInUser, TokenSet
from fadenstack.client.errors import FadenstackError
from fadenstack.client.logging import CLIENT_LOG_CATEGORY, FadenstackLogger, LogLevel, define_log, write_log
from fadenstack.client.storage import paths
from fadenstack.secrets import SecretProtectionError, SecretProtector, default_protector, read_kept, write_owner_only

__all__ = ["LOCK_WAIT", "FileTokenStore", "TokenStoreLock"]

LOCK_WAIT: Final = timedelta(seconds=60)
"""How long `FileTokenStore.lock` waits for another process's renewal."""

_KEPT_SIGN_IN_UNREADABLE: Final = define_log(
    CLIENT_LOG_CATEGORY,
    1040,
    "KeptSignInUnreadable",
    LogLevel.WARNING,
    "A kept sign-in could not be read ({Kind}); it counts as signed out",
)
"""The .NET `Log.KeptSignInUnreadable`: the kind of failure only, never the path, the key or a token."""

_RENEWAL_PREFIX: Final = "fadenstack.renewal:"
"""What `AgentTokenProvider` puts before the store key when it asks a `LockManagerLike` for a lock."""

_NEVER: Final = datetime(1, 1, 2, tzinfo=UTC)
_ESCAPED_CHARACTERS: Final = frozenset("\"<>&'+`")
"""What System.Text.Json's default encoder (`JavaScriptEncoder.Default`) writes as a u-escape within ASCII, the backtick
included: checked against the .NET SDK's own files."""
_SHORT_ESCAPES: Final = {"\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t", "\b": "\\b", "\f": "\\f"}
_DATE: Final = re.compile(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)(?::(\d\d)(?:[.,](\d{1,7}))?)?(Z|[+-]\d\d:\d\d)?", re.ASCII)
_SHARING_VIOLATIONS: Final = (32, 33)  # ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION


class TokenStoreLock(Protocol):
    """A token store that lets one holder at a time renew a sign-in, across processes where the store is shared (a file, a
    key store). The refresh token changes on every renewal, and the server ends the whole sign-in when an old one comes back;
    so `AgentTokenProvider` renews under this lock and, if another process renewed meanwhile, takes the renewed sign-in from
    the store instead. A store without it is renewed as before, per provider. The same shape as `LockManagerLike`. .NET:
    `ITokenStoreLock`."""

    def lock(self, name: str) -> AbstractAsyncContextManager[None]:
        """Waits until nobody else renews the sign-in kept under the store key `name`, and holds it until the block ends. .NET:
        `LockAsync`."""
        ...


class FileTokenStore:
    """One file per server and agent, under the data root (`fadenstack.client.storage.paths.data_root`), encrypted with DPAPI
    on Windows (`default_protector`). Also a `TokenStoreLock`, and so usable as the `locks` of an `AgentTokenProvider`. .NET:
    `FileTokenStore`."""

    def __init__(
        self,
        directory: str | os.PathLike[str] | None = None,
        *,
        protector: SecretProtector | None = None,
        logger: FadenstackLogger | None = None,
        lock_wait: timedelta = LOCK_WAIT,
    ) -> None:
        """
        `directory`: the folder; the data root's `tokens` by default. `protector`: how the files are encrypted;
        `default_protector()` by default. `logger`: where a sign-in that cannot be read is logged (the kind of failure only);
        nowhere if not given. `lock_wait`: how long `lock` waits for another process (not in .NET, which waits 60 s).
        """
        self._directory = os.fspath(directory) if directory is not None else paths.data("tokens")
        os.makedirs(self._directory, exist_ok=True)
        self._protector = protector if protector is not None else default_protector()
        self._logger = logger
        self._lock_wait = lock_wait

    async def load(self, key: str) -> TokenSet | None:
        """The kept sign-in, or None when there is none or it cannot be read: locked by another process for longer than a
        moment, another user's, or damaged. Then the user signs in again; the log names the kind of failure. .NET:
        `LoadAsync`."""
        try:
            data = await read_kept(self._path_of(key))
            return None if data is None else _decode(self._protector.unprotect(data))
        except (OSError, SecretProtectionError, ValueError) as error:
            # PARITY: the kind is the Python exception's class name; .NET logs its own (`IOException`, `CryptographicException`,
            # `JsonException`, `UnauthorizedAccessException`).
            write_log(self._logger, _KEPT_SIGN_IN_UNREADABLE, {"Kind": type(error).__name__})
            return None

    async def save(self, key: str, tokens: TokenSet) -> None:
        """Keeps the sign-in: protected, written owner-only and atomically. .NET: `SaveAsync`."""
        write_owner_only(self._path_of(key), self._protector.protect(_encode(tokens)))

    async def delete(self, key: str) -> None:
        """Forgets the sign-in. .NET: `DeleteAsync`."""
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self._path_of(key))

    def lock(self, name: str) -> AbstractAsyncContextManager[None]:
        """One renewal at a time per sign-in, across every process that keeps it in this folder: the holder keeps
        `<file>.lock` open and shared with nobody (a lock the OS releases if the process ends). The lock file is empty and
        stays. Gives up after the wait (60 s), when another process has held it that long, with a `FadenstackError`. A name
        that `AgentTokenProvider` gives a `LockManagerLike` (`fadenstack.renewal:` and the key) is the key's lock. .NET:
        `LockAsync`."""
        # PARITY: .NET's provider asks the store for the lock under the store key; the Python provider asks a
        # `LockManagerLike` under `fadenstack.renewal:<key>`, so the prefix is taken off to land on the same lock file.
        return self._locked(name.removeprefix(_RENEWAL_PREFIX))

    @asynccontextmanager
    async def _locked(self, key: str) -> AsyncGenerator[None]:
        path = self._path_of(key) + ".lock"
        started = time.monotonic()
        attempt = 1
        while True:
            try:
                release = _try_lock(path)
            except OSError as error:
                raise FadenstackError("The renewal lock of this sign-in could not be taken.", cause=error) from error
            if release is not None:
                break
            if time.monotonic() - started >= self._lock_wait.total_seconds():
                raise FadenstackError(
                    f"Another process has been renewing this sign-in for {self._lock_wait.total_seconds():.0f} s; try again."
                )
            # Another process (or provider) renews this sign-in now.
            await asyncio.sleep(min(25 * attempt, 250) / 1000)
            attempt += 1
        try:
            yield
        finally:
            release()

    def _path_of(self, key: str) -> str:
        # A lone surrogate is U+FFFD in .NET's UTF-8
        text = key.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        return os.path.join(self._directory, digest[:16].hex() + ".token")


def _try_lock(path: str) -> Callable[[], None] | None:
    """Opens `path` shared with nobody: the release, or None while another holder has it. .NET: `new FileStream(path,
    OpenOrCreate, ReadWrite, FileShare.None)`."""
    if sys.platform == "win32":
        return _try_lock_windows(path)
    import fcntl  # noqa: PLC0415

    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)  # what .NET's FileShare.None takes on Unix
    except BlockingIOError:
        os.close(descriptor)
        return None
    except BaseException:
        os.close(descriptor)
        raise

    def release() -> None:
        os.close(descriptor)

    return release


def _try_lock_windows(path: str) -> Callable[[], None] | None:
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
    generic_read_write, share_none, open_always, normal = 0xC0000000, 0, 4, 0x80
    handle = create(path, generic_read_write, share_none, None, open_always, normal, None)
    if handle is None or handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        if error in _SHARING_VIOLATIONS:
            return None
        raise ctypes.WinError(error)
    descriptor = msvcrt.open_osfhandle(handle, os.O_RDWR)

    def release() -> None:
        os.close(descriptor)  # closes the handle, too

    return release


# ---- the JSON inside: System.Text.Json with `FadenstackJson.Options` (snake_case, nulls left out) --------------------------


def _quote(text: str) -> str:
    """A JSON string as System.Text.Json's default encoder writes it: ASCII only (a character from DEL up is `\\uXXXX`, a
    surrogate pair as two), upper-case hex, and `"`, `<`, `>`, `&`, `'` and `+` escaped too."""
    parts: list[str] = ['"']
    for character in text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace"):
        code = ord(character)
        if character in _SHORT_ESCAPES:
            parts.append(_SHORT_ESCAPES[character])
        elif code < 0x20 or code >= 0x7F or character in _ESCAPED_CHARACTERS:
            if code > 0xFFFF:
                code -= 0x10000
                parts.append(f"\\u{0xD800 + (code >> 10):04X}\\u{0xDC00 + (code & 0x3FF):04X}")
            else:
                parts.append(f"\\u{code:04X}")
        else:
            parts.append(character)
    parts.append('"')
    return "".join(parts)


def _format_date(value: datetime) -> str:
    """A `DateTimeOffset` as System.Text.Json writes it: `2026-10-30T10:00:00.123+00:00`, the fraction without trailing zeros."""
    offset = value.utcoffset()
    if offset is None:
        raise ValueError("A time in a sign-in must be aware.")
    minutes = round(offset.total_seconds() / 60)
    sign = "+" if minutes >= 0 else "-"
    fraction = f".{value.microsecond:06d}".rstrip("0") if value.microsecond else ""
    return (
        f"{value.year:04d}-{value.month:02d}-{value.day:02d}T{value.hour:02d}:{value.minute:02d}:{value.second:02d}"
        f"{fraction}{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"
    )


def _encode(tokens: TokenSet) -> bytes:
    """The token set as the .NET SDK writes it: `access_token`, `access_expires_at`, `refresh_token`, `refresh_expires_at`,
    `device_id`, `agent_id`, `agent`, then `user` when there is one (`id`, `email`, `display_name` when there is one)."""
    parts = [
        f'"access_token":{_quote(tokens.access_token)}',
        f'"access_expires_at":"{_format_date(tokens.access_expires_at)}"',
        f'"refresh_token":{_quote(tokens.refresh_token)}',
        f'"refresh_expires_at":"{_format_date(tokens.refresh_expires_at)}"',
        f'"device_id":{_quote(tokens.device_id)}',
        f'"agent_id":{_quote(tokens.agent_id)}',
        f'"agent":{_quote(tokens.agent)}',
    ]
    user = tokens.user
    if user is not None:
        # PARITY: .NET keeps the user's id as a `Guid`; an id that is none leaves the user out here, as a file with it would
        # not read in .NET at all.
        try:
            guid = str(uuid.UUID(user.id))
        except ValueError:
            guid = None
        if guid is not None:
            fields = [f'"id":{_quote(guid)}', f'"email":{_quote(user.email)}']
            if user.display_name is not None:
                fields.append(f'"display_name":{_quote(user.display_name)}')
            parts.append(f'"user":{{{",".join(fields)}}}')
    return f"{{{','.join(parts)}}}".encode("ascii")


def _parse_date(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("A time in a sign-in is not text.")
    found = _DATE.fullmatch(value)
    if found is None:
        raise ValueError("A time in a sign-in is not ISO 8601.")
    year, month, day, hour, minute, second, fraction, zone = found.groups()
    try:
        moment = datetime(
            int(year),
            int(month),
            int(day),
            int(hour),
            int(minute),
            int(second or 0),
            int(((fraction or "") + "000000")[:6]),
        )
        if zone is None:
            return moment.astimezone().astimezone(UTC)  # no offset: local time, as in .NET
        offset = timedelta() if zone == "Z" else timedelta(hours=int(zone[1:3]), minutes=int(zone[4:6]))
        offset = -offset if zone[0] == "-" else offset
        return (moment - offset).replace(tzinfo=UTC)
    except OverflowError:
        raise ValueError("A time in a sign-in is out of range.") from None


def _string(fields: Mapping[str, object], name: str) -> str:
    value = fields.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("A field in a sign-in is not text.")
    return value


def _date(fields: Mapping[str, object], name: str) -> datetime:
    if name not in fields:
        # PARITY: .NET leaves `DateTimeOffset.MinValue`, which the Python provider cannot subtract its early margin from; this
        # is the next day, as far in the past.
        return _NEVER
    return _parse_date(fields[name])


def _fields(value: object) -> dict[str, object]:
    """The members of a JSON object by lower-cased name (System.Text.Json's web defaults match names without case)."""
    if not isinstance(value, dict):
        raise ValueError("A sign-in is not an object.")
    return {name.lower(): member for name, member in cast("dict[str, object]", value).items()}


def _decode(data: bytes) -> TokenSet | None:
    parsed: object = json.loads(data.decode("utf-8-sig"))
    if parsed is None:
        return None
    fields = _fields(parsed)
    user: SignedInUser | None = None
    found = fields.get("user")
    if found is not None:
        who = _fields(found)
        text = _string(who, "id")
        if len(text) != 36:
            raise ValueError("A user's id in a sign-in is not a GUID.")
        display = who.get("display_name")
        if display is not None and not isinstance(display, str):
            raise ValueError("A field in a sign-in is not text.")
        user = SignedInUser(id=str(uuid.UUID(text)), email=_string(who, "email"), display_name=display)
    return TokenSet(
        access_token=_string(fields, "access_token"),
        access_expires_at=_date(fields, "access_expires_at"),
        refresh_token=_string(fields, "refresh_token"),
        refresh_expires_at=_date(fields, "refresh_expires_at"),
        device_id=_string(fields, "device_id"),
        agent_id=_string(fields, "agent_id"),
        agent=_string(fields, "agent"),
        user=user,
    )
