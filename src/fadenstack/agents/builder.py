"""Puts an agent together: the server (or the person's own model endpoint), the agent, its host tools, who approves, where
sessions live, and the modules. TypeScript: `@fadenstack/agents` `builder.ts`. .NET: `Fadenstack.Agents/AgentBuilder.cs`.

The `signal` parameters of TypeScript have no counterpart: Python cancels the task.

PARITY: where TypeScript's builder keeps a browser's parts, this one keeps the .NET SDK's (PORTING.md section 1):

- `use_browser_log(log)` takes the `FileLog` an app made (TypeScript's `useBrowserLog(options)` makes a `BrowserLog` itself, which
  needs no app name; the files' names do), and `browser_log` returns it.
- `use_host_data(remove)` takes the host's removal that is told the scope only; `use_host_data_removal(remove)` (.NET:
  `UseHostDataRemoval`) takes the one that is also told the identities the person ticked. TypeScript's `HostData` (IndexedDB
  database names, `localStorage` prefixes and a callback) has no meaning on a device.
- `use_secret_protector` takes a `fadenstack.secrets.SecretProtector`.

PARITY: where TypeScript throws `TypeError` or `RangeError` for a bad argument, a bad value is `ValueError` and a missing one or
one of the wrong kind is `TypeError` (PORTING.md section 5); where it throws a plain `Error` (`build()`'s refusals, a tool
service added twice, two tools under one name) it is `RuntimeError`. `use_max_rounds` and `use_history_budget` take whole
numbers (`int`), where TypeScript takes any number.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Self, TypeVar, cast

import httpx2

from fadenstack.agents.approval_store import ApprovalStore
from fadenstack.agents.approvals import (
    DENY_ALL_APPROVALS,
    ApprovalDecision,
    ApprovalHandler,
    ApprovalRequest,
    PermissionMode,
    approvals_from,
    js_trim,
)
from fadenstack.agents.audit import AuditLog
from fadenstack.agents.backend import AgentBackend, ServerBackend, ServerTransportRules
from fadenstack.agents.content_logging import ContentLoggingSchedule
from fadenstack.agents.data_rights import HostDataRemover, HostDataScopeRemover
from fadenstack.agents.definition import AgentDefinition
from fadenstack.agents.file_log import FileLog, tee_loggers
from fadenstack.agents.hooks import AgentHooks
from fadenstack.agents.local_backend import LocalBackend, LocalBackendSettings, LocalProfileOptions
from fadenstack.agents.log import AgentLog
from fadenstack.agents.machine_policy import MachinePolicy, MachinePolicyError, PolicyAccess
from fadenstack.agents.my_data import AppDisplayNames, DataScope
from fadenstack.agents.read_back_guard import ReadBackGuardChatStreamer
from fadenstack.agents.reasoning import ReasoningStore
from fadenstack.agents.session_store import SessionRetention, SessionStore
from fadenstack.agents.step_up import is_step_up_handler
from fadenstack.agents.store_support import StoreProblemHandler
from fadenstack.agents.tools import refuse_reserved_tool_names
from fadenstack.client import (
    ChatStreamer,
    DirectChatClient,
    EndpointDialect,
    EndpointReport,
    FadenstackClient,
    FadenstackLogger,
    ManifestContext,
    ManifestPlugin,
    ModelEndpoint,
    ReasoningEffort,
    TokenProvider,
    ToolMode,
    write_log,
)
from fadenstack.client.manifest import ManifestUi
from fadenstack.secrets import SecretProtector

if TYPE_CHECKING:
    from fadenstack.agents.agent import FadenstackAgent
    from fadenstack.agents.answer_copy import AnswerCopyHost, AnswerCopyMarker
    from fadenstack.agents.grants import GrantHandler, GrantPlaceResolver
    from fadenstack.agents.stages import ChatStage, FadenstackModule, ToolServiceFactory, ToolSource, ToolStage
    from fadenstack.agents.step_up import StepUpHandler
    from fadenstack.agents.tools import AgentTool, ToolServiceKey

__all__ = ["UNDESCRIBED_APP_NAME", "AgentBuilder", "AgentSettings", "AppDescription"]

T = TypeVar("T")

UNDESCRIBED_APP_NAME: Final = "Fadenstack SDK app"
"""The app's name when the host did not describe it (`describe_app`)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AppDescription:
    """The app an agent runs in: what its manifest says besides the tools."""

    name: str
    """`"Chrome extension"`, `"Word add-in"`."""
    display_names: AppDisplayNames | None = None
    """The name as the panel's texts say it, per language (`en`, `de`, `fr`, `es`, `zh-Hans`; any may be missing, then `name` is
    used). Only the panel's texts use it ("Remove your data from the app ..."); the manifest, the records and the record of tool
    calls keep `name`. It is kept with the shared app list, so another app that lists the apps shows this one in its language.
    TypeScript: `displayNames`."""
    version: str | None = None
    context: Sequence[ManifestContext] | None = None
    """What the app offers the agent to read, by id."""
    ui: ManifestUi | None = None
    """The greeting and suggestions the app would show."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentSettings:
    """What an agent was built with."""

    backend: AgentBackend
    """What the agent talks to: the server (`ServerBackend`, which holds the client) or the person's endpoint
    (`LocalBackend`)."""
    agent: str
    chat: ChatStreamer
    """The backend's chat (the gateway's, or the person's endpoint), wrapped in the chat stages."""
    tools: Sequence[AgentTool]
    sources: Sequence[ToolSource]
    tool_stages: Sequence[ToolStage]
    """TypeScript: `toolStages`."""
    tool_services: Mapping[ToolServiceKey[object], ToolServiceFactory[object]]
    """What modules give tools per call, by key. TypeScript: `toolServices`."""
    modules: Sequence[str]
    approvals: ApprovalHandler
    permission_mode: PermissionMode
    """TypeScript: `permissionMode`."""
    require_host_tool_policy_checks: bool
    """TypeScript: `requireHostToolPolicyChecks`."""
    max_rounds: int
    """TypeScript: `maxRounds`."""
    history_tokens: int
    """TypeScript: `historyTokens`."""
    report: bool
    reasoning: ReasoningEffort | None
    app: AppDescription
    """The app the agent runs in, for the manifest it reports when it starts."""
    plugins: Sequence[ManifestPlugin]
    """The plugins the app declared (`describe_plugins`), for the manifest's device block."""
    instructions: str | None = None
    """A standalone agent's instructions, its definition's then the person's own (D7); None with a server, whose gateway adds the
    agent's own. The session sets them on every model call, above the chat stages (`ChatOptions.instructions`)."""
    machine_policy: MachinePolicy | None = None
    """What IT set for this machine (`use_machine_policy`); `MachinePolicy.NONE` when the app gave none. TypeScript:
    `machinePolicy`."""
    hooks: Sequence[AgentHooks] | None = None
    """The app's hooks (`add_hooks`), in the order they run before a call."""
    hook_content: bool = False
    """Whether the app offers content logging, so the model-call hooks can see message and answer text while it is on
    (`use_hook_content`). TypeScript: `hookContent`."""
    content_logging_now: Callable[[], datetime] | None = None
    """Internal. Tests: the clock content logging reads (aware UTC). TypeScript: `contentLoggingNow`."""
    content_logging_schedule: ContentLoggingSchedule | None = None
    """Internal. Tests: the timer that ends content logging. TypeScript: `contentLoggingSchedule`."""
    copy_marker: Callable[[AnswerCopyHost], AnswerCopyMarker] | None = None
    """Who marks what the person copies out of a chat (`use_answer_copy_marker`). TypeScript: `copyMarker`."""
    sessions: SessionStore | None = None
    """The host's own session store; None: the SDK keeps them in the signed-in user's own folder
    (`FadenstackAgent.session_store`)."""
    approval_store: ApprovalStore | None = None
    """The host's own store for "Allow always"; None: the SDK keeps it in the signed-in user's own folder. TypeScript:
    `approvalStore`."""
    audit_log: AuditLog | None = None
    """The record of tool calls the host passed (`use_audit_log`); None: the SDK's own, per person. TypeScript: `auditLog`."""
    host_data: HostDataScopeRemover | None = None
    """The host's own data that "Remove my data" takes too (`use_host_data`); None: none. TypeScript: `hostData`."""
    host_data_removal: HostDataRemover | None = None
    """The host's own removal that is also told the other identities the person ticked (`use_host_data_removal`). .NET:
    `UseHostDataRemoval`."""
    my_data_removals: tuple[Callable[[DataScope], Awaitable[None] | None], ...] = ()
    """What modules forget when "Remove my data" ran (`add_my_data_removal`), in the order they were added. TypeScript:
    `myDataRemovals`."""
    step_up: StepUpHandler | None = None
    """Who opens the second sign-in for Bypass; None: the approval handler when it is one (`FadenstackAgent.step_up_handler`).
    TypeScript: `stepUp`."""
    grant_handler: GrantHandler | None = None
    """Who draws the grant card; None: the approval handler when it does (`FadenstackAgent.grant_handler`). TypeScript:
    `grantHandler`."""
    grant_place_resolver: GrantPlaceResolver | None = None
    """TypeScript: `grantPlaceResolver`."""
    default_mode: ToolMode | None = None
    """The app's cap on the server's default level; None: none. TypeScript: `defaultMode`."""
    reasoning_store: ReasoningStore | None = None
    """The host's own store for the person's thinking level; None: the SDK's own, per signed-in user. TypeScript:
    `reasoningStore`."""
    logger: FadenstackLogger | None = None
    """Where the agent and its sessions log; None: nowhere."""
    browser_log: FileLog | None = None
    """The log the agent keeps (`AgentBuilder.use_browser_log`); it is told whose folder to write to once the person is known.
    TypeScript: `browserLog` (a `BrowserLog`)."""
    session_retention: SessionRetention | None = None
    """The app's limits for the sessions the SDK keeps (default 50 sessions, 90 days); the server's can only lower them.
    TypeScript: `sessionRetention`."""
    secret_protector: SecretProtector | None = None
    """What encrypts the stores the SDK keeps; None: the platform's own protector. TypeScript: `secretProtector`."""
    on_store_problem: StoreProblemHandler | None = None
    """Told of a stored record that does not decrypt (never its contents); None: nobody. TypeScript: `onStoreProblem`."""


PROVENANCE_MODULE_NAME: Final = "provenance"
"""Internal. The name `fadenstack.provenance` gives its module (its `PROVENANCE_MODULE`); this package cannot import that
package."""


@dataclass(frozen=True, slots=True, kw_only=True)
class _ServerOptions:
    """What `use_server` was given: `FadenstackClientOptions` but the agent, which `build()` sets."""

    server_url: str | httpx2.URL
    credentials: TokenProvider
    api_url: str | httpx2.URL | None
    model: str | None
    tool_mode: ToolMode
    gateway_events: bool
    allow_insecure_http: bool
    transport: httpx2.AsyncBaseTransport | None
    timeout: timedelta
    stream_idle_timeout: timedelta | None
    logger: FadenstackLogger | None

    def make_client(self, agent: str) -> FadenstackClient:
        return FadenstackClient(
            server_url=self.server_url,
            api_url=self.api_url,
            agent=agent,
            credentials=self.credentials,
            model=self.model,
            tool_mode=self.tool_mode,
            gateway_events=self.gateway_events,
            allow_insecure_http=self.allow_insecure_http,
            transport=self.transport,
            timeout=self.timeout,
            stream_idle_timeout=self.stream_idle_timeout,
            logger=self.logger,
        )


def _is_whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _at_least_one(value: int, message: str) -> int:
    """A whole number of at least one (TypeScript: any number that is `>= 1`)."""
    if not _is_whole(value):
        raise TypeError(message)
    if value < 1:
        raise ValueError(message)
    return value


class AgentBuilder:
    """Puts an agent together: the server, the agent, its host tools, who approves, where sessions live, and the modules.
    `FadenstackAgent.create_builder().use_client(client).use_agent("browser-assistant").add_tools(...).build()`.
    """

    def __init__(self) -> None:
        self._tools: list[AgentTool] = []
        self._sources: list[ToolSource] = []
        self._chat_stages: list[tuple[int, ChatStage]] = []
        self._tool_stages: list[tuple[int, ToolStage]] = []
        self._hooks: list[tuple[int, AgentHooks]] = []
        self._hook_content = False
        self._content_logging_now: Callable[[], datetime] | None = None
        self._content_logging_schedule: ContentLoggingSchedule | None = None
        self._tool_services: dict[ToolServiceKey[object], ToolServiceFactory[object]] = {}
        self._copy_marker: Callable[[AnswerCopyHost], AnswerCopyMarker] | None = None
        self._modules: list[str] = []
        self._client: FadenstackClient | None = None
        self._options: _ServerOptions | None = None
        self._endpoint: ModelEndpoint | None = None
        self._endpoint_report: EndpointReport | None = None
        self._streamer: ChatStreamer | None = None
        self._definition: AgentDefinition | None = None
        self._own_instructions: str | None = None
        self._local_options: LocalProfileOptions | None = None
        self._policy: MachinePolicy = MachinePolicy.NONE
        self._agent: str | None = None
        self._approvals: ApprovalHandler = DENY_ALL_APPROVALS
        self._sessions: SessionStore | None = None
        self._approval_store: ApprovalStore | None = None
        self._audit_log: AuditLog | None = None
        self._host_data: HostDataScopeRemover | None = None
        self._host_data_removal: HostDataRemover | None = None
        self._my_data_removals: list[Callable[[DataScope], Awaitable[None] | None]] = []
        self._step_up: StepUpHandler | None = None
        self._grant_handler: GrantHandler | None = None
        self._permission_mode = PermissionMode.ASK
        self._require_host_tool_policy_checks = False
        self._grant_place_resolver: GrantPlaceResolver | None = None
        self._default_mode: ToolMode | None = None
        self._max_rounds = 16
        self._history_tokens = 24_000
        self._report = True
        self._reasoning: ReasoningEffort | None = None
        self._reasoning_store: ReasoningStore | None = None
        self._logger: FadenstackLogger | None = None
        self._browser_log: FileLog | None = None
        self._app = AppDescription(name=UNDESCRIBED_APP_NAME)
        self._plugins: list[ManifestPlugin] = []
        self._session_retention: SessionRetention | None = None
        self._secret_protector: SecretProtector | None = None
        self._on_store_problem: StoreProblemHandler | None = None

    def use_server(
        self,
        server_url: str | httpx2.URL,
        credentials: TokenProvider,
        *,
        api_url: str | httpx2.URL | None = None,
        model: str | None = None,
        tool_mode: ToolMode = ToolMode.ASK,
        gateway_events: bool = True,
        allow_insecure_http: bool = False,
        transport: httpx2.AsyncBaseTransport | None = None,
        timeout: timedelta = timedelta(minutes=5),
        stream_idle_timeout: timedelta | None = timedelta(minutes=5),
        logger: FadenstackLogger | None = None,
    ) -> Self:
        """The server, and how the agent signs in (usually an `AgentTokenProvider`). The keyword options are those of
        `FadenstackClientOptions` but `server_url` and `credentials`."""
        self._options = _ServerOptions(
            server_url=server_url,
            credentials=credentials,
            api_url=api_url,
            model=model,
            tool_mode=tool_mode,
            gateway_events=gateway_events,
            allow_insecure_http=allow_insecure_http,
            transport=transport,
            timeout=timeout,
            stream_idle_timeout=stream_idle_timeout,
            logger=logger,
        )
        self._client = None
        return self

    def use_client(self, client: FadenstackClient) -> Self:
        """A client made elsewhere; it must be for the agent's route (`agent` in its options)."""
        if client is None:  # pyright: ignore[reportUnnecessaryComparison]
            raise TypeError("A client is required.")
        self._client = client
        if self._agent is None:
            self._agent = client.options.agent
        self._options = None
        return self

    def use_endpoint(self, endpoint: ModelEndpoint, report: EndpointReport | None = None) -> Self:
        """Standalone mode: the person's own OpenAI-compatible endpoint, with no Fadenstack server. Needs `use_local_profile`;
        never together with `use_server` or `use_client`. The endpoint check's `report`, if the app kept one, says whether the
        model sees pictures. .NET: `UseEndpoint`."""
        if endpoint is None:  # pyright: ignore[reportUnnecessaryComparison]
            raise TypeError("An endpoint is required.")
        self._endpoint = endpoint
        self._endpoint_report = report
        return self

    def use_chat_streamer(self, streamer: ChatStreamer) -> Self:
        """Standalone mode with any `ChatStreamer` as the model, instead of `use_endpoint`: the host's own (a provider's SDK
        behind it, a test's), which stays the host's -- the agent never closes it. Its answers count as `external` for the
        model's residency. Needs `use_local_profile`. .NET: `UseChatClient`. TypeScript: `useChatStreamer`."""
        if not callable(getattr(streamer, "stream", None)):
            raise TypeError("A chat streamer has a stream(messages, options) method.")
        self._streamer = streamer
        return self

    def use_machine_policy(self, policy: MachinePolicy) -> Self:
        """What IT set for this machine: `build()` refuses an endpoint the policy forbids or does not list, takes away the
        plain-http opt-in where it forbids plain http, and narrows local MCP and skills, with a server too. The app reads the
        policy from its managed location and locks what it sets. .NET: `UseMachinePolicy`."""
        if not isinstance(policy, MachinePolicy):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError(
                "A MachinePolicy is needed: MachinePolicy.from_(object), MachinePolicy.from_json(text) or MachinePolicy.NONE."
            )
        self._policy = policy
        return self

    def use_local_profile(
        self,
        definition: AgentDefinition,
        own_instructions: str | None = None,
        options: LocalProfileOptions | None = None,
    ) -> Self:
        """The agent's definition for standalone mode (the app's own `contracts/*.json`): its slug, instructions, host tool
        contract and greeting. The person's own instructions, if any, come after the definition's (D7). The person's settings
        (`options`) say whether local MCP servers and skills are on. .NET: `UseLocalProfile`."""
        if definition is None:  # pyright: ignore[reportUnnecessaryComparison]
            raise TypeError("A definition is required.")
        self._definition = definition
        self._own_instructions = own_instructions
        self._local_options = options
        return self

    def use_agent(self, agent: str) -> Self:
        if not isinstance(agent, str):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("An agent slug is required.")
        if not js_trim(agent):
            raise ValueError("An agent slug is required.")
        self._agent = agent
        return self

    def add_tools(self, *tools: AgentTool) -> Self:
        """Host tools (see `define_tool`). A name the SDK keeps for its own tools (`RESERVED_TOOL_NAMES`) is refused."""
        refuse_reserved_tool_names(tools)
        self._tools.extend(tools)
        return self

    def add_tool_source(self, source: ToolSource) -> Self:
        self._sources.append(source)
        return self

    def use_approvals(self, handler: ApprovalHandler | Callable[[ApprovalRequest], Awaitable[ApprovalDecision]]) -> Self:
        """Who asks the user. Without one every call that needs approval is declined."""
        # An approval handler is an object with `request`; any other callable is the function TypeScript's `approvalsFrom` wraps.
        if callable(handler) and not callable(getattr(handler, "request", None)):
            self._approvals = approvals_from(handler)
        else:
            self._approvals = cast("ApprovalHandler", handler)
        return self

    def use_session_store(self, store: SessionStore) -> Self:
        """Where sessions live. By default the signed-in user's own folder (the SDK's file store), so two people on one computer
        never see each other's; a store passed here is used as it is and is the host's to keep apart."""
        self._sessions = store
        return self

    def use_approval_store(self, store: ApprovalStore) -> Self:
        """Where "Allow always" is kept; by default the signed-in user's own folder."""
        self._approval_store = store
        return self

    def use_audit_log(self, log: AuditLog) -> Self:
        """Where the record of tool calls is kept. On by default for every agent, governed or standalone: a hash-chained, sealed
        log in the person's own folder that every app of the person on this computer writes to (`FileAuditLog`). Pass another
        log for tests (`MemoryAuditLog`) or to keep it in the app's own place. .NET: `AgentBuilder.UseAuditLog`."""
        self._audit_log = log
        return self

    def use_host_data(self, remove: HostDataScopeRemover) -> Self:
        """The host's own data that "Remove my data" (`delete_my_data`) removes with the SDK's: a callback that is told the scope
        and returns how many things it removed. The removal's `folders_removed` counts it. Without this, what the app keeps
        itself stays. It runs on every call of `delete_my_data`, whoever makes it: an app that also calls it for something
        narrower (deleting the chats when the person signs out) removes its own data there too, so it runs that removal from its
        own "Remove my data" instead. .NET: `AgentBuilder.UseHostData`. TypeScript: `useHostData` (see the module docstring)."""
        self._host_data = remove
        self._host_data_removal = None
        return self

    def use_host_data_removal(self, remove: HostDataRemover) -> Self:
        """As `use_host_data`, and the removal is also told the other identities the person ticked, whose data the SDK has just
        removed (so it removes what it keeps for them, such as a sign-in per server). .NET: `UseHostDataRemoval`."""
        self._host_data_removal = remove
        self._host_data = None
        return self

    def add_my_data_removal(self, forget: Callable[[DataScope], Awaitable[None] | None]) -> Self:
        """What a module forgets after "Remove my data" (`delete_my_data`) removed the person's data, such as a rule or a key it
        keeps in memory: `forget` runs once the stores are gone, for both scopes. One that raises stops nothing; the others still
        run. `fadenstack.provenance` adds one for the marking rules it keeps. TypeScript: `addMyDataRemoval`. .NET:
        `AddMyDataRemoval`."""
        self._my_data_removals.append(forget)
        return self

    def use_permission_mode(self, mode: PermissionMode) -> Self:
        """`ask` (the default): calls the tool mode asks about wait for the user. `bypass`: the app's code asks for the server's
        Bypass, with no card but through the same grant: the person signs in a second time (`use_step_up_handler`) and the
        server makes the grant; where the server does not offer Bypass, or the app opens no second sign-in, its sessions run in
        `auto` instead of `ask`. An admin's "Ask first" rule and a tool that asks every time still ask, and so do the gateway's
        own questions. The agent warns once when it starts without the flow."""
        if mode not in (PermissionMode.ASK, PermissionMode.BYPASS):
            raise ValueError(f"A permission mode is ask or bypass, not '{mode}'.")
        self._permission_mode = PermissionMode(mode)
        return self

    def use_step_up_handler(self, handler: StepUpHandler) -> Self:
        """Who opens the second sign-in the server's Bypass needs: it opens the verification page in the system browser -- never
        an iframe of the app's page -- and shows that it waits. An approval handler that is one (`open` and `report`) is used
        when none is given. Without one there is no Bypass, and the agent announces none (`X-Faden-Client-Supports`): the server
        then offers none."""
        if not is_step_up_handler(handler):
            raise TypeError("A step-up handler has open() and report().")
        self._step_up = handler
        return self

    def use_grant_handler(self, handler: GrantHandler) -> Self:
        """Who draws the grant card (the Bypass confirmation, the work card): `request_grant(offer)`. An approval handler that has
        it is used when none is given. Without one, no grant card is offered."""
        self._grant_handler = handler
        return self

    def require_host_tool_policy_checks(self) -> Self:
        """Require fresh central host dispatch checks; never fall back to cached policy on an older gateway."""
        self._require_host_tool_policy_checks = True
        return self

    def use_grant_place_resolver(self, resolver: GrantPlaceResolver) -> Self:
        """A work grant never replaces native resolution, scope or access checks."""
        self._grant_place_resolver = resolver
        return self

    def use_default_tool_mode(self, mode: ToolMode) -> Self:
        """A cap on the mode new sessions start in. Sessions start in the agent's default level from the server (`ask` unless its
        author set another); this can only narrow it, never widen it -- for an app that never starts in `auto`, say."""
        self._default_mode = mode
        return self

    def use_max_rounds(self, rounds: int) -> Self:
        """Model calls per turn before the loop stops (default 16)."""
        self._max_rounds = _at_least_one(rounds, "At least one round.")
        return self

    def use_history_budget(self, tokens: int) -> Self:
        """About how many tokens of history a request carries (default 24 000); older turns are left out."""
        self._history_tokens = _at_least_one(tokens, "A positive budget.")
        return self

    def use_reasoning(self, effort: ReasoningEffort) -> Self:
        """How much the model reasons before it answers, on every request (default: the model's own). `none` asks for no
        reasoning: a reasoning model answers at once. Models without a setting ignore it."""
        self._reasoning = effort
        return self

    def use_logging(self, logger: FadenstackLogger) -> Self:
        """Where the agent logs: profile, tools, each turn, tool and approval, as names, ids, counts, durations and outcomes --
        never a prompt, an answer, reasoning, attachment text, tool arguments or results, a token or who the user is. The same
        events and fields as the .NET SDK's. The client gets the logger too unless it has one (its requests: method, route,
        status, time). Nowhere by default."""
        if not callable(getattr(logger, "log", None)):
            raise TypeError("A logger has a log(event) method.")
        self._logger = logger
        return self

    def use_browser_log(self, log: FileLog) -> Self:
        """Keeps the SDK's own log entries on the device: the small log in the OS user's own log folder that `log` writes (see
        `FileLog`). It is the agent's and the client's logger, beside one set with `use_logging` (both get every entry). The
        entries are the SDK's events as they are, with the time: never a prompt, an answer, an argument or a result. "Remove my
        data" deletes the files. Read it with `browser_log.entries()`. .NET: `FadenstackFileLoggerProvider`. TypeScript:
        `useBrowserLog(options)`, which makes its `BrowserLog` itself."""
        self._browser_log = log
        return self

    @property
    def browser_log(self) -> FileLog | None:
        """The log `use_browser_log` set up, to read its entries (a settings page, a support export); None before. TypeScript:
        `browserLog`."""
        return self._browser_log

    def use_reasoning_store(self, store: ReasoningStore) -> Self:
        """Where the level of thinking a person picked is kept, per person and agent (`FadenstackAgent.set_reasoning`). By default
        the signed-in user's own file (`FileReasoningStore`) -- unless the host keeps both the sessions and the approvals itself,
        which leaves the pick in memory for the run."""
        self._reasoning_store = store
        return self

    def use_event_reporting(self, enabled: bool) -> Self:
        """Whether tool runs and approvals (names and counts only), and the app's manifest, are reported to the server. Default
        on."""
        self._report = enabled
        return self

    def describe_app(self, app: AppDescription) -> Self:
        """The app the agent runs in. When the agent starts it tells the server what the app brings -- its host tools with their
        classes, this context and greeting, the versions -- so the server's admins take new tools in with a click instead of
        typing them; until they do, the server holds them back. (An agent with no contract at all holds nothing back: every tool
        is unclassified then, and asks every time.)"""
        if not isinstance(app.name, str) or not js_trim(app.name):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("An app needs a name.")
        self._app = app
        return self

    def describe_plugins(self, plugins: Sequence[ManifestPlugin]) -> Self:
        """The plugins the app has loaded: name, version and the SHA-256 of each plugin's file (64 hex characters), which the app
        knows and the SDK does not hash itself. They go into the manifest's `device` block when the agent starts, where the
        organisation's administrators see them with the device (the agent's devices in the console) and the person sees them in
        their own app sign-ins. An entry that does not fit the server's limits (name up to 128 characters, version up to 50, at
        most 100 plugins) is left out of the report, and the log says so (kind and reason only). Replaces what was declared
        before. .NET: `DescribePlugins`."""
        self._plugins = [ManifestPlugin(name=p.name, version=p.version, sha256=p.sha256) for p in plugins]
        return self

    def add_chat_stage(self, order: int, wrap: ChatStage) -> Self:
        """A stage around the chat at `order` (`StageOrder`)."""
        self._chat_stages.append((order, wrap))
        return self

    def add_tool_stage(self, order: int, stage: ToolStage) -> Self:
        """A stage around each tool call at `order` (`StageOrder`)."""
        self._tool_stages.append((order, stage))
        return self

    def add_hooks(self, hooks: AgentHooks, order: int = 0) -> Self:
        """Hooks (`AgentHooks`): the app's code that sees each model call and tool call, and may make a tool call stricter.
        Before-hooks run in ascending `order`, then in the order added; after-hooks in the reverse order. A hook can never
        approve a call the policy asks about or refuses (`tool_hook` has no such answer), and one that raises is logged and
        ignored."""
        if hooks is None:  # pyright: ignore[reportUnnecessaryComparison]
            raise TypeError(
                "Hooks are an object with optional before_model_call, after_model_call, before_tool_call and after_tool_call."
            )
        self._hooks.append((order, hooks))
        return self

    def use_hook_content(self, enabled: bool = True) -> Self:
        """Offers content logging: the model-call hooks can see the messages and the answer text, but only while content logging
        is on (`agent.start_content_logging`, a time-limited choice of the person, 8.1). Off by default and after every restart:
        hooks see names, ids, counts, outcomes and times only. .NET: `UseHookContent`."""
        self._hook_content = enabled
        return self

    def use_content_logging_timers(self, now: Callable[[], datetime], schedule: ContentLoggingSchedule) -> Self:
        """Internal. Tests: the clock and the timer content logging uses, so they can move time by hand."""
        self._content_logging_now = now
        self._content_logging_schedule = schedule
        return self

    def add_tool_service(self, key: ToolServiceKey[T], factory: ToolServiceFactory[T]) -> Self:
        """A service tools get per call (`context.services.get(key)`), made by `factory` on the call's first use. One factory per
        key: a second raises."""
        if key in self._tool_services:
            raise RuntimeError(f"The tool service '{key.name}' is already added.")
        self._tool_services[cast("ToolServiceKey[object]", key)] = cast("ToolServiceFactory[object]", factory)
        return self

    def use_answer_copy_marker(self, create: Callable[[AnswerCopyHost], AnswerCopyMarker]) -> Self:
        """Who marks what the person copies out of a chat (`agent.mark_copy`): `create` is given what it needs of the agent when
        it is first needed. `fadenstack.provenance` sets it; one set later replaces it. .NET: `UseAnswerCopyMarker`."""
        self._copy_marker = create
        return self

    def use(self, module: FadenstackModule) -> Self:
        name = module.name
        if name:
            self._modules.append(name)
        module.configure(self)
        return self

    def build(self) -> FadenstackAgent:  # noqa: PLR0915 - one method, as in TypeScript
        """Puts the agent together and creates it (`FadenstackAgent.create`).

        What `build()` refuses before it creates anything: a server and an endpoint together (`RuntimeError`), no definition for
        an endpoint, a definition for another agent than the one named, a machine policy that forbids standalone mode or lists no
        such endpoint, no agent, no server or client, a client for another agent, and two tools under one name. TypeScript:
        `build`. .NET: `Build`.

        PARITY: TypeScript throws `Error` for these, here `RuntimeError`; the machine policy's refusals are `MachinePolicyError`.

        PARITY: .NET also refuses an endpoint with no model (`ModelEndpoint.Model`) and `RequireHostToolPolicyChecks` for an agent
        on its own endpoint; TypeScript does neither, and neither does this."""
        from fadenstack.agents.agent import FadenstackAgent  # noqa: PLC0415 - agent.py imports this module

        standalone = self._endpoint is not None or self._streamer is not None
        # The host's logger and the device log both get every entry.
        logger = tee_loggers(self._logger, self._browser_log) if self._browser_log is not None else self._logger
        if standalone and (self._client is not None or self._options is not None):
            raise RuntimeError(
                "An agent talks to a Fadenstack server (use_server, use_client) or to an endpoint (use_endpoint, "
                "use_chat_streamer), never both."
            )
        backend: AgentBackend
        server: ServerBackend | None = None
        instructions: str | None = None
        if standalone:
            if self._endpoint is not None and self._streamer is not None:
                raise RuntimeError("Give the agent one model: use_endpoint or use_chat_streamer, not both.")
            definition = self._definition
            if definition is None:
                raise RuntimeError(
                    "An agent on an endpoint needs its definition: call use_local_profile(AgentDefinition.from_json(...))."
                )
            if self._agent is not None and self._agent != definition.slug:
                raise RuntimeError(
                    f"The definition is for '{definition.slug}', not '{self._agent}': in standalone mode the slug comes from "
                    "the definition."
                )
            agent = definition.slug
            policy = self._policy
            if policy.standalone != PolicyAccess.ALLOWED:
                raise MachinePolicyError(
                    "standalone",
                    "This computer's policy does not allow an agent on its own model endpoint: connect to the organisation's "
                    "server.",
                )
            if self._endpoint is not None and not policy.allows_endpoint(self._endpoint.base_url):
                raise MachinePolicyError("endpoints", "This computer's policy does not list this endpoint.")
            if self._streamer is not None and policy.endpoints is not None:
                raise MachinePolicyError(
                    "endpoints",
                    "This computer's policy allows only listed endpoints, and a host's own chat client names none.",
                )
            self._assert_no_duplicate_tools()
            # The builder's logger is the endpoint's unless it has its own.
            endpoint = self._endpoint
            if endpoint is not None and logger is not None and endpoint.logger is None:
                endpoint = replace(endpoint, logger=logger)
            # Plain http forbidden: the person's opt-in is taken away, and the transport says why (loopback stays).
            if endpoint is not None and policy.plain_http != PolicyAccess.ALLOWED:
                endpoint = replace(endpoint, allow_plain_http_in_lan=False, plain_http_forbidden=True)
            # The check found that the model thinks although the off switch was sent: Off sends its lowest level (F10).
            if endpoint is not None and self._endpoint_report is not None and self._endpoint_report.thinks_when_off is True:
                endpoint = replace(
                    endpoint, dialect=replace(endpoint.dialect or EndpointDialect.OPEN_AI_COMPATIBLE, thinks_when_off=True)
                )
            # The check found that the model takes no thinking level (qwen3 on Ollama): a level sends no field.
            if endpoint is not None and self._endpoint_report is not None and self._endpoint_report.effort_levels is False:
                endpoint = replace(
                    endpoint, dialect=replace(endpoint.dialect or EndpointDialect.OPEN_AI_COMPATIBLE, effort_levels=False)
                )
            # What the person turned on, under the policy: never more.
            chosen = self._local_options if self._local_options is not None else LocalProfileOptions()
            local = replace(
                chosen,
                local_mcp=chosen.local_mcp is True and policy.mcp.allows_any,
                local_skills=chosen.local_skills is not False and policy.skills.allows_any,
            )
            # An endpoint's client is made here; a host's own streamer stays the host's.
            model = self._streamer if self._streamer is not None else DirectChatClient(cast("ModelEndpoint", endpoint))
            backend = LocalBackend(
                LocalBackendSettings(
                    definition=definition, chat=model, endpoint=endpoint, report=self._endpoint_report, options=local
                )
            )
            # Marking by default as far as the layering allows: this package cannot load the
            # provenance module, so it says so once, here, when a standalone agent goes without it.
            if PROVENANCE_MODULE_NAME not in self._modules:
                write_log(logger, AgentLog.NO_PROVENANCE_MODULE, {"Agent": agent})
            # D7: the person's own instructions come after the definition's.
            own = js_trim(self._own_instructions) if self._own_instructions is not None else None
            instructions = "\n\n".join(part for part in (definition.instructions, own) if part) or None
        else:
            if self._definition is not None:
                raise RuntimeError(
                    "use_local_profile is for an agent on an endpoint: with a server the agent's definition is the server's."
                )
            named = self._agent
            if not named:
                raise RuntimeError("Call use_agent(slug).")
            agent = named
            client = self._client
            if client is None:
                if self._options is None:
                    raise RuntimeError("Call use_server(...) or use_client(...).")
                client = self._options.make_client(agent)
            elif client.options.agent != agent:
                raise RuntimeError(
                    f"The client is for '{client.options.agent or '(no agent)'}', not '{agent}': one agent per client."
                )
            self._assert_no_duplicate_tools()
            backend = server = ServerBackend(client)
        # Lower order is further from the transport: wrap from the transport outwards.
        # The guard is the innermost wrapper, under every host stage: it sees the request's final tools (rc.4, found by the
        # Nextcloud kit).
        chat: ChatStreamer = ReadBackGuardChatStreamer(backend.chat, logger)  # the model, under the chat stages
        for _, wrap in sorted(self._chat_stages, key=lambda s: s[0], reverse=True):
            chat = wrap(chat)
        # The server offers Bypass only to a client that names the whole flow, so it is named only where the app can open the
        # second sign-in. (The backend does it to the client, a host's own included, as the builder always did.)
        if server is not None:
            server.apply_transport_rules(ServerTransportRules(logger=logger, announces_bypass=self._announces_bypass()))
        return FadenstackAgent.create(
            AgentSettings(
                backend=backend,
                agent=agent,
                chat=chat,
                instructions=instructions,
                machine_policy=self._policy,
                tools=tuple(self._tools),
                sources=tuple(self._sources),
                tool_stages=tuple(stage for _, stage in sorted(self._tool_stages, key=lambda s: s[0])),
                hooks=tuple(hooks for _, hooks in sorted(self._hooks, key=lambda h: h[0])),
                hook_content=self._hook_content,
                content_logging_now=self._content_logging_now,
                content_logging_schedule=self._content_logging_schedule,
                tool_services=MappingProxyType(dict(self._tool_services)),
                copy_marker=self._copy_marker,
                modules=tuple(self._modules),
                approvals=self._approvals,
                sessions=self._sessions,
                approval_store=self._approval_store,
                audit_log=self._audit_log,
                host_data=self._host_data,
                host_data_removal=self._host_data_removal,
                my_data_removals=tuple(self._my_data_removals),
                step_up=self._step_up,
                grant_handler=self._grant_handler,
                permission_mode=self._permission_mode,
                require_host_tool_policy_checks=self._require_host_tool_policy_checks,
                grant_place_resolver=self._grant_place_resolver,
                default_mode=self._default_mode,
                max_rounds=self._max_rounds,
                history_tokens=self._history_tokens,
                report=self._report,
                reasoning=self._reasoning,
                reasoning_store=self._reasoning_store,
                logger=logger,
                browser_log=self._browser_log,
                app=self._app,
                plugins=tuple(self._plugins),
                session_retention=self._session_retention,
                secret_protector=self._secret_protector,
                on_store_problem=self._on_store_problem,
            )
        )

    def _announces_bypass(self) -> bool:
        approvals: object = self._approvals
        return self._step_up is not None or is_step_up_handler(approvals)

    def _assert_no_duplicate_tools(self) -> None:
        names: set[str] = set()
        for tool in self._tools:
            if tool.name in names:
                raise RuntimeError(f"Two tools are named '{tool.name}'.")
            names.add(tool.name)

    def use_session_retention(self, retention: SessionRetention) -> Self:
        """How many sessions, and how old, the default session store keeps (default 50 and 90 days). If the server sets limits too
        (`local_retention` in the profile), the stricter of each applies; a limit the server leaves out stays. .NET:
        `AgentBuilder.UseSessionRetention`."""
        if (
            not _is_whole(retention.max_sessions)
            or not _is_whole(retention.max_age_days)
            or retention.max_sessions < 1
            or retention.max_age_days < 1
        ):
            raise ValueError("Retention needs at least one session and one day.")
        self._session_retention = SessionRetention(max_sessions=retention.max_sessions, max_age_days=retention.max_age_days)
        return self

    def use_secret_protector(self, protector: SecretProtector) -> Self:
        """What encrypts the sessions and "Allow always" the SDK keeps. By default the platform's own protector
        (`default_protector`). A host with its own key store passes a protector over it here. Data one protector wrote another
        cannot read."""
        self._secret_protector = protector
        return self

    def use_store_problem_handler(self, handler: StoreProblemHandler) -> Self:
        """Called when a stored record does not decrypt or cannot be read: the record is treated as absent. Gets no contents."""
        self._on_store_problem = handler
        return self
