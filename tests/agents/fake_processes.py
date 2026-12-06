"""Processes under the test's control, for the device agent registry tests. .NET: `FakeProcesses` of the workspace tests."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from fadenstack.agents.registry import ProcessSnapshot


class FakeProcesses:
    """Processes under the test's control. Process 1 is "us". .NET: `FakeProcesses` of the workspace tests."""

    def __init__(self) -> None:
        self._processes: list[ProcessSnapshot] = []
        self.current = self.add("testhost", datetime(2026, 10, 3, 8, 0, 0, tzinfo=UTC), 1)

    @property
    def current_session_id(self) -> int:
        return 1

    def add(self, name: str, started_utc: datetime, id: int, title: str | None = None) -> ProcessSnapshot:
        snapshot = ProcessSnapshot.at(id, name, started_utc, 1, title)
        self._processes.append(snapshot)
        return snapshot

    def kill(self, id: int) -> None:
        self._processes = [p for p in self._processes if p.id != id]

    def by_name(self, name: str) -> Sequence[ProcessSnapshot]:
        return sorted((p for p in self._processes if p.name.lower() == name.lower()), key=lambda p: p.start_ticks)

    def by_id(self, id: int) -> ProcessSnapshot | None:
        return next((p for p in self._processes if p.id == id), None)
