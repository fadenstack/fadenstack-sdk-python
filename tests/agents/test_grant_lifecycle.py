"""The rules that keep a server-held grant from running on unattended, ported from .NET's `GrantLifecycleTests`: the app's end
pauses, the next start resumes under 30 minutes and ends over, the lock pauses and ends after 30 minutes, Stop ends every grant,
the end is near once, and the end says why. The server is the fake gateway; time is a fake clock that moves the device's and the
server's together. TypeScript: `test/grantLifecycle.test.ts`. Every case runs on the whole agent over the fake server that holds
grants (`fixture()` of `grant_helpers.py`).

Adaptations: the `signal` arguments have no counterpart: Python cancels the task. `vi.waitFor` is `wait_for`, which polls the
event
loop. TypeScript's check that the resume showed no card (`rig.s.card.offers`) is the same here (`card.offers`).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from fadenstack.agents.grant_lifecycle import (
    GrantEnded,
    GrantEndingSoon,
    GrantLifecycle,
    GrantLifecycleOptions,
)
from fadenstack.agents.grants import GrantPlace
from fadenstack.client import AgentGrant, FadenstackApiError

from .grant_helpers import (
    OFFERED,
    Fixture,
    fixture,
    isolated_root,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)

MIN = timedelta(minutes=1)
REPORT = GrantPlace.document("C:" + chr(92) + "Docs" + chr(92) + "report.docx")
BYPASS_OFFER: dict[str, object] = {
    **OFFERED,
    "bypass": {**cast("dict[str, object]", OFFERED["bypass"]), "longest_minutes": 120},
}


async def wait_for(condition: Callable[[], bool], seconds: float = 2.0) -> None:
    """Polls the event loop until `condition` holds, or fails."""
    for _ in range(int(seconds / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("The condition did not hold in time.")


class LifeRig:
    def __init__(self, s: Fixture) -> None:
        self.s = s
        self.now = datetime(2026, 11, 12, 9, 0, 0, tzinfo=UTC)
        s.agent.clock = lambda: self.now
        s.grants.server_now = self.now
        self.ended: list[GrantEnded] = []
        self.soon: list[GrantEndingSoon] = []
        self.life = self.make()

    @staticmethod
    async def start() -> LifeRig:
        async def resolver(place: GrantPlace) -> GrantPlace | None:
            return place

        s = await fixture(approvals=BYPASS_OFFER, configure=lambda b: b.use_grant_place_resolver(resolver))
        await s.agent.start()
        return LifeRig(s)

    def make(self, options: GrantLifecycleOptions | None = None) -> GrantLifecycle:
        """A lifecycle that ticks only when told, as the app's next run would build one."""
        base = options if options is not None else GrantLifecycleOptions()
        life = GrantLifecycle(
            self.s.agent.grants,
            GrantLifecycleOptions(manages=base.manages, paused_by_lock=base.paused_by_lock, tick_every=timedelta(0)),
        )
        life.on_ended(self.ended.append)
        life.on_ending_soon(self.soon.append)
        return life

    def restart(self) -> None:
        """The app ends and starts again: the old lifecycle goes, a new one is built."""
        self.life.dispose()
        self.ended = []
        self.soon = []
        self.life = self.make()

    def advance(self, by: timedelta) -> None:
        self.now += by
        self.s.grants.server_now = self.now

    async def work(self, minutes: int = 30, conversation: str = "c-1") -> AgentGrant:
        return await self.s.agent.grants.grant_work([REPORT], minutes * MIN, conversation)

    async def bypass(self, minutes: int = 60) -> AgentGrant:
        """A Bypass the server holds (the step-up is not under test here), read into the copy."""
        id = self.s.grants.hold("bypass", {"classes": ["read", "write", "destructive", "unknown"]}, minutes)
        await self.s.agent.grants.refresh()
        return next(g for g in self.s.agent.grants.live if g.id == id)

    def requests(self, method: str, suffix: str) -> int:
        return len([r for r in self.s.gateway.requests if r.method == method and r.path.endswith(suffix)])

    @property
    def revokes(self) -> int:
        return len([r for r in self.s.gateway.requests if r.method == "DELETE"])

    @property
    def remaining(self) -> timedelta:
        return self.s.agent.grants.remaining(self.s.agent.grants.live[0])


@pytest.fixture
async def rigs() -> AsyncIterator[list[LifeRig]]:
    made: list[LifeRig] = []
    yield made
    for rig in made:
        rig.life.dispose()


async def started(rigs: list[LifeRig]) -> LifeRig:
    rig = await LifeRig.start()
    rigs.append(rig)
    return rig


class TestTheAppsEndAndTheNextStart:
    async def test_pauses_a_running_bypass_at_the_apps_end_it_does_not_end_it(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        bypass = await rig.bypass(120)

        assert await rig.life.app_ending() == 1

        assert rig.s.grants.status(bypass.id) == "paused"
        assert rig.revokes == 0

    async def test_leaves_the_grant_running_at_the_server_when_the_apps_end_cannot_reach_it(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        bypass = await rig.bypass(120)
        rig.s.grants.pause_offline = True

        assert await rig.life.app_ending() == 0

        assert rig.s.grants.status(bypass.id) == "active"
        assert rig.revokes == 0

    async def test_resumes_a_bypass_paused_for_less_than_30_minutes_at_the_next_start_with_no_card(
        self, rigs: list[LifeRig]
    ) -> None:
        rig = await started(rigs)
        bypass = await rig.bypass(120)
        await rig.life.app_ending()
        rig.advance(10 * MIN)
        rig.restart()

        results = await rig.life.app_started()

        assert [(r.grant.id, r.outcome) for r in results] == [(bypass.id, "resumed")]
        assert rig.s.grants.status(bypass.id) == "active"
        assert rig.revokes == 0
        assert rig.ended == []
        assert rig.remaining == 110 * MIN
        assert len(rig.s.card.offers) == 0

    async def test_ends_a_bypass_paused_for_30_minutes_or_more_at_the_next_start_and_says_so(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        bypass = await rig.bypass(120)
        await rig.life.app_ending()
        rig.advance(GrantLifecycle.PAUSED_LIMIT)
        rig.restart()

        results = await rig.life.app_started()

        assert [r.outcome for r in results] == ["ended_away"]
        assert rig.s.grants.status(bypass.id) == "revoked"
        assert rig.requests("POST", "/resume") == 0
        assert [(e.reason, e.grant.id) for e in rig.ended] == [("away", bypass.id)]

    async def test_ends_a_work_grant_paused_by_the_apps_end_at_the_next_start_and_says_it_worked_until_then(
        self, rigs: list[LifeRig]
    ) -> None:
        rig = await started(rigs)
        grant = await rig.work(60)
        rig.advance(5 * MIN)
        await rig.life.app_ending()
        rig.advance(GrantLifecycle.PAUSED_LIMIT)
        rig.restart()

        await rig.life.app_started()

        assert rig.requests("POST", "/resume") == 0
        assert [(e.reason, e.ran) for e in rig.ended] == [("away", 5 * MIN)]  # it worked until the app ended
        assert rig.s.grants.status(grant.id) == "revoked"

    async def test_pauses_a_running_work_grant_at_the_apps_end_and_the_next_start_resumes_it(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        grant = await rig.work(60)
        await rig.life.app_ending()
        assert rig.s.grants.status(grant.id) == "paused"
        rig.advance(10 * MIN)
        rig.restart()

        await rig.life.app_started()

        assert rig.s.grants.status(grant.id) == "active"
        assert rig.remaining == 50 * MIN

    @pytest.mark.parametrize(("by", "expected"), [("admin", "admin"), ("kill_switch", "kill_switch"), ("limit", "limit")])
    async def test_says_why_from_the_servers_word_when_it_refuses_the_resume(
        self, rigs: list[LifeRig], by: str, expected: str
    ) -> None:
        rig = await started(rigs)
        await rig.bypass(120)
        await rig.life.app_ending()
        rig.restart()
        # The server ends it as it refuses, and names who.
        rig.s.grants.refuse_resume = 403
        rig.s.grants.resume_ends_by = by

        results = await rig.life.app_started()

        assert [r.outcome for r in results] == ["refused"]
        await wait_for(lambda: len(rig.ended) == 1)
        assert rig.ended[0].reason == expected
        assert rig.s.agent.grants.live == []

    async def test_says_the_server_ended_it_when_the_server_cannot_say_why(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        bypass = await rig.bypass(120)
        await rig.life.app_ending()
        rig.restart()
        rig.s.grants.can_say_why = False
        rig.s.grants.refuse_resume = 403

        await rig.life.app_started()

        await wait_for(lambda: len(rig.ended) == 1)
        assert rig.ended[0].reason == "elsewhere"
        assert bypass.id

    async def test_keeps_a_grant_paused_when_the_server_cannot_check_and_tries_it_at_every_tick(
        self, rigs: list[LifeRig]
    ) -> None:
        rig = await started(rigs)
        bypass = await rig.bypass(120)
        await rig.life.app_ending()
        rig.restart()
        rig.s.grants.refuse_resume = 503

        results = await rig.life.app_started()

        assert [r.outcome for r in results] == ["unavailable"]
        assert rig.life.waiting == 1
        assert rig.s.grants.status(bypass.id) == "paused"
        await rig.life.tick()
        await rig.life.tick()
        assert rig.requests("POST", "/resume") == 3  # the start and two ticks

        rig.s.grants.refuse_resume = None  # the server can check now
        await rig.life.tick()

        assert rig.s.grants.status(bypass.id) == "active"
        assert rig.life.waiting == 0
        await rig.life.tick()
        assert rig.requests("POST", "/resume") == 4  # no more tries once it runs

    async def test_leaves_a_grant_found_running_at_the_start_running(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        bypass = await rig.bypass(120)
        rig.restart()

        results = await rig.life.app_started()

        assert results == []
        assert rig.s.grants.status(bypass.id) == "active"
        assert [rig.revokes, rig.requests("POST", "/pause"), rig.requests("POST", "/resume")] == [0, 0, 0]

    async def test_started_with_the_screen_locked_resumes_a_paused_grant_with_the_unlock(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        grant = await rig.work(60)
        await rig.life.app_ending()
        rig.restart()
        await rig.life.set_screen_lock("locked")

        results = await rig.life.app_started()

        assert [r.outcome for r in results] == ["waits_for_unlock"]
        assert rig.requests("POST", "/resume") == 0
        await rig.life.set_screen_lock("unlocked")
        assert rig.s.grants.status(grant.id) == "active"


def not_found_for(first_id: str, real: Callable[[str], Any]) -> Callable[[str], Any]:
    """A `revoke` that says the server has no such grant for `first_id`, and revokes the others."""

    async def revoke(id: str) -> AgentGrant:
        if id == first_id:
            raise FadenstackApiError(404, "You have no such grant.")
        return await real(id)  # pyright: ignore[reportUnknownVariableType, reportReturnType]

    return revoke


class TestStop:
    async def test_ends_every_grant_of_the_device_a_paused_one_too_and_says_stopped_without_asking_the_server(
        self, rigs: list[LifeRig]
    ) -> None:
        rig = await started(rigs)
        first = await rig.work(30, "c-1")
        second = await rig.work(30, "c-2")
        bypass = await rig.bypass(60)
        await rig.s.agent.grants.pause(second.id)
        rig.advance(5 * MIN)

        result = await rig.life.stop()

        assert (result.grants, result.ended, result.complete) == (3, 3, True)
        for id in (first.id, second.id, bypass.id):
            assert rig.s.grants.status(id) == "revoked"
        assert rig.s.agent.grants.live == []
        assert [e.reason for e in rig.ended] == ["stopped", "stopped", "stopped"]
        assert next(e for e in rig.ended if e.grant.id == first.id).ran == 5 * MIN
        assert [r for r in rig.s.gateway.requests if r.method == "GET" and "/grants/g-" in r.path] == []

    async def test_still_ends_the_rest_when_one_grant_already_ended_at_the_server(
        self, rigs: list[LifeRig], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rig = await started(rigs)
        first = await rig.work(30, "c-1")
        second = await rig.work(30, "c-2")
        rig.s.gateway.requests.clear()
        monkeypatch.setattr(rig.s.agent.grants, "revoke", not_found_for(first.id, rig.s.agent.grants.revoke))

        result = await rig.life.stop()

        assert result.complete is True
        assert rig.s.grants.status(second.id) == "revoked"

    async def test_drops_a_grant_the_server_already_ended_from_the_running_list_at_once(
        self, rigs: list[LifeRig], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rig = await started(rigs)
        first = await rig.work(30, "c-1")
        second = await rig.work(30, "c-2")
        rig.s.grants.end(first.id, "person")
        monkeypatch.setattr(rig.s.agent.grants, "revoke", not_found_for(first.id, rig.s.agent.grants.revoke))

        await rig.life.stop()

        # The device's copy reads the server's list again: no marker shows it until the next look (.NET 46062f5).
        assert first.id not in [g.id for g in rig.life.running]
        assert second.id not in [g.id for g in rig.life.running]

    async def test_says_so_when_the_server_cannot_take_the_stop_and_ends_nothing_said(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        grant = await rig.work(30)
        rig.s.grants.revoke_offline = True

        result = await rig.life.stop()

        assert (result.grants, result.ended, result.complete) == (1, 0, False)
        assert rig.s.grants.status(grant.id) == "active"
        assert rig.ended == []
        assert len(rig.life.running) == 1


class TestNearTheEndAndTheEnd:
    async def test_says_two_minutes_before_the_end_once_and_again_only_after_more_time_was_added(
        self, rigs: list[LifeRig]
    ) -> None:
        rig = await started(rigs)
        grant = await rig.work(30)
        rig.advance(27 * MIN)
        await rig.life.tick()
        assert rig.soon == []

        rig.advance(MIN)  # two minutes left
        await rig.life.tick()
        assert [(s.grant.id, s.left) for s in rig.soon] == [(grant.id, 2 * MIN)]

        rig.advance(timedelta(seconds=30))
        await rig.life.tick()
        await rig.life.tick()
        assert len(rig.soon) == 1  # once per end time

        longer = await rig.life.keep_going(grant.id)
        assert rig.s.agent.grants.remaining(longer) == timedelta(minutes=31, seconds=30)
        await rig.life.tick()
        assert len(rig.soon) == 1
        rig.advance(30 * MIN)
        await rig.life.tick()
        assert len(rig.soon) == 2  # the new end time asks once more

    async def test_never_offers_bypass_more_time(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        bypass = await rig.bypass(30)
        rig.advance(29 * MIN)

        await rig.life.tick()

        assert rig.soon == []
        with pytest.raises(RuntimeError, match="not extended"):
            await rig.life.keep_going(bypass.id)

    async def test_ends_at_its_time_with_one_event_and_no_revoke(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        grant = await rig.work(15)

        rig.advance(15 * MIN)
        await rig.life.tick()
        await rig.life.tick()

        assert [(e.grant.id, e.reason, e.ran) for e in rig.ended] == [(grant.id, "time", 15 * MIN)]
        assert rig.revokes == 0

    @pytest.mark.parametrize(
        ("by", "expected"), [("person", "stopped"), ("admin", "admin"), ("kill_switch", "kill_switch"), ("limit", "limit")]
    )
    async def test_says_why_a_grant_the_server_ended_ended_by_its_word_at_the_next_read_of_its_list(
        self, rigs: list[LifeRig], by: str, expected: str
    ) -> None:
        rig = await started(rigs)
        grant = await rig.work(30)
        rig.s.grants.end(grant.id, by)
        await rig.life.tick()
        assert rig.ended == []  # the copy has not read the list yet

        rig.advance(GrantLifecycle.REFRESH_EVERY)
        await rig.life.tick()

        await wait_for(lambda: len(rig.ended) == 1)
        assert rig.ended[0].reason == expected
        assert rig.life.running == []

    async def test_says_the_server_ended_it_when_the_server_cannot_say_why(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        grant = await rig.work(30)
        rig.s.grants.end(grant.id, "admin")
        rig.s.grants.can_say_why = False  # offline, an older server

        rig.advance(GrantLifecycle.REFRESH_EVERY)
        await rig.life.tick()

        await wait_for(lambda: len(rig.ended) == 1)
        assert rig.ended[0].reason == "elsewhere"


class TestTheLock:
    async def test_pauses_a_work_grant_when_the_screen_locks_and_resumes_it_with_the_unlock(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        grant = await rig.work(30)

        await rig.life.set_screen_lock("locked")
        assert rig.s.grants.status(grant.id) == "paused"
        assert rig.life.is_locked is True

        rig.advance(10 * MIN)  # its clock runs on while paused
        await rig.life.set_screen_lock("unlocked")

        assert rig.s.grants.status(grant.id) == "active"
        assert rig.life.is_locked is False
        assert rig.remaining == 20 * MIN

    async def test_ends_a_work_grant_locked_for_30_minutes_and_unlocking_does_not_resume_it(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        grant = await rig.work(60)
        await rig.life.set_screen_lock("locked")

        rig.advance(GrantLifecycle.LOCKED_FOR - timedelta(seconds=1))
        await rig.life.tick()
        assert rig.ended == []

        rig.advance(timedelta(seconds=1))
        await rig.life.tick()

        assert rig.s.grants.status(grant.id) == "revoked"
        assert [(e.reason, e.ran) for e in rig.ended] == [("locked", 30 * MIN)]
        assert rig.life.is_locked is True  # the host holds the summary until the person is back
        await rig.life.set_screen_lock("unlocked")
        assert rig.requests("POST", "/resume") == 0

    async def test_ends_at_the_unlock_what_the_lock_ended_but_could_not_tell_the_server(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        grant = await rig.work(60)
        await rig.life.set_screen_lock("locked")
        rig.s.grants.revoke_offline = True
        rig.advance(GrantLifecycle.LOCKED_FOR)
        await rig.life.tick()
        assert rig.s.grants.status(grant.id) == "paused"
        assert rig.ended == []

        rig.s.grants.revoke_offline = False
        await rig.life.set_screen_lock("unlocked")

        assert rig.s.grants.status(grant.id) == "revoked"
        assert [e.reason for e in rig.ended] == ["locked"]

    async def test_keeps_the_grant_paused_when_the_lock_can_no_longer_be_read_until_the_screen_reads_unlocked(
        self, rigs: list[LifeRig]
    ) -> None:
        rig = await started(rigs)
        grant = await rig.work(60)
        await rig.life.set_screen_lock("locked")

        await rig.life.set_screen_lock("unknown")  # the bus went while the person is away

        assert rig.life.is_locked is True
        assert rig.s.grants.status(grant.id) == "paused"
        assert rig.requests("POST", "/resume") == 0
        await rig.life.set_screen_lock("unlocked")
        assert rig.s.grants.status(grant.id) == "active"

    async def test_never_pauses_and_never_ends_on_a_lock_state_it_cannot_read(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        grant = await rig.work(60)

        await rig.life.set_screen_lock("unknown")
        rig.advance(GrantLifecycle.LOCKED_FOR)
        await rig.life.tick()

        assert rig.requests("POST", "/pause") == 0
        assert rig.s.grants.status(grant.id) == "active"
        assert rig.ended == []

    async def test_pauses_and_ends_a_stretch_of_work_at_the_lock_but_leaves_bypass_to_the_apps_end(
        self, rigs: list[LifeRig]
    ) -> None:
        rig = await started(rigs)
        work = await rig.work(120)
        bypass = await rig.bypass(120)

        await rig.life.set_screen_lock("locked")
        assert [rig.s.grants.status(work.id), rig.s.grants.status(bypass.id)] == ["paused", "active"]

        rig.advance(GrantLifecycle.LOCKED_FOR)
        await rig.life.tick()

        assert [rig.s.grants.status(work.id), rig.s.grants.status(bypass.id)] == ["revoked", "active"]
        assert [e.reason for e in rig.ended] == ["locked"]

    async def test_looks_after_what_the_host_adds_to_the_options_too(self, rigs: list[LifeRig]) -> None:
        rig = await started(rigs)
        id = rig.s.grants.hold("time", {"tools": ["add_comment"]}, 30)
        await rig.s.agent.grants.refresh()
        life = rig.make(GrantLifecycleOptions(manages=lambda g: g.kind == "time", paused_by_lock=lambda g: g.kind == "time"))

        await life.set_screen_lock("locked")

        assert rig.s.grants.status(id) == "paused"
        assert [g.id for g in life.running] == [id]
        life.dispose()
