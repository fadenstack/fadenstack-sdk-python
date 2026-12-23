"""A person's rights over the data on this device: the export of it (an access request, GDPR Art. 15 and 20), its removal (an
erasure request, GDPR Art. 17) and what a removal reports. TypeScript: `@fadenstack/agents` `dataRights.ts`. .NET:
`Fadenstack.Agents/DataRights.cs` (`DataDeletion`, `DataExport`, `ExportCounts`) with the device side of `FadenstackAgent`'s
`ExportMyDataAsync` and `DeleteMyDataAsync` (`DeleteSdkData`, `DeleteThisAppsData`).

TypeScript keeps the person's data in IndexedDB databases and in `localStorage`; a device has the person's folder
(`users/<user>/`), so this module does with its files what .NET's does, in .NET's order and with .NET's results:

- `write_export` is `DataExport.WriteAsync`: a ZIP of `README.txt`, `sessions/<agent>/<session>.json`, `approvals/<agent>.json`,
  the person's other files by an allowlist (preferences, the standalone language, skills, the MCP servers without what can hold
  a secret and their audit log, the provenance records and their log, the apps' records) and the record of tool calls
  (`audit/tool-calls.csv`). Never a token, a key or a secret value; a file the list does not know is named in the README.
- `build_export` is TypeScript's `buildExport`: the same data as one JSON document (`MyDataExport.to_wire()`), the other files
  read through `personal_data.read_personal_databases`.
- `delete_my_data` is `DeleteMyDataAsync`: the host's `before` callback, the SDK's own data (`delete_sdk_data`: this app's part
  or the person's whole folder), the other identities the person ticked, the log files, then the host's own data. The SDK's
  removal runs before the host's, so a host removal that fails never keeps it (GDPR Art. 17).

Not here, because a device has no such thing: `deleteHostIdentityData` and `HostData.indexedDb` / `localStoragePrefixes` /
`perIdentity` (a host's own databases and `localStorage` keys; its folders are `UsePersonFolders`, which
`my_data.plan_removal` and `my_data_identities.remove_identity` handle), `userDatabaseNames`, `deleteUserDatabases`,
`DefaultStores` (the agent makes the file stores at its start) and `deleteUserLocalStorage`.

PARITY: `DataDeletion.folders_removed` is TypeScript's `storesCleared` (IndexedDB databases there, folders and files here).

PARITY: the JSON document says "this device" where TypeScript says "this browser" in its `notIncluded` lines (a browser word that
has no meaning here, PORTING.md section 6); the README is .NET's.

PARITY: a session's entry in the ZIP keeps the time text the store holds (`2026-12-06T10:00:00.000Z`); .NET writes the
`DateTimeOffset` it read back from it as `2026-12-06T10:00:00+00:00`. The README and the JSON's line breaks are the OS's, as
.NET's (`Environment.NewLine`) and indented JSON uses a line feed.

PARITY: an MCP server's address in `mcp/servers.json` is cut by `personal_data.safe_address`, which keeps an http or https
address only (an address of another scheme becomes an empty text); .NET keeps the scheme and server of any absolute address.

PARITY: `unreadable` counts the session files that cannot be read at all, as .NET's ("session file(s) could not be read");
a damaged line inside a readable file is skipped by the store and reported through its `on_problem`. TypeScript counts each
damaged entry (it reads entry by entry from IndexedDB).

PARITY: the files of a person's `preferences` folder go into the ZIP as they are, as .NET's; TypeScript reads each row of its
databases, counts one that is not plain data as unreadable and leaves it out. The plain-data check here is the export
document's (`personal_data.read_personal_databases`).
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import time
import zipfile
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import IO, Final, cast

from fadenstack.agents import chat_removals
from fadenstack.agents import person_folders as person_folders_of
from fadenstack.agents.approval_store import ApprovalStore, FileApprovalStore, StoredApproval
from fadenstack.agents.audit import AuditExportFormat, AuditLog, AuditVerification, FileAuditLog, audit_iso
from fadenstack.agents.file_log import FileLog
from fadenstack.agents.file_session_store import FileSessionStore
from fadenstack.agents.log import AgentLog
from fadenstack.agents.my_data import (
    DataScope,
    MyDataPlan,
    all_app_folders,
    clean_server_url,
    forget_reasoning,
    path_of,
    plan_removal,
    remove_app_data,
)
from fadenstack.agents.my_data_identities import (
    HostDataRemoval,
    MyDataIdentity,
    confirm_identities,
    current_folder_name,
    remove_identity,
)
from fadenstack.agents.personal_data import PersonalDatabases, read_personal_databases, safe_address
from fadenstack.agents.session_store import SessionStore
from fadenstack.agents.store_support import TimeText, dotnet_json, failure_kind, lists_agents
from fadenstack.agents.transcript import TranscriptEntry
from fadenstack.agents.user_data import StorePrincipal
from fadenstack.client.logging import FadenstackLogger, write_log
from fadenstack.client.storage import paths, person_folders
from fadenstack.secrets import SecretProtectionError, default_protector, read_shared

__all__ = [
    "NOT_INCLUDED",
    "DataDeletion",
    "ExportCounts",
    "ExportPerson",
    "ExportScope",
    "ExportedApprovals",
    "ExportedAuditLog",
    "ExportedSession",
    "HostDataRemover",
    "HostDataScopeRemover",
    "MyDataExport",
    "MyDataExportCounts",
    "build_export",
    "delete_host_data",
    "delete_my_data",
    "delete_sdk_data",
    "write_export",
]

# ---- what it logs (names, ids, counts, kinds: never content) ---------------------------------------------------------------


# ---- what a removal reports ------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DataDeletion:
    """What `delete_my_data` did: the folders it removed, and whether a store the host passed was left to the host (it may hold
    other people's data, so the SDK does not empty it; the host deletes this person's part). TypeScript: `DataDeletion`
    (`storesCleared` is `folders_removed`). .NET: `DataDeletion`."""

    folders_removed: int
    """How many of the person's things the SDK removed (folders and files; one for the whole folder of a removal of all), plus
    what the host's own removal counted. TypeScript: `storesCleared`. .NET: `FoldersRemoved`."""
    host_session_store_left: bool
    """TypeScript: `hostSessionStoreLeft`."""
    host_approval_store_left: bool
    """TypeScript: `hostApprovalStoreLeft`."""
    scope: DataScope = DataScope.ALL_APPS
    """What was removed: this app's data, or all of the person's."""
    other_apps: tuple[str, ...] = ()
    """For `THIS_APP`: the other apps that use the person's data on this device, for which the shared data (skills, the MCP list,
    keys, provenance records, the person's other preferences) stayed. Empty: it went too. TypeScript: `otherApps`."""
    agents_kept: tuple[str, ...] = ()
    """This app's agents whose data stayed because another app uses the same agent. TypeScript: `agentsKept`."""
    log_files_removed: int = 0
    """How many log files the removal deleted (this app's own, or with `ALL_APPS` every file in the user's log folder). Files, not
    folders: it is not part of `folders_removed`. .NET: `LogFilesRemoved`."""
    log_files_left: int = 0
    """Log files that stayed because another process holds them open or the OS refused; the host may ask the person to close that
    app. .NET: `LogFilesLeft`."""
    other_identities_removed: int = 0
    """How many other identities' data the removal took as well: the ones the person ticked (`also_for`). TypeScript:
    `otherIdentitiesRemoved`."""
    other_identities_left: tuple[MyDataIdentity, ...] = ()
    """The ticked identities whose data could not be removed, or not all of it (a file in use, or the OS refused): the rest of
    the removal went. The person closes the app that uses them and removes again. .NET: `OtherIdentitiesLeft`."""
    person_folders_left: int = 0
    """An app's own folders (`UsePersonFolders`) that stayed because a file in them is in use (Windows: an app still runs with it,
    such as a browser); the rest of the removal went. The panel asks the person to close the app and remove again. .NET:
    `PersonFoldersLeft`."""

    @property
    def host_stores_left(self) -> bool:
        """Whether the person's data may still be in a store the host passed. TypeScript: `hostStoresLeft`."""
        return self.host_session_store_left or self.host_approval_store_left

    @property
    def shared_data_kept(self) -> bool:
        """Whether the shared data stayed because other apps use it. TypeScript: `sharedDataKept`."""
        return len(self.other_apps) > 0


HostDataRemover = Callable[[HostDataRemoval], Awaitable[int]]
"""The host's own removal (`AgentBuilder.UseHostDataRemoval`): told the scope and the other identities the person ticked, whose
data the SDK has just removed (so it removes what it keeps for them, such as a sign-in per server); returns how many things it
removed. TypeScript: `HostData.remove`."""

HostDataScopeRemover = Callable[[DataScope], Awaitable[int]]
"""The host's own removal that is told the scope only (`AgentBuilder.UseHostData`, before 0.3.1); returns how many things it
removed."""


async def delete_host_data(
    scope: DataScope,
    other_identities: Sequence[MyDataIdentity] = (),
    *,
    host_removal: HostDataRemover | None = None,
    host_data: HostDataScopeRemover | None = None,
) -> int:
    """Removes the host's data; how many things went. `host_removal` is told the scope and the other identities removed; failing
    that, `host_data` is told the scope. Neither: 0. TypeScript: `deleteHostData` (its database and `localStorage` lists have
    no meaning on a device). .NET: the last step of `DeleteMyDataAsync`."""
    if host_removal is not None:
        return await host_removal(HostDataRemoval(scope, tuple(other_identities)))
    if host_data is not None:
        return await host_data(scope)
    return 0


# ---- the export as a JSON document (TypeScript) ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExportedSession:
    """One session in an export. TypeScript: `ExportedSession`."""

    agent: str
    id: str
    started: str
    last_activity: str
    """TypeScript: `lastActivity`."""
    title: str | None
    entries: tuple[TranscriptEntry, ...]
    """Every entry of the transcript, decrypted."""


@dataclass(frozen=True, slots=True)
class ExportedApprovals:
    """One agent's "Allow always" approvals in an export."""

    agent: str
    approvals: tuple[StoredApproval, ...]


@dataclass(frozen=True, slots=True)
class MyDataExportCounts:
    """What an export holds. TypeScript: `MyDataExport.counts`."""

    agents: int
    sessions: int
    approvals: int
    unreadable: int
    databases: int | None = None
    records: int | None = None


@dataclass(frozen=True, slots=True)
class ExportedAuditLog:
    """The record of tool calls as an export holds it: `csv` is what `AuditLog.export(CSV)` gives, with the verification result at
    the top; `verification` says the same as a value. TypeScript: `MyDataExport.auditLog`."""

    csv: str
    verification: AuditVerification


@dataclass(frozen=True, slots=True)
class ExportScope:
    """The calling app and what a removal of its data takes, for an export of `THIS_APP`. TypeScript: `ExportScope`. .NET:
    `DataExport.AppScope`."""

    app: str
    plan: MyDataPlan


@dataclass(frozen=True, slots=True)
class ExportPerson:
    """Whose other data an export of the JSON document reads: `principal` is the signed-in person (None for a server that names no
    user: the shared folders of an older SDK). TypeScript: `personal?: { principal }`."""

    principal: StorePrincipal | None


NOT_INCLUDED: Final = (
    "Sign-in tokens and other secrets: they give access to your account and are never exported.",
    "Earlier data that was set aside unopened, and data for another address of your server, if this device has any. It may "
    'belong to another sign-in, so it is not exported. "Remove my data" can remove it.',
    "The keys that protect your data on this device (the encryption key of your chats and the device's signing key for "
    "provenance "
    "records), and the values of your MCP servers' headers, which can hold tokens.",
    "Anything the server keeps (accounts, requests it served, audit and usage records): ask the operator of your Fadenstack "
    "server for it.",
)
"""What the JSON export leaves out, and why (as the .NET README says). TypeScript: `NOT_INCLUDED`."""


@dataclass(frozen=True, slots=True)
class MyDataExport:
    """What an access request (GDPR Art. 15 and 20) gets: the person's data on this device as one JSON document (`to_wire`).
    TypeScript: `MyDataExport`.

    The person's `localStorage` entries of the TypeScript document have no meaning on a device and are not there.
    """

    exported_at: datetime
    """TypeScript: `exportedAt`."""
    sessions: tuple[ExportedSession, ...]
    approvals: tuple[ExportedApprovals, ...]
    counts: MyDataExportCounts
    not_included: tuple[str, ...]
    """What is not in it, and why. TypeScript: `notIncluded`."""
    scope: DataScope | None = None
    databases: Mapping[str, Mapping[str, list[object]]] | None = None
    """The person's other files, by an allowlist per folder and file (`personal_data.read_personal_databases`): `preferences` and
    `apps` (the records), each file one object store of the database named after its folder; never a key. A database that does
    not exist is absent."""
    audit_log: ExportedAuditLog | None = None
    """The person's record of tool calls: absent for an export of `THIS_APP` while other apps use the person's data (it is shared
    data, like the provenance records, and goes with "Remove all" or when no other app uses the device). No prompt, answer,
    argument or result text is in it, only a hash of each call's arguments. TypeScript: `auditLog`."""
    app: str | None = None
    """For `THIS_APP`: the app."""
    other_apps: tuple[str, ...] | None = None
    """For `THIS_APP` while other apps use the person's data: the apps whose data (and the shared data) is not in it. TypeScript:
    `otherApps`."""
    agents_kept: tuple[str, ...] | None = None
    """For `THIS_APP`: this app's agents whose chats are not in it because another app uses the same agent. TypeScript:
    `agentsKept`."""

    def to_wire(self) -> dict[str, object]:
        """The document as TypeScript writes it: `format`, `version`, camelCase names, times as ISO 8601 text."""
        counts: dict[str, object] = {
            "agents": self.counts.agents,
            "sessions": self.counts.sessions,
            "approvals": self.counts.approvals,
            "unreadable": self.counts.unreadable,
        }
        if self.counts.databases is not None and self.counts.records is not None:
            counts["databases"] = self.counts.databases
            counts["records"] = self.counts.records
        wire: dict[str, object] = {
            "format": "fadenstack-my-data",
            "version": 1,
            "exportedAt": _iso_ms(self.exported_at),
            "sessions": [
                {
                    "agent": s.agent,
                    "id": s.id,
                    "started": s.started,
                    "lastActivity": s.last_activity,
                    "title": s.title,
                    "entries": [_entry_wire(e) for e in s.entries],
                }
                for s in self.sessions
            ],
            "approvals": [{"agent": a.agent, "approvals": [_approval_wire(x) for x in a.approvals]} for a in self.approvals],
            "counts": counts,
        }
        if self.databases is not None:
            wire["databases"] = {
                name: {store: list(rows) for store, rows in stores.items()} for name, stores in self.databases.items()
            }
        if self.audit_log is not None:
            wire["auditLog"] = {"csv": self.audit_log.csv, "verification": _verification_wire(self.audit_log.verification)}
        wire["notIncluded"] = list(self.not_included)
        if self.scope is not None:
            wire["scope"] = str(self.scope)
        if self.app is not None:
            wire["app"] = self.app
        if self.other_apps is not None:
            wire["otherApps"] = list(self.other_apps)
        if self.agents_kept is not None:
            wire["agentsKept"] = list(self.agents_kept)
        return wire


def _iso_ms(moment: datetime) -> str:
    """`Date.toISOString()`: UTC, to the millisecond."""
    return audit_iso(moment)


def _entry_wire(entry: TranscriptEntry) -> dict[str, object]:
    return {
        "id": entry.id,
        "parentId": entry.parent_id,
        "timestamp": entry.timestamp,
        "type": entry.type,
        "turnId": entry.turn_id,
        "status": entry.status,
        "data": dict(entry.data),
    }


def _approval_wire(approval: StoredApproval) -> dict[str, object]:
    wire: dict[str, object] = {
        "tool": approval.tool,
        "toolClass": str(approval.tool_class),
        "approvedAt": _iso_ms(approval.approved_at),
    }
    if approval.source is not None:
        wire["source"] = approval.source
    if approval.server is not None:
        wire["server"] = approval.server
    return wire


def _verification_wire(v: AuditVerification) -> dict[str, object]:
    wire: dict[str, object] = {"intact": v.intact, "entries": v.entries}
    if v.first_seq is not None:
        wire["firstSeq"] = v.first_seq
    if v.first_time is not None:
        wire["firstTime"] = audit_iso(v.first_time)
    if v.last_time is not None:
        wire["lastTime"] = audit_iso(v.last_time)
    if v.broken_at_seq is not None:
        wire["brokenAtSeq"] = v.broken_at_seq
    if v.problem is not None:
        wire["problem"] = v.problem
    return wire


async def build_export(
    sessions: SessionStore,
    approvals: ApprovalStore,
    slug: str,
    unreadable: Callable[[], int],
    *,
    personal: ExportPerson | None = None,
    scope: ExportScope | None = None,
    audit: AuditLog | None = None,
) -> MyDataExport:
    """Reads everything the stores hold -- through the stores, so decrypted the way they decrypt -- into one document. A store
    that cannot name its agents (the host's own) is read for `slug` only. `unreadable` counts what could not be read (the stores'
    problems). With `personal`, the person's other files are read too (`personal_data.read_personal_databases`). TypeScript:
    `buildExport`."""
    before = unreadable()
    failed = 0
    # This app only, while other apps use the person's data: exactly what its removal takes (owner, 16 Nov).
    only = {paths.safe_name(a) for a in scope.plan.own_agents} if scope is not None and not scope.plan.shared_goes else None

    def kept(agents: list[str]) -> list[str]:
        return [a for a in agents if only is None or paths.safe_name(a) in only]

    session_agents = kept(await _agents_of(sessions, [slug]))
    approval_agents = kept(await _agents_of(approvals, [slug]))
    exported_sessions: list[ExportedSession] = []
    for agent in session_agents:
        for info in await sessions.list(agent):
            try:
                entries = await sessions.read(agent, info.id)
            except Exception:  # damaged: it cannot be read, so it cannot be handed over
                failed += 1
                continue
            exported_sessions.append(
                ExportedSession(agent, info.id, info.started, info.last_activity, info.title, tuple(entries))
            )
    exported_approvals: list[ExportedApprovals] = []
    approval_count = 0
    for agent in approval_agents:
        listed = await approvals.list(agent)
        if listed:
            exported_approvals.append(ExportedApprovals(agent, tuple(listed)))
            approval_count += len(listed)
    # The person's other files: what the removal takes, without secrets.
    others = await read_personal_databases(personal.principal) if personal is not None else None
    if others is not None and scope is not None and only is not None:
        others = _own_databases(others, scope)
    # The record of tool calls is shared data: in this app's export only when no other app uses the device (the rule of its
    # removal).
    audit_log: ExportedAuditLog | None = None
    if audit is not None and only is None:
        try:
            audit_log = ExportedAuditLog(await audit.export(AuditExportFormat.CSV), await audit.verify())
        except Exception:  # it cannot be read, so it cannot be handed over
            failed += 1
    return MyDataExport(
        exported_at=datetime.now(UTC),
        sessions=tuple(exported_sessions),
        approvals=tuple(exported_approvals),
        counts=MyDataExportCounts(
            agents=len({*session_agents, *approval_agents}),
            sessions=len(exported_sessions),
            approvals=approval_count,
            unreadable=failed + (unreadable() - before) + (others.unreadable if others is not None else 0),
            databases=others.found if others is not None else None,
            records=others.records if others is not None else None,
        ),
        not_included=(*NOT_INCLUDED, *(_stayed(scope.plan) if scope is not None and only is not None else ())),
        scope=DataScope.THIS_APP if scope is not None else DataScope.ALL_APPS,
        databases=others.databases if others is not None else None,
        audit_log=audit_log,
        app=scope.app if scope is not None else None,
        other_apps=tuple(a.name for a in scope.plan.other_apps) if scope is not None and only is not None else None,
        agents_kept=tuple(scope.plan.kept_agents) if scope is not None and only is not None else None,
    )


async def _agents_of(store: object, fallback: list[str]) -> list[str]:
    """The agents a store holds data for when it can name them (the stores' own folders), else `fallback`."""
    return await store.agents() if lists_agents(store) else fallback


def _stayed(plan: MyDataPlan) -> list[str]:
    """What stayed because other apps use it. PARITY: TypeScript says "in this browser"; this says "on this device"."""
    if plan.other_apps:
        names = ", ".join(a.name for a in plan.other_apps)
        lines = [
            f"What other Fadenstack apps on this device use ({names}): your skills, your MCP servers, your provenance records, "
            "your record of tool calls and your other settings. Export all of your Fadenstack data to get them."
        ]
    else:
        # A server that names no user: the data is this device's, shared by every agent on it.
        lines = [
            "The other agents' chats and the settings this device shares between Fadenstack apps. Export all of your Fadenstack "
            "data to get them."
        ]
    if plan.kept_agents:
        lines.append(f"The chats of {', '.join(plan.kept_agents)}, which another app uses too.")
    return lines


def _own_databases(all_: PersonalDatabases, scope: ExportScope) -> PersonalDatabases:
    """This app's part of the person's other files: its record, and its agents' thinking levels (the rest stays, other apps use
    it). The files are the shape `read_personal_databases` reads them in: a record per `apps/<app>.json`, the levels as one row
    of `preferences/reasoning.json`."""
    databases: dict[str, Mapping[str, list[object]]] = {}
    records = 0
    mine = {
        store: rows
        for store, rows in (all_.databases.get("apps") or {}).items()
        if any(isinstance(r, dict) and cast("dict[str, object]", r).get("app") == scope.app for r in rows)
    }
    if mine:
        databases["apps"] = mine
        records += len(mine)
    own = {paths.safe_name(a) for a in scope.plan.own_agents}
    picks: list[object] = []
    for row in (all_.databases.get("preferences") or {}).get("reasoning", []):
        if isinstance(row, dict):
            levels = {k: v for k, v in cast("dict[str, object]", row).items() if paths.safe_name(k) in own}
            if levels:
                picks.append(levels)
    if picks:
        databases["preferences"] = {"reasoning": picks}
        records += len(picks)
    return PersonalDatabases(databases, len(databases), records, all_.unreadable)


# ---- the export as a ZIP (.NET) ----------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExportCounts:
    """What an export wrote. .NET: `ExportCounts`."""

    agents: int
    sessions: int
    approvals: int
    unreadable: int
    files: int = 0
    """The other files of the person's folder that went in (preferences, skills, the MCP list, provenance)."""
    audit_entries: int | None = None
    """How many entries of the record of tool calls went in (`audit/tool-calls.csv`); None when the record was not part of this
    export. .NET: `AuditEntries`."""
    audit_intact: bool = True
    """Whether the record of tool calls was intact when it went in. .NET: `AuditIntact`."""


# The MCP list's keys that hold no secret and go out as they are (the desktop's file, version 1, and its F05 keys).
_SERVER_KEYS: Final = (
    "label",
    "enabled",
    "command",
    "workingFolder",
    "callTimeoutSeconds",
    "origin",
    "trusted",
    "plainHttpInLan",
    "toolClasses",
)
_MAX_APP_FILE_BYTES: Final = 1024 * 1024
"""The largest file of an app's own folder that goes into an export; a larger one is named as left."""

_STORE, _COPY, _SERVER_LIST, _SECRET, _SKIP, _UNKNOWN = "store", "copy", "server_list", "secret", "skip", "unknown"
_APP_RECORD: Final = "app_record"  # an app record: its addresses go out as `clean_server_url` keeps them


def _is_log(name: str, log: str) -> bool:
    """The log or one of its rotations (`.1`, `.2`, ...)."""
    return name == log or (name.startswith(log + ".") and all(c.isdecimal() for c in name[len(log) + 1 :]))


def _kind_of(relative: str) -> str:
    parts = relative.split("/")
    name = parts[-1]
    if name.startswith(".") and name.endswith(".tmp"):
        return _SKIP  # the file of `write_owner_only` before its rename
    top = parts[0]
    if top in ("sessions", "approvals", "audit"):
        return _STORE  # the audit log's lines are encrypted: it goes in through the log (audit/tool-calls.csv)
    if top == "keys":
        return _SECRET
    if top == "language" and len(parts) == 1:
        return _COPY
    if top == "apps" and len(parts) == 2 and name.endswith(".json"):
        return _APP_RECORD  # a 0.3.3 record can hold a user or a query in its address
    if top == "preferences" and len(parts) == 2 and name.endswith(".json"):
        return _COPY
    if top == "skills" and len(parts) > 1:
        return _COPY
    if top == "mcp":
        if relative == "mcp/servers.dat":
            return _SERVER_LIST
        if relative == "mcp/servers.dat.lock":
            return _SKIP
        if len(parts) == 2 and _is_log(name, "audit.jsonl"):
            return _COPY
    if top == "provenance":
        if len(parts) == 3 and parts[1] == "records" and name.endswith(".json"):
            return _COPY
        if len(parts) == 2 and _is_log(name, "placements.jsonl"):
            return _COPY
        if relative == "provenance/policies.json":
            return _COPY  # the last marking rule each server gave, by server address and agent (0.3.4)
    if relative == person_folders.OWNER_RECORD_NAME:
        return _COPY  # the SHA-256 of the person's id (0.3.4)
    if top == person_folders.NOTICE_PARTS[0] and _is_notice(parts):
        return _COPY  # the earlier-data flags and each app's told marks (0.3.4)
    return _UNKNOWN


_NOTICE_NAMES: Final = frozenset({person_folders.NOTICE_PARTS[1], person_folders.OTHER_ADDRESS_NOTICE_PARTS[1]})


def _is_notice(parts: Sequence[str]) -> bool:
    """`notices/<flag>`, or `notices/told/<app>/<flag>`: a flag that earlier data is on the device, or an app's mark that it told
    the person."""
    return (len(parts) == 2 and parts[1] in _NOTICE_NAMES) or (
        len(parts) == 4 and parts[1] == person_folders.TOLD_FOLDER and parts[3] in _NOTICE_NAMES
    )


class _Zip:
    def __init__(self, destination: IO[bytes]) -> None:
        self._zip = zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED)
        self._stamp = time.localtime()[:6]

    def add(self, name: str, content: bytes, written: float | None = None) -> None:
        """`written`: the file's own time (seconds since the epoch), kept in the ZIP when a ZIP can hold it (1980 to 2107)."""
        stamp = self._stamp
        if written is not None:
            local = time.localtime(written)[:6]
            if 1980 <= local[0] <= 2107:
                stamp = local
        info = zipfile.ZipInfo(name, date_time=stamp)
        info.compress_type = zipfile.ZIP_DEFLATED
        self._zip.writestr(info, content)

    def add_text(self, name: str, text: str) -> None:
        self.add(name, text.encode("utf-8"))

    def close(self) -> None:
        self._zip.close()  # writes the directory; the destination stays open


_REPARSE_POINT: Final = 0x400
"""FILE_ATTRIBUTE_REPARSE_POINT: a junction, a symbolic link or another reparse point on Windows."""


def _is_reparse(path: str) -> bool:
    attributes: int = getattr(os.lstat(path), "st_file_attributes", 0)
    return os.path.islink(path) or bool(attributes & 0x400)


def _same_path(a: str, b: str) -> bool:
    """Whether two paths name the same place, as written (no link is resolved)."""
    return os.path.normcase(os.path.abspath(a)).rstrip("\\/") == os.path.normcase(os.path.abspath(b)).rstrip("\\/")


def _relative(path: str, root: str) -> str:
    return os.path.relpath(path, root).replace(os.sep, "/")


def _look(path: str) -> str | None:
    """What an entry is: `link`, `folder` or `file`; None when it is gone (a write's temporary file). One that cannot be looked
    at counts as a link: it is left out."""
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return "link"
    if stat.S_ISLNK(status.st_mode) or getattr(status, "st_file_attributes", 0) & _REPARSE_POINT:
        return "link"
    return "folder" if stat.S_ISDIR(status.st_mode) else "file"


def _entries_below(root: str, person_root: str, left: list[str]) -> list[tuple[str, bool]]:
    """The files in `root` and the folders below it, listed exactly, each with whether it is a link, in the order of their paths
    (as .NET's `OrderBy(p, Ordinal)`). A link, to a file or a folder, is given as itself and never followed: it could lead to
    another person's data or anywhere on the disk (OWASP ASVS 5.0 V5.3.2). A folder that cannot be listed goes into `left`, by its
    path from `person_root`; what went meanwhile is not there. .NET: `EntriesBelow`."""
    found: list[tuple[str, bool]] = []
    folders = [root]
    while folders:
        current = folders.pop()
        try:
            with os.scandir(current) as scanned:
                names = [entry.path for entry in scanned]
        except FileNotFoundError:
            continue  # removed meanwhile
        except OSError:
            where = _relative(current, person_root) if len(current) > len(person_root) else "."
            if where not in left:
                left.append(where)
            continue
        for path in names:
            kind = _look(path)
            if kind == "link":
                found.append((path, True))
            elif kind == "folder":
                folders.append(path)
            elif kind == "file":
                found.append((path, False))
    return sorted(found)


class _PersonsFiles:
    """The person's files beyond sessions and approvals, as they go into the ZIP."""

    def __init__(self, app_folders: Collection[str] | None, exported_folders: Collection[str] | None) -> None:
        self.count = 0
        self.kinds: set[str] = set()
        """The top folders (or files) something went in from: the README names only those."""
        self.servers = 0
        self.key_left = False
        self.left: list[str] = []
        self.app_folders: dict[str, str] = {}
        """The apps' own folders in the person's folder that are not exported (lower case to name): named in the README."""
        self.exported_app_folders: dict[str, str] = {}
        """The apps' own folders that went into the export as their files."""
        self._app_folders = {f.lower() for f in person_folders_of.valid(app_folders)}
        self._exported = {f.lower() for f in person_folders_of.valid(exported_folders)}

    def add_app_file(self, zip_: _Zip, path: str, relative: str, top: str) -> None:
        """A file of an app's own folder the app marked for the export: copied as it is, up to its size limit; never through a
        link."""
        try:
            if _is_reparse(path) or os.stat(path).st_size > _MAX_APP_FILE_BYTES:
                self.left.append(relative)
                return
        except OSError:
            self.left.append(relative)
            return
        self.copy(zip_, path, relative)
        self.kinds.discard(top)  # named by its own line in the README, not as one of the SDK's kinds
        self.exported_app_folders[top.lower()] = top

    def leave(self, relative: str) -> None:
        """Names what stays on the device, once."""
        if relative not in self.left:
            self.left.append(relative)

    def add_app_folder_files(self, zip_: _Zip, person_folder: str, name: str) -> None:
        root = os.path.join(person_folder, name)
        if not os.path.isdir(root) or _is_reparse(root):
            return
        full = os.path.abspath(person_folder).rstrip("/" + os.sep)
        for file, _ in _entries_below(os.path.join(full, name), full, self.left):
            self.add_app_file(zip_, file, _relative(file, full), name)  # a link is left out there

    def add_folder(self, zip_: _Zip, folder: str) -> None:
        if not os.path.isdir(folder):
            return
        root = os.path.abspath(folder).rstrip("/" + os.sep)
        for path, is_link in _entries_below(root, root, self.left):
            relative = _relative(path, root)
            top = relative.split("/")[0]
            if "/" in relative and top.lower() in self._exported:
                self.add_app_file(zip_, path, relative, top)  # an app's own folder of the person's settings: exported as it is
                continue
            if "/" in relative and top.lower() in self._app_folders:
                self.app_folders[top.lower()] = top  # an app's own folder (a browser profile with sign-ins): never exported
                continue
            if is_link:
                self.leave(relative)  # never followed: it could lead to another person's data
                continue
            kind = _kind_of(relative)
            if kind == _COPY:
                self.copy(zip_, path, relative)
            elif kind == _APP_RECORD:
                self.copy_record(zip_, path, relative)
            elif kind == _SERVER_LIST:
                self.add_servers(zip_, path, relative)
            elif kind == _SECRET:
                self.key_left = True
            elif kind == _UNKNOWN:
                self.left.append(relative)

    def add_apps_own(self, zip_: _Zip, folder: str, scope: ExportScope) -> None:
        """This app only: its record and its agents' thinking levels (the rest of the person's files stays, other apps use it)."""
        record = path_of(folder, scope.app)
        if os.path.isfile(record):
            self.copy_record(zip_, record, "apps/" + os.path.basename(record))
        self.add_own_reasoning(zip_, os.path.join(folder, "preferences", "reasoning.json"), scope.plan.own_agents)
        self.add_own_told_marks(zip_, folder, scope.app)
        for own in scope.plan.own_folders:
            if not os.path.isdir(os.path.join(folder, own)):
                continue
            if own.lower() in self._exported:
                self.add_app_folder_files(zip_, folder, own)  # the person's settings the app keeps: exported as they are
            else:
                self.app_folders[own.lower()] = own  # what this app's removal takes, but never exported

    def add_own_told_marks(self, zip_: _Zip, folder: str, app: str) -> None:
        """This app's marks that it told the person of earlier data (`notices/told/<app>/`); the flags and other apps' marks are
        shared."""
        parts = (person_folders.NOTICE_PARTS[0], person_folders.TOLD_FOLDER, paths.safe_name(app))
        for flag in sorted(_NOTICE_NAMES):
            relative = "/".join((*parts, flag))
            steps = [os.path.join(folder, *(*parts, flag)[: i + 1]) for i in range(len(parts) + 1)]
            if any(os.path.lexists(step) and _is_reparse(step) for step in steps):
                self.left.append(relative)  # a link leads elsewhere: never followed
            elif os.path.isfile(steps[-1]):
                self.copy(zip_, steps[-1], relative)

    def add_own_reasoning(self, zip_: _Zip, reasoning: str, agents: Sequence[str]) -> None:
        """The agents' thinking levels from `reasoning`, without the other agents'."""
        try:
            if not os.path.isfile(reasoning):
                return
            with open(reasoning, "rb") as stream:
                parsed: object = json.loads(stream.read().decode("utf-8-sig"))
            if parsed is None:
                return
            if not isinstance(parsed, dict) or not all(
                v is None or isinstance(v, str) for v in cast("dict[str, object]", parsed).values()
            ):
                raise ValueError("Not a map of text.")
            wanted = {paths.safe_name(a) for a in agents}
            own = {k: v for k, v in cast("dict[str, object]", parsed).items() if paths.safe_name(k) in wanted}
            if own:
                zip_.add_text("preferences/reasoning.json", dotnet_json(own, indented=True))
                self.count += 1
                self.kinds.add("preferences")
        except (OSError, ValueError):
            self.left.append("preferences/reasoning.json")

    def add_preferences(self, zip_: _Zip, folder: str) -> None:
        """A server that names no user: the shared preferences of an older SDK (the thinking level)."""
        if not os.path.isdir(folder):
            return
        for name in sorted(n for n in os.listdir(folder) if n.endswith(".json") and os.path.isfile(os.path.join(folder, n))):
            self.copy(zip_, os.path.join(folder, name), "preferences/" + name)

    def copy(self, zip_: _Zip, path: str, relative: str) -> None:
        try:
            content = read_shared(path)
            written: float | None = os.path.getmtime(path)
        except OSError:
            self.left.append(relative)
            return
        zip_.add(relative, content, written)
        self.count += 1
        self.kinds.add(relative.split("/", maxsplit=1)[0])

    def copy_record(self, zip_: _Zip, path: str, relative: str) -> None:
        """An app record with its addresses (`server`, `gateway`) as `clean_server_url` keeps them: without a user and password, a
        query or a fragment; one that is not an http or https address is left out. A record that is not a JSON object is not
        exported. .NET: `CopyRecord`."""
        try:
            parsed: object = json.loads(read_shared(path).decode("utf-8-sig"))
            written: float | None = os.path.getmtime(path)
        except (OSError, ValueError):
            self.left.append(relative)
            return
        if not isinstance(parsed, dict):
            self.left.append(relative)
            return
        record = cast("dict[str, object]", parsed)
        for field in ("server", "gateway"):
            if field in record:
                address = clean_server_url(record[field])
                if address is None:
                    del record[field]
                else:
                    record[field] = address
        zip_.add(relative, dotnet_json(record, indented=True).encode("utf-8"), written)
        self.count += 1
        self.kinds.add("apps")

    def add_servers(self, zip_: _Zip, path: str, relative: str) -> None:
        """The list is decrypted as the MCP store decrypts it; each server goes out with the keys that hold no secret, the address
        without what can (user and password, query, fragment), the number of arguments, and the names of its environment
        variables and headers. A key this list does not know is left out, so a later secret never slips through."""
        try:
            root: object = json.loads(default_protector().unprotect(read_shared(path)).decode("utf-8-sig"))
        except (OSError, SecretProtectionError, ValueError):
            self.left.append(relative)
            return
        found = cast("dict[str, object]", root).get("servers") if isinstance(root, dict) else None
        servers = cast("list[object]", found) if isinstance(found, list) else []
        safe: list[dict[str, object]] = []
        for node in servers:
            if not isinstance(node, dict):
                continue
            server = cast("dict[str, object]", node)
            item: dict[str, object] = {}
            for key in _SERVER_KEYS:
                value = server.get(key)
                if value is not None and _plain(value):
                    item[key] = value
            url = server.get("url")
            if isinstance(url, str):
                item["url"] = safe_address(url) or ""
            arguments = server.get("arguments")
            item["argumentCount"] = len(cast("list[object]", arguments)) if isinstance(arguments, list) else 0
            item["environmentNames"] = _names(server.get("environment"))
            item["headerNames"] = _names(server.get("headers"))
            safe.append(item)
        zip_.add_text("mcp/servers.json", dotnet_json({"servers": safe}, indented=True))
        self.count += 1
        self.servers = len(safe)
        self.kinds.add("mcp")


def _plain(value: object) -> bool:
    """A value of the allowed keys: a string, number, bool, or an object of strings (the raises); nothing nested deeper."""
    if isinstance(value, dict):
        return all(isinstance(v, str) for v in cast("dict[str, object]", value).values())
    return not isinstance(value, list)


def _names(pairs: object) -> list[str]:
    names: list[str] = []
    for pair in cast("list[object]", pairs) if isinstance(pairs, list) else []:
        name = cast("dict[str, object]", pair).get("name") if isinstance(pair, dict) else None
        if isinstance(name, str):
            names.append(name)
    return names


def _entries_json(entries: Sequence[TranscriptEntry]) -> str:
    wire: list[dict[str, object]] = []
    for entry in entries:
        item: dict[str, object] = {"id": entry.id}
        if entry.parent_id is not None:
            item["parent_id"] = entry.parent_id
        item["timestamp"] = TimeText(entry.timestamp)
        item["type"] = entry.type
        if entry.turn_id is not None:
            item["turn_id"] = entry.turn_id
        if entry.status is not None:
            item["status"] = entry.status
        item["data"] = dict(entry.data)
        wire.append(item)
    return dotnet_json(wire, indented=True)


def _approvals_json(listed: Sequence[StoredApproval]) -> str:
    wire: list[dict[str, object]] = []
    for approval in listed:
        item: dict[str, object] = {
            "tool": approval.tool,
            "tool_class": str(approval.tool_class),
            "approved_at": approval.approved_at,
        }
        if approval.source is not None:
            item["source"] = approval.source
        if approval.server is not None:
            item["server"] = approval.server
        wire.append(item)
    return dotnet_json(wire, indented=True)


def _root_of(store: object) -> str | None:
    """The folder of one of the SDK's file stores; None for a store of the host's own."""
    return store.root if isinstance(store, FileSessionStore | FileApprovalStore | FileAuditLog) else None


class _Reach:
    """Whether the SDK's own stores are reached below the person's folder: never through a link there, which could lead to
    another person's data (OWASP ASVS 5.0 V5.3.2). A folder the host chose for a store is the host's. A person's folder that
    is a link itself is not read at all. .NET: `Reached` in `DataExport.WriteAsync`."""

    def __init__(self, files: _PersonsFiles, person_folder: str | None) -> None:
        self._files = files
        self._home = person_folder if person_folder is not None else paths.data_root()
        self.elsewhere = person_folder is not None and person_folders_of.is_link(person_folder)
        """The person's folder is a link: nothing of it is read."""
        if self.elsewhere:
            files.leave("(your whole folder)")

    def __call__(self, root: str | None, *parts: str) -> bool:
        """Whether the store at `root` may be read at `parts` below the person's folder (a link there is named in the README)."""
        if root is None or not _same_path(root, os.path.join(self._home, parts[0])):
            return True
        if not self.elsewhere and (link := person_folders_of.link_on(self._home, *parts)) is not None:
            self._files.leave(link)
            return False
        return not self.elsewhere


async def write_export(
    destination: IO[bytes],
    sessions: SessionStore,
    approvals: ApprovalStore,
    slug: str,
    *,
    person_folder: str | None = None,
    shared_preferences: str | None = None,
    scope: ExportScope | None = None,
    audit: AuditLog | None = None,
    app_folders: Collection[str] | None = None,
    exported_folders: Collection[str] | None = None,
    logger: FadenstackLogger | None = None,
) -> ExportCounts:
    """Writes the ZIP to `destination` (left open): `README.txt`, `sessions/<agent>/<session>.json` and `approvals/<agent>.json`,
    then the person's other files from `person_folder` (None: a server that names no user, whose shared `preferences` in
    `shared_preferences` go in instead). A store that cannot list its agents (the host's own) is read for `slug` only. Logs the
    export (counts only). .NET: `DataExport.WriteAsync` (and the log line of `FadenstackAgent.ExportMyDataAsync`)."""
    zip_ = _Zip(destination)
    try:
        # This app only, while other apps use the person's data: exactly what its removal takes (owner, 16 Nov).
        only = {paths.safe_name(a) for a in scope.plan.own_agents} if scope is not None and not scope.plan.shared_goes else None

        async def agents_of(store: object) -> list[str]:
            names = await _agents_of(store, [paths.safe_name(slug)])
            return [a for a in names if only is None or a in only]

        session_agents = await agents_of(sessions)
        approval_agents = await agents_of(approvals)
        session_count = approval_count = unreadable = 0
        files = _PersonsFiles(app_folders, exported_folders)
        reached = _Reach(files, person_folder)
        if reached.elsewhere:
            person_folder = shared_preferences = None
        session_agents = [a for a in session_agents if reached(_root_of(sessions), "sessions", a)]
        approval_agents = [a for a in approval_agents if reached(_root_of(approvals), "approvals", a + ".json")]
        for agent in session_agents:
            for info in await sessions.list(agent):
                if not reached(_root_of(sessions), "sessions", agent, paths.safe_name(info.id) + ".jsonl"):
                    continue
                try:
                    entries = await sessions.read(agent, info.id)
                    zip_.add_text(f"sessions/{agent}/{paths.safe_name(info.id)}.json", _entries_json(entries))
                    session_count += 1
                except (SecretProtectionError, ValueError):
                    unreadable += 1  # damaged, or another user's: it cannot be read, so it cannot be handed over; PARITY: a file
        for agent in approval_agents:
            listed = await approvals.list(agent)
            if listed:
                zip_.add_text(f"approvals/{agent}.json", _approvals_json(listed))
                approval_count += len(listed)

        def person_files() -> None:
            if person_folder is not None and only is not None and scope is not None:
                files.add_apps_own(zip_, person_folder, scope)
            elif person_folder is not None:
                files.add_folder(zip_, person_folder)
            elif shared_preferences is not None and only is not None and scope is not None:
                files.add_own_reasoning(zip_, os.path.join(shared_preferences, "reasoning.json"), scope.plan.own_agents)
            elif shared_preferences is not None:
                files.add_preferences(zip_, shared_preferences)

        await asyncio.to_thread(person_files)
        # The record of tool calls is the person's shared data, like the provenance records: in this app's export only when no
        # other Fadenstack app uses the device (the same rule as its removal). Read through the log, so decrypted, with its
        # verification on top.
        audit_entries: int | None = None
        audit_intact = True
        if audit is not None and only is None and reached(_root_of(audit), "audit", FileAuditLog.FILE_NAME):
            csv = await audit.export(AuditExportFormat.CSV)
            verification = await audit.verify()
            audit_entries, audit_intact = verification.entries, verification.intact
            zip_.add("audit/tool-calls.csv", csv.encode("utf-8"))
        counts = ExportCounts(
            len({*session_agents, *approval_agents}),
            session_count,
            approval_count,
            unreadable,
            files=files.count,
            audit_entries=audit_entries,
            audit_intact=audit_intact,
        )
        zip_.add_text("README.txt", _readme(counts, files, scope))
    finally:
        zip_.close()
    write_log(
        logger,
        AgentLog.DATA_EXPORTED,
        {"Agents": counts.agents, "Sessions": counts.sessions, "Approvals": counts.approvals, "Unreadable": counts.unreadable},
    )
    return counts


def _readme(counts: ExportCounts, files: _PersonsFiles, scope: ExportScope | None) -> str:
    lines: list[str] = ["Your Fadenstack data on this device"]
    lines.append(f"Exported {datetime.now(UTC):%Y-%m-%d %H:%M:%S} UTC.")
    if scope is None:
        lines.append("Scope: all of your Fadenstack data on this device, every app's.")
    elif scope.plan.shared_goes:
        lines.append(f"Scope: the data of {scope.app}, the only Fadenstack app that uses your data on this device: all of it.")
    else:
        lines.append(f'Scope: the data of {scope.app} only: its chats, its "Allow always" and its settings.')
    lines.append("")
    lines.append("Included")
    lines.append(
        f"- sessions/<agent>/<session>.json: {counts.sessions} chat session(s) of {counts.agents} agent(s), "
        "as this device stores them"
    )
    lines.append("  (every entry of the transcript, decrypted).")
    lines.append(f"- approvals/<agent>.json: {counts.approvals} tool(s) you allowed always on this device.")
    if counts.audit_entries is not None:
        lines.extend(_readme_audit(counts.audit_entries, counts.audit_intact))
    lines.extend(_readme_kinds(files))
    lines.append("")
    if counts.unreadable > 0:
        lines.append(
            f"{counts.unreadable} session file(s) could not be read (damaged, or stored for another user) and are not included."
        )
        lines.append("")
    lines.append("Not included")
    lines.append("- Sign-in tokens and other secrets: they give access to your account and are never exported.")
    lines.append(
        "- Earlier data that was set aside unopened, and data for another address of your server, if this device has any. "
        "It may belong"
    )
    lines.append('  to another sign-in, so it is not exported. "Remove my data" can remove it.')
    lines.extend(_readme_stayed(scope))
    if files.key_left:
        lines.append("- The key this device signs your provenance records with: a secret, kept on the device.")
    if files.app_folders:
        names = ", ".join(f + "/" for f in sorted(files.app_folders.values(), key=str.lower))
        lines.append(f"- Folders an app keeps for itself in your folder and marks as not to be exported ({names}),")
        lines.append(
            "  such as a browser profile with your site sign-ins and cookies, which could give access to your accounts. "
            '"Remove my data"'
        )
        lines.append("  removes them.")
    if files.left:
        lines.append("- Kept on this device and not exported (not known to this version, or not readable just now):")
        lines.extend("  " + left for left in files.left)
    lines.append("- Anything the server keeps (accounts, requests it served, audit and usage records): ask the operator of your")
    lines.append("  Fadenstack server for it.")
    return "".join(line + os.linesep for line in lines)


def _readme_audit(entries: int, intact: bool) -> list[str]:
    return [
        "- audit/tool-calls.csv: the record of tool calls this device keeps for you, "
        f"{entries} entr{'y' if entries == 1 else 'ies'}: what was run,",
        "  who or what let it run or stopped it, and what became of it. No prompt, answer, argument or result text is in it: "
        "only",
        "  a hash of each call's arguments. The first two lines say whether the record is "
        + ("intact (it is)." if intact else "intact (it is NOT: it is damaged)."),
    ]


def _readme_kinds(files: _PersonsFiles) -> list[str]:
    lines: list[str] = []
    for kind in sorted(files.kinds):
        if kind == "preferences":
            lines.append(
                "- preferences/: your settings on this device, such as how long each agent may think and the skills you "
                "turned off."
            )
        elif kind == "language":
            lines.append("- language: the language you picked for your own AI.")
        elif kind == "skills":
            lines.append("- skills/: the skills you wrote or added, as their files.")
        elif kind == "mcp":
            lines.append(
                os.linesep.join(
                    [
                        f"- mcp/servers.json: your {files.servers} MCP server(s): the label, the program or address, "
                        "the settings, and the names of their",
                        "  environment variables and headers. Argument values, environment values, header values, and a user, "
                        "password, query or",
                        "  fragment in an address are left out: they can hold passwords or tokens. mcp/audit.jsonl: when you "
                        "switched plain http",
                        "  on or off for a server.",
                    ]
                )
            )
        elif kind == "provenance":
            lines.append(
                "- provenance/: the records of where your own AI's text went, as this device keeps them, and their log; "
                "policies.json: the last marking rule each server gave, by server address and agent."
            )
        elif kind == person_folders.OWNER_RECORD_NAME:
            lines.append(
                os.linesep.join(
                    (
                        "- owner.sha256: the SHA-256 of the id whose folder this is: s.<server key>.<your user id> for a server's"
                        " folder, your",
                        "  user id for an earlier folder kept in place, the word standalone for your own AI. The SDK checks it so"
                        " that no other",
                        "  id opens your folder.",
                    )
                )
            )
        elif kind == person_folders.NOTICE_PARTS[0]:
            lines.append(
                os.linesep.join(
                    [
                        "- notices/: earlier-data-set-aside says that earlier data was set aside unopened; "
                        "earlier-data-other-address says that data",
                        "  for another address of your server is on this device. notices/told/<app>/<notice>: that app "
                        "showed you that notice, or you",
                        "  selected OK on it there. Each file's time in this ZIP is when it was written.",
                    ]
                )
            )
        else:
            lines.append(f"- {kind}/")
    for exported in sorted(files.exported_app_folders.values(), key=str.lower):
        lines.append(
            f"- {exported}/: what an app keeps for you in your folder (your own settings or lists), as the app keeps it."
        )
    return lines


def _readme_stayed(scope: ExportScope | None) -> list[str]:
    if scope is None or scope.plan.shared_goes:
        return []
    if not scope.plan.other_apps:
        # A server that names no user: the data is the device's, shared by every agent on it.
        return [
            "- The other agents' chats and the settings this device shares between Fadenstack apps. Export all of your",
            "  Fadenstack data to get them.",
        ]
    lines = [
        f"- What other Fadenstack apps on this device use ({', '.join(a.name for a in scope.plan.other_apps)}): your skills,",
        "  your MCP servers, your provenance records, your record of tool calls and your other settings. "
        "Export all of your Fadenstack data to get them.",
    ]
    if scope.plan.kept_agents:
        lines.append(f"- The chats of {', '.join(scope.plan.kept_agents)}, which another app uses too.")
    return lines


# ---- the removal ---------------------------------------------------------------------------------------------------------------


def delete_sdk_data(
    scope: DataScope,
    *,
    user_id: str | None,
    app_name: str,
    slug: str,
    person_folders: Sequence[str] = (),
    host_session_store_left: bool = False,
    host_approval_store_left: bool = False,
    logger: FadenstackLogger | None = None,
) -> tuple[DataDeletion, MyDataPlan | None]:
    """The SDK's own data on this device (`DeleteSdkData` and `DeleteThisAppsData`), before the other identities, the log files
    and
    the host's own data. `user_id` is the signed-in person's user id (None for a server that names no user: the shared folders of
    an older SDK).

    `THIS_APP`: this app's agents' sessions, "Allow always" and thinking levels, and its record; an agent another app also uses
    stays; the shared data (skills, the MCP list, keys, provenance records, the person's other preferences) and the folder go only
    when no other app uses the person's data. From a server that names no user: this agent's data only. `ALL_APPS`: the person's
    whole folder (the apps' own folders in it first, each on its own), or the shared `sessions`, `approvals`, `preferences` and
    `audit` folders of an older SDK. Returns the result and, for `THIS_APP`, the plan the removal followed (the agent forgets its
    thinking level when `plan.own_agents` holds its slug, and the chat retention when `plan.shared_goes`). Raises `OSError` after
    logging the kind of failure. Never signs out."""
    try:
        left = 0
        plan: MyDataPlan | None = None
        if scope is DataScope.THIS_APP:
            if user_id is None:
                chat_removals.removing(paths.data_root(), [slug])
                safe = paths.safe_name(slug)
                sessions = os.path.join(paths.data_root(), "sessions", safe)
                approvals = os.path.join(paths.data_root(), "approvals", safe + ".json")
                removed = (1 if os.path.isdir(sessions) and paths.delete_under_data(sessions) else 0) + (
                    1 if os.path.isfile(approvals) else 0
                )
                if os.path.isfile(approvals):
                    os.remove(approvals)
                plan = MyDataPlan.no_user(slug)
                removed += forget_reasoning(os.path.join(paths.data_root(), "preferences", "reasoning.json"), plan.own_agents)
            else:
                folder = paths.user_folder(user_id)
                plan = plan_removal(folder, app_name, slug, person_folders)
                removed, left = remove_app_data(folder, app_name, plan)
        elif user_id is None:
            chat_removals.removing(paths.data_root(), None)
            shared = [os.path.join(paths.data_root(), name) for name in ("sessions", "approvals", "preferences", "audit")]
            removed = sum(1 for path in shared if paths.delete_under_data(path))
        else:
            # The apps' own folders go on their own first, so one still in use leaves only itself (0.3.1-rc.4).
            folder = paths.user_folder(user_id)
            removed, left = person_folders_of.remove_whole(folder, all_app_folders(folder, person_folders))
        write_log(logger, AgentLog.DATA_DELETED, {"Folders": removed})
        deletion = DataDeletion(
            removed,
            host_session_store_left,
            host_approval_store_left,
            scope=scope,
            other_apps=tuple(a.name for a in plan.other_apps) if plan is not None else (),
            agents_kept=tuple(plan.kept_agents) if plan is not None else (),
            person_folders_left=left,
        )
        if deletion.host_stores_left:
            write_log(
                logger,
                AgentLog.DATA_LEFT_IN_HOST_STORES,
                {"Sessions": host_session_store_left, "Approvals": host_approval_store_left},
            )
        return deletion, plan
    except OSError as error:
        write_log(logger, AgentLog.DATA_DELETION_FAILED, {"ErrorType": failure_kind(error)})
        raise


async def delete_my_data(
    scope: DataScope = DataScope.THIS_APP,
    also_for: Collection[MyDataIdentity] = (),
    *,
    user_id: str | None,
    app_name: str,
    slug: str,
    sign_in_server: str | None = None,
    person_folders: Sequence[str] = (),
    host_session_store_left: bool = False,
    host_approval_store_left: bool = False,
    before_removal: Callable[[HostDataRemoval], Awaitable[None]] | None = None,
    host_removal: HostDataRemover | None = None,
    host_data: HostDataScopeRemover | None = None,
    logger: FadenstackLogger | None = None,
    on_plan: Callable[[MyDataPlan | None], None] | None = None,
) -> DataDeletion:
    """Deletes the person's data in `scope` (an erasure request, GDPR Art. 17; owner, 16 Nov), and the same scope's data of the
    other identities the person ticked (`also_for`, from `my_data_identities.list_identities`; owner, 20 Nov 2026). Each must be
    one a fresh listing still holds, or nothing is removed (`ValueError`, or `TypeError` for something that is no identity). The
    order is .NET's: the identities are checked against the disk, the app's `before_removal` runs (it stops what holds its own
    folders open; when it raises, nothing is removed), the SDK's own data goes (`delete_sdk_data`), then the other identities',
    each on its own, so one that cannot go is in `other_identities_left` and the rest still go, then the log files (this app's
    own, or with `ALL_APPS` every file in the user's log folder; a file that stays is counted and
    logged), then the host's own data (`host_removal`, else `host_data`), counted with the SDK's. `user_id` is the signed-in
    person's user id (None for a server that names no user); `sign_in_server` the address the agent's sign-in is kept under.
    The stores the host passed stay the host's: say so with `host_session_store_left` and `host_approval_store_left`. It does not
    sign out. `on_plan`, when given, is called with the plan `delete_sdk_data` followed (None for `ALL_APPS`) right after the
    SDK's
    own data went, before the other identities, the log files and the host's data: the agent forgets the thinking level and the
    chat retention it holds by it, as .NET's `DeleteSdkData` does. .NET: `FadenstackAgent.DeleteMyDataAsync`."""
    # Checked against the disk before anything goes: only folders a fresh listing holds, never the identity in use.
    others = confirm_identities(also_for, current_folder_name(user_id), scope, app_name, slug, current_server=sign_in_server)
    # The app stops what holds its own folders open (the desktop's browser) before anything goes; when it raises, nothing does.
    if before_removal is not None:
        await before_removal(HostDataRemoval(scope, tuple(others)))
    deletion, plan = await asyncio.to_thread(
        delete_sdk_data,
        scope,
        user_id=user_id,
        app_name=app_name,
        slug=slug,
        person_folders=person_folders,
        host_session_store_left=host_session_store_left,
        host_approval_store_left=host_approval_store_left,
        logger=logger,
    )
    if on_plan is not None:
        on_plan(plan)
    if others:
        removed = folders_left = 0
        not_removed: list[MyDataIdentity] = []
        for other in others:
            # Each on its own, off the event loop: one whose folder is in use stays and is reported, the others still go. A
            # running answer of that identity finishes its line first, so the removal takes it too (`chat_removals`).
            try:
                went, stayed = await asyncio.to_thread(remove_identity, other, scope, app_name, slug, list(person_folders))
            except OSError as error:
                write_log(logger, AgentLog.DATA_DELETION_FAILED, {"ErrorType": failure_kind(error)})
                not_removed.append(other)
                continue
            removed += went
            folders_left += stayed
        write_log(logger, AgentLog.DATA_DELETED, {"Folders": removed})
        deletion = replace(
            deletion,
            folders_removed=deletion.folders_removed + removed,
            other_identities_removed=len(others) - len(not_removed),
            other_identities_left=tuple(not_removed),
            person_folders_left=deletion.person_folders_left + folders_left,
        )
    # The app's own log files go with the person's data (the desktop's, Office's, every host's that logs with the SDK); with
    # ALL_APPS every other file in the user's log folder too. Never raises: a file that stays is counted and logged.
    if deletion.person_folders_left > 0:
        write_log(logger, AgentLog.PERSON_FOLDERS_LEFT, {"Folders": deletion.person_folders_left})
    logs = FileLog.remove_every_log_file() if scope is DataScope.ALL_APPS else FileLog.remove_files_of_registered_logs()
    deletion = replace(deletion, log_files_removed=logs.removed, log_files_left=logs.left)
    # The report goes to the app's other loggers, not into the files just removed: there it would start one again at once.
    with FileLog.not_into_files():
        write_log(logger, AgentLog.LOG_FILES_REMOVED, {"Files": logs.removed})
        if logs.left > 0:
            write_log(logger, AgentLog.LOG_FILES_LEFT, {"Files": logs.left})
    # The host's own data goes after the SDK's, whichever the scope, so a host's removal that fails never keeps the SDK's data; it
    # is counted with the SDK's own.
    told = await delete_host_data(scope, others, host_removal=host_removal, host_data=host_data)
    return replace(deletion, folders_removed=deletion.folders_removed + told)
