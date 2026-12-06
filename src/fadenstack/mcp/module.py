"""Local MCP servers as tools of a Fadenstack agent, over HTTP and as programs on this computer. TypeScript: `@fadenstack/mcp`
`module.ts` (HTTP only). .NET: `LocalMcpModule` (`Fadenstack.Mcp`).

A server is attached at the start of a turn if its policy allows; the person's list (`add`, `set_enabled`, `import_config`)
reaches the agent at the start of its next turn.

The tools are not offered by default. While a server is attached the model gets one tool, `find_tool`, whose description lists
the servers; a search switches the best matches on for the rest of that conversation (`OnRequestTools`' scope). A tool arrives
unclassified, so it asks; the class comes from the hint rule (`tool_class_for`), the person's raise and the agent's contract.
Results are fenced as untrusted data. A tool under a name the SDK keeps for itself is left out, and the first server's tool wins a
name; both are logged by label.

Python adaptations:

- `McpOptions` is the keyword-only parameters of `McpModule` and `mcp_module`: `fetch` is `transport` (an
  `httpx2.AsyncBaseTransport`; the SDK builds its own `httpx2.AsyncClient`), `connectTimeoutMs` and `callTimeoutS` are
  `connect_timeout` and `call_timeout` (`timedelta`), and the IndexedDB options are gone: the default store is the .NET SDK's
  file (`open_mcp_server_store`), with `protector` sealing it. `resolve` is new: the name resolver of the plain-http check,
  because this SDK resolves names as .NET does (a test gives its own).
- A server's tools are found through the agent's `ToolSource`, as in TypeScript; there is no `signal`.

Programs (a server entry with a `command`; .NET `LocalMcpModule.ConnectAsync`, `CheckProgram`, `PinUnpinned`, `RestartAsync`):
the command is resolved once (`program_pin.resolve`); the policy judges that file (`LocalMcpPolicy.decide(..., program=...)`);
the program is hashed and compared with its pin before every start, and a different, changed or missing file is never started
(`McpServerState.PROGRAM_CHANGED`, "The program of {label} changed since you added it."; the person's word is
`confirm_new_program`); a program with no pin is pinned at its first successful start; a start refused for a character
`cmd.exe` would run (`McpStartRefusedError`) is `NOT_ALLOWED` with `start_refusal`.

PARITY: .NET watches a program's connection and starts a crashed server again at once (`MaxReconnects` 3 times, a second
apart, the count starting from zero again after 5 minutes up). This module has no watcher between turns: it finds a program that
stopped answering at the start of the next turn (its tool list is asked for every turn) and then starts it again, with the same
count, delay (`reconnect_delay`), limit and texts. `.NET`'s `Starting` state is held for the moment of an attach only.
PARITY: roots (the host's folders) and form elicitation are not offered to a program: the client here declares no capability.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import math
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, ClassVar, Final, Literal, cast

import httpx2
from pydantic import ValidationError

from fadenstack.agents.backend import AgentConnection
from fadenstack.agents.tool_search import OnRequestTools
from fadenstack.agents.tools import FIND_TOOL_NAME, RESERVED_TOOL_NAMES, AgentTool, ToolCallContext
from fadenstack.agents.user_data import STANDALONE_PRINCIPAL, StorePrincipal
from fadenstack.client import ToolClass
from fadenstack.client.chat.types import JsonSchema
from fadenstack.client.endpoints.host_scope import AddressResolver
from fadenstack.client.logging import FadenstackLogger, write_log
from fadenstack.client.manifest import ManifestMcpProgram
from fadenstack.client.models import LocalMcpAttachedEvent, LocalMcpPlainHttpEvent, PlainHttpState, ToolContractEntry
from fadenstack.client.tools.tool_modes import effective_tool_class, parse_tool_class
from fadenstack.mcp.connection import ListedTool, McpConnection
from fadenstack.mcp.errors import (
    McpConfigError,
    McpConfigProblem,
    McpConnectError,
    McpConnectFailure,
    McpFailure,
    McpPolicyError,
    McpStoreError,
    mcp_failure_of,
)
from fadenstack.mcp.hints import McpToolHints, tool_class_for
from fadenstack.mcp.import_config import (
    McpImportResult,
    McpImportSkipKind,
    McpImportSkipped,
    SharedListLabels,
    parse_mcp_config,
)
from fadenstack.mcp.log import McpLog
from fadenstack.mcp.plain_http import (
    PLAIN_HTTP_EVENT_FEATURE,
    McpPlainHttpRefusal,
    McpPlainHttpRefusedError,
    PolicyContext,
    check_mcp_plain_http,
    mcp_origin,
    plain_http_permitted,
)
from fadenstack.mcp.policy import CORE_LOCAL_MCP_POLICY, LocalMcpPolicy
from fadenstack.mcp.program_pin import (
    McpProgramChange,
    McpProgramPin,
    compare,
    observe_resolved,
    path_of,
    resolve,
)
from fadenstack.mcp.servers import (
    DEFAULT_CALL_TIMEOUT,
    LABEL_MAX,
    McpAppServer,
    McpServerRecord,
    RaisedClass,
    call_timeout_of,
    check_server,
    record_of,
)
from fadenstack.mcp.start import McpStartRefusal, McpStartRefusedError, open_stdio
from fadenstack.mcp.store import McpAuditEntry, McpServerStore, StoredMcpServer, open_mcp_server_store, shared_file_labels
from fadenstack.mcp.text import one_line
from fadenstack.mcp.validator import OK, McpProblem, McpValidation, validate, validate_program

if TYPE_CHECKING:
    from fadenstack.agents.builder import AgentBuilder
    from fadenstack.agents.stages import AgentContext
    from fadenstack.client import AgentProfile
    from fadenstack.secrets import SecretProtector

__all__ = [
    "MAX_RECONNECTS",
    "MCP_MODULE",
    "McpImportOutcome",
    "McpModule",
    "McpProgramEvent",
    "McpServerSource",
    "McpServerState",
    "McpServerStatus",
    "McpTestOutcome",
    "McpTestResult",
    "McpToolInfo",
    "mcp_module",
]

MCP_MODULE: Final = "mcp.local"
"""The module's name, as an agent profile's `required_client_modules` would name it; the .NET module's."""

MAX_RECONNECTS: Final = 3
"""How often a crashed program is started again. .NET: `LocalMcpModule.MaxReconnects`."""
STABLE_FOR: Final = timedelta(minutes=5)
"""A server that stayed up this long starts counting its crashes from zero again."""
CLIENT_VERSION: Final = "0.3.0"
"""The version this client tells servers it is (`clientInfo`)."""
DEFAULT_CONNECT_TIMEOUT: Final = timedelta(seconds=30)
_NAME: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")
_NOT_NAME: Final = re.compile(r"[^A-Za-z0-9_-]")


class McpServerState(StrEnum):
    """Where a server is, for a host's Tools view. .NET: `McpServerState` (`Starting` is the moment of an attach). TypeScript:
    the const object `McpServerState` (`Off` is `OFF`...; same values)."""

    OFF = "off"
    """Switched off by the person (or imported and not switched on yet). Nothing is sent."""
    RUNNING = "running"
    """Connected; its tools are known."""
    FAILED = "failed"
    """Could not be attached; `detail` says why."""
    NOT_ALLOWED = "notAllowed"
    """The policy does not allow it (or the start rule refused the program: `start_refusal`); `detail` is the reason. Never
    contacted, never started."""
    STARTING = "starting"
    """The program is being started (or started again after it stopped). Programs only. .NET: `Starting`."""
    PROGRAM_CHANGED = "programChanged"
    """The program is not the one the person added: it was not started; `program_change` says what differs. Programs only.
    .NET: `ProgramChanged`."""


class McpServerSource(StrEnum):
    """Whose a server is. TypeScript: the string union `"app" | "person"` (same values)."""

    APP = "app"
    """A server the app brought."""
    PERSON = "person"
    """One in the person's list."""


class McpTestOutcome(StrEnum):
    """What a test of a server found. TypeScript: the string union of `McpTestResult.outcome` (same values)."""

    NOT_ALLOWED = "notAllowed"
    """The policy does not allow it and nothing was sent."""
    STARTED = "started"
    """It answered and listed its tools."""
    FAILED = "failed"
    """It did not."""


@dataclass(frozen=True, slots=True, kw_only=True)
class McpToolInfo:
    """A tool a server brought, for a host's Tools view. The description is cleaned of hidden characters and capped. .NET:
    `McpToolInfo`."""

    name: str
    """The name the model calls it by."""
    server_name: str
    """The name the server knows it by. TypeScript: `serverName`."""
    description: str
    hints: McpToolHints
    """What the server says about it: shown, and counted only as the hint rule allows (`tool_class_for`)."""
    tool_class: ToolClass
    """The class it runs under now: `unknown` asks, `destructive` always asks. TypeScript: `toolClass`."""
    raised_to: RaisedClass | None = None
    """What the person raised it to (standalone), if anything. TypeScript: `raisedTo`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class McpServerStatus:
    """A server as a host shows it. .NET: `McpServerStatus`."""

    label: str
    state: McpServerState
    source: McpServerSource
    trusted: bool
    """Whether the server's hints count (the person's or the administrator's word)."""
    plain_http_in_lan: bool
    """The person's switch "Allow plain http on the local network". TypeScript: `plainHttpInLan`."""
    tools: list[McpToolInfo] = field(default_factory=list[McpToolInfo])
    detail: str | None = None
    """The last error (`failed`) or the policy's reason (`not_allowed`). Never an address or a header."""
    failure: McpFailure | None = None
    """What kind of failure it was, with `failed`: a panel says it in its own language; `detail` keeps the English. .NET:
    `Failure`."""
    instructions: str | None = None
    """The first line of the server's instructions: at most 80 characters, hidden characters removed."""
    protocol_version: str | None = None
    """The MCP revision the connection runs on (`2026-07-28`, or `2025-11-25` and older); None before it is attached.
    TypeScript: `protocolVersion`."""
    plain_http: McpPlainHttpRefusal | None = None
    """Why plain http to it was refused, with `not_allowed` (the app shows its own words, such as "Plain http is not allowed
    here"). TypeScript: `plainHttp`."""
    start_refusal: McpStartRefusal | None = None
    """Why the program was not started, with `not_allowed`: nothing ran. .NET: `StartRefusal`."""
    program_change: McpProgramChange | None = None
    """What differs about the program, with `program_changed`. .NET: `ProgramChange`."""
    reconnects: int = 0
    """How often the program was started again after it stopped. .NET: `Reconnects`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class McpTestResult:
    """What a test of a server found (`McpModule.test_server`). .NET: `McpTestResult`."""

    outcome: McpTestOutcome
    tools: list[str]
    """The names the server knows its tools by."""
    error: str | None = None
    """A short cleaned line with `failed`; never an address or a header."""
    plain_http: McpPlainHttpRefusal | None = None
    """Why plain http to it was refused (nothing was sent). TypeScript: `plainHttp`."""
    start_refusal: McpStartRefusal | None = None
    """Why the program was not started (nothing ran), when the start rule refused it; the outcome is then `not_allowed`. .NET:
    `StartRefusal`."""
    program_change: McpProgramChange | None = None
    """What differs about the program, when it is not the one that was pinned (it was not started).

    PARITY: .NET's test does not check the pin and would start the changed program; this one does not."""


@dataclass(frozen=True, slots=True, kw_only=True)
class McpProgramEvent:
    """A program was checked and something is to be recorded: it changed (it did not start), or it had no pin and was pinned at
    its first successful start. .NET: `McpProgramEventArgs`."""

    label: str
    change: McpProgramChange
    pinned: McpProgramPin | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class McpImportOutcome(McpImportResult):
    """What `McpModule.import_config` did with a pasted configuration."""

    added: list[str] = field(default_factory=list[str])
    """The labels kept in the person's list (all off, not reviewed)."""
    existing: list[str] = field(default_factory=list[str])
    """The labels left out because the list has a server of that name."""


class _ContextView:
    """What the tool search reads of a context: the profile only (TypeScript passes a partial object)."""

    def __init__(self, profile: AgentProfile) -> None:
        self.profile = profile


@dataclass(slots=True)
class _Entry:
    record: StoredMcpServer
    source: McpServerSource
    status: McpServerStatus
    connection: McpConnection | None = None
    key: tuple[object, ...] | None = field(default=None, repr=False)
    """What the connection was made from, to see whether it is still the right one. It holds the header values, so it is not in
    the entry's `repr`."""
    listed: list[ListedTool] | None = None
    reconnects: int = 0
    """How often the program was started again; kept across turns."""
    last_change: McpProgramChange | None = None
    """The change of a program that was told (logged, audited) already: the same change is not told again every turn."""
    connected_at: float | None = None
    """When the connection was made (`time.monotonic`), for the 5 minutes after which the count starts again."""


class McpModule:
    """Local MCP servers as tools of a Fadenstack agent, over HTTP and as programs this computer starts (see the module
    docstring). A `FadenstackModule` and a `ChangingToolSource`; the SDK's own source: it brings `find_tool`. A server's tool
    under a reserved name is left out by this module. TypeScript: `McpModule`."""

    fadenstack_core_tool_source: ClassVar[bool] = True
    """The SDK's own source: it brings `find_tool` (`CORE_TOOL_SOURCE`)."""

    name: str = MCP_MODULE

    def __init__(
        self,
        *,
        servers: Sequence[McpAppServer] = (),
        store: McpServerStore | Literal[False] | None = None,
        protector: SecretProtector | None = None,
        policy: LocalMcpPolicy | None = None,
        trusted_servers: Sequence[str] = (),
        prefix_tool_names: bool = False,
        connect_timeout: timedelta = DEFAULT_CONNECT_TIMEOUT,
        call_timeout: timedelta = DEFAULT_CALL_TIMEOUT,
        transport: httpx2.AsyncBaseTransport | None = None,
        resolve: AddressResolver | None = None,
        logger: FadenstackLogger | None = None,
    ) -> None:
        """`servers`: servers the app brings itself: always listed, on, never stored. `store`: the person's own servers: a store
        (`MemoryMcpServerStore`, `FileMcpServerStore`), False for none; by default the .NET SDK's file per user
        (`open_mcp_server_store`). `protector`: what seals the default store's file (default: the SDK's). `policy`: decides from
        the agent's profile and the machine policy whether a server is on; the core rule (`CORE_LOCAL_MCP_POLICY`) by default.
        `trusted_servers`: governed mode: the labels of the servers the administrator marked trusted, whose `readOnlyHint`
        counts; the person's own mark means nothing there; standalone: ignored (the person's mark is in each server's record).
        `prefix_tool_names`: tool names as `label_tool`, for servers whose tool names clash. `connect_timeout`: how long a server
        gets to answer the first request (default 30 s). `call_timeout`: the longest a call may take when the server's record does
        not say (default 120 s, at most 600). `transport`: the HTTP transport the connection uses (TypeScript's `fetch`): a
        host's own, a test's. `resolve`: the name resolver of the plain-http check. `logger`: where the module logs (labels and
        counts, never an address, a header or a result)."""
        self._servers = tuple(servers)
        self._policy: LocalMcpPolicy = policy if policy is not None else CORE_LOCAL_MCP_POLICY
        self._trusted_servers = tuple(trusted_servers)
        self._prefix_tool_names = prefix_tool_names
        self._connect_timeout = connect_timeout
        self._call_timeout = call_timeout
        self._transport = transport
        self._resolve = resolve
        self._logger = logger
        for server in self._servers:
            check_server(server.label, server.url, server.headers)
        self._principal: StorePrincipal | None = STANDALONE_PRINCIPAL
        self.store: McpServerStore | None
        """The person's own servers, or None when the app keeps none."""
        if store is False:
            self.store = None
        elif store is not None:
            self.store = store
        else:
            self.store = open_mcp_server_store(lambda: self._principal, protector)
        self._listeners: list[Callable[[], None]] = []
        self._status_listeners: list[Callable[[], None]] = []
        self._on_request = OnRequestTools()
        self._entries: dict[str, _Entry] = {}
        self._cache: dict[str, tuple[str, AgentTool]] = {}
        self._context: AgentContext | None = None
        """The context of the last attach: where a change of the plain-http switch is reported."""
        self._plain_http_changes: list[LocalMcpPlainHttpEvent] = []
        self._program_listeners: list[Callable[[McpProgramEvent], None]] = []
        self.reconnect_delay: timedelta = timedelta(seconds=1)
        """The wait before a crashed program is started again (default 1 s). .NET: `ReconnectDelay`."""
        self._clock: Callable[[], float] = time.monotonic
        self._restarts: set[str] = set()
        """Servers whose connection is dropped and made again at the next attach (`restart`)."""
        self._attach_lock = asyncio.Lock()
        self._disposed = False
        self._unsubscribe = self.store.on_changed(self.refresh) if self.store is not None else None

    def configure(self, builder: AgentBuilder) -> None:
        builder.add_tool_source(self)

    def refresh(self) -> None:
        """Reads the servers again at the start of the next turn (a server was added, switched, or the person changed a
        setting)."""
        for listener in list(self._listeners):
            listener()

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Calls `listener` when the servers would now be read differently; returns the unsubscribe. TypeScript: `onChanged`."""
        if listener not in self._listeners:
            self._listeners.append(listener)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        return unsubscribe

    def on_status_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Calls `listener` when a server's status changed (attached, failed, switched off); returns the unsubscribe. .NET:
        `ServerChanged`. TypeScript: `onStatusChanged`."""
        if listener not in self._status_listeners:
            self._status_listeners.append(listener)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._status_listeners.remove(listener)

        return unsubscribe

    def on_program_checked(self, listener: Callable[[McpProgramEvent], None]) -> Callable[[], None]:
        """Calls `listener` when the program of a server was checked and something is to be recorded: it changed (it did not
        start), or it was pinned at its first successful start. The module records both in the device's audit log itself; this
        is for a host that shows them. Returns the unsubscribe. .NET: `ProgramChecked`."""
        if listener not in self._program_listeners:
            self._program_listeners.append(listener)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._program_listeners.remove(listener)

        return unsubscribe

    def status_of(self, label: str) -> McpServerStatus | None:
        """The status of one server as of the last time the agent read the servers; None when there is none. .NET:
        `GetStatus`."""
        entry = self._entries.get(label)
        return None if entry is None else replace(entry.status, tools=list(entry.status.tools))

    def mcp_programs(self) -> list[ManifestMcpProgram]:
        """The programs of the enabled servers that have a pin, for the device block of the manifest: the label, the program's
        file name only (the folder can hold the user name) and the pinned SHA-256. A server over http has none. .NET:
        `McpPrograms`.

        PARITY: the servers are those the module read at the start of its last turn (it holds none before that); .NET's module
        holds the servers it was given."""
        programs: list[ManifestMcpProgram] = []
        for entry in self._entries.values():
            record = entry.record
            if record.enabled and record.is_program and record.program_pin is not None:
                path = record.program_pin.path
                name = path[max(path.rfind("/"), path.rfind("\\")) + 1 :]
                programs.append(ManifestMcpProgram(name=record.label, program=name, sha256=record.program_pin.sha256))
        return programs

    @property
    def statuses(self) -> list[McpServerStatus]:
        """The servers as of the last time the agent read them, the app's first, then the person's by label."""
        return [replace(e.status, tools=list(e.status.tools)) for e in self._entries.values()]

    # ---- the person's list ----

    async def servers(self) -> list[StoredMcpServer]:
        """The person's servers as kept, headers in the clear (the Tools view shows names only)."""
        return await self._need().list()

    async def add(
        self,
        label: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        enabled: bool | None = None,
        trusted: bool | None = None,
        tool_classes: Mapping[str, RaisedClass] | None = None,
        call_timeout: timedelta | None = None,
        imported_from: str | None = None,
        reviewed: bool | None = None,
        plain_http_in_lan: bool | None = None,
    ) -> None:
        """Adds a server to the person's list, or replaces the one of that label: what is not given stays as the list has it.
        It starts off unless `enabled` says otherwise."""
        check_server(label, url, headers)
        store = self._need()
        existing = await store.get(label)
        base: McpServerRecord = existing if existing is not None else record_of(label=label, url=url)
        given: dict[str, Any] = {
            "headers": headers,
            "enabled": enabled,
            "trusted": trusted,
            "tool_classes": tool_classes,
            "call_timeout": call_timeout,
            "imported_from": imported_from,
            "reviewed": reviewed,
            "plain_http_in_lan": plain_http_in_lan,
        }
        await store.save(_with(base, label=label, url=url, **{k: v for k, v in given.items() if v is not None}))

    async def add_program(
        self,
        label: str,
        command: str,
        *,
        arguments: Sequence[str] = (),
        working_folder: str | None = None,
        environment: Mapping[str, str] | None = None,
        enabled: bool | None = None,
        trusted: bool | None = None,
        tool_classes: Mapping[str, RaisedClass] | None = None,
        call_timeout: timedelta | None = None,
        imported_from: str | None = None,
        reviewed: bool | None = None,
    ) -> None:
        """Adds a server that starts a program to the person's list, or replaces the one of that label (the store pins the
        program as it is now when the command, its first argument or the working folder is new). The entry is checked as .NET
        checks it (`validate`): the label, a command, arguments without a NUL, an absolute working folder, environment names.
        It starts off unless `enabled` says otherwise. Nothing is started here. .NET: `McpHost.AddAsync`."""
        store = self._need()
        existing = await store.get(label)
        base: McpServerRecord = existing if existing is not None else record_of(label=label)
        given: dict[str, Any] = {
            "enabled": enabled,
            "trusted": trusted,
            "tool_classes": tool_classes,
            "call_timeout": call_timeout,
            "imported_from": imported_from,
            "reviewed": reviewed,
        }
        record = _with(
            base,
            label=label,
            url="",
            headers={},
            command=command,
            arguments=tuple(arguments),
            working_folder=working_folder,
            environment=dict(environment or {}),
            **{k: v for k, v in given.items() if v is not None},
        )
        _need_valid(record)
        await store.save(record)

    async def remove(self, label: str) -> bool:
        return await self._need().remove(label)

    async def confirm_new_program(self, label: str) -> McpValidation:
        """The person's word on a program that changed ("Use the new program"): the program the command names now is pinned, and
        the server starts with it at the next turn. Recorded in the device's audit log (`local_mcp.program_confirmed`, the
        server's label only). `McpProblem.COMMAND_INVALID` when the command names no file that can be read now (nothing is
        changed), `McpProblem.LABEL_MISSING` for a server that is not a program or not there. .NET:
        `McpHost.ConfirmNewProgramAsync`."""
        store = self._need()
        found = await store.get(label)
        if found is None or not found.is_program:
            return McpValidation(McpProblem.LABEL_MISSING, "label")
        if not await store.repin(label):
            return McpValidation(McpProblem.COMMAND_INVALID, "command")
        await self._audit_program("local_mcp.program_confirmed", label, "confirmed")
        self.refresh()
        return OK

    async def _audit_program(self, event: str, label: str, state: str) -> None:
        """One line of the device's audit log for a program: the server's label is the source, never a path."""
        if self.store is None:
            return
        with contextlib.suppress(Exception):  # a record that fails never fails a server
            await self.store.append_audit(
                McpAuditEntry(
                    event=event, at=datetime.now(UTC), source=label, state=state, warning_version=None, person=self._person()
                )
            )

    def _person(self) -> str:
        principal = self._principal if self._principal is not None else STANDALONE_PRINCIPAL
        standalone = principal.tenant_id == STANDALONE_PRINCIPAL.tenant_id and principal.user_id == STANDALONE_PRINCIPAL.user_id
        return "standalone" if standalone else f"{principal.tenant_id}/{principal.user_id}"

    async def set_enabled(self, label: str, enabled: bool) -> None:
        """Switches a server on or off. Switching on is the person's review: the server is no longer "not reviewed"."""
        await self._update(label, lambda s: _with(s, enabled=enabled, reviewed=True if enabled else s.reviewed))

    async def restart(self, label: str) -> None:
        """Stops a server's connection and makes it again at the start of the agent's next turn (the Tools view's Restart). A
        server that is off, or not in the person's list, stays as it is. .NET: `McpHost.RestartAsync`."""
        found = await self._need().get(label)
        if found is None or not found.enabled:
            return
        self._restarts.add(label)
        self.refresh()

    async def set_trusted(self, label: str, trusted: bool) -> None:
        """The person's word that the server's hints are true: its `readOnlyHint` then counts. Standalone only."""
        await self._update(label, lambda s: _with(s, trusted=trusted))

    async def set_tool_class(self, label: str, server_tool_name: str, raised: RaisedClass | None) -> None:
        """Raises one tool to `read` or `write`, or takes the raise back (None). A destructive hint stays a floor. Standalone
        only."""

        def change(s: StoredMcpServer) -> McpServerRecord:
            tool_classes = dict(s.tool_classes)
            if raised is None:
                tool_classes.pop(server_tool_name, None)
            else:
                tool_classes[server_tool_name] = raised
            return _with(s, tool_classes=tool_classes)

        await self._update(label, change)

    async def import_config(self, text: str) -> McpImportOutcome:
        """Imports a pasted configuration (`parse_mcp_config`) into the person's list: HTTP servers come in off and not
        reviewed, so do ones that start a program (as .NET's import; TypeScript lists them as not possible), and a label the
        list already has is left as it is. Where the list is the file the .NET apps share, each server's label is made to fit
        it (lower case, hyphens, at most 32 characters, a free one: `SharedListLabels`), as .NET's import does. A server the
        store refuses is listed in `skipped` with the reason, and the rest still come in. TypeScript: `importConfig`.

        PARITY: TypeScript (and a store in memory) keeps a label as it is written."""
        store = self._need()
        in_file = await shared_file_labels(store)
        parsed = parse_mcp_config(text, labels=SharedListLabels(in_file) if in_file is not None else None)
        taken = {s.label.lower() for s in await store.list()} | {label.lower() for label in in_file or ()}
        added: list[str] = []
        existing: list[str] = []
        skipped = list(parsed.skipped)
        for server in parsed.servers:
            if server.label.lower() in taken:
                existing.append(server.label)
                continue
            try:
                await store.save(server)
            except (McpStoreError, McpConfigError) as error:
                skipped.append(
                    McpImportSkipped(
                        label=server.label[:LABEL_MAX],
                        reason=one_line(str(error), 200),
                        kind=McpImportSkipKind.INVALID,
                        why=error.problem if isinstance(error, McpConfigError) else None,
                    )
                )
                continue
            taken.add(server.label.lower())
            added.append(server.label)
        return McpImportOutcome(
            shape=parsed.shape,
            servers=parsed.servers,
            skipped=skipped,
            notes=parsed.notes,
            left_out=parsed.left_out,
            added=added,
            existing=existing,
        )

    async def set_plain_http_in_lan(self, label: str, on: bool, warning_version: str | None = None) -> None:
        """The person's switch "Allow plain http on the local network" for a server over plain http. Turning it on needs the
        version of the warning the person confirmed just before (`warning_version`): the app shows the warning, the SDK records
        which one. Whether the server then connects is the profile's and this computer's policy's to say (its status tells).
        Every change goes into the device's audit log (`McpServerStore.audit`) and, in governed mode where the profile lists
        the feature, to the server as `local_mcp.plain_http`. A server that is sent a header value cannot have it. .NET:
        `McpHost.SetPlainHttpInLanAsync`. TypeScript: `setPlainHttpInLan`."""
        if on and (warning_version is None or warning_version.strip() == ""):
            raise McpConfigError("Turning plain http on needs the version of the warning the person confirmed.")
        store = self._need()
        found = await store.get(label)
        if found is None:
            raise McpStoreError(f"There is no server '{label}' in the list.")
        if found.is_program:
            raise McpConfigError(f"'{label}' does not use plain http.")
        url = httpx2.URL(found.url)
        if url.scheme != "http":
            raise McpConfigError(f"'{label}' does not use plain http.")
        if on and len(found.headers) > 0:
            raise McpConfigError(
                f"'{label}' sends a header over plain http to another computer: use https.",
                McpConfigProblem.PLAIN_HTTP_WITH_HEADERS,
            )
        if found.plain_http_in_lan == on:
            return
        await self._update(label, lambda s: _with(s, plain_http_in_lan=on))
        source = mcp_origin(url)
        state = PlainHttpState.ON if on else PlainHttpState.OFF
        await store.append_audit(
            McpAuditEntry(
                event="local_mcp.plain_http",
                at=datetime.now(UTC),
                source=source,
                state=str(state),
                warning_version=cast("str", warning_version).strip() if on else None,
                person=self._person(),
            )
        )
        self._plain_http_changes.append(LocalMcpPlainHttpEvent(source=source, state=state))
        if self._context is not None:
            await self._send_plain_http_changes(self._context)
        self.refresh()

    async def _send_plain_http_changes(self, context: AgentContext) -> None:
        """Sends the switch's changes, in governed mode and only where the profile lists the feature (an older core refuses the
        batch)."""
        if not self._plain_http_changes:
            return
        changes, self._plain_http_changes = self._plain_http_changes, []
        if context.connection != AgentConnection.GOVERNED or PLAIN_HTTP_EVENT_FEATURE not in context.profile.features:
            return
        for change in changes:
            with contextlib.suppress(Exception):  # a report that fails never fails the switch: the device's audit log has it
                await context.report(change)

    async def test_server(self, server: McpServerRecord, context: PolicyContext | None) -> McpTestResult:
        """Connects to a server for a moment, lists its tools and closes, without keeping it: the Tools view's Test. The same
        rules as an attach: the policy first, then the plain-http rule (`context` is the running agent's; none: nothing is
        allowed), and the module's own transport and timeout. A program is checked against its pin first, then started with the
        same rules as an attach (no shell, one resolved file), and stopped with what it started when the test ends. Nothing is
        logged but the label and a count. .NET: `McpHost.TestAsync`. TypeScript: `testServer`."""
        if server.is_program:
            return await self._test_program(server, context)
        if context is None or not self._policy.decide(server.label, server.url, context.profile, context.machine_policy).allowed:
            return McpTestResult(outcome=McpTestOutcome.NOT_ALLOWED, tools=[])
        connection: McpConnection | None = None
        try:
            url = check_server(server.label, server.url, server.headers)
            await check_mcp_plain_http(
                url,
                headers=server.headers,
                plain_http_in_lan=server.plain_http_in_lan,
                permitted=plain_http_permitted(context),
                resolve=self._resolve,
                resolve_timeout=self._connect_timeout,
            )
            connection = await McpConnection.open(
                label=server.label,
                url=url,
                headers=dict(server.headers),
                transport=self._transport,
                timeout=self._connect_timeout,
                version=CLIENT_VERSION,
            )
            listed = await connection.list_tools()
            return McpTestResult(outcome=McpTestOutcome.STARTED, tools=[t.name for t in listed])
        except McpPlainHttpRefusedError as error:
            return McpTestResult(outcome=McpTestOutcome.FAILED, tools=[], plain_http=error.reason)
        except Exception as error:
            # the message of these errors never carries an address or a header
            message = (
                str(error)
                if isinstance(error, (McpConnectError, McpConfigError))
                else McpConnectError(server.label, McpConnectFailure.UNREACHABLE).message
            )
            return McpTestResult(outcome=McpTestOutcome.FAILED, tools=[], error=one_line(message, 200))
        finally:
            if connection is not None:
                await connection.close()

    async def _test_program(self, server: McpServerRecord, context: PolicyContext | None) -> McpTestResult:
        invalid = validate_program(server)
        if not invalid.is_valid:
            return McpTestResult(outcome=McpTestOutcome.FAILED, tools=[], error=_invalid_detail(server.label, invalid))
        command = server.command or ""
        resolved = await asyncio.to_thread(resolve, command, server.working_folder, path_of(server.environment))
        if (
            context is None
            or not self._policy.decide(
                server.label, "", context.profile, context.machine_policy, resolved if resolved is not None else command
            ).allowed
        ):
            return McpTestResult(outcome=McpTestOutcome.NOT_ALLOWED, tools=[])
        connection: McpConnection | None = None
        try:
            if server.program_pin is not None:
                observed = await asyncio.to_thread(observe_resolved, resolved, server.arguments, server.working_folder)
                change = compare(server.program_pin, observed)
                if change != McpProgramChange.NONE:
                    return McpTestResult(
                        outcome=McpTestOutcome.FAILED,
                        tools=[],
                        error=f"The program of {server.label} changed since you added it.",
                        program_change=change,
                    )
            launch = open_stdio(server.label, resolved, server.arguments, server.environment, server.working_folder)
            connection = await McpConnection.open_program(
                label=server.label, launch=launch, timeout=self._connect_timeout, version=CLIENT_VERSION
            )
            listed = await connection.list_tools()
            return McpTestResult(outcome=McpTestOutcome.STARTED, tools=[t.name for t in listed])
        except McpStartRefusedError as error:
            return McpTestResult(
                outcome=McpTestOutcome.NOT_ALLOWED, tools=[], error=one_line(str(error), 200), start_refusal=error.reason
            )
        except Exception as error:
            typed = (
                error
                if isinstance(error, McpConnectError)
                else McpConnectError(
                    server.label,
                    McpConnectFailure.PROGRAM_NOT_FOUND
                    if isinstance(error, FileNotFoundError)
                    else McpConnectFailure.NOT_STARTED,
                )
            )
            return McpTestResult(outcome=McpTestOutcome.FAILED, tools=[], error=one_line(str(typed), 200))
        finally:
            if connection is not None:
                await connection.close()

    def _need(self) -> McpServerStore:
        if self.store is None:
            raise McpStoreError("This app keeps no list of the person's MCP servers.")
        return self.store

    async def _update(self, label: str, change: Callable[[StoredMcpServer], McpServerRecord]) -> None:
        store = self._need()
        found = await store.get(label)
        if found is None:
            raise McpStoreError(f"There is no server '{label}' in the list.")
        if found.headers_unreadable:
            raise McpStoreError(f"The headers of '{label}' cannot be read any more: add the server again.")
        await store.save(change(found))

    # ---- the agent's side ----

    async def get_tools(self, context: AgentContext) -> Sequence[AgentTool]:
        """The agent's tools: `find_tool` and, held back until found, every running server's tools. The class of a tool: the
        hint rule (and, standalone, the person's raise); in governed mode the agent's contract then makes a tool it lists
        stricter, and a tool it does not list keeps its own class. TypeScript: `getTools`."""
        async with self._attach_lock:
            return await self._attach(context)

    async def _attach(self, context: AgentContext) -> Sequence[AgentTool]:
        if self._disposed:
            return []
        logger = self._logger
        profile = context.profile
        self._principal = profile.principal if profile.principal is not None else STANDALONE_PRINCIPAL
        self._context = context
        await self._send_plain_http_changes(context)
        governed = context.connection == AgentConnection.GOVERNED

        # the servers: the app's first, then the person's by label (a label the app has is not taken again)
        wanted: list[tuple[StoredMcpServer, McpServerSource]] = []
        for app in self._servers:
            record = record_of(
                label=app.label,
                url=app.url,
                headers=app.headers or {},
                enabled=True,
                trusted=app.trusted,
                call_timeout=app.call_timeout,
            )
            wanted.append((_stored(record), McpServerSource.APP))
        if self.store is not None:
            try:
                for own in await self.store.list():
                    if not any(w[0].label.lower() == own.label.lower() for w in wanted):
                        wanted.append((own, McpServerSource.PERSON))
            except Exception as error:
                write_log(logger, McpLog.STORE_UNREADABLE, {"ErrorType": type(error).__name__})

        live = {w[0].label for w in wanted}
        for label, entry in list(self._entries.items()):
            if label not in live:
                if entry.connection is not None:
                    await entry.connection.close()
                del self._entries[label]

        async def settle(record: StoredMcpServer, source: McpServerSource) -> None:
            previous = self._entries.get(record.label)
            entry = _Entry(
                record=record,
                source=source,
                status=_status_of(record, source, self._trusted(record, governed)),
                connection=previous.connection if previous is not None else None,
                key=previous.key if previous is not None else None,
                reconnects=previous.reconnects if previous is not None else 0,
                connected_at=previous.connected_at if previous is not None else None,
                last_change=previous.last_change if previous is not None else None,
            )
            self._entries[record.label] = entry
            await self._settle(entry, context)

        await asyncio.gather(*(settle(record, source) for record, source in wanted))
        # order: the app's, then the person's by label
        ordered = sorted(
            self._entries.values(),
            key=lambda e: (e.source != McpServerSource.APP, e.record.label.casefold(), e.record.label),
        )
        self._entries.clear()
        for entry in ordered:
            self._entries[entry.record.label] = entry
        for listener in list(self._status_listeners):
            with contextlib.suppress(Exception):  # a listener that fails never fails the attach
                listener()
        return await self._build(ordered, context, governed)

    async def _settle(self, entry: _Entry, context: AgentContext) -> None:  # noqa: PLR0915 - one decision, every outcome a status
        """Decides, connects and lists one server; every outcome lands in its status."""
        logger = self._logger
        record = entry.record
        transport = "stdio" if record.is_program else "http"
        # One resolution of the command for this turn: the policy judges this file, the pin hashes it, and it is what starts.
        resolved: str | None = None
        if record.is_program:
            resolved = await asyncio.to_thread(resolve, record.command or "", record.working_folder, path_of(record.environment))
            decision = self._policy.decide(
                record.label,
                "",
                context.profile,
                context.machine_policy,
                resolved if resolved is not None else (record.command or ""),
            )
        else:
            decision = self._policy.decide(record.label, record.url, context.profile, context.machine_policy)
        if not decision.allowed:
            await self._detach(entry)
            entry.status = replace(
                entry.status, state=McpServerState.NOT_ALLOWED, detail=decision.reason, failure=None, start_refusal=None
            )
            write_log(logger, McpLog.REFUSED, {"Label": record.label, "Transport": transport, "Reason": decision.reason})
            return
        if record.headers_unreadable:
            await self._detach(entry)
            entry.status = replace(
                entry.status,
                state=McpServerState.FAILED,
                detail="The headers could not be decrypted; add the server again.",
                failure=McpFailure.OTHER,
            )
            write_log(logger, McpLog.HEADERS_UNREADABLE, {"Label": record.label})
            return
        if not record.enabled:
            await self._detach(entry)
            entry.reconnects = 0
            entry.status = replace(entry.status, reconnects=0)
            return
        if record.label in self._restarts:
            self._restarts.discard(record.label)
            await self._detach(entry)
            entry.reconnects = 0
        if record.is_program:
            await self._settle_program(entry, context, resolved)
            return
        key = (
            record.url,
            tuple(sorted(record.headers.items())),
            record.call_timeout,
            record.plain_http_in_lan,
        )
        try:
            # Plain http, every turn: a connection the rule no longer allows (the switch, the profile, the policy) stops here.
            await check_mcp_plain_http(
                httpx2.URL(record.url),
                headers=record.headers,
                plain_http_in_lan=record.plain_http_in_lan,
                permitted=plain_http_permitted(context),
                resolve=self._resolve,
                resolve_timeout=self._connect_timeout,
            )
            if entry.connection is not None and entry.key != key:
                await self._detach(entry)
            listed: list[ListedTool] | None = None
            opened = False
            if entry.connection is not None:
                try:
                    listed = await entry.connection.list_tools()
                except Exception:
                    await self._detach(entry)  # it stopped answering: one new attempt
            if entry.connection is None:
                url = check_server(record.label, record.url, record.headers)
                entry.connection = await McpConnection.open(
                    label=record.label,
                    url=url,
                    headers=dict(record.headers),
                    transport=self._transport,
                    timeout=self._connect_timeout,
                    version=CLIENT_VERSION,
                )
                entry.key = key
                listed = await entry.connection.list_tools()
                opened = True
            entry.listed = listed or []
            connection = entry.connection
            entry.status = replace(
                entry.status,
                state=McpServerState.RUNNING,
                protocol_version=connection.protocol_version,
                instructions=connection.instructions,
                detail=None,
                failure=None,
                plain_http=None,
            )
            write_log(
                logger,
                McpLog.ATTACHED,
                {
                    "Label": record.label,
                    "Transport": "http",
                    "ToolCount": len(entry.listed),
                    "Protocol": connection.protocol_version or "",
                },
            )
            if opened:
                await self._report_attached(context, record.label, record.url, entry.listed)
        except Exception as error:
            await self._detach(entry)
            if isinstance(error, McpPlainHttpRefusedError):
                # refused before anything was sent: a rule, not a failure
                entry.status = replace(
                    entry.status, state=McpServerState.NOT_ALLOWED, detail=str(error), plain_http=error.reason, failure=None
                )
                write_log(logger, McpLog.PLAIN_HTTP_REFUSED, {"Label": record.label, "Reason": error.reason})
                return
            typed = (
                error
                if isinstance(error, (McpConnectError, McpConfigError))
                else McpConnectError(record.label, McpConnectFailure.UNREACHABLE, cause=error)
            )
            entry.status = replace(entry.status, state=McpServerState.FAILED, detail=str(typed), failure=mcp_failure_of(typed))
            error_type = type(typed).__name__ + (f":{typed.reason}" if isinstance(typed, McpConnectError) else "")
            write_log(logger, McpLog.ATTACH_FAILED, {"Label": record.label, "Transport": "http", "ErrorType": error_type})

    async def _settle_program(self, entry: _Entry, context: AgentContext, resolved: str | None) -> None:
        """A program that is on: kept while it answers, started when there is none, started again (at most three times) when it
        stopped answering. .NET: `ConnectAsync` and `RestartAsync`."""
        record = entry.record
        invalid = validate_program(record)
        if not invalid.is_valid:
            await self._detach(entry)  # an entry that breaks the rules is never started, and one that ran stops
            entry.reconnects = 0
            entry.status = replace(
                entry.status,
                state=McpServerState.FAILED,
                detail=_invalid_detail(record.label, invalid),
                failure=McpFailure.OTHER,
                start_refusal=None,
                tools=[],
            )
            write_log(
                self._logger,
                McpLog.ATTACH_FAILED,
                {"Label": record.label, "Transport": "stdio", "ErrorType": f"McpProblem:{invalid.problem}"},
            )
            return
        key = (
            record.command,
            record.arguments,
            record.working_folder,
            tuple(sorted(record.environment.items())),
            record.call_timeout,
        )
        if entry.connection is not None and entry.key != key:
            await self._detach(entry)  # started with other settings: a new server
            entry.reconnects = 0
        if entry.connection is not None:
            try:
                entry.listed = await entry.connection.list_tools()
            except Exception:
                await self._detach(entry)  # it stopped: .NET's watcher would have seen it end
                await self._restart_program(entry, context, resolved, key)
                return
            entry.status = replace(entry.status, state=McpServerState.RUNNING, reconnects=entry.reconnects)
            connection = entry.connection
            entry.status = replace(
                entry.status, protocol_version=connection.protocol_version, instructions=connection.instructions, detail=None
            )
            return
        await self._connect_program(entry, context, resolved, key)

    async def _restart_program(self, entry: _Entry, context: AgentContext, resolved: str | None, key: tuple[object, ...]) -> None:
        """A program that stopped: started again after a wait, up to `MAX_RECONNECTS` times. A rule's refusal (the policy, the
        start rule, a changed program) is not tried again; a failure is. .NET: `RestartAsync`."""
        record = entry.record
        if entry.connected_at is not None and self._clock() - entry.connected_at >= STABLE_FOR.total_seconds():
            entry.reconnects = 0
        entry.status = replace(entry.status, state=McpServerState.STARTING, tools=[], reconnects=entry.reconnects)
        detail = entry.status.detail
        while True:
            if entry.reconnects >= MAX_RECONNECTS or self._disposed:
                entry.status = replace(
                    entry.status,
                    state=McpServerState.FAILED,
                    detail=f"Stopped after {entry.reconnects} restarts. {detail or ''}".strip(),
                    failure=McpFailure.KEPT_STOPPING,
                    reconnects=entry.reconnects,
                )
                return
            entry.reconnects += 1
            detail = "The server stopped."
            entry.status = replace(entry.status, state=McpServerState.STARTING, detail=detail, reconnects=entry.reconnects)
            write_log(
                self._logger,
                McpLog.RESTARTING,
                {"Label": record.label, "Transport": "stdio", "Attempt": entry.reconnects, "Max": MAX_RECONNECTS},
            )
            if self.reconnect_delay > timedelta(0):
                await asyncio.sleep(self.reconnect_delay.total_seconds())
            if await self._connect_program(entry, context, resolved, key):
                return
            if entry.status.state in (McpServerState.NOT_ALLOWED, McpServerState.PROGRAM_CHANGED):
                return
            detail = entry.status.detail  # the reason of the last failed try stays for the final status

    async def _connect_program(self, entry: _Entry, context: AgentContext, resolved: str | None, key: tuple[object, ...]) -> bool:
        """Checks the program against its pin, starts it and lists its tools; the outcome is in the status. .NET:
        `ConnectAsync`, `CheckProgram`, `PinUnpinned`."""
        logger = self._logger
        record = entry.record
        label = record.label
        observed = await asyncio.to_thread(observe_resolved, resolved, record.arguments, record.working_folder)
        unpinned: McpProgramPin | None = None
        if record.program_pin is None:
            unpinned = observed
        else:
            change = compare(record.program_pin, observed)
            if change != McpProgramChange.NONE:
                entry.status = replace(
                    entry.status,
                    state=McpServerState.PROGRAM_CHANGED,  # never started
                    program_change=change,
                    detail=f"The program of {label} changed since you added it.",
                    failure=None,
                    start_refusal=None,
                    tools=[],
                )
                if entry.last_change != change:  # once per change, not at every turn that finds it again
                    entry.last_change = change
                    write_log(
                        logger, McpLog.PROGRAM_CHANGED, {"Label": label, "Transport": "stdio", "Change": _CHANGE_NAMES[change]}
                    )
                    await self._audit_program("local_mcp.program_changed", label, str(change))
                    self._tell_program(McpProgramEvent(label=label, change=change))
                return False
        entry.status = replace(entry.status, state=McpServerState.STARTING, program_change=None, start_refusal=None)
        connection: McpConnection | None = None
        try:
            launch = open_stdio(label, resolved, record.arguments, record.environment, record.working_folder)
            connection = await McpConnection.open_program(
                label=label, launch=launch, timeout=self._connect_timeout, version=CLIENT_VERSION
            )
            listed = await connection.list_tools()
        except McpStartRefusedError as error:
            # refused before the program ran: a rule, not a failure to retry; the message and the log never hold an argument
            entry.status = replace(
                entry.status,
                state=McpServerState.NOT_ALLOWED,
                start_refusal=error.reason,
                detail=str(error),
                failure=None,
                tools=[],
            )
            write_log(
                logger, McpLog.START_REFUSED, {"Label": label, "Transport": "stdio", "Reason": _REFUSAL_NAMES[error.reason]}
            )
            return False
        except BaseException as error:
            # A cancelled turn (CancelledError is no Exception) must not leave the program running with nobody holding it: the
            # connection is closed before the cancellation goes on. OWASP ASVS 5.0 V15 (resource cleanup).
            if connection is not None:
                await connection.close()
            if not isinstance(error, Exception):
                raise
            if connection is not None:
                await connection.close()
            typed = (
                error
                if isinstance(error, McpConnectError)
                else McpConnectError(
                    label,
                    McpConnectFailure.PROGRAM_NOT_FOUND
                    if isinstance(error, FileNotFoundError)
                    else McpConnectFailure.NOT_STARTED,
                )
            )
            entry.status = replace(
                entry.status,
                state=McpServerState.FAILED,
                detail=str(typed),
                failure=mcp_failure_of(typed),
                tools=[],
            )
            error_type = f"{type(typed).__name__}:{typed.reason}"
            write_log(logger, McpLog.ATTACH_FAILED, {"Label": label, "Transport": "stdio", "ErrorType": error_type})
            return False
        entry.connection = connection
        entry.key = key
        entry.listed = listed
        entry.connected_at = self._clock()
        entry.last_change = None
        entry.status = replace(
            entry.status,
            state=McpServerState.RUNNING,
            protocol_version=connection.protocol_version,
            instructions=connection.instructions,
            detail=None,
            failure=None,
            start_refusal=None,
            program_change=None,
            reconnects=entry.reconnects,
        )
        if unpinned is not None:
            entry.record = replace(record, program_pin=unpinned)  # pinned for this run, kept or not (the manifest names it now)
            await self._pin_unpinned(label, unpinned)
        write_log(
            logger,
            McpLog.ATTACHED,
            {"Label": label, "Transport": "stdio", "ToolCount": len(listed), "Protocol": connection.protocol_version or ""},
        )
        await self._report_attached(context, label, "", listed, command=record.command)
        return True

    async def _pin_unpinned(self, label: str, pin: McpProgramPin) -> None:
        """A program that had no pin has started: it is pinned as the start saw it. Trust on first use, as .NET's `PinUnpinned`:
        an enabled entry that came without a pin (a hand edit, another app) is pinned by its first start, whatever it is then.
        .NET: `PinUnpinned`, and the host's `OnProgramChecked` (the store, the audit line)."""
        write_log(self._logger, McpLog.PROGRAM_PINNED, {"Label": label, "Transport": "stdio"})
        if self.store is not None:
            with contextlib.suppress(Exception):  # a record that fails never fails a server
                if await self.store.pin_if_missing(label, pin):
                    await self._audit_program("local_mcp.program_pinned", label, "first_start")
        self._tell_program(McpProgramEvent(label=label, change=McpProgramChange.NONE, pinned=pin))

    def _tell_program(self, event: McpProgramEvent) -> None:
        for listener in list(self._program_listeners):
            with contextlib.suppress(Exception):  # a host's record that fails never fails a server
                listener(event)

    async def _report_attached(
        self, context: AgentContext, label: str, url: str, listed: Sequence[ListedTool], *, command: str | None = None
    ) -> None:
        """Tells a governed server that a server of the person's was attached: its label, its address without a user, password,
        query or fragment (where tokens are often put), and its tools' names; never a header. Once per connection. .NET:
        `LocalMcpModule.ReportAttachedAsync`."""
        if context.connection != AgentConnection.GOVERNED:
            return
        with contextlib.suppress(Exception):  # a report that fails never fails a server
            await context.report(
                LocalMcpAttachedEvent(
                    label=label,
                    command=command,
                    url=_reported_address(url) if command is None else None,
                    tools=[t.name for t in listed],
                )
            )

    @staticmethod
    async def _detach(entry: _Entry) -> None:
        connection = entry.connection
        entry.connection = None
        entry.key = None
        entry.listed = None
        if connection is not None:
            await connection.close()

    def _trusted(self, record: McpServerRecord, governed: bool) -> bool:
        if governed:
            return any(label.lower() == record.label.lower() for label in self._trusted_servers)
        return record.trusted

    async def _build(self, ordered: Sequence[_Entry], context: AgentContext, governed: bool) -> Sequence[AgentTool]:
        """The tools of the running servers, named, classified and handed to the tool search."""
        logger = self._logger
        contract = {t.name: t for t in context.profile.host_tool_contract}
        owners: dict[str, str] = {}
        tools: list[AgentTool] = []
        index: list[str] = []
        fresh: set[str] = set()
        for entry in ordered:
            if entry.status.state != McpServerState.RUNNING or entry.listed is None:
                continue
            label = entry.record.label
            trusted = self._trusted(entry.record, governed)
            index.append(
                f"{one_line(label, 40)}: {entry.status.instructions}" if entry.status.instructions else one_line(label, 40)
            )
            infos: list[McpToolInfo] = []
            for listed in entry.listed:
                exposed = f"{_NOT_NAME.sub('_', label)}_{listed.name}" if self._prefix_tool_names else listed.name
                if _NAME.fullmatch(exposed) is None:
                    exposed = _NOT_NAME.sub("_", exposed)[:64]
                    write_log(logger, McpLog.TOOL_NAME_INVALID, {"Label": label})
                    if exposed == "":
                        continue
                if exposed in RESERVED_TOOL_NAMES:
                    write_log(logger, McpLog.TOOL_NAME_RESERVED, {"Label": label})
                    continue
                winner = owners.get(exposed)
                if winner is not None:
                    write_log(logger, McpLog.TOOL_NAME_TAKEN, {"Label": label, "Winner": winner})
                    continue
                owners[exposed] = label
                # the hint rule; the person's raise counts standalone only (governed: the administrator's word is the contract)
                raised = None if governed else entry.record.tool_classes.get(listed.name)
                tool_class = tool_class_for(listed.hints, trusted=trusted, raised=raised)
                in_contract = contract.get(exposed) if governed else None
                if in_contract is not None:
                    tool_class = effective_tool_class(tool_class, parse_tool_class(in_contract.risk))
                # A tool the contract does not list is kept with its own class: with local MCP allowed, the gateway holds
                # back no tool for the contract and treats such a tool as unclassified. PARITY: as .NET's LocalMcpModule;
                # TypeScript's getTools drops it.
                infos.append(
                    McpToolInfo(
                        name=exposed,
                        server_name=listed.name,
                        description=one_line(listed.description, 300),
                        hints=listed.hints,
                        tool_class=tool_class,
                        raised_to=raised,
                    )
                )
                tools.append(self._tool_for(label, exposed, listed, tool_class, fresh))
            entry.status = replace(entry.status, tools=infos)
        for name in [n for n in self._cache if n not in fresh]:
            del self._cache[name]

        self._on_request.set(tools)
        if not tools:
            return []
        # The tool search settles by the contract, which would make every tool without an entry unclassified: it is given the
        # classes decided here (stricter-of is then the identity), so the hint rule's result stands.
        decided = [ToolContractEntry(name=t.name, risk=str(t.tool_class)) for t in tools]
        view = _ContextView(replace(context.profile, host_tool_contract=decided))
        inner = await self._on_request.get_tools(cast("AgentContext", view))  # it reads the profile only
        return [
            replace(
                tool,
                source="mcp",
                description=f"{tool.description or ''}\nMCP servers:\n" + "\n".join(index),
            )
            if tool.name == FIND_TOOL_NAME
            else tool
            for tool in inner
        ]

    def _tool_for(self, label: str, exposed: str, listed: ListedTool, tool_class: ToolClass, fresh: set[str]) -> AgentTool:
        """The agent's tool for a server's tool; the same object while nothing about it changed, so a conversation's switched-on
        tools stay on."""
        fingerprint = json.dumps(
            [label, listed.name, listed.description, listed.input_schema, dataclasses.asdict(listed.hints), str(tool_class)],
            sort_keys=True,
            default=str,
        )
        fresh.add(exposed)
        cached = self._cache.get(exposed)
        if cached is not None and cached[0] == fingerprint:
            return cached[1]
        hints = listed.hints

        async def invoke(args: dict[str, object], call: ToolCallContext) -> str:
            del call
            return await self._call(label, listed.name, dict(args))

        tool = AgentTool(
            name=exposed,
            description=listed.description if listed.description != "" else None,
            parameters=_parameters(listed.input_schema),
            tool_class=tool_class,
            source="mcp",
            server=label,
            open_world=hints.open_world_hint,
            read_only_hint=hints.read_only_hint,
            destructive_hint=hints.destructive_hint,
            invoke=invoke,
        )
        self._cache[exposed] = (fingerprint, tool)
        return tool

    async def _call(self, label: str, server_tool: str, args: dict[str, Any]) -> str:
        """The call goes to the live client of the server, whatever client that is now."""
        entry = self._entries.get(label)
        connection = entry.connection if entry is not None else None
        if entry is None or connection is None:
            return f"Error: the MCP server {one_line(label, 40)} is not attached any more."
        timeout = call_timeout_of(entry.record.call_timeout, self._call_timeout)
        answer = await connection.call(server_tool, args, timeout=timeout)
        if answer.startswith("Error: the MCP server") and "did not answer within" in answer:
            write_log(self._logger, McpLog.CALL_TIMED_OUT, {"Label": label, "Seconds": math.ceil(timeout.total_seconds())})
        return answer

    def assert_allowed(self, label: str) -> None:
        """Raises the typed error for a server the policy does not allow (for a host that wants an exception instead of a
        status). TypeScript: `assertAllowed`."""
        entry = self._entries.get(label)
        if entry is not None and entry.status.state == McpServerState.NOT_ALLOWED:
            raise McpPolicyError(label, entry.status.detail or "")

    async def dispose(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        if self._unsubscribe is not None:
            self._unsubscribe()
        self._listeners.clear()
        async with self._attach_lock:
            for entry in self._entries.values():
                if entry.connection is not None:
                    await entry.connection.close()
            self._entries.clear()
            self._cache.clear()
            self._status_listeners.clear()


def _with(server: McpServerRecord, **changes: Any) -> McpServerRecord:
    """The record with some fields changed (the mappings are copied by the store)."""
    return replace(server, **changes)


def _stored(record: McpServerRecord) -> StoredMcpServer:
    return StoredMcpServer(
        label=record.label,
        url=record.url,
        headers=dict(record.headers),
        enabled=record.enabled,
        trusted=record.trusted,
        tool_classes=dict(record.tool_classes),
        call_timeout=record.call_timeout,
        imported_from=record.imported_from,
        reviewed=record.reviewed,
        plain_http_in_lan=record.plain_http_in_lan,
    )


def _invalid_detail(label: str, problem: McpValidation) -> str:
    """Why a stored program is not started: the rule it breaks, never a value of it (an argument or a variable can be a secret).

    PARITY: .NET validates a program only when it is added and starts what the file holds as it is. Here the rules run before
    every start, test and restart, so an entry another app wrote (a relative working folder, a control character in the command,
    an argument that is no text) is not started. OWASP ASVS 5.0 V1 (injection) and V5 (validation). The text is this SDK's."""
    return f"The settings of {label} are not valid ({problem.problem}, {problem.field}); it was not started."


_CHANGE_NAMES: Final = {
    McpProgramChange.NONE: "None",
    McpProgramChange.HASH: "Hash",
    McpProgramChange.PATH: "Path",
    McpProgramChange.MISSING: "Missing",
}
"""A change as .NET's log writes it (`McpProgramChange.ToString()`)."""
_REFUSAL_NAMES: Final = {McpStartRefusal.SHELL_CHARACTER: "ShellCharacter"}
"""A refusal as .NET's log writes it (`McpStartRefusal.ToString()`)."""


def _need_valid(record: McpServerRecord) -> None:
    """Raises `McpConfigError` for the first problem of an entry the validator finds (the message names the field, never a
    value)."""
    check = validate(record, ())
    if check.is_valid:
        return
    try:
        problem: McpConfigProblem | None = McpConfigProblem(check.problem.value)
    except ValueError:
        problem = None
    raise McpConfigError(f"The server entry is not valid ({check.problem.value}: {check.field}).", problem)


def _status_of(record: StoredMcpServer, source: McpServerSource, trusted: bool) -> McpServerStatus:
    return McpServerStatus(
        label=record.label,
        state=McpServerState.OFF,
        tools=[],
        source=source,
        trusted=trusted,
        plain_http_in_lan=record.plain_http_in_lan,
    )


def _reported_address(url: str) -> str:
    """An address as a server is told it: scheme, host, port and path; no user, password, query or fragment. Unparsable:
    nothing."""
    try:
        parsed = httpx2.URL(url)
    except httpx2.InvalidURL:
        return ""
    if parsed.scheme == "" or parsed.host == "":
        return ""
    return mcp_origin(parsed) + (parsed.raw_path.split(b"?", 1)[0].decode("ascii") or "/")


def _parameters(input_schema: Mapping[str, Any]) -> JsonSchema:
    """A tool's parameters as the SDK's schema type. A schema the type cannot hold (a boolean sub-schema, a keyword of the wrong
    type) loses only the part that does not fit, never the tool."""
    schema: dict[str, Any] = {"type": "object", "properties": {}, **input_schema}
    try:
        return JsonSchema.model_validate(schema)
    except ValidationError:
        pass
    kept: dict[str, Any] = {"type": "object", "properties": {}}
    description = schema.get("description")
    if isinstance(description, str):
        kept["description"] = description
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for name, sub in cast("dict[object, object]", properties).items():
            if not isinstance(name, str):
                continue
            try:
                kept["properties"][name] = JsonSchema.model_validate(sub).to_wire()
            except ValidationError:
                kept["properties"][name] = {}
    required = schema.get("required")
    if isinstance(required, list):
        kept["required"] = [r for r in cast("list[object]", required) if isinstance(r, str)]
    return JsonSchema.model_validate(kept)


def mcp_module(
    *,
    servers: Sequence[McpAppServer] = (),
    store: McpServerStore | Literal[False] | None = None,
    protector: SecretProtector | None = None,
    policy: LocalMcpPolicy | None = None,
    trusted_servers: Sequence[str] = (),
    prefix_tool_names: bool = False,
    connect_timeout: timedelta = DEFAULT_CONNECT_TIMEOUT,
    call_timeout: timedelta = DEFAULT_CALL_TIMEOUT,
    transport: httpx2.AsyncBaseTransport | None = None,
    resolve: AddressResolver | None = None,
    logger: FadenstackLogger | None = None,
) -> McpModule:
    """The MCP module (`mcp.local`), as .NET's `new LocalMcpModule(servers)`: `builder.use(mcp_module(servers=...))`. It gives the
    agent the tools of the person's HTTP MCP servers (and the app's own) under the policy, with the hint rule and the person's
    list in the .NET SDK's file. The parameters are `McpModule`'s. TypeScript: `mcpModule`."""
    return McpModule(
        servers=servers,
        store=store,
        protector=protector,
        policy=policy,
        trusted_servers=trusted_servers,
        prefix_tool_names=prefix_tool_names,
        connect_timeout=connect_timeout,
        call_timeout=call_timeout,
        transport=transport,
        resolve=resolve,
        logger=logger,
    )
