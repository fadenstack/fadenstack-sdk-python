"""Added for the port: the agent events, directly. TypeScript tests them through a whole agent; the tags and fields are those of
`events.ts` and .NET's `AgentEvents.cs`."""

import dataclasses
import typing
from datetime import timedelta

import pytest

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
from fadenstack.client.provenance.receipts import ReferenceReceiptNote

REQUEST = ApprovalRequest(call_id="c", tool_name="t", tool_class=ToolClass.READ, source="host", reason="r")
RESULT = AgentResult(turn_id="t1", outcome=ChatOutcome.COMPLETED, text="Done.")

EVENTS: list[AgentEvent] = [
    TurnStarted(turn_id="t1", tool_mode=ToolMode.ASK),
    TextDelta(turn_id="t1", text="a"),
    ReasoningDelta(turn_id="t1", text="b"),
    ToolCallStarted(turn_id="t1", call_id="c", name="n", tool_class=ToolClass.READ, source="host"),
    ToolCallCompleted(
        turn_id="t1", call_id="c", name="n", source="host", outcome=ToolOutcome.OK, duration=timedelta(milliseconds=3)
    ),
    ApprovalRequested(turn_id="t1", request=REQUEST),
    ApprovalDecided(turn_id="t1", request=REQUEST, decision=ApprovalDecision.approve()),
    NoticeRaised(turn_id="t1", notice=GovernanceNotice(outcome="o", message="m")),
    GatewayEvent(turn_id="t1", event=FadenstackEvent(type="CUSTOM", raw={})),
    ContextTrimmed(turn_id="t1", turns_dropped=1, results_cut=2, results_stubbed=3, retried=False),
    TurnCompleted(turn_id="t1", result=RESULT),
]
TAGS = [
    "turn_started",
    "text",
    "reasoning",
    "tool_started",
    "tool_completed",
    "approval_requested",
    "approval_decided",
    "notice",
    "gateway_event",
    "context_trimmed",
    "turn_completed",
]


def test_the_union_has_the_eleven_members_with_typescript_s_tags_in_order() -> None:
    assert [e.type for e in EVENTS] == TAGS
    assert len({type(e) for e in EVENTS}) == 11
    assert set(typing.get_args(AgentEvent)) == {type(e) for e in EVENTS}


@pytest.mark.parametrize("event", EVENTS, ids=TAGS)
def test_every_event_names_its_turn_and_is_frozen_and_keyword_only(event: AgentEvent) -> None:
    assert event.turn_id == "t1"
    field = next(f for f in dataclasses.fields(event) if f.name == "turn_id")
    assert field.kw_only is True
    with pytest.raises(dataclasses.FrozenInstanceError):
        event.turn_id = "t2"  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(TypeError):
        type(event)("t1")  # type: ignore[call-arg]  # pyright: ignore[reportCallIssue]


def test_the_fields_of_each_event() -> None:
    first = EVENTS[3]
    assert isinstance(first, ToolCallStarted)
    assert dict(first.arguments) == {}
    started = ToolCallStarted(turn_id="t", call_id="c", name="n", tool_class=ToolClass.WRITE, source="mcp", arguments={"a": 1})
    assert dict(started.arguments) == {"a": 1}
    done = ToolCallCompleted(
        turn_id="t", call_id="c", name="n", source="gateway", outcome=ToolOutcome.CANCELLED, duration=timedelta(seconds=1)
    )
    assert done.result is None
    assert done.duration == timedelta(seconds=1)
    trimmed = EVENTS[9]
    assert isinstance(trimmed, ContextTrimmed)
    assert (trimmed.turns_dropped, trimmed.results_cut, trimmed.results_stubbed, trimmed.retried) == (1, 2, 3, False)


def test_the_outcomes_of_a_tool_call_have_the_wire_values() -> None:
    assert [o.value for o in ToolOutcome] == ["ok", "error", "denied", "cancelled"]
    assert ToolOutcome.DENIED == "denied"


def test_a_result_has_empty_notices_receipts_and_no_usage_unless_given() -> None:
    assert RESULT.notices == ()
    assert RESULT.receipts == ()
    assert RESULT.usage is None
    full = AgentResult(
        turn_id="t",
        outcome=ChatOutcome.TOOL_DENIED,
        text="x",
        notices=(GovernanceNotice(outcome="tool_denied", message="m"),),
        usage=Usage(prompt_tokens=1, completion_tokens=2, total_tokens=3),
        receipts=(ReferenceReceiptNote(receipt_id="r1"),),
    )
    assert full.notices[0].outcome == "tool_denied"
    assert full.usage is not None
    assert full.usage.total_tokens == 3
    assert full.receipts == (ReferenceReceiptNote(receipt_id="r1"),)
