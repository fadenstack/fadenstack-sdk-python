"""The person's local MCP servers in the running app: the store of the signed-in person and the module of the agent that runs now,
as a Tools page reads and changes them. .NET: `McpHost`, `McpServerRow`, `McpServerMarks`, `McpRootsSource` and `McpRoots`
(`Fadenstack.Mcp`). TypeScript has none (its `McpToolsCatalog` is the page's side).

PARITY: .NET's host keeps a second list in step with the store (`SyncAsync`, a file watcher) because its module is given servers
one by one. This module reads the store at the start of every turn and follows it on its own (`McpModule.on_changed`), so the host
here has no pairing and no watcher: it validates a change as .NET does, saves it, and reads the status the module has. What a
host adds is the part around it: the rows, the checks of an entry (`validate`), the confirmation of a changed program (the audit
line), the test, `reload` of a file another app wrote, and the folders. Not here:

- the marks of a governed host (`marks`): the module takes the administrator's marks as `trusted_servers`, and a person's own
  marks are the record's (`MarksArePersons` is always true);
- roots: the folders are kept (`current_roots`) and a change tells the host's listeners, but a program is not told them, because
  the client of this module declares no capabilities (no `roots/list`; see `McpModule`).
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from urllib.parse import quote

from fadenstack.mcp.errors import McpStoreError
from fadenstack.mcp.module import McpModule, McpServerState, McpServerStatus, McpTestResult
from fadenstack.mcp.program_pin import path_of, resolve
from fadenstack.mcp.servers import McpServerRecord
from fadenstack.mcp.start import McpStdioLaunch, open_stdio
from fadenstack.mcp.store import McpAuditEntry, McpServerStore
from fadenstack.mcp.validator import McpProblem, McpValidation, validate

if TYPE_CHECKING:
    from fadenstack.mcp.plain_http import PolicyContext

__all__ = [
    "McpHost",
    "McpRoot",
    "McpRootsSource",
    "McpServerMarks",
    "McpServerRow",
    "roots_from",
]


@dataclass(frozen=True, slots=True, kw_only=True)
class McpServerRow:
    """A server of the person with where it stands now: the entry as kept, and the live module's status (none while it does not
    run). .NET: `McpServerRow`."""

    entry: McpServerRecord
    status: McpServerStatus | None = None

    @property
    def label(self) -> str:
        return self.entry.label

    @property
    def state(self) -> McpServerState:
        """The state to show: the module's, else Off or Starting by the switch."""
        if self.status is not None:
            return self.status.state
        return McpServerState.STARTING if self.entry.enabled else McpServerState.OFF


@dataclass(frozen=True, slots=True, kw_only=True)
class McpServerMarks:
    """Whose word counts for a server's tools: the trust mark and the raises of single tools, by the server's own tool name. In
    standalone mode they are the person's (the entry's). .NET: `McpServerMarks`."""

    trusted: bool
    tool_classes: dict[str, str] = field(default_factory=dict[str, str])


@dataclass(frozen=True, slots=True, kw_only=True)
class McpRoot:
    """A folder as a root a server is told: a `file://` address and a name. .NET: the MCP SDK's `McpRoot`."""

    uri: str
    name: str | None = None


class McpRootsSource:
    """The seam between the host and where its folders come from (the desktop's readable folders, an Office add-in's workspace):
    the folders now, and a "changed" event the source raises when they differ. .NET: `McpRootsSource`."""

    def __init__(self, folders: Callable[[], Sequence[str]]) -> None:
        self.folders: Callable[[], Sequence[str]] = folders
        self._listeners: list[Callable[[], None]] = []

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Calls `listener` when the folders changed; returns the unsubscribe. .NET: `Changed`."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        return unsubscribe

    def raise_changed(self) -> None:
        """The owner of the folders says they changed. .NET: `RaiseChanged`."""
        for listener in list(self._listeners):
            listener()


def roots_from(folders: Sequence[str]) -> list[McpRoot]:
    """The readable folders as the roots servers are told (`file://` addresses). A path that is no folder name is no root. .NET:
    `McpRoots.From`."""
    roots: list[McpRoot] = []
    for folder in folders:
        try:
            full = os.path.abspath(folder)
            name = os.path.basename(full.rstrip("/\\"))
            drive_rooted = full.replace("\\", "/")
            uri = "file://" + ("" if drive_rooted.startswith("/") else "/") + quote(drive_rooted, safe="/:")
        except (ValueError, OSError):
            continue
        roots.append(McpRoot(uri=uri, name=name if name != "" else None))
    return roots


class McpHost:
    """The person's local MCP servers in the running app (see the module docstring). `module`: the module of the agent that
    runs; its store is the person's list. .NET: `McpHost`."""

    def __init__(self, module: McpModule, *, roots: McpRootsSource | None = None) -> None:
        self._module = module
        self._roots = roots
        self._listeners: list[Callable[[], None]] = []
        self._unsubscribe: list[Callable[[], None]] = [module.on_status_changed(self._tell), module.on_changed(self._tell)]
        if roots is not None:
            self._unsubscribe.append(roots.on_changed(self.notify_roots_changed))

    @property
    def module(self) -> McpModule:
        """The module of the agent that runs now."""
        return self._module

    @property
    def store(self) -> McpServerStore | None:
        """The person's list, or None when the app keeps none."""
        return self._module.store

    @property
    def marks_are_persons(self) -> bool:
        """The person's own marks count (always: see the module docstring). .NET: `MarksArePersons`."""
        return True

    @staticmethod
    def marks_of(entry: McpServerRecord) -> McpServerMarks:
        """The marks that count for `entry` now. .NET: `MarksOf`."""
        return McpServerMarks(trusted=entry.trusted, tool_classes={k: str(v) for k, v in entry.tool_classes.items()})

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Calls `listener` when the servers changed, or one's status did. .NET: `Changed`."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        return unsubscribe

    def _tell(self) -> None:
        for listener in list(self._listeners):
            with contextlib.suppress(Exception):  # a page that fails never fails the module
                listener()

    async def rows(self) -> list[McpServerRow]:
        """Every server of the person, with its status as of the last turn. .NET: `Rows`."""
        store = self.store
        if store is None:
            return []
        return [McpServerRow(entry=e, status=self._module.status_of(e.label)) for e in await store.list()]

    async def reload(self) -> bool:
        """Reads the list again (another app may have changed the file). True when it differs now. .NET: `ReloadAsync`."""
        store = self.store
        reload = getattr(store, "reload", None)
        if reload is None:
            return False
        return bool(await reload())

    async def add(self, entry: McpServerRecord) -> McpValidation:
        """Adds a server to the store (it starts at the next turn when it is on). The problem when the entry is not valid; a
        label the list has is `LABEL_TAKEN`. .NET: `AddAsync`."""
        store = self._need()
        check = validate(entry, [e.label for e in await store.list()])
        if check.is_valid:
            await store.save(entry)
        return check

    async def update(self, label: str, entry: McpServerRecord) -> McpValidation:
        """Replaces the server `label` (a rename too). The program is pinned again when its command, first argument or working
        folder changed (the store does it). .NET: `UpdateAsync`."""
        store = self._need()
        if await store.get(label) is None:
            return McpValidation(McpProblem.LABEL_MISSING, "label")
        check = validate(entry, [e.label for e in await store.list() if e.label != label])
        if check.is_valid:
            await store.save(entry, label if label != entry.label else None)
        return check

    async def remove(self, label: str) -> None:
        """Removes a server. .NET: `RemoveAsync`."""
        await self._need().remove(label)

    async def set_enabled(self, label: str, enabled: bool) -> None:
        """The switch: it holds from the next message. .NET: `SetEnabledAsync`."""
        found = await self._need().get(label)
        if found is not None:
            await self._module.set_enabled(label, enabled)

    async def confirm_new_program(self, label: str) -> McpValidation:
        """ "Use the new program" (see `McpModule.confirm_new_program`). .NET: `ConfirmNewProgramAsync`."""
        return await self._module.confirm_new_program(label)

    async def audit_log(self) -> list[McpAuditEntry]:
        """The device's audit log of the list's switches and programs. .NET: `AuditLog`."""
        return await self._need().audit()

    async def set_trusted(self, label: str, trusted: bool) -> None:
        """Marks a server trusted or not, as the person: its read-only hints count from the next turn. .NET: `SetTrusted`."""
        if await self._need().get(label) is not None:
            await self._module.set_trusted(label, trusted)

    async def test(self, entry: McpServerRecord, context: PolicyContext | None) -> McpTestResult:
        """Starts the server for a moment, lists its tools and stops it (the Tools page's Test). Only where the agent's policy
        allows local servers (`context` None: nothing is started). .NET: `TestAsync`."""
        return await self._module.test_server(entry, context)

    @staticmethod
    def launch_of(entry: McpServerRecord) -> McpStdioLaunch:
        """What starts for a program entry: the command resolved once to an absolute file, the arguments as a list, never a shell
        string. Raises `FileNotFoundError` for a command that names no file, `McpStartRefusedError` for a batch file with a
        character `cmd.exe` would read as a command. .NET: `ToServer` (the stdio side)."""
        program = resolve(entry.command or "", entry.working_folder, path_of(entry.environment))
        return open_stdio(entry.label, program, entry.arguments, entry.environment, entry.working_folder)

    def current_roots(self) -> list[McpRoot]:
        """The host's folders as the servers' roots. .NET: `CurrentRoots`."""
        return roots_from(list(self._roots.folders()) if self._roots is not None else [])

    def notify_roots_changed(self) -> None:
        """The readable folders changed: the host's listeners are told (a program is not: see the module docstring). .NET:
        `NotifyRootsChanged`."""
        self._tell()

    def dispose(self) -> None:
        """Lets go of the module and the folders; the module is the app's to dispose. .NET: `Dispose`."""
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe.clear()
        self._listeners.clear()

    def _need(self) -> McpServerStore:
        if self.store is None:
            raise McpStoreError("This app keeps no list of the person's MCP servers.")
        return self.store
