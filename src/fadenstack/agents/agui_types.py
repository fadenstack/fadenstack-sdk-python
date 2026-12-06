"""AG-UI event shapes the adapter writes, as our own types. TypeScript: `@fadenstack/agents` `aguiTypes.ts`. .NET:
`Fadenstack.Agents/AgUi/AgUiEvent.cs`.

They follow AG-UI 1.0.4: the same fields and optionality, `type` the plain string. This package has no run-time dependency on
`ag-ui-protocol`; the test suite checks what `ag_ui_json` writes against its `ag_ui.core` models (a development dependency).
The wire is camelCase (`threadId`, `messageId`): `ag_ui_json` writes the names; here they are `snake_case`.

`ag_ui_json` writes `type` first and then the fields in the order they are declared here (`timestamp`, the event's own fields,
`metadata`), as TypeScript writes them. A field that is None is left out.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, TypeAlias

__all__ = [
    "AgUiEvent",
    "CancelledOutcome",
    "Custom",
    "Interrupt",
    "InterruptOutcome",
    "ReasoningEnd",
    "ReasoningMessageContent",
    "ReasoningMessageEnd",
    "ReasoningMessageStart",
    "ReasoningStart",
    "RunError",
    "RunFinished",
    "RunFinishedOutcome",
    "RunStarted",
    "SuccessOutcome",
    "TextMessageContent",
    "TextMessageEnd",
    "TextMessageStart",
    "TokenUsage",
    "ToolCallArgs",
    "ToolCallEnd",
    "ToolCallResult",
    "ToolCallStart",
]


@dataclass(frozen=True, slots=True, kw_only=True)
class TokenUsage:
    """Token counts of one provider and model (AG-UI 1.0.4). TypeScript: `TokenUsage`."""

    provider: str | None = None
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    reasoning_tokens: int | None = None
    cached_input_tokens: int | None = None
    cache_write_input_tokens: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Interrupt:
    """What a run that stopped for the user waits for (AG-UI 1.0.4). TypeScript: `Interrupt`. .NET: `AgUiInterrupt`."""

    id: str
    reason: str
    subagent_run_id: str | None = None
    message: str | None = None
    tool_call_id: str | None = None
    response_schema: Mapping[str, object] | None = None
    expires_at: str | None = None
    metadata: Mapping[str, object] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class SuccessOutcome:
    """The run succeeded (AG-UI 1.0.4). TypeScript: the `success` member of `RunFinishedOutcome`."""

    pending_tool_call_ids: Sequence[str] | None = None
    type: Literal["success"] = "success"


@dataclass(frozen=True, slots=True, kw_only=True)
class InterruptOutcome:
    """The run stopped for the user (AG-UI 1.0.4). TypeScript: the `interrupt` member of `RunFinishedOutcome`."""

    interrupts: Sequence[Interrupt]
    type: Literal["interrupt"] = "interrupt"


@dataclass(frozen=True, slots=True, kw_only=True)
class CancelledOutcome:
    """The run was cancelled (AG-UI 1.0.4). TypeScript: the `cancelled` member of `RunFinishedOutcome`."""

    type: Literal["cancelled"] = "cancelled"


RunFinishedOutcome: TypeAlias = SuccessOutcome | InterruptOutcome | CancelledOutcome
"""Why a run ended (AG-UI 1.0.4)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RunStarted:
    """A run begins (a turn of the agent). A run that resumes after an interrupt is a new run on the same thread. TypeScript:
    `RunStartedEvent` (`RUN_STARTED`). .NET: `RunStarted`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    thread_id: str
    run_id: str
    protocol_version: str | None = None
    parent_run_id: str | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["RUN_STARTED"] = "RUN_STARTED"


@dataclass(frozen=True, slots=True, kw_only=True)
class RunFinished:
    """A run ends. TypeScript: `RunFinishedEvent` (`RUN_FINISHED`). .NET: `RunFinished`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    thread_id: str
    run_id: str
    result: object = None
    outcome: RunFinishedOutcome | None = None
    usage: Sequence[TokenUsage] | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["RUN_FINISHED"] = "RUN_FINISHED"


@dataclass(frozen=True, slots=True, kw_only=True)
class RunError:
    """A run failed. A stopped turn (an exception from the stream) ends this way. TypeScript: `RunErrorEvent` (`RUN_ERROR`).
    .NET: `RunError`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    message: str
    code: str | None = None
    usage: Sequence[TokenUsage] | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["RUN_ERROR"] = "RUN_ERROR"


@dataclass(frozen=True, slots=True, kw_only=True)
class TextMessageStart:
    """TypeScript: `TextMessageStartEvent` (`TEXT_MESSAGE_START`). .NET: `TextMessageStart`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    message_id: str
    role: Literal["developer", "system", "assistant", "user"] | None = None
    name: str | None = None
    subagent_run_id: str | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["TEXT_MESSAGE_START"] = "TEXT_MESSAGE_START"


@dataclass(frozen=True, slots=True, kw_only=True)
class TextMessageContent:
    """TypeScript: `TextMessageContentEvent` (`TEXT_MESSAGE_CONTENT`). .NET: `TextMessageContent`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    message_id: str
    delta: str
    subagent_run_id: str | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["TEXT_MESSAGE_CONTENT"] = "TEXT_MESSAGE_CONTENT"


@dataclass(frozen=True, slots=True, kw_only=True)
class TextMessageEnd:
    """TypeScript: `TextMessageEndEvent` (`TEXT_MESSAGE_END`). .NET: `TextMessageEnd`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    message_id: str
    subagent_run_id: str | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["TEXT_MESSAGE_END"] = "TEXT_MESSAGE_END"


@dataclass(frozen=True, slots=True, kw_only=True)
class ReasoningStart:
    """TypeScript: `ReasoningStartEvent` (`REASONING_START`). .NET: `ReasoningStart`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    message_id: str
    subagent_run_id: str | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["REASONING_START"] = "REASONING_START"


@dataclass(frozen=True, slots=True, kw_only=True)
class ReasoningMessageStart:
    """TypeScript: `ReasoningMessageStartEvent` (`REASONING_MESSAGE_START`). .NET: `ReasoningMessageStart`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    message_id: str
    role: Literal["reasoning"] = "reasoning"
    subagent_run_id: str | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["REASONING_MESSAGE_START"] = "REASONING_MESSAGE_START"


@dataclass(frozen=True, slots=True, kw_only=True)
class ReasoningMessageContent:
    """TypeScript: `ReasoningMessageContentEvent` (`REASONING_MESSAGE_CONTENT`). .NET: `ReasoningMessageContent`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    message_id: str
    delta: str
    subagent_run_id: str | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["REASONING_MESSAGE_CONTENT"] = "REASONING_MESSAGE_CONTENT"


@dataclass(frozen=True, slots=True, kw_only=True)
class ReasoningMessageEnd:
    """TypeScript: `ReasoningMessageEndEvent` (`REASONING_MESSAGE_END`). .NET: `ReasoningMessageEnd`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    message_id: str
    subagent_run_id: str | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["REASONING_MESSAGE_END"] = "REASONING_MESSAGE_END"


@dataclass(frozen=True, slots=True, kw_only=True)
class ReasoningEnd:
    """TypeScript: `ReasoningEndEvent` (`REASONING_END`). .NET: `ReasoningEnd`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    message_id: str
    subagent_run_id: str | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["REASONING_END"] = "REASONING_END"


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCallStart:
    """TypeScript: `ToolCallStartEvent` (`TOOL_CALL_START`). .NET: `ToolCallStart`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    tool_call_id: str
    tool_call_name: str
    parent_message_id: str | None = None
    subagent_run_id: str | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["TOOL_CALL_START"] = "TOOL_CALL_START"


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCallArgs:
    """The call's arguments as one JSON text (`delta`). TypeScript: `ToolCallArgsEvent` (`TOOL_CALL_ARGS`). .NET:
    `ToolCallArgs`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    tool_call_id: str
    delta: str
    subagent_run_id: str | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["TOOL_CALL_ARGS"] = "TOOL_CALL_ARGS"


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCallEnd:
    """TypeScript: `ToolCallEndEvent` (`TOOL_CALL_END`). .NET: `ToolCallEnd`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    tool_call_id: str
    subagent_run_id: str | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["TOOL_CALL_END"] = "TOOL_CALL_END"


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCallResult:
    """TypeScript: `ToolCallResultEvent` (`TOOL_CALL_RESULT`). .NET: `ToolCallResult`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    message_id: str
    tool_call_id: str
    content: str
    """The adapter writes text; AG-UI also allows content parts, which this package never emits."""
    role: Literal["tool"] | None = None
    subagent_run_id: str | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["TOOL_CALL_RESULT"] = "TOOL_CALL_RESULT"


@dataclass(frozen=True, slots=True, kw_only=True)
class Custom:
    """What AG-UI has no event for (a governance notice, a citation list, a mark): a name with the `faden.` prefix and a
    value. The value is always written, as `null` when it is None. TypeScript: `CustomEvent` (`CUSTOM`). .NET: `Custom`."""

    timestamp: int | None = None
    """Milliseconds since the Unix epoch."""
    name: str
    value: object = field(default=None, metadata={"always": True})
    subagent_run_id: str | None = None
    raw_event: object = None
    metadata: Mapping[str, object] | None = None
    type: Literal["CUSTOM"] = "CUSTOM"


AgUiEvent: TypeAlias = (
    RunStarted
    | RunFinished
    | RunError
    | TextMessageStart
    | TextMessageContent
    | TextMessageEnd
    | ReasoningStart
    | ReasoningMessageStart
    | ReasoningMessageContent
    | ReasoningMessageEnd
    | ReasoningEnd
    | ToolCallStart
    | ToolCallArgs
    | ToolCallEnd
    | ToolCallResult
    | Custom
)
"""An AG-UI event in the JSON a third-party AG-UI client reads (shapes of AG-UI 1.0.4)."""
