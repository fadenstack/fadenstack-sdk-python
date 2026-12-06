"""Added for the port: the content-logging switch, directly. TypeScript tests it through a whole agent
(`test/contentLogging.test.ts`, which needs `setup()` from `test/helpers.ts`, not ported yet; the cases that read the hooks'
`messages` and `text` belong to the agent and stay there). The expected values are those assertions': off until started, the
timer's duration, ended by the clock when the timer never fired, a timer that fires early waits again, the log lines, the
refusals, and 15 minutes to 24 hours with its edges.

Adaptations: the clock is an aware `datetime`, the durations are `timedelta`s, a duration out of range is a `ValueError`
(TypeScript: `RangeError`), and a duration that is not a `timedelta` is a `TypeError`.
"""

import threading
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from fadenstack.agents.content_logging import (
    CONTENT_LOGGING_DEFAULT,
    CONTENT_LOGGING_MAX,
    CONTENT_LOGGING_MIN,
    ContentLogging,
    ContentLoggingError,
    ContentLoggingInit,
    ContentLoggingRefusal,
)
from fadenstack.client import FadenstackError, LogEvent

HOUR = timedelta(hours=1)
MINUTE = timedelta(minutes=1)
START = datetime(2026, 11, 16, 12, 0, 0, tzinfo=UTC)


class Capture:
    def __init__(self) -> None:
        self.events: list[LogEvent] = []

    def log(self, event: LogEvent) -> None:
        self.events.append(event)

    def of_id(self, event_id: int) -> list[LogEvent]:
        return [e for e in self.events if e.event_id == event_id]


class Rig:
    """A clock the test moves, and the timers it fires by hand."""

    def __init__(self) -> None:
        self.now = START
        self.timers: list[dict[str, Any]] = []

    def clock(self) -> datetime:
        return self.now

    def schedule(self, delay: timedelta, run: Any) -> Any:
        timer: dict[str, Any] = {"delay": delay, "run": run, "stopped": False}
        self.timers.append(timer)

        def stop() -> None:
            timer["stopped"] = True

        return stop

    def make(
        self, offered: bool = True, allowed: bool = True, logger: Capture | None = None, agent: str = "docs"
    ) -> ContentLogging:
        return ContentLogging(
            ContentLoggingInit(
                agent=agent, offered=offered, allowed_by_policy=allowed, logger=logger, now=self.clock, schedule=self.schedule
            )
        )


def test_the_limits_are_15_minutes_24_hours_and_one_hour_to_offer() -> None:
    assert timedelta(minutes=15) == CONTENT_LOGGING_MIN
    assert timedelta(hours=24) == CONTENT_LOGGING_MAX
    assert timedelta(hours=1) == CONTENT_LOGGING_DEFAULT


def test_it_is_off_until_the_person_starts_it_even_where_the_app_offered_it() -> None:
    switch = Rig().make()
    assert switch.offered is True
    assert switch.allowed_by_policy is True
    assert switch.can_start is True
    assert switch.is_on is False
    assert switch.until is None


def test_it_starts_and_stops_says_so_and_ends_its_timer() -> None:
    rig = Rig()
    switch = rig.make()
    changes: list[int] = []
    switch.on_changed(lambda: changes.append(1))

    switch.start(4 * HOUR)
    assert switch.is_on is True
    assert switch.until == START + 4 * HOUR
    assert len(changes) == 1
    assert len(rig.timers) == 1
    assert rig.timers[0]["delay"] == 4 * HOUR

    switch.stop()
    assert switch.is_on is False
    assert switch.until is None
    assert len(changes) == 2
    assert rig.timers[0]["stopped"] is True

    switch.stop()  # off already: nothing happens
    assert len(changes) == 2


def test_it_ends_at_until_by_the_clock_even_when_the_timer_never_fired() -> None:
    rig = Rig()
    switch = rig.make()
    changes: list[int] = []
    switch.on_changed(lambda: changes.append(1))
    switch.start(15 * MINUTE)

    rig.now += 14 * MINUTE
    assert switch.is_on is True
    rig.now += MINUTE  # the machine slept: no timer fired, the clock says it is over
    assert switch.is_on is False
    assert switch.until is None
    assert len(changes) == 2


def test_it_is_ended_by_the_timer_which_says_so_and_a_timer_that_fires_early_waits_again() -> None:
    rig = Rig()
    log = Capture()
    switch = rig.make(logger=log)
    changes: list[int] = []
    switch.on_changed(lambda: changes.append(1))
    switch.start(HOUR)

    rig.now += 59 * MINUTE
    rig.timers[0]["run"]()
    assert len(rig.timers) == 2
    assert rig.timers[1]["delay"] == MINUTE
    assert rig.timers[0]["stopped"] is True
    assert switch.is_on is True

    rig.now += MINUTE
    rig.timers[1]["run"]()
    assert len(changes) == 2
    assert switch.is_on is False
    assert [e.fields["How"] for e in log.of_id(2084)] == ["expired"]


def test_a_timer_that_fires_after_stop_or_dispose_does_nothing() -> None:
    rig = Rig()
    switch = rig.make()
    switch.start(HOUR)
    switch.stop()
    rig.timers[0]["run"]()
    assert len(rig.timers) == 1
    switch.start(HOUR)
    switch.dispose()
    assert rig.timers[1]["stopped"] is True
    rig.timers[1]["run"]()
    assert switch.is_on is False


def test_a_new_switch_starts_off_it_is_not_kept_across_restarts() -> None:
    rig = Rig()
    rig.make().start(24 * HOUR)
    assert rig.make().is_on is False


def test_it_is_refused_when_the_app_did_not_offer_it() -> None:
    switch = Rig().make(offered=False)
    with pytest.raises(ContentLoggingError) as caught:
        switch.start(HOUR)
    assert caught.value.reason == ContentLoggingRefusal.NOT_OFFERED
    assert str(caught.value) == "This app does not offer content logging."
    assert switch.offered is False
    assert switch.can_start is False
    assert switch.is_on is False


def test_it_is_refused_when_the_machine_policy_forbids_it() -> None:
    switch = Rig().make(allowed=False)
    with pytest.raises(ContentLoggingError) as caught:
        switch.start(HOUR)
    assert caught.value.reason == ContentLoggingRefusal.FORBIDDEN_BY_POLICY
    assert caught.value.message == "The policy of this computer does not allow content logging."
    assert switch.offered is True
    assert switch.can_start is False
    assert switch.is_on is False


def test_not_offered_is_told_before_forbidden() -> None:
    with pytest.raises(ContentLoggingError) as caught:
        Rig().make(offered=False, allowed=False).start(HOUR)
    assert caught.value.reason == "notOffered"


def test_the_refusal_is_a_fadenstack_error_with_the_wire_values() -> None:
    assert issubclass(ContentLoggingError, FadenstackError)
    assert [r.value for r in ContentLoggingRefusal] == ["notOffered", "forbiddenByPolicy"]


@pytest.mark.parametrize(
    ("duration", "accepted"),
    [
        (timedelta(0), False),
        (timedelta(minutes=14), False),
        (timedelta(minutes=14, seconds=59, microseconds=999999), False),
        (timedelta(minutes=15), True),
        (timedelta(minutes=15, microseconds=1), True),
        (timedelta(hours=23, minutes=59), True),
        (timedelta(hours=24), True),
        (timedelta(hours=24, microseconds=1), False),
        (timedelta(days=2), False),
        (-HOUR, False),
    ],
)
def test_it_takes_fifteen_minutes_to_twenty_four_hours(duration: timedelta, accepted: bool) -> None:
    rig = Rig()
    switch = rig.make()
    if accepted:
        switch.start(duration)
        assert switch.is_on is True
        assert switch.until == START + duration
    else:
        with pytest.raises(ValueError, match="15 minutes to 24 hours"):
            switch.start(duration)
        assert switch.is_on is False
        assert rig.timers == []


@pytest.mark.parametrize("duration", [3600, 3600.0, None, "1h"])
def test_a_duration_that_is_no_timedelta_is_a_type_error(duration: object) -> None:
    with pytest.raises(TypeError):
        Rig().make().start(cast("Any", duration))


def test_starting_again_replaces_the_timer_and_the_end() -> None:
    rig = Rig()
    switch = rig.make()
    switch.start(15 * MINUTE)
    switch.start(24 * HOUR)
    assert switch.until == START + 24 * HOUR
    assert [t["stopped"] for t in rig.timers] == [True, False]


def test_a_disposed_switch_is_off_and_cannot_be_started_again() -> None:
    switch = Rig().make()
    switch.start(HOUR)
    switch.dispose()
    assert switch.is_on is False
    with pytest.raises(RuntimeError, match="disposed"):
        switch.start(HOUR)


def test_it_logs_each_start_and_stop_with_its_end_time_and_no_content() -> None:
    rig = Rig()
    log = Capture()
    switch = rig.make(logger=log)
    switch.start(HOUR)
    switch.stop()
    assert [e.message for e in log.of_id(2083)] == [
        "Agent docs: content logging was switched on for 60 minutes, until 2026-11-16T13:00:00.000Z"
    ]
    assert [e.message for e in log.of_id(2084)] == [
        "Agent docs: content logging is off (stopped); it was set to end at 2026-11-16T13:00:00.000Z"
    ]
    started = log.of_id(2083)[0]
    assert (started.level.value, started.category) == ("information", "Fadenstack.Agents")


@pytest.mark.parametrize(
    ("duration", "minutes"),
    [
        (timedelta(minutes=15), 15),
        (timedelta(minutes=16, seconds=29), 16),
        (timedelta(minutes=16, seconds=30), 17),
        (24 * HOUR, 1440),
    ],
)
def test_the_minutes_in_the_log_are_rounded_as_javascript_rounds(duration: timedelta, minutes: int) -> None:
    log = Capture()
    Rig().make(logger=log).start(duration)
    assert log.of_id(2083)[0].fields["Minutes"] == minutes


def test_the_end_time_in_the_log_has_milliseconds_and_no_more() -> None:
    log = Capture()
    rig = Rig()
    rig.now = START.replace(microsecond=123456)
    rig.make(logger=log).start(HOUR)
    assert log.of_id(2083)[0].fields["Until"] == "2026-11-16T13:00:00.123Z"


def test_a_listener_can_stop_listening_and_one_that_throws_does_not_stop_the_others() -> None:
    switch = Rig().make()
    heard: list[str] = []

    def boom() -> None:
        raise RuntimeError("listener")

    stop = switch.on_changed(lambda: heard.append("a"))
    switch.on_changed(boom)
    switch.on_changed(lambda: heard.append("b"))
    switch.start(HOUR)
    assert heard == ["a", "b"]
    stop()
    stop()  # a second stop of the same listener changes nothing
    switch.stop()
    assert heard == ["a", "b", "b"]


def test_without_a_logger_nothing_is_written_and_nothing_fails() -> None:
    switch = Rig().make(logger=None)
    switch.start(HOUR)
    switch.stop()


def test_the_default_clock_and_timer_are_the_systems_and_the_timer_does_not_keep_the_process_alive() -> None:
    switch = ContentLogging(ContentLoggingInit(agent="a", offered=True, allowed_by_policy=True, logger=None))
    switch.start(CONTENT_LOGGING_MIN)
    try:
        assert switch.is_on is True
        until = switch.until
        assert until is not None
        assert until.tzinfo is not None
        assert abs((until - datetime.now(UTC) - CONTENT_LOGGING_MIN).total_seconds()) < 5
        timers = [t for t in threading.enumerate() if isinstance(t, threading.Timer)]
        assert timers
        assert all(t.daemon for t in timers)
    finally:
        switch.stop()
    assert not [t for t in threading.enumerate() if isinstance(t, threading.Timer) and t.is_alive() and not t.daemon]
