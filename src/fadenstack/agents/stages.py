"""What plugs into an agent: the order of the stages, the chat and tool stages, tool sources, the modules, and what each of
them can see of the running agent. TypeScript: `@fadenstack/agents` `stages.ts`. .NET: `Fadenstack.Agents` (`IToolSource`,
`IChangingToolSource`, `IFadenstackModule`, `ToolInvocation`).

PARITY: TypeScript's `signal` (an `AbortSignal`) is not a parameter here: Python cancels the task (PORTING.md section 5), so
`ToolServiceCall.signal` and the `signal` parameter of `ToolSource.get_tools` are left out. A `ToolInvocation` is a frozen value:
a stage that changes the arguments passes `dataclasses.replace(invocation, arguments=...)` to the next one (TypeScript sets the
property on the same object). `ToolSource.declared` and `dispose` are optional, as in TypeScript: Python cannot say that in one
protocol, so they are protocols of their own (`DeclaringToolSource`, `DisposableToolSource`) that a source may also satisfy.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Protocol, TypeVar, runtime_checkable

from fadenstack.agents.backend import AgentConnection
from fadenstack.agents.machine_policy import MachinePolicy
from fadenstack.agents.tools import AgentTool, ToolCallContext
from fadenstack.client import (
    AgentClientEvent,
    AgentProfile,
    ChatStreamer,
    EndpointServer,
    EndpointWatermarkStatus,
    FadenstackClient,
    GovernanceNotice,
    ToolClass,
)

if TYPE_CHECKING:
    from fadenstack.agents.builder import AgentBuilder, AppDescription

__all__ = [
    "AgentContext",
    "ChangingToolSource",
    "ChatStage",
    "DeclaringToolSource",
    "DisposableToolSource",
    "FadenstackModule",
    "StageOrder",
    "ToolInvocation",
    "ToolInvoker",
    "ToolServiceCall",
    "ToolServiceFactory",
    "ToolSource",
    "ToolStage",
    "is_changing_tool_source",
]

T = TypeVar("T")


class StageOrder:
    """Where a stage sits: the builder owns the order. Outgoing: context -> local PII masking -> provenance (the turn's
    receipts) -> transport. A tool call: approval (the loop) -> unmask arguments -> provenance (did declared content go through
    `place()`) -> run -> mask the result. A lower number is further from the transport; modules pick their slot, not their call
    order. TypeScript: `StageOrder`."""

    CONTEXT: Final = 100
    PII: Final = 200
    PROVENANCE: Final = 300
    CUSTOM: Final = 500


ChatStage = Callable[[ChatStreamer], ChatStreamer]
"""Wraps the chat (e.g. to mask what goes out)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolInvocation:
    """One tool call on its way to the tool."""

    tool: AgentTool
    arguments: dict[str, object]
    """The arguments the tool gets; a stage may replace them (e.g. put masked values back) by passing
    `dataclasses.replace(invocation, arguments=...)` on."""
    tool_class: ToolClass
    """TypeScript: `toolClass`."""
    context: ToolCallContext
    arguments_sha256: str | None = None
    """SHA-256, lowercase hex, of the call's arguments as the model sent them (SDK 0.3.1-rc.4): the same value the hooks get
    (`ToolCallContext.arguments_sha256` of the hooks), the approval card (`ApprovalRequest.arguments_sha256`) and the record of
    tool calls, so a host ties what it looked at, what the person approved and what runs by one value. Taken before any stage
    changes `arguments`. None for a call the SDK makes itself. TypeScript: `argumentsSha256`; mirrors .NET
    `ToolInvocation.ArgumentsSha256`."""


ToolInvoker = Callable[[ToolInvocation], Awaitable[object]]


class ToolStage(Protocol):
    """Wraps a tool call: sees the arguments before, the result after."""

    async def invoke(self, invocation: ToolInvocation, next: ToolInvoker) -> object: ...


class AgentContext(Protocol):
    """What a tool source or module can see of the running agent."""

    @property
    def client(self) -> FadenstackClient:
        """The agent's Fadenstack client. An agent without a server (standalone) has none: this raises there; see
        `server_client`."""
        ...

    @property
    def server_client(self) -> FadenstackClient | None:
        """The agent's Fadenstack client; None for an agent without a server. TypeScript: `serverClient`."""
        ...

    @property
    def connection(self) -> AgentConnection:
        """How the agent is connected (`FadenstackAgent.connection`)."""
        ...

    @property
    def app(self) -> AppDescription | None:
        """The app the agent runs in, as the host described it (`describe_app`); None when it did not."""
        ...

    @property
    def machine_policy(self) -> MachinePolicy:
        """What IT set for this machine (`AgentBuilder.use_machine_policy`); `MachinePolicy.NONE` when the app gave none.
        TypeScript: `machinePolicy`."""
        ...

    @property
    def endpoint_watermark(self) -> EndpointWatermarkStatus | None:
        """For a standalone agent, its connection's text watermark status (`FadenstackAgent.endpoint_watermark`); None with a
        server. TypeScript: `endpointWatermark`."""
        ...

    @property
    def endpoint_server(self) -> EndpointServer | None:
        """For a standalone agent, the kind of server behind its endpoint; None with a server. TypeScript: `endpointServer`."""
        ...

    @property
    def profile(self) -> AgentProfile: ...

    async def report(self, event: AgentClientEvent) -> None:
        """Reports an event to the server (names and counts, never content)."""
        ...

    async def route(self, call: Callable[[], Awaitable[T]]) -> T:
        """For a module of the SDK, not for apps: a call to the server for a module that asks it itself (the provenance routes):
        refused on the device, without a request, while the organisation has the agent turned off, and an `agent_disabled` answer
        turns it off. PARITY: TypeScript's member is optional ("absent in a context a test built"); a Python protocol cannot
        leave a member out, so a context a test builds gives one that runs the call."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolServiceCall:
    """What a tool service's factory knows about the call it serves (`AgentBuilder.add_tool_service`)."""

    tool: AgentTool
    tool_class: ToolClass
    """The class the call runs under: the stricter of the tool's own and the server's. TypeScript: `toolClass`."""
    arguments: Mapping[str, object]
    """The arguments the tool gets (after the stages that change them, once the tool runs)."""
    call_id: str
    """TypeScript: `callId`."""
    session_id: str
    """TypeScript: `sessionId`."""
    turn_id: str
    """TypeScript: `turnId`."""
    agent: AgentContext
    """The running agent: its client and profile."""
    record: Callable[[str, Mapping[str, object]], Awaitable[None]]
    """`await call.record(type, data)` adds an entry of the module's own type (`provenance.placed`) to the session's transcript,
    under this call's turn. Ids, names and counts, never content. A type of the SDK's own (`EntryTypes`) is refused: the
    transcript is what requests are built from."""
    notice: Callable[[GovernanceNotice], Awaitable[None]]
    """`await call.notice(notice)` raises a notice on the turn, for the user (the provenance module's `provenance_refused`), as
    the gateway's are."""


ToolServiceFactory = Callable[[ToolServiceCall], T]
"""Makes a module's service for one call; called on the call's first `services.get(key)`."""


class ToolSource(Protocol):
    """Adds tools once the agent's profile is known, e.g. MCP servers under the agent's policy. A source may also have
    `declared()` (`DeclaringToolSource`) and `dispose()` (`DisposableToolSource`)."""

    async def get_tools(self, context: AgentContext) -> Sequence[AgentTool]:
        """TypeScript: `getTools`."""
        ...


@runtime_checkable
class DeclaringToolSource(Protocol):
    """A tool source with `declared`: the part of TypeScript's `ToolSource` that is optional there."""

    def declared(self) -> Sequence[AgentTool]:
        """The host tools the source brings, before the agent's contract settles them: the app manifest reports them, which is
        how the server learns of tools its contract does not list yet."""
        ...


@runtime_checkable
class DisposableToolSource(Protocol):
    """A tool source with `dispose`: the part of TypeScript's `ToolSource` that is optional there."""

    def dispose(self) -> Awaitable[None] | None:
        """Lets go of what the source holds; a plain function or a coroutine function."""
        ...


@runtime_checkable
class ChangingToolSource(Protocol):
    """A tool source whose tools can change while the agent runs (a setting that switches a group of tools on or off, a list a
    host edits). The agent asks it again at the start of the next turn, never inside a turn, and settles its tools by the same
    rules as at start; a tool that went away is refused with "(name) is no longer available." .NET: `IChangingToolSource`."""

    async def get_tools(self, context: AgentContext) -> Sequence[AgentTool]:
        """TypeScript: `getTools`."""
        ...

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Calls `listener`, from anywhere, when `get_tools` would now answer differently; returns the unsubscribe. TypeScript:
        `onChanged`."""
        ...


def is_changing_tool_source(source: object) -> bool:
    """Whether `source` has an `on_changed` method (TypeScript: a type guard). TypeScript: `isChangingToolSource`."""
    return callable(getattr(source, "on_changed", None))


class FadenstackModule(Protocol):
    """A package that plugs into the agent. It is active only when added to the builder, never by being installed."""

    @property
    def name(self) -> str | None:
        """The name an agent profile's `required_client_modules` uses (`pii.local`, `provenance`), or None."""
        ...

    def configure(self, builder: AgentBuilder) -> None: ...
