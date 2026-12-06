"""Added for the port: the hook API and its runner, directly. TypeScript tests them through a whole agent (`test/hooks.test.ts`,
which needs `setup()` from `test/helpers.ts`, not ported yet); the expected values are those assertions': a deny's reason is
cut to 500 characters, at most 8 notes of 64 and 200 characters, the before-hooks stop after a deny, a hook that throws is
logged by its name and the error's type, never its message, and there is no answer that approves.

Added to those: the approval card's hooks (0.3.1), `frozen_copy`, the constants at, below and above their edges.
"""

import asyncio
import dataclasses
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any, cast

import pytest

from fadenstack.agents.approvals import ApprovalScope
from fadenstack.agents.hooks import (
    GO_ON,
    MAX_HOOK_NOTE_KEY,
    MAX_HOOK_NOTE_VALUE,
    MAX_HOOK_NOTES,
    MAX_HOOK_REASON,
    AgentHooks,
    ApprovalOutcome,
    AskVerdict,
    ContinueVerdict,
    DenyVerdict,
    HookOutcome,
    HookRunner,
    ModelCallHookContext,
    ModelCallHookResult,
    ToolApprovalHookContext,
    ToolApprovalHookResult,
    ToolCallHookContext,
    ToolCallHookResult,
    ToolHook,
    ToolHookAnswer,
    ToolPolicyDecision,
    frozen_copy,
)
from fadenstack.client import LogEvent, ToolClass

SENTINEL = "MARBLE-SECRET-91"


def model_context() -> ModelCallHookContext:
    return ModelCallHookContext(agent_name="a", session_id="s", turn_id="t", round=1, message_count=2, tool_count=3)


def model_result() -> ModelCallHookResult:
    return ModelCallHookResult(
        agent_name="a",
        session_id="s",
        turn_id="t",
        round=1,
        outcome=HookOutcome.OK,
        duration=timedelta(milliseconds=5),
        tool_call_count=1,
    )


def tool_context() -> ToolCallHookContext:
    return ToolCallHookContext(
        agent_name="a",
        session_id="s",
        turn_id="t",
        tool_name="read_page",
        source="host",
        tool_class=ToolClass.READ,
        call_id="c",
        arguments={"page": 7},
        arguments_sha256="ab" * 32,
        decision=ToolPolicyDecision.RUNS,
    )


def tool_result() -> ToolCallHookResult:
    return ToolCallHookResult(
        agent_name="a",
        session_id="s",
        turn_id="t",
        tool_name="read_page",
        source="host",
        tool_class=ToolClass.READ,
        call_id="c",
        decision=ToolPolicyDecision.RUNS,
        outcome=HookOutcome.OK,
        duration=timedelta(milliseconds=1),
    )


def approval_context(asked_by_hook: bool = False) -> ToolApprovalHookContext:
    return ToolApprovalHookContext(
        agent_name="a",
        session_id="s",
        turn_id="t",
        tool_name="delete_page",
        source="host",
        tool_class=ToolClass.DESTRUCTIVE,
        call_id="c",
        arguments_sha256="cd" * 32,
        asked_by_hook=asked_by_hook,
    )


def approval_result() -> ToolApprovalHookResult:
    return ToolApprovalHookResult(
        agent_name="a",
        session_id="s",
        turn_id="t",
        tool_name="delete_page",
        source="host",
        tool_class=ToolClass.DESTRUCTIVE,
        call_id="c",
        arguments_sha256="cd" * 32,
        asked_by_hook=False,
        outcome=ApprovalOutcome.ALLOWED,
        scope=ApprovalScope.ONCE,
    )


class Capture:
    def __init__(self) -> None:
        self.events: list[LogEvent] = []

    def log(self, event: LogEvent) -> None:
        self.events.append(event)


def runner(*hooks: object, content: bool = False, logger: Capture | None = None) -> HookRunner:
    return HookRunner(cast("Any", list(hooks)), lambda: content, logger)


class Probe(AgentHooks):
    """A hook that writes what it hears, and answers `verdict` before a tool call."""

    def __init__(self, name: str, log: list[str], verdict: Callable[[], object] | None = None) -> None:
        self.name = name
        self.log = log
        self.verdict = verdict

    def before_model_call(self, context: ModelCallHookContext) -> None:
        self.log.append(f"{self.name}:before-model")

    async def after_model_call(self, result: ModelCallHookResult) -> None:
        self.log.append(f"{self.name}:after-model")

    async def before_tool_call(self, context: ToolCallHookContext) -> Any:
        self.log.append(f"{self.name}:before-tool")
        return self.verdict() if self.verdict else None

    def after_tool_call(self, result: ToolCallHookResult) -> None:
        self.log.append(f"{self.name}:after-tool")

    def approval_requested(self, context: ToolApprovalHookContext) -> None:
        self.log.append(f"{self.name}:requested")

    async def approval_decided(self, result: ToolApprovalHookResult) -> None:
        self.log.append(f"{self.name}:decided")


def returning(value: object) -> Callable[[], object]:
    return lambda: value


def test_the_limits() -> None:
    assert (MAX_HOOK_REASON, MAX_HOOK_NOTES, MAX_HOOK_NOTE_KEY, MAX_HOOK_NOTE_VALUE) == (500, 8, 64, 200)


def test_the_words_have_the_wire_values() -> None:
    assert [o.value for o in HookOutcome] == ["ok", "error", "denied", "cancelled"]
    assert [d.value for d in ToolPolicyDecision] == ["runs", "asks", "refused"]
    assert [o.value for o in ApprovalOutcome] == ["allowed", "denied", "timed_out", "cancelled"]


def test_what_a_hook_sees_is_frozen_and_keeps_its_fields() -> None:
    for seen in (model_context(), model_result(), tool_context(), tool_result(), approval_context(), approval_result()):
        with pytest.raises(dataclasses.FrozenInstanceError):
            seen.agent_name = "x"  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]
    assert model_context().model is None
    assert model_context().messages is None
    assert model_result().text is None
    assert model_result().input_tokens is None
    assert tool_context().server is None
    assert tool_result().result_text is None
    result = approval_result()
    assert isinstance(result, ToolApprovalHookContext)
    assert (result.outcome, result.scope, result.call_id) == (ApprovalOutcome.ALLOWED, ApprovalScope.ONCE, "c")
    assert dataclasses.replace(result, outcome=ApprovalOutcome.DENIED, scope=None).scope is None


def test_the_ways_to_answer() -> None:
    assert ToolHook.continue_() == ContinueVerdict()
    assert ToolHook.ask() == AskVerdict()
    assert ToolHook.ask("why") == AskVerdict(reason="why")
    assert ToolHook.deny("no") == DenyVerdict(reason="no")
    assert [ToolHook.continue_().action, ToolHook.ask().action, ToolHook.deny("x").action] == ["continue", "ask", "deny"]
    assert {n for n in vars(ToolHook) if not n.startswith("_")} == {"continue_", "ask", "deny"}


def test_notes_are_kept_as_a_frozen_copy_and_an_empty_set_is_kept_too() -> None:
    notes = {"a": "1"}
    verdict = ToolHook.continue_(notes)
    notes["b"] = "2"
    assert dict(cast("Mapping[str, str]", verdict.notes)) == {"a": "1"}
    with pytest.raises(TypeError):
        cast("Any", verdict.notes)["c"] = "3"
    assert ToolHook.continue_({}).notes == {}
    assert ToolHook.continue_().notes is None
    assert dict(cast("Mapping[str, str]", ToolHook.ask("r", {"k": "v"}).notes)) == {"k": "v"}
    assert dict(cast("Mapping[str, str]", ToolHook.deny("r", {"k": "v"}).notes)) == {"k": "v"}
    with pytest.raises(dataclasses.FrozenInstanceError):
        verdict.action = "ask"  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]


def test_go_on_says_nothing() -> None:
    assert ToolHookAnswer(ask=False, deny=False, reason=None, notes=()) == GO_ON


async def test_a_base_hook_does_nothing_and_a_runner_without_hooks_goes_on() -> None:
    class Base(AgentHooks):
        pass

    base = Base()
    assert base.name is None
    assert base.before_model_call(model_context()) is None
    assert base.after_model_call(model_result()) is None
    assert base.before_tool_call(tool_context()) is None
    assert base.after_tool_call(tool_result()) is None
    assert base.approval_requested(approval_context()) is None
    assert base.approval_decided(approval_result()) is None
    empty = runner()
    assert empty.any is False
    assert await empty.before_tool(tool_context(), True) == GO_ON
    assert runner(base).any is True


def test_content_is_asked_at_each_call() -> None:
    state = {"on": False}
    r = HookRunner([], lambda: state["on"], None)
    assert r.content is False
    state["on"] = True
    assert r.content is True


async def test_before_hooks_run_in_the_order_given_and_after_hooks_in_the_reverse() -> None:
    log: list[str] = []
    r = runner(Probe("a", log), Probe("b", log), Probe("c", log))
    await r.before_model(model_context())
    await r.before_tool(tool_context(), True)
    await r.after_tool(tool_result())
    await r.after_model(model_result())
    assert log == [
        "a:before-model", "b:before-model", "c:before-model",
        "a:before-tool", "b:before-tool", "c:before-tool",
        "c:after-tool", "b:after-tool", "a:after-tool",
        "c:after-model", "b:after-model", "a:after-model",
    ]  # fmt: skip


async def test_a_hook_with_only_some_methods_is_skipped_for_the_rest() -> None:
    class OnlyAfter:
        def __init__(self) -> None:
            self.heard: list[str] = []

        def after_tool_call(self, result: ToolCallHookResult) -> None:
            self.heard.append(result.call_id)

    only = OnlyAfter()
    r = runner(only)
    await r.before_model(model_context())
    assert await r.before_tool(tool_context(), True) == GO_ON
    await r.approval_requested(approval_context(), [])
    await r.approval_decided(approval_result(), [only])  # type: ignore[list-item]  # pyright: ignore[reportArgumentType]
    await r.after_tool(tool_result())
    assert only.heard == ["c"]


async def test_a_hook_that_throws_is_logged_by_name_and_error_type_never_by_message_and_the_rest_go_on() -> None:
    capture = Capture()
    log: list[str] = []

    class Throwing(AgentHooks):
        def before_model_call(self, context: ModelCallHookContext) -> None:
            raise ValueError(f"model {SENTINEL}")

        async def after_model_call(self, result: ModelCallHookResult) -> None:
            raise RuntimeError(f"after model {SENTINEL}")

        def before_tool_call(self, context: ToolCallHookContext) -> Any:
            raise TypeError(f"before tool {SENTINEL}")

        async def after_tool_call(self, result: ToolCallHookResult) -> None:
            raise KeyError(SENTINEL)

        def approval_requested(self, context: ToolApprovalHookContext) -> None:
            raise OSError(SENTINEL)

        def approval_decided(self, result: ToolApprovalHookResult) -> None:
            raise LookupError(SENTINEL)

    r = runner(Throwing(), Probe("later", log), logger=capture)
    told: list[AgentHooks] = []
    await r.before_model(model_context())
    assert await r.before_tool(tool_context(), True) == GO_ON
    await r.approval_requested(approval_context(), told)
    await r.approval_decided(approval_result(), told)
    await r.after_tool(tool_result())
    await r.after_model(model_result())
    assert "later:before-tool" in log
    assert "later:after-model" in log
    failures = capture.events
    assert [(f.event_id, f.fields["HookType"], f.fields["ErrorType"]) for f in failures] == [
        (2060, "Throwing", "ValueError"),
        (2060, "Throwing", "TypeError"),
        (2060, "Throwing", "OSError"),
        (2060, "Throwing", "LookupError"),
        (2060, "Throwing", "KeyError"),
        (2060, "Throwing", "RuntimeError"),
    ]
    assert SENTINEL not in repr(failures)
    assert failures[0].message == "A hook (Throwing) threw ValueError; the call goes on as the policy decided"


async def test_a_hook_named_by_the_app_is_logged_under_that_name_and_a_runner_without_a_logger_logs_nowhere() -> None:
    capture = Capture()

    class Named(AgentHooks):
        name = "audit"

        def before_model_call(self, context: ModelCallHookContext) -> None:
            raise ValueError("x")

    await runner(Named(), logger=capture).before_model(model_context())
    assert capture.events[0].fields["HookType"] == "audit"
    await runner(Named()).before_model(model_context())  # no logger: nothing to write to, nothing raised


async def test_a_cancelled_task_is_not_swallowed_by_a_hook_wait() -> None:
    class Slow(AgentHooks):
        async def before_model_call(self, context: ModelCallHookContext) -> None:
            await asyncio.sleep(60)

    task = asyncio.create_task(runner(Slow()).before_model(model_context()))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_a_deny_stops_the_line_and_a_later_ask_does_not_undo_it() -> None:
    log: list[str] = []
    r = runner(
        Probe("first", log, lambda: ToolHook.ask("asks")),
        Probe("second", log, lambda: ToolHook.deny("no", {"k": "v"})),
        Probe("third", log, lambda: ToolHook.ask("again")),
    )
    answer = await r.before_tool(tool_context(), True)
    assert answer == ToolHookAnswer(ask=False, deny=True, reason="no", notes=(("k", "v"),))
    assert "third:before-tool" not in log


async def test_the_first_ask_wins_and_its_reason_stays() -> None:
    r = runner(
        Probe("a", [], lambda: ToolHook.ask("first")), Probe("b", [], lambda: ToolHook.ask("second")), Probe("c", [], None)
    )
    assert await r.before_tool(tool_context(), True) == ToolHookAnswer(ask=True, deny=False, reason="first", notes=())
    quiet = runner(Probe("a", [], ToolHook.ask))
    assert await quiet.before_tool(tool_context(), True) == ToolHookAnswer(ask=True, deny=False, reason=None, notes=())


@pytest.mark.parametrize(("length", "kept"), [(1, 1), (499, 499), (500, 500), (501, 500), (2000, 500)])
async def test_a_reason_is_cut_to_500_characters(length: int, kept: int) -> None:
    for verdict in (ToolHook.deny("x" * length), ToolHook.ask("x" * length)):
        answer = await runner(Probe("a", [], lambda v=verdict: v)).before_tool(tool_context(), True)
        assert answer.reason == "x" * kept


async def test_a_reason_is_cut_in_characters_never_inside_one() -> None:
    emoji = "\U0001f600"
    answer = await runner(Probe("a", [], lambda: ToolHook.deny("x" * 499 + emoji + "y"))).before_tool(tool_context(), True)
    assert answer.reason == "x" * 499 + emoji


@pytest.mark.parametrize("reason", ["", "   ", "\n\t", "\u00a0\ufeff"])
async def test_a_deny_without_a_readable_reason_says_it_was_declined_by_the_app(reason: str) -> None:
    answer = await runner(Probe("a", [], lambda: DenyVerdict(reason=reason))).before_tool(tool_context(), True)
    assert (answer.deny, answer.reason) == (True, "declined by the app")


async def test_there_is_no_answer_that_approves_every_other_value_goes_on() -> None:
    values: list[object] = [
        None,
        "approve",
        7,
        True,
        [],
        {"action": "approve"},
        {"action": "allow", "reason": "x"},
        object(),
        {"action": 3},
    ]
    for value in values:
        answer = await runner(Probe("a", [], returning(value))).before_tool(tool_context(), True)
        assert (answer.ask, answer.deny, answer.reason) == (False, False, None), value


async def test_a_plain_mapping_is_read_as_a_verdict() -> None:
    answer = await runner(Probe("a", [], lambda: {"action": "deny", "reason": "mapped", "notes": {"n": "v"}})).before_tool(
        tool_context(), True
    )
    assert answer == ToolHookAnswer(ask=False, deny=True, reason="mapped", notes=(("n", "v"),))
    asked = await runner(Probe("a", [], lambda: {"action": "ask"})).before_tool(tool_context(), True)
    assert (asked.ask, asked.reason) == (True, None)


async def test_when_the_policy_refused_the_hooks_are_told_and_their_answers_dropped_but_the_notes_stay() -> None:
    log: list[str] = []
    r = runner(Probe("a", log, lambda: ToolHook.deny("no", {"k": "v"})), Probe("b", log, lambda: ToolHook.ask("x")))
    answer = await r.before_tool(tool_context(), False)
    assert log == ["a:before-tool", "b:before-tool"]
    assert answer == ToolHookAnswer(ask=False, deny=False, reason=None, notes=(("k", "v"),))


async def test_notes_are_bounded_at_8_of_64_and_200_characters() -> None:
    notes = {"k" * 100: "v" * 300}
    for i in range(1, 20):
        notes[f"key{i}"] = "v" * 300
    answer = await runner(Probe("a", [], lambda: ToolHook.continue_(notes))).before_tool(tool_context(), True)
    assert len(answer.notes) == MAX_HOOK_NOTES
    assert answer.notes[0] == ("k" * 64, "v" * 200)
    assert all(len(key) <= 64 and value == "v" * 200 for key, value in answer.notes)
    assert [key for key, _ in answer.notes[1:]] == [f"key{i}" for i in range(1, 8)]


@pytest.mark.parametrize(("size", "kept"), [(7, 7), (8, 8), (9, 8)])
async def test_the_number_of_notes_is_at_the_edge_8(size: int, kept: int) -> None:
    notes = {f"n{i}": "v" for i in range(size)}
    answer = await runner(Probe("a", [], lambda: ToolHook.continue_(notes))).before_tool(tool_context(), True)
    assert len(answer.notes) == kept


@pytest.mark.parametrize(("length", "kept"), [(63, 63), (64, 64), (65, 64)])
async def test_the_key_of_a_note_is_cut_at_the_edge_64_and_its_value_at_200(length: int, kept: int) -> None:
    answer = await runner(Probe("a", [], lambda: ToolHook.continue_({"k" * length: "v" * (length * 4)}))).before_tool(
        tool_context(), True
    )
    ((key, value),) = answer.notes
    assert (len(key), len(value)) == (kept, min(length * 4, 200))


async def test_notes_are_all_hooks_together_keys_are_trimmed_blank_keys_skipped_and_values_made_text() -> None:
    first = Probe("a", [], lambda: ToolHook.continue_({"  padded  ": "x", "  ": "blank", "n": "1"}))
    second = Probe("b", [], lambda: {"notes": {"num": 5, "flag": True, "nothing": None, "frac": 1.0}})
    answer = await runner(first, second).before_tool(tool_context(), True)
    assert answer.notes == (("padded", "x"), ("n", "1"), ("num", "5"), ("flag", "true"), ("nothing", ""), ("frac", "1"))


async def test_notes_that_are_no_mapping_are_ignored() -> None:
    answer = await runner(Probe("a", [], lambda: {"action": "continue", "notes": ["x"]})).before_tool(tool_context(), True)
    assert answer.notes == ()


async def test_the_approval_hooks_hear_in_order_and_the_decision_goes_back_over_those_reached_in_reverse() -> None:
    log: list[str] = []
    r = runner(Probe("a", log), Probe("b", log), Probe("c", log))
    told: list[AgentHooks] = []
    await r.approval_requested(approval_context(), told)
    assert [cast("Probe", h).name for h in told] == ["a", "b", "c"]
    await r.approval_decided(approval_result(), told)
    assert log == ["a:requested", "b:requested", "c:requested", "c:decided", "b:decided", "a:decided"]


async def test_a_card_cancelled_while_the_hooks_are_told_leaves_the_later_hooks_out_of_both() -> None:
    log: list[str] = []

    class Stopping(Probe):
        def approval_requested(self, context: ToolApprovalHookContext) -> None:
            raise asyncio.CancelledError

    a, b, c = Probe("a", log), Stopping("b", log), Probe("c", log)
    r = runner(a, b, c)
    told: list[AgentHooks] = []
    with pytest.raises(asyncio.CancelledError):
        await r.approval_requested(approval_context(), told)
    assert told == [a, b]
    await r.approval_decided(approval_result(), told)
    assert log == ["a:requested", "b:decided", "a:decided"]


async def test_the_decision_stands_whatever_a_hook_does() -> None:
    capture = Capture()

    class Bad(AgentHooks):
        def approval_decided(self, result: ToolApprovalHookResult) -> None:
            raise RuntimeError(SENTINEL)

    log: list[str] = []
    bad, good = Bad(), Probe("good", log)
    await runner(good, bad, logger=capture).approval_decided(approval_result(), [good, bad])
    assert log == ["good:decided"]
    assert [e.event_id for e in capture.events] == [2060]


def test_a_frozen_copy_cannot_be_changed_and_leaves_the_original_alone() -> None:
    original: dict[str, object] = {"page": 7, "list": [1, {"x": 2}], "map": {"y": [3]}}
    copy = frozen_copy(original)
    assert copy == {"page": 7, "list": (1, {"x": 2}), "map": {"y": (3,)}}
    with pytest.raises(TypeError):
        cast("Any", copy)["page"] = 8
    inner = cast("Mapping[str, Any]", copy["map"])
    with pytest.raises(TypeError):
        cast("Any", inner)["z"] = 1
    assert isinstance(copy["list"], tuple)
    original["page"] = 99
    cast("list[Any]", original["list"]).append(0)
    assert copy["page"] == 7
    assert len(cast("tuple[Any, ...]", copy["list"])) == 2


def test_a_value_that_cannot_be_copied_is_shared_instead() -> None:
    class Stubborn:
        def __deepcopy__(self, memo: object) -> None:
            raise TypeError("no")

    stubborn = Stubborn()
    copy = frozen_copy({"a": stubborn, "b": [1]})
    assert copy["a"] is stubborn
    assert copy["b"] == (1,)
    with pytest.raises(TypeError):
        cast("Any", copy)["c"] = 1
