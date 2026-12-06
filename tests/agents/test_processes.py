"""The processes of this device, as the device agent registry needs them. No TypeScript test; .NET has no test of
`SystemProcessSource` beside `LiveProcessTests` (two real `PING` processes, Windows only). Here: the snapshot and its ticks,
`is_alive`, and the real process source.

Added for the port: everything here. The check against .NET's own number (`test_the_start_ticks_are_the_ones_net_reports`) asks
Windows PowerShell, which runs .NET, for `Process.StartTime.ToUniversalTime().Ticks` of this process; it runs on Windows where
PowerShell is there. Linux and macOS have no such check yet (see the module docstring of `processes`).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from fadenstack.agents.registry import START_TICKS_TOLERANCE, ProcessSnapshot, SystemProcessSource, is_alive

from .fake_processes import FakeProcesses


def test_a_snapshot_keeps_its_start_as_net_ticks() -> None:
    snapshot = ProcessSnapshot.at(7, "word", datetime(2026, 10, 3, 8, 0, 0, 500000, tzinfo=UTC), 1, "Doc1 - Word")

    assert snapshot.start_ticks == 639_266_112_005_000_000
    assert snapshot.started_utc == datetime(2026, 10, 3, 8, 0, 0, 500000, tzinfo=UTC)
    assert (snapshot.id, snapshot.name, snapshot.session_id, snapshot.window_title) == (7, "word", 1, "Doc1 - Word")
    assert ProcessSnapshot.at(1, "x", datetime(1970, 1, 1, tzinfo=UTC), 1).start_ticks == 621_355_968_000_000_000
    assert ProcessSnapshot.at(1, "x", datetime(1, 1, 1, tzinfo=UTC), 1).start_ticks == 0


def test_a_naive_start_is_utc() -> None:
    assert (
        ProcessSnapshot.at(1, "x", datetime(2026, 1, 1), 1).start_ticks
        == ProcessSnapshot.at(1, "x", datetime(2026, 1, 1, tzinfo=UTC), 1).start_ticks
    )


def test_a_process_is_alive_when_it_runs_and_is_the_same_one() -> None:
    processes = FakeProcesses()
    word = processes.add("word", datetime(2026, 10, 3, 9, 0, 0, tzinfo=UTC), 200)

    assert is_alive(processes, 200, word.start_ticks) is True
    assert is_alive(processes, 200, word.start_ticks + 1, tolerance_ticks=0) is False  # the id is reused by another process
    assert is_alive(processes, 201, word.start_ticks) is False
    processes.kill(200)
    assert is_alive(processes, 200, word.start_ticks) is False


def test_on_linux_start_times_a_coarse_clock_tick_apart_are_one_process_and_a_reused_id_is_not() -> None:
    """Added for the port: .NET counts a Linux start time from a coarse clock, so one process reads a few ms apart in two
    processes (see the module's PARITY note)."""
    processes = FakeProcesses()
    word = processes.add("word", datetime(2026, 10, 3, 9, 0, 0, tzinfo=UTC), 200)
    linux = 10_000_000

    assert is_alive(processes, 200, word.start_ticks - 50_000, tolerance_ticks=linux) is True  # .NET's reading, 5 ms earlier
    assert is_alive(processes, 200, word.start_ticks + linux, tolerance_ticks=linux) is True
    assert is_alive(processes, 200, word.start_ticks - linux - 1, tolerance_ticks=linux) is False  # a process with a reused id
    assert (linux if sys.platform.startswith("linux") else 0) == START_TICKS_TOLERANCE


def test_by_name_gives_the_oldest_first_and_without_regard_to_case() -> None:
    processes = FakeProcesses()
    processes.add("WINWORD", datetime(2026, 10, 3, 10, 0, 0, tzinfo=UTC), 300)
    processes.add("winword", datetime(2026, 10, 3, 9, 0, 0, tzinfo=UTC), 200)

    assert [p.id for p in processes.by_name("WinWord")] == [200, 300]


# ---- the real processes ---------------------------------------------------------------------------------------------------


def test_the_current_process_is_this_one_and_is_alive() -> None:
    source = SystemProcessSource.instance()

    assert SystemProcessSource.instance() is source
    assert source.current.id == os.getpid()
    assert source.current.session_id == source.current_session_id
    assert source.by_id(os.getpid()) is not None
    assert is_alive(source, os.getpid(), source.current.start_ticks) is True
    # A second past what counts as the same start: on Linux each reading of a start time moves with the boot time it is counted
    # from, so one tick past the tolerance can be within it again.
    assert is_alive(source, os.getpid(), source.current.start_ticks + START_TICKS_TOLERANCE + 10_000_000) is False


def test_the_start_of_this_process_is_a_moment_in_the_past() -> None:
    started = SystemProcessSource.instance().current.started_utc

    assert datetime(2020, 1, 1, tzinfo=UTC) < started <= datetime.now(UTC)


def test_a_process_that_does_not_run_is_not_found() -> None:
    assert SystemProcessSource.instance().by_id(2**22 - 3) is None
    assert SystemProcessSource.instance().by_id(0) is None
    assert SystemProcessSource.instance().by_id(-1) is None


@pytest.fixture
def sleeper() -> Iterator[subprocess.Popen[bytes]]:
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL)
    try:
        time.sleep(0.5)
        yield process
    finally:
        process.kill()
        process.wait()


def test_a_running_process_is_found_by_id_and_by_name_and_is_gone_when_it_ends(sleeper: subprocess.Popen[bytes]) -> None:
    source = SystemProcessSource.instance()

    found = source.by_id(sleeper.pid)

    assert found is not None
    assert found.id == sleeper.pid
    assert found.start_ticks >= source.current.start_ticks
    assert found.session_id == source.current_session_id
    # The name the system gives the process: macOS names it after the file that runs, which for a framework build of Python is
    # `Python`, not the `python` link that started it (.NET's `GetProcessesByName` reads the same name).
    assert sleeper.pid in [p.id for p in source.by_name(found.name)]
    ticks = found.start_ticks
    assert is_alive(source, sleeper.pid, ticks) is True

    sleeper.kill()
    sleeper.wait()

    assert is_alive(source, sleeper.pid, ticks) is False


def test_by_name_gives_the_oldest_first(sleeper: subprocess.Popen[bytes]) -> None:
    found = SystemProcessSource.instance().by_id(sleeper.pid)
    assert found is not None
    named = SystemProcessSource.instance().by_name(found.name)

    assert [p.start_ticks for p in named] == sorted(p.start_ticks for p in named)
    assert sleeper.pid in [p.id for p in named]
    assert SystemProcessSource.instance().by_name("no-such-program-faden") == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell runs .NET")
def test_the_start_ticks_are_the_ones_net_reports() -> None:
    powershell = shutil.which("powershell")
    if powershell is None:
        pytest.skip("no Windows PowerShell")
    command = f"(Get-Process -Id {os.getpid()}).StartTime.ToUniversalTime().Ticks"
    try:
        done = subprocess.run(  # noqa: S603
            [powershell, "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.skip("PowerShell did not answer")
    if done.returncode != 0 or not done.stdout.strip().isdigit():
        pytest.skip("PowerShell could not read the process")

    assert SystemProcessSource.instance().current.start_ticks == int(done.stdout.strip())
