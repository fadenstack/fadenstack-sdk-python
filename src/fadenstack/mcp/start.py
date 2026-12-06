"""How a stdio server is started. .NET: `McpStart`, `McpStartPlan`, `McpStartRefusal`, `McpStartRefusedException` and
`McpProcessTransport` (`Fadenstack.Mcp`). TypeScript has none: a browser starts no program.

OWASP ASVS 5.0 V1 (injection) and V13 (configuration). The command is resolved to one absolute file first
(`program_pin.resolve`), and that file is what starts, with the arguments as a list: on Linux and macOS no shell is involved,
and on Windows a `.exe` starts with `CreateProcess`. Only a `.cmd` or `.bat` file needs `cmd.exe`; its arguments may then hold
none of the characters `cmd.exe` reads as commands, or the server is not started (`McpStartRefusedError`, before anything
ran).

The process itself is started and stopped by the `mcp` package's stdio client (`mcp.client.stdio.stdio_client`), as .NET starts
the program with its MCP client's stdio transport (and, on Windows, with `McpProcessTransport`, which this package replaces):

- the environment is the whole environment of this process with the entry's variables set over it (.NET: `ProcessStartInfo`
  starts from the whole environment), which the client then merges over its own short list, so nothing is taken out and nothing
  is added but what .NET adds (`NoDefaultCurrentDirectoryInExePath` for a batch file);
- the working folder is the entry's, else this process's;
- the standard error of the program goes to the null device: .NET drains it and keeps nothing ("it could hold secrets"), so no
  size limit is needed;
- stopping closes the program's input, waits two seconds for it to end by itself, then ends the whole process tree (a Job Object
  on Windows, the process group elsewhere), and every wait is bounded, also when the task that waits is cancelled. On Linux and
  macOS the `mcp` client ends the group only when the program does not end by itself; what is still in the group after the
  program ended (a process it started and left running) is ended here the same way: SIGTERM, then SIGKILL after two seconds. A
  process that left the group on purpose (a daemon) is not in it.

The group's id is the process id of the program, which the `mcp` client does not hand out: its start function
(`mcp.client.stdio._create_platform_compatible_process`, a private name) is wrapped once, and the wrapper notes the process for
the `connect` that runs it (a context variable, so other users of the client are not affected). With an `mcp` that has no such
function, nothing is wrapped and the client's own stop is all there is; the tests of the process tree then fail on Linux and
macOS.

PARITY: a variable the entry removes (a None value) comes back when it is on the `mcp` client's own short default list
(`get_default_environment() | env` is built inside `stdio_client`, and its list cannot be changed without private names),
where .NET's `ProcessStartInfo` removes it; that list holds only the system's own variables (`PATH`, the user's folders and
the like, none a secret). Removing any other variable holds.

PARITY: .NET waits three seconds for the program to end by itself, then runs `taskkill /T /F` (Windows) or kills the process;
the `mcp` client waits two seconds and then ends the tree. On Windows a `.cmd` or `.bat` file is started as the file itself,
which Windows runs through `cmd.exe /c`; .NET starts `cmd.exe /d /s /c` itself, and `/d` (no AutoRun commands) is not given
here. A batch file whose own path holds `%`, `!`, a quote or a control character is refused, and so is one with any other
`cmd.exe` character (`& | < > ^ ( )`) when the path has no space or tab (Python then leaves it unquoted); a quoted path (one
under `Program Files (x86)`) starts. .NET quotes the path itself. The check of the arguments, which is what keeps a character
in an argument from being read as a command, is .NET's. The command line of an argument that holds a white space other than a
space or a tab (a line break) is quoted by Python's rules, which quote only for a space or a tab (a control character is
refused for a batch file, and is not a white space for a program otherwise)."""

from __future__ import annotations

import contextlib
import contextvars
import os
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

import anyio
import mcp.client.stdio as mcp_stdio
from mcp.client.stdio import StdioServerParameters, stdio_client

from fadenstack.mcp.errors import McpError
from fadenstack.mcp.program_pin import IS_WINDOWS

if TYPE_CHECKING:
    from anyio.abc import Process
    from mcp.client._transport import TransportStreams

__all__ = [
    "NO_CURRENT_FOLDER",
    "McpStartPlan",
    "McpStartRefusal",
    "McpStartRefusedError",
    "McpStdioLaunch",
    "cmd_path",
    "command_line",
    "has_cmd_character",
    "open_stdio",
    "plan",
    "start_environment",
]

NO_CURRENT_FOLDER: Final = "NoDefaultCurrentDirectoryInExePath"
"""The variable that keeps `cmd.exe` (and `CreateProcess`'s own search) out of the working folder."""

_CMD_CHARACTERS: Final = frozenset('&|<>^%!"()')


class McpStartRefusal(StrEnum):
    """Why a stdio server was not started, before anything ran. A person-facing text belongs to the app (five languages). .NET:
    `McpStartRefusal`."""

    SHELL_CHARACTER = "shellCharacter"
    """The program is a `.cmd` or `.bat` file, which Windows runs only through `cmd.exe`, and an argument (or the file's own path)
    holds a character `cmd.exe` reads as a command: `& | < > ^ % ! " ( )` or a control character."""


class McpStartRefusedError(McpError):
    """A stdio server was refused before its program ran; `reason` says why. The message names no argument. .NET:
    `McpStartRefusedException`."""

    def __init__(self, reason: McpStartRefusal, message: str) -> None:
        super().__init__(message)
        self.reason: McpStartRefusal = reason


@dataclass(frozen=True, slots=True)
class McpStartPlan:
    """What starts: the file and the command line it gets. On Windows a program starts without a shell, except a batch file."""

    file_name: str
    arguments: str
    through_cmd: bool


def _has_control(text: str) -> bool:
    return any(c < " " or c == "\x7f" for c in text)


def has_cmd_character(argument: str) -> bool:
    """Whether `argument` holds a character `cmd.exe` reads as a command, or a control character. .NET:
    `McpStart.HasCmdCharacter`."""
    return any(c in _CMD_CHARACTERS for c in argument) or _has_control(argument)


def _append_argument(line: list[str], argument: str) -> None:
    """An argument that is empty or holds white space or a quote is quoted: the backslashes before a quote (or before the
    closing quote) are doubled, a quote is escaped. This is what `CommandLineToArgvW` and the C runtime read back."""
    line.append(" ")
    if argument != "" and not any(c.isspace() or c == '"' for c in argument):
        line.append(argument)
        return
    line.append('"')
    i = 0
    while i < len(argument):
        c = argument[i]
        i += 1
        if c == "\\":
            slashes = 1
            while i < len(argument) and argument[i] == "\\":
                i += 1
                slashes += 1
            if i == len(argument):
                line.append("\\" * (slashes * 2))
            elif argument[i] == '"':
                line.append("\\" * (slashes * 2 + 1) + '"')
                i += 1
            else:
                line.append("\\" * slashes)
            continue
        if c == '"':
            line.append('\\"')
            continue
        line.append(c)
    line.append('"')


def command_line(arguments: Sequence[str]) -> str:
    """The arguments as one Windows command line (the rules of .NET's `PasteArguments`). .NET: `McpStart.CommandLine`."""
    line: list[str] = []
    for argument in arguments:
        _append_argument(line, argument)
    return "".join(line)[1:]


def plan(program: str, arguments: Sequence[str], cmd: str) -> McpStartPlan:
    """The file and command line that start `program` on Windows: a `.cmd`/`.bat` goes through `cmd` with `/d /s /c`, after the
    check of every argument; anything else starts as itself with a quoted command line. Raises `McpStartRefusedError` for a
    batch file with a character `cmd.exe` would read as a command. .NET: `McpStart.Plan`.

    Here the plan is the check and the choice of environment (`start_environment`): the `mcp` client starts the file itself
    with its arguments as a list, and Windows runs a batch file through `cmd.exe /c` (see the module docstring)."""
    dot = program.rfind(".")
    extension = program[dot:] if dot > max(program.rfind("/"), program.rfind("\\")) else ""
    batch = extension.lower() in (".cmd", ".bat")
    if not batch:
        return McpStartPlan(program, command_line(arguments), through_cmd=False)
    # Inside quotes, cmd.exe still expands %, and a quote ends them: nothing else in a path is read as a command. PARITY: the
    # process is started by the `mcp` client as `[program, *arguments]`, so Python quotes the path only when it holds a space
    # or a tab, and Windows runs the batch file through `cmd.exe /c` with that line: a path with `& | < > ^ ( )` and no space
    # or tab is unquoted there and `cmd.exe` would split it, and `!` is expanded where delayed expansion is on (OWASP ASVS 5.0
    # V1). .NET quotes the path itself and refuses only `%`, a quote and control characters.
    unquoted = " " not in program and "\t" not in program
    if (
        any(c in program for c in '%!"')
        or _has_control(program)
        or (unquoted and any(c in program for c in "&|<>^()"))
        or any(has_cmd_character(a) for a in arguments)
    ):
        raise McpStartRefusedError(
            McpStartRefusal.SHELL_CHARACTER,
            "A .cmd or .bat program runs through cmd.exe, which reads some characters in an argument as commands, "
            "so it was not started.",
        )
    line: list[str] = ['/d /s /c ""', program, '"']
    for argument in arguments:
        _append_argument(line, argument)
    return McpStartPlan(cmd, "".join(line) + '"', through_cmd=True)


def cmd_path() -> str:
    """`cmd.exe` in the system folder, never found through the path or the working folder. .NET: `McpStart.CmdPath`."""
    return os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "cmd.exe")


def _names(environment: Mapping[str, str | None] | None, name: str) -> bool:
    return environment is not None and any(k.lower() == name.lower() for k in environment)


def start_environment(
    start: McpStartPlan,
    environment: Mapping[str, str | None] | None,
    base: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The environment the program starts with: `base` (this process's whole environment) with the entry's variables set over
    it, a variable whose value is None taken out. For a batch file `NoDefaultCurrentDirectoryInExePath=1` is added unless the
    host names it itself or the machine sets it already: `cmd.exe` looks for a bare command in its working folder before the
    path (`npx.cmd` falls back to a bare `node`), so a program planted in the server's working folder would run; with this
    variable it looks only on the path. .NET: `McpStart.StartInfo`'s environment."""
    result = dict(os.environ if base is None else base)
    for name, value in (environment or {}).items():
        if value is None:
            for key in [k for k in result if k.lower() == name.lower()] if IS_WINDOWS else [name]:
                result.pop(key, None)
        else:
            result[name] = value
    if start.through_cmd and not _names(environment, NO_CURRENT_FOLDER) and not _names(result, NO_CURRENT_FOLDER):
        result[NO_CURRENT_FOLDER] = "1"
    return result


@dataclass(frozen=True, slots=True)
class McpStdioLaunch:
    """What `open_stdio` decided: the program to start, its arguments as a list, its environment and its working folder. The
    environment is a secret (it can hold tokens): it is not in `repr`. .NET: the transport `McpStart.Open` returns."""

    label: str
    program: str
    arguments: tuple[str, ...] = field(repr=False)
    environment: Mapping[str, str] = field(repr=False)
    working_directory: str | None = field(repr=False)
    plan: McpStartPlan | None = None
    """The Windows plan (`plan`), for a look at what would start; the program is started as `program`."""

    @asynccontextmanager
    async def connect(self) -> AsyncGenerator[TransportStreams]:
        """Starts the program and gives the streams of its standard input and output; leaving the block stops it and what it
        started (see the module docstring). The program's standard error goes to the null device."""
        parameters = StdioServerParameters(
            command=self.program, args=list(self.arguments), env=dict(self.environment), cwd=self.working_directory
        )
        started: list[Process] = []
        async with contextlib.AsyncExitStack() as stack:
            # The null device, no wait; the stack closes it.
            sink = stack.enter_context(open(os.devnull, "w", encoding="utf-8"))  # noqa: ASYNC230, SIM115
            if _NOTES_STARTS:
                stack.push_async_callback(_end_groups, started)  # after the client's own stop
            token = _STARTED.set(started)
            try:
                streams = await stack.enter_async_context(stdio_client(parameters, errlog=sink))
            finally:
                _STARTED.reset(token)
            yield streams


_STARTED: Final[contextvars.ContextVar[list[Process] | None]] = contextvars.ContextVar("fadenstack_mcp_started", default=None)
"""The processes the `mcp` client starts for the `connect` that is running (Linux and macOS)."""

_START_FUNCTION: Final = "_create_platform_compatible_process"
_WRAPPED: Final = "_fadenstack_notes_starts"


def _note_starts() -> bool:
    """Wraps the `mcp` client's start function once, so that `connect` learns the process (and so the process group) it started.
    False on Windows (the client's Job Object ends the tree) and with an `mcp` that has no such function."""
    if IS_WINDOWS:
        return False
    original: Any = getattr(mcp_stdio, _START_FUNCTION, None)
    if original is None:
        return False
    if getattr(original, _WRAPPED, False):
        return True

    async def noting(*args: Any, **kwargs: Any) -> Any:
        process = await original(*args, **kwargs)
        started = _STARTED.get()
        if started is not None:
            started.append(process)
        return process

    setattr(noting, _WRAPPED, True)
    setattr(mcp_stdio, _START_FUNCTION, noting)
    return True


_NOTES_STARTS: Final = _note_starts()


async def _end_groups(started: list[Process]) -> None:
    """Ends what is left in the process group of each program `connect` started, as the `mcp` client ends a program that does
    not end (`terminate_posix_process_tree`: SIGTERM, then SIGKILL after two seconds). Returns at once when the group is gone.
    Shielded: it runs also when the task that leaves `connect` is cancelled."""
    from mcp.os.posix.utilities import terminate_posix_process_tree  # noqa: PLC0415 - Linux and macOS only

    with anyio.CancelScope(shield=True):
        for process in started:
            await terminate_posix_process_tree(process, 2.0)


def open_stdio(
    label: str,
    program: str | None,
    arguments: Sequence[str],
    environment: Mapping[str, str | None] | None,
    working_directory: str | None,
    *,
    windows: bool | None = None,
    base_environment: Mapping[str, str] | None = None,
) -> McpStdioLaunch:
    """The launch for a stdio server whose program is `program` (an absolute path, as `program_pin.resolve` made it). Raises
    `FileNotFoundError` when it is None (the command was not found), and `McpStartRefusedError` before anything runs for a
    batch file with a character `cmd.exe` would read as a command (Windows). Nothing is started until `connect`. .NET:
    `McpStart.Open`."""
    if program is None:
        raise FileNotFoundError("The program was not found: check the command and the PATH.")
    on_windows = IS_WINDOWS if windows is None else windows
    start = plan(program, arguments, cmd_path()) if on_windows else None
    shaped = start if start is not None else McpStartPlan(program, "", through_cmd=False)
    return McpStdioLaunch(
        label=label,
        program=program,
        arguments=tuple(arguments),
        environment=start_environment(shaped, environment, base_environment),
        working_directory=working_directory,
        plan=start,
    )
