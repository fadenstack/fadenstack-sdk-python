"""Added for the port: the event reporter, directly. TypeScript tests it through a whole agent (`test/backend.test.ts`, which
needs `setup()` from `test/helpers.ts`, not ported yet): reports go after a turn in batches the server takes, one after
another, and a report that fails is dropped, never the turn."""

import asyncio
from collections.abc import Sequence
from datetime import timedelta

import pytest

from fadenstack.agents import reporter
from fadenstack.agents.reporter import REPORT_TIMEOUT, EventReporter
from fadenstack.client import MAX_EVENTS_PER_REPORT, AgentClientEvent, AppManifest
from fadenstack.client.models import SessionStatsEvent
from fadenstack.client.resources.agent import ManifestReportResult


class Sink:
    def __init__(self, accepts: bool = True) -> None:
        self._accepts = accepts
        self.batches: list[list[AgentClientEvent]] = []
        self.fail_with: Exception | None = None
        self.hang = False
        self.running = 0
        self.most_at_once = 0

    @property
    def accepts_events(self) -> bool:
        return self._accepts

    async def report(self, events: Sequence[AgentClientEvent]) -> None:
        self.running += 1
        self.most_at_once = max(self.most_at_once, self.running)
        try:
            await asyncio.sleep(0)
            if self.hang:
                await asyncio.sleep(60)
            if self.fail_with is not None:
                raise self.fail_with
            self.batches.append(list(events))
        finally:
            self.running -= 1

    async def report_manifest(self, manifest: AppManifest) -> ManifestReportResult:
        raise NotImplementedError


def event(n: int) -> AgentClientEvent:
    return SessionStatsEvent(turns=n)


def test_the_timeout_of_a_report_is_thirty_seconds() -> None:
    assert timedelta(seconds=30) == REPORT_TIMEOUT


async def test_flush_sends_what_was_added_in_order_and_then_nothing() -> None:
    sink = Sink()
    r = EventReporter(sink, True)
    r.add(event(1))
    r.add(event(2))
    await r.flush()
    await r.flush()
    assert sink.batches == [[event(1), event(2)]]
    assert r.last_error is None


@pytest.mark.parametrize(
    ("count", "sizes"),
    [
        (0, []),
        (1, [1]),
        (MAX_EVENTS_PER_REPORT - 1, [MAX_EVENTS_PER_REPORT - 1]),
        (MAX_EVENTS_PER_REPORT, [MAX_EVENTS_PER_REPORT]),
        (MAX_EVENTS_PER_REPORT + 1, [MAX_EVENTS_PER_REPORT, 1]),
        (2 * MAX_EVENTS_PER_REPORT + 5, [MAX_EVENTS_PER_REPORT, MAX_EVENTS_PER_REPORT, 5]),
    ],
)
async def test_flush_sends_batches_the_server_takes(count: int, sizes: list[int]) -> None:
    sink = Sink()
    r = EventReporter(sink, True)
    for n in range(count):
        r.add(event(n))
    await r.flush()
    assert [len(b) for b in sink.batches] == sizes
    assert [e for b in sink.batches for e in b] == [event(n) for n in range(count)]


@pytest.mark.parametrize(("enabled", "accepts"), [(False, True), (True, False), (False, False)])
async def test_nothing_is_kept_or_sent_when_reporting_is_off_or_the_sink_takes_no_events(enabled: bool, accepts: bool) -> None:
    sink = Sink(accepts)
    r = EventReporter(sink, enabled)
    r.add(event(1))
    await r.flush()
    await r.report_now([event(2)])
    assert sink.batches == []


async def test_report_now_sends_at_once_outside_the_batch() -> None:
    sink = Sink()
    r = EventReporter(sink, True)
    r.add(event(1))
    await r.report_now([event(9)])
    assert sink.batches == [[event(9)]]
    await r.flush()
    assert sink.batches == [[event(9)], [event(1)]]


async def test_a_report_that_fails_is_dropped_and_kept_for_diagnostics_and_the_next_one_goes() -> None:
    sink = Sink()
    sink.fail_with = RuntimeError("down")
    r = EventReporter(sink, True)
    r.add(event(1))
    await r.flush()
    assert isinstance(r.last_error, RuntimeError)
    assert sink.batches == []
    sink.fail_with = None
    r.add(event(2))
    await r.flush()
    assert sink.batches == [[event(2)]]
    await r.report_now([event(3)])
    assert sink.batches[-1] == [event(3)]


async def test_a_report_now_that_fails_does_not_raise() -> None:
    sink = Sink()
    sink.fail_with = ValueError("no")
    r = EventReporter(sink, True)
    await r.report_now([event(1)])
    assert isinstance(r.last_error, ValueError)


async def test_flushes_run_one_after_another() -> None:
    sink = Sink()
    r = EventReporter(sink, True)
    for n in range(MAX_EVENTS_PER_REPORT * 2):
        r.add(event(n))
    await asyncio.gather(r.flush(), r.flush())
    assert sink.most_at_once == 1
    assert len(sink.batches) == 2


async def test_a_report_that_takes_too_long_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reporter, "REPORT_TIMEOUT", timedelta(milliseconds=20))
    sink = Sink()
    sink.hang = True
    r = EventReporter(sink, True)
    r.add(event(1))
    await r.flush()
    assert isinstance(r.last_error, TimeoutError)


async def test_a_cancelled_flush_is_not_swallowed() -> None:
    sink = Sink()
    sink.hang = True
    r = EventReporter(sink, True)
    r.add(event(1))
    task = asyncio.create_task(r.flush())
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert r.last_error is None
