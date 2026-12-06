"""Allow for this chat, Allow always, an admin's Ask first rule, bypass mode, the agent's levels, the order and what a call acts
on, through a whole agent on the fake gateway. TypeScript: `test/approvals.test.ts`. The module's own functions are tested in
`test_approvals_unit.py`.

Adaptations: a `console.warn` is a record of the logger `fadenstack.agents.agent`; a marked event's `value` is the wire's own JSON
(camelCase keys), as the fake sends it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest

from fadenstack.agents.approval_store import MemoryApprovalStore, StoredApproval
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest, PermissionMode
from fadenstack.agents.tools import AgentTool, ToolCallContext, define_tool
from fadenstack.client import JsonSchema, ToolClass, ToolMode
from fadenstack.testing import FakeAgent, FakeModel, FakeModelRequest, FakeReply, FakeToolRule, last_tool_results

from .approval_support import always_reply, decisions, once, show
from .approval_support import isolated_storage as isolated_storage  # noqa: PLC0414 -- an autouse fixture
from .helpers import PAGE_CONTRACT, setup

WRITE: dict[str, Any] = {"name": "write_page", "arguments": {"page": 8, "text": "x"}}


def now() -> datetime:
    return datetime.now(UTC)


def stored(tool: str, tool_class: ToolClass, **more: Any) -> StoredApproval:
    return StoredApproval(tool=tool, tool_class=tool_class, approved_at=now(), **more)


def bypass_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "fadenstack.agents.agent" and "bypass mode" in r.getMessage()]


# -- Allow for this chat and Allow always ------------------------------------------------------------------------------


async def test_are_offered_for_a_classified_tool_that_changes_something_and_allow_always_holds_in_the_next_chat() -> None:
    approvals = MemoryApprovalStore()
    s = await setup(
        {"model": once(WRITE)}, lambda _r: ApprovalDecision.approve_always(), lambda b: b.use_approval_store(approvals)
    )
    first = await s.agent.start_session()
    await first.send("write")
    assert len(s.asked) == 1
    show(s.asked[0], tool_class=ToolClass.WRITE, can_allow_for_session=True, can_allow_always=True)
    listed = await approvals.list("docs")
    assert len(listed) == 1
    show(listed[0], tool="write_page", tool_class=ToolClass.WRITE)
    second = await s.agent.start_session()
    await second.send("write again")
    assert len(s.asked) == 1
    kept = decisions(second)
    assert len(kept) == 1
    show(kept[0], approved=True, scope="always", asked=False)
    await s.agent.flush()
    assert [e["scope"] for e in s.gateway.reported if e["type"] == "approval.decided"] == ["always", "always"]


async def test_are_never_offered_for_a_destructive_tool_and_a_handler_that_answers_with_them_allows_that_call_only() -> None:
    approvals = MemoryApprovalStore()
    answer = ApprovalDecision.approve_for_session()
    s = await setup(
        {"model": once({"name": "delete_page", "arguments": {"page": 7}})},
        lambda _r: answer,
        lambda b: b.use_approval_store(approvals),
    )
    session = await s.agent.start_session()
    await session.send("delete")
    answer = ApprovalDecision.approve_always()
    await session.send("delete again")
    assert len(s.asked) == 2
    show(s.asked[0], tool_class=ToolClass.DESTRUCTIVE, can_allow_for_session=False, can_allow_always=False)
    assert [d["scope"] for d in decisions(session)] == ["once", "once"]
    assert len(session.approved_for_session) == 0
    assert await approvals.list("docs") == []


async def test_an_approval_kept_always_no_longer_holds_once_the_tool_became_destructive() -> None:
    approvals = MemoryApprovalStore()
    await approvals.add("docs", stored("write_page", ToolClass.WRITE))
    s = await setup(
        {
            "agents": [FakeAgent(slug="docs", contract=[{"name": "write_page", "risk": "destructive"}])],
            "model": once(WRITE),
        },
        lambda _r: ApprovalDecision.approve(),
        lambda b: b.use_approval_store(approvals),
    )
    session = await s.agent.start_session()
    await session.send("write")
    assert len(s.asked) == 1
    show(s.asked[0], tool_class=ToolClass.DESTRUCTIVE, can_allow_always=False)


async def test_are_forgotten_by_a_reset_one_tool_or_all_of_them() -> None:
    approvals = MemoryApprovalStore()
    s = await setup(
        {"model": once(WRITE)}, lambda _r: ApprovalDecision.approve_always(), lambda b: b.use_approval_store(approvals)
    )
    await approvals.add("docs", stored("other_tool", ToolClass.WRITE))
    session = await s.agent.start_session()
    await session.send("write")
    await s.agent.reset_approvals("write_page")
    assert [a.tool for a in await approvals.list("docs")] == ["other_tool"]
    await session.send("write again")
    assert len(s.asked) == 2
    await s.agent.reset_approvals()
    assert await approvals.list("docs") == []


async def test_a_chat_s_approval_ends_with_a_reset_of_the_chat() -> None:
    s = await setup({"model": once(WRITE)}, lambda _r: ApprovalDecision.approve_for_session())
    session = await s.agent.start_session()
    await session.send("one")
    session.reset_approvals()
    await session.send("two")
    assert len(s.asked) == 2


# -- without a tool contract -------------------------------------------------------------------------------------------


async def test_every_tool_is_unclassified_a_tool_its_app_calls_read_asks_every_time() -> None:
    s = await setup(
        {"agents": [FakeAgent(slug="docs")], "model": once({"name": "read_page", "arguments": {"page": 7}})},
        lambda _r: ApprovalDecision.approve_for_session(),
    )
    await s.agent.start()
    assert [t.tool_class for t in s.agent.tools] == [ToolClass.UNKNOWN, ToolClass.UNKNOWN, ToolClass.UNKNOWN]
    session = await s.agent.start_session()
    await session.send("read")
    await session.send("read again")
    assert len(s.asked) == 2
    show(s.asked[0], tool_class=ToolClass.UNKNOWN, can_allow_for_session=False, reason="Nobody has said what this tool does.")


async def test_a_contract_entry_without_a_risk_leaves_that_tool_unclassified() -> None:
    s = await setup(
        {"agents": [FakeAgent(slug="docs", contract=[{"name": "read_page"}, {"name": "write_page", "risk": "write"}])]}
    )
    await s.agent.start()
    assert [(t.name, t.tool_class) for t in s.agent.tools] == [("read_page", ToolClass.UNKNOWN), ("write_page", ToolClass.WRITE)]


# -- an admin's Ask first rule -----------------------------------------------------------------------------------------

RULES = [FakeToolRule(pattern="read_*", action="approval_required", message="Reading pages needs your OK.")]


async def test_asks_before_the_agent_s_own_tool_a_read_one_too_with_the_admin_s_message_allow_once_only() -> None:
    s = await setup(
        {"tool_rules": RULES, "model": once({"name": "read_page", "arguments": {"page": 7}})},
        lambda _r: ApprovalDecision.approve_for_session(),
    )
    session = await s.agent.start_session()
    await session.send("read")
    await session.send("read again")
    assert len(s.asked) == 2
    show(
        s.asked[0],
        tool_name="read_page",
        reason="Reading pages needs your OK.",
        required_by_rule=True,
        can_allow_for_session=False,
        can_allow_always=False,
    )
    kept = decisions(session)
    assert len(kept) == 2
    show(kept[0], approved=True, scope="once", rule=True, asked=True)
    show(kept[1], scope="once")


async def test_asks_also_in_bypass_mode_and_over_an_approval_kept_always(caplog: pytest.LogCaptureFixture) -> None:
    approvals = MemoryApprovalStore()
    await approvals.add("docs", stored("read_page", ToolClass.READ))
    s = await setup(
        {"tool_rules": RULES, "model": once({"name": "read_page", "arguments": {"page": 7}})},
        lambda _r: ApprovalDecision.deny("no"),
        lambda b: b.use_permission_mode(PermissionMode.BYPASS).use_approval_store(approvals),
    )
    session = await s.agent.start_session()
    result = await session.send("read")
    assert len(s.asked) == 1
    assert result.outcome == "tool_denied"


async def test_a_tool_a_deny_rule_covers_is_not_offered_and_a_call_of_it_is_refused_by_its_id() -> None:
    s = await setup(
        {
            "tool_rules": [FakeToolRule(pattern="write_page", action="deny", message="Writing is off.")],
            "model": once({**WRITE, "id": "call_w"}),
        }
    )
    session = await s.agent.start_session(ToolMode.AUTO)
    result = await session.send("write")
    assert "write_page" not in [t.name for t in s.gateway.model_calls[0].tools]
    assert s.pages.pages[8] == "Figure F2"
    assert result.outcome == "tool_denied"


async def test_is_told_in_a_mark_the_session_takes_no_looser_than_its_own_class() -> None:
    # The gateway holds read_page as destructive (an admin's classification): it asks, once only.
    mark = {
        "type": "CUSTOM",
        "name": "faden.approval_required",
        "value": {
            "toolCallId": "call_r",
            "toolCallName": "read_page",
            "message": "x",
            "toolClass": "destructive",
            "rule": False,
        },
    }
    s = await setup({"model": once({"name": "read_page", "arguments": {"page": 7}, "id": "call_r"}, events=[mark])})
    session = await s.agent.start_session()
    await session.send("read")
    assert len(s.asked) == 1
    show(s.asked[0], tool_name="read_page", tool_class=ToolClass.DESTRUCTIVE, can_allow_for_session=False)
    assert s.asked[0].required_by_rule is None


# -- bypass mode -------------------------------------------------------------------------------------------------------
# The app's Bypass is the server's, after a second sign-in; this SDK does not offer it yet, so bypass mode runs a session that
# would ask in auto instead, under the floor (as the .NET SDK).


async def test_never_approves_on_its_own_a_destructive_call_still_asks_nothing_says_bypass_and_it_warns_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    s = await setup(
        {"model": once({"name": "delete_page", "arguments": {"page": 7}})},
        lambda _r: ApprovalDecision.deny(),
        lambda b: b.use_permission_mode(PermissionMode.BYPASS),
    )
    assert s.agent.permission_mode == "bypass"
    session = await s.agent.start_session()
    result = await session.send("delete")
    await s.agent.restart()
    assert len(s.asked) == 1
    show(s.asked[0], tool_name="delete_page", tool_class=ToolClass.DESTRUCTIVE, can_allow_for_session=False)
    assert s.pages.deleted == []
    assert result.outcome == "tool_denied"
    kept = decisions(session)
    assert len(kept) == 1
    show(kept[0], approved=False, asked=True)
    await s.agent.flush()
    assert "bypass" not in [e.get("scope") for e in s.gateway.reported if e["type"] == "approval.decided"]
    warned = bypass_warnings(caplog)
    assert len(warned) == 1
    assert "bypass mode" in warned[0]


async def test_runs_a_session_that_would_ask_in_auto_a_write_runs_unasked_and_the_turn_says_auto(
    caplog: pytest.LogCaptureFixture,
) -> None:
    s = await setup(
        {"model": once(WRITE)}, lambda _r: ApprovalDecision.deny(), lambda b: b.use_permission_mode(PermissionMode.BYPASS)
    )
    session = await s.agent.start_session()
    assert session.tool_mode == "ask"
    await session.send("write")
    assert session.effective_tool_mode == "auto"  # settled before the turn: no Bypass to be had, so auto
    assert s.asked == []
    assert s.pages.pages[8] == "x"
    assert s.gateway.model_calls[0].tool_mode == "auto"


async def test_stays_under_the_app_s_own_default_and_the_server_s_ceiling() -> None:
    capped = await setup({}, configure=lambda b: b.use_permission_mode(PermissionMode.BYPASS).use_default_tool_mode(ToolMode.ASK))
    assert (await capped.agent.start_session()).effective_tool_mode == "ask"
    ceiling = await setup(
        {"agents": [FakeAgent(slug="docs", contract=list(PAGE_CONTRACT), ceiling="ask")]},
        configure=lambda b: b.use_permission_mode(PermissionMode.BYPASS),
    )
    assert (await ceiling.agent.start_session()).effective_tool_mode == "ask"


async def test_never_answers_the_gateway_s_own_question_it_goes_to_the_person() -> None:
    s = await setup(
        {
            "model": always_reply(
                gateway_tool={
                    "name": "mcp_github.delete_repo",
                    "approval": {"message": "Deleting needs your OK.", "rule": False},
                },
                text="Done.",
            )
        },
        lambda _r: ApprovalDecision.deny("not now"),
        lambda b: b.use_permission_mode(PermissionMode.BYPASS),
    )
    session = await s.agent.start_session()
    await session.send("delete the repo")
    assert len(s.asked) == 1
    show(s.asked[0], tool_name="mcp_github.delete_repo", source="gateway")
    assert len(s.gateway.approvals) == 1
    assert s.gateway.approvals[0].approval_id.startswith("approval-")
    assert s.gateway.approvals[0].approved is False


async def test_does_not_widen_the_tool_mode() -> None:
    s = await setup({"model": once(WRITE)}, configure=lambda b: b.use_permission_mode(PermissionMode.BYPASS))
    session = await s.agent.start_session(ToolMode.READ_ONLY)
    result = await session.send("write")
    assert result.outcome == "tool_denied"
    assert s.pages.pages[8] == "Figure F2"


# -- the agent's levels from the server --------------------------------------------------------------------------------


def levels(**extra: Any) -> dict[str, Any]:
    return {"agents": [FakeAgent(slug="docs", contract=list(PAGE_CONTRACT), **extra)]}


async def test_starts_in_the_server_s_default_level_also_above_ask_capped_by_the_app_s_own_default() -> None:
    assert (await (await setup(levels(default_level="auto"))).agent.start_session()).tool_mode == "auto"
    capped = await setup(levels(default_level="auto"), configure=lambda b: b.use_default_tool_mode(ToolMode.ASK))
    assert (await capped.agent.start_session()).tool_mode == "ask"
    assert (await (await setup(levels(default_level="bypass"))).agent.start_session()).tool_mode == "ask"
    assert (await (await setup(levels(default_level="later"))).agent.start_session()).tool_mode == "ask"


async def test_never_goes_above_the_agent_s_highest_level_and_reads_an_unknown_one_as_read_only() -> None:
    async def started(**extra: Any) -> Any:
        s = await setup(levels(**extra))
        await s.agent.start()
        return s.agent

    assert (await started(max_level="ask")).ceiling == "ask"
    assert (await started(max_level="bypass")).ceiling == "auto"
    assert (await started(ceiling="auto", max_level="later")).ceiling == "read_only"
    assert (await started(default_level="auto", max_level="read_only")).default_tool_mode == "read_only"
    s = await setup({**levels(max_level="ask"), "model": once(WRITE)}, lambda _r: ApprovalDecision.deny())
    session = await s.agent.start_session(ToolMode.AUTO)
    assert session.effective_tool_mode == "ask"
    await session.send("write")
    assert len(s.asked) == 1


async def test_holds_the_gateway_s_word_on_a_call_for_its_round_only() -> None:
    rounds = 0
    mark = {
        "type": "CUSTOM",
        "name": "faden.approval_required",
        "value": {
            "toolCallId": "same",
            "toolCallName": "write_page",
            "message": "Checked by the gateway.",
            "toolClass": "destructive",
            "rule": False,
        },
    }

    def model(_request: FakeModelRequest) -> FakeReply:
        nonlocal rounds
        rounds += 1
        if rounds == 1:
            return FakeReply(
                text="1",
                tool_calls=[{"name": "write_page", "arguments": {"page": 8, "text": "a"}, "id": "same"}],
                events=[mark],
            )
        if rounds == 2:
            return FakeReply(text="2", tool_calls=[{"name": "write_page", "arguments": {"page": 8, "text": "b"}, "id": "same"}])
        return FakeReply(text="Done.")

    s = await setup({"model": model}, lambda _r: ApprovalDecision.approve())
    session = await s.agent.start_session(ToolMode.AUTO)
    await session.send("write twice")
    assert len(s.asked) == 1  # the marked call only
    show(s.asked[0], tool_name="write_page", tool_class=ToolClass.DESTRUCTIVE)
    assert s.pages.pages[8] == "b"


# -- the order ---------------------------------------------------------------------------------------------------------


async def test_destructive_beats_always_always_beats_this_chat_this_chat_beats_asking() -> None:
    approvals = MemoryApprovalStore()
    # Kept always for a destructive tool (an older store, or the app's own): it still asks.
    await approvals.add("docs", stored("delete_page", ToolClass.DESTRUCTIVE))
    answer = ApprovalDecision.approve()
    s = await setup(
        {"model": once({"name": "delete_page", "arguments": {"page": 7}})},
        lambda _r: answer,
        lambda b: b.use_approval_store(approvals),
    )
    session = await s.agent.start_session()
    await session.send("delete")
    assert len(s.asked) == 1

    s.gateway.set_model(once(WRITE))
    answer = ApprovalDecision.approve_for_session()
    await session.send("write")  # asked: allowed for this chat
    await session.send("write")  # this chat, not asked
    await approvals.add("docs", stored("write_page", ToolClass.WRITE, source="host"))
    await session.send("write")  # always, over this chat
    assert len(s.asked) == 2
    assert [(d["scope"], d["asked"]) for d in decisions(session)] == [
        ("once", True),
        ("chat", True),
        ("chat", False),
        ("always", False),
    ]


# -- the gateway's own tools -------------------------------------------------------------------------------------------


async def test_offer_this_chat_when_the_gateway_says_no_rule_asks_and_the_tool_only_changes_something() -> None:
    s = await setup(
        {
            "model": always_reply(
                gateway_tool={
                    "name": "mcp_wiki.edit",
                    "approval": {"message": "The tool mode is ask.", "rule": False, "tool_class": "write"},
                },
                text="Done.",
            )
        },
        lambda _r: ApprovalDecision.approve_for_session(),
    )
    session = await s.agent.start_session()
    await session.send("edit")
    await session.send("edit again")
    assert len(s.asked) == 1
    show(s.asked[0], source="gateway", tool_class=ToolClass.WRITE, can_allow_for_session=True)
    assert [a.approved for a in s.gateway.approvals] == [True, True]


async def test_ask_every_time_when_the_gateway_does_not_say_an_older_gateway() -> None:
    s = await setup(
        {"model": always_reply(gateway_tool={"name": "mcp_wiki.edit", "approval": {"message": "Needs your OK."}}, text="Done.")},
        lambda _r: ApprovalDecision.approve_for_session(),
    )
    session = await s.agent.start_session()
    await session.send("edit")
    await session.send("edit again")
    assert len(s.asked) == 2
    show(s.asked[0], tool_class=ToolClass.UNKNOWN, can_allow_for_session=False, required_by_rule=True)


# -- what a call acts on -----------------------------------------------------------------------------------------------

CONTRACT: list[Any] = [*PAGE_CONTRACT, {"name": "press", "risk": "destructive"}, {"name": "type_in", "risk": "write"}]
REF_SCHEMA = JsonSchema(type="object", properties={"ref": JsonSchema(type="string")}, required=["ref"])


def press(describe: Callable[[str], str | None], ran: list[str] | None = None) -> AgentTool:
    log = ran if ran is not None else []

    def run(args: dict[str, object], _context: ToolCallContext) -> str:
        ref = str(args["ref"])
        log.append(ref)
        return f"pressed {ref}"

    return define_tool(
        name="press",
        tool_class=ToolClass.DESTRUCTIVE,
        parameters=REF_SCHEMA,
        describe=lambda args: describe(str(args["ref"])),
        run=run,
    )


async def test_is_on_the_card_as_the_tool_says_it_read_when_the_user_is_asked() -> None:
    ran: list[str] = []
    s = await setup(
        {"agents": [FakeAgent(slug="docs", contract=CONTRACT)], "model": once({"name": "press", "arguments": {"ref": "e5"}})},
        lambda _r: ApprovalDecision.approve(),
        lambda b: b.add_tools(press(lambda ref: f'button "Send"\n on mail.example.com ({ref})', ran)),
    )
    session = await s.agent.start_session()
    await session.send("send it")
    assert len(s.asked) == 1
    show(s.asked[0], tool_name="press", target='button "Send" on mail.example.com (e5)', arguments={"ref": "e5"})
    assert ran == ["e5"]


def _gone(_ref: str) -> str | None:
    raise RuntimeError("gone")


def _nothing(_ref: str) -> str | None:
    return None


def _blank(_ref: str) -> str | None:
    return "  "


@pytest.mark.parametrize("describe", [_gone, _nothing, _blank], ids=["throws", "nothing", "blank"])
async def test_a_tool_that_fails_to_say_or_says_nothing_leaves_the_card_with_the_arguments_and_the_call_still_asks(
    describe: Callable[[str], str | None],
) -> None:
    s = await setup(
        {"agents": [FakeAgent(slug="docs", contract=CONTRACT)], "model": once({"name": "press", "arguments": {"ref": "e5"}})},
        lambda _r: ApprovalDecision.approve(),
        lambda b: b.add_tools(press(describe)),
    )
    session = await s.agent.start_session()
    await session.send("send it")
    assert len(s.asked) == 1
    assert s.asked[0].target is None


async def test_is_clipped_to_one_line_of_300_characters() -> None:
    s = await setup(
        {"agents": [FakeAgent(slug="docs", contract=CONTRACT)], "model": once({"name": "press", "arguments": {"ref": "e5"}})},
        lambda _r: ApprovalDecision.approve(),
        lambda b: b.add_tools(press(lambda _ref: "x" * 500)),
    )
    session = await s.agent.start_session()
    await session.send("send it")
    target = s.asked[0].target
    assert target is not None
    assert len(target) == 300
    assert target.endswith("…")


async def test_is_not_asked_for_when_nobody_is_asked_a_call_allowed_for_this_chat_runs_without_it() -> None:
    described = 0

    def describe(args: dict[str, object]) -> str:
        nonlocal described
        described += 1
        return f"field {args['ref']}"

    type_in = define_tool(
        name="type_in",
        tool_class=ToolClass.WRITE,
        parameters=REF_SCHEMA,
        describe=describe,
        run=lambda args, _c: f"typed into {args['ref']}",
    )
    s = await setup(
        {"agents": [FakeAgent(slug="docs", contract=CONTRACT)], "model": once({"name": "type_in", "arguments": {"ref": "e2"}})},
        lambda _r: ApprovalDecision.approve_for_session(),
        lambda b: b.add_tools(type_in),
    )
    session = await s.agent.start_session()
    await session.send("type")
    await session.send("type again")
    assert len(s.asked) == 1
    assert described == 1


# -- the page contract -------------------------------------------------------------------------------------------------


def test_keeps_the_helper_s_classes() -> None:
    assert [c.get("risk") for c in PAGE_CONTRACT] == ["read", "write", "destructive"]


_: tuple[object, ...] = (ApprovalRequest, FakeModel, last_tool_results)  # imports the cases above name only in types
