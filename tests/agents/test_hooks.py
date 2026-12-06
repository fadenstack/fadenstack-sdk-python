"""The hook API through a whole agent: the order of the hooks, what they see, what they can and cannot change, their notes, and
what a hook that throws leaves alone. TypeScript: `test/hooks.test.ts`. The hook API and its runner directly are tested in
`test_hooks_unit.py`.

Adaptations: a frozen context raises `FrozenInstanceError` where TypeScript's raises `TypeError` (the arguments' mapping still
raises `TypeError`); the hook that throws raises Python's own errors, and the log names their types (`ValueError`, `TypeError`).
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any, cast

import pytest

from fadenstack.agents.approvals import ApprovalDecision
from fadenstack.agents.hooks import (
    MAX_HOOK_NOTES,
    AgentHooks,
    ModelCallHookContext,
    ModelCallHookResult,
    ToolCallHookContext,
    ToolCallHookResult,
    ToolHook,
)
from fadenstack.agents.tools import define_tool
from fadenstack.agents.transcript import EntryTypes
from fadenstack.client import LogEvent, ToolClass, ToolMode
from fadenstack.testing import FakeAgent, FakeModelRequest, FakeReply, last_tool_results

from .approval_support import calls_once, show
from .approval_support import isolated_storage as isolated_storage  # noqa: PLC0414 -- an autouse fixture
from .helpers import PAGE_CONTRACT, setup

SENTINEL = "SENTINEL-HOOK-41"

NOTES: dict[str, Any] = {"agents": [FakeAgent(slug="docs", contract=[*PAGE_CONTRACT, {"name": "stamp"}])]}


class Probe(AgentHooks):
    """A hook that records what it sees, tagged by name, and answers as it is told."""

    def __init__(self, name: str, log: list[str], verdict: Callable[[ToolCallHookContext], object] | None = None) -> None:
        self.name = name
        self.log = log
        self.verdict = verdict
        self.before: list[ToolCallHookContext] = []
        self.after: list[ToolCallHookResult] = []
        self.model_before: list[ModelCallHookContext] = []
        self.model_after: list[ModelCallHookResult] = []

    def before_model_call(self, context: ModelCallHookContext) -> None:
        self.log.append(f"{self.name}:before-model")
        self.model_before.append(context)

    def after_model_call(self, result: ModelCallHookResult) -> None:
        self.log.append(f"{self.name}:after-model")
        self.model_after.append(result)

    def before_tool_call(self, context: ToolCallHookContext) -> Any:
        self.log.append(f"{self.name}:before-tool")
        self.before.append(context)
        return self.verdict(context) if self.verdict is not None else None

    def after_tool_call(self, result: ToolCallHookResult) -> None:
        self.log.append(f"{self.name}:after-tool")
        self.after.append(result)


async def test_run_before_hooks_by_order_then_registration_and_after_hooks_in_the_reverse() -> None:
    log: list[str] = []
    a, b, c, d = (Probe(n, log) for n in "abcd")
    s = await setup(
        {**NOTES, "model": calls_once("read_page", {"page": 7})},
        configure=lambda builder: builder.add_hooks(c, 5).add_hooks(a, 1).add_hooks(b, 1).add_hooks(d, -3),
    )
    session = await s.agent.start_session(ToolMode.AUTO)
    await session.send("Go")
    assert [entry for entry in log if entry.endswith("tool")] == [
        "d:before-tool",
        "a:before-tool",
        "b:before-tool",
        "c:before-tool",
        "c:after-tool",
        "b:after-tool",
        "a:after-tool",
        "d:after-tool",
    ]
    assert [entry for entry in log if entry.endswith("model")][:8] == [
        "d:before-model",
        "a:before-model",
        "b:before-model",
        "c:before-model",
        "c:after-model",
        "b:after-model",
        "a:after-model",
        "d:after-model",
    ]


async def test_show_a_tool_hook_the_call_and_the_policy_s_decision_and_the_after_hook_the_outcome_and_a_host_tool_s_result() -> (
    None
):
    p = Probe("p", [])
    s = await setup({**NOTES, "model": calls_once("read_page", {"page": 7})}, configure=lambda b: b.add_hooks(p))
    session = await s.agent.start_session(ToolMode.AUTO)
    result = await session.send("Go")
    assert len(s.asked) == 0
    assert len(p.before) == 1
    show(
        p.before[0],
        tool_name="read_page",
        source="host",
        tool_class=ToolClass.READ,
        call_id="call-1",
        decision="runs",
        agent_name="docs",
        turn_id=result.turn_id,
        session_id=session.id,
        arguments={"page": 7},
    )
    show(p.after[0], outcome="ok", decision="runs", result_text="Table T1, 4 rows")
    with pytest.raises(dataclasses.FrozenInstanceError):
        p.before[0].tool_name = "other"  # type: ignore[misc]
    with pytest.raises(TypeError):
        p.before[0].arguments["page"] = 8  # type: ignore[index]


async def test_show_a_call_the_policy_asks_about_as_asks_and_a_declined_one_ends_denied() -> None:
    p = Probe("p", [])
    s = await setup(
        {**NOTES, "model": calls_once("write_page", {"page": 8, "text": "x"})},
        lambda _r: ApprovalDecision(approved=False),
        lambda b: b.add_hooks(p),
    )
    session = await s.agent.start_session(ToolMode.ASK)
    await session.send("Go")
    assert len(s.asked) == 1
    assert p.before[0].decision == "asks"
    assert p.after[0].outcome == "denied"


@pytest.mark.parametrize(
    ("tool", "tool_class", "args"),
    [("delete_page", ToolClass.DESTRUCTIVE, {"page": 7}), ("stamp", ToolClass.UNKNOWN, {})],
)
async def test_cannot_get_a_call_run_without_the_card_by_going_on(tool: str, tool_class: ToolClass, args: dict[str, Any]) -> None:
    p = Probe("p", [], lambda _c: ToolHook.continue_())
    stamp = define_tool(name="stamp", description="Stamps.", run=lambda _a, _c: "stamped")
    s = await setup(
        {**NOTES, "model": calls_once(tool, dict(args))},
        lambda _r: ApprovalDecision(approved=False),
        lambda b: b.add_hooks(p).add_tools(stamp),
    )
    session = await s.agent.start_session(ToolMode.AUTO)
    await session.send("Go")
    assert [a.tool_class for a in s.asked] == [tool_class]
    assert s.pages.deleted == []
    assert p.before[0].decision == "asks"


async def test_leave_a_call_the_policy_refused_refused_whatever_a_hook_answers() -> None:
    for verdict in [ToolHook.continue_(), ToolHook.ask("please"), ToolHook.deny("no"), {"action": "approve"}]:
        p = Probe("p", [], lambda _c, v=verdict: v)  # type: ignore[misc]
        s = await setup(
            {**NOTES, "model": calls_once("delete_page", {"page": 7})},
            lambda _r: ApprovalDecision(approved=True),
            lambda b, p=p: b.add_hooks(p),  # type: ignore[misc]
        )
        session = await s.agent.start_session(ToolMode.READ_ONLY)
        result = await session.send("Go")
        assert result.outcome == "tool_denied"
        assert len(s.asked) == 0
        assert s.pages.deleted == []
        assert p.before[0].decision == "refused"
        assert p.after[0].outcome == "denied"


async def test_has_no_answer_that_approves_an_unknown_answer_counts_as_going_on_and_the_card_is_still_shown() -> None:
    # Python callers can return anything; only "ask" and "deny" change a call, and nothing loosens one.
    answers: list[object] = [{"action": "approve"}, {"action": "allow", "approved": True}, {"action": "run"}, "approve", 7, None]
    for verdict in answers:
        p = Probe("p", [], lambda _c, v=verdict: v)  # type: ignore[misc]
        s = await setup(
            {**NOTES, "model": calls_once("delete_page", {"page": 7})},
            lambda _r: ApprovalDecision(approved=False),
            lambda b, p=p: b.add_hooks(p),  # type: ignore[misc]
        )
        session = await s.agent.start_session(ToolMode.AUTO)
        await session.send("Go")
        assert [a.tool_name for a in s.asked] == ["delete_page"]
        assert s.pages.deleted == []
    assert sorted(n for n in vars(ToolHook) if not n.startswith("_")) == ["ask", "continue_", "deny"]


async def test_cannot_change_a_class_the_context_is_frozen_and_a_changed_copy_changes_nothing() -> None:
    tried: list[BaseException] = []

    class Tries(AgentHooks):
        def before_tool_call(self, context: ToolCallHookContext) -> None:
            try:
                context.tool_class = ToolClass.READ  # type: ignore[misc]
            except BaseException as error:
                tried.append(error)
            with contextlib.suppress(TypeError):  # frozen
                context.arguments["page"] = 8  # type: ignore[index]

    s = await setup(
        {**NOTES, "model": calls_once("delete_page", {"page": 7})},
        lambda _r: ApprovalDecision(approved=False),
        lambda b: b.add_hooks(Tries()),
    )
    session = await s.agent.start_session(ToolMode.AUTO)
    await session.send("Go")
    assert len(tried) == 1
    assert isinstance(tried[0], dataclasses.FrozenInstanceError)
    assert [(a.tool_name, a.tool_class) for a in s.asked] == [("delete_page", ToolClass.DESTRUCTIVE)]
    assert dict(s.asked[0].arguments) == {"page": 7}


async def test_let_a_hook_ask_for_a_call_the_policy_would_run_unasked_even_after_an_allow_always() -> None:
    p = Probe("p", [], lambda _c: ToolHook.ask("The app wants to see this one."))
    s = await setup(
        {**NOTES, "model": calls_once("write_page", {"page": 8, "text": "a"})},
        lambda _r: ApprovalDecision(approved=True, always=True),
        lambda b: b.add_hooks(p),
    )
    session = await s.agent.start_session(ToolMode.AUTO)
    await session.send("Go")
    assert p.before[0].decision == "runs"
    assert len(s.asked) == 1
    show(s.asked[0], reason="The app wants to see this one.")
    assert s.asked[0].can_allow_always is False
    # asked again the next time: the "always" it answered was not taken
    s.gateway.set_model(calls_once("write_page", {"page": 8, "text": "b"}))
    await session.send("Again")
    assert len(s.asked) == 2


async def test_let_a_hook_deny_the_reason_is_cut_to_500_characters_and_the_model_hears_a_declined_call() -> None:
    p = Probe("p", [], lambda _c: ToolHook.deny("x" * 600))
    s = await setup({**NOTES, "model": calls_once("read_page", {"page": 7})}, configure=lambda b: b.add_hooks(p))
    session = await s.agent.start_session(ToolMode.AUTO)
    result = await session.send("Go")
    assert result.outcome == "tool_denied"
    assert len(s.asked) == 0
    text = next(iter(last_tool_results(s.gateway.model_calls[1]).values()))
    assert text == f"'read_page' was declined by the app ({'x' * 500})."
    assert p.after[0].outcome == "denied"


async def test_stop_the_before_hooks_after_a_deny_and_a_later_ask_does_not_undo_it() -> None:
    log: list[str] = []
    first = Probe("a", log, lambda _c: ToolHook.deny("stop"))
    second = Probe("b", log, lambda _c: ToolHook.ask())
    s = await setup(
        {**NOTES, "model": calls_once("read_page", {"page": 7})},
        configure=lambda b: b.add_hooks(first, 0).add_hooks(second, 1),
    )
    session = await s.agent.start_session(ToolMode.AUTO)
    await session.send("Go")
    assert len(s.asked) == 0
    assert "b:before-tool" not in log
    assert "b:after-tool" in log


async def test_keep_a_hook_s_notes_bounded_in_the_call_s_transcript_entry_and_never_send_them_to_the_server() -> None:
    notes = {"k" * 100: "v" * 300}
    for i in range(1, 20):
        notes[f"key{i}"] = "v" * 300
    p = Probe("p", [], lambda _c: ToolHook.continue_(notes))
    s = await setup({**NOTES, "model": calls_once("read_page", {"page": 7})}, configure=lambda b: b.add_hooks(p))
    session = await s.agent.start_session(ToolMode.AUTO)
    await session.send("Go")
    await s.agent.flush()
    entry = next(e for e in session.transcript if e.type == EntryTypes.TOOL_COMPLETE)
    kept = cast("dict[str, str]", entry.data["notes"])
    assert len(kept) == MAX_HOOK_NOTES
    assert "k" * 64 in kept
    assert all(v == "v" * 200 for v in kept.values())
    sent = json.dumps(
        [
            [(r.method, r.path, r.headers, r.body) for r in s.gateway.requests],
            [c.body for c in s.gateway.model_calls],
            s.gateway.reported,
        ],
        default=str,
    )
    assert "vvvvvvvv" not in sent
    assert "key1" not in sent


async def test_write_no_notes_field_for_a_call_without_notes_or_an_agent_without_hooks() -> None:
    s = await setup({**NOTES, "model": calls_once("read_page", {"page": 7})})
    session = await s.agent.start_session(ToolMode.AUTO)
    await session.send("Go")
    entry = next(e for e in session.transcript if e.type == EntryTypes.TOOL_COMPLETE)
    assert "notes" not in entry.data


async def test_never_break_the_run_when_they_throw_the_error_is_logged_without_its_message_and_the_call_goes_on() -> None:
    events: list[LogEvent] = []

    class Logger:
        def log(self, event: LogEvent) -> None:
            events.append(event)

    class Throwing(AgentHooks):
        def before_model_call(self, context: ModelCallHookContext) -> None:
            raise RuntimeError(f"model {SENTINEL}")

        def after_model_call(self, result: ModelCallHookResult) -> None:
            raise RuntimeError(f"after model {SENTINEL}")

        def before_tool_call(self, context: ToolCallHookContext) -> Any:
            raise ValueError(f"before tool {SENTINEL}")

        async def after_tool_call(self, result: ToolCallHookResult) -> None:
            raise TypeError(f"after tool {SENTINEL}")

    log: list[str] = []
    later = Probe("later", log)
    s = await setup(
        {**NOTES, "model": calls_once("delete_page", {"page": 7})},
        lambda _r: ApprovalDecision(approved=True),
        lambda b: b.use_logging(Logger()).add_hooks(Throwing(), -1).add_hooks(later, 0),
    )
    session = await s.agent.start_session(ToolMode.AUTO)
    result = await session.send("Go")
    assert result.outcome == "completed"
    assert len(s.asked) == 1  # a destructive call still asked
    assert s.pages.deleted == [7]
    assert "later:before-tool" in log
    assert "later:after-tool" in log
    failures = [e for e in events if e.event_id == 2060]
    assert len(failures) == 6
    assert all("Throwing" in f.message for f in failures)
    assert any("ValueError" in f.message for f in failures)
    assert any("TypeError" in f.message for f in failures)
    assert SENTINEL not in repr(events)


async def test_show_a_model_hook_names_ids_counts_and_the_outcome_and_text_only_when_the_app_asks_for_content() -> None:
    plain = Probe("p", [])
    s = await setup({**NOTES, "model": calls_once("read_page", {"page": 7})}, configure=lambda b: b.add_hooks(plain))
    session = await s.agent.start_session(ToolMode.AUTO)
    result = await session.send("Go")
    assert len(plain.model_before) == 2
    show(
        plain.model_before[0],
        agent_name="docs",
        session_id=session.id,
        turn_id=result.turn_id,
        round=1,
        message_count=1,
        tool_count=3,
        messages=None,
    )
    assert [a.outcome for a in plain.model_after] == ["ok", "ok"]
    assert plain.model_after[0].tool_call_count == 1
    assert all(a.text is None for a in plain.model_after)

    asked = Probe("c", [])
    t = await setup(
        {**NOTES, "model": calls_once("read_page", {"page": 7})},
        configure=lambda b: b.add_hooks(asked).use_hook_content(),
    )
    assert t.agent.content_logging.is_on is False  # offered is not on
    t.agent.start_content_logging(timedelta(hours=1))
    await (await t.agent.start_session(ToolMode.AUTO)).send("Go")
    first_messages = asked.model_before[0].messages
    assert first_messages is not None
    assert len(first_messages) > 0
    assert asked.model_after[1].text == "Done."


async def test_report_a_failed_model_call_to_the_after_hook_as_an_error() -> None:
    p = Probe("p", [])

    def down(_request: FakeModelRequest) -> FakeReply:
        raise RuntimeError("model down")

    s = await setup({**NOTES, "model": down}, configure=lambda b: b.add_hooks(p))
    session = await s.agent.start_session(ToolMode.AUTO)
    with contextlib.suppress(Exception):  # the turn fails; the hook's view is what is asserted
        await session.send("Go")
    assert p.model_after[0].outcome == "error"
