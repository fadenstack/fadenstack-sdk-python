"""What the gateway's words do on the device (.NET GovernanceHygieneTests): a refusal is never lost to a missing call id, only a
refusal refuses, the gateway's tool mode only narrows. TypeScript: `test/refusalHygiene.test.ts`.
"""

from __future__ import annotations

from typing import Any

import pytest

from fadenstack.agents.approvals import ApprovalDecision
from fadenstack.agents.session import ChatSession
from fadenstack.agents.transcript import EntryTypes
from fadenstack.client import ToolMode
from fadenstack.testing import FakeModel, FakeModelRequest, FakeReply, last_tool_results
from fadenstack.testing.fake_gateway import FakeToolCall

from .helpers import Setup, setup
from .loop_support import always


def custom(name: str, value: dict[str, Any]) -> dict[str, Any]:
    return {"type": "CUSTOM", "name": name, "value": value}


def two_rounds(first: FakeReply) -> FakeModel:
    """Round one carries `first`, the next rounds answer."""

    def model(request: FakeModelRequest) -> FakeReply:
        return FakeReply(text="OK.") if last_tool_results(request) else first

    return model


def completed(session: ChatSession) -> list[dict[str, str]]:
    return [
        {"id": str(e.data["call_id"]), "outcome": str(e.data["outcome"])}
        for e in session.transcript
        if e.type == EntryTypes.TOOL_COMPLETE and e.data.get("source") != "gateway"
    ]


def sent_result_ids(s: Setup) -> list[str | None]:
    return [m.get("tool_call_id") for m in s.gateway.model_calls[1].messages if m["role"] == "tool"]


def read(page: int, id: str = "") -> FakeToolCall:
    return {"name": "read_page", "id": id, "arguments": {"page": page}}


def approve(_request: object) -> ApprovalDecision:
    return ApprovalDecision.approve()


# -- a gateway refusal is never lost -----------------------------------------------------------------------------------------


async def test_without_a_call_id_it_denies_every_call_of_that_tool_and_the_calls_get_ids_of_their_own() -> None:
    s = await setup(
        {
            "model": two_rounds(
                FakeReply(
                    events=[custom("faden.tool_denied", {"toolCallId": "", "toolCallName": "read_page", "message": "Not here."})],
                    tool_calls=[read(7), read(8), {"name": "write_page", "id": "", "arguments": {"page": 8, "text": "x"}}],
                )
            )
        },
        approve,
    )
    try:
        session = await s.agent.start_session()
        result = await session.send("Go.")
        ids = [f"fs-{result.turn_id}-0-{i}" for i in range(3)]
        assert completed(session) == [
            {"id": ids[0], "outcome": "denied"},
            {"id": ids[1], "outcome": "denied"},
            {"id": ids[2], "outcome": "ok"},
        ]
        assert result.outcome == "tool_denied"
        assert s.pages.pages[8] == "x"
        asked = next(e for e in session.transcript if e.type == EntryTypes.ASSISTANT_MESSAGE)
        assert [c["id"] for c in asked.data["tool_calls"]] == ids  # type: ignore[index, union-attr]
        assert sent_result_ids(s) == ids
    finally:
        await s.agent.dispose()


async def test_names_a_call_by_its_index_when_the_gateway_says_so() -> None:
    s = await setup(
        {
            "model": two_rounds(
                FakeReply(
                    events=[
                        custom(
                            "faden.tool_denied",
                            {"toolCallId": "", "toolCallName": "read_page", "toolCallIndex": 1, "message": "Not this one."},
                        )
                    ],
                    tool_calls=[read(7), read(8)],
                )
            )
        }
    )
    try:
        session = await s.agent.start_session()
        await session.send("Go.")
        assert [c["outcome"] for c in completed(session)] == ["ok", "denied"]
    finally:
        await s.agent.dispose()


async def test_denies_every_call_of_the_tool_when_an_id_is_shared_and_leaves_other_tools_alone() -> None:
    s = await setup(
        {
            "model": two_rounds(
                FakeReply(
                    events=[
                        custom("faden.tool_denied", {"toolCallId": "dup", "toolCallName": "read_page", "message": "Not here."})
                    ],
                    tool_calls=[
                        read(7, "dup"),
                        read(8, "dup"),
                        {"name": "write_page", "id": "unique", "arguments": {"page": 3, "text": "x"}},
                    ],
                )
            )
        },
        approve,
    )
    try:
        session = await s.agent.start_session()
        result = await session.send("Go.")
        assert sent_result_ids(s) == [f"fs-{result.turn_id}-0-0", f"fs-{result.turn_id}-0-1", "unique"]
        assert [c["outcome"] for c in completed(session)] == ["denied", "denied", "ok"]
    finally:
        await s.agent.dispose()


async def test_keeps_unique_ids_and_hits_only_the_call_it_names() -> None:
    s = await setup(
        {
            "model": two_rounds(
                FakeReply(
                    events=[
                        custom(
                            "faden.tool_denied", {"toolCallId": "call-2", "toolCallName": "read_page", "message": "Not that one."}
                        )
                    ],
                    tool_calls=[read(7, "call-1"), read(8, "call-2")],
                )
            )
        }
    )
    try:
        session = await s.agent.start_session()
        await session.send("Go.")
        assert completed(session) == [{"id": "call-1", "outcome": "ok"}, {"id": "call-2", "outcome": "denied"}]
    finally:
        await s.agent.dispose()


async def test_a_mark_without_a_call_id_asks_for_every_call_of_that_tool_as_a_rule() -> None:
    s = await setup(
        {
            "model": two_rounds(
                FakeReply(
                    events=[
                        custom(
                            "faden.approval_required", {"toolCallId": "", "toolCallName": "read_page", "message": "Ask first."}
                        )
                    ],
                    tool_calls=[read(7), read(8)],
                )
            )
        },
        approve,
    )
    try:
        session = await s.agent.start_session()
        result = await session.send("Go.")
        assert [r.call_id for r in s.asked] == [f"fs-{result.turn_id}-0-0", f"fs-{result.turn_id}-0-1"]
        assert all(r.required_by_rule is True and r.reason == "Ask first." for r in s.asked)
    finally:
        await s.agent.dispose()


async def test_several_marks_on_one_call_merge_the_rule_wins_and_the_stricter_class() -> None:
    s = await setup(
        {
            "model": two_rounds(
                FakeReply(
                    events=[
                        custom(
                            "faden.approval_required",
                            {
                                "toolCallId": "c1",
                                "toolCallName": "read_page",
                                "toolClass": "write",
                                "rule": False,
                                "message": "Mode.",
                            },
                        ),
                        custom(
                            "faden.approval_required",
                            {
                                "toolCallId": "c1",
                                "toolCallName": "read_page",
                                "toolClass": "destructive",
                                "rule": True,
                                "message": "Rule.",
                            },
                        ),
                    ],
                    tool_calls=[read(7, "c1")],
                )
            )
        },
        approve,
    )
    try:
        await (await s.agent.start_session()).send("Go.")
        assert len(s.asked) == 1
        asked = s.asked[0]
        assert (asked.tool_class, asked.required_by_rule, asked.reason) == ("destructive", True, "Rule.")
    finally:
        await s.agent.dispose()


# -- only a refusal refuses --------------------------------------------------------------------------------------------------


async def test_a_governance_outcome_nobody_knows_informs_and_the_turn_goes_on() -> None:
    s = await setup(
        {
            "model": always(
                FakeReply(
                    events=[custom("faden.governance", {"outcome": "observe", "stage": "input", "message": "Noted."})],
                    text="Fine.",
                )
            )
        }
    )
    try:
        session = await s.agent.start_session()
        first = await session.send("Hello.")
        assert [first.outcome, first.text, [n.outcome for n in first.notices]] == ["completed", "Fine.", ["observe"]]
        assert next(e for e in session.transcript if e.type == EntryTypes.TURN_END).status == "ok"
        await session.send("And now?")
        assert [m["role"] for m in s.gateway.model_calls[1].messages] == ["user", "assistant", "user"]
    finally:
        await s.agent.dispose()


async def test_a_response_blocked_event_still_refuses() -> None:
    s = await setup({"model": always(FakeReply(text="Secret.", refuse={"stage": "output", "message": "No."}))})
    try:
        result = await (await s.agent.start_session()).send("Hello.")
        assert result.outcome == "response_blocked"
    finally:
        await s.agent.dispose()


# -- the gateway's tool mode only narrows ------------------------------------------------------------------------------------


async def with_mode(tool: str, start: ToolMode, mode: dict[str, Any]) -> tuple[Setup, ChatSession]:
    arguments = {"page": 7} if tool == "read_page" else {"page": 8, "text": "x"}
    s = await setup(
        {
            "model": two_rounds(
                FakeReply(
                    events=[custom("faden.tool_mode", mode)],
                    tool_calls=[FakeToolCall(name=tool, id="call-1", arguments=arguments)],
                )
            )
        },
        approve,
    )
    session = await s.agent.start_session(start)
    await session.send("Go.")
    await s.agent.dispose()
    return s, session


async def test_narrows_the_turn() -> None:
    s, session = await with_mode(
        "write_page",
        ToolMode.AUTO,
        {"tool_mode": "auto", "effective_tool_mode": "read_only", "tool_mode_ceiling": "read_only", "hidden": []},
    )
    assert s.pages.pages[8] == "Figure F2"
    assert s.asked == []
    assert [c["outcome"] for c in completed(session)] == ["denied"]


@pytest.mark.parametrize("effective", ["auto", "bogus"])
async def test_never_widens_the_turn(effective: str) -> None:
    s, _ = await with_mode("write_page", ToolMode.ASK, {"tool_mode": "auto", "effective_tool_mode": effective, "hidden": []})
    assert len(s.asked) == 1  # still ask: a write tool is asked about
    assert s.pages.pages[8] == "x"


async def test_refuses_a_tool_the_gateway_hides_here_too() -> None:
    s, session = await with_mode(
        "read_page", ToolMode.ASK, {"tool_mode": "ask", "effective_tool_mode": "ask", "hidden": ["read_page"]}
    )
    assert s.asked == []
    assert [c["outcome"] for c in completed(session)] == ["denied"]
    assert any(e.type == EntryTypes.GOVERNANCE_NOTICE and e.data["outcome"] == "tool_denied" for e in session.transcript)
