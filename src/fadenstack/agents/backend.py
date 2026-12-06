"""What the agent talks to, behind one seam: a Fadenstack server (`ServerBackend`) or the person's own model endpoint. TypeScript:
`@fadenstack/agents` `backend.ts`. .NET: `Fadenstack.Agents/AgentBackend.cs` (`IAgentBackend`).

The `signal` parameters of TypeScript have no counterpart: Python cancels the task.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Protocol, TypeVar

from fadenstack.client import (
    BYPASS_SUPPORTS,
    AgentClientEvent,
    AgentGrant,
    AgentProfile,
    AgentToolInfo,
    AnswerScope,
    AppManifest,
    ChatStreamer,
    ErrorCodes,
    FadenstackApiError,
    FadenstackClient,
    FadenstackLogger,
    GrantExtension,
    GrantList,
    GrantReport,
    GrantRequest,
    HostToolCheck,
    HostToolDecision,
    SkillList,
    StepUpPoll,
    StepUpStarted,
    is_agent_disabled,
)
from fadenstack.client.resources.agent import AgentResource, ManifestReportResult

__all__ = [
    "TURNED_OFF_TEXT",
    "AgentBackend",
    "AgentConnection",
    "AgentSwitch",
    "EventSink",
    "GatewayApprovals",
    "GrantService",
    "HostToolChecks",
    "ProfileSource",
    "ServerBackend",
    "ServerSkills",
    "ServerTools",
    "ServerTransportRules",
    "StepUp",
    "UserSettings",
]

T = TypeVar("T")


class AgentConnection(StrEnum):
    """How an agent is connected (`FadenstackAgent.connection`): to an organisation's Fadenstack server, or to the person's own
    model endpoint. Apps and the UI read it to show or hide the server's parts; nothing decides security by it. .NET:
    `AgentConnection`. TypeScript: the string union `AgentConnection` (same values)."""

    GOVERNED = "governed"
    STANDALONE = "standalone"


class ProfileSource(Protocol):
    """Where the agent's profile comes from."""

    async def get_profile(self) -> AgentProfile: ...


class EventSink(Protocol):
    """Where the agent tells what happened on the device (events) and what the app brings (the manifest)."""

    @property
    def accepts_events(self) -> bool:
        """Whether events go anywhere at all."""
        ...

    async def report(self, events: Sequence[AgentClientEvent]) -> None: ...

    async def report_manifest(self, manifest: AppManifest) -> ManifestReportResult: ...


class UserSettings(Protocol):
    """Where the user's own settings are kept (the language they picked)."""

    async def set_user_language(self, language: str | None) -> str | None: ...


class ServerSkills(Protocol):
    """The skills the organisation's server offers."""

    async def list_skills(self, *, query: str | None = None, limit: int | None = None) -> SkillList: ...


class ServerTools(Protocol):
    """The tools of the organisation's MCP servers the server lists for the user and the agent."""

    async def list_tools(self) -> list[AgentToolInfo] | None:
        """The list; None when the server does not list them (an older one)."""
        ...


class GatewayApprovals(Protocol):
    """Answers a tool approval the gateway holds."""

    async def answer_approval(
        self, approval_id: str, approved: bool, scope: AnswerScope, arguments_sha256: str | None = None
    ) -> None: ...


class HostToolChecks(Protocol):
    """The central policy for a host tool call: prepare, then check again at dispatch."""

    async def check_host_tool(self, check: HostToolCheck) -> HostToolDecision: ...


class GrantService(Protocol):
    """The grants (a stretch of work, a time, Bypass) the server keeps."""

    async def create_grant(
        self, request: GrantRequest, *, conversation_id: str | None = None, step_up_proof: str | None = None
    ) -> AgentGrant: ...

    async def report_grant(self, id: str, calls: Sequence[str]) -> GrantReport: ...

    async def get_grant(self, id: str) -> AgentGrant: ...

    async def extend_grant(self, id: str, extension: GrantExtension) -> AgentGrant: ...

    async def revoke_grant(self, id: str) -> AgentGrant: ...

    async def pause_grant(self, id: str) -> AgentGrant: ...

    async def resume_grant(self, id: str) -> AgentGrant: ...

    async def list_grants(self) -> GrantList: ...


class StepUp(Protocol):
    """The second sign-in Bypass needs."""

    async def start_step_up(self, longest_minutes: int | None = None, client_version: str | None = None) -> StepUpStarted: ...

    async def poll_step_up(self, step_up_code: str) -> StepUpPoll: ...


class AgentBackend(
    ProfileSource,
    EventSink,
    UserSettings,
    ServerSkills,
    ServerTools,
    GatewayApprovals,
    HostToolChecks,
    GrantService,
    StepUp,
    Protocol,
):
    """What the agent talks to, behind one seam: a Fadenstack server (`ServerBackend`) or the person's own model endpoint
    (`LocalBackend`). The agent, its sessions and the UI see the same contracts in both modes. A backend passes the server's
    errors through unchanged: the grant lifecycle, Bypass and the step-up catch them by type. Internal: not exported from the
    package. .NET: `IAgentBackend`.

    The provenance routes are not in it: the provenance package lies above this one, and its own `ServerBackend` reads
    `agent.client` lazily (so a standalone agent fails there, with the clear error, at its first use, not at build).
    """

    @property
    def connection(self) -> AgentConnection: ...

    @property
    def server_client(self) -> FadenstackClient | None:
        """The Fadenstack client, when there is a server; None otherwise. TypeScript: `serverClient`."""
        ...

    @property
    def chat(self) -> ChatStreamer:
        """The model, as a `ChatStreamer`: the base the chat stages wrap."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ServerTransportRules:
    """What the builder tells a server's client about the app (it mutates a host-supplied client's transport; see
    `ServerBackend`)."""

    logger: FadenstackLogger | None
    """Where the client logs too, unless it has a logger."""
    announces_bypass: bool
    """The app opens a second sign-in, so the client names the whole Bypass flow (`X-Faden-Client-Supports`). TypeScript:
    `announcesBypass`."""


class AgentSwitch(Protocol):
    """What the governed backend asks of its agent for the off-switch (core 0.7.1): whether the organisation turned the agent
    off, and the place to say a route just answered `agent_disabled`. .NET: `IAgentSwitch`."""

    @property
    def turned_off(self) -> bool: ...

    def mark_turned_off(self) -> None: ...


TURNED_OFF_TEXT: Final = "Your organisation turned this agent off."
"""What the person reads for a turned-off agent, and what a route refused on the device says. .NET:
`FadenstackAgent.TurnedOffText`."""


class ServerBackend:
    """The governed backend: every call goes to the agent's routes on the Fadenstack server, as it always did. .NET:
    `ServerAgentBackend`."""

    def __init__(self, client: FadenstackClient) -> None:
        self._client = client
        self._switch: AgentSwitch | None = None
        self.connection: AgentConnection = AgentConnection.GOVERNED

    def attach(self, agent: AgentSwitch) -> None:
        """Internal. The agent this backend serves, for the off-switch: while it is off no agent route is asked (but the profile,
        events and manifest)."""
        self._switch = agent

    async def route(self, call: Callable[[], Awaitable[T]], while_off: bool = False) -> T:
        """A route of the agent: refused here, without a request, while the organisation has the agent off; and an
        `agent_disabled` answer turns the agent off for everything else (no retry anywhere). `while_off`: the profile, the events
        and the manifest, which the server still answers. Internal. Also the way a module that asks the server itself (the
        provenance routes) joins the switch."""
        if not while_off and self._switch is not None and self._switch.turned_off:
            raise FadenstackApiError(403, TURNED_OFF_TEXT, code=ErrorCodes.AGENT_DISABLED, type="permission_error")
        try:
            return await call()
        except Exception as error:
            if not while_off and is_agent_disabled(error) and self._switch is not None:
                self._switch.mark_turned_off()
            raise

    def apply_transport_rules(self, rules: ServerTransportRules) -> None:
        """What the builder has always done to the client it is given, a host's own included: the agent's logger joins the
        client's transport (which keeps one it has), and the Bypass flow is announced only where the app can open the second
        sign-in -- the server offers Bypass only to a client that names it. Governed mode only. TypeScript:
        `applyTransportRules`."""
        if rules.logger is not None:
            self._client.transport.use_logger(rules.logger)
        if rules.announces_bypass:
            self._client.transport.announce(*BYPASS_SUPPORTS)

    @property
    def _agent(self) -> AgentResource:
        agent = self._client.agent
        if agent is None:
            raise TypeError("The client has no agent.")
        return agent

    @property
    def server_client(self) -> FadenstackClient:
        return self._client

    @property
    def chat(self) -> ChatStreamer:
        return self._client.chat

    @property
    def accepts_events(self) -> bool:
        return self._client.agent is not None

    async def get_profile(self) -> AgentProfile:
        return await self.route(lambda: self._agent.get_profile(), True)  # noqa: PLW0108

    async def report(self, events: Sequence[AgentClientEvent]) -> None:
        return await self.route(lambda: self._agent.report(events), True)

    async def report_manifest(self, manifest: AppManifest) -> ManifestReportResult:
        return await self.route(lambda: self._agent.report_manifest(manifest), True)

    async def set_user_language(self, language: str | None) -> str | None:
        return await self.route(lambda: self._agent.set_user_language(language))

    async def list_skills(self, *, query: str | None = None, limit: int | None = None) -> SkillList:
        return await self.route(lambda: self._agent.list_skills(query=query, limit=limit))

    async def list_tools(self) -> list[AgentToolInfo] | None:
        return await self.route(lambda: self._agent.list_tools())  # noqa: PLW0108

    async def answer_approval(
        self, approval_id: str, approved: bool, scope: AnswerScope, arguments_sha256: str | None = None
    ) -> None:
        return await self.route(lambda: self._agent.answer_approval(approval_id, approved, scope, arguments_sha256))

    async def check_host_tool(self, check: HostToolCheck) -> HostToolDecision:
        return await self.route(lambda: self._agent.check_host_tool(check))

    async def create_grant(
        self, request: GrantRequest, *, conversation_id: str | None = None, step_up_proof: str | None = None
    ) -> AgentGrant:
        return await self.route(
            lambda: self._agent.create_grant(request, conversation_id=conversation_id, step_up_proof=step_up_proof)
        )

    async def report_grant(self, id: str, calls: Sequence[str]) -> GrantReport:
        return await self.route(lambda: self._agent.report_grant(id, calls))

    async def get_grant(self, id: str) -> AgentGrant:
        return await self.route(lambda: self._agent.get_grant(id))

    async def extend_grant(self, id: str, extension: GrantExtension) -> AgentGrant:
        return await self.route(lambda: self._agent.extend_grant(id, extension))

    async def revoke_grant(self, id: str) -> AgentGrant:
        return await self.route(lambda: self._agent.revoke_grant(id))

    async def pause_grant(self, id: str) -> AgentGrant:
        return await self.route(lambda: self._agent.pause_grant(id))

    async def resume_grant(self, id: str) -> AgentGrant:
        return await self.route(lambda: self._agent.resume_grant(id))

    async def list_grants(self) -> GrantList:
        return await self.route(lambda: self._agent.list_grants())  # noqa: PLW0108

    async def start_step_up(self, longest_minutes: int | None = None, client_version: str | None = None) -> StepUpStarted:
        return await self._agent.start_step_up(longest_minutes, client_version)

    async def poll_step_up(self, step_up_code: str) -> StepUpPoll:
        return await self._agent.poll_step_up(step_up_code)
