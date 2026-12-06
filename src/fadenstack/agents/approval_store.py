"""Where "Allow always" is kept, per agent, on this device. TypeScript: `@fadenstack/agents` `approvalStore.ts`. .NET:
`Fadenstack.Agents/Approvals/ApprovalStore.cs` (`StoredApproval`, `IApprovalStore`, `MemoryApprovalStore`, `FileApprovalStore`).

Python adaptation: `IndexedDbApprovalStore` is `FileApprovalStore` here, as in the .NET SDK (PORTING.md section 1), so a Python
app and a .NET app of one OS user share their approvals:

- the folder is the data root's `users/<user>/approvals/` (`approvals/` when the server names no user); one file per agent,
  `<safe_name(agent)>.json`;
- the file is the protected bytes (DPAPI on Windows) of a JSON array, one object per approval, in the order `tool`, `tool_class`,
  `approved_at`, `source`, `server`, `seal` (snake_case names, a null member left out, System.Text.Json's escaping);
- each approval is sealed: an HMAC-SHA256 over the agent, the tool, its class, source and server and the time, under a key of
  the folder's own (`approvals-seal.key` in it, protected like the approvals). An approval whose seal does not hold answers
  nothing and the person is asked again: one planted in the file, one copied from another agent's file or another person's
  folder, or one kept before 0.3.0 (OWASP ASVS 5.0 V8, authorization data the device keeps; V14, data at rest);
- on macOS and Linux the files are made owner-only (0600) before the data is written.

A store that cannot read a file (another user's, damaged, held by another process) answers "none", so the person is asked
again; the log (event 2050) and the problem handler name the kind of failure, never the file. Before a write, a locked file stays
an error, so the approvals in it are not written over.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, Protocol, cast

from fadenstack.agents.log import AgentLog
from fadenstack.agents.store_support import (
    StoreName,
    StoreProblem,
    StoreProblemHandler,
    StoreProblemKind,
    dotnet_json,
    failure_kind,
)
from fadenstack.client.logging import FadenstackLogger, write_log
from fadenstack.client.storage import paths
from fadenstack.client.tools.tool_modes import ToolClass
from fadenstack.secrets import (
    SecretProtectionError,
    SecretProtector,
    default_protector,
    read_kept,
    read_shared,
    write_owner_only,
)

__all__ = [
    "ApprovalStore",
    "FileApprovalStore",
    "MemoryApprovalStore",
    "StoredApproval",
    "approval_covers",
]


@dataclass(frozen=True, slots=True)
class StoredApproval:
    """A tool the user allowed always, for one agent on this device. TypeScript: `StoredApproval`. .NET: `StoredApproval`."""

    tool: str
    tool_class: ToolClass
    """The class it had then: the approval holds only while the tool still has it. TypeScript: `toolClass`."""
    approved_at: datetime
    """When the user allowed it (an aware `datetime`; TypeScript: ISO 8601 text). TypeScript: `approvedAt`."""
    source: str | None = None
    """Where the tool comes from (`host`, `mcp`, `skills`, `web`, ...): an approval holds only for a tool of the same name from
    the same source and server, so a new MCP server bringing a tool of that name inherits no "always allow" (OWASP ASVS 5.0 V8).
    None in an approval kept before 0.3.0, which answers nothing: the person is asked again. .NET: `StoredApproval.Source`."""
    server: str | None = None
    """The MCP server's label, for an MCP tool."""


def approval_covers(approval: StoredApproval, tool: str, tool_class: ToolClass, source: str, server: str | None) -> bool:
    """Whether `approval` answers a call of `tool` with this class, source and server. .NET: `StoredApproval.Covers`."""
    return (
        approval.tool == tool
        and approval.tool_class == tool_class
        and approval.source is not None
        and approval.source == source
        and approval.server == server
    )


def _same_tool(existing: StoredApproval, new: StoredApproval) -> bool:
    """The same tool from the same place (what a new approval replaces); an approval without a source is replaced by any. .NET:
    `StoredApproval.SameTool`."""
    return existing.tool == new.tool and (
        existing.source is None or (existing.source == new.source and existing.server == new.server)
    )


class ApprovalStore(Protocol):
    """Where "Allow always" is kept, per agent, on this device. Like the session store, integrators may plug their own. The SDK
    checks a stored approval at every call: a tool that became destructive or unclassified, or that an admin's rule covers,
    asks again. .NET: `IApprovalStore`."""

    async def list(self, agent: str) -> list[StoredApproval]: ...

    async def add(self, agent: str, approval: StoredApproval) -> None:
        """Adds one, replacing the tool's earlier approval from the same source and server."""
        ...

    async def remove(self, agent: str, tool: str | None = None) -> None:
        """Forgets one tool's approval, or all of the agent's when `tool` is not given."""
        ...


class MemoryApprovalStore:
    """Approvals in memory only: gone with the process. .NET: `MemoryApprovalStore`.

    PARITY: `add` replaces the earlier approval of the tool from the same source and server (.NET's `SameTool`); TypeScript's
    replaces any of that name. A tool of one name from two sources is two approvals here.
    """

    def __init__(self) -> None:
        self._approvals: dict[str, list[StoredApproval]] = {}

    async def list(self, agent: str) -> list[StoredApproval]:
        return list(self._approvals.get(agent, []))

    async def add(self, agent: str, approval: StoredApproval) -> None:
        kept = [a for a in self._approvals.get(agent, []) if not _same_tool(a, approval)]
        kept.append(approval)
        self._approvals[agent] = kept

    async def remove(self, agent: str, tool: str | None = None) -> None:
        if tool is None:
            self._approvals.pop(agent, None)
        elif agent in self._approvals:
            self._approvals[agent] = [a for a in self._approvals[agent] if a.tool != tool]


_SEAL_VERSION: Final = "fadenstack.approval.v1"
_CLASSES: Final = (ToolClass.UNKNOWN, ToolClass.READ, ToolClass.WRITE, ToolClass.DESTRUCTIVE)  # .NET's enum order, for a number
_TIME: Final = re.compile(
    r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.(\d{1,7})\d*)?(Z|[+-]\d\d:\d\d)?", re.ASCII | re.IGNORECASE
)
_NO_TIME: Final = "0001-01-01T00:00:00.0000000+00:00"  # a record without `approved_at`: .NET's default `DateTimeOffset`


@dataclass(frozen=True, slots=True)
class _Record:
    """An approval as the file keeps it, with its seal and the time as .NET's `O` format writes it (a time can have a tenth of a
    microsecond, which `datetime` has not; the seal covers it)."""

    approval: StoredApproval
    seal: str | None
    sealed_time: str


class FileApprovalStore:
    """One file per agent in the signed-in user's own folder, protected for the current user like the sessions (DPAPI on Windows);
    elsewhere the files are readable by their owner only. Each approval is sealed (see the module docstring). TypeScript:
    `IndexedDbApprovalStore`. .NET: `FileApprovalStore`.

    PARITY: TypeScript's `IndexedDbApprovalStore` seals each row bound to its database and has a one-time move from plain rows;
    the files are .NET's (one sealed file per agent), so neither applies.
    """

    SEAL_KEY_NAME: Final = "approvals-seal.key"
    """The seal key's file, in the store's own folder beside the agents' files."""

    def __init__(
        self,
        directory: str | os.PathLike[str] | None = None,
        protector: SecretProtector | None = None,
        logger: FadenstackLogger | None = None,
        *,
        on_problem: StoreProblemHandler | None = None,
    ) -> None:
        """`directory`: the folder; the data root's `approvals` by default. `protector`: how the files are protected;
        `default_protector()` by default. `logger`: where approvals that cannot be read are logged (the kind of failure only);
        nowhere if not given. `on_problem`: told of the same, as TypeScript's `onProblem` is (the store and the kind, never a
        record). Creates the folder."""
        self._root = os.fspath(directory) if directory is not None else paths.data("approvals")
        os.makedirs(self._root, exist_ok=True)
        self._seal_key_file = os.path.join(self._root, self.SEAL_KEY_NAME)
        self._protector = protector if protector is not None else default_protector()
        self._logger = logger
        self._on_problem = on_problem
        self._lock = asyncio.Lock()
        self._seal_key: bytes | None = None

    async def list(self, agent: str) -> list[StoredApproval]:
        async with self._lock:
            return await self._read(agent, for_write=False)

    async def add(self, agent: str, approval: StoredApproval) -> None:
        async with self._lock:
            kept = [a for a in await self._read(agent, for_write=True) if not _same_tool(a, approval)]
            kept.append(approval)
            await asyncio.to_thread(self._write, agent, kept)

    async def remove(self, agent: str, tool: str | None = None) -> None:
        async with self._lock:
            kept = [] if tool is None else [a for a in await self._read(agent, for_write=True) if a.tool != tool]
            await asyncio.to_thread(self._write, agent, kept)

    async def agents(self) -> list[str]:
        """The agents this folder holds approvals for (the export walks them), as their file names say. .NET:
        `IListsAgents.Agents`."""
        return await asyncio.to_thread(self._agents)

    def _agents(self) -> list[str]:
        if not os.path.isdir(self._root):
            return []
        return sorted(name[: -len(".json")] for name in os.listdir(self._root) if name.endswith(".json") and name != ".json")

    async def _read(self, agent: str, *, for_write: bool) -> list[StoredApproval]:
        """The agent's approvals; none when the file is another user's or damaged, or (to list them) is locked by another process
        for longer than a moment: the user is then asked again, and the log names the kind of failure. Before a write, a locked
        file stays an error, so the approvals in it are not written over."""
        try:
            data = await read_kept(self._path_of(agent))
            if data is None:
                return []
            return await asyncio.to_thread(self._open, agent, data)
        except (SecretProtectionError, ValueError) as error:
            self._unreadable(
                failure_kind(error),
                StoreProblemKind.UNDECRYPTABLE if isinstance(error, SecretProtectionError) else StoreProblemKind.UNREADABLE,
                agent,
            )
            return []
        except OSError as error:
            if for_write:
                raise
            self._unreadable(failure_kind(error), StoreProblemKind.UNREADABLE, agent)
            return []

    def _open(self, agent: str, data: bytes) -> list[StoredApproval]:
        records = _records(self._protector.unprotect(data))
        key = self._key(create=False)
        held = [r for r in records if key is not None and r.seal is not None and _fixed_equals(r.seal, _seal(key, agent, r))]
        if len(held) < len(records):
            self._unreadable("unsealed", StoreProblemKind.UNREADABLE, agent)  # planted, copied, or kept before 0.3.0: asked again
        return [r.approval for r in held]

    def _unreadable(self, kind: str, problem: StoreProblemKind, agent: str) -> None:
        write_log(self._logger, AgentLog.APPROVALS_UNREADABLE, {"Kind": kind})
        if self._on_problem is not None:
            with contextlib.suppress(Exception):  # a host's handler that throws never fails the store
                self._on_problem(StoreProblem(StoreName.APPROVALS, problem, agent))

    def _write(self, agent: str, approvals: list[StoredApproval]) -> None:
        path = self._path_of(agent)
        if not approvals:
            if os.path.exists(path):
                os.remove(path)
            return
        os.makedirs(self._root, exist_ok=True)  # the user's data may have been deleted (`delete_my_data`)
        key = self._key(create=True)
        if key is None:
            raise OSError("The approvals' seal key cannot be read.")
        members: list[dict[str, object]] = []
        for approval in approvals:
            record = _Record(approval, None, _o_format(approval.approved_at))
            member: dict[str, object] = {
                "tool": approval.tool,
                "tool_class": str(approval.tool_class),
                "approved_at": _json_time(approval.approved_at),
            }
            if approval.source is not None:
                member["source"] = approval.source
            if approval.server is not None:
                member["server"] = approval.server
            member["seal"] = _seal(key, agent, record)
            members.append(member)
        write_owner_only(path, self._protector.protect(dotnet_json(members).encode("utf-8")))

    def _key(self, *, create: bool) -> bytes | None:
        """This folder's seal key: 32 random bytes, protected with the store's protector (owner-only where nothing encrypts),
        made at the first write. None before that, or when it cannot be read: then no approval is held."""
        if self._seal_key is not None:
            return self._seal_key
        try:
            if os.path.exists(self._seal_key_file):
                kept = self._protector.unprotect(read_shared(self._seal_key_file))
                self._seal_key = kept if len(kept) == 32 else None
                return self._seal_key
        except (OSError, SecretProtectionError):
            return None
        if not create:
            return None
        key = secrets.token_bytes(32)
        os.makedirs(os.path.dirname(self._seal_key_file), exist_ok=True)
        write_owner_only(self._seal_key_file, self._protector.protect(key))
        self._seal_key = key
        return key

    def _path_of(self, agent: str) -> str:
        return os.path.join(self._root, paths.safe_name(agent) + ".json")


def _seal(key: bytes, agent: str, record: _Record) -> str:
    """The seal of one approval: HMAC-SHA256 over the version, the agent and every field but the seal, base64."""
    approval = record.approval
    text = "\n".join(
        [
            _SEAL_VERSION,
            paths.safe_name(agent),
            approval.tool,
            str(approval.tool_class),
            approval.source or "",
            approval.server or "",
            record.sealed_time,
        ]
    )
    return base64.b64encode(hmac.new(key, text.encode("utf-8"), hashlib.sha256).digest()).decode("ascii")


def _fixed_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8", errors="replace"), b.encode("utf-8", errors="replace"))


def _o_format(moment: datetime) -> str:
    """A time as .NET's `ToUniversalTime().ToString("O")` writes it: `2026-10-11T08:00:00.0000000+00:00`."""
    t = moment.astimezone(UTC) if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    return f"{t.year:04d}-{t.month:02d}-{t.day:02d}T{t.hour:02d}:{t.minute:02d}:{t.second:02d}.{t.microsecond:06d}0+00:00"


def _json_time(moment: datetime) -> str:
    """A time as System.Text.Json writes a `DateTimeOffset`: the fraction without its trailing zeros, the offset as `+00:00`."""
    t = moment.astimezone(UTC) if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    fraction = f".{t.microsecond:06d}".rstrip("0") if t.microsecond else ""
    return f"{t.year:04d}-{t.month:02d}-{t.day:02d}T{t.hour:02d}:{t.minute:02d}:{t.second:02d}{fraction}+00:00"


def _parse_time(text: str) -> tuple[datetime, str]:
    """A stored time as an aware UTC `datetime` and as `O` text (with its tenth of a microsecond, which the seal covers).
    Raises `ValueError` for text that is not an ISO 8601 time."""
    found = _TIME.fullmatch(text)
    if found is None:
        raise ValueError("Not a time.")
    year, month, day, hour, minute, second, fraction, zone = found.groups()
    digits = ((fraction or "") + "0000000")[:7]
    local = datetime(int(year), int(month), int(day), int(hour), int(minute), int(second), int(digits[:6]))
    offset = timedelta()
    if zone is not None and zone.upper() != "Z":
        offset = timedelta(hours=int(zone[1:3]), minutes=int(zone[4:6])) * (-1 if zone[0] == "-" else 1)
    moment = (local - offset).replace(tzinfo=UTC)
    return (
        moment,
        f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d}T{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d}.{moment.microsecond:06d}{digits[6]}+00:00",
    )


def _text(record: Mapping[str, object], name: str) -> str | None:
    value = record.get(name)
    if value is None or isinstance(value, str):
        return value
    raise ValueError(f"{name} is not text.")


def _records(data: bytes) -> list[_Record]:
    """The file's approvals as it keeps them. Raises `ValueError` for JSON that is not a list of approvals (a member of the wrong
    type, a class that is none of the four), as .NET's `JsonException`."""
    root: object = json.loads(data.decode("utf-8-sig"))
    if root is None:
        return []
    if not isinstance(root, list):
        raise ValueError("Not a list.")
    records: list[_Record] = []
    for item in cast("list[object]", root):
        if not isinstance(item, dict):
            raise ValueError("Not an approval.")
        # System.Text.Json reads names without regard to case.
        member = {name.lower(): value for name, value in cast("dict[str, object]", item).items()}
        tool = _text(member, "tool")
        shown = member.get("tool_class")
        if shown is None:
            tool_class = ToolClass.UNKNOWN
        elif isinstance(shown, str):
            tool_class = ToolClass(shown.lower())
        elif isinstance(shown, int) and not isinstance(shown, bool) and 0 <= shown < len(_CLASSES):
            tool_class = _CLASSES[shown]
        else:
            raise ValueError("Not a class.")
        stamp = _text(member, "approved_at")
        moment, sealed_time = _parse_time(stamp) if stamp is not None else (datetime.min.replace(tzinfo=UTC), _NO_TIME)
        records.append(
            _Record(
                StoredApproval(tool or "", tool_class, moment, _text(member, "source"), _text(member, "server")),
                _text(member, "seal"),
                sealed_time,
            )
        )
    return records
