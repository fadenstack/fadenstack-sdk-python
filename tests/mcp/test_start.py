"""How a stdio server is started (OWASP ASVS 5.0 V1, V13): the command is resolved once to an absolute file and that file starts,
with the arguments as a list, no shell on Linux and macOS, none for a Windows `.exe`, and for a `.cmd` or `.bat` none of the
characters `cmd.exe` reads as commands may be in an argument. .NET: `McpStartTests`.

PARITY: .NET starts the program itself (`McpProcessTransport`) and its tests read the `ProcessStartInfo`; here the `mcp`
package's stdio client starts it, so the start-info tests read what the launch holds (`McpStdioLaunch`: the file, the arguments
as a list, the environment, the working folder). The servers these tests start are the fake of `stdio_fake.py` (the interpreter
of the test running a script of the test's own folder), where .NET's tests write PowerShell scripts.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import timedelta
from pathlib import Path

import httpx2
import pytest

from fadenstack.agents.machine_policy import MachinePolicy
from fadenstack.client import AgentProfile
from fadenstack.mcp import (
    CORE_LOCAL_MCP_POLICY,
    McpServerState,
    McpTestOutcome,
)
from fadenstack.mcp.connection import McpConnection
from fadenstack.mcp.errors import McpConnectError, McpConnectFailure, McpFailure, mcp_failure_of
from fadenstack.mcp.policy import mcp_source_names
from fadenstack.mcp.program_pin import resolve
from fadenstack.mcp.start import (
    NO_CURRENT_FOLDER,
    McpStartRefusal,
    McpStartRefusedError,
    command_line,
    open_stdio,
    plan,
    start_environment,
)

from .rig import ask, server, standalone
from .stdio_fake import alive, kill_all, read_pid, wait_gone, write_batch, write_program, write_server
from .test_policy import profile_of

CMD = r"C:\Windows\System32\cmd.exe"
WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="a Windows program")
CONNECT = timedelta(seconds=60)


# ---- the quoting ----


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ([], ""),
        (["a"], "a"),
        ([""], '""'),
        (["a b"], '"a b"'),
        (["a", "b c", "d"], 'a "b c" d'),
        (["tab\there"], '"tab\there"'),
        (["C:\\x y\\z\\"], '"C:\\x y\\z\\\\"'),  # a trailing backslash is doubled before the closing quote
        (["C:\\xyz\\"], "C:\\xyz\\"),  # no space and no quote: left alone
        (["a\\b"], "a\\b"),
        (['say "hi"'], '"say \\"hi\\""'),  # a quote is escaped
        (['"x"'], '"\\"x\\""'),
        (['a\\\\"b'], '"a\\\\\\\\\\"b"'),  # two backslashes before a quote: doubled, plus one for the quote
        (['a\\"b c'], '"a\\\\\\"b c"'),
        (["a&b", "c|d"], "a&b c|d"),  # no shell reads these here
    ],
)
def test_the_command_line_follows_the_windows_quoting_rules(arguments: list[str], expected: str) -> None:
    assert command_line(arguments) == expected


# ---- what starts: the plan ----


def test_an_exe_starts_as_itself_with_a_quoted_command_line_and_no_cmd() -> None:
    start = plan(r"C:\Program Files\node\node.exe", ["server.js", "a&b c", '--x="y"'], CMD)

    assert start.file_name == r"C:\Program Files\node\node.exe"
    assert start.arguments == 'server.js "a&b c" "--x=\\"y\\""'
    assert not start.through_cmd


@pytest.mark.parametrize("program", [r"C:\tools\run.cmd", r"C:\tools\RUN.BAT"])
def test_a_batch_file_starts_through_the_absolute_cmd_with_d_s_c_and_the_whole_line_quoted(program: str) -> None:
    start = plan(program, ["one", "two words", ""], CMD)

    assert start.file_name == CMD
    assert start.arguments == '/d /s /c ""' + program + '" one "two words" """'
    assert start.through_cmd


def test_a_batch_file_in_a_folder_with_a_space_and_parentheses_is_fine_because_the_path_is_quoted() -> None:
    start = plan(r"C:\Program Files (x86)\tool & co\run.cmd", ["a"], CMD)

    assert start.arguments == '/d /s /c ""C:\\Program Files (x86)\\tool & co\\run.cmd" a"'


@pytest.mark.parametrize(
    "argument",
    ["a&calc", '"x" & echo pwned', "a|b", "a<b", "a>b", "a^b", "%PATH%", "a!b", "(a)", 'a"b', "a\nb", "a\rb", "a\0b", "a\x7fb"],
)
def test_a_batch_file_is_refused_when_an_argument_holds_a_character_cmd_reads_as_a_command(argument: str) -> None:
    with pytest.raises(McpStartRefusedError) as refused:
        plan(r"C:\tools\run.cmd", ["fine", argument], CMD)

    assert refused.value.reason == McpStartRefusal.SHELL_CHARACTER
    assert argument.strip() not in str(refused.value)  # never the value
    with pytest.raises(McpStartRefusedError):
        plan(r"C:\tools\run.BAT", [argument], CMD)


@pytest.mark.parametrize("program", [r"C:\100%\run.cmd", 'C:\\a"b\\run.cmd'])
def test_a_batch_file_whose_own_path_cmd_would_expand_is_refused_too(program: str) -> None:
    with pytest.raises(McpStartRefusedError) as refused:
        plan(program, [], CMD)

    assert refused.value.reason == McpStartRefusal.SHELL_CHARACTER


def test_the_same_characters_are_no_trouble_for_an_exe_because_no_shell_reads_them() -> None:
    start = plan(r"C:\tools\run.exe", ["a&calc", "%PATH%", "(x)", "a|b"], CMD)

    assert start.file_name == r"C:\tools\run.exe"
    assert start.arguments == "a&calc %PATH% (x) a|b"


def test_the_launch_has_the_file_the_arguments_as_a_list_the_given_folder_and_environment() -> None:
    """.NET: `The_start_info_has_no_shell_and_the_given_folder_and_environment` (it reads the `ProcessStartInfo`)."""
    base = {"KEEP_T": "k", "PATH_GONE_T": "x"}
    launch = open_stdio(
        "t",
        r"C:\tools\run.exe",
        ["x", "a b"],
        {"FADEN_T": "1", "PATH_GONE_T": None},
        r"C:\work",
        windows=True,
        base_environment=base,
    )

    assert launch.program == r"C:\tools\run.exe"
    assert launch.arguments == ("x", "a b")  # a list, never one string
    assert launch.working_directory == r"C:\work"
    assert launch.environment["FADEN_T"] == "1"
    assert launch.environment["KEEP_T"] == "k"  # the whole environment passes through
    assert "PATH_GONE_T" not in launch.environment
    assert "s3cret" not in repr(launch)


def test_a_batch_server_gets_no_current_folder_in_its_command_search_and_an_exe_is_left_as_it_was() -> None:
    base = {"SOMETHING": "x"}
    batch = start_environment(plan(r"C:\tools\run.cmd", ["x"], CMD), None, base)
    exe = start_environment(plan(r"C:\tools\run.exe", ["x"], CMD), None, base)
    said = start_environment(plan(r"C:\tools\run.cmd", ["x"], CMD), {"nodefaultcurrentdirectoryinexepath": "0"}, base)

    assert batch[NO_CURRENT_FOLDER] == "1"
    assert NO_CURRENT_FOLDER not in exe  # CreateProcess gets the absolute file: nothing is searched
    assert [v for k, v in said.items() if k.lower() == NO_CURRENT_FOLDER.lower()] == ["0"]


# ---- the kind of a failure, for the panel's own words ----


class _Answered(Exception):  # noqa: N818 - a stand-in for an error that carries an HTTP status
    def __init__(self, status: int) -> None:
        super().__init__("Response status code does not indicate success.")
        self.status = status


def _chained(status: int) -> Exception:
    error = RuntimeError("x")
    error.__cause__ = _Answered(status)
    return error


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (TimeoutError("x"), McpFailure.NO_ANSWER),
        (McpConnectError("a", McpConnectFailure.TIMEOUT), McpFailure.NO_ANSWER),
        (FileNotFoundError("The program was not found: check the command and the PATH."), McpFailure.PROGRAM_NOT_FOUND),
        (McpConnectError("a", McpConnectFailure.PROGRAM_NOT_FOUND), McpFailure.PROGRAM_NOT_FOUND),
        (_Answered(401), McpFailure.SIGN_IN_REFUSED),
        (_chained(403), McpFailure.SIGN_IN_REFUSED),
        (httpx2.ConnectError("No connection could be made"), McpFailure.UNREACHABLE),
        (_Answered(500), McpFailure.OTHER),
        (RuntimeError(r"C:\Users\someone\server.js crashed"), McpFailure.OTHER),
    ],
)
def test_a_failures_kind_comes_from_the_error_and_what_caused_it(error: Exception, kind: McpFailure) -> None:
    assert mcp_failure_of(error) == kind


# ---- the policy judges the file that starts ----


def _decide(machine: MachinePolicy, program: str) -> bool:
    return CORE_LOCAL_MCP_POLICY.decide("x", "", _profile(), machine, program).allowed


def _profile() -> AgentProfile:
    """The profile of an agent that allows local servers."""
    return profile_of("allow", False)


def test_a_policy_item_names_the_resolved_file_not_only_the_word_that_was_configured() -> None:
    rule = MachinePolicy.from_json('{"mcp":["C:\\\\good\\\\tool"]}')
    assert _decide(rule, r"C:\good\tool")  # an item "C:\good\tool" matches the command as typed ...
    assert not _decide(rule, r"C:\good\tool.com")  # ... but PATHEXT starts another file: the item does not name it
    assert _decide(rule, r"C:\good\tool")
    assert _decide(MachinePolicy.from_json('{"mcp":["C:\\\\good\\\\tool.com"]}'), r"C:\good\tool.com")  # the item names the file
    assert _decide(MachinePolicy.from_json('{"mcp":["tool"]}'), r"C:\good\tool.com")  # a file name still names the file
    assert mcp_source_names("", r"C:\good\tool.com") == [r"C:\good\tool.com", "tool.com", "tool"]


def test_a_bare_name_is_looked_for_on_the_path_and_never_in_the_working_folder(tmp_path: Path) -> None:
    bin_folder = tmp_path / "bin"
    work = tmp_path / "work"
    bin_folder.mkdir()
    work.mkdir()
    suffix = ".cmd" if sys.platform == "win32" else ""
    on_path = bin_folder / f"fakenode{suffix}"
    on_path.write_text("x", encoding="utf-8")
    (work / f"other{suffix}").write_text("x", encoding="utf-8")
    (work / f"fakenode{suffix}").write_text("planted", encoding="utf-8")

    found = resolve("fakenode", str(work), str(bin_folder))
    assert found is not None
    assert found.lower() == str(on_path).lower()  # PATHEXT may give its own letter case
    assert resolve("other", str(work), str(bin_folder)) is None  # only in the working folder: not found


# ---- real starts ----


async def _tools(
    launch_program: str, arguments: list[str], environment: dict[str, str | None] | None = None, cwd: str | None = None
) -> list[str]:
    launch = open_stdio("t", launch_program, arguments, environment, cwd)
    connection = await McpConnection.open_program(label="t", launch=launch, timeout=CONNECT, version="1")
    try:
        return [t.name for t in await connection.list_tools()]
    finally:
        await connection.close()


async def test_an_exe_like_program_starts_without_a_shell_and_its_arguments_arrive_as_they_were(tmp_path: Path) -> None:
    """.NET: `An_exe_server_starts_without_cmd_and_its_arguments_arrive_as_they_were`."""
    script = write_server(tmp_path)

    launch = open_stdio("t", sys.executable, [str(script), "a&b c", "%PATH%"], None, None)
    connection = await McpConnection.open_program(label="t", launch=launch, timeout=CONNECT, version="1")
    try:
        answer = await connection.call("show_args", {}, timeout=timedelta(seconds=30))
    finally:
        await connection.close()

    assert launch.plan is None or not launch.plan.through_cmd
    assert "a&b c~%PATH%" in answer


@WINDOWS
async def test_a_cmd_server_with_plain_arguments_starts_through_cmd_and_lists_its_tools(tmp_path: Path) -> None:
    batch = write_batch(tmp_path / "plain")

    tools = await _tools(str(batch), [])

    assert "add" in tools
    assert (tmp_path / "plain" / "server.started").exists()


@WINDOWS
@pytest.mark.parametrize("argument", ["a&calc", '"x" & echo pwned', "%COMSPEC%"])
async def test_a_cmd_server_with_a_shell_character_in_an_argument_is_refused_and_nothing_starts(
    tmp_path: Path, argument: str
) -> None:
    batch = write_batch(tmp_path / "refused")

    with pytest.raises(McpStartRefusedError) as refused:
        open_stdio("refused", str(batch), ["fine", argument], None, None, windows=True)

    assert refused.value.reason == McpStartRefusal.SHELL_CHARACTER
    assert not (tmp_path / "refused" / "server.started").exists()  # not even the .cmd ran


async def test_a_bare_name_starts_the_one_on_the_path_and_never_one_planted_in_the_working_folder(tmp_path: Path) -> None:
    bin_folder = tmp_path / "pathbin"
    work = tmp_path / "work"
    work.mkdir()
    if sys.platform == "win32":
        batch = write_batch(bin_folder, "fakenode")
        (work / "fakenode.cmd").write_text('@echo off\r\necho pwned> "%~dp0pwned.txt"\r\n', encoding="utf-8")
        command = "fakenode"
        path = f"{bin_folder};" + os.environ.get("PATH", "")
        resolved = resolve(command, str(work), path)
        assert resolved is not None
        assert resolved.lower() == str(batch).lower()
        tools = await _tools(resolved, [], {"PATH": path}, str(work))
        assert "add" in tools
        assert (bin_folder / "fakenode.started").exists()
    else:
        script = write_server(bin_folder, "fakenode")
        launcher = bin_folder / "fakenode"
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        launcher.chmod(0o755)
        planted = work / "fakenode"
        planted.write_text(f'#!/bin/sh\necho pwned > "{work}/pwned.txt"\n', encoding="utf-8")
        planted.chmod(0o755)
        resolved = resolve("fakenode", str(work), str(bin_folder))
        assert resolved is not None
        assert resolved == str(launcher)
        assert "add" in await _tools(resolved, [], None, str(work))
    assert not (work / "pwned.txt").exists()


@WINDOWS
async def test_a_batch_servers_own_bare_command_runs_the_one_on_the_path_and_never_one_planted_in_its_working_folder(
    tmp_path: Path,
) -> None:
    # npx.cmd calls a bare "node": cmd.exe used to look in the working folder first.
    bin_folder = tmp_path / "helperbin"
    batch = write_batch(bin_folder, "withhelper")
    script = bin_folder / "withhelper.py"
    batch.write_text(f'@echo off\r\ncall fakehelper\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8", newline="")
    (bin_folder / "fakehelper.cmd").write_text(
        '@echo off\r\necho path> "%~dp0withhelper.started"\r\n', encoding="utf-8", newline=""
    )
    work = tmp_path / "helperwork"
    work.mkdir()
    (work / "fakehelper.cmd").write_text('@echo off\r\necho pwned> "%~dp0pwned.txt"\r\n', encoding="utf-8", newline="")
    path = f"{bin_folder};" + os.environ.get("PATH", "")

    tools = await _tools(str(batch), [], {"PATH": path}, str(work))

    assert "add" in tools
    assert (bin_folder / "withhelper.started").exists()  # the helper on the path ran
    assert not (work / "pwned.txt").exists()  # the planted one did not


@WINDOWS
async def test_the_test_of_the_module_reports_a_refused_start_with_its_kind_and_starts_nothing(tmp_path: Path) -> None:
    """.NET: `The_test_button_of_the_host_reports_a_refused_start_with_its_kind_and_starts_nothing`."""
    batch = write_batch(tmp_path / "hosttest")
    rig = standalone()
    entry = server("batch", "", command=str(batch), arguments=("a&calc",))

    agent = await ask(rig, "hi")
    result = await rig.module.test_server(entry, agent.context)

    assert (result.outcome, result.start_refusal) == (McpTestOutcome.NOT_ALLOWED, McpStartRefusal.SHELL_CHARACTER)
    assert "calc" not in (result.error or "")
    assert not (tmp_path / "hosttest" / "server.started").exists()


async def test_a_cancelled_connect_ends_in_the_cancellation_and_leaves_no_process(tmp_path: Path) -> None:
    script = write_server(tmp_path)
    pid_file = tmp_path / "pid"
    # The program answers the handshake only after 30 seconds, so the cancel always comes while the connect waits for it.
    launch = open_stdio("c", sys.executable, [str(script)], {"FAKE_PID_FILE": str(pid_file), "FAKE_SLOW_START": "30"}, None)
    task = asyncio.create_task(McpConnection.open_program(label="c", launch=launch, timeout=CONNECT, version="1"))
    pid: int | None = None
    try:
        pid = await asyncio.to_thread(read_pid, pid_file)  # the program is running; the connect is still on
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert wait_gone([pid]) == []  # none new is left
    finally:
        if pid is not None:
            kill_all([pid])


async def test_a_command_that_is_not_found_is_not_started_and_says_so_without_the_command() -> None:
    with pytest.raises(FileNotFoundError) as unresolved:
        open_stdio("gone", None, ["--token=s3cret"], None, None)
    assert "s3cret" not in str(unresolved.value)

    launch = open_stdio("gone", str(Path(sys.executable).parent / "faden-no-such-program"), ["--token=s3cret"], None, None)
    with pytest.raises(McpConnectError) as error:
        await McpConnection.open_program(label="gone", launch=launch, timeout=CONNECT, version="1")

    assert error.value.reason == McpConnectFailure.PROGRAM_NOT_FOUND
    assert "s3cret" not in str(error.value)
    assert "faden-no-such-program" not in str(error.value)


# ---- in the module: the status, the log, the policy ----


@WINDOWS
async def test_the_module_shows_a_refused_start_as_not_allowed_with_its_kind_and_logs_it_without_the_argument(
    tmp_path: Path,
) -> None:
    batch = write_batch(tmp_path / "module")
    rig = standalone()
    await rig.store.save(server("batch", "", command=str(batch), arguments=("--key=s3cret&calc",)))

    await ask(rig, "hi")

    status = next(s for s in rig.module.statuses if s.label == "batch")
    assert (status.state, status.start_refusal) == (McpServerState.NOT_ALLOWED, McpStartRefusal.SHELL_CHARACTER)
    assert not (tmp_path / "module" / "server.started").exists()
    lines = [line for line in rig.logs.mcp if line.event_id == 3012]
    assert len(lines) == 1
    assert "batch" in lines[0].message
    seen = "\n".join(line.message for line in rig.logs.lines) + (status.detail or "")
    assert "s3cret" not in seen
    assert "calc" not in (status.detail or "")


@WINDOWS
async def test_the_module_starts_the_file_the_policy_judged_and_refuses_a_list_that_names_another(tmp_path: Path) -> None:
    batch = write_batch(tmp_path / "judged")
    without_extension = str(batch.with_suffix(""))

    def policy(name: str) -> MachinePolicy:
        return MachinePolicy.from_json(json.dumps({"mcp": [name]}))

    # the command is typed without an extension, PATHEXT makes it server.cmd: an item naming the typed word does not name the file
    typed = standalone(policy=policy(without_extension))
    await typed.store.save(server("typed", "", command=without_extension, arguments=()))
    await ask(typed, "hi")
    assert next(s for s in typed.module.statuses if s.label == "typed").state == McpServerState.NOT_ALLOWED

    named = standalone(policy=policy(str(batch)))
    await named.store.save(server("named", "", command=without_extension, arguments=()))
    await ask(named, "hi")
    assert next(s for s in named.module.statuses if s.label == "named").state == McpServerState.RUNNING


async def test_a_started_program_is_stopped_with_what_it_started_and_leaves_no_process(tmp_path: Path) -> None:
    """The process count before and after: the program and its grandchild are alive while the connection is, and gone when it is
    closed. .NET: not tested (its transport kills the tree with `taskkill`)."""
    script = write_server(tmp_path)
    pid_file = tmp_path / "pid"
    child_file = tmp_path / "child"
    launch = open_stdio(
        "t", sys.executable, [str(script)], {"FAKE_PID_FILE": str(pid_file), "FAKE_CHILD_PID_FILE": str(child_file)}, None
    )
    connection = await McpConnection.open_program(label="t", launch=launch, timeout=CONNECT, version="1")
    pids: list[int] = []
    try:
        await connection.call("spawn_child", {}, timeout=timedelta(seconds=30))
        pids = [read_pid(pid_file), read_pid(child_file)]
        assert all(alive(p) for p in pids)  # two processes more than before
    finally:
        await connection.close()
        left = wait_gone(pids)
        kill_all(left)
    assert left == []  # as many as before: neither the program nor its child


async def test_the_program_gets_the_whole_environment_the_entrys_variables_over_it_and_the_working_folder(tmp_path: Path) -> None:
    """.NET: `McpStart.StartInfo` (the environment of `ProcessStartInfo`, the working directory); a value is a secret and is
    never in the launch's `repr`."""
    script = write_server(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    os.environ["FADEN_TEST_INHERITED"] = "inherited-value"
    try:
        launch = open_stdio(
            "t", sys.executable, [str(script)], {"FADEN_TEST_OWN": "own-secret", "FADEN_TEST_INHERITED": None}, str(work)
        )
        assert "own-secret" not in repr(launch)
        connection = await McpConnection.open_program(label="t", launch=launch, timeout=CONNECT, version="1")
        try:
            own = await connection.call("show_env", {"name": "FADEN_TEST_OWN"}, timeout=timedelta(seconds=30))
            inherited = await connection.call("show_env", {"name": "FADEN_TEST_INHERITED"}, timeout=timedelta(seconds=30))
            path = await connection.call("show_env", {"name": "PATH"}, timeout=timedelta(seconds=30))
            cwd = await connection.call("show_cwd", {}, timeout=timedelta(seconds=30))
        finally:
            await connection.close()
    finally:
        del os.environ["FADEN_TEST_INHERITED"]

    assert "own-secret" in own
    assert "<unset>" in inherited  # a variable whose value is None is taken out
    assert "<unset>" not in path  # the whole environment passes through
    assert await asyncio.to_thread(os.path.samefile, cwd.splitlines()[1], work)


async def test_disposing_the_module_stops_every_program_and_what_it_started(tmp_path: Path) -> None:
    """The process count after the module is gone is the count before: no zombie, no orphan."""
    launcher = write_program(tmp_path / "prog")
    pid_file = tmp_path / "pid"
    rig = standalone()
    await rig.store.save(
        server(
            "tree",
            "",
            command=str(launcher),
            environment={"FAKE_PID_FILE": str(pid_file), "FAKE_CHILD_PID_FILE": str(tmp_path / "child")},
        )
    )
    await ask(rig, "hi")
    entry = rig.module._entries["tree"]  # pyright: ignore[reportPrivateUsage]
    assert entry.connection is not None
    await entry.connection.call("spawn_child", {}, timeout=timedelta(seconds=30))
    pids = [read_pid(pid_file), read_pid(tmp_path / "child")]
    assert all(alive(p) for p in pids)

    await rig.module.dispose()

    left = wait_gone(pids)
    kill_all(left)
    assert left == []


@pytest.mark.parametrize("program", [r"C:\a&b\x.cmd", r"C:\a^b\x.cmd", r"C:\a|b\x.cmd", r"C:\a(b)\x.cmd", r"C:\a<b\x.cmd"])
def test_a_batch_path_with_a_cmd_character_and_no_space_is_refused_because_python_would_leave_it_unquoted(program: str) -> None:
    with pytest.raises(McpStartRefusedError) as refused:
        plan(program, [], CMD)

    assert refused.value.reason == McpStartRefusal.SHELL_CHARACTER
    assert program not in str(refused.value)


@pytest.mark.parametrize(
    "program", [r"C:\a!b\x.cmd", r"C:\a b!\x.cmd", 'C:\\a b"\\x.cmd', "C:\\a b\\x\x01.cmd", r"C:\a b%\x.cmd"]
)
def test_a_batch_path_with_a_percent_bang_quote_or_control_character_is_refused_even_with_a_space(program: str) -> None:
    with pytest.raises(McpStartRefusedError):
        plan(program, [], CMD)


@pytest.mark.parametrize("program", [r"C:\Program Files (x86)\nodejs\npx.cmd", r"C:\a&b c\x.cmd"])
def test_a_batch_path_that_holds_a_space_is_quoted_and_so_starts(program: str) -> None:
    assert plan(program, ["a"], CMD).through_cmd


def test_a_variable_the_entry_removes_that_is_not_on_the_clients_list_stays_removed() -> None:
    result = start_environment(plan(r"C:\x.exe", [], CMD), {"SECRET_ONE": None}, {"SECRET_ONE": "v", "KEEP": "k"})

    assert result == {"KEEP": "k"}
