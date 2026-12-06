"""What the stores of the agent have in common: which store a problem is about, the handler that is told of one, the checks for
a store that can name its agents or delete one agent's data, and the helpers the file stores seal and write with.
TypeScript: `@fadenstack/agents` `storeSupport.ts`. .NET: `Fadenstack.Agents` (`IListsAgents`) with the file stores' own helpers.

The IndexedDB parts of `storeSupport.ts` (`META_STORE`, `ENCRYPTED_FLAG`, `toBytes`, `request`, `transact`, `deleteDatabase`,
`WorkQueue`) have no meaning here: the stores keep files, and an `asyncio.Lock` serialises their writes as .NET's
`SemaphoreSlim` does.

PARITY: `seal_json` and `open_json` take no `context`: a browser binds a record to its database and key through it, and a
file is bound by its path (as in .NET, whose `ISecretProtector` has no context either).

`dotnet_json` writes JSON as `System.Text.Json` does with the .NET SDK's `FadenstackJson.Options` (compact, characters from DEL up
and `"`, `<`, `>`, `&`, `'` and `+` as `\\uXXXX`), so a file Python writes has the shape of one .NET writes.
"""

from __future__ import annotations

import binascii
import json
import math
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Final, Protocol, TypeGuard, cast, runtime_checkable

from fadenstack.secrets import SecretProtectionError, SecretProtector

__all__ = [
    "DeletesAgents",
    "ListsAgents",
    "StoreName",
    "StoreProblem",
    "StoreProblemHandler",
    "StoreProblemKind",
    "TimeText",
    "deletes_agents",
    "dotnet_json",
    "dotnet_time",
    "failure_kind",
    "lists_agents",
    "open_json",
    "parse_instant",
    "seal_json",
]


class StoreName(StrEnum):
    """Which of the SDK's stores a problem is about. TypeScript: `StoreName`."""

    SESSIONS = "sessions"
    APPROVALS = "approvals"


class StoreProblemKind(StrEnum):
    """What is wrong with a stored record. TypeScript: the union of `StoreProblem.kind`."""

    UNDECRYPTABLE = "undecryptable"
    """The record is not this device key's (another key, or changed) and is treated as absent."""
    UNREADABLE = "unreadable"
    """The record has a shape the store does not know."""
    MIGRATION = "migration"
    """An unencrypted record from an earlier SDK could not be rewritten encrypted (it stays readable as it was)."""


@dataclass(frozen=True, slots=True)
class StoreProblem:
    """Something wrong with a stored record, told to the host (`AgentBuilder.use_store_problem_handler`) so that it can show the
    person a notice or count it. It names the store and the kind only: never a record's contents, a title or a tool's
    arguments, and no error text from the platform."""

    store: StoreName
    kind: StoreProblemKind
    agent: str | None = None


StoreProblemHandler = Callable[[StoreProblem], None]
"""TypeScript: `StoreProblemHandler`."""


@runtime_checkable
class ListsAgents(Protocol):
    """A store that can name the agents it holds data for, which the export walks (as .NET's `IListsAgents`)."""

    async def agents(self) -> list[str]: ...


def lists_agents(store: object) -> TypeGuard[ListsAgents]:
    """Whether the store can name its agents. TypeScript: `listsAgents`."""
    return callable(getattr(store, "agents", None))


@runtime_checkable
class DeletesAgents(Protocol):
    """A store that can delete all of one agent's data at once (the per-app removal; the SDK's own stores)."""

    async def delete_agent(self, agent: str) -> None:
        """TypeScript: `deleteAgent`."""
        ...


def deletes_agents(store: object) -> TypeGuard[DeletesAgents]:
    """Whether the store can delete all of one agent's data at once. TypeScript: `deletesAgents`."""
    return callable(getattr(store, "delete_agent", None))


def seal_json(protector: SecretProtector, value: object) -> bytes:
    """The value as JSON (`dotnet_json`), protected: what a file store keeps. TypeScript: `sealJson` (async there: WebCrypto)."""
    return protector.protect(dotnet_json(value).encode("utf-8"))


def open_json(protector: SecretProtector, data: bytes) -> object:
    """What `seal_json` made, read back. Raises `SecretProtectionError` for data that is not this protector's, and `ValueError`
    for protected bytes that are not JSON. TypeScript: `openJson`."""
    return json.loads(protector.unprotect(data).decode("utf-8-sig"))


def failure_kind(error: BaseException) -> str:
    """The kind of a failure by the .NET type the .NET SDK would log for it (`IOException`, `UnauthorizedAccessException`,
    `FormatException`, `CryptographicException`, `JsonException`), so that one dashboard reads both SDKs; the Python type's
    name for any other. Never the message, which can hold a path."""
    if isinstance(error, PermissionError):
        # A file another process holds (a sharing violation) is an `IOException` in .NET, not a refusal.
        return "IOException" if getattr(error, "winerror", None) in (32, 33) else "UnauthorizedAccessException"
    if isinstance(error, OSError):
        return "IOException"
    if isinstance(error, binascii.Error):
        return "FormatException"
    if isinstance(error, SecretProtectionError):
        return "CryptographicException"
    if isinstance(error, json.JSONDecodeError | UnicodeDecodeError):
        return "JsonException"
    return type(error).__name__


_INSTANT: Final = re.compile(
    r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)(?::(\d\d)(?:[.,](\d+))?)?(Z|[+-]\d\d:?\d\d)?", re.ASCII | re.IGNORECASE
)


def parse_instant(text: str) -> datetime | None:
    """A time as ISO 8601 text as any SDK writes it (`2026-12-06T10:00:00.123Z`, `2026-12-06T10:00:00.1234567+00:00`), as an
    aware UTC `datetime` (sub-microsecond digits cut; no offset: UTC); None when it is not one. So that sessions order by
    time, not by their text, which differs in the zone and the length of the fraction between SDKs."""
    found = _INSTANT.fullmatch(text.strip())
    if found is None:
        return None
    year, month, day, hour, minute, second, fraction, zone = found.groups()
    try:
        moment = datetime(
            int(year), int(month), int(day), int(hour), int(minute), int(second or 0), int(((fraction or "") + "000000")[:6])
        )
        if zone is None or zone.upper() == "Z":
            return moment.replace(tzinfo=UTC)
        digits = zone[1:].replace(":", "")
        offset = timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
        return (moment - (-offset if zone[0] == "-" else offset)).replace(tzinfo=UTC)
    except (ValueError, OverflowError):
        return None


# ---- JSON as System.Text.Json writes it ----------------------------------------------------------------------------------

_ESCAPED_CHARACTERS: Final = frozenset("\"<>&'+`")
"""What System.Text.Json's default encoder (`JavaScriptEncoder.Default`) writes as a u-escape within ASCII, the backtick
included: checked against the .NET SDK's own files."""
_SHORT_ESCAPES: Final = {"\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t", "\b": "\\b", "\f": "\\f"}


def _quote(text: str) -> str:
    """A JSON string as System.Text.Json's default encoder writes it: ASCII only, upper-case hex, a surrogate pair as two."""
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


def _number(value: float) -> str:
    if not math.isfinite(value):
        raise ValueError("JSON has no NaN or infinity.")
    if value.is_integer() and abs(value) < 1e15:
        return str(int(value))
    return repr(value).replace("e+", "E+").replace("e-", "E-")


class TimeText(str):
    """A time kept as the text it was read in (a transcript entry's `timestamp`), which .NET holds as a `DateTimeOffset`:
    `dotnet_json` writes it as System.Text.Json writes one, as it is, its `+` not escaped. Only a text of a time's characters
    (digits, `-`, `:`, `.`, `T`, `Z`, `+`) is written so; any other is escaped as a text is."""

    __slots__ = ()


_TIME_TEXT: Final = re.compile("[0-9TZ:.+-]+")


def dotnet_time(moment: datetime) -> str:
    """A time as System.Text.Json writes a `DateTimeOffset` in UTC: `2026-12-06T09:00:00.123+00:00`, the fraction without its
    trailing zeros (none for a whole second). A naive `datetime` counts as UTC."""
    t = moment.astimezone(UTC) if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    fraction = f".{t.microsecond:06d}".rstrip("0") if t.microsecond else ""
    return f"{t.year:04d}-{t.month:02d}-{t.day:02d}T{t.hour:02d}:{t.minute:02d}:{t.second:02d}{fraction}+00:00"


def dotnet_json(value: object, *, indented: bool = False) -> str:
    """The value as compact JSON, the way System.Text.Json writes it with `FadenstackJson.Options` (see the module docstring);
    with `indented`, as it writes it with `WriteIndented` (two spaces, `": "`, an empty list or object as `[]` or `{}`, the
    platform's line break, as .NET 8 takes `Environment.NewLine`: CRLF on Windows, checked against its files). Members keep
    their order; a `None` member is written (leave it out first, as `WhenWritingNull` does). A `datetime` is a `DateTimeOffset`
    (`dotnet_time`), written as it is: System.Text.Json formats a time itself and never escapes its `+`, as it does in a text.
    Raises `TypeError` for a value that is not JSON data."""
    if indented:
        layout = _indent(value, 0)  # a text never holds a raw line feed (it is escaped), so each one here is layout
        return layout if os.linesep == "\n" else layout.replace("\n", os.linesep)
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _number(value)
    if isinstance(value, TimeText) and _TIME_TEXT.fullmatch(value) is not None:
        return '"' + value + '"'
    if isinstance(value, str):
        return _quote(value)
    if isinstance(value, datetime):
        return '"' + dotnet_time(value) + '"'
    if isinstance(value, Mapping):
        members: list[str] = []
        for name, member in cast("Mapping[object, object]", value).items():
            if not isinstance(name, str):
                raise TypeError("A JSON object's names are text.")
            members.append(f"{_quote(name)}:{dotnet_json(member)}")
        return "{" + ",".join(members) + "}"
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        return "[" + ",".join(dotnet_json(item) for item in cast("Sequence[object]", value)) + "]"
    raise TypeError(f"{type(value).__name__} is not JSON data.")


def _indent(value: object, level: int) -> str:
    """`dotnet_json(value, indented=True)`: the same texts, laid out as `WriteIndented` lays them out."""
    if isinstance(value, Mapping):
        items = cast("Mapping[object, object]", value)
        if not items:
            return "{}"
        pad = "  " * (level + 1)
        members: list[str] = []
        for name, member in items.items():
            if not isinstance(name, str):
                raise TypeError("A JSON object's names are text.")
            members.append(f"{pad}{_quote(name)}: {_indent(member, level + 1)}")
        return "{\n" + ",\n".join(members) + "\n" + "  " * level + "}"
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        elements = cast("Sequence[object]", value)
        if not elements:
            return "[]"
        pad = "  " * (level + 1)
        return "[\n" + ",\n".join(pad + _indent(item, level + 1) for item in elements) + "\n" + "  " * level + "]"
    return dotnet_json(value)
