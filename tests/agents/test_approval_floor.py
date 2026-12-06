"""The approval floor, "the never-skip list": each item holds at every level. It records the rule the SDK and the gateway already
follow; these tests change no behaviour. Bypass is real: the server's grant with the second sign-in (`start_bypass`), and every
case checks that the turn ran in the level it names. Port of the .NET `ApprovalFloorTests`. TypeScript:
`test/approvalFloor.test.ts`.

The list itself (group "the approval floor: the list") is tested in `test_approval_floor_unit.py`.

Not portable:
- "is listed on the Approvals page, item by item": it reads `docs/approvals.md` of the TypeScript repository, which is not part
  of this one.
- "mcp_server_question: the client declares no elicitation, so a server cannot ask, and nothing answers for the person" (three
  levels): it runs an MCP server through the `@fadenstack/mcp` module, which has no Python port (this package has `agents`,
  `client`, `secrets` and `testing` only).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from fadenstack.agents.approval_store import MemoryApprovalStore, StoredApproval
from fadenstack.agents.session import ChatSession
from fadenstack.agents.tools import define_tool
from fadenstack.client import ToolClass, ToolMode
from fadenstack.testing import FakeReply

from .approval_support import Card, Fixture, fixture, grant_used, rule_mark, show
from .approval_support import isolated_storage as isolated_storage  # noqa: PLC0414 -- an autouse fixture
from .helpers import PAGE_CONTRACT

LEVELS = [ToolMode.ASK, ToolMode.AUTO, ToolMode.BYPASS]

stamp = define_tool(name="stamp", description="Stamps the drawing.", run=lambda _a, _c: "stamped")


async def open_session(s: Fixture, level: ToolMode) -> ChatSession:
    """A session at the level; in `bypass` the conversation's own Bypass grant is made through the card and the second sign-in."""
    if level != ToolMode.BYPASS:
        session = await s.agent.start_session(level)
        assert session.effective_tool_mode == level
        return session
    session = await s.agent.start_session(ToolMode.ASK)
    assert await session.start_bypass() is not None
    assert [session.tool_mode, session.effective_tool_mode] == ["bypass", "bypass"]
    return session


def ran_in(s: Fixture, level: ToolMode) -> None:
    """What the server saw: every request of the turn carried the level, so the turn really ran in it."""
    assert len(s.gateway.model_calls) > 0
    assert [c.tool_mode for c in s.gateway.model_calls] == [level] * len(s.gateway.model_calls)


def covering(session: ChatSession, level: ToolMode, id: str, name: str) -> list[dict[str, Any]]:
    """The gateway says the conversation's Bypass grant covers the call (only in Bypass), as the real one would."""
    if level != ToolMode.BYPASS:
        return []
    assert session.bypass is not None
    return [grant_used(id, name, session.bypass.id)]


def kept_always() -> StoredApproval:
    return StoredApproval(tool="write_page", tool_class=ToolClass.WRITE, approved_at=datetime.now(UTC), source="host")


@pytest.mark.parametrize("level", LEVELS)
async def test_refused_a_call_the_gateway_denies_does_not_run_and_nobody_is_asked(level: ToolMode) -> None:
    s = await fixture()
    session = await open_session(s, level)
    s.script.reply(
        FakeReply(
            events=covering(session, level, "call-1", "write_page"),
            denied_tool={"name": "write_page", "message": "Writing is off.", "call_id": "call-1"},
            tool_calls=[{"id": "call-1", "name": "write_page", "arguments": {"page": 8, "text": "x"}}],
        )
    ).says("Not written.")

    result = await session.send("Write page 8.")

    assert s.pages.pages[8] == "Figure F2"
    assert s.card.asked == []
    assert result.outcome == "tool_denied"
    ran_in(s, level)


@pytest.mark.parametrize("level", LEVELS)
async def test_ask_first_rule_a_call_the_gateway_marks_rule_true_asks_over_an_always_the_person_kept_and_under_the_bypass_grant(
    level: ToolMode,
) -> None:
    approvals = MemoryApprovalStore()
    await approvals.add("docs", kept_always())
    s = await fixture(configure=lambda b: b.use_approval_store(approvals))
    session = await open_session(s, level)
    s.script.reply(
        FakeReply(
            events=[
                *covering(session, level, "call-1", "write_page"),
                rule_mark("call-1", "write_page", "Writing needs a second look."),
            ],
            tool_calls=[{"id": "call-1", "name": "write_page", "arguments": {"page": 8, "text": "x"}}],
        )
    ).says("Ok.")

    await session.send("Write page 8.")

    assert len(s.card.asked) == 1
    show(s.card.asked[0], tool_name="write_page", required_by_rule=True, can_allow_always=False, can_allow_for_session=False)
    assert s.pages.pages[8] == "Figure F2"  # the card said no
    ran_in(s, level)


@pytest.mark.parametrize("level", LEVELS)
async def test_author_always_a_contract_tool_with_approval_always_asks_over_an_always_the_person_kept_and_under_the_bypass_grant(
    level: ToolMode,
) -> None:
    approvals = MemoryApprovalStore()
    await approvals.add("docs", kept_always())
    s = await fixture(
        contract=[
            {"name": "read_page", "risk": "read"},
            {"name": "write_page", "risk": "write", "approval": "always"},
            {"name": "delete_page", "risk": "destructive"},
        ],
        configure=lambda b: b.use_approval_store(approvals),
    )
    session = await open_session(s, level)
    s.script.reply(
        FakeReply(
            events=covering(session, level, "call-1", "write_page"),
            tool_calls=[{"id": "call-1", "name": "write_page", "arguments": {"page": 8, "text": "x"}}],
        )
    ).says("Ok.")

    await session.send("Write page 8.")

    assert len(s.card.asked) == 1
    show(s.card.asked[0], tool_name="write_page", required_by_rule=True, can_allow_always=False, can_allow_for_session=False)
    assert s.pages.pages[8] == "Figure F2"
    ran_in(s, level)


@pytest.mark.parametrize("level", LEVELS)
async def test_gateway_held_a_gateway_tool_the_gateway_holds_asks_the_person_who_answers_the_gateway(level: ToolMode) -> None:
    s = await fixture(card=Card(True, False))
    session = await open_session(s, level)
    # A call the gateway holds is one it did not cover: it sends no grant_used for it.
    s.script.reply(
        FakeReply(
            gateway_tool={
                "call_id": "gw-1",
                "name": "mcp_github.comment",
                "approval": {"message": "Commenting needs your OK.", "rule": False, "tool_class": "write"},
            },
            text="Done.",
        )
    )

    await session.send("Comment on the issue.")

    assert len(s.card.asked) == 1
    show(s.card.asked[0], tool_name="mcp_github.comment", source="gateway")
    answer = next(r for r in s.gateway.requests if "/approvals/" in r.path)
    body = cast("dict[str, object]", answer.body)
    assert body["approved"] is False  # the person's answer, not the SDK's own
    ran_in(s, level)


@pytest.mark.parametrize("tool", ["delete_page", "stamp"])
@pytest.mark.parametrize("level", LEVELS)
async def test_destructive_or_unclassified_asks_in_ask_and_auto_in_bypass_it_runs_unasked_only_where_the_grant_covers_it(
    level: ToolMode, tool: str
) -> None:
    s = await fixture(contract=[*PAGE_CONTRACT, {"name": "stamp"}], configure=lambda b: b.add_tools(stamp))
    session = await open_session(s, level)
    args: dict[str, Any] = {"page": 7} if tool == "delete_page" else {}

    def ran() -> int:
        return len(s.pages.deleted) if tool == "delete_page" else 0

    s.script.reply(
        FakeReply(events=covering(session, level, "call-1", tool), tool_calls=[{"id": "call-1", "name": tool, "arguments": args}])
    ).says("Done.")

    await session.send("Go.")

    if level == ToolMode.BYPASS:
        assert s.card.asked == []  # the conversation's Bypass grant covered it
        assert session.bypass is not None
        assert [(r.grant, r.calls) for r in s.grants.reports] == [(session.bypass.id, ["call-1"])]
        assert ran() == (1 if tool == "delete_page" else 0)
    else:
        assert len(s.card.asked) == 1
        show(s.card.asked[0], tool_name=tool, can_allow_always=False, can_allow_for_session=False)
        assert ran() == 0
    ran_in(s, level)


@pytest.mark.parametrize("level", [ToolMode.BYPASS])
async def test_destructive_or_unclassified_without_the_grant_s_cover_bypass_asks_as_well(level: ToolMode) -> None:
    s = await fixture()
    session = await open_session(s, level)
    s.script.calls({"id": "call-1", "name": "delete_page", "arguments": {"page": 7}}).says("Not deleted.")

    await session.send("Delete page 7.")

    assert len(s.card.asked) == 1
    assert s.pages.deleted == []
    ran_in(s, level)
