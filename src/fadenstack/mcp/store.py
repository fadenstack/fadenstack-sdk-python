"""Where the person's own MCP servers are kept, and the device's audit log of their switches. TypeScript: `@fadenstack/mcp`
`store.ts`. .NET: the desktop's `McpServerStore`, `McpServerEntry` and `McpAuditLog` (`Fadenstack.Mcp`).

Python adaptations:

- TypeScript's `IndexedDbMcpServerStore` is `FileMcpServerStore` here, as the .NET SDK has it: where TypeScript keeps data in
  the browser, a Python app keeps the .NET SDK's file, so a Python app and a .NET app of one OS user read and write the same
  list. The file is `users/<user>/mcp/servers.dat` (`{"version":1,"servers":[...]}`), sealed whole with the SDK's
  `SecretProtector` (DPAPI on Windows), read again under the lock `servers.dat.lock` before each change, and moved aside as
  `servers.dat.unreadable` at the next save when it could not be read. Where the protector does not encrypt, the list lives in
  memory only (`keeps_on_disk`), as in .NET.
- A program entry (`command`, `arguments`, `workingFolder`, `environment`, `programPin`) is listed, saved and removed as an
  HTTP one. A program is pinned when it is saved (`program_pin.pin_of`), as .NET's `Add` and `Update` pin it; `repin` and
  `pin_if_missing` are .NET's `Repin` and `PinIfMissing`. Any key this SDK does not know (a later version's) is never dropped or
  changed: the file is edited as JSON, and only the keys this SDK owns are written.
- PARITY: an entry whose label is not `^[a-z0-9-]{1,32}$` (what .NET's reader keeps) is left in the file untouched and never
  listed, found, changed or removed; saving such a label is refused (`McpConfigError`, `LABEL_INVALID`). A file whose `version`
  is above 1 is listed but never changed (`McpStoreNewerVersionError`; .NET rewrites it as version 1).
- `MemoryMcpServerStore` is TypeScript's; `open_mcp_server_store` follows the person (the agent's principal) as the
  IndexedDB store does, one list per user folder.
"""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import hashlib
import json
import math
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol, cast

from fadenstack.agents.store_support import TimeText, dotnet_json, dotnet_time, parse_instant
from fadenstack.agents.user_data import STANDALONE_PRINCIPAL, StorePrincipal
from fadenstack.client.storage import paths
from fadenstack.mcp.errors import McpConfigError, McpConfigProblem, McpStoreError, McpStoreNewerVersionError
from fadenstack.mcp.program_pin import McpProgramPin, pin_of
from fadenstack.mcp.servers import McpServerRecord, RaisedClass, record_of
from fadenstack.secrets import (
    SecretProtectionError,
    SecretProtector,
    default_protector,
    owner_only,
    read_shared,
    write_owner_only,
)

__all__ = [
    "MCP_AUDIT_MAX",
    "FileMcpServerStore",
    "McpAuditEntry",
    "McpServerStore",
    "MemoryMcpServerStore",
    "StorePrincipal",
    "StoredMcpServer",
    "UserMcpServerStore",
    "open_mcp_server_store",
    "shared_file_labels",
]

MCP_AUDIT_MAX: Final = 500
"""How many lines the audit log keeps in memory (the file rotates by size, as .NET's does). TypeScript: `MCP_AUDIT_MAX`."""

FILE_NAME: Final = "servers.dat"
"""The file in the user's `mcp` folder. .NET: `McpServerStore.FileName`."""
LOCK_FILE_NAME: Final = FILE_NAME + ".lock"
"""The empty file beside it whose lock keeps two apps' changes apart; it never holds data."""
AUDIT_FILE_NAME: Final = "audit.jsonl"
"""The audit log beside the list. .NET: `McpAuditLog.FileName`."""

_LOCK_WAIT: Final = 5.0
_AUDIT_MAX_BYTES: Final = 1024 * 1024
_AUDIT_KEEP: Final = 3
_DEFAULT_CALL_TIMEOUT_SECONDS: Final = 120
_TYPED_ORIGIN: Final = "typed"
_SHARED_LABEL: Final = re.compile(r"[a-z0-9-]{1,32}")
"""The labels the shared file holds. .NET: `McpServerValidator.IsLabel`, which its reader applies to every entry."""


@dataclass(frozen=True, slots=True, kw_only=True)
class McpAuditEntry:
    """One change the person made that the device keeps for audit: when, what, the server's source (its origin, never a path,
    query or token), on or off, the version of the warning confirmed before turning it on, and who. .NET: `McpAuditEntry`."""

    event: str
    """`local_mcp.plain_http`: the switch "Allow plain http on the local network"; for a program `local_mcp.program_changed` (it
    did not start; the state is the kind: `hash`, `path`, `missing`), `local_mcp.program_confirmed` ("Use the new program") and
    `local_mcp.program_pinned` (pinned at its first successful start; the state is `first_start`)."""
    at: datetime
    """When, an aware UTC time."""
    source: str
    """The server's origin, `http://host[:port]`; for a program the server's label, never a path."""
    state: str
    """`on` or `off`; for a program see `event`."""
    warning_version: str | None
    """The warning's version, when turning it on; None when turning it off. TypeScript: `warning_version`."""
    person: str
    """`<tenant>/<user>`, or `standalone`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredMcpServer(McpServerRecord):
    """A record as the store hands it back. TypeScript: `StoredMcpServer`."""

    headers_unreadable: bool = False
    """The headers could not be decrypted: the record comes with no headers, off. TypeScript: `headersUnreadable`."""


class McpServerStore(Protocol):
    """Where the person's own MCP servers are kept (.NET: the desktop's `McpServerStore`, which is a file). Every change tells
    the listeners, and the module reads the servers again at the start of the agent's next turn. The header values are secrets:
    the stores that persist them seal them."""

    async def list(self) -> builtins.list[StoredMcpServer]:
        """The servers kept, by label, headers in the clear."""
        ...

    async def get(self, label: str) -> StoredMcpServer | None: ...

    async def save(self, server: McpServerRecord, previous_label: str | None = None) -> None:
        """Keeps the server, replacing one of the same label; when it was renamed (`previous_label`) the record it came from is
        removed in the same step. Raises `McpStoreError` when its label is taken by another server (labels are unique without
        regard to case). The store does not check the rules of an entry (`check_server`): the module does before it saves."""
        ...

    async def remove(self, label: str) -> bool:
        """Removes the server; whether there was one."""
        ...

    async def repin(self, label: str) -> bool:
        """The person confirmed the program as it is now ("Use the new program"): it is pinned again. False when there is no
        such program server, or its command names no file that can be read (nothing is changed then). .NET: `Repin`."""
        ...

    async def pin_if_missing(self, label: str, pin: McpProgramPin) -> bool:
        """Pins a program that has no pin yet (an entry kept before pins: it is pinned at its next successful start, once) to
        `pin`, the program as that start saw it. False when there is no such server or it has a pin already. .NET:
        `PinIfMissing`."""
        ...

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Calls `listener` after a change; returns the unsubscribe. TypeScript: `onChanged`."""
        ...

    async def append_audit(self, entry: McpAuditEntry) -> None:
        """Adds a line to the device's audit log of the person's switches, kept with the servers (deleted with the person's
        data). Nothing in it leaves the device. TypeScript: `appendAudit`. .NET: `McpAuditLog.Append`."""
        ...

    async def audit(self) -> builtins.list[McpAuditEntry]:
        """The audit log, oldest first."""
        ...

    def close(self) -> None:
        """Releases what the store holds open."""
        ...


class _Observers:
    def __init__(self) -> None:
        self._listeners: builtins.list[Callable[[], None]] = []

    def add(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def remove() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        return remove

    def tell(self) -> None:
        for listener in list(self._listeners):
            with contextlib.suppress(Exception):  # a listener that fails never fails the change
                listener()


def _same_label(a: str, b: str) -> bool:
    return a.lower() == b.lower()


def _stored(record: McpServerRecord, *, unreadable: bool = False) -> StoredMcpServer:
    return StoredMcpServer(
        label=record.label,
        url=record.url,
        headers=dict(record.headers),
        enabled=record.enabled and not unreadable,
        trusted=record.trusted,
        tool_classes=dict(record.tool_classes),
        call_timeout=record.call_timeout,
        imported_from=record.imported_from,
        reviewed=record.reviewed,
        plain_http_in_lan=record.plain_http_in_lan,
        command=record.command,
        arguments=tuple(record.arguments),
        working_folder=record.working_folder,
        environment=dict(record.environment),
        program_pin=record.program_pin,
        headers_unreadable=unreadable,
    )


def _same_program(a: McpServerRecord | None, b: McpServerRecord) -> bool:
    """The same file is started: the command, its first argument (a script) and the folder it starts in are the same. .NET:
    `McpServerStore.SameProgram`."""
    return (
        a is not None
        and a.is_program
        and b.is_program
        and a.command == b.command
        and (a.arguments[0] if a.arguments else "") == (b.arguments[0] if b.arguments else "")
        and (a.working_folder or "") == (b.working_folder or "")
    )


def _pinned(server: McpServerRecord, old: McpServerRecord | None) -> McpServerRecord:
    """The record with its pin as .NET's `Add` and `Update` set it: a program is pinned as it is now, whatever pin it came with
    (adding it is the person's word on it); one that stays the same program keeps its pin (an edit of the timeout is no word on
    the program); an address has none."""
    if not server.is_program:
        return replace(server, program_pin=None)
    pin = old.program_pin if _same_program(old, server) and old is not None else pin_of(server)
    return replace(server, program_pin=pin)


class MemoryMcpServerStore:
    """The servers in memory: for a host with nowhere to keep them, and for tests. Nothing is written anywhere, so nothing is
    sealed. TypeScript: `MemoryMcpServerStore`."""

    def __init__(self) -> None:
        self._servers: dict[str, McpServerRecord] = {}
        self._audit: builtins.list[McpAuditEntry] = []
        self._observers = _Observers()

    async def append_audit(self, entry: McpAuditEntry) -> None:
        self._audit.append(entry)
        if len(self._audit) > MCP_AUDIT_MAX:
            del self._audit[: len(self._audit) - MCP_AUDIT_MAX]

    async def audit(self) -> builtins.list[McpAuditEntry]:
        return list(self._audit)

    async def list(self) -> builtins.list[StoredMcpServer]:
        return [_stored(s) for s in sorted(self._servers.values(), key=lambda s: s.label)]

    async def get(self, label: str) -> StoredMcpServer | None:
        found = self._servers.get(label)
        return _stored(found) if found is not None else None

    async def save(self, server: McpServerRecord, previous_label: str | None = None) -> None:
        old = self._servers.get(previous_label if previous_label is not None else server.label)
        kept = _copy(await asyncio.to_thread(_pinned, server, old))
        for other in self._servers:
            if other not in (kept.label, previous_label) and _same_label(other, kept.label):
                raise McpStoreError(f"The label '{kept.label}' is taken.")
        if previous_label is not None and previous_label != kept.label and kept.label in self._servers:
            # PARITY: TypeScript's store lets a rename replace the server that has the new label; .NET's `Update` refuses it
            # (`LabelTaken`), and so does this: a rename never deletes another server.
            raise McpStoreError(f"The label '{kept.label}' is taken.")
        if previous_label is not None and previous_label != kept.label:
            self._servers.pop(previous_label, None)
        self._servers[kept.label] = kept
        self._observers.tell()

    async def remove(self, label: str) -> bool:
        had = self._servers.pop(label, None) is not None
        if had:
            self._observers.tell()
        return had

    async def repin(self, label: str) -> bool:
        found = self._servers.get(label)
        pin = await asyncio.to_thread(pin_of, found) if found is not None and found.is_program else None
        if found is None or pin is None:
            return False
        self._servers[label] = replace(found, program_pin=pin)
        self._observers.tell()
        return True

    async def pin_if_missing(self, label: str, pin: McpProgramPin) -> bool:
        found = self._servers.get(label)
        if found is None or not found.is_program or found.program_pin is not None:
            return False
        self._servers[label] = replace(found, program_pin=pin)
        self._observers.tell()
        return True

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        return self._observers.add(listener)

    def close(self) -> None:
        """Nothing is held open."""


def _copy(server: McpServerRecord) -> McpServerRecord:
    return record_of(
        label=server.label,
        url=server.url,
        headers=server.headers,
        enabled=server.enabled,
        trusted=server.trusted,
        tool_classes=server.tool_classes,
        call_timeout=server.call_timeout,
        imported_from=server.imported_from,
        reviewed=server.reviewed,
        plain_http_in_lan=server.plain_http_in_lan,
        command=server.command,
        arguments=server.arguments,
        working_folder=server.working_folder,
        environment=server.environment,
        program_pin=server.program_pin,
    )


# ---- the file ------------------------------------------------------------------------------------------------------------


class _ExclusiveFile:
    """An exclusive lock on a file, shared by the apps of every SDK: on Windows the file is opened without sharing (as .NET's
    `FileShare.None`), elsewhere it carries an `flock` (what .NET's `FileShare.None` is on Unix). `acquire` says False while
    another holds it."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._descriptor: int | None = None
        self._handle: int | None = None

    def acquire(self) -> bool:
        if sys.platform == "win32":
            return self._acquire_windows()
        import fcntl  # noqa: PLC0415

        descriptor = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            return False
        except BaseException:
            os.close(descriptor)
            raise
        self._descriptor = descriptor
        return True

    def _acquire_windows(self) -> bool:
        if sys.platform != "win32":  # read by the type checker, too: the rest is Windows only
            raise OSError("Windows only")
        import ctypes  # noqa: PLC0415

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
        generic_read_write, no_sharing, open_always, normal = 0xC0000000, 0, 4, 0x80
        handle = create(self._path, generic_read_write, no_sharing, None, open_always, normal, None)
        if handle is None or handle == ctypes.c_void_p(-1).value:
            error = ctypes.get_last_error()
            if error in (32, 33):  # a sharing or lock violation: another holds it
                return False
            raise ctypes.WinError(error)
        self._handle = handle
        return True

    def release(self) -> None:
        if self._descriptor is not None:
            with contextlib.suppress(OSError):
                os.close(self._descriptor)  # closing releases the flock
            self._descriptor = None
        if sys.platform == "win32" and self._handle is not None:
            import ctypes  # noqa: PLC0415

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
            kernel32.CloseHandle(self._handle)
            self._handle = None


class _Held:
    """The lock held while a change runs, or none (in memory, or when it could not be had in time)."""

    def __init__(self, lock: _ExclusiveFile | None) -> None:
        self._lock = lock

    def __enter__(self) -> _Held:
        return self

    def __exit__(self, *_: object) -> None:
        if self._lock is not None:
            self._lock.release()


_NOT_TEXT: Final = "\0"
"""What stands for a program's argument or variable that is no text in the file. The validator refuses a NUL, so such an entry is
never started with a list other than the one in the file (the pin would still pass). PARITY: .NET's file shape types these as
text, so it cannot read such an entry at all."""


MAX_LIST_BYTES: Final = 4 * 1024 * 1024
"""The largest `servers.dat` that is read. PARITY: .NET reads the file whole with no limit; a file over this is unreadable (kept
aside at the next save, as a damaged one is) so that a huge file cannot exhaust memory. OWASP ASVS 5.0 V15 (resource limits)."""


def _read_bounded(path: str) -> bytes:
    """`read_shared`, refused (`ValueError`) when the file is larger than `MAX_LIST_BYTES`."""
    if os.path.getsize(path) > MAX_LIST_BYTES:
        raise ValueError("The list is too large.")
    data = read_shared(path)
    if len(data) > MAX_LIST_BYTES:
        raise ValueError("The list is too large.")
    return data


def _pairs(value: object, *, keep_bad: bool = False) -> dict[str, str]:
    """`[{"name":..,"value":..}, ...]` as a mapping; a pair that is not two texts is left out (a program's variable whose value
    is no text stays, as `_NOT_TEXT`, with `keep_bad`)."""
    result: dict[str, str] = {}
    if isinstance(value, list):
        for pair in cast("list[object]", value):
            if isinstance(pair, dict):
                item = cast("dict[str, object]", pair)
                name, text = item.get("name"), item.get("value")
                if isinstance(name, str) and isinstance(text, str):
                    result[name] = text
                elif isinstance(name, str) and keep_bad:
                    result[name] = _NOT_TEXT
    return result


def _is_http(raw: object) -> bool:
    """An entry that is an address, not a program (.NET: `Command` is null)."""
    if not isinstance(raw, dict):
        return False
    item = cast("dict[str, object]", raw)
    return isinstance(item.get("label"), str) and isinstance(item.get("url"), str) and item.get("command") is None


def _is_program(raw: object) -> bool:
    """An entry that starts a program (.NET: `Command` is set)."""
    if not isinstance(raw, dict):
        return False
    item = cast("dict[str, object]", raw)
    return isinstance(item.get("label"), str) and isinstance(item.get("command"), str)


def _listed(raw: object) -> bool:
    """An entry the module is offered: an address or a program whose label the .NET reader keeps (`^[a-z0-9-]{1,32}$`).

    PARITY: .NET's `Parse` drops every entry whose label fails `McpServerValidator.IsLabel`, and its next save writes the list
    without it. TypeScript (and `check_server`) allow wider labels. An entry with such a label stays in the file untouched, and
    is never listed, found, changed or removed here, so what the other apps see of the list is what this store sees."""
    return (_is_http(raw) or _is_program(raw)) and _SHARED_LABEL.fullmatch(
        cast("str", cast("dict[str, object]", raw)["label"])
    ) is not None


_NEVER: Final = datetime(1, 1, 1, tzinfo=UTC)
"""What .NET's `DateTimeOffset` reads when a pin has no time."""


def _pin_view(raw: object) -> McpProgramPin | None:
    """A pin as .NET's reader keeps it: one with a path and a hash."""
    if not isinstance(raw, dict):
        return None
    item = cast("dict[str, object]", raw)
    path, sha = item.get("path"), item.get("sha256")
    if not isinstance(path, str) or path == "" or not isinstance(sha, str) or sha == "":
        return None
    script, script_sha, at = item.get("scriptPath"), item.get("scriptSha256"), item.get("pinnedAt")
    return McpProgramPin(
        path=path,
        sha256=sha,
        script_path=script if isinstance(script, str) else None,
        script_sha256=script_sha if isinstance(script_sha, str) else None,
        pinned_at=(parse_instant(at) if isinstance(at, str) else None) or _NEVER,
    )


def _pin_raw(pin: McpProgramPin) -> dict[str, Any]:
    """A pin as .NET writes it: its keys in its order, a missing script left out."""
    raw: dict[str, Any] = {"path": pin.path, "sha256": pin.sha256}
    if pin.script_path is not None:
        raw["scriptPath"] = pin.script_path
    if pin.script_sha256 is not None:
        raw["scriptSha256"] = pin.script_sha256
    raw["pinnedAt"] = TimeText(dotnet_time(pin.pinned_at))
    return raw


def _view(raw: Mapping[str, Any]) -> StoredMcpServer:
    """An entry of the file as the SDK's record. A key this SDK does not know is ignored here and kept in the file."""
    enabled = raw.get("enabled", True) is True
    seconds = raw.get("callTimeoutSeconds")
    timeout = (
        timedelta(seconds=seconds)
        if isinstance(seconds, int) and not isinstance(seconds, bool) and seconds != _DEFAULT_CALL_TIMEOUT_SECONDS and seconds > 0
        else None
    )
    origin = raw.get("origin")
    raised: dict[str, RaisedClass] = {}
    tool_classes = raw.get("toolClasses")
    if isinstance(tool_classes, dict):
        # Only "read" and "write" are kept; anything else (a hand edit, a later version) leaves the tool as it arrives.
        for tool, word in cast("dict[str, object]", tool_classes).items():
            if isinstance(word, str) and word.lower() in ("read", "write"):
                raised[tool] = RaisedClass(word.lower())
    program = _is_program(raw)
    arguments = raw.get("arguments")
    folder = raw.get("workingFolder")
    return StoredMcpServer(
        label=cast("str", raw["label"]),
        url="" if program else cast("str", raw["url"]),
        headers={} if program else _pairs(raw.get("headers")),
        enabled=enabled,
        trusted=raw.get("trusted") is True,
        tool_classes=raised,
        call_timeout=timeout,
        imported_from=origin if isinstance(origin, str) and origin not in ("", _TYPED_ORIGIN) else None,
        reviewed=raw.get("reviewed") is not False,
        plain_http_in_lan=raw.get("plainHttpInLan") is True,
        command=cast("str", raw["command"]) if program else None,
        arguments=tuple(a if isinstance(a, str) else _NOT_TEXT for a in cast("list[object]", arguments))
        if program and isinstance(arguments, list)
        else (),
        working_folder=folder if program and isinstance(folder, str) else None,
        environment=_pairs(raw.get("environment"), keep_bad=True) if program else {},
        program_pin=_pin_view(raw.get("programPin")) if program else None,
    )


def _same_view(a: McpServerRecord, b: McpServerRecord) -> dict[str, bool]:
    return {
        "enabled": a.enabled == b.enabled,
        "headers": dict(a.headers) == dict(b.headers),
        "callTimeoutSeconds": a.call_timeout == b.call_timeout,
        "origin": a.imported_from == b.imported_from,
        "trusted": a.trusted == b.trusted,
        "toolClasses": dict(a.tool_classes) == dict(b.tool_classes),
        "plainHttpInLan": a.plain_http_in_lan == b.plain_http_in_lan,
        "reviewed": a.reviewed == b.reviewed,
        "url": a.url == b.url,
        "label": a.label == b.label,
        "command": a.command == b.command,
        "arguments": tuple(a.arguments) == tuple(b.arguments),
        "workingFolder": a.working_folder == b.working_folder,
        "environment": dict(a.environment) == dict(b.environment),
        "programPin": a.program_pin == b.program_pin,
    }


def _timeout_seconds(timeout: timedelta | None) -> int:
    """The seconds a call may take, as .NET keeps them: a whole number, at least 1.

    PARITY: TypeScript keeps `callTimeoutS` as any positive number; .NET's file has whole seconds (`callTimeoutSeconds`, 120 for
    none). A fraction is kept rounded up; 120 seconds reads back as none, which comes to the same limit."""
    if timeout is None:
        return _DEFAULT_CALL_TIMEOUT_SECONDS
    return max(1, math.ceil(timeout.total_seconds()))


def _merged(old: Mapping[str, Any] | None, record: McpServerRecord) -> dict[str, Any]:
    """The entry as the file keeps it: the old entry with every key it had (a later version's too), and the keys this SDK owns
    set from `record` where they differ from what the old entry says, so an entry written by .NET keeps its own spelling (the
    order and the duplicates of its headers or environment, a timeout of 120) when nothing about it changed. An entry that
    changes its kind (an address becomes a program, or the other way) is written anew: .NET writes an entry from its own
    fields, so the keys of the other kind go."""
    if old is not None and _is_program(old) != record.is_program:
        old = None
    out: dict[str, Any] = dict(old) if old is not None else {}
    same: dict[str, bool] = _same_view(_view(old), record) if old is not None else {}

    def put(key: str, value: object, *, keep: bool) -> None:
        if old is not None and keep:
            return
        out[key] = value

    def optional(key: str, value: object | None, *, keep: bool) -> None:
        if old is not None and keep:
            return
        if value is None:
            out.pop(key, None)
        else:
            out[key] = value

    out["label"] = record.label
    put("enabled", record.enabled, keep=same.get("enabled", False))

    def pairs(values: Mapping[str, str]) -> list[dict[str, str]]:
        return [{"name": n, "value": v} for n, v in values.items()]

    def arrays(key: str, value: list[Any], *, owned: bool) -> None:
        """The three arrays .NET always writes (`arguments`, `environment`, `headers`): the ones of the kind this entry is hold
        its values; the others are written empty, and an entry that has them already keeps them as they are."""
        if old is not None and ((not owned and key in old) or (owned and same.get(key, False))):
            return
        out[key] = value

    program = record.is_program
    if program:
        put("command", record.command, keep=same.get("command", False))
    arrays("arguments", list(record.arguments) if program else [], owned=program)
    if program:
        optional("workingFolder", record.working_folder, keep=same.get("workingFolder", False))
    arrays("environment", pairs(record.environment) if program else [], owned=program)
    if not program:
        put("url", record.url, keep=same.get("url", False))
    arrays("headers", pairs(record.headers) if not program else [], owned=not program)
    put("callTimeoutSeconds", _timeout_seconds(record.call_timeout), keep=same.get("callTimeoutSeconds", False))
    put("origin", record.imported_from or _TYPED_ORIGIN, keep=same.get("origin", False))
    optional("trusted", True if record.trusted else None, keep=same.get("trusted", False))
    optional(
        "toolClasses",
        {tool: str(raised) for tool, raised in record.tool_classes.items()} or None,
        keep=same.get("toolClasses", False),
    )
    if not record.is_program:
        optional("plainHttpInLan", True if record.plain_http_in_lan else None, keep=same.get("plainHttpInLan", False))
    else:
        optional(
            "programPin",
            _pin_raw(record.program_pin) if record.program_pin is not None else None,
            keep=same.get("programPin", False),
        )
    # PARITY: `reviewed` is a key only this SDK writes (.NET has no "imported, not switched on yet"); a .NET save drops it.
    optional("reviewed", False if not record.reviewed else None, keep=same.get("reviewed", False))
    return out


def _sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def _canonical(root: object) -> str:
    return json.dumps(root, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


class FileMcpServerStore:
    """The person's MCP servers on this computer, kept in the signed-in Fadenstack user's own folder and sealed with the SDK's
    `SecretProtector` (see the module docstring for the file). Where the protector does not encrypt, the list is kept in memory
    only (`keeps_on_disk`). A file that cannot be read (another key, damaged) leaves an empty list and `unreadable` set; it is
    moved aside, not overwritten, by the next save. Several apps keep one list (Word and Excel, Office and the desktop): every
    change reads the file again first, under a lock on `servers.dat.lock` beside it that other processes respect, and is made
    to the list as it is then, so no app's change is lost to another's save. .NET: `McpServerStore`."""

    FILE_NAME: Final = FILE_NAME
    LOCK_FILE_NAME: Final = LOCK_FILE_NAME

    def __init__(self, folder: str | os.PathLike[str], protector: SecretProtector | None = None) -> None:
        """`folder`: the folder of the file; created when something is saved. `protector`: what encrypts the file;
        `default_protector()` if not given."""
        self._folder = os.fspath(folder)
        self._file = os.path.join(self._folder, FILE_NAME)
        self._protector = protector if protector is not None else default_protector()
        self._gate = threading.RLock()
        self._root: dict[str, Any] = {"version": 1}
        self._raw: builtins.list[Any] = []
        self._seen: bytes | None = None
        self.unreadable: bool = False
        """A saved file could not be read: the list starts empty, and the file is kept aside at the next save."""
        self._observers = _Observers()
        self._memory_audit: builtins.list[McpAuditEntry] = []
        self._load()

    @classmethod
    def for_user(cls, user_id: str, protector: SecretProtector | None = None) -> FileMcpServerStore:
        """The store of one Fadenstack user: `users/<id>/mcp` in the OS user's data folder. .NET: `McpServerStore.ForUser`."""
        return cls(os.path.join(paths.user_folder(user_id), "mcp"), protector)

    @classmethod
    def for_standalone(cls, protector: SecretProtector | None = None) -> FileMcpServerStore:
        """The store of the standalone principal (no Fadenstack server): one list for each OS user, which the desktop and Office
        share. .NET: `McpServerStore.ForStandalone`."""
        return cls.for_user(paths.STANDALONE_USER_ID, protector)

    @property
    def keeps_on_disk(self) -> bool:
        """True when the list is written to disk (encrypted); false when it lives in memory until the app closes. .NET:
        `KeepsOnDisk`."""
        return self._protector.encrypts

    @property
    def folder(self) -> str:
        """The folder of the file (and of the audit log)."""
        return self._folder

    # ---- the public side, awaited ----

    async def list(self) -> builtins.list[StoredMcpServer]:
        return await asyncio.to_thread(self._list)

    async def get(self, label: str) -> StoredMcpServer | None:
        return await asyncio.to_thread(self._get, label)

    async def save(self, server: McpServerRecord, previous_label: str | None = None) -> None:
        # A program is hashed before the list's gate and lock: a big program must not hold up another app's change.
        if server.is_program:
            old = await self.get(previous_label if previous_label is not None else server.label)
            server = await asyncio.to_thread(_pinned, server, old)
        else:
            server = _pinned(server, None)
        if await asyncio.to_thread(self._save, server, previous_label):
            self._observers.tell()  # a save that changes nothing tells nobody, as .NET's `SetEnabled` and `SetTrusted` do

    async def remove(self, label: str) -> bool:
        had = await asyncio.to_thread(self._remove, label)
        if had:
            self._observers.tell()
        return had

    async def repin(self, label: str) -> bool:
        found = await self.get(label)
        pin = await asyncio.to_thread(pin_of, found) if found is not None and found.is_program else None
        if pin is None or not await asyncio.to_thread(self._set_pin, label, pin, only_if_missing=False):
            return False
        self._observers.tell()
        return True

    async def pin_if_missing(self, label: str, pin: McpProgramPin) -> bool:
        if not await asyncio.to_thread(self._set_pin, label, pin, only_if_missing=True):
            return False
        self._observers.tell()
        return True

    async def labels_in_use(self) -> builtins.list[str]:
        """The label of every entry of the file, lower case: the servers this SDK runs and the ones it does not (programs), and
        the ones the .NET reader leaves out. The labels a new server must not take."""
        return await asyncio.to_thread(self._labels_in_use)

    async def reload(self) -> bool:
        """Reads the list again when another app changed the file since this store last read or wrote it. True, and the
        listeners, when the list is different now. A file that cannot be read for the moment leaves the list as it is. .NET:
        `Reload`."""
        changed = await asyncio.to_thread(self._reload)
        if changed:
            self._observers.tell()
        return changed

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        return self._observers.add(listener)

    async def append_audit(self, entry: McpAuditEntry) -> None:
        await asyncio.to_thread(self._append_audit, entry)

    async def audit(self) -> builtins.list[McpAuditEntry]:
        return await asyncio.to_thread(self._audit)

    def close(self) -> None:
        """Nothing is held open between calls."""

    # ---- the work, on a thread ----

    def _list(self) -> builtins.list[StoredMcpServer]:
        with self._gate, self._held():
            self._refresh()
            return sorted((_view(cast("Mapping[str, Any]", r)) for r in self._raw if _listed(r)), key=lambda s: s.label)

    def _labels_in_use(self) -> builtins.list[str]:
        with self._gate, self._held():
            self._refresh()
            return [label.lower() for label in (_label_of(e) for e in self._raw) if label is not None]

    def _get(self, label: str) -> StoredMcpServer | None:
        for server in self._list():
            if server.label == label:
                return server
        return None

    def _save(self, server: McpServerRecord, previous_label: str | None) -> bool:
        """True when the list is different afterwards."""
        kept = _copy(server)
        if _SHARED_LABEL.fullmatch(kept.label) is None:
            # PARITY: TypeScript's labels (`check_server`: up to 40 characters, spaces, dots and underscores too) are wider than
            # the file's: .NET's reader leaves out every entry whose label is not `^[a-z0-9-]{1,32}$`, and its next save writes
            # the list without it. Saved here, such a server would vanish from every app's list, so the file store refuses it.
            raise McpConfigError(
                f"The label '{kept.label}' cannot be kept in the list this computer shares with other apps: "
                "use 1 to 32 lowercase letters, digits and hyphens.",
                McpConfigProblem.LABEL_INVALID,
            )
        with self._gate, self._held():
            self._refresh()
            self._require_current_format()
            before_save = _canonical(self._raw)
            for entry in self._raw:
                other = _label_of(entry)
                if other is None:
                    continue
                if not (_is_http(entry) or _is_program(entry)):
                    if _same_label(other, kept.label):  # an entry this SDK does not read keeps its label
                        raise McpStoreError(f"The label '{kept.label}' is taken.")
                elif _listed(entry) and other not in (kept.label, previous_label) and _same_label(other, kept.label):
                    raise McpStoreError(f"The label '{kept.label}' is taken.")
            at = self._index_of(kept.label)
            renamed = previous_label is not None and previous_label != kept.label
            if renamed and at is not None:
                # PARITY: TypeScript's store lets a rename replace the server that has the new label; .NET's `Update` refuses it
                # (`LabelTaken`), and so does this: a rename never deletes another server.
                raise McpStoreError(f"The label '{kept.label}' is taken.")
            if renamed:
                before = self._index_of(cast("str", previous_label))
                if before is not None:
                    at = before  # the rename keeps the place in the list
            old = cast("Mapping[str, Any] | None", self._raw[at]) if at is not None else None
            merged = _merged(old, kept)
            if at is None:
                self._raw.append(merged)
            else:
                self._raw[at] = merged
            self._write()
            return _canonical(self._raw) != before_save

    def _remove(self, label: str) -> bool:
        with self._gate, self._held():
            self._refresh()
            self._require_current_format()
            at = self._index_of(label)
            if at is None:
                return False
            del self._raw[at]
            self._write()
            return True

    def _set_pin(self, label: str, pin: McpProgramPin, *, only_if_missing: bool) -> bool:
        """Sets the pin of a program entry under the gate and the lock; False when there is no such program, or (with
        `only_if_missing`) it has a pin already."""
        with self._gate, self._held():
            self._refresh()
            self._require_current_format()
            at = self._index_of(label)
            if at is None:
                return False
            entry = cast("dict[str, Any]", self._raw[at])
            if not _is_program(entry) or (only_if_missing and _pin_view(entry.get("programPin")) is not None):
                return False
            entry["programPin"] = _pin_raw(pin)
            self._write()
            return True

    def _reload(self) -> bool:
        if not self.keeps_on_disk or not os.path.isdir(self._folder):
            return False
        with self._gate, self._held():
            return self._refresh()

    def _index_of(self, label: str) -> int | None:
        """The place of the HTTP entry of that label (a program entry of the same label is not this SDK's to touch, nor is an
        entry the .NET reader would leave out)."""
        for at, entry in enumerate(self._raw):
            if _listed(entry) and cast("dict[str, Any]", entry)["label"] == label:
                return at
        return None

    def _require_current_format(self) -> None:
        """Under the gate and the lock, after a refresh: a file of a newer format is read but never changed.

        PARITY: .NET's store rewrites such a file as version 1 at its next save, which could drop what the newer format added.
        Nothing is written here, and nothing is moved aside: the file is as the newer app left it."""
        version = self._root.get("version", 1)
        if isinstance(version, int) and not isinstance(version, bool) and version > 1:
            raise McpStoreNewerVersionError(
                f"The list of servers on this computer was written by a newer version of Fadenstack (file version {version}). "
                "It is shown but not changed here: update this app to change it."
            )

    # ---- the lock ----

    def _held(self) -> _Held:
        """The lock on `servers.dat.lock` that keeps two apps' changes apart; none in memory, or when it cannot be had in
        time: the change goes ahead then, as it did before there was a lock."""
        if not self.keeps_on_disk:
            return _Held(None)
        until = time.monotonic() + _LOCK_WAIT
        attempt = 1
        while True:
            try:
                os.makedirs(self._folder, exist_ok=True)
                owner_only(self._folder, directory=True)
                lock = _ExclusiveFile(os.path.join(self._folder, LOCK_FILE_NAME))
                if lock.acquire():
                    return _Held(lock)
            except OSError:
                return _Held(None)
            if time.monotonic() >= until:
                return _Held(None)
            time.sleep(min(5 * attempt, 50) / 1000)
            attempt += 1

    # ---- the file ----

    def _refresh(self) -> bool:
        """Under the gate and the lock: reads the file when it is not the one this store last read or wrote. True when the
        list differs."""
        if not self.keeps_on_disk:
            return False
        try:
            data = _read_bounded(self._file)
        except ValueError:  # over the size limit: unreadable, kept aside at the next save, never overwritten silently
            self.unreadable = True
            return False
        except (FileNotFoundError, NotADirectoryError):
            # Gone: another app deleted the person's data. A list this store never had on disk stays (a save that failed).
            if self._seen is None:
                return False
            self._seen = None
            had = len(self._raw) > 0
            self._raw = []
            self._root = {"version": 1}
            return had
        except OSError:
            return False  # held for the moment; the next change or reload reads it
        digest = _sha256(data)
        if self._seen is not None and digest == self._seen:
            return False
        try:
            root, servers = self._parse(self._protector.unprotect(data))
        except (SecretProtectionError, ValueError, RecursionError, MemoryError):
            # Another key, or damaged: this store's list stays, and the next save keeps the file aside, as at the start.
            self._seen = digest
            self.unreadable = True
            return False
        self._seen = digest
        self.unreadable = False
        if _canonical(servers) == _canonical(self._raw):
            self._root = root
            return False
        self._root, self._raw = root, servers
        return True

    @staticmethod
    def _parse(data: bytes) -> tuple[dict[str, Any], builtins.list[Any]]:
        try:
            root = json.loads(data.decode("utf-8-sig"))
        except (RecursionError, MemoryError) as error:  # nested too deep: the file is unreadable, not a crash (ASVS 5.0 V1)
            raise ValueError("The list is nested too deeply.") from error
        if not isinstance(root, dict):
            raise ValueError("The list is not an object.")
        file = cast("dict[str, Any]", root)
        servers = file.get("servers")
        if servers is None:
            servers = []
        if not isinstance(servers, list):
            raise ValueError("The servers are not a list.")
        return file, cast("list[Any]", servers)

    def _write(self) -> None:
        """Under the gate and the lock. A file that cannot be written is not fatal: the list stays in memory for this run."""
        if not self.keeps_on_disk:
            return
        try:
            os.makedirs(self._folder, exist_ok=True)
            owner_only(self._folder, directory=True)
            if self.unreadable and os.path.exists(self._file):
                aside = self._file + ".unreadable"
                if os.path.exists(aside):
                    os.remove(aside)
                os.replace(self._file, aside)
                self.unreadable = False
            body = {**self._root, "version": self._root.get("version", 1), "servers": self._raw}
            sealed = self._protector.protect(dotnet_json(body).encode("utf-8"))
            write_owner_only(self._file, sealed)
            self._seen = _sha256(sealed)
        except (OSError, SecretProtectionError):
            return  # kept in memory; the next save tries again

    def _load(self) -> None:
        if not self.keeps_on_disk or not os.path.exists(self._file):
            return
        try:
            data = _read_bounded(self._file)
            self._seen = _sha256(data)
            self._root, self._raw = self._parse(self._protector.unprotect(data))
        except (OSError, SecretProtectionError, ValueError):
            self.unreadable = True

    # ---- the audit log ----

    def _append_audit(self, entry: McpAuditEntry) -> None:
        with self._gate:
            if not self.keeps_on_disk:
                self._memory_audit.append(entry)
                del self._memory_audit[: max(0, len(self._memory_audit) - MCP_AUDIT_MAX)]
                return
            line = (
                dotnet_json(
                    {
                        "event": entry.event,
                        "at": entry.at,
                        "source": entry.source,
                        "state": entry.state,
                        "warning_version": entry.warning_version,
                        "person": entry.person,
                    }
                )
                + "\n"
            )
            file = os.path.join(self._folder, AUDIT_FILE_NAME)
            os.makedirs(self._folder, exist_ok=True)
            owner_only(self._folder, directory=True)
            if os.path.exists(file) and os.path.getsize(file) + len(line.encode("utf-8")) > _AUDIT_MAX_BYTES:
                _rotate(file)
            with open(file, "ab") as stream:
                stream.write(line.encode("utf-8"))
            owner_only(file, directory=False)

    def _audit(self) -> builtins.list[McpAuditEntry]:
        with self._gate:
            if not self.keeps_on_disk:
                return list(self._memory_audit)
            file = os.path.join(self._folder, AUDIT_FILE_NAME)
            entries: builtins.list[McpAuditEntry] = []
            for part in [f"{file}.{i}" for i in range(_AUDIT_KEEP, 0, -1)] + [file]:
                try:
                    with open(part, "rb") as stream:
                        text = stream.read().decode("utf-8")
                except OSError:
                    continue
                for line in text.splitlines():
                    entry = _audit_of(line)
                    if entry is not None:
                        entries.append(entry)
            return entries


def _label_of(entry: object) -> str | None:
    if isinstance(entry, dict):
        label = cast("dict[str, object]", entry).get("label")
        return label if isinstance(label, str) else None
    return None


def _rotate(file: str) -> None:
    """audit.jsonl becomes .1, .1 becomes .2, ...; the oldest beyond the ones kept goes. .NET: `McpAuditLog.Rotate`."""
    oldest = f"{file}.{_AUDIT_KEEP}"
    if os.path.exists(oldest):
        os.remove(oldest)
    for i in range(_AUDIT_KEEP - 1, 0, -1):
        source = f"{file}.{i}"
        if os.path.exists(source):
            os.replace(source, f"{file}.{i + 1}")
    os.replace(file, f"{file}.1")


def _audit_of(line: str) -> McpAuditEntry | None:
    try:
        node = json.loads(line)
    except ValueError:
        return None
    if not isinstance(node, dict):
        return None
    item = cast("dict[str, object]", node)
    at = item.get("at")
    moment = parse_instant(at) if isinstance(at, str) else None
    event, source, state, person, warning = (item.get(k) for k in ("event", "source", "state", "person", "warning_version"))
    if moment is None or not all(isinstance(v, str) for v in (event, source, state, person)):
        return None
    return McpAuditEntry(
        event=cast("str", event),
        at=moment.astimezone(UTC),
        source=cast("str", source),
        state=cast("str", state),
        warning_version=warning if isinstance(warning, str) else None,
        person=cast("str", person),
    )


# ---- following the person ------------------------------------------------------------------------------------------------


PrincipalSource = StorePrincipal | None | Callable[[], StorePrincipal | None]
"""Whose servers: a principal, none (the standalone person's), or a function asked on every use. TypeScript:
`IndexedDbMcpServerStoreOptions.principal`."""


class UserMcpServerStore:
    """The person's servers, one list per user folder, following the agent's principal: the list of whoever is signed in now
    (`users/<user>/mcp`; the standalone principal is its own user), so deleting a person's data removes theirs and two people on
    one device never see each other's. TypeScript: `IndexedDbMcpServerStore` with a function for `principal`."""

    def __init__(self, principal: PrincipalSource = None, protector: SecretProtector | None = None) -> None:
        self._principal = principal
        self._protector = protector
        self._stores: dict[str, FileMcpServerStore] = {}
        self._observers = _Observers()
        self._closed_unsubscribers: builtins.list[Callable[[], None]] = []

    def _now(self) -> StorePrincipal:
        principal = self._principal() if callable(self._principal) else self._principal
        return principal if principal is not None else STANDALONE_PRINCIPAL

    @property
    def current(self) -> FileMcpServerStore:
        """The store of the principal now."""
        user_id = self._now().user_id
        store = self._stores.get(user_id)
        if store is None:
            store = FileMcpServerStore.for_user(user_id, self._protector)
            self._closed_unsubscribers.append(store.on_changed(self._observers.tell))
            self._stores[user_id] = store
        return store

    async def list(self) -> builtins.list[StoredMcpServer]:
        return await self.current.list()

    async def get(self, label: str) -> StoredMcpServer | None:
        return await self.current.get(label)

    async def labels_in_use(self) -> builtins.list[str]:
        """See `FileMcpServerStore.labels_in_use`."""
        return await self.current.labels_in_use()

    async def save(self, server: McpServerRecord, previous_label: str | None = None) -> None:
        await self.current.save(server, previous_label)

    async def remove(self, label: str) -> bool:
        return await self.current.remove(label)

    async def repin(self, label: str) -> bool:
        return await self.current.repin(label)

    async def pin_if_missing(self, label: str, pin: McpProgramPin) -> bool:
        return await self.current.pin_if_missing(label, pin)

    async def append_audit(self, entry: McpAuditEntry) -> None:
        await self.current.append_audit(entry)

    async def audit(self) -> builtins.list[McpAuditEntry]:
        return await self.current.audit()

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        return self._observers.add(listener)

    def close(self) -> None:
        for unsubscribe in self._closed_unsubscribers:
            unsubscribe()
        self._closed_unsubscribers.clear()
        for store in self._stores.values():
            store.close()
        self._stores.clear()


def open_mcp_server_store(principal: PrincipalSource = None, protector: SecretProtector | None = None) -> McpServerStore:
    """The person's servers in the .NET SDK's file, one per user folder (see `UserMcpServerStore`). Where the protector does not
    encrypt (the default on macOS and Linux until the host turns on the OS key store) the list lives in memory, as in .NET.
    TypeScript: `openMcpServerStore`."""
    return UserMcpServerStore(principal, protector)


async def shared_file_labels(store: object) -> builtins.list[str] | None:
    """The labels of every entry of the file the apps of every SDK share, lower case, when `store` is that file
    (`FileMcpServerStore`, `UserMcpServerStore`); None for any other store, whose labels are kept as they are written. An
    import uses this to make its labels fit the file (`SharedListLabels`)."""
    if isinstance(store, (FileMcpServerStore, UserMcpServerStore)):
        return await store.labels_in_use()
    return None
