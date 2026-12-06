"""The Tools view's side of the MCP module: the person's servers from the `McpModule`, with their trust mark, their tools' classes
and raises and the plain-http switch; the cloud tools from the agent's server; the pasted import. TypeScript: `@fadenstack/mcp`
`toolsCatalog.ts`. .NET: `McpToolsCatalog`.

It keeps a snapshot of the person's list: every change goes through the module, the snapshot is read again, and `on_changed`
tells the view. It changes only what the person asked for through a command of the view; an import never sets the switch or the
trust mark. The header values pass through `save` and `test` only: the snapshot, the preview and every message hold names alone.

Programs (.NET): a server may start a program; the draft carries its command, arguments, working folder and environment, the
card its pin state (`program_change`, `only_runner_checked`, `program_pinned`), "Use the new program" is `confirm_new_program`,
another app's file is read with `read_import_file`, and `scan` / `add_found` look for servers on this computer. The paste
import of TypeScript takes a program too, off and not reviewed.

Python adaptations: the snapshot is read by a task the catalog starts when it is made inside a running event loop (TypeScript's
`void this.refresh()`); `await catalog.refresh()` is always an up-to-date list. `callTimeoutSeconds` of the draft is
`call_timeout` (a whole number of seconds from 5 to 600); there is no `signal`.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, Protocol

import httpx2

from fadenstack.agents.approvals import js_trim
from fadenstack.agents.backend import AgentConnection
from fadenstack.agents.local_tools import (
    AppToolInfo,
    CloudToolsResult,
    CloudToolsStatus,
    ImportCandidateInfo,
    ImportNote,
    ImportPreview,
    ImportProblem,
    ImportSkipInfo,
    ImportSkipReason,
    ImportSourceKind,
    LocalPlainHttpRefusal,
    LocalProgramChange,
    LocalServerFailure,
    LocalServerInfo,
    LocalServerState,
    LocalStartRefusal,
    LocalToolClass,
    LocalToolInfo,
    LocalToolRaise,
    PortRangeInfo,
    ScanAppInfo,
    ScanFindingInfo,
    ScanFindingState,
    ScanOptionsInfo,
    ScanResultInfo,
    SecretPairDraft,
    ServerDraft,
    ServerProblem,
    ServerTestInfo,
    TestOutcome,
    ToolsPolicy,
    cloud_tool_of,
)
from fadenstack.client import AgentToolInfo
from fadenstack.mcp.errors import McpConfigError, McpConfigProblem, McpStoreError, McpStoreNewerVersionError
from fadenstack.mcp.hints import tool_class_for
from fadenstack.mcp.import_config import (
    McpImportResult,
    McpImportSkipKind,
    McpImportSkipped,
    SharedListLabels,
    parse_mcp_config,
)
from fadenstack.mcp.importer import (
    McpImporter,
    McpImportLocations,
    McpImportNote,
    McpImportProblem,
    McpImportSource,
    McpSkipReason,
    source_name,
)
from fadenstack.mcp.module import McpModule, McpServerSource, McpServerState, McpServerStatus, McpTestOutcome, McpToolInfo
from fadenstack.mcp.plain_http import McpPlainHttpRefusal, PolicyContext, plain_http_permitted
from fadenstack.mcp.program_pin import McpProgramChange, compare, only_runner_checked, pin_of
from fadenstack.mcp.scanner import (
    DEFAULT_PORTS,
    McpFindingState,
    McpScannerProtocol,
    McpScanOptions,
    McpScanProgress,
    McpScanResult,
)
from fadenstack.mcp.servers import (
    DEFAULT_CALL_TIMEOUT,
    McpServerRecord,
    RaisedClass,
    check_server,
    is_loopback_url,
    record_of,
)
from fadenstack.mcp.start import McpStartRefusal
from fadenstack.mcp.store import MemoryMcpServerStore, StoredMcpServer, shared_file_labels
from fadenstack.mcp.validator import McpProblem, validate

if TYPE_CHECKING:
    from fadenstack.agents.agent import FadenstackAgent
    from fadenstack.agents.tools import AgentTool

__all__ = [
    "AgentToolsView",
    "FadenstackAgentToolsView",
    "McpToolsCatalog",
    "agent_tools_view",
]


class AgentToolsView(Protocol):
    """What the Tools view needs to know of the running agent; an app gives it (`agent_tools_view`, or a fake in tests)."""

    @property
    def is_running(self) -> bool:
        """The agent has started for a signed-in person: its profile and tools are real. TypeScript: `isRunning`."""
        ...

    @property
    def connection(self) -> AgentConnection: ...

    @property
    def context(self) -> PolicyContext | None:
        """The running agent's profile and this computer's policy; None before it started."""
        ...

    @property
    def tools(self) -> Sequence[AgentTool]:
        """The tools the agent runs, once started (the app's own have source `host`); empty before."""
        ...

    async def list_cloud_tools(self) -> list[AgentToolInfo] | None:
        """The cloud tools of the agent's server (None: the server does not list them); raises when it cannot. TypeScript:
        `listCloudTools`."""
        ...

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        """The agent started, or the person signed out. TypeScript: `onChanged`."""
        ...


class FadenstackAgentToolsView(AgentToolsView, Protocol):
    """`AgentToolsView` of a `FadenstackAgent`. An agent raises no event when it starts: the app calls `raise_changed` after
    `start()` and after a sign-out."""

    def raise_changed(self) -> None:
        """TypeScript: `raiseChanged`."""
        ...


class _AgentView:
    def __init__(self, agent: FadenstackAgent) -> None:
        self._agent = agent
        self._listeners: list[Callable[[], None]] = []

    @property
    def is_running(self) -> bool:
        return self._agent.is_started

    @property
    def connection(self) -> AgentConnection:
        return self._agent.connection

    @property
    def tools(self) -> Sequence[AgentTool]:
        return self._agent.tools if self._agent.is_started else []

    @property
    def context(self) -> PolicyContext | None:
        return self._agent if self._agent.is_started else None

    async def list_cloud_tools(self) -> list[AgentToolInfo] | None:
        return await self._agent.list_server_tools()

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        return unsubscribe

    def raise_changed(self) -> None:
        for listener in list(self._listeners):
            listener()


def agent_tools_view(agent: FadenstackAgent) -> FadenstackAgentToolsView:
    """The `AgentToolsView` of a `FadenstackAgent`. TypeScript: `agentToolsView`."""
    return _AgentView(agent)


_PROBLEMS: Final = {
    McpConfigProblem.LABEL_MISSING: ServerProblem.LABEL_MISSING,
    McpConfigProblem.LABEL_INVALID: ServerProblem.LABEL_INVALID,
    McpConfigProblem.COMMAND_MISSING: ServerProblem.COMMAND_MISSING,
    McpConfigProblem.COMMAND_INVALID: ServerProblem.COMMAND_INVALID,
    McpConfigProblem.FOLDER_NOT_ABSOLUTE: ServerProblem.FOLDER_NOT_ABSOLUTE,
    McpConfigProblem.ADDRESS_MISSING: ServerProblem.ADDRESS_MISSING,
    McpConfigProblem.ADDRESS_INVALID: ServerProblem.ADDRESS_INVALID,
    McpConfigProblem.NAME_INVALID: ServerProblem.NAME_INVALID,
    McpConfigProblem.VALUE_INVALID: ServerProblem.VALUE_INVALID,
    McpConfigProblem.TOO_MANY_HEADERS: ServerProblem.TOO_MANY_HEADERS,
    McpConfigProblem.PLAIN_HTTP_WITH_HEADERS: ServerProblem.PLAIN_HTTP_WITH_HEADERS,
    McpConfigProblem.PLAIN_HTTP_NOT_LOCAL: ServerProblem.PLAIN_HTTP_NOT_LOCAL,
    McpConfigProblem.IMPORT_EMPTY: ServerProblem.ADDRESS_INVALID,
    McpConfigProblem.IMPORT_TOO_LARGE: ServerProblem.ADDRESS_INVALID,
    McpConfigProblem.IMPORT_NOT_JSON: ServerProblem.ADDRESS_INVALID,
    McpConfigProblem.IMPORT_NO_LIST: ServerProblem.ADDRESS_INVALID,
}

_REFUSALS: Final = {
    McpPlainHttpRefusal.NO_OPT_IN: LocalPlainHttpRefusal.NO_OPT_IN,
    McpPlainHttpRefusal.NOT_LOCAL: LocalPlainHttpRefusal.NOT_LOCAL,
    McpPlainHttpRefusal.SECRET: LocalPlainHttpRefusal.SECRET,
    McpPlainHttpRefusal.NOT_ALLOWED: LocalPlainHttpRefusal.NOT_ALLOWED,
}

_IMPORT_PROBLEMS: Final = {
    McpConfigProblem.IMPORT_EMPTY: ImportProblem.EMPTY,
    McpConfigProblem.IMPORT_TOO_LARGE: ImportProblem.TOO_LARGE,
    McpConfigProblem.IMPORT_NOT_JSON: ImportProblem.NOT_JSON,
    McpConfigProblem.IMPORT_NO_LIST: ImportProblem.NO_SERVER_LIST,
}

ScanOrigin: Final = "scan"
"""The origin of a server a scan found by its answer on a port (one found in another app's settings has that app's name). .NET:
`McpToolsCatalog.ScanOrigin`."""

_SOURCES: Final = {
    ImportSourceKind.CLAUDE_DESKTOP: McpImportSource.CLAUDE_DESKTOP,
    ImportSourceKind.VS_CODE: McpImportSource.VS_CODE,
    ImportSourceKind.CURSOR: McpImportSource.CURSOR,
    ImportSourceKind.PROJECT_FILE: McpImportSource.PROJECT_FILE,
}

_FILE_PROBLEMS: Final = {
    McpImportProblem.NONE: ImportProblem.NONE,
    McpImportProblem.NOT_FOUND: ImportProblem.NOT_FOUND,
    McpImportProblem.UNREADABLE: ImportProblem.UNREADABLE,
    McpImportProblem.NO_SERVER_LIST: ImportProblem.NO_SERVER_LIST,
    McpImportProblem.TOO_LARGE: ImportProblem.TOO_LARGE,
}

_FILE_NOTES: Final = {
    McpImportNote.NEEDS_VALUE: ImportNote.NEEDS_VALUE,
    McpImportNote.HAS_PLACEHOLDERS: ImportNote.HAS_PLACEHOLDERS,
    McpImportNote.IGNORED_FIELDS: ImportNote.IGNORED_FIELDS,
    McpImportNote.RENAMED: ImportNote.RENAMED,
    McpImportNote.WAS_OFF: ImportNote.WAS_OFF,
}

_FILE_SKIPS: Final = {
    McpSkipReason.NETWORK_SERVER: ImportSkipReason.NETWORK_SERVER,
    McpSkipReason.NOTHING_TO_START: ImportSkipReason.NOTHING_TO_START,
    McpSkipReason.NOT_UNDERSTOOD: ImportSkipReason.NOT_UNDERSTOOD,
    McpSkipReason.NOT_VALID: ImportSkipReason.NOT_VALID,
}

_FINDING_STATES: Final = {
    McpFindingState.NEW: ScanFindingState.NEW,
    McpFindingState.ALREADY_ADDED: ScanFindingState.ALREADY_ADDED,
    McpFindingState.NETWORK_LATER: ScanFindingState.NETWORK_LATER,
    McpFindingState.NEEDS_VALUE: ScanFindingState.NEEDS_VALUE,
    McpFindingState.NOT_UNDERSTOOD: ScanFindingState.NOT_UNDERSTOOD,
}

_PROGRAM_CHANGES: Final = {
    McpProgramChange.HASH: LocalProgramChange.HASH,
    McpProgramChange.PATH: LocalProgramChange.PATH,
    McpProgramChange.MISSING: LocalProgramChange.MISSING,
}

_MIN_TIMEOUT: Final = timedelta(seconds=5)
_MAX_TIMEOUT: Final = timedelta(seconds=600)
_MAX_PREVIEWS: Final = 8


def _problem_of_validation(problem: McpProblem) -> ServerProblem:
    """.NET: `McpToolsCatalog.Problem`: `ADDRESS_NOT_LOOPBACK` is no longer given; the nearest word is an invalid address."""
    try:
        return ServerProblem(problem.value)
    except ValueError:
        return ServerProblem.ADDRESS_INVALID


def _problem_of(error: BaseException) -> ServerProblem:
    if isinstance(error, McpConfigError) and error.problem is not None:
        return _PROBLEMS[error.problem]
    return ServerProblem.ADDRESS_INVALID


def _shown_address(url: str) -> str:
    """The address as the page shows it: without a query or a fragment, which is where a token would be."""
    try:
        parsed = httpx2.URL(url)
    except httpx2.InvalidURL:
        return ""
    if parsed.scheme == "" or parsed.host == "":
        return ""
    host = f"[{parsed.host}]" if ":" in parsed.host else parsed.host
    origin = f"{parsed.scheme}://{host}" + (f":{parsed.port}" if parsed.port is not None else "")
    path = parsed.raw_path.split(b"?", 1)[0].decode("ascii")
    return origin + ("" if path in ("", "/") else path)


def _origin_of(url: str) -> str | None:
    try:
        parsed = httpx2.URL(url)
    except httpx2.InvalidURL:
        return None
    if parsed.scheme == "" or parsed.host == "":
        return None
    host = f"[{parsed.host}]" if ":" in parsed.host else parsed.host
    return f"{parsed.scheme}://{host}" + (f":{parsed.port}" if parsed.port is not None else "")


class McpToolsCatalog:
    """The Tools view's side of the MCP module (see the module docstring). TypeScript: `McpToolsCatalog`. .NET:
    `McpToolsCatalog`."""

    def __init__(
        self,
        module: McpModule,
        agent: AgentToolsView | None = None,
        *,
        now: Callable[[], datetime] | None = None,
        importer: McpImporter | None = None,
        scanner: McpScannerProtocol | None = None,
    ) -> None:
        """`module`: the MCP module. `agent`: what the view knows of the running agent. `now`: the clock, for "running since"
        (default: now, UTC). `importer`: reads the other programs' lists (this computer's if not given; made at its first use,
        so a catalog that never imports never looks at a folder). `scanner`: none, and the page hides its Scan buttons."""
        self._module = module
        self._agent = agent
        self._importer = importer
        self._scanner = scanner
        self._scans: dict[int, tuple[ScanResultInfo, McpScanResult]] = {}
        self._now = now if now is not None else (lambda: datetime.now(UTC))
        self._listeners: list[Callable[[], None]] = []
        self._unsubscribe: list[Callable[[], None]] = []
        self._previews: dict[int, tuple[ImportPreview, list[McpServerRecord]]] = {}
        self._running_since: dict[str, datetime] = {}
        self._records: list[StoredMcpServer] = []
        self._unreadable = False
        self._servers: list[LocalServerInfo] = []
        self._read_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[None]] = set()
        self._disposed = False
        self._unsubscribe.append(module.on_status_changed(self._changed))
        if module.store is not None:
            self._unsubscribe.append(module.store.on_changed(self._schedule_refresh))
        if agent is not None:
            self._unsubscribe.append(agent.on_changed(self._changed))
        self._schedule_refresh()

    def _schedule_refresh(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # nobody can wait for it: the first `refresh` reads the list
        task = loop.create_task(self._refresh_quietly())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _refresh_quietly(self) -> None:
        with contextlib.suppress(Exception):
            await self.refresh()

    def dispose(self) -> None:
        """Stops listening to the module and the agent."""
        self._disposed = True
        for stop in self._unsubscribe:
            stop()
        self._unsubscribe.clear()
        self._listeners.clear()
        for task in list(self._tasks):
            task.cancel()

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        return unsubscribe

    def _changed(self) -> None:
        if self._disposed:
            return
        self._servers = self._build()
        for listener in list(self._listeners):
            with contextlib.suppress(Exception):  # a listener that fails never fails the catalog
                listener()

    async def refresh(self) -> None:
        """Reads the person's servers again; the lists are up to date when it returns."""
        async with self._read_lock:
            await self._read()

    async def _read(self) -> None:
        store = self._module.store
        if store is not None:
            try:
                self._records = await store.list()
                self._unreadable = False
            except Exception:
                self._records = []
                self._unreadable = True
        else:
            self._records = []
        self._changed()

    # ---- what the page reads ----

    @property
    def signed_in(self) -> bool:
        return self._agent is not None and self._agent.is_running and self._module.store is not None

    @property
    def policy(self) -> ToolsPolicy:
        context = self._agent.context if self._agent is not None else None
        if context is None:
            return ToolsPolicy.UNKNOWN
        profile, machine_policy = context.profile, context.machine_policy
        if not machine_policy.mcp.allows_any:
            return ToolsPolicy.NOT_ALLOWED
        settings = profile.local_mcp
        if settings.mode == "allow":
            return ToolsPolicy.ALLOWED
        if settings.developer_mode:
            return ToolsPolicy.DEVELOPER_MODE
        return ToolsPolicy.NOT_ALLOWED

    @property
    def governed(self) -> bool:
        return self._agent is not None and self._agent.connection == AgentConnection.GOVERNED

    @property
    def app_tools(self) -> Sequence[AppToolInfo]:
        agent = self._agent
        if agent is None or not agent.is_running:
            return []
        return [
            AppToolInfo(name=t.name, description=t.description or "", tool_class=t.tool_class)
            for t in agent.tools
            if t.source == "host"
        ]

    @property
    def plain_http_permitted(self) -> bool:
        context = self._agent.context if self._agent is not None else None
        return self._agent is not None and self._agent.is_running and context is not None and plain_http_permitted(context)

    @property
    def marks_are_yours(self) -> bool:
        return self._agent is None or self._agent.connection != AgentConnection.GOVERNED

    @property
    def servers_kept_on_disk(self) -> bool:
        store = self._module.store
        return store is not None and not isinstance(store, MemoryMcpServerStore)

    @property
    def servers_unreadable(self) -> bool:
        return self._unreadable

    @property
    def local_servers(self) -> Sequence[LocalServerInfo]:
        return self._servers

    def _build(self) -> list[LocalServerInfo]:
        statuses = {s.label: s for s in self._module.statuses if s.source == McpServerSource.PERSON}
        running: set[str] = set()
        infos: list[LocalServerInfo] = []
        for record in self._records:
            info = self._info(record, statuses.get(record.label))
            if info.state == LocalServerState.RUNNING:
                running.add(record.label)
            infos.append(info)
        for gone in [label for label in self._running_since if label not in running]:
            del self._running_since[gone]
        for label in running:
            if label not in self._running_since:
                self._running_since[label] = self._now()
        return [replace(info, running_since=self._running_since[info.label]) if info.label in running else info for info in infos]

    def _info(self, record: StoredMcpServer, status: McpServerStatus | None) -> LocalServerInfo:
        standalone = self.marks_are_yours
        trusted = record.trusted if standalone else status is not None and status.trusted
        names = (*record.environment, *record.headers) if record.is_program else tuple(record.headers)
        values = {**record.headers, **record.environment}
        state = LocalServerState.OFF
        detail: str | None = None
        failure: LocalServerFailure | None = None
        if record.headers_unreadable:
            state = LocalServerState.FAILED
            detail = "The headers could not be decrypted; add the server again."
            failure = LocalServerFailure.OTHER
        elif record.enabled:
            # Switched on and not attached yet: it is attached at the start of the next message.
            state = (
                LocalServerState.STARTING
                if status is None or status.state == McpServerState.OFF
                else LocalServerState(str(status.state))
            )
            detail = status.detail if status is not None else None
            if state == LocalServerState.FAILED:
                failure = (
                    LocalServerFailure(str(status.failure))
                    if status is not None and status.failure is not None
                    else LocalServerFailure.OTHER
                )
        try:
            url: httpx2.URL | None = httpx2.URL(record.url) if not record.is_program else None
        except httpx2.InvalidURL:
            url = None
        return LocalServerInfo(
            label=record.label,
            where=record.where if record.is_program else _shown_address(record.url),
            is_program=record.is_program,
            start_refusal=LocalStartRefusal.SHELL_CHARACTER
            if status is not None and status.start_refusal == McpStartRefusal.SHELL_CHARACTER
            else None,
            program_change=_PROGRAM_CHANGES.get(status.program_change)
            if status is not None and status.program_change is not None
            else None,
            only_runner_checked=only_runner_checked(record),
            program_pinned=record.program_pin is not None,
            enabled=record.enabled,
            state=state,
            detail=detail,
            failure=failure,
            tools_changed=False,
            origin=record.imported_from or "typed",
            tools=tuple(self._tool(t, record, trusted, standalone) for t in (status.tools if status is not None else [])),
            secret_names=names,
            missing_values=tuple(n for n in names if values[n] == ""),
            call_timeout=record.call_timeout if record.call_timeout is not None else DEFAULT_CALL_TIMEOUT,
            trusted=trusted,
            plain_http_applies=url is not None and url.scheme == "http" and not is_loopback_url(url),
            plain_http_in_lan=record.plain_http_in_lan,
            plain_http_refusal=_REFUSALS[status.plain_http] if status is not None and status.plain_http is not None else None,
        )

    @staticmethod
    def _tool(tool: McpToolInfo, record: StoredMcpServer, trusted: bool, standalone: bool) -> LocalToolInfo:
        raised = record.tool_classes.get(tool.server_name) if standalone else None
        # standalone: worked out here, so a change of the trust mark or a raise shows at once; governed: the agent's class
        tool_class = tool_class_for(tool.hints, trusted=trusted, raised=raised) if standalone else tool.tool_class
        return LocalToolInfo(
            name=tool.server_name,
            description=tool.description,
            title=tool.hints.title,
            read_only=tool.hints.read_only_hint,
            destructive=tool.hints.destructive_hint,
            idempotent=tool.hints.idempotent_hint,
            open_world=tool.hints.open_world_hint,
            class_=LocalToolClass(str(tool_class)),
            raise_=LocalToolRaise.READ
            if raised == RaisedClass.READ
            else LocalToolRaise.WRITE
            if raised == RaisedClass.WRITE
            else LocalToolRaise.NONE,
        )

    # ---- cloud ----

    async def get_cloud_tools(self) -> CloudToolsResult:
        if self._agent is None or not self._agent.is_running:
            return CloudToolsResult(status=CloudToolsStatus.NOT_SIGNED_IN, tools=())
        try:
            tools = await self._agent.list_cloud_tools()
        except Exception:
            return CloudToolsResult(status=CloudToolsStatus.UNAVAILABLE, tools=())
        if tools is None:
            return CloudToolsResult(status=CloudToolsStatus.NOT_LISTED, tools=())
        return CloudToolsResult(status=CloudToolsStatus.LISTED, tools=tuple(cloud_tool_of(t) for t in tools))

    # ---- local servers ----

    async def set_enabled(self, label: str, enabled: bool) -> None:
        await self._module.set_enabled(label, enabled)
        await self.refresh()

    async def set_trusted(self, label: str, trusted: bool) -> None:
        # In governed mode the administrator's marks count: the person's would change nothing, so they are not kept.
        if not self.marks_are_yours:
            return
        await self._module.set_trusted(label, trusted)
        await self.refresh()

    async def set_tool_class(self, label: str, tool: str, raise_: LocalToolRaise) -> None:
        if not self.marks_are_yours:
            return
        # A destructive hint is a floor: no raise is kept for such a tool. A tool the server does not list now has no known hint,
        # so it is not raised either.
        listed = next(
            (
                t
                for s in self._module.statuses
                if s.label == label and s.source == McpServerSource.PERSON
                for t in s.tools
                if t.server_name == tool
            ),
            None,
        )
        if listed is None or listed.hints.destructive_hint is True:
            return
        await self._module.set_tool_class(label, tool, None if raise_ == LocalToolRaise.NONE else RaisedClass(str(raise_)))
        await self.refresh()

    async def set_plain_http_in_lan(self, label: str, on: bool, warning_version: str | None = None) -> ServerProblem:
        try:
            await self._module.set_plain_http_in_lan(label, on, warning_version)
        except McpStoreError:
            return ServerProblem.LABEL_MISSING  # .NET: `LabelMissing` for a server that is not there
        except McpConfigError as error:
            return _problem_of(error) if error.problem is not None else ServerProblem.ADDRESS_INVALID
        finally:
            await self.refresh()
        return ServerProblem.NONE

    async def get_draft(self, label: str) -> ServerDraft | None:
        store = self._module.store
        record = await store.get(label) if store is not None else None
        if record is None:
            return None
        return ServerDraft(
            label=record.label,
            enabled=record.enabled,
            url=record.url,
            headers=[] if record.headers_unreadable else [SecretPairDraft(name, "", True) for name in record.headers],
            call_timeout=record.call_timeout if record.call_timeout is not None else DEFAULT_CALL_TIMEOUT,
            is_program=record.is_program,
            command=record.command or "",
            arguments=list(record.arguments),
            working_folder=record.working_folder or "",
            environment=[SecretPairDraft(name, "", True) for name in record.environment],
        )

    def validate(self, draft: ServerDraft, original_label: str | None) -> ServerProblem:
        if draft.is_program:
            return self._validate_program(draft, original_label)
        label = js_trim(draft.label)
        url = js_trim(draft.url)
        if label == "":
            return ServerProblem.LABEL_MISSING
        if url == "":
            return ServerProblem.ADDRESS_MISSING
        seconds = draft.call_timeout.total_seconds()
        if seconds != int(seconds) or draft.call_timeout < _MIN_TIMEOUT or draft.call_timeout > _MAX_TIMEOUT:
            return ServerProblem.TIMEOUT_OUT_OF_RANGE
        names: set[str] = set()
        headers: dict[str, str] = {}
        for pair in draft.headers:
            name = js_trim(pair.name)
            if name == "":
                continue
            if name.lower() in names:
                return ServerProblem.NAME_INVALID
            names.add(name.lower())
            headers[name] = pair.value
        try:
            check_server(label, url, headers)
        except McpConfigError as error:
            return _problem_of(error)
        mine = original_label.lower() if original_label is not None else None
        if any(r.label.lower() == label.lower() and r.label.lower() != mine for r in self._records):
            return ServerProblem.LABEL_TAKEN
        return ServerProblem.NONE

    def _validate_program(self, draft: ServerDraft, original_label: str | None) -> ServerProblem:
        """.NET: `McpServerValidator.Validate` on the draft's entry, the labels of the other servers taken."""
        saved = next((r for r in self._records if r.label == original_label), None) if original_label is not None else None
        taken = [r.label for r in self._records if r.label != original_label]
        problem = _problem_of_validation(validate(self._record_of(draft, saved), taken).problem)
        if problem != ServerProblem.NONE:
            return problem
        mine = original_label.lower() if original_label is not None else None
        label = js_trim(draft.label).lower()
        if any(r.label.lower() == label and r.label.lower() != mine for r in self._records):
            return ServerProblem.LABEL_TAKEN  # the shared list's own rule: labels are unique without regard to case
        return ServerProblem.NONE

    def _record_of(self, draft: ServerDraft, saved: StoredMcpServer | None) -> McpServerRecord:
        """The saved header value stays when the draft keeps it: the page never held it. The marks and the switch of a saved
        server stay too (an edit is not the person's word on them); the switch only while the server's origin is the one it
        was turned on for."""
        if draft.is_program:
            environment: dict[str, str] = {}
            for pair in draft.environment:
                name = js_trim(pair.name)
                environment[name] = (
                    (saved.environment.get(name, "") if saved is not None else "")
                    if pair.is_kept and pair.value == ""
                    else pair.value
                )
            folder = js_trim(draft.working_folder)
            return record_of(
                label=js_trim(draft.label),
                command=js_trim(draft.command),
                arguments=list(draft.arguments),
                working_folder=folder if folder != "" else None,
                environment=environment,
                enabled=draft.enabled,
                trusted=saved.trusted if saved is not None else False,
                tool_classes=saved.tool_classes if saved is not None else {},
                call_timeout=draft.call_timeout,
                imported_from=saved.imported_from if saved is not None else None,
                reviewed=True if draft.enabled else (saved.reviewed if saved is not None else True),
            )
        url = js_trim(draft.url)
        headers: dict[str, str] = {}
        for pair in draft.headers:
            name = js_trim(pair.name)
            if name == "":
                continue
            headers[name] = (
                (saved.headers.get(name, "") if saved is not None else "") if pair.is_kept and pair.value == "" else pair.value
            )
        same_origin = (
            saved is not None
            and _origin_of(saved.url) is not None
            and _origin_of(saved.url) == _origin_of(url)
            and url.lower().startswith("http:")
        )
        return record_of(
            label=js_trim(draft.label),
            url=url,
            headers=headers,
            enabled=draft.enabled,
            trusted=saved.trusted if saved is not None else False,
            tool_classes=saved.tool_classes if saved is not None else {},
            call_timeout=draft.call_timeout,
            imported_from=saved.imported_from if saved is not None else None,
            # switching on in the sheet is the person's review, as `set_enabled` is
            reviewed=True if draft.enabled else (saved.reviewed if saved is not None else True),
            plain_http_in_lan=saved is not None and saved.plain_http_in_lan and same_origin,
        )

    async def save(self, original_label: str | None, draft: ServerDraft) -> ServerProblem:
        problem = self.validate(draft, original_label)
        if problem != ServerProblem.NONE:
            return problem
        store = self._module.store
        if store is None:
            return ServerProblem.ADDRESS_INVALID
        try:
            saved = await store.get(original_label) if original_label is not None else None
            record = self._record_of(draft, saved)
            if saved is not None and saved.plain_http_in_lan and not record.plain_http_in_lan:
                # The address changed under a switch that was on: the switch was for the old address, so it goes off.
                await self._module.set_plain_http_in_lan(saved.label, False)
            await store.save(record, original_label)
        except McpStoreNewerVersionError:
            raise  # no problem of a draft says "the list is of a newer version": the host gets the error and its words
        except McpStoreError:
            return ServerProblem.LABEL_TAKEN
        except McpConfigError as error:
            return _problem_of(error)  # the file store's own label rule is `LABEL_INVALID`
        await self.refresh()
        return ServerProblem.NONE

    async def remove(self, label: str) -> None:
        await self._module.remove(label)
        await self.refresh()

    async def test(self, draft: ServerDraft, original_label: str | None) -> ServerTestInfo:
        store = self._module.store
        saved = await store.get(original_label) if store is not None and original_label is not None else None
        if await self._changed_program(draft, saved):
            # A saved program that is not the one the person added does not start, not even to be tried.
            return ServerTestInfo(outcome=TestOutcome.PROGRAM_CHANGED, tools=())
        result = await self._module.test_server(
            self._record_of(draft, saved), self._agent.context if self._agent is not None else None
        )
        return ServerTestInfo(
            outcome=TestOutcome.NOT_ALLOWED
            if result.outcome == McpTestOutcome.NOT_ALLOWED
            else TestOutcome.STARTED
            if result.outcome == McpTestOutcome.STARTED
            else TestOutcome.FAILED,
            tools=tuple(result.tools),
            error=result.error,
            plain_http=_REFUSALS[result.plain_http] if result.plain_http is not None else None,
            start_refusal=LocalStartRefusal.SHELL_CHARACTER if result.start_refusal is not None else None,
        )

    @staticmethod
    async def _changed_program(draft: ServerDraft, saved: StoredMcpServer | None) -> bool:
        """The draft is a saved program, as saved, whose file is not the pinned one now. .NET: `ChangedProgram`."""
        if saved is None or not draft.is_program or not saved.is_program or saved.program_pin is None:
            return False
        first = draft.arguments[0] if draft.arguments else ""
        if js_trim(draft.command) != saved.command or first != (saved.arguments[0] if saved.arguments else ""):
            return False  # the person is trying something else than what was pinned
        observed = await asyncio.to_thread(pin_of, saved)
        return compare(saved.program_pin, observed) != McpProgramChange.NONE

    async def confirm_new_program(self, label: str) -> ServerProblem:
        """ "Use the new program". .NET: `ConfirmNewProgramAsync`."""
        try:
            return _problem_of_validation((await self._module.confirm_new_program(label)).problem)
        finally:
            await self.refresh()

    # ---- import ----

    async def read_import(self, text: str) -> ImportPreview:
        try:
            in_file = await shared_file_labels(self._module.store)
            parsed: McpImportResult = parse_mcp_config(text, labels=SharedListLabels(in_file) if in_file is not None else None)
        except McpConfigError as error:
            problem = _IMPORT_PROBLEMS.get(error.problem) if error.problem is not None else None
            return ImportPreview(problem=problem or ImportProblem.NOT_JSON, servers=(), skipped=())
        taken = {r.label.lower() for r in self._records}
        servers: list[ImportCandidateInfo] = []
        records: list[McpServerRecord] = []
        skipped: list[ImportSkipInfo] = [_skip_of(s) for s in parsed.skipped]
        for record in parsed.servers:
            if record.label.lower() in taken:
                skipped.append(ImportSkipInfo(name=record.label, reason=ImportSkipReason.LABEL_TAKEN))
                continue
            left = parsed.left_out.get(record.label, [])
            servers.append(
                ImportCandidateInfo(
                    label=record.label,
                    where=record.where if record.is_program else _shown_address(record.url),
                    notes=(ImportNote.HEADERS_LEFT_OUT,) if left else (),
                    detail=", ".join(left) if left else None,
                )
            )
            records.append(record)
        return self._remember(ImportPreview(problem=ImportProblem.NONE, servers=tuple(servers), skipped=tuple(skipped)), records)

    def _remember(self, preview: ImportPreview, records: list[McpServerRecord]) -> ImportPreview:
        self._previews[id(preview)] = (preview, records)
        while len(self._previews) > _MAX_PREVIEWS:
            del self._previews[next(iter(self._previews))]
        return preview

    def _the_importer(self) -> McpImporter:
        if self._importer is None:
            self._importer = McpImporter(McpImportLocations.for_this_computer())
        return self._importer

    def find_import_file(self, source: ImportSourceKind) -> str | None:
        """The file this computer has for the source, or None. .NET: `FindImportFile`."""
        return self._the_importer().find_file(_SOURCES[source])

    async def read_import_file(self, source: ImportSourceKind, path: str | None) -> ImportPreview:
        """Reads another program's server list; `path` None: this computer's own file for the source. Nothing is added. .NET:
        `ReadImportAsync`."""
        taken = [r.label for r in await self._list_quietly()]
        read = await self._the_importer().read(_SOURCES[source], path, taken)
        servers = tuple(
            ImportCandidateInfo(
                label=c.entry.label,
                where=c.entry.where,
                notes=tuple(_FILE_NOTES[n] for n in c.notes),
                detail=c.detail,
                original_name=c.original_name,
            )
            for c in read.servers
        )
        skipped = tuple(ImportSkipInfo(name=k.name, reason=_FILE_SKIPS[k.reason], detail=k.detail) for k in read.skipped)
        preview = ImportPreview(problem=_FILE_PROBLEMS[read.problem], servers=servers, skipped=skipped, path=read.path)
        return self._remember(preview, [c.entry for c in read.servers])

    async def _list_quietly(self) -> list[StoredMcpServer]:
        store = self._module.store
        if store is None:
            return []
        try:
            return await store.list()
        except Exception:
            return list(self._records)

    async def import_(self, preview: ImportPreview, labels: Sequence[str]) -> int:
        found = self._previews.get(id(preview))
        store = self._module.store
        if found is None or found[0] is not preview or store is None:
            return 0
        records = found[1]
        wanted = set(labels)
        in_file = await shared_file_labels(store)
        taken = {r.label.lower() for r in await store.list()} | {label.lower() for label in in_file or ()}
        added = 0
        for record in records:
            if record.label not in wanted or record.label.lower() in taken:
                continue
            # arrives off, not trusted, no raises and the plain-http switch off, whatever the text said
            try:
                await store.save(_fresh(record))
            except (McpStoreError, McpConfigError):
                continue  # a server the store refuses is left out; the others still come in (the preview said what would)
            taken.add(record.label.lower())
            added += 1
        self._previews.pop(id(preview), None)
        await self.refresh()
        return added

    # ---- restart ----

    async def restart(self, label: str) -> None:
        self._running_since.pop(label, None)
        await self._module.restart(label)
        await self.refresh()

    # ---- scan ----

    @property
    def can_scan(self) -> bool:
        return self._scanner is not None

    @property
    def scan_app_names(self) -> Sequence[str]:
        return [source_name(s) for s in (self._scanner.apps if self._scanner is not None else ())]

    @property
    def scan_port_ranges(self) -> Sequence[PortRangeInfo]:
        return [PortRangeInfo(r.from_port, r.to_port) for r in DEFAULT_PORTS]

    async def scan(self, options: ScanOptionsInfo, progress: Callable[[int, int], None] | None = None) -> ScanResultInfo:
        """Looks where the person ticked: reads and probes only, never starts a program. .NET: `ScanAsync`."""
        scanner = self._scanner
        if scanner is None:
            raise RuntimeError("No scanner.")
        current = await self._list_quietly()

        def report(p: McpScanProgress) -> None:
            if progress is not None:
                progress(p.done, p.total)

        result = await scanner.scan(McpScanOptions(options.other_apps, options.this_computer), current, report)
        info = ScanResultInfo(
            apps=tuple(ScanAppInfo(a.name, a.installed, a.found) for a in result.apps),
            ports_checked=result.ports_checked,
            seconds=result.took.total_seconds(),
            findings=tuple(
                ScanFindingInfo(
                    id=str(i),
                    label=f.label,
                    found_in=f.found_in,
                    from_app=f.source is not None,
                    is_program=f.entry.is_program if f.entry is not None else False,
                    where=f.where,
                    state=_FINDING_STATES[f.state],
                    secret_names=tuple(f.secret_names),
                    server_name=f.server_name,
                    tool_count=f.tool_count,
                    detail=f.detail,
                )
                for i, f in enumerate(result.findings)
            ),
        )
        self._scans[id(info)] = (info, result)
        while len(self._scans) > _MAX_PREVIEWS:
            del self._scans[next(iter(self._scans))]
        return info

    async def add_found(self, result: ScanResultInfo, ids: Sequence[str]) -> int:
        """Adds the findings with these ids; one that needs a value comes in switched off. .NET: `AddFoundAsync`."""
        found = self._scans.get(id(result))
        store = self._module.store
        if found is None or found[0] is not result or store is None:
            return 0
        scan = found[1]
        in_file = await shared_file_labels(store)
        taken = {r.label.lower() for r in await store.list()} | {label.lower() for label in in_file or ()}
        added = 0
        for finding_id in dict.fromkeys(ids):
            if not finding_id.isascii() or not finding_id.isdigit() or int(finding_id) >= len(scan.findings):
                continue
            finding = scan.findings[int(finding_id)]
            if finding.entry is None or finding.state not in (McpFindingState.NEW, McpFindingState.NEEDS_VALUE):
                continue
            if finding.entry.label.lower() in taken:
                continue  # .NET's add says "label taken": a finding never replaces a server of the person's
            try:
                needs_value = finding.state == McpFindingState.NEEDS_VALUE  # a value it still needs: it comes in switched off
                await store.save(
                    _fresh(
                        finding.entry,
                        enabled=False if needs_value else finding.entry.enabled,
                        imported_from=ScanOrigin if finding.source is None else finding.entry.imported_from,
                    )
                )
            except (McpStoreError, McpConfigError):
                continue
            taken.add(finding.entry.label.lower())
            added += 1
        await self.refresh()
        return added


def _fresh(record: McpServerRecord, *, enabled: bool = False, imported_from: str | None = None) -> McpServerRecord:
    """A record that came from another program's text or file arrives not trusted, with no raises, the plain-http switch off and
    not reviewed, whatever it said (the store pins a program as it is). A pasted text and a file arrive off; a finding of a scan
    keeps its own switch. .NET: `McpToolsCatalog.Fresh`."""
    return replace(
        record,
        enabled=enabled,
        trusted=False,
        tool_classes={},
        plain_http_in_lan=False,
        reviewed=False,
        program_pin=None,
        imported_from=imported_from if imported_from is not None else record.imported_from,
    )


def _skip_of(skip: McpImportSkipped) -> ImportSkipInfo:
    if skip.kind == McpImportSkipKind.STDIO:
        return ImportSkipInfo(name=skip.label, reason=ImportSkipReason.PROGRAM)
    if skip.kind == McpImportSkipKind.SSE:
        return ImportSkipInfo(name=skip.label, reason=ImportSkipReason.SSE)
    if skip.kind == McpImportSkipKind.PLAIN_HTTP:
        return ImportSkipInfo(name=skip.label, reason=ImportSkipReason.NETWORK_SERVER)
    if skip.why == "noAddress":
        return ImportSkipInfo(name=skip.label, reason=ImportSkipReason.NOTHING_TO_START)
    if skip.why is not None:
        return ImportSkipInfo(name=skip.label, reason=ImportSkipReason.NOT_VALID, problem=_PROBLEMS[skip.why])
    return ImportSkipInfo(name=skip.label, reason=ImportSkipReason.NOT_UNDERSTOOD)
