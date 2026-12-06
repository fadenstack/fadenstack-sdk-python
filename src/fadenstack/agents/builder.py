"""Puts an agent together: the server (or the person's own model endpoint), the agent, its host tools, who approves, where
sessions live, and the modules. TypeScript: `@fadenstack/agents` `builder.ts`. .NET: `Fadenstack.Agents/AgentBuilder.cs`.

`AgentSettings`, `AppDescription` and `UNDESCRIBED_APP_NAME` are ported in full. `AgentBuilder` is a skeleton: its signatures and
documentation are here so that `FadenstackAgent.create_builder()` and the modules that take a builder
(`FadenstackModule.configure`, the web search module) can be typed; its bodies are not ported yet.

The `signal` parameters of TypeScript have no counterpart: Python cancels the task.

PARITY: where TypeScript's builder keeps a browser's parts, this one keeps the .NET SDK's (PORTING.md section 1):

- `use_browser_log(log)` takes the `FileLog` an app made (TypeScript's `useBrowserLog(options)` makes a `BrowserLog` itself, which
  needs no app name; the files' names do), and `browser_log` returns it.
- `use_host_data(remove)` takes the host's removal that is told the scope only; `use_host_data_removal(remove)` (.NET:
  `UseHostDataRemoval`) takes the one that is also told the identities the person ticked. TypeScript's `HostData` (IndexedDB
  database names, `localStorage` prefixes and a callback) has no meaning on a device.
- `use_secret_protector` takes a `fadenstack.secrets.SecretProtector`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final, Self, TypeVar

import httpx2

from fadenstack.agents.approval_store import ApprovalStore
from fadenstack.agents.approvals import ApprovalDecision, ApprovalHandler, ApprovalRequest, PermissionMode
from fadenstack.agents.audit import AuditLog
from fadenstack.agents.backend import AgentBackend
from fadenstack.agents.content_logging import ContentLoggingSchedule
from fadenstack.agents.data_rights import HostDataRemover, HostDataScopeRemover
from fadenstack.agents.definition import AgentDefinition
from fadenstack.agents.file_log import FileLog
from fadenstack.agents.hooks import AgentHooks
from fadenstack.agents.machine_policy import MachinePolicy
from fadenstack.agents.my_data import AppDisplayNames
from fadenstack.agents.reasoning import ReasoningStore
from fadenstack.agents.session_store import SessionRetention, SessionStore
from fadenstack.agents.store_support import StoreProblemHandler
from fadenstack.client import (
    ChatStreamer,
    EndpointReport,
    FadenstackClient,
    FadenstackLogger,
    ManifestContext,
    ManifestPlugin,
    ModelEndpoint,
    ReasoningEffort,
    TokenProvider,
    ToolMode,
)
from fadenstack.client.manifest import ManifestUi
from fadenstack.secrets import SecretProtector

if TYPE_CHECKING:
    from fadenstack.agents.agent import FadenstackAgent
    from fadenstack.agents.answer_copy import AnswerCopyHost, AnswerCopyMarker
    from fadenstack.agents.grants import GrantHandler, GrantPlaceResolver
    from fadenstack.agents.local_backend import LocalProfileOptions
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


class AgentBuilder:
    """Puts an agent together: the server, the agent, its host tools, who approves, where sessions live, and the modules.
    `FadenstackAgent.create_builder().use_client(client).use_agent("browser-assistant").add_tools(...).build()`.

    A skeleton: the signatures and the documentation; the bodies are not ported yet."""

    def __init__(self) -> None:
        raise NotImplementedError("Not ported yet.")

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
        raise NotImplementedError("Not ported yet.")

    def use_client(self, client: FadenstackClient) -> Self:
        """A client made elsewhere; it must be for the agent's route (`agent` in its options)."""
        raise NotImplementedError("Not ported yet.")

    def use_endpoint(self, endpoint: ModelEndpoint, report: EndpointReport | None = None) -> Self:
        """Standalone mode: the person's own OpenAI-compatible endpoint, with no Fadenstack server. Needs `use_local_profile`;
        never together with `use_server` or `use_client`. The endpoint check's `report`, if the app kept one, says whether the
        model sees pictures. .NET: `UseEndpoint`."""
        raise NotImplementedError("Not ported yet.")

    def use_chat_streamer(self, streamer: ChatStreamer) -> Self:
        """Standalone mode with any `ChatStreamer` as the model, instead of `use_endpoint`: the host's own (a provider's SDK
        behind it, a test's), which stays the host's -- the agent never closes it. Its answers count as `external` for the
        model's residency. Needs `use_local_profile`. .NET: `UseChatClient`. TypeScript: `useChatStreamer`."""
        raise NotImplementedError("Not ported yet.")

    def use_machine_policy(self, policy: MachinePolicy) -> Self:
        """What IT set for this machine: `build()` refuses an endpoint the policy forbids or does not list, takes away the
        plain-http opt-in where it forbids plain http, and narrows local MCP and skills, with a server too. The app reads the
        policy from its managed location and locks what it sets. .NET: `UseMachinePolicy`."""
        raise NotImplementedError("Not ported yet.")

    def use_local_profile(
        self,
        definition: AgentDefinition,
        own_instructions: str | None = None,
        options: LocalProfileOptions | None = None,
    ) -> Self:
        """The agent's definition for standalone mode (the app's own `contracts/*.json`): its slug, instructions, host tool
        contract and greeting. The person's own instructions, if any, come after the definition's (D7). The person's settings
        (`options`) say whether local MCP servers and skills are on. .NET: `UseLocalProfile`."""
        raise NotImplementedError("Not ported yet.")

    def use_agent(self, agent: str) -> Self:
        raise NotImplementedError("Not ported yet.")

    def add_tools(self, *tools: AgentTool) -> Self:
        """Host tools (see `define_tool`). A name the SDK keeps for its own tools (`RESERVED_TOOL_NAMES`) is refused."""
        raise NotImplementedError("Not ported yet.")

    def add_tool_source(self, source: ToolSource) -> Self:
        raise NotImplementedError("Not ported yet.")

    def use_approvals(self, handler: ApprovalHandler | Callable[[ApprovalRequest], Awaitable[ApprovalDecision]]) -> Self:
        """Who asks the user. Without one every call that needs approval is declined."""
        raise NotImplementedError("Not ported yet.")

    def use_session_store(self, store: SessionStore) -> Self:
        """Where sessions live. By default the signed-in user's own folder (the SDK's file store), so two people on one computer
        never see each other's; a store passed here is used as it is and is the host's to keep apart."""
        raise NotImplementedError("Not ported yet.")

    def use_approval_store(self, store: ApprovalStore) -> Self:
        """Where "Allow always" is kept; by default the signed-in user's own folder."""
        raise NotImplementedError("Not ported yet.")

    def use_audit_log(self, log: AuditLog) -> Self:
        """Where the record of tool calls is kept. On by default for every agent, governed or standalone: a hash-chained, sealed
        log in the person's own folder that every app of the person on this computer writes to (`FileAuditLog`). Pass another
        log for tests (`MemoryAuditLog`) or to keep it in the app's own place. .NET: `AgentBuilder.UseAuditLog`."""
        raise NotImplementedError("Not ported yet.")

    def use_host_data(self, remove: HostDataScopeRemover) -> Self:
        """The host's own data that "Remove my data" (`delete_my_data`) removes with the SDK's: a callback that is told the scope
        and returns how many things it removed. The removal's `folders_removed` counts it. Without this, what the app keeps
        itself stays. It runs on every call of `delete_my_data`, whoever makes it: an app that also calls it for something
        narrower (deleting the chats when the person signs out) removes its own data there too, so it runs that removal from its
        own "Remove my data" instead. .NET: `AgentBuilder.UseHostData`. TypeScript: `useHostData` (see the module docstring)."""
        raise NotImplementedError("Not ported yet.")

    def use_host_data_removal(self, remove: HostDataRemover) -> Self:
        """As `use_host_data`, and the removal is also told the other identities the person ticked, whose data the SDK has just
        removed (so it removes what it keeps for them, such as a sign-in per server). .NET: `UseHostDataRemoval`."""
        raise NotImplementedError("Not ported yet.")

    def use_permission_mode(self, mode: PermissionMode) -> Self:
        """`ask` (the default): calls the tool mode asks about wait for the user. `bypass`: the app's code asks for the server's
        Bypass, with no card but through the same grant: the person signs in a second time (`use_step_up_handler`) and the
        server makes the grant; where the server does not offer Bypass, or the app opens no second sign-in, its sessions run in
        `auto` instead of `ask`. An admin's "Ask first" rule and a tool that asks every time still ask, and so do the gateway's
        own questions. The agent warns once when it starts without the flow."""
        raise NotImplementedError("Not ported yet.")

    def use_step_up_handler(self, handler: StepUpHandler) -> Self:
        """Who opens the second sign-in the server's Bypass needs: it opens the verification page in the system browser -- never
        an iframe of the app's page -- and shows that it waits. An approval handler that is one (`open` and `report`) is used
        when none is given. Without one there is no Bypass, and the agent announces none (`X-Faden-Client-Supports`): the server
        then offers none."""
        raise NotImplementedError("Not ported yet.")

    def use_grant_handler(self, handler: GrantHandler) -> Self:
        """Who draws the grant card (the Bypass confirmation, the work card): `request_grant(offer)`. An approval handler that has
        it is used when none is given. Without one, no grant card is offered."""
        raise NotImplementedError("Not ported yet.")

    def require_host_tool_policy_checks(self) -> Self:
        """Require fresh central host dispatch checks; never fall back to cached policy on an older gateway."""
        raise NotImplementedError("Not ported yet.")

    def use_grant_place_resolver(self, resolver: GrantPlaceResolver) -> Self:
        """A work grant never replaces native resolution, scope or access checks."""
        raise NotImplementedError("Not ported yet.")

    def use_default_tool_mode(self, mode: ToolMode) -> Self:
        """A cap on the mode new sessions start in. Sessions start in the agent's default level from the server (`ask` unless its
        author set another); this can only narrow it, never widen it -- for an app that never starts in `auto`, say."""
        raise NotImplementedError("Not ported yet.")

    def use_max_rounds(self, rounds: int) -> Self:
        """Model calls per turn before the loop stops (default 16)."""
        raise NotImplementedError("Not ported yet.")

    def use_history_budget(self, tokens: int) -> Self:
        """About how many tokens of history a request carries (default 24 000); older turns are left out."""
        raise NotImplementedError("Not ported yet.")

    def use_reasoning(self, effort: ReasoningEffort) -> Self:
        """How much the model reasons before it answers, on every request (default: the model's own). `none` asks for no
        reasoning: a reasoning model answers at once. Models without a setting ignore it."""
        raise NotImplementedError("Not ported yet.")

    def use_logging(self, logger: FadenstackLogger) -> Self:
        """Where the agent logs: profile, tools, each turn, tool and approval, as names, ids, counts, durations and outcomes --
        never a prompt, an answer, reasoning, attachment text, tool arguments or results, a token or who the user is. The same
        events and fields as the .NET SDK's. The client gets the logger too unless it has one (its requests: method, route,
        status, time). Nowhere by default."""
        raise NotImplementedError("Not ported yet.")

    def use_browser_log(self, log: FileLog) -> Self:
        """Keeps the SDK's own log entries on the device: the small log in the OS user's own log folder that `log` writes (see
        `FileLog`). It is the agent's and the client's logger, beside one set with `use_logging` (both get every entry). The
        entries are the SDK's events as they are, with the time: never a prompt, an answer, an argument or a result. "Remove my
        data" deletes the files. Read it with `browser_log.entries()`. .NET: `FadenstackFileLoggerProvider`. TypeScript:
        `useBrowserLog(options)`, which makes its `BrowserLog` itself."""
        raise NotImplementedError("Not ported yet.")

    @property
    def browser_log(self) -> FileLog | None:
        """The log `use_browser_log` set up, to read its entries (a settings page, a support export); None before. TypeScript:
        `browserLog`."""
        raise NotImplementedError("Not ported yet.")

    def use_reasoning_store(self, store: ReasoningStore) -> Self:
        """Where the level of thinking a person picked is kept, per person and agent (`FadenstackAgent.set_reasoning`). By default
        the signed-in user's own file (`FileReasoningStore`) -- unless the host keeps both the sessions and the approvals itself,
        which leaves the pick in memory for the run."""
        raise NotImplementedError("Not ported yet.")

    def use_event_reporting(self, enabled: bool) -> Self:
        """Whether tool runs and approvals (names and counts only), and the app's manifest, are reported to the server. Default
        on."""
        raise NotImplementedError("Not ported yet.")

    def describe_app(self, app: AppDescription) -> Self:
        """The app the agent runs in. When the agent starts it tells the server what the app brings -- its host tools with their
        classes, this context and greeting, the versions -- so the server's admins take new tools in with a click instead of
        typing them; until they do, the server holds them back. (An agent with no contract at all holds nothing back: every tool
        is unclassified then, and asks every time.)"""
        raise NotImplementedError("Not ported yet.")

    def describe_plugins(self, plugins: Sequence[ManifestPlugin]) -> Self:
        """The plugins the app has loaded: name, version and the SHA-256 of each plugin's file (64 hex characters), which the app
        knows and the SDK does not hash itself. They go into the manifest's `device` block when the agent starts, where the
        organisation's administrators see them with the device (the agent's devices in the console) and the person sees them in
        their own app sign-ins. An entry that does not fit the server's limits (name up to 128 characters, version up to 50, at
        most 100 plugins) is left out of the report, and the log says so (kind and reason only). Replaces what was declared
        before. .NET: `DescribePlugins`."""
        raise NotImplementedError("Not ported yet.")

    def add_chat_stage(self, order: int, wrap: ChatStage) -> Self:
        """A stage around the chat at `order` (`StageOrder`)."""
        raise NotImplementedError("Not ported yet.")

    def add_tool_stage(self, order: int, stage: ToolStage) -> Self:
        """A stage around each tool call at `order` (`StageOrder`)."""
        raise NotImplementedError("Not ported yet.")

    def add_hooks(self, hooks: AgentHooks, order: int = 0) -> Self:
        """Hooks (`AgentHooks`): the app's code that sees each model call and tool call, and may make a tool call stricter.
        Before-hooks run in ascending `order`, then in the order added; after-hooks in the reverse order. A hook can never
        approve a call the policy asks about or refuses (`tool_hook` has no such answer), and one that raises is logged and
        ignored."""
        raise NotImplementedError("Not ported yet.")

    def use_hook_content(self, enabled: bool = True) -> Self:
        """Offers content logging: the model-call hooks can see the messages and the answer text, but only while content logging
        is on (`agent.start_content_logging`, a time-limited choice of the person, 8.1). Off by default and after every restart:
        hooks see names, ids, counts, outcomes and times only. .NET: `UseHookContent`."""
        raise NotImplementedError("Not ported yet.")

    def use_content_logging_timers(self, now: Callable[[], datetime], schedule: ContentLoggingSchedule) -> Self:
        """Internal. Tests: the clock and the timer content logging uses, so they can move time by hand."""
        raise NotImplementedError("Not ported yet.")

    def add_tool_service(self, key: ToolServiceKey[T], factory: ToolServiceFactory[T]) -> Self:
        """A service tools get per call (`context.services.get(key)`), made by `factory` on the call's first use. One factory per
        key: a second raises."""
        raise NotImplementedError("Not ported yet.")

    def use_answer_copy_marker(self, create: Callable[[AnswerCopyHost], AnswerCopyMarker]) -> Self:
        """Who marks what the person copies out of a chat (`agent.mark_copy`): `create` is given what it needs of the agent when
        it is first needed. `fadenstack.provenance` sets it; one set later replaces it. .NET: `UseAnswerCopyMarker`."""
        raise NotImplementedError("Not ported yet.")

    def use(self, module: FadenstackModule) -> Self:
        raise NotImplementedError("Not ported yet.")

    def build(self) -> FadenstackAgent:
        raise NotImplementedError("Not ported yet.")

    def use_session_retention(self, retention: SessionRetention) -> Self:
        """How many sessions, and how old, the default session store keeps (default 50 and 90 days). If the server sets limits too
        (`local_retention` in the profile), the stricter of each applies; a limit the server leaves out stays. .NET:
        `AgentBuilder.UseSessionRetention`."""
        raise NotImplementedError("Not ported yet.")

    def use_secret_protector(self, protector: SecretProtector) -> Self:
        """What encrypts the sessions and "Allow always" the SDK keeps. By default the platform's own protector
        (`default_protector`). A host with its own key store passes a protector over it here. Data one protector wrote another
        cannot read."""
        raise NotImplementedError("Not ported yet.")

    def use_store_problem_handler(self, handler: StoreProblemHandler) -> Self:
        """Called when a stored record does not decrypt or cannot be read: the record is treated as absent. Gets no contents."""
        raise NotImplementedError("Not ported yet.")
