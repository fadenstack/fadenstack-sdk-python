"""What the SDK logs: names, ids, counts, durations and outcomes -- never a prompt, an answer, reasoning, attachment text,
tool arguments or results, a token, a secret, or who the user is. The same events, ids, names and fields as the .NET SDK's
(`Fadenstack.Client.Log` 1000-1033, `Fadenstack.Agents.Log` 2000-2030), so one dashboard reads both. The host plugs in a
`FadenstackLogger` (`AgentBuilder.use_logging`, the client's `logger` option). A logger that throws never fails the SDK.

TypeScript: `@fadenstack/client` `logging.ts`. .NET: `Fadenstack.Client/Log.cs`.

TypeScript has no file sink (a browser has none); the Python log files are the .NET SDK's (PORTING.md §1).
"""

from __future__ import annotations

import contextlib
import math
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Protocol, TypeAlias

__all__ = [
    "CLIENT_LOG_CATEGORY",
    "NO_LOGGER",
    "ClientLog",
    "ConsoleSink",
    "FadenstackLogger",
    "LogDefinition",
    "LogEvent",
    "LogLevel",
    "LogScope",
    "LogValue",
    "console_logger",
    "define_log",
    "write_log",
]


class LogLevel(StrEnum):
    """.NET's `LogLevel` names the SDK uses. TypeScript: the string union `LogLevel` (same values)."""

    DEBUG = "debug"
    INFORMATION = "information"
    WARNING = "warning"
    ERROR = "error"


LogValue: TypeAlias = str | int | float | bool | None
"""A field's value: a name, an id, a count, a duration, a yes or no. Never a structure, so never content."""


@dataclass(frozen=True, slots=True)
class LogScope:
    """The turn an entry belongs to (.NET's log scope `conversation {ConversationId} turn {TurnId}`). TypeScript:
    `LogScope` (`ConversationId`, `TurnId`)."""

    conversation_id: str
    turn_id: str


@dataclass(frozen=True, slots=True)
class LogEvent:
    """One log entry. TypeScript: `LogEvent`."""

    category: str
    """`Fadenstack.Client` or `Fadenstack.Agents`."""
    event_id: int
    """The event id (1000-1033 the client, 2000-2030 the agent). TypeScript: `eventId`."""
    event_name: str
    """The event's name, as the .NET SDK names it: `Request`, `ProfileLoaded`, `TurnEnded`... TypeScript: `eventName`."""
    level: LogLevel
    message: str
    """The message with its fields put in."""
    fields: Mapping[str, LogValue]
    """The fields, under the names the .NET message uses for them (`Agent`, `DurationMs`...)."""
    scope: LogScope | None = None


class FadenstackLogger(Protocol):
    """Where the SDK's log entries go. The host forwards them to its own logger, a console, a service."""

    def log(self, event: LogEvent) -> None: ...


class _NoLogger:
    def log(self, event: LogEvent) -> None:
        return None


NO_LOGGER: Final[FadenstackLogger] = _NoLogger()
"""A logger that drops everything: the default. TypeScript: `noLogger`."""

_ORDER: Final[dict[LogLevel, int]] = {
    LogLevel.DEBUG: 0,
    LogLevel.INFORMATION: 1,
    LogLevel.WARNING: 2,
    LogLevel.ERROR: 3,
}


class ConsoleSink(Protocol):
    """Where `console_logger` writes: a console's four methods, which `logging.Logger` also has. TypeScript:
    `Pick<Console, "debug" | "info" | "warn" | "error">` (`warn` is `warning` here, as in Python's `logging`)."""

    def debug(self, message: str) -> None: ...

    def info(self, message: str) -> None: ...

    def warning(self, message: str) -> None: ...

    def error(self, message: str) -> None: ...


class _StderrSink:
    """The default sink: one line per entry on standard error."""

    def debug(self, message: str) -> None:
        print(message, file=sys.stderr)

    def info(self, message: str) -> None:
        print(message, file=sys.stderr)

    def warning(self, message: str) -> None:
        print(message, file=sys.stderr)

    def error(self, message: str) -> None:
        print(message, file=sys.stderr)


class _ConsoleLogger:
    def __init__(self, minimum: LogLevel, sink: ConsoleSink) -> None:
        self._minimum = minimum
        self._sink = sink

    def log(self, event: LogEvent) -> None:
        if _ORDER[event.level] < _ORDER[self._minimum]:
            return
        write: Callable[[str], None]
        if event.level == LogLevel.DEBUG:
            write = self._sink.debug
        elif event.level == LogLevel.INFORMATION:
            write = self._sink.info
        elif event.level == LogLevel.WARNING:
            write = self._sink.warning
        else:
            write = self._sink.error
        write(f"[{event.category}] {event.event_id} {event.message}")


def console_logger(minimum: LogLevel = LogLevel.INFORMATION, sink: ConsoleSink | None = None) -> FadenstackLogger:
    """A logger that writes to a console (standard error by default), entries below `minimum` dropped. For development; the
    entries hold no content. TypeScript: `consoleLogger` (`globalThis.console` by default)."""
    return _ConsoleLogger(minimum, sink if sink is not None else _StderrSink())


_MAX_FIELD_TEXT: Final = 200
"""The longest text a field carries: a name or an id, never a body."""

_PLACEHOLDER: Final = re.compile(r"\{(\w+)\}", re.ASCII)


@dataclass(frozen=True, slots=True)
class LogDefinition:
    """What one entry says before its fields are put in. TypeScript: `LogDefinition`."""

    category: str
    event_id: int
    event_name: str
    level: LogLevel
    template: str
    """The message with `{Field}` placeholders, as .NET's `LoggerMessage` has it."""


def define_log(category: str, event_id: int, event_name: str, level: LogLevel, template: str) -> LogDefinition:
    """TypeScript: `defineLog`."""
    return LogDefinition(category, event_id, event_name, level, template)


def write_log(
    logger: FadenstackLogger | None,
    definition: LogDefinition,
    fields: Mapping[str, object],
    scope: LogScope | None = None,
) -> None:
    """Writes one entry. Fields are primitives only (a structure is dropped to its type name) and text is cut at 200
    characters, so a mistake at a call site cannot send a document; a logger that throws is ignored. TypeScript:
    `writeLog`."""
    if logger is None or logger is NO_LOGGER:
        return
    # a broken logger never fails a turn or a request
    with contextlib.suppress(Exception):
        clean: dict[str, LogValue] = {name: _primitive(value) for name, value in fields.items()}

        def put_in(found: re.Match[str]) -> str:
            value = clean.get(found.group(1))
            return "(null)" if value is None else _as_text(value)

        message = _PLACEHOLDER.sub(put_in, definition.template)
        logger.log(
            LogEvent(
                category=definition.category,
                event_id=definition.event_id,
                event_name=definition.event_name,
                level=definition.level,
                message=message,
                fields=MappingProxyType(clean),
                scope=scope,
            )
        )


def _primitive(value: object) -> LogValue:
    if value is None:
        return None
    if isinstance(value, str):
        return f"{value[: _MAX_FIELD_TEXT - 1]}…" if len(value) > _MAX_FIELD_TEXT else value
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return "function" if callable(value) else "object"  # a structure, a function: only that it was one


def _as_text(value: str | int | float | bool) -> str:
    """JavaScript's `String(value)`: `true`, and `3` for 3.0."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e21:
        return str(int(value))
    return str(value)


CLIENT_LOG_CATEGORY: Final = "Fadenstack.Client"
"""The category of everything the client logs."""


class ClientLog:
    """The client's entries: the .NET `Fadenstack.Client.Log`. TypeScript: `ClientLog` (`request` is `REQUEST`...)."""

    REQUEST: Final = define_log(
        CLIENT_LOG_CATEGORY,
        1000,
        "Request",
        LogLevel.INFORMATION,
        "{Method} {Route} answered {Status} in {DurationMs} ms (attempt {Attempt})",
    )
    REQUEST_FAILED: Final = define_log(
        CLIENT_LOG_CATEGORY,
        1001,
        "RequestFailed",
        LogLevel.WARNING,
        "{Method} {Route} failed with {ErrorType} after {DurationMs} ms (attempt {Attempt})",
    )
    TOKEN_REFRESHED: Final = define_log(
        CLIENT_LOG_CATEGORY, 1010, "TokenRefreshed", LogLevel.INFORMATION, "The sign-in to agent {Agent} was renewed"
    )
    TOKEN_REFRESH_FAILED: Final = define_log(
        CLIENT_LOG_CATEGORY,
        1011,
        "TokenRefreshFailed",
        LogLevel.WARNING,
        "The sign-in to agent {Agent} could not be renewed ({Reason})",
    )
    SIGNED_OUT: Final = define_log(
        CLIENT_LOG_CATEGORY,
        1012,
        "SignedOut",
        LogLevel.INFORMATION,
        "Signed out of agent {Agent} on this device (revoked at the server: {Revoked})",
    )
    SIGN_OUT_REVOKE_FAILED: Final = define_log(
        CLIENT_LOG_CATEGORY,
        1013,
        "SignOutRevokeFailed",
        LogLevel.WARNING,
        "The sign-in to agent {Agent} could not be revoked at the server ({Reason}); it is deleted here",
    )
    EVENT_SKIPPED: Final = define_log(
        CLIENT_LOG_CATEGORY, 1020, "EventSkipped", LogLevel.WARNING, "A faden event was skipped: it is {Reason}"
    )
    PAIRING_STARTED: Final = define_log(
        CLIENT_LOG_CATEGORY,
        1030,
        "PairingStarted",
        LogLevel.INFORMATION,
        "Pairing for agent {Agent} started; it is valid for {ExpiresInS} s",
    )
    PAIRING_SLOWED_DOWN: Final = define_log(
        CLIENT_LOG_CATEGORY,
        1031,
        "PairingSlowedDown",
        LogLevel.INFORMATION,
        "Pairing for agent {Agent}: the server asked to slow down ({IntervalS} s)",
    )
    PAIRING_RETRYING: Final = define_log(
        CLIENT_LOG_CATEGORY,
        1032,
        "PairingRetrying",
        LogLevel.WARNING,
        "Pairing for agent {Agent}: the server could not be reached ({Reason}); trying again in {WaitS} s",
    )
    PAIRING_ENDED: Final = define_log(
        CLIENT_LOG_CATEGORY, 1033, "PairingEnded", LogLevel.INFORMATION, "Pairing for agent {Agent} ended: {Outcome}"
    )
