"""Reads the person's other data for the export (GDPR Art. 15 and 20), generically, from an allowlist, so a file that comes
later is never handed over by accident. TypeScript: `@fadenstack/agents` `personalData.ts`. .NET:
`Fadenstack.Agents/DataRights.cs` (the person's files beyond sessions and approvals, `KindOf`, `AddServers`, `SafeAddress`).

TypeScript reads the person's allowlisted IndexedDB databases (`fadenstack-preferences`, `fadenstack-apps`, ...); a device has
files instead, so `read_personal_databases` reads the person's folder as .NET's export does: the `.json` files directly in
`preferences/` (the thinking level, the chat retention, the web search choice, the skill switches) and in `apps/`, each file one
object store of the database named after its folder, never a lock or a half-written file (`.<name>.<id>.tmp`). A folder that
is not listed is not read: `keys` (the device's keys), `sessions`, `approvals` and `audit` (the export reads their stores),
and the folders of modules that are not ported yet (`skills`, `mcp`, `provenance`, `language`), which add themselves to
`ALLOWED` with their module. `mcp_server_for_export` is TypeScript's `mcpServer` row cleaner, for that module.

Nothing that is not plain JSON data goes in: such a file is counted as unreadable. Nothing here raises: what cannot be read is
counted.

PARITY: .NET's export writes `argumentCount`, `environmentNames` and `headerNames` for an MCP server and keeps a fixed list of
keys; `mcp_server_for_export` is TypeScript's (the fields named in it, and `headerNames`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import posixpath
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final, cast
from urllib.parse import quote, urlsplit

from fadenstack.agents.user_data import StorePrincipal
from fadenstack.client.storage import paths
from fadenstack.secrets import read_shared

__all__ = [
    "ALLOWED",
    "AllowedFolder",
    "PersonalDatabases",
    "is_plain_data",
    "mcp_server_for_export",
    "read_personal_databases",
    "safe_address",
]


def _no_databases() -> dict[str, Mapping[str, list[object]]]:
    return {}


@dataclass(frozen=True, slots=True)
class PersonalDatabases:
    """What the export reads of the person's other data. TypeScript: `PersonalDatabases`."""

    databases: Mapping[str, Mapping[str, list[object]]] = field(default_factory=_no_databases)
    """Database (its folder's name) to object store (a file's name without `.json`) to its rows."""
    found: int = 0
    """How many of the allowlisted databases existed."""
    records: int = 0
    """How many rows went in."""
    unreadable: int = 0
    """How many rows (or stores, or databases) could not be read or were not plain data."""


@dataclass(frozen=True, slots=True)
class AllowedFolder:
    """One folder of the person's data that may be read, directly under it, `.json` files only."""

    folder: str
    """The folder in the person's folder; also the database's name in the export."""


ALLOWED: Final[tuple[AllowedFolder, ...]] = (
    AllowedFolder("preferences"),  # every file: the thinking level and anything else the person picked
    AllowedFolder("apps"),  # which apps use the person's data: names, agent slugs and times
)
"""The folders read, as .NET's `KindOf` lists them for the export (`preferences/*.json`, `apps/*.json`)."""

_MAX_DEPTH: Final = 32


def is_plain_data(value: object, depth: int = 0) -> bool:
    """What a plain JSON value is: None, a bool, a finite number, a string, a list or a dict of those. TypeScript:
    `isPlainData`."""
    if depth > _MAX_DEPTH:
        return False
    if value is None or isinstance(value, str | bool):
        return True
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list | tuple):
        return all(is_plain_data(item, depth + 1) for item in cast("list[object]", value))
    if isinstance(value, dict):
        return all(is_plain_data(item, depth + 1) for item in cast("dict[object, object]", value).values())
    return False


_DEFAULT_PORTS: Final = {"http": 80, "https": 443}


def safe_address(url: object) -> str | None:
    """The address without a user, a password, a query or a fragment (tokens are often put there); None where it does not parse as
    http(s). TypeScript: `safeAddress`. .NET: `SafeAddress` (which leaves the address out, as an empty text, where it does not
    parse)."""
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url.strip())
        scheme = parts.scheme.lower()
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if scheme not in _DEFAULT_PORTS or not host:
        return None
    with contextlib.suppress(UnicodeError):  # a host that does not encode stays as it is
        host = host.encode("idna").decode("ascii")
    if ":" in host:
        host = f"[{host}]"
    shown = host if port is None or port == _DEFAULT_PORTS[scheme] else f"{host}:{port}"
    path = posixpath.normpath(parts.path) if parts.path else "/"
    if parts.path.endswith("/") and not path.endswith("/"):
        path += "/"
    path = quote(path if path.startswith("/") else "/" + path, safe="/%:@!$&'()*+,;=-._~")
    return f"{scheme}://{shown}{path}"


def mcp_server_for_export(value: object) -> dict[str, object] | None:
    """An MCP server as the export gets it: the fields named here and no other, so that a secret added to the record later never
    goes out. `sealed` (the header values) is not among them; of the headers only their names are. TypeScript: `mcpServer`."""
    if not isinstance(value, dict):
        return None
    row = cast("dict[str, object]", value)
    out: dict[str, object] = {}
    label = row.get("label")
    if isinstance(label, str):
        out["label"] = label
    address = safe_address(row.get("url"))
    if address is not None:
        out["url"] = address
    for key in ("enabled", "trusted", "reviewed", "plainHttpInLan"):
        flag = row.get(key)
        if isinstance(flag, bool):
            out[key] = flag
    timeout = row.get("callTimeoutS")
    if isinstance(timeout, int | float) and not isinstance(timeout, bool) and math.isfinite(timeout):
        out["callTimeoutS"] = timeout
    imported = row.get("importedFrom")
    if isinstance(imported, str):
        out["importedFrom"] = imported
    classes = row.get("toolClasses")
    if isinstance(classes, dict):
        out["toolClasses"] = {
            tool: tool_class for tool, tool_class in cast("dict[str, object]", classes).items() if tool_class in ("read", "write")
        }
    names = row.get("headerNames")
    if isinstance(names, list):
        out["headerNames"] = [name for name in cast("list[object]", names) if isinstance(name, str)]
    return out


def _read_folder(folder: str) -> tuple[dict[str, list[object]], int, int] | None:
    """One database's stores, the rows and the unreadable count; None when it could not be listed."""
    try:
        with os.scandir(folder) as entries:
            names = sorted(
                entry.name
                for entry in entries
                if entry.is_file() and entry.name.endswith(".json") and not entry.name.startswith(".")
            )
    except OSError:
        return None
    stores: dict[str, list[object]] = {}
    records = unreadable = 0
    for name in names:
        try:
            value: object = json.loads(read_shared(os.path.join(folder, name)).decode("utf-8-sig"))
        except (ValueError, OSError):
            unreadable += 1  # the store could not be read
            continue
        if not is_plain_data(value):
            unreadable += 1
            continue
        stores[name[: -len(".json")]] = [value]
        records += 1
    return stores, records, unreadable


def _read(principal: StorePrincipal | None) -> PersonalDatabases:
    base = paths.data_root() if principal is None else paths.user_folder(principal.user_id)
    databases: dict[str, Mapping[str, list[object]]] = {}
    found = records = unreadable = 0
    for allowed in ALLOWED:
        folder = os.path.join(base, allowed.folder)
        try:
            if not os.path.isdir(folder):
                continue
            read = _read_folder(folder)
        except OSError:
            unreadable += 1
            continue
        if read is None:
            unreadable += 1
            continue
        stores, rows, bad = read
        found += 1
        records += rows
        unreadable += bad
        databases[allowed.folder] = stores
    return PersonalDatabases(databases, found, records, unreadable)


async def read_personal_databases(principal: StorePrincipal | None) -> PersonalDatabases:
    """The person's allowlisted data (see `PersonalDatabases`): the folder of a signed-in person, the shared one of a server that
    names no user. Reads nothing that is not there and creates nothing. TypeScript: `readPersonalDatabases`."""
    return await asyncio.to_thread(_read, principal)
