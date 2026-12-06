"""The small, content-free log on the device. TypeScript: `test/browserLog.test.ts` (`BrowserLog`, a bounded log in IndexedDB).
The device's log is the .NET `FileLog`: rolling files in the OS user's own log folder (`file_log.py`), tested in
`test_file_log.py`; the cases that run a whole agent are here (with .NET's `LogRemovalTests.cs`).

Where the TypeScript cases are (the names are `test_file_log.py`'s):
- "keeps the event as it is plus the time, and nothing else": `test_entries_go_to_a_dated_file_in_the_log_root_one_line_each`
  (`StoredLogEntry` has the level, the category, the event id and the message with the time; the fields and the scope are not in
  a line).
- "keeps at most maxEntries, the oldest dropped first": not portable (the files are bounded by size: `max_file_bytes`,
  `max_total_bytes`; `test_a_file_that_would_pass_the_size_limit_is_numbered_and_a_new_one_started` and
  `test_the_oldest_files_go_first_when_the_total_is_over_its_cap`).
- "drops entries older than maxAgeDays as it writes": `test_files_older_than_the_limit_are_deleted_at_start_but_only_this_apps`
  (a file's age, at start).
- "a failing database drops the entries and counts them; the caller never sees it":
  `test_a_log_that_cannot_be_written_never_throws_into_the_caller`.
- "a queue that cannot be written never grows without bound":
  `test_a_full_queue_drops_entries_instead_of_holding_up_the_caller_and_says_so_in_the_file`.
- "minLevel keeps only entries at or above it": `test_min_level_keeps_only_entries_at_or_above_it`.
- "clear empties the log": `test_entries_come_back_oldest_first_and_clear_removes_them`.

Not portable:
- "writes in batches: a count or a short timer, never one transaction per entry": IndexedDB transactions; the files are written by
  one thread from a queue.
- "entries go to the signed-in person's database; the earlier ones stay where they were" (`usePrincipal`): the log is the OS
  user's, not a person's; there is no per-person log.
- "without IndexedDB the entries stay in memory with the same bounds": a device always has files.
- "the export lists the log's entries and holds only the stored fields": the export of the person's data does not hold the log's
  files (.NET's `DataExport` has no log; the log is removed with the data and has its own report).
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.file_log import FileLog
from fadenstack.agents.my_data import DataScope, MyDataOptions
from fadenstack.client.logging import LogEvent, LogLevel
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeReply

from .agent_level_support import USERS, agent_for, file_exists

NOW = datetime(2026, 11, 18, 10, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        before = list(FileLog._registry)  # pyright: ignore[reportPrivateUsage]
        yield
        for log in list(FileLog._registry):  # pyright: ignore[reportPrivateUsage]
            if log not in before:
                log.close()  # a log left open would count among the logs alive in other tests


def wait_for(condition: Callable[[], bool]) -> None:
    until = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < until, "timed out"
        time.sleep(0.02)


def gateway() -> FakeGateway:
    return FakeGateway(
        users=USERS, principal=True, model=lambda _request: FakeReply(text="Done."), agents=[FakeAgent(slug="docs")]
    )


async def _approve(_request: ApprovalRequest) -> ApprovalDecision:
    return ApprovalDecision.approve()


class TestInAnAgent:
    async def test_logs_the_agents_and_the_clients_entries_beside_the_hosts_own_logger(self) -> None:
        seen: list[LogEvent] = []

        class Host:
            def log(self, event: LogEvent) -> None:
                seen.append(event)

        log = FileLog("docs", clock=lambda: NOW, min_level=LogLevel.DEBUG)

        def configure(builder: AgentBuilder) -> AgentBuilder:
            return builder.use_approvals(_approve).use_logging(Host()).use_browser_log(log)

        agent = await agent_for(gateway(), "anna@example.com", configure, memory_sessions=False)
        try:
            session = await agent.start_session()
            await session.send("hello")
            await agent.flush()
            await log.flush()
            wait_for(lambda: len(os.listdir(paths.logs(None))) > 0)
            entries = await log.entries()
        finally:
            log.close()

        assert entries
        categories = {e.category for e in entries}
        assert "Fadenstack.Agents" in categories
        assert "Fadenstack.Client" in categories
        # Both got every entry; the host's logger also got what was filtered by the file's level.
        assert len(entries) <= len(seen)
        assert "hello" not in "\n".join(e.message for e in entries)  # content-free

    async def test_remove_my_data_all_of_it_deletes_the_log(self) -> None:
        log = FileLog("docs", clock=lambda: NOW)

        def configure(builder: AgentBuilder) -> AgentBuilder:
            return builder.use_approvals(_approve).use_browser_log(log)

        agent = await agent_for(gateway(), "anna@example.com", configure, memory_sessions=False)
        log.log(LogEvent(category="c", event_id=1, event_name="Probe", level=LogLevel.INFORMATION, message="before", fields={}))
        await (await agent.start_session()).send("hello")
        await agent.flush()
        await log.flush()
        wait_for(lambda: len(os.listdir(paths.logs(None))) > 0)

        deletion = await agent.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))

        assert deletion.scope == DataScope.ALL_APPS
        assert deletion.log_files_removed >= 1
        assert [n for n in os.listdir(paths.logs(None)) if n.endswith(".log")] == []
        assert await log.entries() == []

    async def test_remove_my_data_for_this_app_with_no_other_app_using_the_data_takes_the_log_too(self) -> None:
        log = FileLog("docs", clock=lambda: NOW)

        def configure(builder: AgentBuilder) -> AgentBuilder:
            return builder.use_approvals(_approve).use_browser_log(log)

        agent = await agent_for(gateway(), "anna@example.com", configure, memory_sessions=False)
        await (await agent.start_session()).send("hello")
        await agent.flush()
        await log.flush()
        wait_for(lambda: len(os.listdir(paths.logs(None))) > 0)
        before = [n for n in os.listdir(paths.logs(None)) if n.endswith(".log")]
        assert before

        deletion = await agent.delete_my_data()

        assert deletion.log_files_removed == len(before)
        assert [n for n in os.listdir(paths.logs(None)) if n.endswith(".log")] == []
        assert not file_exists(os.path.join(paths.logs(None), before[0]))

    async def test_the_report_of_the_removal_reaches_the_hosts_logger_but_starts_no_new_file(self) -> None:
        """.NET `LogRemovalTests`: the 2092 entry goes to the other loggers, not into the files that were just removed."""
        seen: list[LogEvent] = []

        class Host:
            def log(self, event: LogEvent) -> None:
                seen.append(event)

        log = FileLog("docs", clock=lambda: NOW)

        def configure(builder: AgentBuilder) -> AgentBuilder:
            return builder.use_approvals(_approve).use_logging(Host()).use_browser_log(log)

        agent = await agent_for(gateway(), "anna@example.com", configure, memory_sessions=False)
        await (await agent.start_session()).send("hello")
        await agent.flush()
        await log.flush()
        wait_for(lambda: len(os.listdir(paths.logs(None))) > 0)

        await agent.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))
        await log.flush()

        assert 2092 in [e.event_id for e in seen]
        assert [n for n in os.listdir(paths.logs(None)) if n.endswith(".log")] == []
