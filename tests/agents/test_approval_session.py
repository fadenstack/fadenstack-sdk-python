"""Approval requests carry their session. TypeScript: `test/approvalSession.test.ts`.

S-1 (.NET `ApprovalRequest.SessionId` / `TurnId`, `ChatSession.Approvals`): a request names its session, so a screen with
several chats hands it to the chat that owns it.
"""

from __future__ import annotations

from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest, approvals_from
from fadenstack.agents.transcript import EntryTypes
from fadenstack.testing import FakeModelRequest, FakeReply, last_tool_results

from .approval_support import isolated_storage as isolated_storage  # noqa: PLC0414 -- an autouse fixture
from .approval_support import show
from .helpers import setup


def write(request: FakeModelRequest) -> FakeReply:
    if last_tool_results(request):
        return FakeReply(text="Done.")
    return FakeReply(tool_calls=[{"name": "write_page", "arguments": {"page": 8, "text": "x"}}])


def delete_in_the_gateway(request: FakeModelRequest) -> FakeReply:
    if last_tool_results(request):
        return FakeReply(text="Done.")
    return FakeReply(
        gateway_tool={
            "name": "mcp_wiki.delete",
            "approval": {"message": "Delete", "rule": False, "tool_class": "destructive"},
        },
        text="Finished",
    )


async def test_names_the_session_and_the_turn_for_a_tool_the_agent_asks_about() -> None:
    s = await setup({"model": write})
    try:
        session = await s.agent.start_session()
        result = await session.send("write")
        assert len(s.asked) == 1
        show(s.asked[0], session_id=session.id, turn_id=result.turn_id, tool_name="write_page")
    finally:
        await s.agent.dispose()


async def test_names_the_session_for_a_tool_the_gateway_holds_and_in_the_record_of_the_event() -> None:
    s = await setup({"model": delete_in_the_gateway})
    try:
        session = await s.agent.start_session()
        events: list[ApprovalRequest] = []
        async for e in session.stream("delete"):
            if e.type == "approval_requested":
                events.append(e.request)
        show(s.asked[0], session_id=session.id, source="gateway")
        assert events[0].session_id == session.id
    finally:
        await s.agent.dispose()


async def test_two_chats_of_one_agent_ask_in_their_own_sessions() -> None:
    s = await setup({"model": write})
    try:
        a = await s.agent.start_session()
        b = await s.agent.start_session()
        await a.send("write")
        await b.send("write")
        assert [r.session_id for r in s.asked] == [a.id, b.id]
        assert a.id != b.id
        assert len([e for e in a.transcript if e.type == EntryTypes.APPROVAL_DECISION]) == 1
    finally:
        await s.agent.dispose()


async def test_a_session_s_own_handler_is_asked_in_place_of_the_agent_s() -> None:
    s = await setup({"model": write})
    try:
        mine: list[ApprovalRequest] = []

        async def ask(r: ApprovalRequest) -> ApprovalDecision:
            mine.append(r)
            return ApprovalDecision.approve()

        session = await s.agent.start_session()
        session.approvals = approvals_from(ask)
        await session.send("write")
        assert len(mine) == 1
        assert len(s.asked) == 0
        assert s.pages.pages[8] == "x"
    finally:
        await s.agent.dispose()
