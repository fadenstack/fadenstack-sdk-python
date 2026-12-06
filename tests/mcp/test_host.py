"""The host between the store, the module and the preferences: servers, secrets in logs, roots, tests of a server. .NET:
`McpHostTests`. See `host.py` for what the host here is (and is not) next to .NET's.

PARITY: .NET's tests give the host an in-process server (`McpRig`) and wait for its load; here a program is the fake of
`stdio_fake.py` and the module reads the list at the start of each turn, so a test asks the agent a question (`ask`) where .NET
awaits `UseUserAsync` and `Loaded`. Not portable: `A_running_server_is_told_when_the_readable_folders_change_and_asks_again`
(the client of this module declares no roots capability, so a program is never told the folders).
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from fadenstack.mcp import McpServerState, McpTestOutcome, MemoryMcpServerStore, mcp_module
from fadenstack.mcp.errors import McpFailure
from fadenstack.mcp.host import McpHost, McpRootsSource, roots_from
from fadenstack.mcp.validator import McpProblem
from fadenstack.testing.open_ai_fake import OpenAiFake

from .rig import ask, calls, governed, server, standalone
from .stdio_fake import alive, read_pid, wait_gone, write_program


def program(label: str, command: Path | str, *arguments: str, **more: object):
    return server(label, "", command=str(command), arguments=arguments, **more)


async def test_secrets_of_servers_that_do_not_start_are_in_no_log_no_status_and_no_test_result(tmp_path: Path) -> None:
    entry = program("tool", tmp_path / "no-such-program-0123456789ab", "--token=s3cret-arg")
    address = server("web", "http://127.0.0.1:1/mcp")
    rig = standalone()
    await rig.store.save(entry)
    await rig.store.save(address)
    host = McpHost(rig.module)

    agent = await ask(rig, "hi")
    tested = await host.test(entry, agent.context)

    rows = await host.rows()
    seen = "\n".join(line.message for line in rig.logs.lines)
    seen += "\n" + "\n".join(str(r.status.detail if r.status else "") for r in rows) + "\n" + str(tested.error)
    seen += "\n" + "\n".join(repr(r) for r in rows) + "\n" + "\n".join(repr(r.entry) for r in rows)
    assert all(r.state == McpServerState.FAILED for r in rows)
    assert tested.outcome == McpTestOutcome.FAILED
    assert "s3cret" not in seen
    assert rig.logs.lines
    host.dispose()


async def test_a_program_that_is_not_found_is_a_failure_of_its_own_kind(tmp_path: Path) -> None:
    rig = standalone()
    await rig.store.save(program("tool", tmp_path / "no-such-program-0123456789ab"))

    await ask(rig, "hi")

    status = rig.module.status_of("tool")
    assert status is not None
    assert (status.state, status.failure) == (McpServerState.FAILED, McpFailure.PROGRAM_NOT_FOUND)


async def test_a_test_starts_nothing_where_the_policy_does_not_allow_local_servers(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "prog")
    started = tmp_path / "started"
    rig = standalone()
    host = McpHost(rig.module)

    result = await host.test(program("x", launcher, environment={"FAKE_STARTS_FILE": str(started)}), None)

    assert result.outcome == McpTestOutcome.NOT_ALLOWED
    assert not started.exists()
    host.dispose()


async def test_a_test_lists_the_servers_tools_and_stops_it(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "prog")
    started = tmp_path / "starts"
    pid_file = tmp_path / "pid"
    rig = standalone()
    host = McpHost(rig.module)
    agent = await ask(rig, "hi")

    result = await host.test(
        program("x", launcher, environment={"FAKE_STARTS_FILE": str(started), "FAKE_PID_FILE": str(pid_file)}), agent.context
    )

    assert result.outcome == McpTestOutcome.STARTED
    assert sorted(result.tools)[:2] == ["add", "die"]
    assert {"add", "now"} <= set(result.tools)
    assert started.read_text(encoding="utf-8").count("x") == 1
    assert wait_gone([read_pid(pid_file)]) == []  # the test stops the program
    host.dispose()


async def test_the_signed_in_users_servers_join_the_module_switch_and_leave_with_the_store(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "prog")
    rig = standalone()
    await rig.store.save(program("alpha", launcher))
    await rig.store.save(program("beta", launcher, enabled=False))
    rig.fake.answers.append(OpenAiFake.text("One."))
    rig.fake.answers.append(OpenAiFake.text("Two."))
    host = McpHost(rig.module)
    changed: list[int] = []
    host.on_changed(lambda: changed.append(1))

    await ask(rig, "first")

    assert [r.state for r in await host.rows()] == [McpServerState.RUNNING, McpServerState.OFF]
    assert "find_tool" in calls(rig.fake)[0].tools

    await host.set_enabled("alpha", False)
    await ask(rig, "second")
    rows = await host.rows()
    assert rows[0].state == McpServerState.OFF
    alpha = await rig.store.get("alpha")
    assert alpha is not None
    assert not alpha.enabled
    assert "find_tool" not in calls(rig.fake)[1].tools
    assert changed

    await host.remove("beta")
    assert [r.label for r in await host.rows()] == ["alpha"]
    host.dispose()


async def test_adding_a_plain_http_server_beyond_this_computer_with_a_header_is_refused_and_nothing_is_stored_or_started() -> (
    None
):
    rig = standalone()
    host = McpHost(rig.module)

    check = await host.add(server("lan", "http://192.168.1.2/mcp", headers={"Authorization": "Bearer x"}))

    assert check.problem == McpProblem.PLAIN_HTTP_WITH_HEADERS
    assert await host.rows() == []
    host.dispose()


async def test_adding_a_program_checks_the_entry_as_the_validator_does_and_pins_it(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "prog")
    rig = standalone()
    host = McpHost(rig.module)

    assert (await host.add(program("tool", ""))).problem == McpProblem.COMMAND_MISSING
    assert (await host.add(program("tool", launcher, working_folder="relative/folder"))).problem == McpProblem.FOLDER_NOT_ABSOLUTE
    assert (await host.add(program("tool", launcher, environment={"bad name": "x"}))).problem == McpProblem.NAME_INVALID
    assert await host.rows() == []

    assert (await host.add(program("tool", launcher))).is_valid
    assert (await host.add(program("tool", launcher))).problem == McpProblem.LABEL_TAKEN
    [row] = await host.rows()
    assert row.entry.program_pin is not None
    assert row.entry.is_program
    host.dispose()


async def test_updating_a_program_keeps_its_pin_unless_the_program_changed(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "prog")
    other = write_program(tmp_path / "other")
    rig = standalone()
    host = McpHost(rig.module)
    await host.add(program("tool", launcher))
    before = (await rig.store.get("tool")).program_pin  # type: ignore[union-attr]  # pyright: ignore[reportOptionalMemberAccess]

    saved = await rig.store.get("tool")
    assert saved is not None
    assert (await host.update("tool", replace(saved, trusted=True))).is_valid
    kept = await rig.store.get("tool")
    assert kept is not None
    assert kept.program_pin == before

    assert (await host.update("tool", program("tool", other))).is_valid
    moved = await rig.store.get("tool")
    assert moved is not None
    assert moved.program_pin is not None
    assert moved.program_pin.path != (before.path if before else None)
    assert (await host.update("missing", program("missing", launcher))).problem == McpProblem.LABEL_MISSING
    host.dispose()


def test_the_readable_folders_are_the_roots_as_file_uris_and_follow_the_setting(tmp_path: Path) -> None:
    items: list[str] = []
    source = McpRootsSource(lambda: list(items))
    rig = standalone()
    host = McpHost(rig.module, roots=source)
    assert host.current_roots() == []
    offers = tmp_path / "Offers"
    invoices = tmp_path / "My Invoices"

    items[:] = [str(offers), str(invoices)]
    source.raise_changed()
    roots = host.current_roots()

    assert [r.name for r in roots] == ["Offers", "My Invoices"]
    assert all(r.uri.startswith("file:///") for r in roots)
    assert roots[1].uri.endswith("/My%20Invoices")
    assert roots[0].uri == offers.resolve().as_uri() or roots[0].uri.lower() == offers.resolve().as_uri().lower()
    items[:] = [str(invoices)]
    assert [r.name for r in host.current_roots()] == ["My Invoices"]
    assert roots_from([]) == []
    host.dispose()


async def test_the_launch_of_an_entry_uses_lists_not_a_shell_string_and_the_entrys_timeout(tmp_path: Path) -> None:
    """.NET: `The_sdk_server_of_an_entry_uses_lists_not_a_shell_string_and_the_entrys_timeout`."""

    script = tmp_path / "server.js"
    script.write_text("x", encoding="utf-8")
    entry = program("p", sys.executable, str(script), "--token=abc", call_timeout=timedelta(seconds=30))

    launch = McpHost.launch_of(entry)

    assert (launch.program, launch.arguments) == (sys.executable, (str(script), "--token=abc"))
    assert entry.call_timeout == timedelta(seconds=30)
    assert server("web", "http://127.0.0.1:8123/mcp").command is None


async def test_a_governed_server_is_told_the_command_of_a_program_and_never_its_arguments(tmp_path: Path) -> None:
    """.NET: `LocalMcpModule.ReportAttachedAsync` (`Command`, no `Url` for a program)."""
    launcher = write_program(tmp_path / "prog")
    store = MemoryMcpServerStore()
    await store.save(program("files", launcher, "--token=s3cret-arg"))
    module = mcp_module(store=store)
    gateway, agent = await governed({"local_mcp_mode": "allow"}, module)
    try:
        await (await agent.start_session()).send("Hi")
    finally:
        await agent.dispose()

    sent = [e for e in gateway.reported if e.get("type") == "local_mcp.attached"]
    assert len(sent) == 1
    assert (sent[0]["label"], sent[0]["command"], sent[0].get("url")) == ("files", str(launcher), None)
    assert "add" in sent[0]["tools"]
    assert "s3cret" not in json.dumps(gateway.reported)


async def test_a_program_that_stopped_is_started_again_with_the_same_limit_and_texts(tmp_path: Path) -> None:
    """.NET: `LocalMcpModule.RestartAsync` (`MaxReconnects` 3, "The server stopped.", "Stopped after {n} restarts. ...")."""
    launcher = write_program(tmp_path / "prog")
    starts = tmp_path / "starts"
    pids: list[int] = []
    rig = standalone(mcp={"connect_timeout": timedelta(seconds=60)})
    rig.module.reconnect_delay = timedelta(0)
    await rig.store.save(
        program("crashy", launcher, environment={"FAKE_STARTS_FILE": str(starts), "FAKE_PID_FILE": str(tmp_path / "pid")})
    )

    await ask(rig, "one")
    pids.append(read_pid(tmp_path / "pid"))
    assert starts.read_text(encoding="utf-8").count("x") == 1

    # the program ends: it is found at the next turn and started again (not counted as a failure of the first start)

    entry = rig.module._entries["crashy"]  # pyright: ignore[reportPrivateUsage]
    assert entry.connection is not None
    await entry.connection.call("die", {}, timeout=timedelta(seconds=10))
    assert wait_gone(pids) == []
    (tmp_path / "pid").unlink()
    await ask(rig, "two")

    status = rig.module.status_of("crashy")
    assert status is not None
    assert status.state == McpServerState.RUNNING
    assert status.reconnects == 1
    assert starts.read_text(encoding="utf-8").count("x") == 2
    assert alive(read_pid(tmp_path / "pid"))
