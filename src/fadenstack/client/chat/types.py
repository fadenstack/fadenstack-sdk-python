"""The chat messages, options and updates the gateway's chat speaks. TypeScript: `@fadenstack/client` `chat/types.ts`. .NET:
`Fadenstack.Client` chat types.

Messages and tool definitions are wire models (pydantic): dump one for the wire with `model_dump(mode="json",
exclude_unset=True)` (`JsonSchema.to_wire()` for a schema), so a field that was not set is left out and an explicit `None`
is sent as null, as TypeScript's absent and `null`. The `role` and `type` of a message or part are given, as TypeScript
gives them (a default would be left out of that dump). The options and the updates are SDK values. There is no `signal`
option: Python cancels the task.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any, ClassVar, Literal, Protocol, TypeAlias

from pydantic import BaseModel, ConfigDict, Field

from fadenstack.client.governance import GovernanceNotice
from fadenstack.client.provenance.receipts import ReceiptNote
from fadenstack.client.tools.tool_modes import ToolMode

__all__ = [
    "AssistantMessage",
    "ChatMessage",
    "ChatOptions",
    "ChatResponse",
    "ChatStreamer",
    "ChatUpdate",
    "ContentPart",
    "EndpointMarking",
    "EndpointMarkingUpdate",
    "EventUpdate",
    "FadenstackEvent",
    "FinishReason",
    "FinishUpdate",
    "ImageUrl",
    "ImageUrlPart",
    "JsonObjectResponseFormat",
    "JsonSchema",
    "JsonSchemaResponseFormat",
    "NamedToolChoice",
    "ReasoningEffort",
    "ReasoningUpdate",
    "ReceiptUpdate",
    "RefusedUpdate",
    "SystemMessage",
    "TextPart",
    "TextUpdate",
    "ToolCall",
    "ToolCallsUpdate",
    "ToolChoice",
    "ToolChoiceMode",
    "ToolDefinition",
    "ToolMessage",
    "Usage",
    "UsageUpdate",
    "UserMessage",
    "WireToolCall",
    "WireToolFunction",
    "event_kind",
]


class _Wire(BaseModel):
    """What the gateway's JSON objects are: unknown fields are kept."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)


class TextPart(_Wire):
    """A text part of a message."""

    type: Literal["text"]
    text: str


class ImageUrl(_Wire):
    """The address of a picture part: a URL, or a `data:` URL."""

    url: str


class ImageUrlPart(_Wire):
    """A picture part of a message."""

    type: Literal["image_url"]
    image_url: ImageUrl


ContentPart: TypeAlias = Annotated[TextPart | ImageUrlPart, Field(discriminator="type")]


class WireToolFunction(_Wire):
    """The function a tool call names, and its arguments as the model wrote them."""

    name: str
    arguments: str


class WireToolCall(_Wire):
    """A tool call as it is on the wire."""

    id: str
    type: Literal["function"]
    function: WireToolFunction


class SystemMessage(_Wire):
    """A system message."""

    role: Literal["system"]
    content: str


class UserMessage(_Wire):
    """A user message."""

    role: Literal["user"]
    content: str | list[ContentPart]
    name: str | None = None


class AssistantMessage(_Wire):
    """An assistant message: its text, or `None` where it only called tools."""

    role: Literal["assistant"]
    content: str | None
    tool_calls: list[WireToolCall] | None = None


class ToolMessage(_Wire):
    """A tool's result."""

    role: Literal["tool"]
    content: str
    tool_call_id: str


ChatMessage: TypeAlias = Annotated[SystemMessage | UserMessage | AssistantMessage | ToolMessage, Field(discriminator="role")]
"""A chat message in the OpenAI shape the gateway speaks."""


class JsonSchema(_Wire):
    """JSON Schema, as far as tool parameters use it. Any other keyword is kept."""

    type: str | list[str] | None = None
    description: str | None = None
    properties: dict[str, JsonSchema] | None = None
    required: list[str] | None = None
    items: JsonSchema | None = None
    enum: list[object] | None = None
    default: object = None
    minimum: float | None = None
    maximum: float | None = None
    additional_properties: bool | JsonSchema | None = Field(default=None, alias="additionalProperties")
    """TypeScript: `additionalProperties` (the wire's name)."""

    def to_wire(self) -> dict[str, Any]:
        """The schema as JSON, with the keywords that were set and the wire's names."""
        return self.model_dump(mode="json", by_alias=True, exclude_unset=True)


JsonSchema.model_rebuild()


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """A tool the model may call: its name, what it does, and its parameters as JSON Schema."""

    name: str
    description: str | None = None
    parameters: JsonSchema | None = None


@dataclass(frozen=True, slots=True)
class ToolCall:
    """A tool call the model made, assembled whole."""

    id: str
    name: str
    arguments_json: str
    """The arguments as the model wrote them. TypeScript: `argumentsJson`."""
    arguments: dict[str, object] | None
    """The parsed arguments; None when they are not a JSON object (see `arguments_error`)."""
    arguments_error: str | None = None
    """TypeScript: `argumentsError`."""
    index: int | None = None
    """The call's place in the model's answer (the stream's `index`): the gateway may name a call by it."""


@dataclass(frozen=True, slots=True)
class Usage:
    """What an answer cost, in tokens."""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cached_prompt_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class FadenstackEvent:
    """One of the gateway's events (AG-UI vocabulary): a gateway tool starting or ending, citations, a PII notice, a gateway
    round to keep, an approval the gateway waits for, a refused tool."""

    type: str
    """AG-UI type: `TOOL_CALL_START`, `TOOL_CALL_END`, `CUSTOM`."""
    raw: dict[str, object]
    """The whole event, as the gateway sent it."""
    name: str | None = None
    """For `CUSTOM`: `faden.gateway_round`, `faden.approval_required`, ..."""
    value: object = None


def event_kind(event: FadenstackEvent) -> str:
    """`type`, or `name` for a custom event. TypeScript: `eventKind`."""
    return event.name if event.type == "CUSTOM" and event.name else event.type


FinishReason: TypeAlias = str
"""Why an answer ended: `stop`, `length`, `tool_calls`, `content_filter`, or any other text the server sends."""


@dataclass(frozen=True, slots=True)
class EndpointMarking:
    """What an endpoint's answer says about its text watermark (part of D18): whether the request asked for it, whether the
    server confirmed it (xAI's `x-watermark` header, the only per-answer confirmation found), and whether the sampling was
    deterministic (temperature 0 or `top_k` 1), which defeats a watermark."""

    requested: bool
    """The request asked the server for its watermark (SGLang's per-request setting)."""
    deterministic: bool
    """Temperature 0 or `top_k` 1: a watermark may not apply to this answer."""
    confirmed: bool | None = None
    """The server said whether this answer is watermarked (`x-watermark`); None when it said nothing."""


@dataclass(frozen=True, slots=True)
class TextUpdate:
    """A piece of the answer's text."""

    type: ClassVar[Literal["text"]] = "text"
    text: str


@dataclass(frozen=True, slots=True)
class ReasoningUpdate:
    """A piece of the model's reasoning."""

    type: ClassVar[Literal["reasoning"]] = "reasoning"
    text: str


@dataclass(frozen=True, slots=True)
class ToolCallsUpdate:
    """Tool calls, whole, once the model finished writing them."""

    type: ClassVar[Literal["tool_calls"]] = "tool_calls"
    calls: list[ToolCall]


@dataclass(frozen=True, slots=True)
class UsageUpdate:
    """What the answer cost."""

    type: ClassVar[Literal["usage"]] = "usage"
    usage: Usage


@dataclass(frozen=True, slots=True)
class EventUpdate:
    """One of the gateway's events."""

    type: ClassVar[Literal["event"]] = "event"
    event: FadenstackEvent


@dataclass(frozen=True, slots=True)
class RefusedUpdate:
    """The gateway refused the prompt (`prompt_blocked`) or stopped the answer (`response_blocked`)."""

    type: ClassVar[Literal["refused"]] = "refused"
    notice: GovernanceNotice


@dataclass(frozen=True, slots=True)
class ReceiptUpdate:
    """The answer's receipt, which says what made it: the signed receipt from the stream's last event (`faden.provenance`,
    which also comes as an `event` update), or the ids the `x-faden-provenance` header names."""

    type: ClassVar[Literal["receipt"]] = "receipt"
    receipt: ReceiptNote


@dataclass(frozen=True, slots=True)
class FinishUpdate:
    """The answer ended."""

    type: ClassVar[Literal["finish"]] = "finish"
    reason: FinishReason
    response_id: str | None = None
    """TypeScript: `responseId`."""
    model: str | None = None


@dataclass(frozen=True, slots=True)
class EndpointMarkingUpdate:
    """What an answer from a person's own endpoint says about its text watermark (see `EndpointMarking`). A
    `DirectChatClient` sends it once, as the stream's last update; the gateway's client never does. .NET: the trailing update
    whose `AdditionalProperties[FadenstackChatOptions.EndpointMarking]` carries it."""

    type: ClassVar[Literal["endpoint_marking"]] = "endpoint_marking"
    marking: EndpointMarking


ChatUpdate: TypeAlias = (
    TextUpdate
    | ReasoningUpdate
    | ToolCallsUpdate
    | UsageUpdate
    | EventUpdate
    | RefusedUpdate
    | ReceiptUpdate
    | FinishUpdate
    | EndpointMarkingUpdate
)
"""One step of a streamed answer, in order. `type` names the step, as TypeScript's `type` does."""


@dataclass(frozen=True, slots=True)
class ChatResponse:
    """A whole answer."""

    text: str
    reasoning: str
    tool_calls: list[ToolCall]
    """TypeScript: `toolCalls`."""
    events: list[FadenstackEvent]
    receipts: list[ReceiptNote]
    """The answer's receipts: the ids its `x-faden-provenance` header names, and a signed one its events carry."""
    id: str | None = None
    model: str | None = None
    finish_reason: FinishReason | None = None
    """TypeScript: `finishReason`."""
    usage: Usage | None = None
    refused: GovernanceNotice | None = None
    """Set when the gateway refused the prompt or the answer."""
    endpoint_marking: EndpointMarking | None = None
    """Only an answer from a person's own endpoint (`DirectChatClient`): what it says about its text watermark. TypeScript:
    `endpointMarking`."""


class ReasoningEffort(StrEnum):
    """How much a reasoning model thinks first. TypeScript: the string union `ReasoningEffort` (same values)."""

    NONE = "none"
    MINIMAL = "minimal"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"


@dataclass(frozen=True, slots=True)
class JsonObjectResponseFormat:
    """The answer is a JSON object. TypeScript: `{ type: "json_object" }`."""

    type: ClassVar[Literal["json_object"]] = "json_object"


@dataclass(frozen=True, slots=True)
class JsonSchemaResponseFormat:
    """The answer follows a JSON Schema. TypeScript: `{ type: "json_schema"; name?; schema }`."""

    type: ClassVar[Literal["json_schema"]] = "json_schema"
    schema: JsonSchema
    name: str | None = None


class ToolChoiceMode(StrEnum):
    """Whether the model calls a tool. TypeScript: `"auto" | "none" | "required"` (same values)."""

    AUTO = "auto"
    NONE = "none"
    REQUIRED = "required"


@dataclass(frozen=True, slots=True)
class NamedToolChoice:
    """The model must call this tool. TypeScript: `{ name: string }`."""

    name: str


ToolChoice: TypeAlias = ToolChoiceMode | NamedToolChoice
"""How the model is told to choose a tool."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ChatOptions:
    """What one request asks for, beside its messages."""

    model: str | None = None
    """The plain routes' model; an agent's model is the agent's, whatever this says."""
    temperature: float | None = None
    top_p: float | None = None
    """TypeScript: `topP`."""
    max_tokens: int | None = None
    """TypeScript: `maxTokens`."""
    seed: int | None = None
    stop: list[str] | None = None
    reasoning_effort: ReasoningEffort | None = None
    """How much a reasoning model thinks first; `none` answers at once. The gateway maps it per model. TypeScript:
    `reasoningEffort`."""
    response_format: JsonObjectResponseFormat | JsonSchemaResponseFormat | None = None
    """TypeScript: `responseFormat`."""
    tools: list[ToolDefinition] | None = None
    tool_choice: ToolChoice | None = None
    """TypeScript: `toolChoice`."""
    conversation_id: str | None = None
    """Groups usage per conversation without the server keeping it (`X-Faden-Conversation-Id`). TypeScript:
    `conversationId`."""
    turn_id: str | None = None
    """`X-Faden-Turn-Id`. TypeScript: `turnId`."""
    tool_mode: ToolMode | None = None
    """The tool mode for this request (`X-Faden-Tool-Mode`); the client's default otherwise. TypeScript: `toolMode`."""
    session_id: str | None = None
    """A server session, for the plain routes (web chat and API sessions); agents have none. TypeScript: `sessionId`."""
    skills: list[str] | None = None
    """Skills picked by slug for this message (plain routes)."""
    instructions: str | None = None
    """The system message every request starts with: put in front of the messages. Nothing sets it in governed mode (the
    gateway has its own system prompt), so the gateway client's requests do not change; the agent's session sets it above the
    chat stages for a person's own endpoint. .NET: `ChatOptions.Instructions`."""
    unread: bool | None = None
    """Set to `True` on a request whose answer no person reads (a classification, a message between agents): only then may a
    person's own endpoint be asked to leave its text watermark off (`EndpointDialect.watermark_switch_off`, sdk/51 F10).
    Text people read always keeps it. Only `True` counts; nothing else is read as unread, and the gateway's client ignores
    it. .NET: `FadenstackChatOptions.Unread` (the key `faden.unread` in `AdditionalProperties`); TypeScript has a plain
    option. Nothing in the SDK marks a call unread yet."""
    extra: dict[str, object] | None = None
    """More request fields, sent as they are (a `DirectChatClient` passes on only `top_k`, `min_p`, `repetition_penalty`,
    `parallel_tool_calls`)."""


class ChatStreamer(Protocol):
    """Anything that streams answers like the gateway: the chat client, or a stage wrapped around it."""

    def stream(self, messages: Sequence[ChatMessage], options: ChatOptions | None = None) -> AsyncIterator[ChatUpdate]: ...
