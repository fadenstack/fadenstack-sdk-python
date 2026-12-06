"""Time-limited content logging (8.1, OWASP ASVS 5.0 V16), through a whole agent: off by default even where the app offered it,
the person's start switches it on for a set time, it ends at its time, and the hooks follow the state at each call. The same
cases as .NET's `ContentLoggingTests`. TypeScript: `test/contentLogging.test.ts`. The switch on its own is tested in
`test_content_logging_unit.py`.

Adaptations: the clock is an aware `datetime` and the durations are `timedelta`s; a duration out of range is a `ValueError`
(TypeScript: `RangeError`), as PORTING.md section 5 says; the timers fire by hand, as in TypeScript. TypeScript's
`Number.NaN` duration has no `timedelta`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.content_logging import ContentLoggingError, ContentLoggingRefusal
from fadenstack.agents.hooks import AgentHooks, ModelCallHookContext, ModelCallHookResult
from fadenstack.agents.machine_policy import MachinePolicy
from fadenstack.client import LogEvent, LogLevel, ToolMode
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent
from fadenstack.testing.fake_gateway import FakeModelRequest, FakeReply

from .agent_level_support import approve
from .helpers import setup

T1, T2, T3 = "MARBLE-TURN-ONE-81", "MARBLE-TURN-TWO-82", "MARBLE-TURN-THREE-83"
HOUR = timedelta(hours=1)
MINUTE = timedelta(minutes=1)


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


@dataclass(slots=True)
class Timer:
    delay: timedelta
    run: Callable[[], None]
    stopped: bool = False


class Rig:
    """A clock the test moves, and the timers it fires by hand."""

    def __init__(self) -> None:
        self.now = datetime(2026, 11, 16, 12, 0, 0, tzinfo=UTC)
        self.timers: list[Timer] = []

    def clock(self) -> datetime:
        return self.now

    def schedule(self, delay: timedelta, run: Callable[[], None]) -> Callable[[], None]:
        timer = Timer(delay, run)
        self.timers.append(timer)

        def stop() -> None:
            timer.stopped = True

        return stop

    def use(self, builder: AgentBuilder) -> AgentBuilder:
        return builder.use_content_logging_timers(self.clock, self.schedule)


class Capture:
    def __init__(self) -> None:
        self.events: list[LogEvent] = []

    def log(self, event: LogEvent) -> None:
        self.events.append(event)

    def of_id(self, event_id: int) -> list[LogEvent]:
        return [e for e in self.events if e.event_id == event_id]

    @property
    def text(self) -> str:
        return " ".join(f"{e.message} {dict(e.fields)}" for e in self.events)


def offered(rig: Rig, *more: Callable[[AgentBuilder], AgentBuilder]) -> Callable[[AgentBuilder], AgentBuilder]:
    def configure(builder: AgentBuilder) -> AgentBuilder:
        built = rig.use(builder.use_hook_content())
        for step in more:
            built = step(built)
        return built

    return configure


def answer(_request: FakeModelRequest) -> FakeReply:
    return FakeReply(text="answer")


OPEN: dict[str, Any] = {"agents": [FakeAgent(slug="docs", contract=[])], "model": answer}


async def test_is_off_until_the_person_starts_it_even_where_the_app_offered_it_at_build_time() -> None:
    s = await setup({}, approve, offered(Rig()))
    assert s.agent.content_logging.offered is True
    assert s.agent.content_logging.can_start is True
    assert s.agent.content_logging.is_on is False
    assert s.agent.content_logging.until is None


async def test_starts_and_stops_says_so_and_ends_its_timer() -> None:
    rig = Rig()
    s = await setup({}, approve, offered(rig))
    changes: list[int] = []
    s.agent.content_logging.on_changed(lambda: changes.append(1))

    s.agent.start_content_logging(4 * HOUR)
    assert s.agent.content_logging.is_on is True
    assert s.agent.content_logging.until == rig.now + 4 * HOUR
    assert len(changes) == 1
    assert len(rig.timers) == 1
    assert rig.timers[0].delay == 4 * HOUR

    s.agent.stop_content_logging()
    assert s.agent.content_logging.is_on is False
    assert s.agent.content_logging.until is None
    assert len(changes) == 2
    assert rig.timers[0].stopped is True

    s.agent.stop_content_logging()  # off already: nothing happens
    assert len(changes) == 2


async def test_ends_at_until_by_the_clock_even_when_the_timer_never_fired() -> None:
    rig = Rig()
    s = await setup({}, approve, offered(rig))
    changes: list[int] = []
    s.agent.content_logging.on_changed(lambda: changes.append(1))
    s.agent.start_content_logging(15 * MINUTE)

    rig.now += 14 * MINUTE
    assert s.agent.content_logging.is_on is True
    rig.now += MINUTE  # the machine slept: no timer fired, the clock says it is over
    assert s.agent.content_logging.is_on is False
    assert s.agent.content_logging.until is None
    assert len(changes) == 2


async def test_is_ended_by_the_timer_which_says_so_a_timer_that_fires_early_waits_again() -> None:
    rig = Rig()
    s = await setup({}, approve, offered(rig))
    changes: list[int] = []
    s.agent.content_logging.on_changed(lambda: changes.append(1))
    s.agent.start_content_logging(HOUR)

    rig.now += 59 * MINUTE
    rig.timers[0].run()
    assert len(rig.timers) == 2
    assert rig.timers[1].delay == MINUTE
    assert s.agent.content_logging.is_on is True

    rig.now += MINUTE
    rig.timers[1].run()
    assert len(changes) == 2
    assert s.agent.content_logging.is_on is False


async def test_is_not_kept_across_restarts_a_new_agent_starts_off() -> None:
    rig = Rig()
    first = await setup({}, approve, offered(rig))
    first.agent.start_content_logging(24 * HOUR)
    second = await setup({}, approve, offered(rig))
    assert second.agent.content_logging.is_on is False


async def test_is_refused_when_the_app_did_not_offer_it() -> None:
    s = await setup()
    with pytest.raises(ContentLoggingError):
        s.agent.start_content_logging(HOUR)
    with pytest.raises(ContentLoggingError) as refused:
        s.agent.start_content_logging(HOUR)
    assert refused.value.reason == ContentLoggingRefusal.NOT_OFFERED
    assert s.agent.content_logging.offered is False
    assert s.agent.content_logging.can_start is False
    assert s.agent.content_logging.is_on is False


@pytest.mark.parametrize("policy", ['{"contentLogging":"forbidden"}', '{"contentLogging":"nonsense"}'])
async def test_is_refused_when_the_machine_policy_forbids_it(policy: str) -> None:
    s = await setup({}, approve, lambda b: b.use_hook_content().use_machine_policy(MachinePolicy.from_json(policy)))
    reason: ContentLoggingRefusal | None = None
    try:
        s.agent.start_content_logging(HOUR)
    except ContentLoggingError as error:
        reason = error.reason
    assert reason == ContentLoggingRefusal.FORBIDDEN_BY_POLICY
    assert s.agent.content_logging.offered is True
    assert s.agent.content_logging.can_start is False
    assert s.agent.content_logging.is_on is False


async def test_is_refused_when_the_policy_could_not_be_read() -> None:
    s = await setup({}, approve, lambda b: b.use_hook_content().use_machine_policy(MachinePolicy.UNREADABLE))
    with pytest.raises(ContentLoggingError):
        s.agent.start_content_logging(HOUR)


@pytest.mark.parametrize(
    "duration",
    [14 * MINUTE, 24 * HOUR + timedelta(milliseconds=1), timedelta(), timedelta(milliseconds=-1)],
    ids=str,
)
async def test_takes_fifteen_minutes_to_twenty_four_hours_and_refuses_the_rest(duration: timedelta) -> None:
    s = await setup({}, approve, offered(Rig()))
    with pytest.raises(ValueError, match=r"15 minutes|24 hours|between"):
        s.agent.start_content_logging(duration)
    assert s.agent.content_logging.is_on is False
    s.agent.start_content_logging(15 * MINUTE)
    s.agent.start_content_logging(24 * HOUR)


async def test_lets_hooks_see_message_text_only_while_it_is_on() -> None:
    rig = Rig()
    saw_messages: list[bool] = []
    saw_text: list[bool] = []

    class Hooks(AgentHooks):
        def before_model_call(self, context: ModelCallHookContext) -> None:
            saw_messages.append(context.messages is not None)

        def after_model_call(self, result: ModelCallHookResult) -> None:
            saw_text.append(result.text is not None)

    def add_hooks(builder: AgentBuilder) -> AgentBuilder:
        return builder.add_hooks(Hooks())

    s = await setup(OPEN, approve, offered(rig, add_hooks))
    session = await s.agent.start_session(ToolMode.AUTO)

    await session.send(T1)
    s.agent.start_content_logging(HOUR)
    await session.send(T2)
    rig.now += HOUR  # its time is up
    await session.send(T3)

    assert saw_messages == [False, True, False]
    assert saw_text == [False, True, False]


async def test_logs_each_start_and_stop_with_its_end_time_and_no_content() -> None:
    rig = Rig()
    log = Capture()
    s = await setup(OPEN, approve, offered(rig, lambda b: b.use_logging(log)))
    session = await s.agent.start_session(ToolMode.AUTO)

    s.agent.start_content_logging(HOUR)
    await session.send(T2)
    s.agent.stop_content_logging()

    started = log.of_id(2083)
    stopped = log.of_id(2084)
    assert [e.message for e in started] == [
        "Agent docs: content logging was switched on for 60 minutes, until 2026-11-16T13:00:00.000Z"
    ]
    assert [e.message for e in stopped] == [
        "Agent docs: content logging is off (stopped); it was set to end at 2026-11-16T13:00:00.000Z"
    ]
    assert started[0].level == LogLevel.INFORMATION
    assert started[0].category == "Fadenstack.Agents"
    assert "MARBLE" not in log.text
