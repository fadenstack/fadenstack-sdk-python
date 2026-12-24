"""An adapter from the agent's own event stream to AG-UI events, so a third-party AG-UI client can render a Fadenstack agent.
TypeScript: `@fadenstack/agents` `agui.ts`. .NET: `Fadenstack.Agents/AgUi/AgUiEvents.cs`, `AgUiJson.cs`.

The SDK's own view models keep using the native `AgentEvent`s.

```python
async for e in ag_ui_events(session.stream("Hello"), thread_id=session.id):
    response.write(f"data: {ag_ui_json(e)}\\n\\n")
```

An error of the source (a stopped turn) ends the stream with `RUN_ERROR` (a cancellation is raised on). A tool call that waits
for the user ends the run with `RUN_FINISHED` and an `interrupt` outcome; the events after the user's answer are a new run
(`RUN_STARTED` with the id `{turn_id}.2`) on the same thread. No secret and no header goes into an event: the arguments and
results of tool calls are what the native events carry; a call's pictures are not sent.
"""

from __future__ import annotations

import dataclasses
import json
import math
import time
from collections.abc import AsyncGenerator, AsyncIterable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum
from typing import Final, cast

from fadenstack.agents.agui_types import (
    AgUiEvent,
    Custom,
    Interrupt,
    InterruptOutcome,
    ReasoningEnd,
    ReasoningMessageContent,
    ReasoningMessageEnd,
    ReasoningMessageStart,
    ReasoningStart,
    RunError,
    RunFinished,
    RunStarted,
    SuccessOutcome,
    TextMessageContent,
    TextMessageEnd,
    TextMessageStart,
    TokenUsage,
    ToolCallArgs,
    ToolCallEnd,
    ToolCallResult,
    ToolCallStart,
)
from fadenstack.agents.events import (
    AgentEvent,
    ApprovalDecided,
    ApprovalRequested,
    ContextTrimmed,
    GatewayEvent,
    NoticeRaised,
    ReasoningDelta,
    TextDelta,
    ToolCallCompleted,
    ToolCallStarted,
    TurnCompleted,
    TurnStarted,
)
from fadenstack.client.chat.types import Usage
from fadenstack.client.errors import is_cancelled_error
from fadenstack.client.governance import GovernanceNotice

__all__ = ["AgUiOptions", "ag_ui_events", "ag_ui_json"]

_MILLISECOND: Final = timedelta(milliseconds=1)


@dataclass(frozen=True, slots=True, kw_only=True)
class AgUiOptions:
    """What `ag_ui_events` needs to know besides the events. TypeScript: `AgUiOptions` (here the keyword-only parameters of
    `ag_ui_events`)."""

    thread_id: str | None = None
    """AG-UI's `threadId`: the conversation. Pass the session's `ChatSession.id`. Left out, the first turn's id stands in."""
    clock: Callable[[], int] | None = None
    """Milliseconds since the Unix epoch for each event's `timestamp`. Left out, the system clock (tests pass a fixed one)."""


def _camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(word.capitalize() for word in rest)


def _wire(value: object) -> object:
    """The value as JSON data with JavaScript's rules: a dataclass as an object of its camelCase fields (None left out, the
    fields marked `always` kept), a whole number as an integer, a number that is not finite as `null`."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        out: dict[str, object] = {}
        for f in sorted(dataclasses.fields(value), key=lambda f: f.name != "type"):  # `type` first, the rest as declared
            item = getattr(value, f.name)
            if item is None and not f.metadata.get("always"):
                continue
            out[_camel(f.name)] = _wire(item)
        return out
    if isinstance(value, Enum):
        return _wire(value.value)
    if isinstance(value, Mapping):
        return {str(key): _wire(item) for key, item in cast("Mapping[object, object]", value).items()}
    if isinstance(value, (list, tuple)):
        return [_wire(item) for item in cast("Sequence[object]", value)]
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return int(value) if value.is_integer() and abs(value) < 1e21 else value
    return value


def _dumps(value: object) -> str:
    return json.dumps(_wire(value), ensure_ascii=False, separators=(",", ":"))


def ag_ui_json(event: AgUiEvent) -> str:
    """The AG-UI JSON of an event: compact, `type` first, `metadata` last (the same text as the .NET SDK writes). Non-ASCII text
    stays as it is. TypeScript: `agUiJson`."""
    return _dumps(event)


# Governance words the SDK keeps for itself (the gateway round it sends back as history, the approval it turns into a card).
_PASSED_THROUGH: Final = frozenset(
    {"faden.citations", "faden.pii", "faden.pii_pictures_unchecked", "faden.attachment_left_out", "faden.provenance"}
)


async def ag_ui_events(
    events: AsyncIterable[AgentEvent], *, thread_id: str | None = None, clock: Callable[[], int] | None = None
) -> AsyncGenerator[AgUiEvent]:
    """Translates the agent's events into AG-UI events. See the module's text. TypeScript: `agUiEvents`."""
    translator = _Translator(AgUiOptions(thread_id=thread_id, clock=clock))
    iterator = aiter(events)
    finished = False
    try:
        while True:
            try:
                item = await anext(iterator)
            except StopAsyncIteration:
                break
            except Exception as error:
                if is_cancelled_error(error):
                    raise
                for out in translator.fail(error):
                    yield out
                finished = True
                return
            for out in translator.translate(item):
                yield out
        finished = True
        for out in translator.end():
            yield out
    finally:
        if not finished:
            close = getattr(iterator, "aclose", None)
            if close is not None:
                await close()


class _Translator:
    def __init__(self, options: AgUiOptions) -> None:
        self._options = options
        self._turn = ""
        self._thread = options.thread_id or ""
        self._run = 0
        self._open = False
        self._messages = 0
        self._text: str | None = None
        self._reasoning: str | None = None
        self._resolved: tuple[str, bool] | None = None
        self._done = False

    def _now(self) -> int:
        return self._options.clock() if self._options.clock is not None else int(time.time() * 1000)

    @property
    def _run_id(self) -> str:
        return self._turn if self._run <= 1 else f"{self._turn}.{self._run}"

    def translate(self, e: AgentEvent) -> list[AgUiEvent]:  # noqa: PLR0915
        out: list[AgUiEvent] = []
        if self._done:
            return out
        if self._turn == "":
            self._turn = e.turn_id
            if self._thread == "":
                self._thread = self._turn
        match e:
            case TurnStarted():
                self._start(out, {"toolMode": e.tool_mode})
            case TextDelta():
                self._start(out)
                self._close_reasoning(out)
                if len(e.text) > 0:
                    if self._text is None:
                        self._text = self._next_message()
                        out.append(TextMessageStart(timestamp=self._now(), message_id=self._text, role="assistant"))
                    out.append(TextMessageContent(timestamp=self._now(), message_id=self._text, delta=e.text))
            case ReasoningDelta():
                self._start(out)
                self._close_text(out)
                if len(e.text) > 0:
                    if self._reasoning is None:
                        self._reasoning = self._next_message()
                        out.append(ReasoningStart(timestamp=self._now(), message_id=self._reasoning))
                        out.append(ReasoningMessageStart(timestamp=self._now(), message_id=self._reasoning, role="reasoning"))
                    out.append(ReasoningMessageContent(timestamp=self._now(), message_id=self._reasoning, delta=e.text))
            case ToolCallStarted():
                self._start(out)
                self._close_messages(out)
                out.append(
                    ToolCallStart(
                        timestamp=self._now(),
                        tool_call_id=e.call_id,
                        tool_call_name=e.name,
                        metadata={"toolClass": e.tool_class, "source": e.source},
                    )
                )
                out.append(ToolCallArgs(timestamp=self._now(), tool_call_id=e.call_id, delta=_dumps(e.arguments)))
                out.append(ToolCallEnd(timestamp=self._now(), tool_call_id=e.call_id))
            case ToolCallCompleted():
                self._start(out)
                self._close_messages(out)
                out.append(
                    ToolCallResult(
                        timestamp=self._now(),
                        message_id=f"{self._turn}-result-{e.call_id}",
                        tool_call_id=e.call_id,
                        content=e.result if e.result is not None else "",
                        role="tool",
                        metadata={"outcome": e.outcome, "durationMs": int(e.duration / _MILLISECOND)},
                    )
                )
            case ApprovalRequested():
                self._start(out)
                self._close_messages(out)
                r = e.request
                interrupt = Interrupt(
                    id=r.call_id,
                    reason="approval_required",
                    message=r.reason if len(r.reason) > 0 else None,
                    tool_call_id=r.call_id,
                    metadata={"toolName": r.tool_name, "toolClass": r.tool_class, "source": r.source},
                )
                out.append(
                    RunFinished(
                        timestamp=self._now(),
                        thread_id=self._thread,
                        run_id=self._run_id,
                        outcome=InterruptOutcome(interrupts=(interrupt,)),
                    )
                )
                self._open = False
            case ApprovalDecided():
                self._close_messages(out)
                self._resolved = (e.request.call_id, e.decision.approved)
            case NoticeRaised():
                self._start(out)
                self._close_messages(out)
                out.append(Custom(timestamp=self._now(), name="faden.notice", value=_notice_value(e.notice)))
            case GatewayEvent():
                if e.event.type == "CUSTOM" and e.event.name is not None and e.event.name in _PASSED_THROUGH:
                    self._start(out)
                    self._close_messages(out)
                    out.append(Custom(timestamp=self._now(), name=e.event.name, value=e.event.value))
            case ContextTrimmed():
                pass  # counts for an app's own screen; AG-UI has no event for them
            case TurnCompleted():
                self._start(out)
                self._close_messages(out)
                usage = _usage_of(e.result.usage)
                out.append(
                    RunFinished(
                        timestamp=self._now(),
                        thread_id=self._thread,
                        run_id=self._run_id,
                        result={"outcome": e.result.outcome},
                        outcome=SuccessOutcome(),
                        usage=usage,
                    )
                )
                self._open = False
                self._done = True
        return out

    def fail(self, error: BaseException) -> list[AgUiEvent]:
        out: list[AgUiEvent] = []
        if self._done:
            return out
        self._start(out)
        self._close_messages(out)
        out.append(RunError(timestamp=self._now(), message=str(error)))
        self._open = False
        self._done = True
        return out

    def end(self) -> list[AgUiEvent]:
        out: list[AgUiEvent] = []
        self._close_messages(out)
        return out

    def _next_message(self) -> str:
        self._messages += 1
        return f"{self._turn}-m{self._messages}"

    # A run is open from its RUN_STARTED to its RUN_FINISHED. The first event of a run after an interrupt opens the next one.
    def _start(self, out: list[AgUiEvent], metadata: Mapping[str, object] | None = None) -> None:
        if self._open:
            return
        self._run += 1
        self._open = True
        if self._resolved is not None and self._run > 1:
            metadata = {"resumes": {"interruptId": self._resolved[0], "approved": self._resolved[1]}}
        self._resolved = None
        out.append(RunStarted(timestamp=self._now(), thread_id=self._thread, run_id=self._run_id, metadata=metadata))

    def _close_text(self, out: list[AgUiEvent]) -> None:
        if self._text is not None:
            out.append(TextMessageEnd(timestamp=self._now(), message_id=self._text))
            self._text = None

    def _close_reasoning(self, out: list[AgUiEvent]) -> None:
        if self._reasoning is not None:
            out.append(ReasoningMessageEnd(timestamp=self._now(), message_id=self._reasoning))
            out.append(ReasoningEnd(timestamp=self._now(), message_id=self._reasoning))
            self._reasoning = None

    def _close_messages(self, out: list[AgUiEvent]) -> None:
        self._close_reasoning(out)
        self._close_text(out)


def _notice_value(notice: GovernanceNotice) -> dict[str, object]:
    value: dict[str, object] = {"outcome": notice.outcome}
    if notice.stage is not None:
        value["stage"] = notice.stage
    if notice.category is not None:
        value["category"] = notice.category
    value["message"] = notice.message
    if notice.decision_id is not None:
        value["decisionId"] = notice.decision_id
    if notice.request_id is not None:
        value["requestId"] = notice.request_id
    if notice.retry_after is not None:
        value["retryAfterMs"] = int(notice.retry_after / _MILLISECOND)
    if notice.code is not None:
        value["code"] = notice.code
    return value


def _usage_of(usage: Usage | None) -> Sequence[TokenUsage] | None:
    if usage is None:
        return None
    return [TokenUsage(input_tokens=usage.prompt_tokens, output_tokens=usage.completion_tokens, total_tokens=usage.total_tokens)]
