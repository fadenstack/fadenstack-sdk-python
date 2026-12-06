"""The rules that keep a server-held grant (a stretch of work, Bypass) from running on unattended, for every host to share. The
host feeds it what only it knows -- the app ends, the app starts again, the screen locks or unlocks -- and it pauses, resumes and
ends the grants of this device for the agent by the server's clock, and says when one is near its end and when one ended and why.
TypeScript: `@fadenstack/agents` `grantLifecycle.ts`. .NET: `Fadenstack.Agents/Approvals/GrantLifecycle.cs`.

Durations are `timedelta` (TypeScript: milliseconds) and points in time aware UTC `datetime` values. The `signal` parameters of
TypeScript have no counterpart: Python cancels the task.

PARITY: TypeScript ticks with `setInterval`. Here the lifecycle ticks with a task of the running event loop, so a lifecycle that
ticks by itself (`tick_every` not zero) is made inside a running loop; one made with `tick_every=timedelta(0)` needs none, and the
host calls `tick`. A grant the server ended is looked up in the background (a task), as TypeScript does with a promise; with no
running loop (a copy that changed in plain code) it is said to have ended `elsewhere`, since the server cannot be asked.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final, NamedTuple

from fadenstack.agents.grants import AgentGrants
from fadenstack.client import AgentGrant
from fadenstack.client.grants import GrantKind, GrantStatus

__all__ = [
    "GrantEndReason",
    "GrantEnded",
    "GrantEndingSoon",
    "GrantLifecycle",
    "GrantLifecycleOptions",
    "GrantResumeOutcome",
    "GrantResumeResult",
    "GrantStopResult",
    "ScreenLockState",
]


class ScreenLockState(StrEnum):
    """What the device says about its screen: locked, unlocked, or that it cannot tell. TypeScript: the string union
    `ScreenLockState` (same values)."""

    UNKNOWN = "unknown"
    UNLOCKED = "unlocked"
    LOCKED = "locked"


class GrantEndReason(StrEnum):
    """Why a grant ended, as `GrantLifecycle` says it: `time` (its time was up), `stopped` (Stop, here or by the person
    elsewhere), `elsewhere` (it left the server's list and the server cannot say why), `spent` (its calls were used up), `locked`
    (the screen stayed locked for `LOCKED_FOR`), `away` (paused for `PAUSED_LIMIT` while the app was closed), `admin`,
    `kill_switch`, `limit` (the server's word), `host` (the app ended it: a setting of its own was turned off). TypeScript: the
    string union `GrantEndReason` (same values)."""

    TIME = "time"
    STOPPED = "stopped"
    ELSEWHERE = "elsewhere"
    SPENT = "spent"
    LOCKED = "locked"
    AWAY = "away"
    ADMIN = "admin"
    KILL_SWITCH = "kill_switch"
    LIMIT = "limit"
    HOST = "host"


@dataclass(frozen=True, slots=True, kw_only=True)
class GrantEnded:
    """A grant of this device ended, and why."""

    grant: AgentGrant
    """The grant as the copy last held it."""
    reason: GrantEndReason
    ended_at: datetime
    """When it ended by the server's clock: its time for `time`, when it was paused for `away`. TypeScript: `endedAt`."""
    ran: timedelta
    """How long it ran, from when it was made to `ended_at`."""
    calls_used: int
    """How many calls ran under it. TypeScript: `callsUsed`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GrantEndingSoon:
    """A running grant is near its end: the app may offer another `KEEP_GOING_BY`."""

    grant: AgentGrant
    left: timedelta
    """The time left by the server's clock."""


class GrantResumeOutcome(StrEnum):
    """How one grant fared when the app started again: `resumed`, `ended_away` (paused too long: ended), `refused` (the server
    ended it as it refused the resume), `unavailable` (the server could not check: it stays paused and is tried at each tick),
    `offline` (the same, the server was out of reach), `waits_for_unlock` (the screen is locked), `gone` (the server had ended it
    already). TypeScript: the string union `GrantResumeOutcome` (same values)."""

    RESUMED = "resumed"
    ENDED_AWAY = "ended_away"
    REFUSED = "refused"
    UNAVAILABLE = "unavailable"
    OFFLINE = "offline"
    WAITS_FOR_UNLOCK = "waits_for_unlock"
    GONE = "gone"


class GrantResumeResult(NamedTuple):
    """A grant and how it fared at the next start. TypeScript: the object `{ grant, outcome }`."""

    grant: AgentGrant
    outcome: GrantResumeOutcome


@dataclass(frozen=True, slots=True)
class GrantStopResult:
    """What `GrantLifecycle.stop` did: `grants` tried, `ended` ended (one the server had ended already counts)."""

    grants: int
    ended: int
    complete: bool
    """Every grant ended; otherwise those left run on at the server until their time."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GrantLifecycleOptions:
    """What a host may change about what the lifecycle looks after and how often it looks."""

    manages: Callable[[AgentGrant], bool] | None = None
    """The grants the lifecycle looks after: by default a stretch of work and Bypass."""
    paused_by_lock: Callable[[AgentGrant], bool] | None = None
    """Of those, the grants the lock pauses and, locked for `LOCKED_FOR`, ends: by default a stretch of work. TypeScript:
    `pausedByLock`."""
    tick_every: timedelta | None = None
    """How often it looks by itself (`TICK_EVERY` by default); zero: never, and the host calls `tick`. TypeScript: `tickEvery`."""


@dataclass(slots=True)
class _Tracked:
    last: AgentGrant
    first_seen: datetime
    paused_by_lock: bool = False
    ending: GrantEndReason | None = None
    ended_at: datetime | None = None
    asked_for: datetime | None = None


def _error_status(error: BaseException) -> int | None:
    status = getattr(error, "status", None)
    return status if isinstance(status, int) and not isinstance(status, bool) else None


def _by_default_manages(grant: AgentGrant) -> bool:
    return grant.kind in (GrantKind.WORK, GrantKind.BYPASS)


def _by_default_paused_by_lock(grant: AgentGrant) -> bool:
    return grant.kind == GrantKind.WORK


class GrantLifecycle:
    """The rules that keep a server-held grant (a stretch of work, Bypass) from running on unattended, for every host to share.
    The host feeds it what only it knows -- the app ends, the app starts again, the screen locks or unlocks -- and it pauses,
    resumes and ends the grants of this device for the agent by the server's clock, and says when one is near its end and when
    one ended and why:

    - **The app's end** (`app_ending`): every running grant is paused at the server. Its time runs on.
    - **The next start** (`app_started`): a grant paused less than `PAUSED_LIMIT` resumes, with no card and no second sign-in; one
      paused longer ends (`away`). One running is left running.
    - **The lock** (`set_screen_lock`): a stretch of work pauses while the screen is locked and resumes with the unlock; locked
      for `LOCKED_FOR`, it ends (`locked`). `unknown` never pauses, and after a lock it never resumes.
    - **Stop** (`stop`): every grant of this device it looks after ends, a paused one too.
    - **Near the end** (`on_ending_soon`): once per end time, `ENDING_SOON_BEFORE` before it (not for Bypass, which is never
      extended); `keep_going` adds `KEEP_GOING_BY`.
    - **The end** (`on_ended`): once per grant, with the reason this device knows, or the server's word.

    The server decides every call; this only pauses, resumes and ends. .NET: `Fadenstack.Agents.GrantLifecycle`."""

    PAUSED_LIMIT: Final = AgentGrants.RESUME_WITHIN
    """A grant paused by the app's end ends at the next start when it was paused this long (by the server's clock)."""
    LOCKED_FOR: Final = timedelta(minutes=30)
    """A grant paused by the lock ends after this long locked."""
    ENDING_SOON_BEFORE: Final = timedelta(minutes=2)
    """How long before the end `on_ending_soon` is raised."""
    KEEP_GOING_BY: Final = timedelta(minutes=30)
    """What `keep_going` adds."""
    TICK_EVERY: Final = timedelta(seconds=15)
    """How often the lifecycle looks while a grant runs, when it ticks by itself."""
    REFRESH_EVERY: Final = timedelta(seconds=30)
    """How often the server's list is read again while a grant runs: one the server ended leaves the copy."""
    QUIT_WITHIN: Final = timedelta(seconds=3)
    """How long `app_ending` waits for the pauses by default."""

    def __init__(self, grants: AgentGrants, options: GrantLifecycleOptions | None = None) -> None:
        opts = options if options is not None else GrantLifecycleOptions()
        self.grants = grants
        self._manages = opts.manages if opts.manages is not None else _by_default_manages
        self._pauses_on_lock = opts.paused_by_lock if opts.paused_by_lock is not None else _by_default_paused_by_lock
        self._records: dict[str, _Tracked] = {}
        self._ended: set[str] = set()
        self._retry: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self._ended_listeners: set[Callable[[GrantEnded], None]] = set()
        self._soon_listeners: set[Callable[[GrantEndingSoon], None]] = set()
        self._changed_listeners: set[Callable[[], None]] = set()
        self._timer: asyncio.Task[None] | None = None
        self._screen = ScreenLockState.UNKNOWN
        self._locked = False
        self._locked_at = grants.server_now
        self._refreshed_at = grants.server_now
        self._resolving = False
        self._disposed = False
        every = opts.tick_every if opts.tick_every is not None else self.TICK_EVERY
        loop = asyncio.get_running_loop() if every > timedelta(0) else None
        self._unsubscribe = grants.on_changed(self._look)
        self._look()
        if loop is not None:
            self._timer = loop.create_task(self._ticking(every))

    async def _ticking(self, every: timedelta) -> None:
        while True:
            await asyncio.sleep(every.total_seconds())
            with contextlib.suppress(Exception):
                await self.tick()

    # -- events ----------------------------------------------------------------------------------------------------

    def on_ended(self, listener: Callable[[GrantEnded], None]) -> Callable[[], None]:
        """A grant of this device ended (once per grant), and why. Returns the unsubscribe. TypeScript: `onEnded`."""
        self._ended_listeners.add(listener)
        return lambda: self._ended_listeners.discard(listener)

    def on_ending_soon(self, listener: Callable[[GrantEndingSoon], None]) -> Callable[[], None]:
        """A running grant that can be extended is `ENDING_SOON_BEFORE` from its end (once per end time). TypeScript:
        `onEndingSoon`."""
        self._soon_listeners.add(listener)
        return lambda: self._soon_listeners.discard(listener)

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        """The lifecycle looked again (a tick, a pause, a resume, a change of the copy): a marker brings its time left up to
        date. TypeScript: `onChanged`."""
        self._changed_listeners.add(listener)
        return lambda: self._changed_listeners.discard(listener)

    # -- state -----------------------------------------------------------------------------------------------------

    @property
    def screen(self) -> ScreenLockState:
        """The last screen state the host gave."""
        return self._screen

    @property
    def is_locked(self) -> bool:
        """Whether the screen is locked (it stays so while the host cannot read it). TypeScript: `isLocked`."""
        return self._locked

    @property
    def running(self) -> list[AgentGrant]:
        """The grants it looks after that are live (active or paused), the one ending first first."""
        return [grant for grant in self.grants.live if self._manages(grant)]

    @property
    def waiting(self) -> int:
        """How many grants wait to resume or end at the next tick: the server could not check, or could not be reached."""
        return len(self._retry)

    # -- what the host feeds ---------------------------------------------------------------------------------------

    async def app_ending(self, within: timedelta | None = None) -> int:
        """The app ends: every running grant it looks after is paused at the server, waiting at most `within`
        (`QUIT_WITHIN`). Its time runs on; the next start resumes it. Offline, or past the limit, a grant runs on at the server
        until its time. Returns how many were paused. Call it when the app is closing; a host may not wait for it. TypeScript:
        `appEnding`."""
        if self._disposed:
            return 0
        active = [grant.id for grant in self.running if grant.status == GrantStatus.ACTIVE]
        if not active:
            return 0
        limit = (within if within is not None else self.QUIT_WITHIN).total_seconds()
        paused = 0
        try:
            async with asyncio.timeout(limit):
                for id in active:
                    try:
                        await self.grants.pause(id)
                        paused += 1
                    except Exception:  # noqa: S110
                        pass  # offline, ended meanwhile: it runs on at the server until its time
        except TimeoutError:
            pass  # out of time: what is left runs on at the server until its time
        return paused

    async def app_started(self) -> list[GrantResumeResult]:
        """The app starts again, once signed in: reads the server's list, then each grant paused for less than `PAUSED_LIMIT` by
        the server's clock resumes -- no card, no second sign-in -- and each paused longer ends (`away`). The server may refuse a
        resume (403: no longer allowed; `on_ended` says why) or not be able to check (503) or be out of reach: the grant stays
        paused and is tried again at each tick. With the screen locked, a paused grant resumes with the unlock. TypeScript:
        `appStarted`."""
        with contextlib.suppress(Exception):
            await self.grants.refresh()  # offline: the copy is what the device knows
        self._look()
        results = await self._resolve_paused(None)
        self._look()
        return results

    async def set_screen_lock(self, state: ScreenLockState | str) -> None:
        """The screen locked or unlocked. Locked, each grant that pauses on the lock pauses and ends after `LOCKED_FOR` locked;
        unlocked, what the lock paused resumes and what it ended and could not tell the server ends now. `unknown` changes
        nothing: it never pauses, and after a lock it never resumes either. Completes when the server has been told.
        TypeScript: `setScreenLock`."""
        if self._disposed:
            return
        screen = ScreenLockState(state)
        self._screen = screen
        if screen == ScreenLockState.UNKNOWN:
            return
        locked = screen == ScreenLockState.LOCKED
        if locked == self._locked:
            return
        self._locked = locked
        if locked:
            self._locked_at = self.grants.server_now
            await self._pause_for_lock()
        else:
            await self._resume_after_lock()
        self._look()

    async def stop(self) -> GrantStopResult:
        """Stop: ends every grant of this device that the lifecycle looks after, a paused one too, and says `stopped` without
        asking the server. One the server ended meanwhile counts as ended. The host stops the running turns of their
        conversations itself. Never raises for an unreachable server: the result says how many ended, and those left run on at
        the server until their time."""
        every = self.running
        now = self.grants.server_now
        for grant in every:
            record = self._track(grant)
            if record.ending is None:
                record.ending = GrantEndReason.STOPPED
            if record.ended_at is None:
                record.ended_at = now
        ended = 0
        for grant in every:
            if await self._try_revoke(grant.id):
                ended += 1
            else:
                record = self._records.get(grant.id)
                if record is not None and record.ending == GrantEndReason.STOPPED:
                    record.ending = None
                    record.ended_at = None
        self._look()
        return GrantStopResult(grants=len(every), ended=ended, complete=ended >= len(every))

    async def end(self, grant_id: str, reason: GrantEndReason = GrantEndReason.HOST) -> None:
        """Ends one grant for a reason of the app's own (`host`, say a setting turned off). An unreachable server is raised."""
        grant = self.grants.find(grant_id)
        if grant is not None:
            record = self._track(grant)
            if record.ending is None:
                record.ending = reason
            if record.ended_at is None:
                record.ended_at = self.grants.server_now
        try:
            await self.grants.revoke(grant_id)
        except Exception as error:
            if _error_status(error) == 404:
                await self._refresh_quietly()  # ended meanwhile: the copy drops it
            else:
                record = self._records.get(grant_id)
                if record is not None and record.ending == reason:
                    record.ending = None
                    record.ended_at = None
                raise
        self._look()

    async def keep_going(self, grant_id: str, shown_text: str | None = None) -> AgentGrant:
        """Keeps `grant_id` going for another `KEEP_GOING_BY`, the same bounds (the notice near the end). The server cuts it at
        the longest grant from its start and past that refuses (`grant_at_longest`, raised); a Bypass grant is never extended.
        TypeScript: `keepGoing`."""
        grant = await self.grants.extend(grant_id, self.KEEP_GOING_BY, (), shown_text)
        record = self._records.get(grant_id)
        if record is not None:
            record.last = grant
            record.asked_for = None
        self._look()
        return grant

    async def tick(self) -> None:
        """One look: the server's list once in `REFRESH_EVERY` while a grant runs, a resume the server could not take is tried
        again, the end after `LOCKED_FOR` locked, the grants that ended, the ones near their end. The lifecycle calls this by
        itself every `TICK_EVERY` unless the host set it not to."""
        if self._disposed:
            return
        if self.running and self.grants.server_now - self._refreshed_at >= self.REFRESH_EVERY:
            self._refreshed_at = self.grants.server_now
            await self._refresh_quietly()
        if self._retry:
            await self._resolve_paused(set(self._retry))
        if self._locked and self.grants.server_now - self._locked_at >= self.LOCKED_FOR:
            await self._end_after_lock()
        self._look()

    def dispose(self) -> None:
        """Stops looking: the timer, the lookups in the background and every listener go."""
        if self._disposed:
            return
        self._disposed = True
        if self._timer is not None:
            self._timer.cancel()
        for task in list(self._tasks):
            task.cancel()
        self._unsubscribe()
        self._ended_listeners.clear()
        self._soon_listeners.clear()
        self._changed_listeners.clear()

    # -- the copy --------------------------------------------------------------------------------------------------

    def _track(self, grant: AgentGrant) -> _Tracked:
        record = self._records.get(grant.id)
        if record is None:
            record = _Tracked(last=grant, first_seen=self.grants.server_now)
            self._records[grant.id] = record
        else:
            record.last = grant
        return record

    def _look(self) -> None:
        """The copy moved, or a tick: new grants are followed, gone ones end, the ones near their end say so."""
        if self._disposed:
            return
        live = [grant for grant in self.grants.live if self._manages(grant)]
        for grant in live:
            if grant.id in self._records or grant.id not in self._ended:
                self._track(grant)
        gone: list[_Tracked] = []
        for record in list(self._records.values()):
            if any(grant.id == record.last.id for grant in live):
                continue
            del self._records[record.last.id]
            self._ended.add(record.last.id)
            self._retry.discard(record.last.id)
            gone.append(record)
        soon: list[GrantEndingSoon] = []
        for record in self._records.values():
            left = self.grants.remaining(record.last)
            if (
                record.last.kind != GrantKind.BYPASS
                and record.last.status == GrantStatus.ACTIVE
                and timedelta(0) < left <= self.ENDING_SOON_BEFORE
            ):
                if record.asked_for != record.last.expires_at:
                    record.asked_for = record.last.expires_at
                    soon.append(GrantEndingSoon(grant=record.last, left=left))
            elif record.asked_for is not None and left > self.ENDING_SOON_BEFORE:
                record.asked_for = None
        for record in gone:
            self._conclude(record)
        for event in soon:
            for soon_listener in list(self._soon_listeners):
                self._call(lambda listener=soon_listener, event=event: listener(event))
        for changed_listener in list(self._changed_listeners):
            self._call(changed_listener)

    @staticmethod
    def _call(action: Callable[[], None]) -> None:
        with contextlib.suppress(Exception):
            action()  # a listener's failure is its own

    def _raise(self, event: GrantEnded) -> None:
        for ended_listener in list(self._ended_listeners):
            self._call(lambda listener=ended_listener: listener(event))

    def _conclude(self, record: _Tracked) -> None:
        """A grant left the copy: the reason this device knows (its own end, its calls, its time), else the server's word."""
        last = record.last
        now = self.grants.server_now
        known = record.ending
        if known is None:
            if last.max_calls is not None and last.calls_used >= last.max_calls:
                known = GrantEndReason.SPENT
            elif now >= last.expires_at:
                known = GrantEndReason.TIME
        ended_at = record.ended_at
        if ended_at is None:
            ended_at = last.expires_at if known == GrantEndReason.TIME else now
        started = last.issued_at if last.issued_at is not None else record.first_seen
        ran = ended_at - started if ended_at > started else timedelta(0)
        if known is not None:
            self._raise(GrantEnded(grant=last, reason=known, ended_at=ended_at, ran=ran, calls_used=last.calls_used))
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            reason = GrantEndReason.ELSEWHERE  # no loop to ask the server in: it ended, and that is all that is known
            self._raise(GrantEnded(grant=last, reason=reason, ended_at=ended_at, ran=ran, calls_used=last.calls_used))
            return
        self._spawn(loop.create_task(self._ended_by_server(last, ended_at, ran)))

    def _spawn(self, task: asyncio.Task[None]) -> None:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _ended_by_server(self, last: AgentGrant, ended_at: datetime, ran: timedelta) -> None:
        """The server ended it: its word says who; offline or unknown, the grant says the server ended it."""
        why: str | None = None
        with contextlib.suppress(Exception):
            why = await self.grants.why_ended(last.id)
        if self._disposed:
            return
        reasons = {
            "person": GrantEndReason.STOPPED,
            "admin": GrantEndReason.ADMIN,
            "kill_switch": GrantEndReason.KILL_SWITCH,
            "limit": GrantEndReason.LIMIT,
            "expired": GrantEndReason.TIME,
            "spent": GrantEndReason.SPENT,
        }
        reason = reasons.get(why or "", GrantEndReason.ELSEWHERE)
        self._raise(GrantEnded(grant=last, reason=reason, ended_at=ended_at, ran=ran, calls_used=last.calls_used))

    async def _refresh_quietly(self) -> None:
        with contextlib.suppress(Exception):
            await self.grants.refresh()  # offline: the copy stays; its times still end it

    async def _try_revoke(self, grant_id: str) -> bool:
        """Revokes a grant; True when it is ended (one the server ended already counts), False when the server could not be
        told."""
        try:
            await self.grants.revoke(grant_id)
        except Exception as error:
            if _error_status(error) != 404:
                return False  # offline: it runs on at the server until its time
            # ended meanwhile: the copy drops it now, as `end` does, not at the next look (.NET 46062f5)
            await self._refresh_quietly()
        return True

    # -- the next start --------------------------------------------------------------------------------------------

    async def _resolve_paused(self, only: set[str] | None) -> list[GrantResumeResult]:
        results: list[GrantResumeResult] = []
        if self._resolving or self._disposed:
            return results
        self._resolving = True
        refused = False
        try:
            for grant in [g for g in self.running if g.status == GrantStatus.PAUSED and (only is None or g.id in only)]:
                outcome = await self._resolve_one(grant)
                results.append(GrantResumeResult(grant, outcome))
                refused = refused or outcome == GrantResumeOutcome.REFUSED
        finally:
            self._resolving = False
        if refused:
            await self._refresh_quietly()  # the grants the server ended leave the copy
        return results

    async def _resolve_one(self, grant: AgentGrant) -> GrantResumeOutcome:
        paused_at = grant.paused_at if grant.paused_at is not None else self.grants.server_now
        self._retry.discard(grant.id)
        record = self._track(grant)
        too_long = self.grants.server_now - paused_at >= self.PAUSED_LIMIT
        awaiting_unlock = False
        if too_long:
            record.ending = GrantEndReason.AWAY
            record.ended_at = paused_at
        else:
            awaiting_unlock = self._locked
            record.paused_by_lock = record.paused_by_lock or awaiting_unlock
        if too_long:
            if await self._try_revoke(grant.id):
                return GrantResumeOutcome.ENDED_AWAY
            self._retry.add(grant.id)  # ends at the next tick, or at its time
            return GrantResumeOutcome.OFFLINE
        if awaiting_unlock:
            return GrantResumeOutcome.WAITS_FOR_UNLOCK
        try:
            await self.grants.resume(grant.id)
        except Exception as error:
            status = _error_status(error)
            if status == 404:
                return GrantResumeOutcome.GONE  # ended elsewhere meanwhile: the list drops it and on_ended says why
            if status == 403:
                return GrantResumeOutcome.REFUSED  # no longer allowed: the server ended it
            self._retry.add(grant.id)
            return GrantResumeOutcome.UNAVAILABLE if status == 503 else GrantResumeOutcome.OFFLINE
        return GrantResumeOutcome.RESUMED

    # -- the lock --------------------------------------------------------------------------------------------------

    async def _pause_for_lock(self) -> None:
        for grant in [g for g in self.running if g.status == GrantStatus.ACTIVE and self._pauses_on_lock(g)]:
            try:
                await self.grants.pause(grant.id)
                self._track(grant).paused_by_lock = True
            except Exception:  # noqa: S110
                pass  # ended meanwhile, or offline: the server's clock ends it anyway

    async def _resume_after_lock(self) -> None:
        """Back: what the lock paused resumes; what the lock ended (and could not tell the server then) ends now."""
        work = [
            (record.last.id, record.ending in (GrantEndReason.LOCKED, GrantEndReason.AWAY))
            for record in self._records.values()
            if record.paused_by_lock or record.ending in (GrantEndReason.LOCKED, GrantEndReason.AWAY)
        ]
        for id, end in work:
            try:
                if end:
                    await self.grants.revoke(id)
                else:
                    await self.grants.resume(id)
            except Exception:  # noqa: S110
                pass  # ended meanwhile (404): the copy drops it; offline: it stays paused until its time
            record = self._records.get(id)
            if record is not None and not end:
                record.paused_by_lock = False

    async def _end_after_lock(self) -> None:
        now = self.grants.server_now
        for grant in [g for g in self.running if self._pauses_on_lock(g)]:
            record = self._track(grant)
            if record.ending is None:
                record.ending = GrantEndReason.LOCKED
            if record.ended_at is None:
                record.ended_at = now
            await self._try_revoke(grant.id)  # offline: ends at the unlock, or at its time
