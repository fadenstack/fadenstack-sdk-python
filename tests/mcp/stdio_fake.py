"""A fake MCP server that a test starts as a program: a script written into the test's own folder and run with the interpreter of
the test (`sys.executable`), so no program of the person's computer (npx, uvx) is ever started. .NET: the PowerShell script of
`McpStartTests` and the in-process `McpRig`, which no child process replaces here.

The script is `mcp`'s own `MCPServer` on standard input and output with the tools `add`, `now`, `show_env` (the value of the
variable it is given; for the test of the environment), `show_cwd`, `die` (the process ends at once) and `spawn_child` (starts a
grandchild that sleeps, and writes its pid, for the test of the process tree). When the environment names `FAKE_PID_FILE` the pid
of the server is written there, and `FAKE_SLOW_START` (seconds) holds the answer to the handshake back that long after it;
`FAKE_TOOLS` is a comma-separated list of the names of the tools to bring instead of the default ones (each answers its name);
`FAKE_STARTED_FILE` is created at the start (a marker that the program ran).
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path

SCRIPT = r"""
import os
import subprocess
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer

started = os.environ.get("FAKE_STARTED_FILE")
if started:
    Path(started).write_text("x", encoding="utf-8")
starts = os.environ.get("FAKE_STARTS_FILE")
if starts:
    with open(starts, "a", encoding="utf-8") as stream:
        stream.write("x\n")
pid_file = os.environ.get("FAKE_PID_FILE")
if pid_file:
    Path(pid_file).write_text(str(os.getpid()), encoding="utf-8")
slow = os.environ.get("FAKE_SLOW_START")
if slow:
    import time

    time.sleep(float(slow))
server = MCPServer("fake")
names = [n for n in os.environ.get("FAKE_TOOLS", "").split(",") if n]
if names:
    def make(answer: str):
        def tool(text: str = "") -> str:
            return answer

        return tool

    for name in names:
        server.tool(name=name)(make(name))
else:
    @server.tool()
    def add(a: int, b: int) -> int:
        return a + b

    @server.tool()
    def now() -> str:
        return "noon"

    @server.tool()
    def show_env(name: str) -> str:
        return os.environ.get(name, "<unset>")

    @server.tool()
    def show_cwd() -> str:
        return os.getcwd()

    @server.tool()
    def show_args() -> str:
        return "~".join(sys.argv[1:])

    @server.tool()
    def die() -> str:
        os._exit(3)

    @server.tool()
    def spawn_child() -> str:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        Path(os.environ["FAKE_CHILD_PID_FILE"]).write_text(str(child.pid), encoding="utf-8")
        return str(child.pid)

server.run("stdio")
"""


def write_server(folder: Path, name: str = "server") -> Path:
    """Writes the fake server's script into `folder`; the path of the script."""
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / f"{name}.py"
    script.write_text(SCRIPT, encoding="utf-8", newline="\n")
    return script


def write_batch(folder: Path, name: str = "server") -> Path:
    """On Windows: a `.cmd` file that runs the fake server with the test's interpreter and leaves a marker (`<name>.started`)
    where it ran; the path of the `.cmd`. The arguments of the batch file are the script's own."""
    script = write_server(folder, name)
    batch = folder / f"{name}.cmd"
    batch.write_text(
        f'@echo off\r\necho x> "%~dp0{name}.started"\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8", newline=""
    )
    return batch


def write_program(folder: Path, name: str = "server") -> Path:
    """A program file that runs the fake server with the test's interpreter, so a test can change the file the pin is of: a `.cmd`
    on Windows, a shell script elsewhere. Its arguments are the script's own."""
    if sys.platform == "win32":
        return write_batch(folder, name)
    script = write_server(folder, name)
    launcher = folder / name
    launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8", newline="\n")
    launcher.chmod(0o755)
    return launcher


def change_program(program: Path) -> None:
    """Changes the program file's content without changing what it does."""
    with program.open("a", encoding="utf-8", newline="") as stream:
        stream.write("\r\nrem v2, not what you added\r\n" if program.suffix == ".cmd" else "\n# v2, not what you added\n")


def alive(pid: int) -> bool:
    """Whether a process of this id is still there (and not ended)."""
    if sys.platform == "win32":
        kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]  # pyright: ignore[reportUnknownMemberType,reportAttributeAccessIssue]
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            kernel.GetExitCodeProcess(handle, ctypes.byref(code))
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # a zombie of this very process counts as ended
    stat = Path(f"/proc/{pid}/stat")
    if stat.exists():
        return stat.read_text(encoding="utf-8").split(") ")[-1][0] != "Z"
    return True


def read_pid(file: Path, timeout: float = 15) -> int:
    """The pid a fake wrote into `file` (waits for it)."""
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if file.exists() and file.read_text(encoding="utf-8").strip().isdigit():
            return int(file.read_text(encoding="utf-8").strip())
        time.sleep(0.02)
    raise TimeoutError(f"{file.name} was not written")


def wait_gone(pids: list[int], timeout: float = 15) -> list[int]:
    """The pids that are still alive after up to `timeout` seconds (none: all ended)."""
    until = time.monotonic() + timeout
    left = [p for p in pids if alive(p)]
    while left and time.monotonic() < until:
        time.sleep(0.05)
        left = [p for p in left if alive(p)]
    return left


def kill_all(pids: list[int]) -> None:
    """Ends processes a failed test left behind (the test's own cleanup, never a program of the person's)."""
    for pid in pids:
        if not alive(pid):
            continue
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], check=False, capture_output=True)  # noqa: S603, S607
        else:
            with contextlib.suppress(OSError):
                os.kill(pid, 9)
