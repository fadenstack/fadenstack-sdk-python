"""Tells the server what happened on the device -- tool runs, approvals, session counts -- as names, durations and outcomes, never
content. TypeScript: `@fadenstack/agents` `reporter.ts`. .NET: `Fadenstack.Agents/EventReporter.cs`."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import timedelta
from typing import Final

from fadenstack.agents.backend import EventSink
from fadenstack.client import MAX_EVENTS_PER_REPORT, AgentClientEvent

__all__ = ["REPORT_TIMEOUT", "EventReporter"]

REPORT_TIMEOUT: Final = timedelta(seconds=30)
"""How long one report may take before it is given up (TypeScript: `AbortSignal.timeout(30_000)`)."""


class EventReporter:
    """Tells the server what happened on the device -- tool runs, approvals, session counts -- as names, durations and
    outcomes, never content. Sent after each turn; a report that fails is dropped, never the turn."""

    def __init__(self, sink: EventSink, enabled: bool) -> None:
        self._sink = sink
        self._enabled = enabled and sink.accepts_events
        self._pending: list[AgentClientEvent] = []
        self._flushing = asyncio.Lock()
        self.last_error: BaseException | None = None
        """The last report that failed, for diagnostics. TypeScript: `lastError`."""

    def add(self, event: AgentClientEvent) -> None:
        """Keeps an event for the next `flush`; dropped when reporting is off."""
        if self._enabled:
            self._pending.append(event)

    async def flush(self) -> None:
        """Sends what is waiting, in batches the server takes. Reports run one after another."""
        async with self._flushing:
            while self._pending:
                batch = self._pending[:MAX_EVENTS_PER_REPORT]
                del self._pending[:MAX_EVENTS_PER_REPORT]
                await self._send(batch)

    async def report_now(self, events: Sequence[AgentClientEvent]) -> None:
        """Reports at once (a module's event), outside the turn's batch. TypeScript: `reportNow`."""
        if self._enabled:
            await self._send(events)

    async def _send(self, events: Sequence[AgentClientEvent]) -> None:
        try:
            async with asyncio.timeout(REPORT_TIMEOUT.total_seconds()):
                await self._sink.report(events)
        except Exception as error:  # a report that fails is dropped, never the turn
            self.last_error = error
