"""What happens during a turn, in order, for a UI to render (AG-UI's vocabulary in our own types). TypeScript:
`@fadenstack/agents` `events.ts`. .NET: `Fadenstack.Agents/AgentEvents.cs`.

`AgentEvent` is the union of the eleven event classes below, each with the TypeScript tag in `type`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Literal, TypeAlias

from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.client.chat.types import FadenstackEvent, Usage
from fadenstack.client.governance import ChatOutcome, GovernanceNotice
from fadenstack.client.provenance import ReceiptNote
from fadenstack.client.tools.tool_modes import ToolClass, ToolMode

__all__ = [
    "AgentEvent",
    "AgentResult",
    "ApprovalDecided",
    "ApprovalRequested",
    "ContextTrimmed",
    "GatewayEvent",
    "NoticeRaised",
    "ReasoningDelta",
    "TextDelta",
    "ToolCallCompleted",
    "ToolCallStarted",
    "ToolOutcome",
    "TurnCompleted",
    "TurnStarted",
]

_NO_ARGUMENTS: Final[Mapping[str, object]] = MappingProxyType({})


class ToolOutcome(StrEnum):
    """How a tool call ended. TypeScript: the string union `ToolOutcome` (same values)."""

    OK = "ok"
    ERROR = "error"
    DENIED = "denied"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentResult:
    """How a turn ended. A refusal is a result, not an error. TypeScript: `AgentResult`."""

    turn_id: str
    outcome: ChatOutcome
    text: str
    """The answer's text (what was shown before a refusal, for a refused answer)."""
    notices: tuple[GovernanceNotice, ...] = ()
    usage: Usage | None = None
    receipts: tuple[ReceiptNote, ...] = ()
    """The receipts of the turn's answers, in order: what the server said made them (none from a server that sends none)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnStarted:
    """A turn begins. TypeScript: the `turn_started` event."""

    turn_id: str
    tool_mode: ToolMode
    type: Literal["turn_started"] = "turn_started"


@dataclass(frozen=True, slots=True, kw_only=True)
class TextDelta:
    """A piece of the answer's text. TypeScript: the `text` event."""

    turn_id: str
    text: str
    type: Literal["text"] = "text"


@dataclass(frozen=True, slots=True, kw_only=True)
class ReasoningDelta:
    """A piece of the model's reasoning. TypeScript: the `reasoning` event."""

    turn_id: str
    text: str
    type: Literal["reasoning"] = "reasoning"


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCallStarted:
    """A tool starts: one of the agent's (`host`, `mcp`) or one the gateway runs (`gateway`). TypeScript: the `tool_started`
    event."""

    turn_id: str
    call_id: str
    name: str
    tool_class: ToolClass
    source: str
    arguments: Mapping[str, object] = field(default_factory=lambda: _NO_ARGUMENTS)
    type: Literal["tool_started"] = "tool_started"


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCallCompleted:
    """A tool ended: `ok`, `error`, `denied` or `cancelled`. Its duration leaves out the wait for an approval. TypeScript: the
    `tool_completed` event."""

    turn_id: str
    call_id: str
    name: str
    source: str
    outcome: ToolOutcome
    duration: timedelta
    """TypeScript: `durationMs`."""
    result: str | None = None
    type: Literal["tool_completed"] = "tool_completed"


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalRequested:
    """A call waits for the user; the approval handler is asked right after. TypeScript: the `approval_requested` event."""

    turn_id: str
    request: ApprovalRequest
    type: Literal["approval_requested"] = "approval_requested"


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalDecided:
    """The user decided about a call that waited. TypeScript: the `approval_decided` event."""

    turn_id: str
    request: ApprovalRequest
    decision: ApprovalDecision
    type: Literal["approval_decided"] = "approval_decided"


@dataclass(frozen=True, slots=True, kw_only=True)
class NoticeRaised:
    """A refusal, a limit, or a model call that ended with nothing (`empty_answer`), to show on the turn. TypeScript: the
    `notice` event."""

    turn_id: str
    notice: GovernanceNotice
    type: Literal["notice"] = "notice"


@dataclass(frozen=True, slots=True, kw_only=True)
class GatewayEvent:
    """Any other gateway event (citations, a PII notice, events core does not know yet). TypeScript: the `gateway_event`
    event."""

    turn_id: str
    event: FadenstackEvent
    type: Literal["gateway_event"] = "gateway_event"


@dataclass(frozen=True, slots=True, kw_only=True)
class ContextTrimmed:
    """The model's requests leave part of the chat out to fit its window, or no longer do (sdk 0.3.1-rc.4, compaction): how
    many of the oldest turns go (a line tells the model so), how many tool results are cut to their share, and whether the
    session went down to 75% of its budget after the model refused a request as too long. Counts only, said when they change,
    never sent to a server; an app can tell the person. TypeScript: the `context_trimmed` event. .NET: `ContextTrimmed`."""

    turn_id: str
    turns_dropped: int
    results_cut: int
    results_stubbed: int
    retried: bool
    type: Literal["context_trimmed"] = "context_trimmed"


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnCompleted:
    """A turn ended. TypeScript: the `turn_completed` event."""

    turn_id: str
    result: AgentResult
    type: Literal["turn_completed"] = "turn_completed"


AgentEvent: TypeAlias = (
    TurnStarted
    | TextDelta
    | ReasoningDelta
    | ToolCallStarted
    | ToolCallCompleted
    | ApprovalRequested
    | ApprovalDecided
    | NoticeRaised
    | GatewayEvent
    | ContextTrimmed
    | TurnCompleted
)
"""What happens during a turn, in order, for a UI to render (AG-UI's vocabulary in our own types). Every event names its turn."""
