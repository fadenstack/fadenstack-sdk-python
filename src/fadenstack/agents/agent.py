"""An agent served by a Fadenstack server and run on this device: its profile, its tools, and its sessions. TypeScript:
`@fadenstack/agents` `agent.ts`. .NET: `Fadenstack.Agents/FadenstackAgent.cs` and `FadenstackAgent.Stop.cs`.

The `signal` parameters of TypeScript have no counterpart: Python cancels the task. TypeScript's `@internal` members keep their
plain names here, as everywhere in this package (a module of this package uses them), and their docstrings say "Internal".

PARITY: where TypeScript's agent keeps a browser's parts, this one keeps the .NET SDK's (PORTING.md section 1):

- The default stores (sessions, "Allow always", the record of tool calls, the thinking level, the app records) are files in the
  person's own folders, not IndexedDB databases (`FileSessionStore`, `FileApprovalStore`, `FileAuditLog`, `FileReasoningStore`,
  `FileChatRetentionStore`, `FileAppRecords`). Where no OS key store can encrypt the transcripts, the default session store is
  in memory and the log says so (`TRANSCRIPTS_NOT_KEPT`, .NET's `FadenstackAgent.UseDefaultStores`). `export_my_data` therefore
  returns the .NET export (a ZIP written to a stream, as `write_export` writes it), `my_data_identities` and `delete_my_data`
  are .NET's, and TypeScript's JSON document export (`build_export`) stays in `data_rights` for an app that wants it.
- `browser_log` is the `FileLog` of the builder's `use_browser_log`. It lives in the OS user's own log folder, not in a
  database per person, so there is nothing to move when the person is known (`BrowserLog.usePrincipal`), and `delete_my_data`
  removes its files with the other log files (`data_rights.delete_my_data`).
- A time that TypeScript keeps in milliseconds is a `timedelta` (`PROFILE_MAX_AGE`, `approval_answer_timeout`,
  `stop_server_wait`); `clock` returns an aware UTC `datetime`.
- TypeScript has two members called `stopAll`, one static (several agents) and one on the instance. Python has one name per
  class: the instance's is `stop_all`, the static one `stop_all_agents` (.NET: `StopAllAsync(agents)`).
- TypeScript's private helper functions `manifestOutput` and `myDataOptions` are not ported here: they are private to the module,
  and `myDataOptions` only turned an `AbortSignal` into an options object, which Python has no use for.
- `console.warn` is a warning of the standard `logging` module (logger `fadenstack.agents.agent`); a text that names a
  TypeScript API names the Python one (`use_step_up_handler`).
- What TypeScript never hands an `AbortSignal` to runs to its end here too, whatever the calling task meets (`protected`, as
  `session.py` does for a turn): the part of `start` that settles the stores and the profile once the server answered, every
  write of a store, the app's record, the pruning of old chats and of the record of tool calls, and the telling of the server in
  `stop_all` (which has only its own time limit, `stop_server_wait`, as `asyncio.timeout`). A cancel that arrives meanwhile is
  raised once the section ended. What TypeScript hands the signal to (the profile's read, the tool sources, a read of the
  stores) stays cancellable.
- `start` is guarded by a lock, as .NET's is (`_starting`), not by TypeScript's shared promise: a caller that is cancelled
  while it starts no longer ends the start of the callers waiting behind it. `refresh_tools` is serialised by a lock the same way
  (TypeScript chains promises), and a change a source announced stays announced when the refresh is cancelled before it asked
  that source (TypeScript forgets it).
- The manifest is reported by a task of its own (TypeScript's `void this.#reportManifest()`); `dispose` waits for it.
- The retention the session store prunes by is read from the state in force each time it prunes (.NET's `retention` function of
  `UseDefaultStores`), so there is no `#applyRetention` that pushes limits into the store.
- The default stores need the profile, so they are made at `start`; a removal of the person's data does not make them again
  (.NET): they make their folders when they are written to.
- The backend is not disposed (.NET's `Backend.Dispose()` closes the client "when the builder made it"; `AgentSettings` does not
  say who made it, and TypeScript closes nothing).
- Where the machine policy forbids local MCP, TypeScript turns the plain-http opt-in off with it and .NET leaves the profile's;
  this follows TypeScript (nothing is served then either way).
- The manifest's `device` block names the programs of the local MCP sources, as .NET's does (`DeviceProgramSource`); TypeScript's
  browser starts none.
- .NET's agent does not use the device agent registry (`registry/`): `stop_all` ends what this process's agents do. The registry
  belongs to the delegation host, which registers an agent for other processes to find.
- `BeforeDataRemoval` and `UsePersonFolders` of .NET are not members of `AgentSettings`, so the agent passes none: its person
  folders are none.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import weakref
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import IO, TYPE_CHECKING, Final, Protocol, TypeVar, cast, runtime_checkable

from fadenstack.agents import builder as builder_module
from fadenstack.agents._protected import protected
from fadenstack.agents.approval_store import ApprovalStore, FileApprovalStore, StoredApproval
from fadenstack.agents.approvals import PermissionMode
from fadenstack.agents.audit import (
    ARGUMENTS_SHA256_FEATURE,
    AuditExportFormat,
    AuditLog,
    AuditRetention,
    AuditVerification,
    FileAuditLog,
    MemoryAuditLog,
)
from fadenstack.agents.backend import AgentBackend, AgentConnection, ServerBackend
from fadenstack.agents.chat_retention import (
    ChatRetentionChoice,
    ChatRetentionControl,
    ChatRetentionState,
    ChatRetentionStore,
    FileChatRetentionStore,
    MemoryChatRetentionStore,
    chat_retention_choice,
    chat_retention_from_app,
    chat_retention_state,
    retention_limits,
)
from fadenstack.agents.content_logging import ContentLogging, ContentLoggingInit
from fadenstack.agents.context_builder import is_blank
from fadenstack.agents.data_rights import (
    DataDeletion,
    ExportCounts,
    ExportScope,
    delete_my_data,
    write_export,
)
from fadenstack.agents.device import DeviceDropReason, DeviceInput, build_device, describe_device_os
from fadenstack.agents.file_log import FileLog
from fadenstack.agents.file_session_store import FileSessionStore
from fadenstack.agents.grants import AgentGrants, GrantHandler, is_grant_handler
from fadenstack.agents.hooks import HookRunner
from fadenstack.agents.local_backend import LocalBackend
from fadenstack.agents.log import AgentLog
from fadenstack.agents.machine_policy import MachinePolicy, PolicyAccess
from fadenstack.agents.my_data import (
    AppDisplayNames,
    AppRecords,
    DataScope,
    FileAppRecords,
    MyDataApp,
    MyDataOptions,
    MyDataPlan,
    all_app_folders,
    app_name_of,
    clean_display_names,
    clean_server_url,
    exported_app_folders,
    list_apps,
    plan_removal,
)
from fadenstack.agents.my_data_identities import MyDataIdentity, current_folder_name, list_identities
from fadenstack.agents.read_result import READ_RESULT_NAME, read_result_tool
from fadenstack.agents.reasoning import (
    FileReasoningStore,
    MemoryReasoningStore,
    ReasoningChoices,
    ReasoningLevel,
    ReasoningStore,
    reasoning_effort,
    reasoning_level_of,
)
from fadenstack.agents.reporter import EventReporter
from fadenstack.agents.session import ChatSession
from fadenstack.agents.session_store import (
    DEFAULT_RETENTION,
    MemorySessionStore,
    PrunesSessions,
    SessionRetention,
    SessionStore,
    within_server_retention,
)
from fadenstack.agents.stages import (
    AgentContext,
    ChangingToolSource,
    DeclaringToolSource,
    DisposableToolSource,
    ToolServiceCall,
    ToolSource,
    is_changing_tool_source,
)
from fadenstack.agents.step_up import StepUpHandler, StepUpProofs, is_step_up_handler
from fadenstack.agents.stop_all import StopAllResult, StopPlan, add_stop_results, empty_stop_result
from fadenstack.agents.store_support import StoreProblem, failure_kind
from fadenstack.agents.tools import (
    AgentTool,
    ToolOutput,
    define_tool,
    is_core_tool_source,
    is_reserved_tool_name,
    settle_host_tools,
    to_definition,
)
from fadenstack.agents.transcript import SessionInfo, new_id
from fadenstack.agents.user_data import adopt_user_data, user_data_folder
from fadenstack.client import (
    HOST_TOOL_DISPATCH_FEATURE,
    SDK_LANGUAGE,
    SDK_VERSION,
    AgentClientEvent,
    AgentGrant,
    AgentPrincipal,
    AgentProfile,
    AgentToolInfo,
    AppManifest,
    EditKind,
    EndpointServer,
    EndpointWatermarkStatus,
    FadenstackApiError,
    FadenstackClient,
    FadenstackError,
    GovernanceNotice,
    ManifestTool,
    ReasoningEffort,
    SkillOption,
    ToolClass,
    ToolDefinition,
    ToolMode,
    ToolModeDecision,
    decide_tool,
    is_agent_disabled,
    narrowest_mode,
    write_log,
)
from fadenstack.client.manifest import ManifestApp, ManifestMcpProgram, ManifestSdk, ManifestToolOutput
from fadenstack.client.models import BuiltinSkillsSettings, LocalMcpSettings, LocalSkillsSettings, PlainHttpMode
from fadenstack.client.storage import paths, person_folders
from fadenstack.secrets import default_protector

if TYPE_CHECKING:
    import httpx2

    from fadenstack.agents.answer_copy import AnswerCopy, AnswerCopyMarker, MarkedCopy
    from fadenstack.agents.builder import AgentBuilder, AgentSettings, AppDescription

__all__ = ["PROFILE_MAX_AGE", "DeviceProgramSource", "FadenstackAgent"]

T = TypeVar("T")

_LOG = logging.getLogger(__name__)

PROFILE_MAX_AGE: Final = timedelta(seconds=60)
"""How old the profile may be when a session starts or opens before it is read again. TypeScript:
`PROFILE_MAX_AGE_MS`."""

_DAY: Final = timedelta(days=1)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class _NotFoundError(KeyError):
    """A `KeyError` (.NET: `KeyNotFoundException`) whose text is its sentence as it is: `str(KeyError(text))` quotes it."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""


@runtime_checkable
class DeviceProgramSource(Protocol):
    """A tool source that starts programs on this device (the local MCP servers): the manifest's `device` block names them, by
    file name and hash only. Not in TypeScript (a browser starts no program). .NET: `IDeviceProgramSource`."""

    def mcp_programs(self) -> Sequence[ManifestMcpProgram]:
        """The programs the source started or would start: name, file name and the SHA-256 of the file."""
        ...


class _AgentContext:
    """What tool sources and modules see of the agent: the values the agent had when the context was made, and a `client` that is
    read when it is used, so that an agent without a server raises the clear error at the use, not at the start."""

    def __init__(self, agent: FadenstackAgent, profile: AgentProfile) -> None:
        self._agent = agent
        self.profile = profile
        self.server_client: FadenstackClient | None = agent.server_client
        self.connection: AgentConnection = agent.connection
        self.app: AppDescription | None = agent.app
        self.machine_policy: MachinePolicy = agent.machine_policy
        self.endpoint_watermark: EndpointWatermarkStatus | None = agent.endpoint_watermark
        backend = agent.settings.backend
        self.endpoint_server: EndpointServer | None = backend.server if isinstance(backend, LocalBackend) else None

    @property
    def client(self) -> FadenstackClient:
        return self._agent.client

    async def report(self, event: AgentClientEvent) -> None:
        await self._agent.reporter.report_now([event])

    async def route(self, call: Callable[[], Awaitable[T]]) -> T:
        return await self._agent.route(call)


class _CopyHost:
    """What the module that marks copies asks of the agent (`AnswerCopyHost`)."""

    def __init__(self, agent: FadenstackAgent) -> None:
        self._agent = agent

    def call(self, copy: AnswerCopy) -> ToolServiceCall:
        return self._agent.copy_call(copy)


class FadenstackAgent:
    """An agent served by a Fadenstack server and run on this device: its profile, its tools, and its sessions. The loop runs
    here; every model call goes through the gateway. .NET: `Fadenstack.Agents.FadenstackAgent`.

    It satisfies `AgentSwitch` (`turned_off`, `mark_turned_off`)."""

    settings: AgentSettings
    """Internal. What the agent was built with."""
    reporter: EventReporter
    """Internal. Sends what happened on the device to the server."""
    grants: AgentGrants
    """The grants (a stretch of work, a time, Bypass) of this agent: the server's, and the copy this device holds."""
    step_ups: StepUpProofs
    """Internal. The proof of a fresh sign-in for Bypass while it lasts, in memory only. TypeScript: `stepUps`."""
    clock: Callable[[], datetime]
    """Internal. The time, as an aware UTC `datetime`, for the profile's age and the grants' remaining time; tests set it.
    TypeScript: `clock` (milliseconds)."""
    approval_answer_timeout: timedelta
    """Internal. How long one try at answering a gateway's approval may take before it is sent once more (default 10 seconds);
    tests shorten it. TypeScript: `approvalAnswerTimeoutMs`."""
    stop_server_wait: timedelta
    """Internal. How long a read of the server's grants may take when someone presses Stop (default 10 seconds): the stop does
    not wait for a slow server; tests shorten it. TypeScript: `stopServerWaitMs`."""
    content_logging: ContentLogging
    """Whether the agent writes content (prompts, answers, tool arguments and results) where hooks can see it now, and until
    when (`is_on`, `until`). Off by default, even where the app offered it at build time (`use_hook_content`). .NET:
    `agent.ContentLogging`. TypeScript: `contentLogging`."""
    hooks: HookRunner
    """Internal. The app's hooks (`AgentBuilder.add_hooks`), in order."""

    def __init__(self, settings: AgentSettings) -> None:
        """Internal. Use `FadenstackAgent.create` (the builder's way in)."""
        self.settings = settings
        self.reporter = EventReporter(settings.backend, settings.report)
        self.grants = AgentGrants(self, settings.grant_place_resolver)
        self.step_ups = StepUpProofs(self)
        self.clock = _utc_now
        self.approval_answer_timeout = timedelta(seconds=10)
        self.stop_server_wait = timedelta(seconds=10)
        self._profile: AgentProfile | None = None
        self._profile_read = datetime.min.replace(tzinfo=UTC)
        self._context: _AgentContext | None = None
        self._tools: list[AgentTool] = []
        # Each source's tools in the builder's order, and the sources that said they changed since the last turn began.
        self._source_tools: list[tuple[ToolSource, list[AgentTool]]] = []
        self._changed: dict[int, ToolSource] = {}
        self._unsubscribe: list[Callable[[], None]] = []
        # Names that were offered and went away: a call of one is refused as such, not as unknown.
        self._gone: set[str] = set()
        self._refreshing = asyncio.Lock()
        self._starting = asyncio.Lock()
        # The stores the host did not pass: in the signed-in user's own folder (`user_data_folder`).
        self._sessions: SessionStore | None = None
        self._chats_folder: str | None = None
        self._notices_shown: set[str] = set()
        """The notice flags the app showed in this run: told, and still true until acknowledged."""
        self._notices_acknowledged: set[str] = set()
        """The notice flags the person acknowledged in this run: false from then on, even where the flag could not go."""
        self._approval_store: ApprovalStore | None = None
        self._stores_for: str | None = None
        self._reasoning_store: ReasoningStore | None = None
        self._reasoning_choices: ReasoningChoices = ReasoningChoices.EVERYTHING
        self._reasoning_pick: ReasoningLevel | None = None
        self._retention_store: ChatRetentionStore | None = None
        self._retention_pick: ChatRetentionChoice | None = None
        # The chats this agent gave out: never pruned while they live.
        self._handed_out: list[weakref.ref[ChatSession]] = []
        self._audit_log: AuditLog | None = None
        self._memory_audit: AuditLog | None = None
        self._audit_pruned: datetime | None = None
        self._app_records: AppRecords | None = None
        self._warned = False
        self._host_policy_seen = False
        self._turned_off = False
        self._off_listeners: list[Callable[[], None]] = []
        self._reads_back = False
        self._images_refused = False
        self._copy_marker: AnswerCopyMarker | None = None
        self._background: set[asyncio.Task[None]] = set()
        self.content_logging = ContentLogging(
            ContentLoggingInit(
                agent=settings.agent,
                offered=settings.hook_content,
                allowed_by_policy=self.machine_policy.content_logging == PolicyAccess.ALLOWED,
                logger=settings.logger,
                now=settings.content_logging_now,
                schedule=settings.content_logging_schedule,
            )
        )
        self.hooks = HookRunner(settings.hooks or (), lambda: self.content_logging.is_on, settings.logger)
        if isinstance(settings.backend, ServerBackend):
            settings.backend.attach(self)

    def start_content_logging(self, duration: timedelta) -> None:
        """Switches content logging on for `duration` (15 minutes to 24 hours); it ends by itself, and a new start after a restart
        is needed. The start and its end time are logged without any content. An app's settings call this when the person chooses
        it (`ContentLoggingSettings`); a development setup calls it itself. .NET: `StartContentLogging(TimeSpan)`. TypeScript:
        `startContentLogging(durationMs)`.

        Raises `ContentLoggingError` when the app did not offer content logging, or the machine policy forbids it, and
        `ValueError` when the time is outside 15 minutes to 24 hours."""
        self.content_logging.start(duration)

    def stop_content_logging(self) -> None:
        """Switches content logging off now. Nothing happens when it is off. .NET: `StopContentLogging()`."""
        self.content_logging.stop()

    @property
    def turned_off(self) -> bool:
        """Whether the organisation has turned this agent off (core 0.7.1, the off-switch). True once the profile at start says
        `enabled: false`, or any agent route answers 403 `agent_disabled`. Then the running turns stop and the grants end, a new
        turn is refused without a request (outcome `"agent_disabled"`), and the agent makes no further request but its events and
        its manifest: nothing retries. `check_again()` reads the profile again; `enabled: true` clears this. .NET: `TurnedOff`.
        TypeScript: `turnedOff`."""
        return self._turned_off

    def on_turned_off_change(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Calls `listener` when `turned_off` changes. Returns the way to stop listening. .NET: `TurnedOffChanged`. TypeScript:
        `onTurnedOffChange`."""
        if listener not in self._off_listeners:
            self._off_listeners.append(listener)

        def stop() -> None:
            if listener in self._off_listeners:
                self._off_listeners.remove(listener)

        return stop

    def mark_turned_off(self) -> None:
        """Internal. The agent is off: stops the running turns and ends the grants on this device (the server ended its own,
        `revoked_by: agent_turned_off`; nothing here needs it), then says so. Once; asking the server again would only be
        refused. TypeScript: `markTurnedOff`."""
        self._set_off(True)

    def _set_off(self, off: bool) -> None:
        if self._turned_off == off:
            return
        self._turned_off = off
        if off:
            write_log(self.settings.logger, AgentLog.AGENT_TURNED_OFF, {"Agent": self.slug})
            self._stop_local(True)  # the local part of "Stop everything": the grants end here, whether or not the server is asked
        for listener in list(self._off_listeners):
            with contextlib.suppress(Exception):  # a listener never breaks the agent
                listener()

    async def check_again(self) -> bool:
        """The "Try again" of a turned-off agent: reads the profile (the one route the server answers for it). When it says
        `enabled: true` the agent is back on (`turned_off` False, the listeners called); returns the new `turned_off`. A server
        that cannot be reached leaves it as it was. .NET: `CheckAgainAsync`. TypeScript: `checkAgain`."""
        if self._profile is None:
            await self.start()
            return self._turned_off
        await self.refresh_profile(True)
        return self._turned_off

    async def route(self, call: Callable[[], Awaitable[T]]) -> T:
        """Internal. A call of the agent's own to the server, for a module that asks it itself (the provenance routes): refused
        on the device, without a request, while the organisation has the agent off, and an `agent_disabled` answer turns it off.
        A standalone agent has no server, so the call goes as it is."""
        backend = self.settings.backend
        if isinstance(backend, ServerBackend):
            return await backend.route(call)
        return await call()

    def _open_chats(self) -> list[ChatSession]:
        """The chats this agent gave out and that still live."""
        chats: list[ChatSession] = []
        alive: list[weakref.ref[ChatSession]] = []
        for reference in self._handed_out:
            session = reference()
            if session is not None:
                chats.append(session)
                alive.append(reference)
        self._handed_out = alive
        return chats

    def _stop_local(self, for_off: bool = False) -> StopPlan:
        """The part of "stop everything" that needs no server and always happens: every running turn is stopped, each chat's "for
        this chat" approvals end, and every grant of this device's copy ends (it covers no call from now on). Returns what the
        server may still be told."""
        turns = 0
        chat_approvals = 0
        for chat in self._open_chats():
            if chat.stop_for_off() if for_off else chat.stop():
                turns += 1
            chat_approvals += chat.end_chat_approvals()
        return StopPlan(turns, chat_approvals, self.grants.end_all_here())

    async def stop_all(self) -> StopAllResult:
        """Stops everything this agent does for the person, at once (the emergency stop; release plan 8.11). Every running turn
        in every open chat stops the way the chat's own Stop does (it ends as stopped, a tool call waiting for an answer is
        answered no); then every grant the agent holds for the person ends: the server's (for a time, for a stretch of work,
        plan, Bypass) and each chat's "for this chat" approvals. What the person allowed *always* stays: it is their preference,
        not running authority, and `reset_approvals` forgets it. The part on this device always happens, also offline: a grant
        the server could not be told about is counted (`grants_not_told`), tried once more and never blocks the stop. With the
        agent turned off the server ended its grants itself and is not asked. .NET: `StopAllAsync`. TypeScript: `stopAll`."""
        plan = self._stop_local()
        return await protected(self._tell_server(plan))

    @staticmethod
    async def stop_all_agents(agents: Iterable[FadenstackAgent]) -> StopAllResult:
        """`stop_all` for each of `agents` (an app with more than one): the stops on this device all happen first, then the
        servers are told, at the same time. The result is the sum. .NET: `FadenstackAgent.StopAllAsync(agents)`. TypeScript: the
        static `stopAll` (see the module docstring)."""
        plans: list[tuple[FadenstackAgent, StopPlan]] = []
        seen: set[int] = set()
        for agent in agents:
            if cast("FadenstackAgent | None", agent) is None or id(agent) in seen:
                continue
            seen.add(id(agent))
            plans.append((agent, agent._stop_local()))
        results = await protected(asyncio.gather(*(agent._tell_server(plan) for agent, plan in plans)))
        total = empty_stop_result()
        for result in results:
            total = add_stop_results(total, result)
        return total

    async def _tell_server(self, plan: StopPlan) -> StopAllResult:
        """The server part: reads the grants the copy did not know (best effort, never long), ends each on the server, once more
        when it fails."""
        to_tell = list(plan.grants)
        off = self.turned_off
        if not off and self.grants.available and self.connection == AgentConnection.GOVERNED:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(self.stop_server_wait.total_seconds()):
                    await self.grants.refresh()
                to_tell.extend(self.grants.end_all_here())  # the ones the copy had not known: ended here too
        ended = 0
        not_told = 0
        for grant in to_tell:
            ended += 1
            if off or self.turned_off:
                continue  # the server ended it with the switch (revoked_by agent_turned_off)
            if not await self._try_revoke(grant.id):
                not_told += 1
        if ended > 0:
            write_log(
                self.settings.logger,
                AgentLog.STOPPED_EVERYTHING,
                {"Agent": self.slug, "Turns": plan.turns, "Grants": ended, "NotTold": not_told},
            )
        return StopAllResult(
            turns_stopped=plan.turns,
            grants_ended=ended + plan.chat_approvals,
            chat_approvals_ended=plan.chat_approvals,
            grants_not_told=not_told,
        )

    async def _try_revoke(self, grant_id: str) -> bool:
        """Tells the server a grant ended; once more if that failed. True: told (or the server already had it ended, or the agent
        is off). One request has a time of its own, so a server that does not answer never holds the stop up beyond
        `stop_server_wait`."""
        for _ in range(2):
            try:
                async with asyncio.timeout(self.stop_server_wait.total_seconds()):
                    await self.grants.revoke(grant_id)
            except Exception as error:
                if is_agent_disabled(error):
                    return True  # off: the server ended it; no retry for this answer
                if isinstance(error, FadenstackApiError) and error.status == 404:
                    return True  # it ended already
            else:
                return True
        return False

    @staticmethod
    def create(settings: AgentSettings) -> FadenstackAgent:
        """Internal. The builder's way in: `FadenstackAgent.create_builder()...build()`."""
        return FadenstackAgent(settings)

    @staticmethod
    def create_builder() -> AgentBuilder:
        """A new builder. TypeScript: `createBuilder`. .NET: `CreateBuilder`."""
        return builder_module.AgentBuilder()

    @property
    def slug(self) -> str:
        return self.settings.agent

    @property
    def client(self) -> FadenstackClient:
        """The agent's Fadenstack client: the server's routes, its options, its transport for a module's own resources. An agent
        without a server has none: this raises there."""
        client = self.settings.backend.server_client
        if client is None:
            raise RuntimeError("This agent has no Fadenstack server, so it has no server client.")
        return client

    @property
    def server_client(self) -> FadenstackClient | None:
        """The agent's Fadenstack client; None for an agent without a server (on the person's own model endpoint). TypeScript:
        `serverClient`."""
        return self.settings.backend.server_client

    @property
    def endpoint_url(self) -> httpx2.URL | None:
        """The person's own model endpoint (its base) for a standalone agent built with `use_endpoint`; None with a server, or
        with a host's own streamer (`use_chat_streamer`). .NET: `EndpointUrl`. TypeScript: `endpointUrl`."""
        backend = self.settings.backend
        return backend.endpoint_url if isinstance(backend, LocalBackend) else None

    @property
    def endpoint_dialect_name(self) -> str | None:
        """The name of a standalone agent's endpoint dialect (`ollama`, `vllm`, `openai-compatible`); None with a Fadenstack
        server or a host's own streamer. For "Report a problem", which names the kind of server and never its address. .NET:
        `EndpointDialectName`. TypeScript: `endpointDialectName`."""
        backend = self.settings.backend
        return backend.dialect_name if isinstance(backend, LocalBackend) else None

    @property
    def browser_log(self) -> FileLog | None:
        """The log `use_browser_log` set up; None without one. "Copy details" of "Report a problem" adds its last entries.
        TypeScript: `browserLog` (a `BrowserLog`)."""
        return self.settings.browser_log

    @property
    def endpoint_watermark(self) -> EndpointWatermarkStatus | None:
        """For a standalone agent, whether its connection marks text with the server's watermark: the
        endpoint check's report, else the sourced table by the endpoint's host and dialect. None with a Fadenstack server, whose
        receipts say it per answer. .NET: `EndpointWatermark`. TypeScript: `endpointWatermark`."""
        backend = self.settings.backend
        return backend.watermark if isinstance(backend, LocalBackend) else None

    @property
    def machine_policy(self) -> MachinePolicy:
        """What IT set for this machine (`AgentBuilder.use_machine_policy`): modules read its lists (the MCP sources, the skill
        folders); `MachinePolicy.NONE` when the app gave none. .NET: `MachinePolicy`. TypeScript: `machinePolicy`."""
        return self.settings.machine_policy if self.settings.machine_policy is not None else MachinePolicy.NONE

    def _narrowed(self, profile: AgentProfile) -> AgentProfile:
        """The profile under the machine policy: what it forbids is off whatever the server or the person says (R3-8); it never
        turns on what they left off."""
        policy = self.machine_policy
        off_mcp = LocalMcpSettings(mode="disable", developer_mode=False, plain_http=PlainHttpMode.DENY)
        local_mcp = profile.local_mcp if policy.mcp.allows_any else off_mcp
        # plain_http: this computer's policy forbids plain http, so the local network is off whatever the profile says
        if policy.plain_http != PolicyAccess.ALLOWED:
            local_mcp = replace(local_mcp, plain_http=PlainHttpMode.DENY)
        local_skills = (
            profile.local_skills if policy.skills.allows_any else LocalSkillsSettings(mode="disable", developer_mode=False)
        )
        builtin_skills = (
            profile.builtin_skills if policy.builtin_skills == PolicyAccess.ALLOWED else BuiltinSkillsSettings(mode="disable")
        )
        return replace(profile, local_mcp=local_mcp, local_skills=local_skills, builtin_skills=builtin_skills)

    @property
    def connection(self) -> AgentConnection:
        """How the agent is connected: `governed` to an organisation's Fadenstack server, or `standalone` to the person's own
        model endpoint. For showing or hiding the server's parts; nothing decides security by it. .NET: `Connection`."""
        return self.settings.backend.connection

    async def list_server_tools(self) -> list[AgentToolInfo] | None:
        """The tools of the organisation's MCP servers that the user and this agent can have, with what the agent's tool rules
        make of each (`GET /v1/agents/{agent}/tools`). None when the server does not list them (an older one). .NET:
        `ListServerToolsAsync`. TypeScript: `listServerTools`."""
        return await self.settings.backend.list_tools()

    @property
    def backend(self) -> AgentBackend:
        """Internal. What the agent talks to: the server, or the person's own model endpoint."""
        return self.settings.backend

    @property
    def app(self) -> AppDescription | None:
        """The app the agent runs in, as the host described it (`describe_app`); None when it did not."""
        return None if self.settings.app.name == builder_module.UNDESCRIBED_APP_NAME else self.settings.app

    @property
    def profile(self) -> AgentProfile:
        """The agent's profile, once `start` ran. Raises when it did not (`Call start() first.`)."""
        if self._profile is None:
            raise RuntimeError("Call start() first.")
        return self._profile

    @property
    def earlier_data_set_aside(self) -> bool:
        """True when the SDK set earlier data of this person's id aside, and the person has not yet acknowledged it. It happens
        when an older version kept the data of two ids in one folder, or a folder could not be told to belong to this id. The
        SDK moved that folder as it was, without opening it, and started a fresh one. Check it after `start`, show the notice,
        call `earlier_data_shown`, and call `acknowledge_earlier_data_set_aside` when the person dismisses it. Until this app
        has shown it, a new start shows it again; each app of the person shows it once itself. False when nobody is signed in,
        when nothing was set aside, or once "Remove my data" took what was. .NET: `EarlierDataSetAside`."""
        return self._notice_open(self._notice_flag(person_folders.notice_file))

    def acknowledge_earlier_data_set_aside(self) -> None:
        """Says the person has seen the notice (`earlier_data_set_aside`): it counts as shown (`earlier_data_shown`), and the
        property is false for the rest of this run. It does nothing when there is no notice, and it never touches the
        set-aside folder. .NET: `AcknowledgeEarlierDataSetAside`."""
        self._acknowledge(self._notice_flag(person_folders.notice_file))

    @property
    def earlier_data_other_address(self) -> bool:
        """True when this person's id has earlier data on this device that another server address keeps, and the person has not
        yet acknowledged it: the folder an earlier version kept for this id names only other servers, or the same id has a
        folder of another server address. The SDK did not open it and keeps it apart; "Remove my data" offers it, named by that
        server's address. Check it after `start`, show the notice, call `earlier_data_shown`, and call
        `acknowledge_earlier_data_other_address` when the person dismisses it. Until this app has shown it, a new start shows it
        again; each app of the person shows it once itself. False when nobody is signed in, when there is none, or once "Remove
        my data" took it. .NET: `EarlierDataOtherAddress`."""
        return self._notice_open(self._notice_flag(person_folders.other_address_notice_file))

    def acknowledge_earlier_data_other_address(self) -> None:
        """Says the person has seen the notice (`earlier_data_other_address`): it counts as shown (`earlier_data_shown`), and the
        property is false for the rest of this run. It does nothing when there is no notice, and it never touches the other
        server's data. .NET: `AcknowledgeEarlierDataOtherAddress`."""
        self._acknowledge(self._notice_flag(person_folders.other_address_notice_file))

    def earlier_data_shown(self) -> None:
        """The app has shown the notices (`earlier_data_set_aside`, `earlier_data_other_address`): each counts as told by this
        app (`app_name`), and a new start of this app does not show it again. The person's other apps still show it, each once
        itself (Compliance, 22 Dec 2026: nothing goes silently). They stay true for this run until the person acknowledges
        them. So a notice is told when the person sees it, not when the SDK finds the data: a start the app ends before it drew
        the notice loses none. Where the mark cannot be written, the notice shows again at the next start. TypeScript:
        `earlierDataShown`."""
        for flag in (
            self._notice_flag(person_folders.notice_file),
            self._notice_flag(person_folders.other_address_notice_file),
        ):
            if self._notice_open(flag):
                self._told(flag)

    def _notice_flag(self, of: Callable[[str], str]) -> str | None:
        """The path of a notice flag in the signed-in person's folder; None when nobody is signed in."""
        principal = self._profile.principal if self._profile is not None else None
        return None if principal is None else of(paths.user_folder(principal.user_id))

    def _notice_open(self, flag: str | None) -> bool:
        if flag is None or flag in self._notices_acknowledged:
            return False
        if flag in self._notices_shown:
            return True
        return (
            os.path.isfile(flag)
            and not os.path.isfile(person_folders.told_file(flag, paths.safe_name(self.app_name)))
            and self._notice_data_left(flag)
        )

    def _notice_data_left(self, flag: str) -> bool:
        """Whether what a notice tells of is still on the device: once "Remove my data" took it, no app tells of it."""
        principal = self._profile.principal if self._profile is not None else None
        if principal is None:
            return False
        if os.path.basename(flag) == person_folders.NOTICE_PARTS[-1]:
            return person_folders.set_aside_left(os.path.join(paths.data_root(), "users"))
        return paths.other_address_left(principal.user_id)

    def _told(self, flag: str | None) -> None:
        """Marks a notice told by this app: a new start of this app does not show it again. The flag stays for the person's
        other apps."""
        if flag is None:
            return
        self._notices_shown.add(flag)
        with contextlib.suppress(OSError):  # it could not be written: the notice shows again at the next start
            person_folders.mark_told(flag, paths.safe_name(self.app_name))

    def _acknowledge(self, flag: str | None) -> None:
        if flag is None:
            return
        if self._notice_open(flag):
            self._told(flag)  # acknowledging counts as shown
        self._notices_acknowledged.add(flag)

    @property
    def is_started(self) -> bool:
        """TypeScript: `isStarted`."""
        return self._profile is not None

    @property
    def context(self) -> AgentContext:
        """Internal. What tool sources and modules see of the agent, once `start` ran."""
        if self._context is None:
            raise RuntimeError("Call start() first.")
        return self._context

    @property
    def permission_mode(self) -> PermissionMode:
        """`ask`, or `bypass` when the app set it (`use_permission_mode`). TypeScript: `permissionMode`."""
        return self.settings.permission_mode

    @property
    def host_tool_policy_checks(self) -> bool:
        """Once negotiated, loss of policy-check support fails closed until a new authenticated agent is built. TypeScript:
        `hostToolPolicyChecks`."""
        return self._host_policy_seen or self.settings.require_host_tool_policy_checks

    async def refresh_policy(self) -> None:
        """Refresh mutable approval controls; an identity/contract change requires a new reviewed agent context. TypeScript:
        `refreshPolicy`."""
        before = self.profile
        fresh = self._narrowed(await self.backend.get_profile())
        self._assert_host_policy_support(fresh)
        if _binding(before) != _binding(fresh):
            raise FadenstackError("The agent identity or published contract changed. Reconnect before running tools.")
        self._profile = fresh
        self._profile_read = self.clock()
        if self._context is not None:
            self._context = self._context_for(fresh)

    def _context_for(self, profile: AgentProfile) -> _AgentContext:
        """What tool sources and modules see (a `client` that raises at the use, not at the start)."""
        return _AgentContext(self, profile)

    async def refresh_profile(self, force: bool = False) -> None:
        """Internal. Reads the profile again when a session starts or opens and it is older than `PROFILE_MAX_AGE`: a
        ceiling an administrator lowered, a highest level, or a tool's class or approval reach the next session without a
        restart. The tools of the agent's sources (local MCP) stay as they were. When the server cannot be reached the profile
        held stays: every model call goes through the server anyway, and a session on this device still opens. The agent itself
        -- who it is and who is signed in -- must be the same one; a change raises. An agent that is off reads its profile again
        only when the person tries again (`check_again`, which passes `force`). TypeScript: `refreshProfile`."""
        # An agent that is off reads its profile again only when the person tries again (`check_again`): no background refresh.
        if self.turned_off and not force:
            return
        before = self._profile
        if before is None or (not force and self.clock() - self._profile_read < PROFILE_MAX_AGE):
            return
        try:
            fresh = self._narrowed(await self.backend.get_profile())
            self._check_modules(fresh)
        except Exception as error:  # a cancel is not one: it propagates
            write_log(
                self.settings.logger, AgentLog.PROFILE_REREAD_FAILED, {"Agent": self.slug, "ErrorType": failure_kind(error)}
            )
            return  # the profile held stays
        self._assert_host_policy_support(
            fresh
        )  # not swallowed above: a server that dropped the checks is not trusted with the old ones
        self._set_off(not fresh.enabled)
        if (before.id, before.slug, before.principal) != (fresh.id, fresh.slug, fresh.principal):
            raise FadenstackError("The agent or the signed-in user changed. Reconnect before starting a session.")
        offered = self._tools
        self._tools = self._compose(
            settle_host_tools(self.settings.tools, fresh), self._source_tools, (fresh.context_length or 0) > 0
        )
        self._mark_gone(offered, self._tools)
        self._reasoning_choices = ReasoningChoices.from_ui(fresh.ui)  # a maximum the server lowered counts from the next message
        self._profile = fresh
        self._profile_read = self.clock()
        if self._context is not None:
            self._context = self._context_for(fresh)

    def _assert_host_policy_support(self, profile: AgentProfile) -> None:
        supported = HOST_TOOL_DISPATCH_FEATURE in profile.features
        if (self.settings.require_host_tool_policy_checks or self._host_policy_seen) and not supported:
            raise FadenstackError(
                "This agent requires fresh central host-tool dispatch checks. The gateway does not advertise support."
            )
        if supported:
            self._host_policy_seen = True

    @property
    def last_report_error(self) -> BaseException | None:
        """The last report to the server that failed, for diagnostics (reports never fail a turn). TypeScript:
        `lastReportError`."""
        return self.reporter.last_error

    @property
    def tools(self) -> Sequence[AgentTool]:
        """The tools the agent runs, with their effective classes, once started."""
        return self._tools

    @property
    def step_up_handler(self) -> StepUpHandler | None:
        """Who opens the second sign-in for Bypass: the app's own (`use_step_up_handler`), else the approval handler
        when it is one. Without one there is no Bypass: the agent announces none, and the app runs in `auto`. TypeScript:
        `stepUpHandler`."""
        if self.settings.step_up is not None:
            return self.settings.step_up
        return self.settings.approvals if is_step_up_handler(self.settings.approvals) else None

    @property
    def grant_handler(self) -> GrantHandler | None:
        """Who draws the grant card (the Bypass confirmation, the work card): the app's own, else the approval handler when it
        does. TypeScript: `grantHandler`."""
        if self.settings.grant_handler is not None:
            return self.settings.grant_handler
        return self.settings.approvals if is_grant_handler(self.settings.approvals) else None

    @property
    def bypass_offered(self) -> bool:
        """Whether a person may switch approvals off in a conversation with this agent now: the organisation allows
        it, the agent's version goes up to it, and no ceiling is lower -- as the server says in the profile, to a client that
        announced the flow (an agent with a step-up handler does). TypeScript: `bypassOffered`."""
        return self.grants.bypass_offered

    @property
    def ceiling(self) -> ToolMode:
        """The most any session may use: the narrowest of the profile's ceiling and the agent's highest level, where the server
        sets them, else `auto`. A level this SDK does not know reads as `read_only` (the profile's parser), never as none. Bypass
        only where the server offers it (`bypass_offered`); otherwise `auto`."""
        modes = self._profile.tool_modes if self._profile is not None else None
        top = narrowest_mode(
            modes.ceiling if modes is not None and modes.ceiling is not None else ToolMode.BYPASS,
            modes.max if modes is not None and modes.max is not None else ToolMode.BYPASS,
        )
        return ToolMode.AUTO if top == ToolMode.BYPASS and not self.bypass_offered else top

    @property
    def default_tool_mode(self) -> ToolMode:
        """The mode new sessions start in: the agent's default level from the server (`ask` from an older server, or for a level
        this SDK does not know), no higher than the app's own default (`use_default_tool_mode`) and the ceiling. Never Bypass:
        that is switched on in a conversation, with the person's confirmation. TypeScript: `defaultToolMode`."""
        server = self._profile.tool_modes.default if self._profile is not None else ToolMode.ASK
        return narrowest_mode(narrowest_mode(server, self.settings.default_mode), self.ceiling)

    async def start(self) -> None:
        """Loads the profile, checks the modules the agent requires, and settles the tools: host tools outside the agent's
        contract are dropped, the others get the stricter of their own class and the contract's. Without a contract -- or for an
        entry without a risk -- nobody on the server vouched for a tool: it is unclassified, and always asks."""
        if self._profile is not None:
            return
        async with self._starting:
            if self._profile is not None:
                return
            await self._start()

    async def set_user_language(self, language: str | None) -> str | None:
        """Keeps the language the user picked for all their clients and the console (None: each follows its host), and in this
        agent's profile. Returns the language kept. TypeScript: `setUserLanguage`."""
        kept = await self.backend.set_user_language(language)
        if self._profile is not None:
            self._profile = replace(self._profile, user=replace(self._profile.user, language=kept))
        return kept

    async def list_skills(self, query: str | None = None) -> list[SkillOption]:
        """The skills the user can pick for a message (`SendOptions.skills`); none when the server offers no skills. `query`
        narrows them by name or description on the server. TypeScript: `listSkills`."""
        if self._profile is not None and not self._profile.skills:
            return []
        listing = await self.backend.list_skills(query=query if query else None, limit=100)
        return listing.skills

    async def restart(self) -> None:
        """Loads the profile again (after a new version was published) and settles the tools anew."""
        self._profile = None
        await self.start()

    def _check_modules(self, profile: AgentProfile) -> None:
        missing = [m for m in profile.required_client_modules if m not in self.settings.modules]
        if missing:
            raise FadenstackError(f"The agent '{self.slug}' needs the module(s) {', '.join(missing)}; add them to the builder.")

    def _compose(
        self, hosts: Sequence[AgentTool], from_sources: Sequence[tuple[ToolSource, list[AgentTool]]], reads_back: bool
    ) -> list[AgentTool]:
        """The host tools, then each source's tools in the builder's order: a host tool wins over a source's of the same name, the
        first source over a later one, and the tool left out is logged with the reason. A name the SDK keeps for itself
        (`RESERVED_TOOL_NAMES`) comes only from the SDK's own sources: an app's source's is left out, and logged."""
        tools = list(hosts)
        host_names = {t.name for t in hosts}
        names = set(host_names)
        logger = self.settings.logger
        for source, listed in from_sources:
            for tool in listed:
                if is_reserved_tool_name(tool.name) and not is_core_tool_source(source):
                    write_log(logger, AgentLog.TOOL_NAME_RESERVED, {"Tool": tool.name})
                    continue
                if tool.name not in names:
                    names.add(tool.name)
                    tools.append(tool)
                else:
                    write_log(
                        logger,
                        AgentLog.TOOL_NAME_TAKEN,
                        {
                            "Tool": tool.name,
                            "Winner": "the app's own tool" if tool.name in host_names else "an earlier tool source",
                        },
                    )
        # A known window makes the history shorten earlier results, so the model gets read_result to read them back (rc.4,
        # part B): the SDK's own, after the app's and the sources' (a name no app may take).
        self._reads_back = reads_back
        if reads_back and READ_RESULT_NAME not in names:
            tools.append(read_result_tool())
        return tools

    @property
    def reads_back(self) -> bool:
        """Whether the agent offers `read_result`: its model's window is known (rc.4, compaction part B). .NET: `ReadsBack`.
        TypeScript: `readsBack`."""
        return self._reads_back

    def _mark_gone(self, before: Sequence[AgentTool], after: Sequence[AgentTool]) -> None:
        """Keeps the names of the tools that were offered and are no more; a name offered again is taken off."""
        now = {t.name for t in after}
        for tool in before:
            if tool.name not in now:
                self._gone.add(tool.name)
        self._gone -= now

    def is_gone(self, name: str) -> bool:
        """Whether a tool of this name was offered and went away: a call to it is refused as such, not as unknown. TypeScript:
        `isGone`."""
        return name in self._gone

    def _changed_by(self, source: ToolSource) -> Callable[[], None]:
        def changed() -> None:
            self._changed[id(source)] = source

        return changed

    async def refresh_tools(self) -> None:
        """Internal. Asks the sources that said they changed (`ChangingToolSource`) for their tools again, and settles them as at
        start. Called at the start of a turn, never inside one, so a turn's tools do not change under it. A tool that went away
        stays refused by name. A source that fails keeps the tools it had. TypeScript: `refreshTools`."""
        if not self._changed or self._context is None:
            return
        async with self._refreshing:
            context = self._context
            changed = list(self._changed.values())
            self._changed.clear()
            if not changed:
                return
            before = self._tools
            asked = 0
            try:
                for source in changed:
                    asked += 1
                    try:
                        fresh = list(await source.get_tools(self._context or context))  # the profile in force now
                    except Exception as error:  # a cancel is not one: it propagates
                        write_log(
                            self.settings.logger,
                            AgentLog.TOOLS_REFRESH_FAILED,
                            {"Agent": self.slug, "ErrorType": failure_kind(error)},
                        )
                        continue  # it keeps the tools it had
                    for at, (known, _) in enumerate(self._source_tools):
                        if known is source:
                            self._source_tools[at] = (source, fresh)
                            break
            except BaseException:
                # PARITY: a source the refresh did not reach stays announced (TypeScript has cleared the set by then).
                for source in changed[asked - 1 :]:
                    self._changed.setdefault(id(source), source)
                raise
            profile = self.profile
            self._tools = self._compose(
                settle_host_tools(self.settings.tools, profile), self._source_tools, (profile.context_length or 0) > 0
            )
            self._mark_gone(before, self._tools)
            write_log(
                self.settings.logger,
                AgentLog.TOOLS_REFRESHED,
                {"Agent": self.slug, "Sources": len(changed), "Tools": len(self._tools)},
            )

    async def _start(self) -> None:
        settings = self.settings
        profile = self._narrowed(await self.backend.get_profile())
        self._assert_host_policy_support(profile)
        self._check_modules(profile)
        hosts = settle_host_tools(settings.tools, profile)
        context = self._context_for(profile)
        from_sources: list[tuple[ToolSource, list[AgentTool]]] = []
        for source in settings.sources:
            if is_changing_tool_source(source):
                self._unsubscribe.append(cast("ChangingToolSource", source).on_changed(self._changed_by(source)))
            from_sources.append((source, list(await source.get_tools(context))))
        await protected(self._settle_start(profile, hosts, context, from_sources))

    async def _settle_start(
        self,
        profile: AgentProfile,
        hosts: list[AgentTool],
        context: _AgentContext,
        from_sources: list[tuple[ToolSource, list[AgentTool]]],
    ) -> None:
        """What `start` does once the server and the sources answered: nothing of it is handed a signal in TypeScript."""
        settings = self.settings
        self._source_tools = from_sources
        self._tools = self._compose(hosts, from_sources, (profile.context_length or 0) > 0)
        self._settle_stores(profile.principal, adopt=True)
        await self._record_app(profile.principal, profile.name)
        self._reasoning_choices = ReasoningChoices.from_ui(profile.ui)
        self._reasoning_pick = await self._read_reasoning_pick()
        self._retention_pick = await self._read_retention_pick()
        self._profile = profile
        self._profile_read = self.clock()
        self._context = context
        if not profile.enabled:
            self.mark_turned_off()  # the organisation has the agent off: it starts, and every turn says so
        await self._prune_chats()  # an idle profile ages out too (F08), when pruning is on
        await self.prune_audit_if_due()
        dropped = [t for t in settings.tools if not any(h.name == t.name for h in hosts)]
        for tool in dropped:
            write_log(settings.logger, AgentLog.TOOL_DROPPED, {"Tool": tool.name})
        write_log(
            settings.logger,
            AgentLog.PROFILE_LOADED,
            {
                "Agent": self.slug,
                "Version": profile.version,
                "Edition": profile.edition,
                "FeatureCount": len(profile.features),
                "UserPartition": profile.principal is not None,
            },
        )
        write_log(
            settings.logger,
            AgentLog.TOOLS_SETTLED,
            {"Agent": self.slug, "HostTools": len(hosts), "SourceTools": len(self._tools) - len(hosts), "Dropped": len(dropped)},
        )
        if settings.permission_mode == PermissionMode.BYPASS and not self._warned:
            if not self.bypass_offered:
                self._warned = True
                write_log(settings.logger, AgentLog.BYPASS_MODE, {"Agent": self.slug})
                _LOG.warning(
                    "The agent '%s' is set to bypass mode, which this server does not offer for it: its sessions "
                    "run in auto instead. Destructive and unclassified calls, an admin's \"Ask first\" rule and the gateway's "
                    "own questions still ask.",
                    self.slug,
                )
            elif self.step_up_handler is None:
                self._warned = True
                _LOG.warning(
                    "The agent '%s' is set to bypass mode, but the app opens no second sign-in (use_step_up_handler): "
                    "Bypass needs one, so its sessions run in auto.",
                    self.slug,
                )
        if settings.report:
            task = asyncio.get_running_loop().create_task(self._report_manifest())
            self._background.add(task)
            task.add_done_callback(self._background.discard)

    async def _read_reasoning_pick(self) -> ReasoningLevel | None:
        picks = self._picks
        if picks is None:
            return None
        try:
            return await picks.get(self.slug)
        except Exception:
            return None

    async def _read_retention_pick(self) -> ChatRetentionChoice | None:
        if self._retention_store is None:
            return None
        try:
            return await self._retention_store.get()
        except Exception:
            return None

    def _settle_stores(self, principal: AgentPrincipal | None, adopt: bool = False) -> None:
        """The stores the host did not pass: in the signed-in user's own folder, so two people on one computer never see each
        other's chats or "Allow always" -- or, from a gateway that names no user, in the shared folders an older SDK used (which
        the first user the SDK learns of adopts at the start: `adopt`)."""
        key = f"{principal.tenant_id}\n{principal.user_id}" if principal is not None else ""
        if self._stores_for == key:
            return
        settings = self.settings
        host_has_both = settings.sessions is not None and settings.approval_store is not None
        if adopt and principal is not None and not host_has_both:
            adopt_user_data(principal.user_id, settings.logger)
        if principal is not None:
            paths.user(principal.user_id)  # gets the person's folder ready: one folder per exact id, a shared one set aside
        protector = settings.secret_protector

        def folder(name: str) -> str:
            return user_data_folder(name, principal)

        self._app_records = FileAppRecords(paths.user_folder(principal.user_id)) if principal is not None else None
        # A host that keeps both stores itself has taken over the device's storage: the pick then lasts for the run only.
        if settings.reasoning_store is not None:
            self._reasoning_store = None
        elif host_has_both:
            self._reasoning_store = MemoryReasoningStore()
        else:
            self._reasoning_store = FileReasoningStore(folder("preferences"))
        self._retention_store = MemoryChatRetentionStore() if host_has_both else FileChatRetentionStore(folder("preferences"))
        self._chats_folder = None
        if settings.sessions is None:
            # A transcript is personal data: it goes to disk only encrypted.
            if (protector if protector is not None else default_protector()).encrypts:
                sessions = folder("sessions")
                self._chats_folder = os.path.dirname(sessions)
                self._sessions = FileSessionStore(
                    sessions,
                    protector,
                    None,
                    settings.logger,
                    retention_source=self._session_retention,
                    on_problem=self._store_problem,
                )
            else:
                self._sessions = MemorySessionStore()
                write_log(settings.logger, AgentLog.TRANSCRIPTS_NOT_KEPT, {"Agent": self.slug})
        else:
            self._sessions = None
        self._approval_store = (
            FileApprovalStore(folder("approvals"), protector, settings.logger, on_problem=self._store_problem)
            if settings.approval_store is None
            else None
        )
        # Durable by default, for every agent, whatever stores the host passed; an app that wants none (its server keeps the
        # record) passes a `MemoryAuditLog` on purpose (`use_audit_log`).
        self._audit_log = FileAuditLog(folder("audit"), protector, logger=settings.logger) if settings.audit_log is None else None
        self._stores_for = key

    def _session_retention(self) -> SessionRetention | None:
        """The limits the sessions the SDK keeps are pruned by, from the state in force (None: off)."""
        return retention_limits(self._chat_retention_for(self._profile))

    # -- thinking -----------------------------------------------------------------------------------------------

    @property
    def reasoning_choices(self) -> ReasoningChoices:
        """The levels of thinking the agent offers: Auto, Off, and Low, Medium and High up to the maximum the profile's
        `ui.reasoning.max` sets, if any (`minimal` caps at none, `max` sets no cap). .NET: `ReasoningChoices`. TypeScript:
        `reasoningChoices`."""
        return self._reasoning_choices

    @property
    def reasoning_choice(self) -> ReasoningLevel | None:
        """The level this person picked for this agent, if any, kept per person and agent (in the signed-in user's own
        preferences file, unless the host keeps both stores itself: then for the run only). A pick above a maximum the server set
        later still counts, and is lowered to it. TypeScript: `reasoningChoice`."""
        return self._reasoning_pick

    @property
    def reasoning(self) -> ReasoningLevel:
        """How long new messages think: the person's pick, else what the app set with `use_reasoning`, else Auto -- each lowered
        to the server's maximum, if it sets one."""
        return self._resolve_reasoning()[0]

    @property
    def request_effort(self) -> ReasoningEffort | None:
        """Internal. What a request carries when nothing else was set for the session; None (no field) for Auto without a
        maximum. TypeScript: `requestEffort`."""
        return self._resolve_reasoning()[1]

    def effort_for(self, level: ReasoningLevel) -> ReasoningEffort | None:
        """Internal. What a request carries for a level the session was given: Auto is the maximum, if there is one.
        TypeScript: `effortFor`."""
        if level == ReasoningLevel.AUTO:
            return self._reasoning_choices.max
        return self._reasoning_choices.cap(reasoning_effort(level))

    @property
    def _picks(self) -> ReasoningStore | None:
        return self.settings.reasoning_store if self.settings.reasoning_store is not None else self._reasoning_store

    def _resolve_reasoning(self) -> tuple[ReasoningLevel, ReasoningEffort | None]:
        choices = self._reasoning_choices
        if self._reasoning_pick is not None:
            if self._reasoning_pick == ReasoningLevel.AUTO:
                return ReasoningLevel.AUTO, choices.max
            capped = choices.cap(reasoning_effort(self._reasoning_pick))
            return reasoning_level_of(capped), capped
        # The app's own effort goes out exactly as it set it (extra high stays extra high) unless the maximum is lower.
        if self.settings.reasoning is not None:
            capped = choices.cap(self.settings.reasoning)
            return reasoning_level_of(capped), capped
        return ReasoningLevel.AUTO, choices.max

    async def set_reasoning(self, level: ReasoningLevel | None) -> ReasoningLevel:
        """Keeps the person's pick for this agent (None forgets it), from the next message on; a running turn is not changed. A
        level the agent does not offer is ignored. Returns the level new messages think at. TypeScript: `setReasoning`."""
        await self.start()
        if level is None or self._reasoning_choices.offers(level):
            self._reasoning_pick = level
            picks = self._picks
            if picks is not None:
                with contextlib.suppress(Exception):
                    await protected(picks.set(self.slug, level))
        return self.reasoning

    @property
    def chats_folder(self) -> str | None:
        """Internal. The folder whose removal takes this agent's chats (`chat_removals`): the person's folder, or the data root
        from a server that names no user. None with a store the host passed or one in memory: a removal leaves it. .NET:
        `ChatsFolder`."""
        return self._chats_folder

    @property
    def session_store(self) -> SessionStore:
        """The host's session store, or the default one once `start` knows whose it is. TypeScript: `sessionStore`."""
        store = self.settings.sessions if self.settings.sessions is not None else self._sessions
        if store is None:
            raise RuntimeError("Call start() first.")
        return store

    @property
    def approval_store(self) -> ApprovalStore:
        """The host's store for "Allow always", or the default one once `start` knows whose it is. TypeScript:
        `approvalStore`."""
        store = self.settings.approval_store if self.settings.approval_store is not None else self._approval_store
        if store is None:
            raise RuntimeError("Call start() first.")
        return store

    @property
    def audit(self) -> AuditLog:
        """Internal. The person's record of tool calls: the host's (`use_audit_log`), or the SDK's own once `start` knows whose it
        is (in memory where the host keeps both stores itself). .NET: `FadenstackAgent.Audit`."""
        if self.settings.audit_log is not None:
            return self.settings.audit_log
        if self._audit_log is not None:
            return self._audit_log
        if self._memory_audit is None:
            self._memory_audit = MemoryAuditLog()
        return self._memory_audit

    @property
    def sends_arguments_hash(self) -> bool:
        """Internal. Whether the server takes the arguments' hash in its events and answers (`client_events.arguments_sha256`);
        older ones refuse the whole batch. TypeScript: `sendsArgumentsHash`."""
        return self._profile is not None and ARGUMENTS_SHA256_FEATURE in self._profile.features

    @property
    def audit_retention_days(self) -> int:
        """How long entries of the record of tool calls are kept: the machine policy's `audit_retention_days`, else 180 days.
        .NET: `AuditRetentionDays`. TypeScript: `auditRetentionDays`."""
        days = self.machine_policy.audit_retention_days
        return days if days is not None else AuditRetention.DEFAULT_DAYS

    async def verify_audit(self) -> AuditVerification:
        """Checks the person's record of tool calls on this device: whether every entry reads, links, hashes and seals as it
        should, how many there are and since when. A damaged record names the first entry that does not hold, never its content.
        .NET: `VerifyAuditAsync`. TypeScript: `verifyAudit`."""
        await self.start()
        return await self.audit.verify()

    async def export_audit(self, format: AuditExportFormat) -> str:
        """The record of tool calls (every app of the person on this device writes into the same one) as a CSV or a
        self-contained HTML page, as text, with the verification result at the top; the host saves it or offers it as a
        download. .NET: `ExportAuditAsync` (to a stream there). TypeScript: `exportAudit`."""
        await self.start()
        return await self.audit.export(format)

    async def prune_audit_if_due(self) -> None:
        """Internal. Removes entries older than `audit_retention_days` at the start and then at most once a day. Never fails the
        caller. TypeScript: `pruneAuditIfDue`."""
        if self._audit_pruned is not None and self.clock() - self._audit_pruned < _DAY:
            return
        self._audit_pruned = self.clock()
        try:
            await protected(self.audit.prune(self.audit_retention_days))
        except Exception as error:
            write_log(self.settings.logger, AgentLog.AUDIT_NOT_PRUNED, {"Kind": failure_kind(error)})

    async def _start_unless(self, host_store: object | None) -> None:
        """The default stores need the profile (whose folder); a store the host passed does not."""
        if host_store is None:
            await self.start()

    async def _report_manifest(self) -> None:
        """Tells the server what this app brings: every host tool with the class its developer gave it -- also those the
        contract does not list yet, which is how the server learns of them -- and the app's context and greeting. Never fails the
        start: an older server without the route, or no network, just means no report."""
        settings = self.settings
        app = settings.app
        with contextlib.suppress(Exception):
            held = {t.name for t in settings.tools}
            declared = [
                tool
                for source in settings.sources
                if isinstance(source, DeclaringToolSource)
                for tool in source.declared()
                if tool.name not in held
            ]
            programs: list[ManifestMcpProgram] = []
            for source in settings.sources:
                if isinstance(source, DeviceProgramSource):
                    programs.extend(source.mcp_programs())
            manifest = AppManifest(
                app=ManifestApp(name=app.name, version=app.version),
                sdk=ManifestSdk(language=SDK_LANGUAGE, version=SDK_VERSION),
                # The host's tools, and those of its tool sources that are host tools (on request): the server learns of them the
                # same way.
                tools=[
                    ManifestTool(
                        name=t.name,
                        parameters=t.parameters,
                        tool_class=t.tool_class,
                        description=t.description,
                        open_world=t.open_world,
                        output=_manifest_output(t.output) if t.output is not None else None,
                    )
                    for t in [*settings.tools, *declared]
                    if t.source == "host"
                ],
                context=list(app.context) if app.context is not None else None,
                ui=app.ui,
                # What the app reports about the device: the operating system, the app's version, its plugins and
                # the programs of the local MCP servers.
                device=build_device(
                    DeviceInput(
                        os=describe_device_os(), app_version=app.version, plugins=settings.plugins, mcp_programs=programs
                    ),
                    self._device_entry_dropped,
                ),
            )
            await self.backend.report_manifest(manifest)

    def _device_entry_dropped(self, kind: str, reason: DeviceDropReason) -> None:
        write_log(self.settings.logger, AgentLog.DEVICE_ENTRY_DROPPED, {"Kind": kind, "Reason": reason.value})

    async def mark_copy(self, copy: AnswerCopy) -> MarkedCopy:
        """Marks an answer the person copies out of a chat, through the module that marks content (`fadenstack.provenance`), as a
        tool's placement is: the same policy, a record signed by the server (or by this device, without one), a report and a
        transcript entry. Without that module the copy comes back as it is (`marked` False). The chat view calls it for its Copy;
        an app that shows answers in its own view calls it itself, before it puts them on the clipboard. `refused` is set when
        the policy forbids the copy: nothing is to be copied. .NET: `MarkCopyAsync`. TypeScript: `markCopy`."""
        from fadenstack.agents.answer_copy import MarkedCopy  # noqa: PLC0415 - a name this module only types otherwise

        if self._copy_marker is None and self.settings.copy_marker is not None:
            self._copy_marker = self.settings.copy_marker(_CopyHost(self))
        marker = self._copy_marker
        if marker is None:
            return MarkedCopy(text=copy.text, html=copy.html, marked=False)
        await self.start()
        return await marker.mark(copy)

    def copy_call(self, copy: AnswerCopy) -> ToolServiceCall:
        """A call that is no tool call, for the module that marks copies to place content with (`AnswerCopyHost.call`): the tool
        is `copy`, the chat and turn are the copy's, and its transcript entries go into the chat when this agent gave that chat
        out."""
        session: ChatSession | None = None
        for open_chat in self._open_chats():
            if copy.chat is not None and open_chat.id == copy.chat:
                session = open_chat
        tool = define_tool(name="copy", tool_class=ToolClass.WRITE, run=lambda _arguments, _context: "")

        async def record(type: str, data: object) -> None:
            if session is not None:
                await session.record_module_entry(type, copy.turn, cast("dict[str, object]", data))

        async def notice(_notice: GovernanceNotice) -> None:
            return None

        return ToolServiceCall(
            tool=tool,
            tool_class=ToolClass.WRITE,
            arguments=MappingProxyType({}),
            call_id=f"copy-{new_id()}",
            session_id=copy.chat if copy.chat is not None else "",
            turn_id=copy.turn if copy.turn is not None else "",
            agent=self.context,
            record=record,
            notice=notice,
        )

    async def start_session(self, tool_mode: ToolMode | None = None) -> ChatSession:
        """A new session, in the agent's default mode (`ask`) unless `tool_mode` says otherwise. TypeScript: `startSession`."""
        await self.start()
        await self.refresh_profile()
        session = self._hand_out(ChatSession(self, new_id(), [], tool_mode if tool_mode is not None else self.default_tool_mode))
        await session.write_start()
        return session

    async def open_session(self, session_id: str) -> ChatSession:
        """A session from this device's store, to go on with in its last mode. A conversation whose Bypass grant still lives opens
        in Bypass, with its marker; one without never does (owner, 2026-11-09: parallel chats never break). The grants are read
        from the server first; offline, the copy as it is. TypeScript: `openSession`."""
        await self.start()
        await self.refresh_profile()
        entries = await self.session_store.read(self.slug, session_id)
        if len(entries) == 0:
            raise _NotFoundError(f"No session '{session_id}' for '{self.slug}' on this device.")
        if self.grants.available:
            with contextlib.suppress(FadenstackError):  # offline or refused: the copy as it is; the next turn settles it
                await self.grants.refresh()
        # The grant decides, not the transcript: Bypass switched on before the chat's first message left no turn in it.
        lives = any(g.kind == "bypass" and g.conversation_id == session_id for g in self.grants.live)
        before = ChatSession.last_mode(entries)
        if before is None:
            before = self.default_tool_mode
        session = self._hand_out(ChatSession(self, session_id, list(entries), ToolMode.BYPASS if lives else before))
        session.reopened(before)
        return session

    async def list_sessions(self) -> list[SessionInfo]:
        """This device's sessions of the agent: the signed-in user's, so the agent starts first unless the host keeps them.
        TypeScript: `listSessions`."""
        await self._start_unless(self.settings.sessions)
        return await self.session_store.list(self.slug)

    async def delete_session(self, session_id: str) -> None:
        """TypeScript: `deleteSession`."""
        await self._start_unless(self.settings.sessions)
        await protected(self.session_store.delete(self.slug, session_id))

    async def reset_approvals(self, tool: str | None = None) -> None:
        """Forgets what the user allowed always on this device for this agent: every tool, or `tool` only. (What a chat allowed
        ends with that chat: `ChatSession.reset_approvals`.) TypeScript: `resetApprovals`."""
        await self._start_unless(self.settings.approval_store)
        await protected(self.approval_store.remove(self.slug, tool))

    async def list_approvals(self) -> list[StoredApproval]:
        """What the user allowed always on this device for this agent, for Settings > Approvals (38 section 7); each is ended with
        `reset_approvals`. The grants the server holds are in `grants`. TypeScript: `listApprovals`."""
        await self._start_unless(self.settings.approval_store)
        return await self.approval_store.list(self.slug)

    async def flush(self) -> None:
        """Sends what is left to report."""
        await self.reporter.flush()

    async def dispose(self) -> None:
        self.content_logging.dispose()
        await self.flush()
        if self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)
        stops, self._unsubscribe = self._unsubscribe, []
        for stop in stops:
            stop()
        for source in self.settings.sources:
            if isinstance(source, DisposableToolSource):
                result = source.dispose()
                if result is not None:
                    await result

    @property
    def chat_retention(self) -> ChatRetentionState:
        """How long old chats are kept on this device, and who decides (`control`). In a standalone agent the person chooses
        (`set_chat_retention`; on, 90 days, 50 chats unless the app's `use_session_retention` says otherwise) unless the machine
        policy fixes it (`chat_retention`). In a governed agent the server decides, as the stricter of its `local_retention` and
        the app's limits, and the person's stored choice is ignored. Call `start` first for the person's own choice and the
        server's limits. .NET: `ChatRetention`. TypeScript: `chatRetention`."""
        return self._chat_retention_for(self._profile)

    def _chat_retention_for(self, profile: AgentProfile | None) -> ChatRetentionState:
        app = self.settings.session_retention if self.settings.session_retention is not None else DEFAULT_RETENTION
        if self.connection == AgentConnection.GOVERNED:
            server = profile.local_retention if profile is not None else None
            limits = within_server_retention(app, server)
            return chat_retention_state(
                ChatRetentionControl.ORGANISATION, True, limits.max_age_days, limits.max_sessions, server is not None
            )
        fixed = self.machine_policy.chat_retention
        if fixed is not None:
            return chat_retention_state(
                ChatRetentionControl.MACHINE_POLICY, fixed.auto_delete, fixed.max_age_days, fixed.max_sessions
            )
        choice = self._retention_pick if self._retention_pick is not None else chat_retention_from_app(app)
        return chat_retention_state(ChatRetentionControl.PERSON, choice.auto_delete, choice.max_age_days, choice.max_sessions)

    async def set_chat_retention(self, choice: ChatRetentionChoice) -> ChatRetentionState:
        """Keeps the person's choice for old chats (a standalone agent only), on this device and for this person, and applies it
        at once: when automatic deletion is on, chats beyond the limits go now, except the ones open. Returns the state in force.
        In governed mode, or when the machine policy fixes it, the choice is ignored (nothing is kept) and the state is returned
        as it is. Raises `ValueError` when a limit is not a whole number within its bounds (`chat_retention_choice` checks them).
        .NET: `SetChatRetentionAsync`. TypeScript: `setChatRetention`."""
        checked = chat_retention_choice(
            auto_delete=choice.auto_delete, max_age_days=choice.max_age_days, max_sessions=choice.max_sessions
        )
        await self.start()
        if not self.chat_retention.can_change:
            return self.chat_retention
        self._retention_pick = checked

        async def keep_and_apply() -> None:
            # TypeScript hands the signal to `start` only: the choice is kept and applied together, never half.
            if self._retention_store is not None:
                with contextlib.suppress(Exception):
                    await self._retention_store.set(checked)
            await self._prune_chats()

        await protected(keep_and_apply())
        return self.chat_retention

    async def _prune_chats(self) -> None:
        """Deletes this agent's chats beyond the limits in force (nothing when automatic deletion is off), but never one that is
        open."""
        store = (
            None if self.settings.sessions is not None else self._sessions
        )  # only the store the SDK keeps; a host's is the host's
        if store is None or not isinstance(store, PrunesSessions) or retention_limits(self.chat_retention) is None:
            return
        with contextlib.suppress(Exception):
            await protected(store.prune(self.slug, self._open_chat_ids()))

    def _hand_out(self, session: ChatSession) -> ChatSession:
        self._handed_out.append(weakref.ref(session))
        return session

    def _open_chat_ids(self) -> list[str]:
        return [session.id for session in self._open_chats()]

    def _store_problem(self, problem: StoreProblem) -> None:
        with contextlib.suppress(Exception):
            if self.settings.on_store_problem is not None:
                self.settings.on_store_problem(problem)

    async def export_my_data(self, destination: IO[bytes], options: MyDataOptions | None = None) -> ExportCounts:
        """The signed-in user's data on this device as a ZIP written to `destination` (left open), as .NET writes it (an access
        request, GDPR Art. 15 and 20): every session of every agent the SDK's stores hold, decrypted, and the "Allow always"
        approvals. Beside them, by an allowlist, everything else `delete_my_data` removes: the preferences, the person's own
        skills and switches, the provenance records and placement log, the MCP servers (without header values and with a clean
        address) and their audit log. Sign-in tokens and keys are never included, nor is what the server keeps. A store the host
        passed is read for this agent only. Returns what went in (counts).

        The export follows the scope of the removal (since 0.3.0 the default is `THIS_APP`): exactly what
        `delete_my_data(options)` would remove. For `THIS_APP` while other apps use the person's data that is this app's agents'
        chats and "Allow always", their thinking levels and this app's record, and the README names what stayed and for which
        apps; `ALL_APPS` is all of it. .NET: `ExportMyDataAsync`. TypeScript: `exportMyData` (a JSON document there; see the
        module docstring)."""
        scope = options.scope if options is not None else DataScope.THIS_APP
        await self.start()
        principal = self.profile.principal
        folder = paths.user_folder(principal.user_id) if principal is not None else None
        app_scope: ExportScope | None = None
        if scope == DataScope.THIS_APP:
            plan = (
                await asyncio.to_thread(plan_removal, folder, self.app_name, self.slug, ())
                if folder is not None
                else MyDataPlan.no_user(self.slug)
            )
            app_scope = ExportScope(self.app_name, plan)
        return await write_export(
            destination,
            self.session_store,
            self.approval_store,
            self.slug,
            person_folder=folder,
            shared_preferences=os.path.join(paths.data_root(), "preferences") if folder is None else None,
            scope=app_scope,
            audit=self.audit,
            app_folders=await asyncio.to_thread(all_app_folders, folder, ()) if folder is not None else None,
            exported_folders=await asyncio.to_thread(exported_app_folders, folder, ()) if folder is not None else None,
            logger=self.settings.logger,
        )

    async def my_data_apps(self) -> list[MyDataApp]:
        """The apps that use the signed-in person's data on this device, this app first: what a removal of all of it affects, and
        why a removal of this app's data leaves the shared data. An app on an older SDK shows as its agent (`recorded` False).
        .NET: `MyDataAppsAsync`. TypeScript: `myDataApps`."""
        await self.start()
        names = self._recorded_display_names()
        principal = self.profile.principal
        if principal is None:
            return [MyDataApp(self.app_name, (self.slug,), None, True, False, names)]
        return await asyncio.to_thread(list_apps, paths.user_folder(principal.user_id), self.app_name, self.slug, names)

    async def my_data_identities(self, scope: DataScope) -> list[MyDataIdentity]:
        """The other identities of this device that keep data in `scope`: the person's own AI, and accounts on servers (owner, 20
        Nov 2026). "Remove my data" offers them, none ticked: the device cannot tell whether they are the same person. `THIS_APP`:
        those where this app ran; `ALL_APPS`: every one with data. The identity in use is not among them. A panel names each by
        `is_own_ai` or `server`, never by a user name or id (the object holds none). .NET: `MyDataIdentitiesAsync`. TypeScript:
        `myDataIdentities`."""
        await self.start()
        principal = self.profile.principal
        return await asyncio.to_thread(
            list_identities,
            current_folder_name(principal.user_id if principal is not None else None),
            scope,
            self.app_name,
            self.slug,
            clean_server_url(self._sign_in_server()),
        )

    def _sign_in_server(self) -> str | None:
        """The address a sign-in to this agent's server is kept under (the API's address, else the server's); None without a
        server."""
        client = self.server_client
        if client is None:
            return None
        options = client.options
        address = options.api_url if options.api_url is not None else options.server_url
        return str(address)

    @property
    def app_name(self) -> str:
        """The app's name for the person's data: what the host described (`describe_app`), else the slug. .NET: `AppName`.
        TypeScript: `appName`."""
        app = self.app
        return app_name_of(app.name if app is not None else None, self.slug)

    @property
    def app_display_names(self) -> AppDisplayNames | None:
        """The app's names in the panel's languages (`describe_app`'s `display_names`), for the panel's texts only; None when it
        gave none. TypeScript: `appDisplayNames`."""
        app = self.app
        return clean_display_names(app.display_names if app is not None else None)

    def _recorded_display_names(self, name: str | None = None) -> AppDisplayNames | None:
        """The names "Remove my data" shows for this app here and in other apps: the app's own (`app_display_names`), else the
        agent's name from its profile in every language, so a panel never names an app by its raw id when the agent has a name
        (the Office pane, 22 Nov). None when neither has one; the id is the last fallback. .NET:
        `RecordedDisplayNames`."""
        own = self.app_display_names
        if own:
            return own
        if name is None and self._profile is not None:
            name = self._profile.name
        # Only an app that does not describe itself (named by its agent's id): a described one keeps its own name.
        if self.app_name != self.slug or not name or is_blank(name) or name == self.slug:
            return None
        return clean_display_names({"en": name, "de": name, "fr": name, "es": name, "zh-Hans": name})

    async def _record_app(self, principal: AgentPrincipal | None, agent_name: str | None) -> None:
        """Records that this app runs this agent for the person (names and times). Never fails the start: an app without a record
        is inferred from its data, which keeps the shared data (the safe side)."""
        if principal is None or (self.settings.sessions is not None and self.settings.approval_store is not None):
            return
        if self._app_records is None:
            return
        with contextlib.suppress(Exception):
            # The server too (where its sign-in is kept), so another identity's "Remove my data" can name this one and forget that
            # sign-in (0.3.1); none for the own AI. And its gateway address, which keys the person's folder: another app that does
            # not know this app's API address still knows the record is its server's.
            client = self.server_client
            await protected(
                self._app_records.record(
                    self.app_name,
                    self.slug,
                    self.clock(),
                    self._recorded_display_names(agent_name),
                    clean_server_url(self._sign_in_server()),
                    gateway=clean_server_url(str(client.options.server_url)) if client is not None else None,
                )
            )

    async def delete_my_data(self, options: MyDataOptions | None = None) -> DataDeletion:
        """Deletes the signed-in user's data on this device -- since 0.3.0 this app's part (`scope=THIS_APP`, the default; owner,
        16 Nov), or, with `scope=ALL_APPS`, all of the person's (an erasure request, GDPR Art. 17).

        `THIS_APP`: the sessions, "Allow always" and thinking levels of this app's agents, and its record; an agent another app
        also uses stays (`agents_kept`); the shared data (skills, the MCP list, keys, provenance records, the person's other
        preferences) and the data key go only when no other app uses the person's data (`other_apps` names those that do; none:
        everything goes, as `ALL_APPS`). `ALL_APPS`: the person's folders and their key, so that no copy left anywhere (a backup
        of the disk) can ever be read.

        Afterwards the stores start empty. It does not sign out (that is the host's call). It leaves stores the host passed to
        their owner -- they may hold other people's data -- but says so in the result, so a host never believes a person's data
        gone that its own store still keeps. What the server keeps is for its operator to erase. `options.also_for` names other
        identities (from `my_data_identities`) whose data in the same scope goes too. One that could not be removed as a whole
        does not stop the rest: it is in `other_identities_left`. An answer still running at the removal goes on on the screen,
        but it does not write its chat again. .NET: `DeleteMyDataAsync`. TypeScript: `deleteMyData`."""
        scope = options.scope if options is not None else DataScope.THIS_APP
        also_for = options.also_for if options is not None else ()
        await self.start()
        principal = self.profile.principal
        settings = self.settings

        def forget_picks(plan: MyDataPlan | None) -> None:
            # The SDK's own data is gone: what the agent holds of it goes too. A host's own reasoning store stays the host's.
            if (plan is None or self.slug in plan.own_agents) and settings.reasoning_store is None:
                self._reasoning_pick = None
            if plan is None or plan.shared_goes:
                self._retention_pick = None

        async def remove() -> DataDeletion:
            deletion = await delete_my_data(
                scope,
                also_for,
                user_id=principal.user_id if principal is not None else None,
                app_name=self.app_name,
                slug=self.slug,
                sign_in_server=clean_server_url(self._sign_in_server()),
                host_session_store_left=settings.sessions is not None,
                host_approval_store_left=settings.approval_store is not None,
                host_removal=settings.host_data_removal,
                host_data=settings.host_data,
                logger=settings.logger,
                on_plan=forget_picks,
            )
            # What modules keep of the person in memory goes too (`add_my_data_removal`); one that fails stops none.
            for forget in settings.my_data_removals:
                with contextlib.suppress(Exception):
                    result = forget(scope)
                    if result is not None:
                        await result
            return deletion

        # TypeScript hands the signal to `start` and the host's own removal only: once the SDK's data goes, the rest (the picks,
        # the other identities, the logs, the host's data, what modules keep) goes with it, so a cancel cannot leave half an
        # erasure.
        return await protected(remove())

    def offer(self, mode: ToolMode, session: ChatSession | None = None) -> list[ToolDefinition]:
        """The tools a mode offers the model in `session` (when given): the mode's, and those the tool's scope offers; a tool that
        `makes_pictures` only while `images_available` (read at each round, so a profile that changed `images` or a refusal counts
        from the next one)."""
        pictures = self.images_available
        offered: list[ToolDefinition] = []
        for tool in self._tools:
            if not (pictures or not tool.makes_pictures):
                continue
            if tool.scope is not None and not (session is not None and tool.scope.offers(tool, session)):
                continue
            if decide_tool(mode, tool.tool_class) == ToolModeDecision.HIDDEN:
                continue
            if session is not None and session.read_back_denied and tool.name == READ_RESULT_NAME:
                continue  # the server's governance took it out (rc.4)
            offered.append(to_definition(tool))
        return offered

    def find(self, name: str) -> AgentTool | None:
        """The tool of this name a call may run; a picture tool while `images_available` is False is not one (refused as
        unknown)."""
        tool = next((t for t in self._tools if t.name == name), None)
        return None if tool is not None and tool.makes_pictures and not self.images_available else tool

    @property
    def images_available(self) -> bool:
        """Whether tools that make pictures (`AgentTool.makes_pictures`) are offered: only for a governed agent whose current
        profile says `images: true` and that the server has not refused with `images_disabled` since (`is_images_disabled`).
        False in standalone (no pictures there yet) and before `start()`. An app that keeps its own list of picture tools (the
        Office add-ins) passes this instead of its own check. .NET: `ImagesAvailable`. TypeScript: `imagesAvailable`."""
        return (
            self.connection == AgentConnection.GOVERNED
            and self._profile is not None
            and self._profile.images is True
            and not self._images_refused
        )

    def mark_images_refused(self) -> None:
        """Internal. The server refused a picture with `images_disabled`: the picture tools are hidden from the next round on.
        TypeScript: `markImagesRefused`."""
        self._images_refused = True

    def is_refused_picture_tool(self, name: str) -> bool:
        """Internal. Whether `name` is a picture tool hidden because the server refused pictures (a second call in the round that
        got the refusal). TypeScript: `isRefusedPictureTool`."""
        return self._images_refused and any(t.makes_pictures is True and t.name == name for t in self._tools)


def _binding(profile: AgentProfile) -> tuple[object, ...]:
    """What must not change while the agent runs: who it is, what it was published with."""
    return (
        profile.id,
        profile.slug,
        profile.version,
        profile.draft,
        profile.principal,
        profile.host_tool_contract,
        profile.instructions_sha256,
        profile.required_client_modules,
        profile.extensions,
    )


def _manifest_output(output: ToolOutput) -> ManifestToolOutput:
    """A declared output as the manifest names it: the edit kind only when it is fixed, not decided per call."""
    return ManifestToolOutput(
        argument=output.argument,
        media_type=output.media_type,
        edit_kind=output.edit if isinstance(output.edit, EditKind) else None,
    )


_ = (AgentGrant,)  # the grants' type, for readers of `FadenstackAgent.grants`
