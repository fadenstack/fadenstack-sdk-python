"""AG-UI events: the golden files in `fixtures/agui` are the same bytes as the .NET SDK's AgUi tests and the TypeScript SDK's
`test/agui`, one JSON event per line. TypeScript: `test/agui.test.ts`.

Adaptations: TypeScript validates with `@ag-ui/core`'s `EventSchemas` and checks the interfaces at the type level; here every
emitted line is parsed into the matching `ag_ui.core` event model (the dev dependency `ag-ui-protocol`), and the added test of
the second section checks each class's wire names against those models. TypeScript's `AbortError` is a task cancellation here
(`asyncio.CancelledError`). The golden files are not rewritten by the tests (TypeScript can, with `FADEN_UPDATE_GOLDEN=1`).

Added for the port: the second section, which covers `ag_ui_json`, `AgUiOptions` and the translator's branches that the golden
files do not reach.
"""

import asyncio
import dataclasses
import json
from collections.abc import AsyncIterator, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from ag_ui import core
from pydantic import TypeAdapter

from fadenstack.agents import agui_types
from fadenstack.agents.agui import AgUiOptions, _camel, ag_ui_events, ag_ui_json
from fadenstack.agents.agui_types import (
    AgUiEvent,
    CancelledOutcome,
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
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.events import (
    AgentEvent,
    AgentResult,
    ApprovalDecided,
    ApprovalRequested,
    ContextTrimmed,
    GatewayEvent,
    NoticeRaised,
    ReasoningDelta,
    TextDelta,
    ToolCallCompleted,
    ToolCallStarted,
    ToolOutcome,
    TurnCompleted,
    TurnStarted,
)
from fadenstack.client import ChatOutcome, FadenstackEvent, GovernanceNotice, ToolClass, ToolMode, Usage

FIXTURES = Path(__file__).parent / "fixtures" / "agui"
T = "turn-1"
LS = chr(0x2028)  # JSON.stringify writes a line separator as it is
CORE_EVENT: TypeAdapter[Any] = TypeAdapter(core.Event)


async def source(events: Sequence[AgentEvent], failure: BaseException | None = None) -> AsyncIterator[AgentEvent]:
    for e in events:
        yield e
    if failure is not None:
        raise failure


async def run(events: Sequence[AgentEvent], failure: BaseException | None = None) -> str:
    now = 1_700_000_000_000
    out: list[AgUiEvent] = []

    def clock() -> int:
        nonlocal now
        now += 1
        return now - 1

    async for e in ag_ui_events(source(events, failure), thread_id="thread-1", clock=clock):
        out.append(e)
    # Every event must be a valid event of ag_ui.core (AG-UI 1.0.4), and nothing the adapter wrote may be lost on the way.
    for e in out:
        wire = json.loads(ag_ui_json(e))
        parsed = CORE_EVENT.validate_python(wire)
        assert parsed.model_dump(mode="json", by_alias=True, exclude_unset=True) == wire
    return "".join(ag_ui_json(e) + "\n" for e in out)


def golden(name: str, actual: str) -> None:
    path = FIXTURES / f"{name}.jsonl"
    assert path.exists()
    assert actual == path.read_bytes().decode("utf-8")


started = TurnStarted(turn_id=T, tool_mode=ToolMode.ASK)


def done(outcome: ChatOutcome, text: str, usage: bool = True) -> TurnCompleted:
    return TurnCompleted(
        turn_id=T,
        result=AgentResult(
            turn_id=T,
            outcome=outcome,
            text=text,
            notices=(),
            usage=Usage(prompt_tokens=12, completion_tokens=5, total_tokens=17) if usage else None,
            receipts=(),
        ),
    )


request = ApprovalRequest(
    session_id="thread-1",
    turn_id=T,
    call_id="call-2",
    tool_name="delete_page",
    tool_class=ToolClass.DESTRUCTIVE,
    source="host",
    reason="Deleting cannot be undone.",
    arguments={"page": 8},
)


async def test_text_with_reasoning_before_it() -> None:
    golden(
        "text",
        await run(
            [
                started,
                ReasoningDelta(turn_id=T, text="Greeting "),
                ReasoningDelta(turn_id=T, text="the user."),
                TextDelta(turn_id=T, text="Hello <b>wor"),
                TextDelta(turn_id=T, text='ld</b> & "all" - café\nBye'),
                done(ChatOutcome.COMPLETED, 'Hello <b>world</b> & "all" - café\nBye'),
            ]
        ),
    )


async def test_a_tool_call_and_its_result() -> None:
    golden(
        "tool",
        await run(
            [
                started,
                TextDelta(turn_id=T, text="Let me look."),
                ToolCallStarted(
                    turn_id=T,
                    call_id="call-1",
                    name="read_page",
                    tool_class=ToolClass.READ,
                    source="host",
                    arguments={"page": 7, "note": "a<b"},
                ),
                ToolCallCompleted(
                    turn_id=T,
                    call_id="call-1",
                    name="read_page",
                    source="host",
                    outcome=ToolOutcome.OK,
                    result="Table T1, 4 rows",
                    duration=timedelta(milliseconds=12),
                ),
                TextDelta(turn_id=T, text="Four rows."),
                done(ChatOutcome.COMPLETED, "Let me look.Four rows."),
            ]
        ),
    )


async def test_an_approval_ends_the_run_with_an_interrupt_and_the_answer_resumes_on_a_new_run() -> None:
    golden(
        "approval",
        await run(
            [
                started,
                ToolCallStarted(
                    turn_id=T,
                    call_id="call-2",
                    name="delete_page",
                    tool_class=ToolClass.DESTRUCTIVE,
                    source="host",
                    arguments={"page": 8},
                ),
                ApprovalRequested(turn_id=T, request=request),
                ApprovalDecided(turn_id=T, request=request, decision=ApprovalDecision(approved=True)),
                ToolCallCompleted(
                    turn_id=T,
                    call_id="call-2",
                    name="delete_page",
                    source="host",
                    outcome=ToolOutcome.OK,
                    result="deleted",
                    duration=timedelta(milliseconds=3),
                ),
                TextDelta(turn_id=T, text="Deleted."),
                done(ChatOutcome.COMPLETED, "Deleted."),
            ]
        ),
    )


async def test_an_error_of_the_stream_ends_the_run_with_run_error() -> None:
    golden("error", await run([started, TextDelta(turn_id=T, text="Partial")], RuntimeError("The model call failed.")))


async def test_notices_and_gateway_words_become_faden_custom_events_the_gateway_round_stays_out() -> None:
    golden(
        "notice",
        await run(
            [
                started,
                GatewayEvent(
                    turn_id=T,
                    event=FadenstackEvent(
                        type="CUSTOM",
                        name="faden.citations",
                        value={"tool": "knowledge_search", "sources": [{"source": "a.pdf", "score": 0.9}]},
                        raw={},
                    ),
                ),
                GatewayEvent(
                    turn_id=T,
                    event=FadenstackEvent(type="CUSTOM", name="faden.gateway_round", value={"messages": []}, raw={}),
                ),
                GatewayEvent(turn_id=T, event=FadenstackEvent(type="TOOL_CALL_START", raw={})),
                NoticeRaised(
                    turn_id=T,
                    notice=GovernanceNotice(
                        outcome="response_blocked",
                        stage="output",
                        category="pii",
                        message="Answer withheld.",
                        request_id="req-1",
                    ),
                ),
                done(ChatOutcome.RESPONSE_BLOCKED, "", usage=False),
            ]
        ),
    )


async def test_an_abort_is_raised_on_not_turned_into_run_error() -> None:
    with pytest.raises(asyncio.CancelledError):
        await run([started], asyncio.CancelledError())


# Added for the port.


def lines(text: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in text.splitlines()]


async def test_ag_ui_json_writes_type_first_compact_keeps_non_ascii_and_leaves_none_out() -> None:
    event = TextMessageContent(message_id="m", delta=f"café {LS} 中", timestamp=5, metadata={"a": 1})
    text = ag_ui_json(event)
    assert text == '{"type":"TEXT_MESSAGE_CONTENT","timestamp":5,"messageId":"m","delta":"café ' + LS + ' 中","metadata":{"a":1}}'
    assert ag_ui_json(TextMessageEnd(message_id="m")) == '{"type":"TEXT_MESSAGE_END","messageId":"m"}'


def test_ag_ui_json_writes_a_custom_event_s_none_value_as_null_and_numbers_as_javascript_does() -> None:
    assert ag_ui_json(Custom(name="faden.x", value=None)) == '{"type":"CUSTOM","name":"faden.x","value":null}'
    value = {"whole": 3.0, "half": 0.5, "nan": float("nan"), "flag": True, "none": None, "list": (1, 2.0)}
    assert ag_ui_json(Custom(name="n", value=value)) == (
        '{"type":"CUSTOM","name":"n","value":{"whole":3,"half":0.5,"nan":null,"flag":true,"none":null,"list":[1,2]}}'
    )


def test_ag_ui_json_writes_the_outcomes() -> None:
    interrupt = Interrupt(id="c", reason="approval_required", message="m", tool_call_id="c", metadata={"source": "host"})
    assert ag_ui_json(RunFinished(thread_id="t", run_id="r", outcome=InterruptOutcome(interrupts=(interrupt,)))) == (
        '{"type":"RUN_FINISHED","threadId":"t","runId":"r","outcome":{"type":"interrupt","interrupts":'
        '[{"id":"c","reason":"approval_required","message":"m","toolCallId":"c","metadata":{"source":"host"}}]}}'
    )
    assert ag_ui_json(RunFinished(thread_id="t", run_id="r", outcome=SuccessOutcome(pending_tool_call_ids=("a",)))) == (
        '{"type":"RUN_FINISHED","threadId":"t","runId":"r","outcome":{"type":"success","pendingToolCallIds":["a"]}}'
    )
    assert ag_ui_json(RunFinished(thread_id="t", run_id="r", outcome=CancelledOutcome())) == (
        '{"type":"RUN_FINISHED","threadId":"t","runId":"r","outcome":{"type":"cancelled"}}'
    )
    usage = TokenUsage(input_tokens=1, output_tokens=2, total_tokens=3)
    assert ag_ui_json(RunError(message="x", code="c", usage=(usage,))) == (
        '{"type":"RUN_ERROR","message":"x","code":"c","usage":[{"inputTokens":1,"outputTokens":2,"totalTokens":3}]}'
    )


def test_camel_names() -> None:
    assert _camel("thread_id") == "threadId"
    assert _camel("cache_write_input_tokens") == "cacheWriteInputTokens"
    assert _camel("delta") == "delta"


ALL_EVENTS: list[AgUiEvent] = [
    RunStarted(timestamp=1, thread_id="t", run_id="r", protocol_version="1", parent_run_id="p", metadata={"a": 1}),
    RunFinished(
        timestamp=1,
        thread_id="t",
        run_id="r",
        result={"outcome": "completed"},
        outcome=SuccessOutcome(pending_tool_call_ids=("c",)),
        usage=(
            TokenUsage(
                provider="p",
                model="m",
                input_tokens=1,
                output_tokens=2,
                total_tokens=3,
                reasoning_tokens=1,
                cached_input_tokens=1,
                cache_write_input_tokens=1,
            ),
        ),
        metadata={"a": 1},
    ),
    RunFinished(
        thread_id="t",
        run_id="r",
        outcome=InterruptOutcome(
            interrupts=(
                Interrupt(
                    id="i",
                    reason="r",
                    subagent_run_id="s",
                    message="m",
                    tool_call_id="c",
                    response_schema={"type": "object"},
                    expires_at="2026-12-06T00:00:00Z",
                    metadata={"a": 1},
                ),
            )
        ),
    ),
    RunFinished(thread_id="t", run_id="r", outcome=CancelledOutcome()),
    RunError(timestamp=1, message="m", code="c", usage=(TokenUsage(input_tokens=1),), metadata={"a": 1}),
    TextMessageStart(timestamp=1, message_id="m", role="assistant", name="n", subagent_run_id="s", metadata={"a": 1}),
    TextMessageContent(timestamp=1, message_id="m", delta="d", subagent_run_id="s", metadata={"a": 1}),
    TextMessageEnd(timestamp=1, message_id="m", subagent_run_id="s", metadata={"a": 1}),
    ReasoningStart(timestamp=1, message_id="m", subagent_run_id="s", metadata={"a": 1}),
    ReasoningMessageStart(timestamp=1, message_id="m", subagent_run_id="s", metadata={"a": 1}),
    ReasoningMessageContent(timestamp=1, message_id="m", delta="d", subagent_run_id="s", metadata={"a": 1}),
    ReasoningMessageEnd(timestamp=1, message_id="m", subagent_run_id="s", metadata={"a": 1}),
    ReasoningEnd(timestamp=1, message_id="m", subagent_run_id="s", metadata={"a": 1}),
    ToolCallStart(
        timestamp=1, tool_call_id="c", tool_call_name="n", parent_message_id="p", subagent_run_id="s", metadata={"a": 1}
    ),
    ToolCallArgs(timestamp=1, tool_call_id="c", delta="{}", subagent_run_id="s", metadata={"a": 1}),
    ToolCallEnd(timestamp=1, tool_call_id="c", subagent_run_id="s", metadata={"a": 1}),
    ToolCallResult(
        timestamp=1, message_id="m", tool_call_id="c", content="x", role="tool", subagent_run_id="s", metadata={"a": 1}
    ),
    Custom(timestamp=1, name="n", value={"a": [1, "b", None]}, subagent_run_id="s", metadata={"a": 1}),
]


@pytest.mark.parametrize("event", ALL_EVENTS, ids=lambda e: f"{e.type}-{ALL_EVENTS.index(e)}")
def test_every_class_with_every_field_is_a_valid_ag_ui_core_event_and_loses_nothing(event: AgUiEvent) -> None:
    wire = json.loads(ag_ui_json(event))
    parsed = CORE_EVENT.validate_python(wire)
    assert parsed.model_dump(mode="json", by_alias=True, exclude_unset=True) == wire
    assert wire["type"] == event.type


def test_the_union_has_exactly_the_sixteen_core_event_types_the_adapter_emits() -> None:
    ours = {e.type for e in ALL_EVENTS}
    assert len(ours) == 16
    assert ours <= {t.value for t in core.EventType}


@pytest.mark.parametrize(
    "ours",
    [
        agui_types.RunStarted,
        agui_types.RunFinished,
        agui_types.RunError,
        agui_types.TextMessageStart,
        agui_types.TextMessageContent,
        agui_types.TextMessageEnd,
        agui_types.ReasoningStart,
        agui_types.ReasoningMessageStart,
        agui_types.ReasoningMessageContent,
        agui_types.ReasoningMessageEnd,
        agui_types.ReasoningEnd,
        agui_types.ToolCallStart,
        agui_types.ToolCallArgs,
        agui_types.ToolCallEnd,
        agui_types.ToolCallResult,
        agui_types.Custom,
    ],
)
def test_each_class_carries_no_key_ag_ui_core_does_not_know(ours: type) -> None:
    theirs = getattr(core, f"{ours.__name__}Event")
    known = {field.alias or name for name, field in theirs.model_fields.items()}
    mine = {_camel(f.name) for f in dataclasses.fields(ours)}
    assert mine <= known


async def test_the_thread_id_stands_in_with_the_first_turn_s_id_and_the_clock_is_the_system_s() -> None:
    out = [e async for e in ag_ui_events(source([started, done(ChatOutcome.COMPLETED, "")]))]
    assert [e.type for e in out] == ["RUN_STARTED", "RUN_FINISHED"]
    assert isinstance(out[0], RunStarted)
    assert out[0].thread_id == T
    assert isinstance(out[0].timestamp, int)
    assert out[0].timestamp > 1_700_000_000_000


def test_options_keep_what_they_are_given() -> None:
    options = AgUiOptions(thread_id="t", clock=lambda: 1)
    assert options.thread_id == "t"
    assert options.clock is not None
    assert options.clock() == 1
    assert AgUiOptions().thread_id is None


async def test_empty_text_opens_no_message_and_text_closes_reasoning_and_the_other_way_round() -> None:
    text = await run(
        [
            started,
            TextDelta(turn_id=T, text=""),
            ReasoningDelta(turn_id=T, text=""),
            ReasoningDelta(turn_id=T, text="think"),
            TextDelta(turn_id=T, text="say"),
            ReasoningDelta(turn_id=T, text="again"),
            done(ChatOutcome.COMPLETED, "say"),
        ]
    )
    assert [(e["type"], e.get("messageId")) for e in lines(text)] == [
        ("RUN_STARTED", None),
        ("REASONING_START", "turn-1-m1"),
        ("REASONING_MESSAGE_START", "turn-1-m1"),
        ("REASONING_MESSAGE_CONTENT", "turn-1-m1"),
        ("REASONING_MESSAGE_END", "turn-1-m1"),
        ("REASONING_END", "turn-1-m1"),
        ("TEXT_MESSAGE_START", "turn-1-m2"),
        ("TEXT_MESSAGE_CONTENT", "turn-1-m2"),
        ("TEXT_MESSAGE_END", "turn-1-m2"),
        ("REASONING_START", "turn-1-m3"),
        ("REASONING_MESSAGE_START", "turn-1-m3"),
        ("REASONING_MESSAGE_CONTENT", "turn-1-m3"),
        ("REASONING_MESSAGE_END", "turn-1-m3"),
        ("REASONING_END", "turn-1-m3"),
        ("RUN_FINISHED", None),
    ]


async def test_a_stream_that_ends_without_a_completed_turn_closes_the_open_message_and_writes_no_run_finished() -> None:
    text = await run([started, TextDelta(turn_id=T, text="Partial")])
    assert [e["type"] for e in lines(text)] == ["RUN_STARTED", "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END"]


async def test_events_after_the_completed_turn_are_dropped() -> None:
    text = await run([started, done(ChatOutcome.COMPLETED, ""), TextDelta(turn_id=T, text="late")])
    assert [e["type"] for e in lines(text)] == ["RUN_STARTED", "RUN_FINISHED"]


async def test_context_trimmed_has_no_ag_ui_event() -> None:
    trimmed = ContextTrimmed(turn_id=T, turns_dropped=2, results_cut=1, results_stubbed=1, retried=True)
    text = await run([started, trimmed, done(ChatOutcome.COMPLETED, "")])
    assert [e["type"] for e in lines(text)] == ["RUN_STARTED", "RUN_FINISHED"]


async def test_an_interrupt_without_a_reason_has_no_message_and_a_declined_answer_resumes_as_not_approved() -> None:
    silent = ApprovalRequest(call_id="c", tool_name="t", tool_class=ToolClass.WRITE, source="mcp", reason="")
    text = await run(
        [
            started,
            ApprovalRequested(turn_id=T, request=silent),
            ApprovalDecided(turn_id=T, request=silent, decision=ApprovalDecision.deny("no")),
            TextDelta(turn_id=T, text="ok"),
            done(ChatOutcome.COMPLETED, "ok"),
        ]
    )
    events = lines(text)
    interrupt = events[1]["outcome"]["interrupts"][0]
    assert "message" not in interrupt
    assert interrupt["metadata"] == {"toolName": "t", "toolClass": "write", "source": "mcp"}
    assert events[2]["runId"] == "turn-1.2"
    assert events[2]["metadata"] == {"resumes": {"interruptId": "c", "approved": False}}
    assert events[-1]["runId"] == "turn-1.2"


async def test_a_gateway_custom_word_without_a_value_is_written_with_null() -> None:
    text = await run([started, GatewayEvent(turn_id=T, event=FadenstackEvent(type="CUSTOM", name="faden.pii", raw={}))])
    assert lines(text)[1] == {"type": "CUSTOM", "timestamp": 1_700_000_000_001, "name": "faden.pii", "value": None}


async def test_a_gateway_event_without_a_name_or_of_another_type_is_left_out() -> None:
    text = await run(
        [
            started,
            GatewayEvent(turn_id=T, event=FadenstackEvent(type="CUSTOM", raw={})),
            GatewayEvent(turn_id=T, event=FadenstackEvent(type="TOOL_CALL_END", name="faden.pii", raw={})),
        ]
    )
    assert [e["type"] for e in lines(text)] == ["RUN_STARTED"]


async def test_a_notice_writes_every_field_in_order_and_the_retry_wait_in_whole_milliseconds() -> None:
    notice = GovernanceNotice(
        outcome="rate_limited",
        message="Slow down.",
        stage="input",
        category="limit",
        decision_id="d",
        request_id="r",
        retry_after=timedelta(milliseconds=2500, microseconds=900),
    )
    text = await run([started, NoticeRaised(turn_id=T, notice=notice)])
    value = lines(text)[1]["value"]
    assert list(value) == ["outcome", "stage", "category", "message", "decisionId", "requestId", "retryAfterMs"]
    assert value["retryAfterMs"] == 2500

    coded = lines(await run([started, NoticeRaised(turn_id=T, notice=dataclasses.replace(notice, code="shared_ai_busy"))]))[1]
    assert list(coded["value"])[-1] == "code"  # after the wait, as TypeScript writes it
    assert coded["value"]["code"] == "shared_ai_busy"


async def test_a_tool_result_without_text_is_empty_and_its_duration_is_truncated_to_milliseconds() -> None:
    done_call = ToolCallCompleted(
        turn_id=T,
        call_id="c",
        name="n",
        source="host",
        outcome=ToolOutcome.DENIED,
        result=None,
        duration=timedelta(milliseconds=7, microseconds=900),
    )
    text = await run([started, done_call])
    result = lines(text)[1]
    assert result["content"] == ""
    assert result["messageId"] == "turn-1-result-c"
    assert result["metadata"] == {"outcome": "denied", "durationMs": 7}


async def test_a_failure_before_any_event_opens_a_run_and_ends_it_with_run_error_using_the_error_s_text() -> None:
    text = await run([], ValueError("boom"))
    events = lines(text)
    assert [e["type"] for e in events] == ["RUN_STARTED", "RUN_ERROR"]
    assert events[1]["message"] == "boom"


async def test_closing_the_stream_early_closes_the_source() -> None:
    closed: list[bool] = []

    async def endless() -> AsyncIterator[AgentEvent]:
        try:
            yield started
            while True:
                yield TextDelta(turn_id=T, text="x")
        finally:
            closed.append(True)

    stream = ag_ui_events(endless())
    assert (await anext(stream)).type == "RUN_STARTED"
    await stream.aclose()
    assert closed == [True]
