"""Below auto, a call to an open-world tool asks, and the person may allow it for the rest of the conversation; auto and bypass
run it. The mark is the stricter of the tool's own and the gateway's. The .NET SDK's `OpenWorldTests`. TypeScript:
`test/openWorld.test.ts`.

Adaptations: the tool bodies write into a list the test creates (TypeScript: a module-level `ran`); the "always" approval saved
before names its source `host` (Python's store answers nothing for an approval without a source, which would make the case empty).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from fadenstack.agents.approval_store import MemoryApprovalStore, StoredApproval
from fadenstack.agents.approvals import ApprovalDecision
from fadenstack.agents.session import ChatSession
from fadenstack.agents.tools import AgentTool, ToolCallContext, define_tool
from fadenstack.agents.transcript import EntryTypes
from fadenstack.client import OPEN_WORLD_ENFORCED, JsonSchema, ToolClass, ToolMode, conversation_only, decide_tool
from fadenstack.testing import FakeAgent, FakeModel, FakeModelRequest, FakeReply, last_tool_results
from fadenstack.testing.fake_gateway import FakeToolCall

from .helpers import PAGE_CONTRACT, setup
from .loop_support import always

QUERY = JsonSchema(type="object", properties={"query": JsonSchema(type="string")})
CONTRACT: Any = [*PAGE_CONTRACT, {"name": "search_news", "risk": "read"}, {"name": "search_web", "risk": "write"}]


def agents() -> list[FakeAgent]:
    return [FakeAgent(slug="docs", contract=list(CONTRACT))]


def search_tools(ran: list[str]) -> tuple[AgentTool, AgentTool]:
    def news(args: dict[str, object], _context: ToolCallContext) -> str:
        ran.append("search_news")
        return f"news on {args['query']}"

    def web(args: dict[str, object], _context: ToolCallContext) -> str:
        ran.append("search_web")
        return f"results for {args['query']}"

    return (
        define_tool(
            name="search_news",
            description="Searches the news.",
            tool_class=ToolClass.READ,
            open_world=True,
            parameters=QUERY,
            run=news,
        ),
        define_tool(
            name="search_web",
            description="Searches the web.",
            tool_class=ToolClass.WRITE,
            open_world=True,
            parameters=QUERY,
            run=web,
        ),
    )


def each_turn(call: FakeToolCall, **extra: Any) -> FakeModel:
    """A model that makes `call` once per turn, then answers with what the tool said."""

    def model(request: FakeModelRequest) -> FakeReply:
        if last_tool_results(request):
            return FakeReply(text="Done.")
        return FakeReply(text="On it.", tool_calls=[call], **extra)

    return model


def decisions(session: ChatSession) -> list[dict[str, object]]:
    return [dict(e.data) for e in session.transcript if e.type == EntryTypes.APPROVAL_DECISION]


TABLE = [
    ("off", "read", "hidden"),
    ("read_only", "read", "ask"),
    ("ask", "read", "ask"),
    ("auto", "read", "run"),
    ("bypass", "read", "run"),
    ("read_only", "write", "hidden"),
    ("ask", "write", "ask"),
    ("auto", "write", "run"),
    ("bypass", "write", "run"),
    ("auto", "destructive", "ask"),
    ("auto", "unknown", "ask"),
]


@pytest.mark.parametrize(("mode", "tool_class", "expected"), TABLE)
def test_an_open_world_tool_in_a_mode(mode: str, tool_class: str, expected: str) -> None:
    assert decide_tool(ToolMode(mode), ToolClass(tool_class), None, True) == expected
    assert conversation_only(ToolMode(mode), True) is (mode in ["off", "read_only", "ask"])
    assert conversation_only(ToolMode(mode), False) is False


def test_without_the_mark_a_read_tool_runs_as_before_and_the_contracts_never_still_runs_it() -> None:
    assert OPEN_WORLD_ENFORCED is True
    assert decide_tool(ToolMode.ASK, ToolClass.READ) == "run"
    assert decide_tool(ToolMode.READ_ONLY, ToolClass.READ, None, False) == "run"
    assert decide_tool(ToolMode.ASK, ToolClass.READ, "never", True) == "run"


@pytest.mark.parametrize("mode", [ToolMode.ASK, ToolMode.READ_ONLY])
async def test_an_open_world_read_tool_asks_for_this_conversation_at_most(mode: ToolMode) -> None:
    ran: list[str] = []
    news, _ = search_tools(ran)
    s = await setup(
        {"agents": agents(), "model": each_turn({"name": "search_news", "arguments": {"query": "rates"}})},
        lambda _r: ApprovalDecision.approve_for_session(),
        lambda b: b.add_tools(news),
    )
    try:
        first = await s.agent.start_session(mode)
        await first.send("News?")
        await first.send("Again?")
        second = await s.agent.start_session(mode)
        await second.send("Later?")
        assert ran == ["search_news", "search_news", "search_news"]
        assert len(s.asked) == 2  # the first conversation asked once; the second asked again
        for request in s.asked:
            assert (request.tool_class, request.open_world, request.can_allow_for_session, request.can_allow_always) == (
                "read",
                True,
                True,
                False,
            )
            assert request.grant_durations is None
            assert request.reason.startswith("What 'search_news' is given leaves the organisation")
    finally:
        await s.agent.dispose()


async def test_in_auto_an_open_world_tool_runs_unasked() -> None:
    ran: list[str] = []
    news, web = search_tools(ran)

    def model(request: FakeModelRequest) -> FakeReply:
        if last_tool_results(request):
            return FakeReply(text="Done.")
        return FakeReply(
            tool_calls=[
                {"id": "c1", "name": "search_news", "arguments": {"query": "a"}},
                {"id": "c2", "name": "search_web", "arguments": {"query": "b"}},
            ]
        )

    s = await setup({"agents": agents(), "model": model}, lambda _r: ApprovalDecision.approve(), lambda b: b.add_tools(news, web))
    try:
        await (await s.agent.start_session(ToolMode.AUTO)).send("Search.")
        assert ran == ["search_news", "search_web"]
        assert len(s.asked) == 0
    finally:
        await s.agent.dispose()


async def test_an_always_saved_before_does_not_answer_an_open_world_call_below_auto_and_always_is_not_offered() -> None:
    ran: list[str] = []
    _, web = search_tools(ran)
    store = MemoryApprovalStore()
    await store.add(
        "docs", StoredApproval(tool="search_web", tool_class=ToolClass.WRITE, approved_at=datetime.now(UTC), source="host")
    )
    s = await setup(
        {"agents": agents(), "model": each_turn({"name": "search_web", "arguments": {"query": "rates"}})},
        lambda _r: ApprovalDecision.approve_always(),
        lambda b: b.add_tools(web).use_approval_store(store),
    )
    try:
        session = await s.agent.start_session(ToolMode.ASK)
        await session.send("Search.")
        assert len(s.asked) == 1  # the stored "always" did not answer it
        asked = s.asked[0]
        assert (asked.tool_class, asked.open_world, asked.can_allow_for_session, asked.can_allow_always) == (
            "write",
            True,
            True,
            False,
        )
        assert ran == ["search_web"]
        assert [d["scope"] for d in decisions(session)] == ["once"]  # the handler's "always" counted once
    finally:
        await s.agent.dispose()


@pytest.mark.parametrize("open_world", [True, False])
async def test_the_gateways_open_world_mark_makes_a_tool_open_world_the_stricter_mark_wins(open_world: bool) -> None:
    value: dict[str, Any] = {
        "toolCallId": "call-1",
        "toolCallName": "read_page",
        "message": "This tool needs your approval in this chat's tool mode.",
        "toolClass": "read",
        "rule": False,
        **({"openWorld": True} if open_world else {}),
    }
    mark = [{"type": "CUSTOM", "name": "faden.approval_required", "value": value}]
    s = await setup(
        {"agents": agents(), "model": each_turn({"id": "call-1", "name": "read_page", "arguments": {"page": 1}}, events=mark)},
        lambda _r: ApprovalDecision.approve_for_session(),
    )
    try:
        await (await s.agent.start_session(ToolMode.ASK)).send("Read page 1.")
        if open_world:
            assert len(s.asked) == 1
            asked = s.asked[0]
            assert (
                asked.tool_name,
                asked.tool_class,
                asked.open_world,
                asked.can_allow_for_session,
                asked.can_allow_always,
            ) == ("read_page", "read", True, True, False)
        else:
            assert len(s.asked) == 0  # without the word, a read tool runs unasked in ask
    finally:
        await s.agent.dispose()


async def test_a_gateway_tool_the_gateway_holds_open_world_is_offered_for_the_chat_but_not_always() -> None:
    s = await setup(
        {
            "model": always(
                FakeReply(
                    gateway_tool={
                        "name": "mcp_search.web",
                        "approval": {"message": "The tool mode asks.", "rule": False, "tool_class": "read", "open_world": True},
                    },
                    text="Found.",
                )
            )
        },
        lambda _r: ApprovalDecision.approve_always(),
    )
    try:
        await (await s.agent.start_session(ToolMode.ASK)).send("Search the web.")
        assert len(s.asked) == 1
        asked = s.asked[0]
        assert (asked.source, asked.tool_class, asked.open_world, asked.can_allow_for_session, asked.can_allow_always) == (
            "gateway",
            "read",
            True,
            True,
            False,
        )
        assert [a.approved for a in s.gateway.approvals] == [True]
    finally:
        await s.agent.dispose()
