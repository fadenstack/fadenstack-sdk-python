"""A hook's ask is a rule of its own (0.3.1; the owner, 20 Nov 2026): in every tool mode the person is asked about this very call,
the card carries the hook's reason and offers allow once and deny only, and nothing standing answers it: not "for this chat",
not "always", not a grant for a time, a stretch of work or Bypass. Without an approval handler the call is declined. The hooks
learn which call a card is for and how it was decided (`approval_requested`, `approval_decided`), and what a tool's `describe`
is promised. TypeScript: `test/hookAsk.test.ts` (port of the .NET `HookAskTests`; the .NET SDK also pins a delegation's
forwarded approvals, which this SDK does not have).

Adaptations: a stage cannot set a property of the invocation (it is frozen): it passes a changed copy on, and the test checks
the copy still has the run's hash. A hook's `approval_requested` takes no signal: the stopped turn cancels the hook's task.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from fadenstack.agents.approval_store import MemoryApprovalStore, StoredApproval
from fadenstack.agents.approvals import DENY_ALL_APPROVALS, ApprovalDecision, ApprovalRequest
from fadenstack.agents.audit import arguments_sha256
from fadenstack.agents.hooks import AgentHooks, ToolApprovalHookContext, ToolApprovalHookResult, ToolCallHookContext, ToolHook
from fadenstack.agents.session import ChatSession
from fadenstack.agents.stages import StageOrder, ToolInvocation, ToolInvoker
from fadenstack.agents.tools import ToolCallContext, define_tool
from fadenstack.client import JsonSchema, LogEvent, ToolClass, ToolMode
from fadenstack.testing import FakeAgent, FakeReply, last_tool_results

from .approval_support import Card, Script, decisions, fixture, grant_used, show
from .approval_support import isolated_storage as isolated_storage  # noqa: PLC0414 -- an autouse fixture
from .helpers import PAGE_CONTRACT, setup, until

REASON = "The app wants to see this one."
SENTINEL = "SENTINEL-HOOK-42"


class Asking(AgentHooks):
    """Asks about the calls of `tool` (those `which` picks) and goes on for the rest; keeps what it saw."""

    def __init__(self, tool: str, which: Callable[[Mapping[str, object]], bool] = lambda _a: True) -> None:
        self.tool = tool
        self.which = which
        self.seen: list[ToolCallHookContext] = []

    def before_tool_call(self, context: ToolCallHookContext) -> Any:
        self.seen.append(context)
        return ToolHook.ask(REASON) if context.tool_name == self.tool and self.which(context.arguments) else None


def once_only(card: ApprovalRequest | None, call_id: str) -> None:
    """The card a hook's ask shows: for this call, with the hook's reason, allow once or deny only."""
    assert card is not None
    show(card, call_id=call_id, reason=REASON, required_by_rule=True, can_allow_for_session=False, can_allow_always=False)
    assert card.grant_durations is None


def scopes(session: ChatSession) -> list[tuple[object, object]]:
    return [(d["scope"], d["asked"]) for d in decisions(session)]


async def resolve(place: Any) -> Any:
    return place


def stored() -> StoredApproval:
    return StoredApproval(tool="write_page", tool_class=ToolClass.WRITE, approved_at=datetime.now(UTC), source="host")


# -- a hook's ask always asks ------------------------------------------------------------------------------------------


async def test_in_ask_mode_even_after_the_person_allowed_the_tool_for_this_chat() -> None:
    script = Script()
    hook = Asking("write_page", lambda a: a["page"] == 9)
    s = await setup({"model": script.model}, lambda _r: ApprovalDecision.approve_for_session(), lambda b: b.add_hooks(hook))
    session = await s.agent.start_session(ToolMode.ASK)
    script.calls({"id": "call-1", "name": "write_page", "arguments": {"page": 8, "text": "a"}}).says("Written.").calls(
        {"id": "call-2", "name": "write_page", "arguments": {"page": 9, "text": "b"}}
    ).says("Written.")

    await session.send("Write page 8.")  # the policy asks; the person allows write_page for this chat
    await session.send("Write page 9.")  # the hook asks: "for this chat" does not answer it

    assert [c.decision for c in hook.seen] == ["asks", "asks"]
    assert len(s.asked) == 2
    once_only(s.asked[1], "call-2")
    assert [s.pages.pages[8], s.pages.pages[9]] == ["a", "b"]
    assert scopes(session) == [("chat", True), ("once", True)]


async def test_in_ask_mode_over_an_always_the_person_kept_and_the_answer_is_not_kept() -> None:
    approvals = MemoryApprovalStore()
    await approvals.add("docs", stored())
    script = Script()
    s = await setup(
        {"model": script.model},
        lambda _r: ApprovalDecision.approve_always(),
        lambda b: b.use_approval_store(approvals).add_hooks(Asking("write_page")),
    )
    session = await s.agent.start_session(ToolMode.ASK)
    script.calls({"id": "call-1", "name": "write_page", "arguments": {"page": 8, "text": "a"}}).says("Written.")

    await session.send("Write page 8.")

    assert len(s.asked) == 1
    once_only(s.asked[0], "call-1")
    assert s.pages.pages[8] == "a"
    assert scopes(session) == [("once", True)]


async def test_inside_a_stretch_of_work_that_covers_the_call() -> None:
    contract: list[Any] = [
        {"name": "write_page", "risk": "write", "target_type": "document", "target_argument": "/text"},
        {"name": "read_page", "risk": "read"},
    ]
    s = await fixture(
        contract=contract,
        card=Card(True, True),
        configure=lambda b: b.use_grant_place_resolver(resolve).add_hooks(Asking("write_page")),
    )
    grant_id = s.grants.hold("work", {"classes": ["write"], "targets": [{"type": "document", "identifiers": ["Fine."]}]})
    s.script.covered("call-1", "write_page", {"page": 8, "text": "Fine."}, grant_id).says("Done.")
    session = await s.agent.start_session(ToolMode.ASK)

    await session.send("Comment.")

    assert len(s.card.asked) == 1
    once_only(s.card.asked[0], "call-1")
    assert s.pages.pages[8] == "Fine."
    assert scopes(session) == [("once", True)]  # the person's yes, not the grant's


async def test_inside_the_conversation_s_bypass_grant_that_covers_the_call() -> None:
    hook = Asking("delete_page")
    s = await fixture(configure=lambda b: b.add_hooks(hook))  # the card says no
    session = await s.agent.start_session(ToolMode.ASK)
    assert await session.start_bypass() is not None
    assert session.bypass is not None
    s.script.reply(
        FakeReply(
            events=[grant_used("call-1", "delete_page", session.bypass.id)],
            tool_calls=[{"id": "call-1", "name": "delete_page", "arguments": {"page": 7}}],
        )
    ).says("Not deleted.")

    await session.send("Delete page 7.")

    assert [c.decision for c in hook.seen] == ["asks"]  # destructive: the policy asks, and the grant would answer
    assert len(s.card.asked) == 1
    once_only(s.card.asked[0], "call-1")
    assert s.pages.deleted == []  # the person said no
    assert [c.tool_mode for c in s.gateway.model_calls] == ["bypass", "bypass"]


async def test_in_auto_mode_for_a_call_the_policy_would_run_unasked_as_before() -> None:
    script = Script()
    hook = Asking("write_page")
    s = await setup({"model": script.model}, lambda _r: ApprovalDecision.approve_for_session(), lambda b: b.add_hooks(hook))
    session = await s.agent.start_session(ToolMode.AUTO)
    script.calls({"id": "call-1", "name": "write_page", "arguments": {"page": 8, "text": "a"}}).says("Written.")

    await session.send("Write page 8.")

    assert [c.decision for c in hook.seen] == ["runs"]
    assert len(s.asked) == 1
    once_only(s.asked[0], "call-1")
    assert s.pages.pages[8] == "a"
    assert scopes(session) == [("once", True)]  # "for this chat" was not offered, so not kept


@pytest.mark.parametrize("mode", [ToolMode.ASK, ToolMode.AUTO])
async def test_without_an_approval_handler_declines_the_call_even_where_an_always_would_have_answered(mode: ToolMode) -> None:
    approvals = MemoryApprovalStore()
    await approvals.add("docs", stored())
    script = Script()
    s = await setup(
        {"model": script.model},
        configure=lambda b: b.use_approval_store(approvals).use_approvals(DENY_ALL_APPROVALS).add_hooks(Asking("write_page")),
    )  # headless
    session = await s.agent.start_session(mode)
    script.calls({"id": "call-1", "name": "write_page", "arguments": {"page": 8, "text": "a"}}).says("Not written.")

    result = await session.send("Write page 8.")

    assert result.outcome == "tool_denied"
    assert s.pages.pages[8] == "Figure F2"
    kept = decisions(session)
    assert len(kept) == 1
    show(kept[0], approved=False, asked=True)


async def test_means_the_tool_never_runs_after_a_no_on_its_card_and_the_model_hears_it() -> None:
    script = Script()
    s = await setup(
        {"model": script.model}, lambda _r: ApprovalDecision.deny("Not this one."), lambda b: b.add_hooks(Asking("write_page"))
    )
    session = await s.agent.start_session(ToolMode.ASK)
    script.calls({"id": "call-1", "name": "write_page", "arguments": {"page": 8, "text": "a"}}).says("Not written.")

    result = await session.send("Write page 8.")

    assert len(s.asked) == 1
    once_only(s.asked[0], "call-1")
    assert result.outcome == "tool_denied"
    assert s.pages.pages[8] == "Figure F2"
    assert next(iter(last_tool_results(s.gateway.model_calls[1]).values())) == (
        "The person declined this call of 'write_page' and it was not run. Do not retry this call unless the person asks for it. "
        "Their reason: Not this one."
    )


# -- the approval callbacks --------------------------------------------------------------------------------------------


class Watcher(AgentHooks):
    """A hook that notes each point of a call (`before`, `requested`, `decided`, `after`) in `order`, and asks as `ask` says."""

    def __init__(self, order: list[str], ask: Callable[[ToolCallHookContext], bool] = lambda _c: False) -> None:
        self.order = order
        self.ask = ask
        self.requested: list[ToolApprovalHookContext] = []
        self.decided: list[ToolApprovalHookResult] = []

    def before_tool_call(self, context: ToolCallHookContext) -> Any:
        self.order.append(f"before {context.call_id}")
        return ToolHook.ask(REASON) if self.ask(context) else None

    def approval_requested(self, context: ToolApprovalHookContext) -> None:
        self.order.append(f"requested {context.call_id}")
        self.requested.append(context)

    def approval_decided(self, result: ToolApprovalHookResult) -> None:
        self.order.append(f"decided {result.call_id} {result.outcome}")
        self.decided.append(result)

    def after_tool_call(self, result: Any) -> None:
        self.order.append(f"after {result.call_id} {result.outcome}")


def note_tool(order: list[str], ran: list[str] | None = None) -> Any:
    """A write tool that notes the session it ran in, and says what a call acts on."""
    log = ran if ran is not None else []

    def describe(args: dict[str, object]) -> str:
        order.append("describe")
        return f'note "{args["text"]}"'

    def run(args: dict[str, object], context: ToolCallContext) -> str:
        order.append("run")
        log.append(context.session_id)
        return f"noted {args['text']}"

    return define_tool(
        name="note",
        tool_class=ToolClass.WRITE,
        parameters=JsonSchema(type="object", properties={"text": JsonSchema(type="string")}, required=["text"]),
        describe=describe,
        run=run,
    )


NOTE_AGENT: dict[str, Any] = {"agents": [FakeAgent(slug="docs", contract=[*PAGE_CONTRACT, {"name": "note", "risk": "write"}])]}


def note_call(id: str, text: str) -> dict[str, Any]:
    return {"id": id, "name": "note", "arguments": {"text": text}}


def sha_of(arguments: dict[str, Any]) -> str:
    return arguments_sha256(json.dumps(arguments, separators=(",", ":"), ensure_ascii=False))


async def test_come_in_order_with_the_call_s_ids_before_describe_requested_the_card_decided_the_tool_after() -> None:
    order: list[str] = []
    w = Watcher(order, lambda c: c.call_id == "call-1")
    script = Script()

    def answer(r: ApprovalRequest) -> ApprovalDecision:
        order.append(f"card {r.call_id}")
        return ApprovalDecision.deny() if r.call_id == "call-3" else ApprovalDecision.approve_for_session()

    s = await setup({"model": script.model, **NOTE_AGENT}, answer, lambda b: b.add_tools(note_tool(order)).add_hooks(w))
    script.calls(note_call("call-1", "a")).says("Noted.")  # auto: the hook asks
    script.calls(note_call("call-2", "b")).says("Noted.")  # auto: runs unasked, no card
    script.calls(note_call("call-3", "c")).says("Not noted.")  # ask: the policy asks, the person says no
    auto = await s.agent.start_session(ToolMode.AUTO)
    first = await auto.send("Note a.")
    await auto.send("Note b.")
    ask = await s.agent.start_session(ToolMode.ASK)
    third = await ask.send("Note c.")

    assert order == [
        "before call-1",
        "describe",
        "requested call-1",
        "card call-1",
        "decided call-1 allowed",
        "run",
        "after call-1 ok",
        "before call-2",
        "run",
        "after call-2 ok",
        "before call-3",
        "describe",
        "requested call-3",
        "card call-3",
        "decided call-3 denied",
        "after call-3 denied",
    ]
    assert w.requested[0] == ToolApprovalHookContext(
        agent_name="docs",
        session_id=auto.id,
        turn_id=first.turn_id,
        tool_name="note",
        source="host",
        server=None,
        tool_class=ToolClass.WRITE,
        call_id="call-1",
        arguments_sha256=sha_of({"text": "a"}),
        asked_by_hook=True,
    )
    assert w.decided[0] == ToolApprovalHookResult(
        **{**{f: getattr(w.requested[0], f) for f in w.requested[0].__dataclass_fields__}, "outcome": "allowed", "scope": "once"}  # type: ignore[arg-type]
    )  # a hook's ask: once only
    show(w.requested[1], session_id=ask.id, turn_id=third.turn_id, call_id="call-3", asked_by_hook=False)
    show(w.decided[1], session_id=ask.id, call_id="call-3", outcome="denied", scope=None)


async def test_tell_a_call_allowed_for_this_chat_its_scope_and_say_nothing_of_a_call_a_standing_approval_answers() -> None:
    order: list[str] = []
    w = Watcher(order)
    script = Script()
    s = await setup(
        {"model": script.model, **NOTE_AGENT},
        lambda _r: ApprovalDecision.approve_for_session(),
        lambda b: b.add_tools(note_tool(order)).add_hooks(w),
    )
    script.calls(note_call("call-1", "a")).says("Noted.").calls(note_call("call-2", "b")).says("Noted.")
    session = await s.agent.start_session(ToolMode.ASK)

    await session.send("Note a.")
    await session.send("Note b.")  # answered by "for this chat": no card

    assert [(d.call_id, d.outcome, d.scope, d.asked_by_hook) for d in w.decided] == [("call-1", "allowed", "chat", False)]
    assert [o for o in order if o.startswith("requested")] == ["requested call-1"]


async def test_give_two_sessions_with_identical_arguments_and_call_ids_their_own_callbacks_each_with_its_own_answer() -> None:
    order: list[str] = []
    ran: list[str] = []
    w = Watcher(order, lambda _c: True)
    waiting: dict[str, asyncio.Future[ApprovalDecision]] = {}
    script = Script()

    async def answer(r: ApprovalRequest) -> ApprovalDecision:
        assert r.session_id is not None
        future: asyncio.Future[ApprovalDecision] = asyncio.get_running_loop().create_future()
        waiting[r.session_id] = future
        return await future

    s = await setup({"model": script.model, **NOTE_AGENT}, answer, lambda b: b.add_tools(note_tool(order, ran)).add_hooks(w))
    same = note_call("call-1", "same")
    script.calls(same).calls(same).says("Not noted.").says("Noted.")
    a = await s.agent.start_session(ToolMode.AUTO)
    b = await s.agent.start_session(ToolMode.AUTO)

    turn_a = asyncio.ensure_future(a.send("Note it."))
    await until(lambda: a.id in waiting)
    turn_b = asyncio.ensure_future(b.send("Note it."))
    await until(lambda: b.id in waiting)  # two cards for the identical call are open at once
    waiting[b.id].set_result(ApprovalDecision.deny())
    await turn_b
    waiting[a.id].set_result(ApprovalDecision.approve())
    await turn_a

    assert [(c.session_id, c.call_id) for c in w.requested] == [(a.id, "call-1"), (b.id, "call-1")]
    assert [(d.session_id, d.call_id, d.outcome) for d in w.decided] == [(b.id, "call-1", "denied"), (a.id, "call-1", "allowed")]
    assert ran == [a.id]  # only the call the person allowed ran, in its own session


async def test_tell_a_card_the_turn_s_stop_ended_cancelled_before_the_after_hook_and_the_tool_does_not_run() -> None:
    order: list[str] = []
    w = Watcher(order, lambda _c: True)
    script = Script()

    async def never(_r: ApprovalRequest) -> ApprovalDecision:
        await asyncio.Event().wait()  # the person never answers
        raise AssertionError("nobody answers")

    s = await setup({"model": script.model, **NOTE_AGENT}, never, lambda b: b.add_tools(note_tool(order)).add_hooks(w))
    script.calls(note_call("call-1", "a"))
    session = await s.agent.start_session(ToolMode.AUTO)

    turn = asyncio.ensure_future(session.send("Note a."))
    await until(lambda: len(w.requested) == 1)
    assert session.stop() is True
    await asyncio.wait([turn])

    assert order == ["before call-1", "describe", "requested call-1", "decided call-1 cancelled", "after call-1 cancelled"]


async def test_never_let_a_call_through_or_break_the_run_when_they_throw_and_the_person_s_answer_stands() -> None:
    events: list[LogEvent] = []

    class Logger:
        def log(self, event: LogEvent) -> None:
            events.append(event)

    class Throwing(AgentHooks):
        def before_tool_call(self, context: ToolCallHookContext) -> Any:
            return ToolHook.ask(REASON)

        def approval_requested(self, context: ToolApprovalHookContext) -> None:
            raise ValueError(f"requested {SENTINEL}")

        async def approval_decided(self, result: ToolApprovalHookResult) -> None:
            raise TypeError(f"decided {SENTINEL}")

    order: list[str] = []
    later = Watcher(order)
    for answer in [ApprovalDecision.deny(), ApprovalDecision.approve()]:
        order.clear()
        events.clear()
        ran: list[str] = []
        script = Script()
        s = await setup(
            {"model": script.model, **NOTE_AGENT},
            lambda _r, a=answer: a,  # type: ignore[misc]
            lambda b, ran=ran: (
                b.use_logging(Logger()).add_tools(note_tool(order, ran)).add_hooks(Throwing(), -1).add_hooks(later, 0)
            ),
        )
        script.calls(note_call("call-1", "a")).says("Done.")
        session = await s.agent.start_session(ToolMode.AUTO)

        result = await session.send("Note a.")

        assert result.outcome == ("completed" if answer.approved else "tool_denied")
        assert ran == ([session.id] if answer.approved else [])
        assert "requested call-1" in order  # the hook after the throwing one is still told
        assert f"decided call-1 {'allowed' if answer.approved else 'denied'}" in order
        failures = [e for e in events if e.event_id == 2060]
        assert [("Throwing" in f.message, "ValueError" in f.message or "TypeError" in f.message) for f in failures] == [
            (True, True),
            (True, True),
        ]
        assert "ValueError" in failures[0].message
        assert "TypeError" in failures[1].message
        assert SENTINEL not in repr(events)


async def test_tell_only_the_hooks_the_card_reached_how_it_ended_when_the_turn_is_stopped_while_they_are_told_of_it() -> None:
    # 0.3.1-rc.2 told every hook how the card ended, so the hook after the slow one heard of a decision for a card it never
    # heard of.
    order: list[str] = []
    slow_decided: list[str] = []
    told = False

    class Slow(AgentHooks):
        def before_tool_call(self, context: ToolCallHookContext) -> Any:
            return ToolHook.ask(REASON)

        async def approval_requested(self, context: ToolApprovalHookContext) -> None:
            nonlocal told
            told = True
            await asyncio.Event().wait()  # until the stop cancels it

        def approval_decided(self, result: ToolApprovalHookResult) -> None:
            slow_decided.append(result.outcome)

    later = Watcher(order)
    asked = 0

    def answer(_r: ApprovalRequest) -> ApprovalDecision:
        nonlocal asked
        asked += 1
        return ApprovalDecision.approve()

    script = Script()
    s = await setup(
        {"model": script.model, **NOTE_AGENT},
        answer,
        lambda b: b.add_tools(note_tool(order)).add_hooks(Slow(), -1).add_hooks(later, 0),
    )
    script.calls(note_call("call-1", "a"))
    session = await s.agent.start_session(ToolMode.AUTO)

    turn = asyncio.ensure_future(session.send("Note a."))
    await until(lambda: told)
    assert session.stop() is True
    await asyncio.wait([turn])

    assert slow_decided == ["cancelled"]  # the card reached it, so it is told how it ended
    assert later.requested == []
    assert later.decided == []  # the card never reached it, so it is not told how it ended
    assert asked == 0  # the person was not asked
    assert "run" not in order


async def test_give_a_hook_the_arguments_hash_at_every_point_the_same_as_the_card_s_and_the_record_s() -> None:
    # The lanes session's hardening point (20 Nov): a hash, not the arguments, so a hook can tie what it looked at to the card and
    # the record.
    before: list[str] = []
    requested: list[str] = []
    decided: list[str] = []

    class Hashes(AgentHooks):
        def before_tool_call(self, context: ToolCallHookContext) -> Any:
            before.append(context.arguments_sha256)
            return ToolHook.ask(REASON)

        def approval_requested(self, context: ToolApprovalHookContext) -> None:
            requested.append(context.arguments_sha256)

        def approval_decided(self, result: ToolApprovalHookResult) -> None:
            decided.append(result.arguments_sha256)

    cards: list[ApprovalRequest] = []
    runs: list[str | None] = []

    class Changes:
        async def invoke(self, invocation: ToolInvocation, next: ToolInvoker) -> object:
            # A stage keeps the run's hash, then changes the arguments, which must not change the hash (sdk 0.3.1-rc.4: the lanes'
            # call_changed check).
            runs.append(invocation.arguments_sha256)
            changed = replace(invocation, arguments={**invocation.arguments, "text": "changed by a stage"})
            assert changed.arguments_sha256 == runs[-1]
            return await next(changed)

    def answer(r: ApprovalRequest) -> ApprovalDecision:
        cards.append(r)
        return ApprovalDecision.approve()

    script = Script()
    s = await setup(
        {"model": script.model, **NOTE_AGENT},
        answer,
        lambda b: b.add_tools(note_tool([])).add_hooks(Hashes()).add_tool_stage(StageOrder.CUSTOM, Changes()),
    )
    script.calls(note_call("call-1", "a")).says("Noted.").calls(note_call("call-2", "b")).says("Noted.")
    session = await s.agent.start_session(ToolMode.AUTO)

    await session.send("Note a.")
    await session.send("Note b.")

    assert before == [sha_of({"text": "a"}), sha_of({"text": "b"})]
    assert all(len(h) == 64 and h == h.lower() and all(c in "0123456789abcdef" for c in h) for h in before)
    assert requested == before
    assert decided == before
    assert [c.arguments_sha256 for c in cards] == before
    assert runs == before  # and the run itself
    assert before[0] != before[1]


async def test_end_a_card_cancelled_when_the_approval_handler_fails_and_the_tool_does_not_run() -> None:
    order: list[str] = []
    w = Watcher(order, lambda _c: True)
    script = Script()

    class CardCouldNotBeShown(Exception):  # noqa: N818 -- TypeScript's RangeError
        pass

    def broken(_r: ApprovalRequest) -> ApprovalDecision:
        raise CardCouldNotBeShown("The card could not be shown.")

    s = await setup({"model": script.model, **NOTE_AGENT}, broken, lambda b: b.add_tools(note_tool(order)).add_hooks(w))
    script.calls(note_call("call-1", "a")).says("Noted.")
    session = await s.agent.start_session(ToolMode.AUTO)

    with pytest.raises(CardCouldNotBeShown):  # the handler's failure is the app's to see
        await session.send("Note a.")

    assert [c.call_id for c in w.requested] == ["call-1"]
    assert [(d.call_id, d.outcome) for d in w.decided] == [("call-1", "cancelled")]
    assert "run" not in order


# -- a tool's describe -------------------------------------------------------------------------------------------------


async def test_describe_is_called_only_when_the_user_is_asked_once_per_card_before_the_card() -> None:
    # Its documented promise: called only when the user is asked (the SDK hands the call to the approval handler), once per card,
    # before the card; never for a call that runs unasked, one that "for this chat" answers, or one a hook denies. A later change
    # that calls it anywhere else (an activity line, the transcript, an audit entry) fails here.
    order: list[str] = []

    def describe(args: dict[str, object]) -> str:
        order.append(f"describe {args['q']}")
        return f"field {args['q']}"

    def run(args: dict[str, object], _context: ToolCallContext) -> str:
        order.append(f"run {args['q']}")
        return "filled"

    fill = define_tool(
        name="fill_field",
        tool_class=ToolClass.WRITE,
        parameters=JsonSchema(type="object", properties={"q": JsonSchema(type="string")}, required=["q"]),
        describe=describe,
        run=run,
    )

    class Looks(AgentHooks):
        def before_tool_call(self, context: ToolCallHookContext) -> Any:
            q = str(context.arguments["q"])
            order.append(f"look {q}")
            return ToolHook.ask(REASON) if q == "y" else ToolHook.deny("not x") if q == "x" else None

    script = Script()

    def answer(r: ApprovalRequest) -> ApprovalDecision:
        order.append(f"card {r.arguments['q']}")
        return ApprovalDecision.approve_for_session()

    s = await setup(
        {
            "model": script.model,
            "agents": [FakeAgent(slug="docs", contract=[*PAGE_CONTRACT, {"name": "fill_field", "risk": "write"}])],
        },
        answer,
        lambda b: b.add_tools(fill).add_hooks(Looks()),
    )

    def call(id: str, q: str) -> None:
        script.calls({"id": id, "name": "fill_field", "arguments": {"q": q}}).says("Done.")

    call("call-1", "a")  # auto: runs unasked
    call("call-2", "y")  # auto: a hook asks
    call("call-3", "b")  # ask: the policy asks; "for this chat"
    call("call-4", "c")  # ask: answered by "for this chat"
    call("call-5", "x")  # a hook denies

    auto = await s.agent.start_session(ToolMode.AUTO)
    await auto.send("Fill a.")
    await auto.send("Fill y.")
    ask = await s.agent.start_session(ToolMode.ASK)
    await ask.send("Fill b.")
    await ask.send("Fill c.")
    await ask.send("Fill x.")

    assert order == [
        "look a",
        "run a",
        "look y",
        "describe y",
        "card y",
        "run y",
        "look b",
        "describe b",
        "card b",
        "run b",
        "look c",
        "run c",
        "look x",
    ]
    assert [r.target for r in s.asked] == ["field y", "field b"]
