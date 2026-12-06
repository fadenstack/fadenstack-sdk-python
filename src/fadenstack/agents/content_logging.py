"""Whether the agent writes content (prompts, answers, tool arguments and results) where an app's hooks can see it, right now.
TypeScript: `@fadenstack/agents` `contentLogging.ts`. .NET: `Fadenstack.Agents/ContentLogging.cs` (`ContentLoggingState`).

Durations are `timedelta`, points in time aware UTC `datetime`s (PORTING.md section 4).
"""

from __future__ import annotations

import contextlib
import math
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Final

from fadenstack.agents.log import AgentLog
from fadenstack.client.errors import FadenstackError
from fadenstack.client.logging import FadenstackLogger, write_log

__all__ = [
    "CONTENT_LOGGING_DEFAULT",
    "CONTENT_LOGGING_MAX",
    "CONTENT_LOGGING_MIN",
    "ContentLogging",
    "ContentLoggingError",
    "ContentLoggingInit",
    "ContentLoggingRefusal",
    "ContentLoggingSchedule",
]


class ContentLoggingRefusal(StrEnum):
    """Why an app could not switch content logging on (`ContentLoggingError.reason`). .NET: `ContentLoggingRefusal`.
    TypeScript: the string union `ContentLoggingRefusal` (same values)."""

    NOT_OFFERED = "notOffered"
    """The app did not offer content logging (`use_hook_content` was not set)."""
    FORBIDDEN_BY_POLICY = "forbiddenByPolicy"
    """The machine policy on this computer forbids it (`contentLogging: "forbidden"`)."""


class ContentLoggingError(FadenstackError):
    """The agent would not switch content logging on: the app did not offer it, or the machine policy forbids it. Nothing was
    switched on. .NET: `ContentLoggingException`."""

    def __init__(self, reason: ContentLoggingRefusal) -> None:
        super().__init__(
            "The policy of this computer does not allow content logging."
            if reason == ContentLoggingRefusal.FORBIDDEN_BY_POLICY
            else "This app does not offer content logging."
        )
        self.reason = reason
        """Why it was refused."""


CONTENT_LOGGING_MIN: Final = timedelta(minutes=15)
"""The shortest time content logging can be switched on for: 15 minutes. .NET: `ContentLoggingState.MinDuration`. TypeScript:
`CONTENT_LOGGING_MIN_MS`."""
CONTENT_LOGGING_MAX: Final = timedelta(hours=24)
"""The longest time content logging can be switched on for: 24 hours. .NET: `ContentLoggingState.MaxDuration`. TypeScript:
`CONTENT_LOGGING_MAX_MS`."""
CONTENT_LOGGING_DEFAULT: Final = timedelta(hours=1)
"""What the UI offers first: one hour. .NET: `ContentLoggingState.DefaultDuration`. TypeScript: `CONTENT_LOGGING_DEFAULT_MS`."""

ContentLoggingSchedule = Callable[[timedelta, Callable[[], None]], Callable[[], None]]
"""Internal. Starts a timer that calls `run` after the duration and returns what stops it (tests move it by hand)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ContentLoggingInit:
    """Internal. What the agent hands the switch."""

    agent: str
    offered: bool
    allowed_by_policy: bool
    logger: FadenstackLogger | None
    now: Callable[[], datetime] | None = None
    """The clock (aware UTC); the system clock when None."""
    schedule: ContentLoggingSchedule | None = None
    """The timer; a daemon thread's `threading.Timer` when None, so a timer never keeps a process alive."""


def _system_schedule(delay: timedelta, run: Callable[[], None]) -> Callable[[], None]:
    timer = threading.Timer(delay.total_seconds(), run)
    timer.daemon = True  # a timer must not keep a process alive
    timer.start()
    return timer.cancel


def _iso(moment: datetime) -> str:
    """JavaScript's `Date.prototype.toISOString()`: UTC, milliseconds, `Z`."""
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class ContentLogging:
    """Whether the agent writes content (prompts, answers, tool arguments and results) where an app's hooks can see it, right
    now (`FadenstackAgent.content_logging`). Content is personal data, so it is OFF by default and only the person switches it
    on, for a set time (15 minutes to 24 hours). It ends by itself at `until`, it is not kept across restarts, and a band in
    the chat says while it is on (OWASP ASVS 5.0 V16, security logging: no sensitive data in logs unless it is a visible,
    time-limited choice). What the app sets at build time (`use_hook_content`) only means "this app offers content logging"
    (`offered`). A development setup calls `FadenstackAgent.start_content_logging` itself. The TypeScript SDK has no OpenTelemetry
    chat client (.NET has), so here it is the model-call hooks' message and answer text that follow it. .NET:
    `ContentLoggingState` (`agent.ContentLogging`).

    The default timer fires on a daemon thread, so the state is guarded by a lock; listeners run on that thread then.
    """

    def __init__(self, init: ContentLoggingInit) -> None:
        """Internal."""
        self._agent = init.agent
        self.offered = init.offered
        """The app offers content logging (it asked for hook content at build time)."""
        self.allowed_by_policy = init.allowed_by_policy
        """The machine policy on this computer does not forbid it (`contentLogging`). TypeScript: `allowedByPolicy`."""
        self._logger = init.logger
        self._now: Callable[[], datetime] = init.now if init.now is not None else (lambda: datetime.now(UTC))
        self._schedule: ContentLoggingSchedule = init.schedule if init.schedule is not None else _system_schedule
        self._listeners: list[Callable[[], None]] = []
        self._until: datetime | None = None
        self._stop_timer: Callable[[], None] | None = None
        self._disposed = False
        self._lock = threading.RLock()

    @property
    def can_start(self) -> bool:
        """The person can switch it on: `offered` and `allowed_by_policy`. A control shows only then. TypeScript: `canStart`."""
        return self.offered and self.allowed_by_policy

    @property
    def is_on(self) -> bool:
        """Content flows to the hooks now. Every call compares the clock with `until`, so a machine that slept cannot overrun
        it. TypeScript: `isOn`."""
        with self._lock:
            was = self._until
            if self._expire_if_due() and was is not None:
                self._ended(was, "expired")
            return self._until is not None

    @property
    def until(self) -> datetime | None:
        """When it ends (aware UTC); None while off."""
        with self._lock:
            return self._until if self.is_on else None

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Calls `listener` when content logging goes on or off (also when it ends by itself). Returns what stops listening.
        TypeScript: `onChanged`."""
        with self._lock:
            self._listeners.append(listener)

        def remove() -> None:
            with self._lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)

        return remove

    def start(self, duration: timedelta) -> None:
        """Internal. Use `FadenstackAgent.start_content_logging`. Raises `ContentLoggingError` when it is not offered or the
        policy forbids it, `ValueError` for a duration outside 15 minutes to 24 hours."""
        with self._lock:
            if not self.offered:
                raise ContentLoggingError(ContentLoggingRefusal.NOT_OFFERED)
            if not self.allowed_by_policy:
                raise ContentLoggingError(ContentLoggingRefusal.FORBIDDEN_BY_POLICY)
            if not isinstance(duration, timedelta):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise TypeError("The duration must be a timedelta.")
            if duration < CONTENT_LOGGING_MIN or duration > CONTENT_LOGGING_MAX:
                raise ValueError("Content logging can be switched on for 15 minutes to 24 hours.")
            if self._disposed:
                raise RuntimeError("The agent was disposed.")
            until = self._now() + duration
            self._until = until
            self._arm(duration)
            write_log(
                self._logger,
                AgentLog.CONTENT_LOGGING_STARTED,
                {"Agent": self._agent, "Minutes": math.floor(duration / timedelta(minutes=1) + 0.5), "Until": _iso(until)},
            )
            self._changed()

    def stop(self) -> None:
        """Internal. Use `FadenstackAgent.stop_content_logging`."""
        with self._lock:
            was = self._until
            self._until = None
            self._cancel_timer()
            if was is not None:
                self._ended(was, "stopped")

    def dispose(self) -> None:
        """Internal. Stops the timer; content logging is off from here on."""
        with self._lock:
            self._disposed = True
            self._until = None
            self._cancel_timer()

    def _cancel_timer(self) -> None:
        stop, self._stop_timer = self._stop_timer, None
        if stop is not None:
            stop()

    def _expire_if_due(self) -> bool:
        """Switches off when the time is up. True when it did."""
        if self._until is not None and self._now() >= self._until:
            self._until = None
            self._cancel_timer()
            return True
        return False

    def _arm(self, delay: timedelta) -> None:
        self._cancel_timer()
        self._stop_timer = self._schedule(delay, self._tick)

    def _tick(self) -> None:
        with self._lock:
            was = self._until
            if self._expire_if_due():
                if was is not None:
                    self._ended(was, "expired")
            elif self._until is not None and not self._disposed:
                self._arm(max(self._until - self._now(), timedelta(milliseconds=1)))  # fired early: once more

    def _ended(self, until: datetime, how: str) -> None:
        write_log(self._logger, AgentLog.CONTENT_LOGGING_STOPPED, {"Agent": self._agent, "How": how, "Until": _iso(until)})
        self._changed()

    def _changed(self) -> None:
        for listener in list(self._listeners):
            with contextlib.suppress(Exception):  # a listener's failure is not the switch's
                listener()
