"""What the SDK logs. TypeScript: `logging.ts`, which has no test file of its own; these cases are written for the port."""

from fadenstack.client.logging import (
    NO_LOGGER,
    ClientLog,
    LogEvent,
    LogLevel,
    LogScope,
    console_logger,
    write_log,
)


class Collector:
    def __init__(self) -> None:
        self.events: list[LogEvent] = []

    def log(self, event: LogEvent) -> None:
        self.events.append(event)


def test_puts_the_fields_into_the_message_and_keeps_the_ids_and_names() -> None:
    collector = Collector()
    write_log(
        collector, ClientLog.REQUEST, {"Method": "GET", "Route": "/v1/{id}", "Status": 200, "DurationMs": 12.0, "Attempt": 1}
    )
    (event,) = collector.events
    assert event.message == "GET /v1/{id} answered 200 in 12 ms (attempt 1)"
    assert (event.category, event.event_id, event.event_name, event.level) == (
        "Fadenstack.Client",
        1000,
        "Request",
        LogLevel.INFORMATION,
    )
    assert event.scope is None


def test_drops_a_structure_to_its_type_name_cuts_long_text_and_says_null() -> None:
    collector = Collector()
    scope = LogScope("c-1", "t-1")
    write_log(collector, ClientLog.PAIRING_ENDED, {"Agent": "x" * 300, "Outcome": ["a", "b"], "Other": float("nan")}, scope)
    (event,) = collector.events
    assert event.fields["Agent"] == "x" * 199 + "…"
    assert event.fields["Outcome"] == "object"
    assert event.fields["Other"] is None
    assert event.message.endswith(" ended: object")
    assert event.scope == scope
    write_log(collector, ClientLog.PAIRING_ENDED, {"Agent": "a"})
    assert collector.events[1].message == "Pairing for agent a ended: (null)"


def test_a_logger_that_throws_never_fails_the_sdk_and_the_default_logs_nothing() -> None:
    class Broken:
        def log(self, event: LogEvent) -> None:
            raise RuntimeError("no")

    write_log(Broken(), ClientLog.SIGNED_OUT, {"Agent": "a", "Revoked": True})
    write_log(NO_LOGGER, ClientLog.SIGNED_OUT, {"Agent": "a", "Revoked": True})
    write_log(None, ClientLog.SIGNED_OUT, {"Agent": "a", "Revoked": True})


def test_the_console_logger_drops_entries_below_its_minimum() -> None:
    class Sink:
        def __init__(self) -> None:
            self.lines: list[str] = []

        def debug(self, message: str) -> None:
            self.lines.append(f"debug {message}")

        def info(self, message: str) -> None:
            self.lines.append(f"info {message}")

        def warning(self, message: str) -> None:
            self.lines.append(f"warning {message}")

        def error(self, message: str) -> None:
            self.lines.append(f"error {message}")

    sink = Sink()
    logger = console_logger(LogLevel.WARNING, sink)
    write_log(logger, ClientLog.TOKEN_REFRESHED, {"Agent": "a"})
    write_log(logger, ClientLog.TOKEN_REFRESH_FAILED, {"Agent": "a", "Reason": "gone"})
    assert sink.lines == ["warning [Fadenstack.Client] 1011 The sign-in to agent a could not be renewed (gone)"]
