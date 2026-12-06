"""An agent served by a Fadenstack server and run on this device: its profile, its tools, and its sessions. TypeScript:
`@fadenstack/agents` `agent.ts`. .NET: `Fadenstack.Agents/FadenstackAgent.cs`.

`PROFILE_MAX_AGE` is ported in full. `FadenstackAgent` is a skeleton: every member, public and internal, with its signature, its
types and the TypeScript documentation, so that the modules that take an agent (the session, the tools, the stages, the grants,
the step-up) type-check against it; its bodies are not ported yet.

The `signal` parameters of TypeScript have no counterpart: Python cancels the task. TypeScript's `@internal` members keep their
plain names here, as everywhere in this package (a module of this package uses them), and their docstrings say "Internal".

PARITY: where TypeScript's agent keeps a browser's parts, this one keeps the .NET SDK's (PORTING.md section 1):

- The default stores (sessions, "Allow always", the record of tool calls, the thinking level, the app records) are files in the
  person's own folders, not IndexedDB databases. `export_my_data` therefore returns the .NET export (a ZIP written to a stream, as
  `write_export` writes it), `my_data_identities` and `delete_my_data` are .NET's, and TypeScript's JSON document export
  (`build_export`) stays in `data_rights` for an app that wants it.
- `browser_log` is the `FileLog` of the builder's `use_browser_log`.
- A time that TypeScript keeps in milliseconds is a `timedelta` (`PROFILE_MAX_AGE`, `approval_answer_timeout`,
  `stop_server_wait`); `clock` returns an aware UTC `datetime`.
- TypeScript has two members called `stopAll`, one static (several agents) and one on the instance. Python has one name per
  class: the instance's is `stop_all`, the static one `stop_all_agents` (.NET: `StopAllAsync(agents)`).
- TypeScript's private helper functions `manifestOutput` and `myDataOptions` are not ported here: they are private to the module,
  and `myDataOptions` only turned an `AbortSignal` into an options object, which Python has no use for.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import datetime, timedelta
from typing import IO, TYPE_CHECKING, Final, TypeVar

from fadenstack.agents.approval_store import ApprovalStore, StoredApproval
from fadenstack.agents.approvals import PermissionMode
from fadenstack.agents.audit import AuditExportFormat, AuditLog, AuditVerification
from fadenstack.agents.backend import AgentBackend, AgentConnection
from fadenstack.agents.chat_retention import ChatRetentionChoice, ChatRetentionState
from fadenstack.agents.content_logging import ContentLogging
from fadenstack.agents.data_rights import DataDeletion, ExportCounts
from fadenstack.agents.file_log import FileLog
from fadenstack.agents.hooks import HookRunner
from fadenstack.agents.machine_policy import MachinePolicy
from fadenstack.agents.my_data import AppDisplayNames, DataScope, MyDataApp, MyDataOptions
from fadenstack.agents.my_data_identities import MyDataIdentity
from fadenstack.agents.reasoning import ReasoningChoices, ReasoningLevel
from fadenstack.agents.reporter import EventReporter
from fadenstack.agents.session_store import SessionStore
from fadenstack.agents.stop_all import StopAllResult
from fadenstack.agents.transcript import SessionInfo
from fadenstack.client import (
    AgentProfile,
    AgentToolInfo,
    EndpointWatermarkStatus,
    FadenstackClient,
    ReasoningEffort,
    SkillOption,
    ToolDefinition,
    ToolMode,
)

if TYPE_CHECKING:
    import httpx2

    from fadenstack.agents.answer_copy import AnswerCopy, MarkedCopy
    from fadenstack.agents.builder import AgentBuilder, AgentSettings, AppDescription
    from fadenstack.agents.grants import AgentGrants, GrantHandler
    from fadenstack.agents.session import ChatSession
    from fadenstack.agents.stages import AgentContext
    from fadenstack.agents.step_up import StepUpHandler, StepUpProofs
    from fadenstack.agents.tools import AgentTool

__all__ = ["PROFILE_MAX_AGE", "FadenstackAgent"]

T = TypeVar("T")

PROFILE_MAX_AGE: Final = timedelta(seconds=60)
"""How old the profile may be when a session starts or opens before it is read again (39 F8). TypeScript:
`PROFILE_MAX_AGE_MS`."""


class FadenstackAgent:
    """An agent served by a Fadenstack server and run on this device: its profile, its tools, and its sessions. The loop runs
    here; every model call goes through the gateway. .NET: `Fadenstack.Agents.FadenstackAgent`.

    A skeleton: the members, their types and their documentation; the bodies are not ported yet. It satisfies `AgentSwitch`
    (`turned_off`, `mark_turned_off`)."""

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
        raise NotImplementedError("Not ported yet.")

    def start_content_logging(self, duration: timedelta) -> None:
        """Switches content logging on for `duration` (15 minutes to 24 hours); it ends by itself, and a new start after a restart
        is needed. The start and its end time are logged without any content. An app's settings call this when the person chooses
        it (`ContentLoggingSettings`); a development setup calls it itself. .NET: `StartContentLogging(TimeSpan)`. TypeScript:
        `startContentLogging(durationMs)`.

        Raises `ContentLoggingError` when the app did not offer content logging, or the machine policy forbids it, and
        `ValueError` when the time is outside 15 minutes to 24 hours."""
        raise NotImplementedError("Not ported yet.")

    def stop_content_logging(self) -> None:
        """Switches content logging off now. Nothing happens when it is off. .NET: `StopContentLogging()`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def turned_off(self) -> bool:
        """Whether the organisation has turned this agent off (core 0.7.1, the off-switch). True once the profile at start says
        `enabled: false`, or any agent route answers 403 `agent_disabled`. Then the running turns stop and the grants end, a new
        turn is refused without a request (outcome `"agent_disabled"`), and the agent makes no further request but its events and
        its manifest: nothing retries. `check_again()` reads the profile again; `enabled: true` clears this. .NET: `TurnedOff`.
        TypeScript: `turnedOff`."""
        raise NotImplementedError("Not ported yet.")

    def on_turned_off_change(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Calls `listener` when `turned_off` changes. Returns the way to stop listening. .NET: `TurnedOffChanged`. TypeScript:
        `onTurnedOffChange`."""
        raise NotImplementedError("Not ported yet.")

    def mark_turned_off(self) -> None:
        """Internal. The agent is off: stops the running turns and ends the grants on this device (the server ended its own,
        `revoked_by: agent_turned_off`; nothing here needs it), then says so. Once; asking the server again would only be
        refused. TypeScript: `markTurnedOff`."""
        raise NotImplementedError("Not ported yet.")

    async def check_again(self) -> bool:
        """The "Try again" of a turned-off agent: reads the profile (the one route the server answers for it). When it says
        `enabled: true` the agent is back on (`turned_off` False, the listeners called); returns the new `turned_off`. A server
        that cannot be reached leaves it as it was. .NET: `CheckAgainAsync`. TypeScript: `checkAgain`."""
        raise NotImplementedError("Not ported yet.")

    async def route(self, call: Callable[[], Awaitable[T]]) -> T:
        """Internal. A call of the agent's own to the server, for a module that asks it itself (the provenance routes): refused
        on the device, without a request, while the organisation has the agent off, and an `agent_disabled` answer turns it off.
        A standalone agent has no server, so the call goes as it is."""
        raise NotImplementedError("Not ported yet.")

    async def stop_all(self) -> StopAllResult:
        """Stops everything this agent does for the person, at once (the emergency stop; release plan 8.11). Every running turn
        in every open chat stops the way the chat's own Stop does (it ends as stopped, a tool call waiting for an answer is
        answered no); then every grant the agent holds for the person ends: the server's (for a time, for a stretch of work,
        plan, Bypass) and each chat's "for this chat" approvals. What the person allowed *always* stays: it is their preference,
        not running authority, and `reset_approvals` forgets it. The part on this device always happens, also offline: a grant
        the server could not be told about is counted (`grants_not_told`), tried once more and never blocks the stop. With the
        agent turned off the server ended its grants itself and is not asked. .NET: `StopAllAsync`. TypeScript: `stopAll`."""
        raise NotImplementedError("Not ported yet.")

    @staticmethod
    async def stop_all_agents(agents: Iterable[FadenstackAgent]) -> StopAllResult:
        """`stop_all` for each of `agents` (an app with more than one): the stops on this device all happen first, then the
        servers are told, at the same time. The result is the sum. .NET: `FadenstackAgent.StopAllAsync(agents)`. TypeScript: the
        static `stopAll` (see the module docstring)."""
        raise NotImplementedError("Not ported yet.")

    @staticmethod
    def create(settings: AgentSettings) -> FadenstackAgent:
        """Internal. The builder's way in: `FadenstackAgent.create_builder()...build()`."""
        raise NotImplementedError("Not ported yet.")

    @staticmethod
    def create_builder() -> AgentBuilder:
        """A new builder. TypeScript: `createBuilder`. .NET: `CreateBuilder`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def slug(self) -> str:
        raise NotImplementedError("Not ported yet.")

    @property
    def client(self) -> FadenstackClient:
        """The agent's Fadenstack client: the server's routes, its options, its transport for a module's own resources. An agent
        without a server has none: this raises there."""
        raise NotImplementedError("Not ported yet.")

    @property
    def server_client(self) -> FadenstackClient | None:
        """The agent's Fadenstack client; None for an agent without a server (on the person's own model endpoint). TypeScript:
        `serverClient`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def endpoint_url(self) -> httpx2.URL | None:
        """The person's own model endpoint (its base) for a standalone agent built with `use_endpoint`; None with a server, or
        with a host's own streamer (`use_chat_streamer`). .NET: `EndpointUrl`. TypeScript: `endpointUrl`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def endpoint_dialect_name(self) -> str | None:
        """The name of a standalone agent's endpoint dialect (`ollama`, `vllm`, `openai-compatible`); None with a Fadenstack
        server or a host's own streamer. For "Report a problem", which names the kind of server and never its address. .NET:
        `EndpointDialectName`. TypeScript: `endpointDialectName`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def browser_log(self) -> FileLog | None:
        """The log `use_browser_log` set up; None without one. "Copy details" of "Report a problem" adds its last entries.
        TypeScript: `browserLog` (a `BrowserLog`)."""
        raise NotImplementedError("Not ported yet.")

    @property
    def endpoint_watermark(self) -> EndpointWatermarkStatus | None:
        """For a standalone agent, whether its connection marks text with the server's watermark: the
        endpoint check's report, else the sourced table by the endpoint's host and dialect. None with a Fadenstack server, whose
        receipts say it per answer. .NET: `EndpointWatermark`. TypeScript: `endpointWatermark`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def machine_policy(self) -> MachinePolicy:
        """What IT set for this machine (`AgentBuilder.use_machine_policy`): modules read its lists (the MCP sources, the skill
        folders); `MachinePolicy.NONE` when the app gave none. .NET: `MachinePolicy`. TypeScript: `machinePolicy`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def connection(self) -> AgentConnection:
        """How the agent is connected: `governed` to an organisation's Fadenstack server, or `standalone` to the person's own
        model endpoint. For showing or hiding the server's parts; nothing decides security by it. .NET: `Connection`."""
        raise NotImplementedError("Not ported yet.")

    async def list_server_tools(self) -> list[AgentToolInfo] | None:
        """The tools of the organisation's MCP servers that the user and this agent can have, with what the agent's tool rules
        make of each (`GET /v1/agents/{agent}/tools`). None when the server does not list them (an older one). .NET:
        `ListServerToolsAsync`. TypeScript: `listServerTools`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def backend(self) -> AgentBackend:
        """Internal. What the agent talks to: the server, or the person's own model endpoint."""
        raise NotImplementedError("Not ported yet.")

    @property
    def app(self) -> AppDescription | None:
        """The app the agent runs in, as the host described it (`describe_app`); None when it did not."""
        raise NotImplementedError("Not ported yet.")

    @property
    def profile(self) -> AgentProfile:
        """The agent's profile, once `start` ran. Raises when it did not (`Call start() first.`)."""
        raise NotImplementedError("Not ported yet.")

    @property
    def is_started(self) -> bool:
        """TypeScript: `isStarted`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def context(self) -> AgentContext:
        """Internal. What tool sources and modules see of the agent, once `start` ran."""
        raise NotImplementedError("Not ported yet.")

    @property
    def permission_mode(self) -> PermissionMode:
        """`ask`, or `bypass` when the app set it (`use_permission_mode`). TypeScript: `permissionMode`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def host_tool_policy_checks(self) -> bool:
        """Once negotiated, loss of policy-check support fails closed until a new authenticated agent is built. TypeScript:
        `hostToolPolicyChecks`."""
        raise NotImplementedError("Not ported yet.")

    async def refresh_policy(self) -> None:
        """Refresh mutable approval controls; an identity/contract change requires a new reviewed agent context. TypeScript:
        `refreshPolicy`."""
        raise NotImplementedError("Not ported yet.")

    async def refresh_profile(self, force: bool = False) -> None:
        """Internal. Reads the profile again when a session starts or opens and it is older than `PROFILE_MAX_AGE` (39 F8): a
        ceiling an administrator lowered, a highest level, or a tool's class or approval reach the next session without a
        restart. The tools of the agent's sources (local MCP) stay as they were. When the server cannot be reached the profile
        held stays: every model call goes through the server anyway, and a session on this device still opens. The agent itself
        -- who it is and who is signed in -- must be the same one; a change raises. An agent that is off reads its profile again
        only when the person tries again (`check_again`, which passes `force`). TypeScript: `refreshProfile`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def last_report_error(self) -> BaseException | None:
        """The last report to the server that failed, for diagnostics (reports never fail a turn). TypeScript:
        `lastReportError`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def tools(self) -> Sequence[AgentTool]:
        """The tools the agent runs, with their effective classes, once started."""
        raise NotImplementedError("Not ported yet.")

    @property
    def step_up_handler(self) -> StepUpHandler | None:
        """Who opens the second sign-in for Bypass: the app's own (`use_step_up_handler`), else the approval handler
        when it is one. Without one there is no Bypass: the agent announces none, and the app runs in `auto`. TypeScript:
        `stepUpHandler`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def grant_handler(self) -> GrantHandler | None:
        """Who draws the grant card (the Bypass confirmation, the work card): the app's own, else the approval handler when it
        does. TypeScript: `grantHandler`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def bypass_offered(self) -> bool:
        """Whether a person may switch approvals off in a conversation with this agent now: the organisation allows
        it, the agent's version goes up to it, and no ceiling is lower -- as the server says in the profile, to a client that
        announced the flow (an agent with a step-up handler does). TypeScript: `bypassOffered`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def ceiling(self) -> ToolMode:
        """The most any session may use: the narrowest of the profile's ceiling and the agent's highest level, where the server
        sets them, else `auto`. A level this SDK does not know reads as `read_only` (the profile's parser), never as none. Bypass
        only where the server offers it (`bypass_offered`); otherwise `auto`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def default_tool_mode(self) -> ToolMode:
        """The mode new sessions start in: the agent's default level from the server (`ask` from an older server, or for a level
        this SDK does not know), no higher than the app's own default (`use_default_tool_mode`) and the ceiling. Never Bypass:
        that is switched on in a conversation, with the person's confirmation. TypeScript: `defaultToolMode`."""
        raise NotImplementedError("Not ported yet.")

    async def start(self) -> None:
        """Loads the profile, checks the modules the agent requires, and settles the tools: host tools outside the agent's
        contract are dropped, the others get the stricter of their own class and the contract's. Without a contract -- or for an
        entry without a risk -- nobody on the server vouched for a tool: it is unclassified, and always asks."""
        raise NotImplementedError("Not ported yet.")

    async def set_user_language(self, language: str | None) -> str | None:
        """Keeps the language the user picked for all their clients and the console (None: each follows its host), and in this
        agent's profile. Returns the language kept. TypeScript: `setUserLanguage`."""
        raise NotImplementedError("Not ported yet.")

    async def list_skills(self, query: str | None = None) -> list[SkillOption]:
        """The skills the user can pick for a message (`SendOptions.skills`); none when the server offers no skills. `query`
        narrows them by name or description on the server. TypeScript: `listSkills`."""
        raise NotImplementedError("Not ported yet.")

    async def restart(self) -> None:
        """Loads the profile again (after a new version was published) and settles the tools anew."""
        raise NotImplementedError("Not ported yet.")

    @property
    def reads_back(self) -> bool:
        """Whether the agent offers `read_result`: its model's window is known (rc.4, compaction part B). .NET: `ReadsBack`.
        TypeScript: `readsBack`."""
        raise NotImplementedError("Not ported yet.")

    def is_gone(self, name: str) -> bool:
        """Whether a tool of this name was offered and went away: a call to it is refused as such, not as unknown. TypeScript:
        `isGone`."""
        raise NotImplementedError("Not ported yet.")

    async def refresh_tools(self) -> None:
        """Internal. Asks the sources that said they changed (`ChangingToolSource`) for their tools again, and settles them as at
        start. Called at the start of a turn, never inside one, so a turn's tools do not change under it. A tool that went away
        stays refused by name. A source that fails keeps the tools it had. TypeScript: `refreshTools`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def reasoning_choices(self) -> ReasoningChoices:
        """The levels of thinking the agent offers: Auto, Off, and Low, Medium and High up to the maximum the profile's
        `ui.reasoning.max` sets, if any (`minimal` caps at none, `max` sets no cap). .NET: `ReasoningChoices`. TypeScript:
        `reasoningChoices`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def reasoning_choice(self) -> ReasoningLevel | None:
        """The level this person picked for this agent, if any, kept per person and agent (in the signed-in user's own
        preferences file, unless the host keeps both stores itself: then for the run only). A pick above a maximum the server set
        later still counts, and is lowered to it. TypeScript: `reasoningChoice`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def reasoning(self) -> ReasoningLevel:
        """How long new messages think: the person's pick, else what the app set with `use_reasoning`, else Auto -- each lowered
        to the server's maximum, if it sets one."""
        raise NotImplementedError("Not ported yet.")

    @property
    def request_effort(self) -> ReasoningEffort | None:
        """Internal. What a request carries when nothing else was set for the session; None (no field) for Auto without a
        maximum. TypeScript: `requestEffort`."""
        raise NotImplementedError("Not ported yet.")

    def effort_for(self, level: ReasoningLevel) -> ReasoningEffort | None:
        """Internal. What a request carries for a level the session was given: Auto is the maximum, if there is one.
        TypeScript: `effortFor`."""
        raise NotImplementedError("Not ported yet.")

    async def set_reasoning(self, level: ReasoningLevel | None) -> ReasoningLevel:
        """Keeps the person's pick for this agent (None forgets it), from the next message on; a running turn is not changed. A
        level the agent does not offer is ignored. Returns the level new messages think at. TypeScript: `setReasoning`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def session_store(self) -> SessionStore:
        """The host's session store, or the default one once `start` knows whose it is. TypeScript: `sessionStore`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def approval_store(self) -> ApprovalStore:
        """The host's store for "Allow always", or the default one once `start` knows whose it is. TypeScript:
        `approvalStore`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def audit(self) -> AuditLog:
        """Internal. The person's record of tool calls: the host's (`use_audit_log`), or the SDK's own once `start` knows whose it
        is (in memory where the host keeps both stores itself). .NET: `FadenstackAgent.Audit`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def sends_arguments_hash(self) -> bool:
        """Internal. Whether the server takes the arguments' hash in its events and answers (`client_events.arguments_sha256`);
        older ones refuse the whole batch. TypeScript: `sendsArgumentsHash`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def audit_retention_days(self) -> int:
        """How long entries of the record of tool calls are kept: the machine policy's `audit_retention_days`, else 180 days.
        .NET: `AuditRetentionDays`. TypeScript: `auditRetentionDays`."""
        raise NotImplementedError("Not ported yet.")

    async def verify_audit(self) -> AuditVerification:
        """Checks the person's record of tool calls on this device: whether every entry reads, links, hashes and seals as it
        should, how many there are and since when. A damaged record names the first entry that does not hold, never its content.
        .NET: `VerifyAuditAsync`. TypeScript: `verifyAudit`."""
        raise NotImplementedError("Not ported yet.")

    async def export_audit(self, format: AuditExportFormat) -> str:
        """The record of tool calls (every app of the person on this device writes into the same one) as a CSV or a
        self-contained HTML page, as text, with the verification result at the top; the host saves it or offers it as a
        download. .NET: `ExportAuditAsync` (to a stream there). TypeScript: `exportAudit`."""
        raise NotImplementedError("Not ported yet.")

    async def prune_audit_if_due(self) -> None:
        """Internal. Removes entries older than `audit_retention_days` at the start and then at most once a day. Never fails the
        caller. TypeScript: `pruneAuditIfDue`."""
        raise NotImplementedError("Not ported yet.")

    async def mark_copy(self, copy: AnswerCopy) -> MarkedCopy:
        """Marks an answer the person copies out of a chat, through the module that marks content (`fadenstack.provenance`), as a
        tool's placement is: the same policy, a record signed by the server (or by this device, without one), a report and a
        transcript entry. Without that module the copy comes back as it is (`marked` False). The chat view calls it for its Copy;
        an app that shows answers in its own view calls it itself, before it puts them on the clipboard. `refused` is set when
        the policy forbids the copy: nothing is to be copied. .NET: `MarkCopyAsync`. TypeScript: `markCopy`."""
        raise NotImplementedError("Not ported yet.")

    async def start_session(self, tool_mode: ToolMode | None = None) -> ChatSession:
        """A new session, in the agent's default mode (`ask`) unless `tool_mode` says otherwise. TypeScript: `startSession`."""
        raise NotImplementedError("Not ported yet.")

    async def open_session(self, session_id: str) -> ChatSession:
        """A session from this device's store, to go on with in its last mode. A conversation whose Bypass grant still lives opens
        in Bypass, with its marker; one without never does (owner, 2026-11-09: parallel chats never break). The grants are read
        from the server first; offline, the copy as it is. TypeScript: `openSession`."""
        raise NotImplementedError("Not ported yet.")

    async def list_sessions(self) -> list[SessionInfo]:
        """This device's sessions of the agent: the signed-in user's, so the agent starts first unless the host keeps them.
        TypeScript: `listSessions`."""
        raise NotImplementedError("Not ported yet.")

    async def delete_session(self, session_id: str) -> None:
        """TypeScript: `deleteSession`."""
        raise NotImplementedError("Not ported yet.")

    async def reset_approvals(self, tool: str | None = None) -> None:
        """Forgets what the user allowed always on this device for this agent: every tool, or `tool` only. (What a chat allowed
        ends with that chat: `ChatSession.reset_approvals`.) TypeScript: `resetApprovals`."""
        raise NotImplementedError("Not ported yet.")

    async def list_approvals(self) -> list[StoredApproval]:
        """What the user allowed always on this device for this agent, for Settings > Approvals (38 section 7); each is ended with
        `reset_approvals`. The grants the server holds are in `grants`. TypeScript: `listApprovals`."""
        raise NotImplementedError("Not ported yet.")

    async def flush(self) -> None:
        """Sends what is left to report."""
        raise NotImplementedError("Not ported yet.")

    async def dispose(self) -> None:
        raise NotImplementedError("Not ported yet.")

    @property
    def chat_retention(self) -> ChatRetentionState:
        """How long old chats are kept on this device, and who decides (`control`). In a standalone agent the person chooses
        (`set_chat_retention`; on, 90 days, 50 chats unless the app's `use_session_retention` says otherwise) unless the machine
        policy fixes it (`chat_retention`). In a governed agent the server decides, as the stricter of its `local_retention` and
        the app's limits, and the person's stored choice is ignored. Call `start` first for the person's own choice and the
        server's limits. .NET: `ChatRetention`. TypeScript: `chatRetention`."""
        raise NotImplementedError("Not ported yet.")

    async def set_chat_retention(self, choice: ChatRetentionChoice) -> ChatRetentionState:
        """Keeps the person's choice for old chats (a standalone agent only), on this device and for this person, and applies it
        at once: when automatic deletion is on, chats beyond the limits go now, except the ones open. Returns the state in force.
        In governed mode, or when the machine policy fixes it, the choice is ignored (nothing is kept) and the state is returned
        as it is. Raises `ValueError` when a limit is not a whole number within its bounds (`chat_retention_choice` checks them).
        .NET: `SetChatRetentionAsync`. TypeScript: `setChatRetention`."""
        raise NotImplementedError("Not ported yet.")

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
        raise NotImplementedError("Not ported yet.")

    async def my_data_apps(self) -> list[MyDataApp]:
        """The apps that use the signed-in person's data on this device, this app first: what a removal of all of it affects, and
        why a removal of this app's data leaves the shared data. An app on an older SDK shows as its agent (`recorded` False).
        .NET: `MyDataAppsAsync`. TypeScript: `myDataApps`."""
        raise NotImplementedError("Not ported yet.")

    async def my_data_identities(self, scope: DataScope) -> list[MyDataIdentity]:
        """The other identities of this device that keep data in `scope`: the person's own AI, and accounts on servers (owner, 20
        Nov 2026). "Remove my data" offers them, none ticked: the device cannot tell whether they are the same person. `THIS_APP`:
        those where this app ran; `ALL_APPS`: every one with data. The identity in use is not among them. A panel names each by
        `is_own_ai` or `server`, never by a user name or id (the object holds none). .NET: `MyDataIdentitiesAsync`. TypeScript:
        `myDataIdentities`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def app_name(self) -> str:
        """The app's name for the person's data: what the host described (`describe_app`), else the slug. .NET: `AppName`.
        TypeScript: `appName`."""
        raise NotImplementedError("Not ported yet.")

    @property
    def app_display_names(self) -> AppDisplayNames | None:
        """The app's names in the panel's languages (`describe_app`'s `display_names`), for the panel's texts only; None when it
        gave none. TypeScript: `appDisplayNames`."""
        raise NotImplementedError("Not ported yet.")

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
        identities (from `my_data_identities`) whose data in the same scope goes too. .NET: `DeleteMyDataAsync`. TypeScript:
        `deleteMyData`."""
        raise NotImplementedError("Not ported yet.")

    def offer(self, mode: ToolMode, session: ChatSession | None = None) -> list[ToolDefinition]:
        """The tools a mode offers the model in `session` (when given): the mode's, and those the tool's scope offers; a tool that
        `makes_pictures` only while `images_available` (read at each round, so a profile that changed `images` or a refusal counts
        from the next one)."""
        raise NotImplementedError("Not ported yet.")

    def find(self, name: str) -> AgentTool | None:
        """The tool of this name a call may run; a picture tool while `images_available` is False is not one (refused as
        unknown)."""
        raise NotImplementedError("Not ported yet.")

    @property
    def images_available(self) -> bool:
        """Whether tools that make pictures (`AgentTool.makes_pictures`) are offered: only for a governed agent whose current
        profile says `images: true` and that the server has not refused with `images_disabled` since (`is_images_disabled`).
        False in standalone (no pictures there yet) and before `start()`. An app that keeps its own list of picture tools (the
        Office add-ins) passes this instead of its own check. .NET: `ImagesAvailable`. TypeScript: `imagesAvailable`."""
        raise NotImplementedError("Not ported yet.")

    def mark_images_refused(self) -> None:
        """Internal. The server refused a picture with `images_disabled`: the picture tools are hidden from the next round on.
        TypeScript: `markImagesRefused`."""
        raise NotImplementedError("Not ported yet.")

    def is_refused_picture_tool(self, name: str) -> bool:
        """Internal. Whether `name` is a picture tool hidden because the server refused pictures (a second call in the round that
        got the refusal). TypeScript: `isRefusedPictureTool`."""
        raise NotImplementedError("Not ported yet.")
