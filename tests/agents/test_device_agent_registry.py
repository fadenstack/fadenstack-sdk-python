"""The Fadenstack agents active on this device for this user: one small owner-only file per agent, a heartbeat, and a list any
process can read. No TypeScript test. .NET has no test of `DeviceAgentRegistry` of its own: it is exercised through the
delegation tests (`DelegationTests.cs`, `DocumentDelegationTests.cs`, `TransportTests.cs`) and the workspace tests
(`WorkspaceTests.cs`, `LiveProcessTests.cs`), which need parts that are not ported (delegation, workspaces). The registry's
behaviour that those tests rely on is tested here directly: registering fills in the host process, the list holds live agents
oldest heartbeat first, an entry of an ended or restarted process or with a stopped heartbeat is ignored and removed, a file
that is not an entry is skipped, an update rewrites the file, and closing removes it.

Added for the port: the file names and the folder, as .NET names them; that a second registry (another process) reads the file
the first wrote, and the file a .NET agent wrote; the owner-only mode of the file on Unix; the heartbeat thread.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from fadenstack.agents.registry import (
    AgentDelegationEndpoint,
    AgentPresence,
    AgentStatus,
    DeviceAgentRegistry,
)
from fadenstack.agents.registry.processes import START_TICKS_TOLERANCE, ticks_of
from fadenstack.client.storage import paths

from .fake_processes import FakeProcesses

START = datetime(2026, 12, 6, 10, 0, 0, tzinfo=UTC)
BACKSLASH = chr(92)


class Clock:
    """The time of the test, moved by hand."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path / "agents"


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def processes() -> FakeProcesses:
    return FakeProcesses()


def _registry(folder: Path, processes: FakeProcesses, clock: Clock, stale: timedelta | None = None) -> DeviceAgentRegistry:
    return DeviceAgentRegistry(folder, processes, stale, clock=clock)


def test_a_registration_fills_in_the_host_process_and_the_heartbeat(folder: Path, processes: FakeProcesses, clock: Clock) -> None:
    registry = _registry(folder, processes, clock)

    with registry.register(
        AgentPresence(agent="word-assistant", instance="4-5", workspaces=("/docs/notes.docx",)), auto_heartbeat=False
    ) as agent:
        assert agent.current.host_process_id == 1
        assert agent.current.host_start_ticks == processes.current.start_ticks
        assert agent.current.heartbeat_utc == START
        listed = registry.list()

    assert [e.agent for e in listed] == ["word-assistant"]
    assert listed[0].workspaces == ("/docs/notes.docx",)
    assert listed[0].host_process_id == 1


def test_the_folder_is_created_and_the_file_is_named_as_net_names_it(
    folder: Path, processes: FakeProcesses, clock: Clock
) -> None:
    registry = _registry(folder, processes, clock)

    with registry.register(AgentPresence(agent="word-assistant", instance="4-5", window="pane/1"), auto_heartbeat=False):
        assert [p.name for p in folder.iterdir()] == ["word-assistant-1-4-5-pane_1.json"]
        assert [p.name for p in folder.iterdir()] != []

    assert list(folder.iterdir()) == []


def test_every_character_that_is_not_a_letter_a_digit_or_a_dash_or_underscore_becomes_an_underscore(
    folder: Path, processes: FakeProcesses, clock: Clock
) -> None:
    registry = _registry(folder, processes, clock)
    umlaut = chr(0xFC)
    astral = chr(0x1D49C)  # a letter outside the Basic Multilingual Plane: two UTF-16 units in .NET, so two underscores

    with registry.register(
        AgentPresence(agent="a b.c" + umlaut, instance="x" + BACKSLASH + "y" + astral, window="1" + chr(0x663)),
        auto_heartbeat=False,
    ):
        names = [p.name for p in folder.iterdir()]

    assert names == ["a_b_c" + umlaut + "-1-x_y__-1" + chr(0x663) + ".json"]


def test_a_missing_window_and_an_empty_one_name_the_same_file(folder: Path, processes: FakeProcesses, clock: Clock) -> None:
    registry = _registry(folder, processes, clock)

    with (
        registry.register(AgentPresence(agent="a"), auto_heartbeat=False),
        registry.register(AgentPresence(agent="a", window=""), auto_heartbeat=False),
    ):
        assert [p.name for p in folder.iterdir()] == ["a-1--.json"]


def test_the_list_gives_the_oldest_heartbeat_first(folder: Path, processes: FakeProcesses, clock: Clock) -> None:
    registry = _registry(folder, processes, clock)

    clock.now = START + timedelta(seconds=10)
    with registry.register(AgentPresence(agent="third", instance="3"), auto_heartbeat=False):
        clock.now = START
        with registry.register(AgentPresence(agent="first", instance="1"), auto_heartbeat=False):
            clock.now = START + timedelta(seconds=5)
            with registry.register(AgentPresence(agent="second", instance="2"), auto_heartbeat=False):
                clock.now = START + timedelta(seconds=11)
                assert [e.agent for e in registry.list()] == ["first", "second", "third"]


def test_an_entry_whose_process_has_ended_is_ignored_and_removed(folder: Path, processes: FakeProcesses, clock: Clock) -> None:
    other = processes.add("word", START, 200)
    registry = _registry(folder, processes, clock)
    folder.mkdir(parents=True, exist_ok=True)
    _write_entry(folder / "ended-200.json", agent="ended", process_id=200, ticks=other.start_ticks, moment=START)
    assert [e.agent for e in registry.list()] == ["ended"]

    processes.kill(200)

    assert registry.list() == []
    assert not (folder / "ended-200.json").exists()


def test_an_entry_of_a_restarted_process_is_ignored_and_removed(folder: Path, processes: FakeProcesses, clock: Clock) -> None:
    processes.add("word", START, 200)
    registry = _registry(folder, processes, clock)
    earlier = ticks_of(START) - START_TICKS_TOLERANCE - 1  # beyond what counts as the same start (a second on Linux)
    _write_entry(folder / "old-200.json", agent="old", process_id=200, ticks=earlier, moment=START)

    assert registry.list() == []
    assert not (folder / "old-200.json").exists()


def test_an_entry_whose_heartbeat_stopped_is_ignored_and_removed(folder: Path, processes: FakeProcesses, clock: Clock) -> None:
    registry = _registry(folder, processes, clock, stale=timedelta(seconds=30))

    with registry.register(AgentPresence(agent="quiet"), auto_heartbeat=False):
        clock.now = START + timedelta(seconds=30)
        assert [e.agent for e in registry.list()] == ["quiet"]  # exactly the stale time: still alive
        clock.now = START + timedelta(seconds=31)
        assert registry.list() == []
        assert list(folder.iterdir()) == []


def test_the_heartbeat_keeps_an_entry_alive(folder: Path, processes: FakeProcesses, clock: Clock) -> None:
    registry = _registry(folder, processes, clock, stale=timedelta(seconds=30))

    with registry.register(AgentPresence(agent="busy"), auto_heartbeat=False) as agent:
        clock.now = START + timedelta(seconds=20)
        agent.heartbeat()
        clock.now = START + timedelta(seconds=45)
        assert [e.agent for e in registry.list()] == ["busy"]
        assert agent.current.heartbeat_utc == START + timedelta(seconds=20)


def test_a_file_that_is_not_an_entry_is_skipped_and_left_alone(folder: Path, processes: FakeProcesses, clock: Clock) -> None:
    registry = _registry(folder, processes, clock)
    (folder / "broken.json").write_text("{not json", encoding="utf-8")
    (folder / "wrong.json").write_text('{"agent":5}', encoding="utf-8")
    (folder / "null.json").write_text("null", encoding="utf-8")
    (folder / "notes.txt").write_text("hello", encoding="utf-8")
    (folder / "folder.json").mkdir()

    with registry.register(AgentPresence(agent="ours"), auto_heartbeat=False):
        assert [e.agent for e in registry.list()] == ["ours"]

    assert sorted(p.name for p in folder.iterdir()) == ["broken.json", "folder.json", "notes.txt", "null.json", "wrong.json"]


def test_an_update_rewrites_the_file_with_the_status_and_the_workspaces(
    folder: Path, processes: FakeProcesses, clock: Clock
) -> None:
    registry = _registry(folder, processes, clock)

    with registry.register(AgentPresence(agent="word-assistant", workspaces=("/a",)), auto_heartbeat=False) as agent:
        clock.now = START + timedelta(seconds=7)
        agent.update(status=AgentStatus.BUSY)
        assert registry.list()[0].status == AgentStatus.BUSY
        assert registry.list()[0].workspaces == ("/a",)  # what is not given stays
        agent.update(workspaces=["/b", "/c"])
        assert registry.list()[0].status == AgentStatus.BUSY
        assert registry.list()[0].workspaces == ("/b", "/c")
        assert registry.list()[0].heartbeat_utc == START + timedelta(seconds=7)
        agent.update(status=AgentStatus.IDLE)
        assert registry.list()[0].status == AgentStatus.IDLE


def test_closing_removes_the_file_once_and_an_update_after_it_writes_nothing(
    folder: Path, processes: FakeProcesses, clock: Clock
) -> None:
    registry = _registry(folder, processes, clock)
    agent = registry.register(AgentPresence(agent="a"), auto_heartbeat=False)

    agent.close()
    agent.close()
    agent.update(status=AgentStatus.BUSY)
    agent.heartbeat()

    assert list(folder.iterdir()) == []
    assert registry.list() == []


def test_closing_when_the_file_is_already_gone_is_quiet(folder: Path, processes: FakeProcesses, clock: Clock) -> None:
    registry = _registry(folder, processes, clock)
    agent = registry.register(AgentPresence(agent="a"), auto_heartbeat=False)
    (next(folder.iterdir())).unlink()

    agent.close()

    assert registry.list() == []


def test_another_registry_over_the_same_folder_sees_the_agents_of_this_one(
    folder: Path, processes: FakeProcesses, clock: Clock
) -> None:
    mine = _registry(folder, processes, clock)
    delegation = AgentDelegationEndpoint(pipe="faden-pipe", secret="s3cret")

    with mine.register(AgentPresence(agent="word-assistant", bridge="faden-bridge", delegation=delegation), auto_heartbeat=False):
        theirs = _registry(folder, processes, clock)
        seen = theirs.list()

    assert [e.agent for e in seen] == ["word-assistant"]
    assert seen[0].bridge == "faden-bridge"
    assert seen[0].delegation == delegation


def test_a_file_a_net_agent_wrote_is_listed(folder: Path, processes: FakeProcesses, clock: Clock) -> None:
    registry = _registry(folder, processes, clock)
    ticks = processes.current.start_ticks
    written = (
        '{"agent":"ping-assistant","instance":"3-4","window":null,"workspaces":[],"status":0,"bridge":null,"delegation":null,'
        f'"hostProcessId":1,"hostStartTicks":{ticks},"heartbeatUtc":"2026-12-06T10:00:00.0000001Z"' + "}"
    )
    (folder / "ping-assistant-1-3-4-.json").write_text(
        written, encoding="utf-8-sig"
    )  # .NET's `File.WriteAllText` may write a BOM

    assert [e.agent for e in registry.list()] == ["ping-assistant"]


def test_the_file_written_is_the_json_net_reads(folder: Path, processes: FakeProcesses, clock: Clock) -> None:
    registry = _registry(folder, processes, clock)

    with registry.register(AgentPresence(agent="word-assistant", instance="4-5", status=AgentStatus.BUSY), auto_heartbeat=False):
        text = next(folder.iterdir()).read_text(encoding="utf-8")

    assert text == (
        '{"agent":"word-assistant","instance":"4-5","window":null,"workspaces":[],"status":1,"bridge":null,"delegation":null,'
        f'"hostProcessId":1,"hostStartTicks":{processes.current.start_ticks},"heartbeatUtc":"2026-12-06T10:00:00Z"' + "}"
    )
    assert json.loads(text)["status"] == 1


@pytest.mark.skipif(sys.platform == "win32", reason="owner-only modes are Unix")
def test_the_file_is_readable_by_its_owner_only(folder: Path, processes: FakeProcesses, clock: Clock) -> None:
    registry = _registry(folder, processes, clock)

    with registry.register(AgentPresence(agent="a"), auto_heartbeat=False):
        mode = stat.S_IMODE(next(folder.iterdir()).stat().st_mode)

    assert mode == 0o600


def test_the_heartbeat_interval_is_a_third_of_the_stale_time(folder: Path, processes: FakeProcesses, clock: Clock) -> None:
    assert _registry(folder, processes, clock).heartbeat_interval == timedelta(seconds=40)
    assert _registry(folder, processes, clock, stale=timedelta(seconds=9)).heartbeat_interval == timedelta(seconds=3)


def test_a_registration_renews_itself_until_it_is_closed(folder: Path, processes: FakeProcesses) -> None:
    registry = DeviceAgentRegistry(folder, processes, timedelta(seconds=0.3))  # a beat every 0.1 s, on the real clock
    agent = registry.register(AgentPresence(agent="alive"))
    first = agent.current.heartbeat_utc

    deadline = time.monotonic() + 5
    while agent.current.heartbeat_utc == first and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.5)  # longer than the stale time: only the beats keep the entry in the list

    assert agent.current.heartbeat_utc > first
    assert [e.agent for e in registry.list()] == ["alive"]
    agent.close()
    time.sleep(0.3)
    assert list(folder.iterdir()) == []  # no beat writes the file again


def test_the_default_folder_is_agents_in_the_data_root(tmp_path: Path, processes: FakeProcesses) -> None:
    with paths.use_root_for_tests(tmp_path / "root"):
        registry = DeviceAgentRegistry(processes=processes)

        with registry.register(AgentPresence(agent="a"), auto_heartbeat=False):
            names = os.listdir(os.path.join(paths.data_root(), "agents"))

    assert names == ["a-1--.json"]


def test_the_real_processes_are_the_default(tmp_path: Path) -> None:
    registry = DeviceAgentRegistry(tmp_path / "agents")

    with registry.register(AgentPresence(agent="real"), auto_heartbeat=False) as agent:
        assert agent.current.host_process_id == os.getpid()
        assert [e.agent for e in registry.list()] == ["real"]


def _write_entry(file: Path, *, agent: str, process_id: int, ticks: int, moment: datetime) -> None:
    file.write_text(
        json.dumps(
            {
                "agent": agent,
                "instance": "",
                "window": None,
                "workspaces": [],
                "status": 0,
                "bridge": None,
                "delegation": None,
                "hostProcessId": process_id,
                "hostStartTicks": ticks,
                "heartbeatUtc": moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        ),
        encoding="utf-8",
    )
