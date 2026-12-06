"""Fixes of the review of the local programs, module and store side: a turn cancelled while a program is being started stops
it; a list that is nested too deep or too large is unreadable, not a crash; a stored program that breaks the rules is not
started.

PARITY: .NET validates a program only when it is added and passes what the file holds as it is; this SDK checks the rules before
every start (and test), and reads no `servers.dat` over 4 MiB.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from fadenstack.mcp import FileMcpServerStore, McpServerState, McpTestOutcome
from fadenstack.mcp import connection as connection_module
from fadenstack.mcp.errors import McpFailure
from fadenstack.mcp.host import McpHost
from fadenstack.mcp.store import MAX_LIST_BYTES

from .rig import ask, server, standalone
from .stdio_fake import alive, kill_all, read_pid, wait_gone, write_program
from .test_store import FILE, Reversing, write_file


async def test_a_turn_cancelled_during_the_first_tools_list_stops_the_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = write_program(tmp_path / "prog")
    pid_file = tmp_path / "pid"
    rig = standalone()
    await rig.store.save(server("tree", "", command=str(launcher), environment={"FAKE_PID_FILE": str(pid_file)}))
    waiting = asyncio.Event()

    async def never(self: object) -> list[object]:
        waiting.set()
        await asyncio.sleep(3600)
        return []

    monkeypatch.setattr(connection_module.McpConnection, "list_tools", never)
    turn = asyncio.create_task(ask(rig, "hi"))
    await asyncio.wait_for(waiting.wait(), 30)
    pid = await asyncio.to_thread(read_pid, pid_file)
    assert alive(pid)

    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn

    left = wait_gone([pid])
    kill_all(left)
    assert left == []


async def test_a_list_nested_too_deep_is_unreadable_and_never_overwritten_silently(tmp_path: Path) -> None:
    deep = '{"version":1,"servers":' + "[" * 200_000 + "]" * 200_000 + "}"
    write_file(tmp_path, deep)
    store = FileMcpServerStore(tmp_path, Reversing())

    assert await store.list() == []  # no RecursionError
    assert store.unreadable
    await store.save(server("web", "https://mcp.example.com/mcp"))
    assert (tmp_path / (FILE + ".unreadable")).exists()  # kept aside, not lost


async def test_a_list_over_the_size_limit_is_unreadable(tmp_path: Path) -> None:
    write_file(tmp_path, "x" * (MAX_LIST_BYTES + 1))
    store = FileMcpServerStore(tmp_path, Reversing())

    assert await store.list() == []
    assert store.unreadable


def _other_app_entry(**more: Any) -> dict[str, Any]:
    return {"label": "tool", "enabled": True, "command": "x", "arguments": [], "environment": [], "headers": [], **more}


async def _start_with(tmp_path: Path, entry: dict[str, Any], launcher: Path):
    entry["command"] = str(launcher)
    store = FileMcpServerStore(tmp_path / "list", Reversing())
    write_file(tmp_path / "list", {"version": 1, "servers": [entry]})
    rig = standalone()
    rig.module.store = store
    return rig


async def test_a_stored_program_with_a_relative_working_folder_is_not_started(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "prog")
    started = tmp_path / "started"
    entry = _other_app_entry(workingFolder="relative/folder", environment=[{"name": "FAKE_STARTED_FILE", "value": str(started)}])
    rig = await _start_with(tmp_path, entry, launcher)

    await ask(rig, "hi")

    status = rig.module.status_of("tool")
    assert status is not None
    assert (status.state, status.failure) == (McpServerState.FAILED, McpFailure.OTHER)
    assert "folderNotAbsolute" in (status.detail or "")
    assert not started.exists()


async def test_a_stored_program_with_an_argument_that_is_no_text_is_not_started(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "prog")
    started = tmp_path / "started"
    entry = _other_app_entry(arguments=["--ok", 5], environment=[{"name": "FAKE_STARTED_FILE", "value": str(started)}])
    rig = await _start_with(tmp_path, entry, launcher)

    await ask(rig, "hi")

    status = rig.module.status_of("tool")
    assert status is not None
    assert status.state == McpServerState.FAILED
    assert "valueInvalid" in (status.detail or "")
    assert not started.exists()


async def test_a_stored_variable_that_is_no_text_is_not_started_and_the_test_refuses_it(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "prog")
    entry = _other_app_entry(environment=[{"name": "A", "value": 1}])
    rig = await _start_with(tmp_path, entry, launcher)
    assert rig.module.store is not None
    stored = await rig.module.store.get("tool")
    assert stored is not None
    host = McpHost(rig.module)
    agent = await ask(rig, "hi")

    result = await host.test(stored, agent.context)

    assert result.outcome == McpTestOutcome.FAILED
    assert "1" not in (result.error or "").replace("tool", "")
    host.dispose()
