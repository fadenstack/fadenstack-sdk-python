"""The program of a local MCP server as it was when the person added it, and the check made before every start. .NET:
`McpProgramPin`, `McpProgramChange` and `McpProgramPinner` (`Fadenstack.Mcp`). TypeScript has none: a browser reaches MCP
servers over http only and starts no program.

The pin is the full path of the file the command names and that file's SHA-256 and, when the first argument is a file (a
script such as `server.py` or `index.js`), that file's path and SHA-256 too. The SDK checks it before every start
(`compare`): a server whose program is a different file, a changed file or a missing file does not start until the person
says so. OWASP ASVS 5.0 V15 (secure coding and architecture: integrity of what is run) and V13 (configuration). A package
that a runner fetches (`npx @scope/server`) is not a file here and cannot be pinned: only the runner is.

A program that was never pinned (an entry from another app's list) is pinned at its first start, so the first start is trusted
as it is (trust on first use); .NET: `PinUnpinned`. `hash_file` has no limit of size or time, and the file may change between
the check and the start; both are as in .NET (`McpProgramPinner.Hash`).

Python adaptations: a path is a `str`; `windows` says which rules apply (this computer's by default), as .NET's overloads do
for its tests. A file name is compared without regard to case on Windows only, as .NET compares it.
"""

from __future__ import annotations

import hashlib
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from fadenstack.mcp.servers import McpServerRecord

__all__ = [
    "IS_WINDOWS",
    "McpProgramChange",
    "McpProgramPin",
    "compare",
    "hash_file",
    "is_path_rooted",
    "observe",
    "observe_resolved",
    "only_runner_checked",
    "path_of",
    "pin_of",
    "resolve",
    "same_path",
]

IS_WINDOWS: Final = sys.platform == "win32"
"""Whether this computer is Windows. .NET: `McpProgramPinner.IsWindows`."""

_DEFAULT_PATHEXT: Final = ".COM;.EXE;.BAT;.CMD"
_RUNNERS: Final = frozenset(
    {
        "npx",
        "npm",
        "pnpm",
        "pnpx",
        "yarn",
        "bun",
        "bunx",
        "deno",
        "node",
        "uv",
        "uvx",
        "pipx",
        "python",
        "python3",
        "py",
        "docker",
        "podman",
        "dotnet",
        "dnx",
        "java",
    }
)
"""Programs that fetch or start what their arguments name. For these the person is told that only the runner (and a script
among the arguments) is checked, never the package it fetches."""


@dataclass(frozen=True, slots=True, kw_only=True)
class McpProgramPin:
    """The program of a local server as the person added it or last confirmed it: the full path of its file and the file's
    SHA-256, and a script (the first argument, when it is a file) with the same two. The paths name folders, so the pin is
    never sent anywhere whole (the device block of the manifest carries the file name and the hash). .NET: `McpProgramPin`."""

    path: str
    sha256: str
    script_path: str | None = None
    """The first argument, when it is a file. .NET: `ScriptPath`."""
    script_sha256: str | None = None
    pinned_at: datetime
    """When the program was pinned (an aware `datetime` in UTC)."""


class McpProgramChange(StrEnum):
    """What differs between a pinned program and the one the command names now. .NET: `McpProgramChange` (the values are its
    names in lower case, which is how the device's audit log writes them)."""

    NONE = "none"
    """The same files."""
    HASH = "hash"
    """A file has other content than when it was pinned."""
    PATH = "path"
    """The command now names another file (or a script appeared or is another one)."""
    MISSING = "missing"
    """The program or its script is not there."""


def is_path_rooted(path: str, *, windows: bool | None = None) -> bool:
    """Whether a path starts at a root: `/` or `\\` or a drive on Windows, `/` elsewhere. .NET: `Path.IsPathRooted`, which is
    what `os.path.isabs` is not on Windows (`\\folder` is rooted for .NET)."""
    on_windows = IS_WINDOWS if windows is None else windows
    if path == "":
        return False
    if on_windows:
        return path[0] in "/\\" or (len(path) >= 2 and path[1] == ":" and path[0].isalpha())
    return path[0] == "/"


def same_path(a: str | None, b: str | None, *, windows: bool | None = None) -> bool:
    """Whether the file names are the same (no case on Windows). .NET: `McpProgramPin.SamePath`."""
    if a is None or b is None:
        return a is b
    if IS_WINDOWS if windows is None else windows:
        return a.lower() == b.lower()
    return a == b


def hash_file(file: str) -> str | None:
    """The SHA-256 of a file in lower case hex; None when it cannot be read (it is not there, it is a folder, no access). The
    file is opened for reading only, others may keep writing to it. .NET: `McpProgramPinner.Hash`."""
    digest = hashlib.sha256()
    try:
        with open(file, "rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def _absolute(path: str, working_folder: str | None) -> str | None:
    """A relative name is the working folder's (the program starts there), else the app's."""
    try:
        rooted = working_folder is not None and working_folder.strip() != "" and is_path_rooted(working_folder)
        folder = working_folder if rooted else None
        return os.path.abspath(path if folder is None or is_path_rooted(path) else os.path.join(folder, path))
    except (ValueError, OSError):
        return None


def _extension(path: str) -> str:
    """The extension as .NET's `Path.GetExtension` has it: from the last dot of the last part, none when the dot ends it."""
    name = path[max(path.rfind("/"), path.rfind("\\")) + 1 :]
    dot = name.rfind(".")
    return name[dot:] if 0 <= dot < len(name) - 1 else ""


def _extensions(path_ext: str | None) -> list[str]:
    parts = (_DEFAULT_PATHEXT if path_ext is None or path_ext.strip() == "" else path_ext).split(";")
    return [e.strip() for e in parts if len(e.strip()) > 1 and e.strip()[0] == "."]


def _first_file(candidate: str, extensions: Sequence[str], *, windows: bool) -> str | None:
    if windows:
        # A name that already ends in an extension of PATHEXT is that file; otherwise each extension is tried, then the bare name.
        ext = _extension(candidate)
        if ext != "" and ext.lower() in (e.lower() for e in extensions) and os.path.isfile(candidate):
            return candidate
        for added in extensions:
            if os.path.isfile(candidate + added):
                return candidate + added
    return candidate if os.path.isfile(candidate) else None


def resolve(
    command: str,
    working_folder: str | None,
    path_variable: str | None,
    *,
    path_ext: str | None = None,
    windows: bool | None = None,
) -> str | None:
    """The full path of the file `command` starts, the way the host starts it: a command with a folder in it is that file (a
    relative one from the working folder, else from the app's), any other is looked for in the folders of the path
    (`path_variable`, else this computer's `PATH`), and on Windows with the extensions of `PATHEXT` when the name has none
    that exists. None when there is no such file. The one resolution of a start: the policy, the pin and the process all use
    its result; a bare name is never looked for in the working folder. .NET: `McpProgramPinner.Resolve`."""
    if command.strip() == "":
        return None
    on_windows = IS_WINDOWS if windows is None else windows
    path = path_variable if path_variable is not None else os.environ.get("PATH")
    ext = (path_ext if path_ext is not None else os.environ.get("PATHEXT")) if on_windows else None
    extensions = _extensions(ext) if on_windows else []
    if "/" in command or "\\" in command or is_path_rooted(command):
        full = _absolute(command, working_folder)
        return None if full is None else _first_file(full, extensions, windows=on_windows)
    for folder in (path or "").split(";" if IS_WINDOWS else ":"):
        trimmed = folder.strip().strip('"')
        if trimmed == "":
            continue
        try:
            found = _first_file(os.path.abspath(os.path.join(trimmed, command)), extensions, windows=on_windows)
        except (ValueError, OSError):
            continue  # a folder of the path that is no folder name
        if found is not None:
            return found
    return None


def observe_resolved(
    program: str | None, arguments: Sequence[str], working_folder: str | None, now: datetime | None = None
) -> McpProgramPin | None:
    """The pin of a program that was already resolved (None: it was not found). The start and the pin use one resolution, so
    the file that is hashed is the file that starts. .NET: `McpProgramPinner.ObserveResolved`."""
    sha = hash_file(program) if program is not None else None
    if program is None or sha is None:
        return None
    script: str | None = None
    script_sha: str | None = None
    if len(arguments) > 0 and arguments[0] != "":
        candidate = _absolute(arguments[0], working_folder)
        if candidate is not None and os.path.isfile(candidate):
            script = candidate
            script_sha = hash_file(candidate)
            if script_sha is None:
                return None  # a script that cannot be read is no script to trust
    return McpProgramPin(
        path=program,
        sha256=sha,
        script_path=script,
        script_sha256=script_sha,
        pinned_at=now if now is not None else datetime.now(UTC),
    )


def observe(
    command: str,
    arguments: Sequence[str],
    working_folder: str | None,
    path_variable: str | None,
    *,
    path_ext: str | None = None,
    windows: bool | None = None,
    now: datetime | None = None,
) -> McpProgramPin | None:
    """The program as the command names it now, in the shape of a pin; None when it cannot be found or read. .NET:
    `McpProgramPinner.Observe`."""
    return observe_resolved(
        resolve(command, working_folder, path_variable, path_ext=path_ext, windows=windows), arguments, working_folder, now
    )


def path_of(environment: Mapping[str, str] | None, *, windows: bool | None = None) -> str | None:
    """The `PATH` in a server's environment, if it sets one (its name compared without regard to case on Windows). .NET:
    `McpProgramPinner.PathOf`."""
    if environment is None:
        return None
    on_windows = IS_WINDOWS if windows is None else windows
    for name, value in environment.items():
        if (name.lower() == "path") if on_windows else (name == "PATH"):
            return value
    return None


def pin_of(entry: McpServerRecord) -> McpProgramPin | None:
    """The pin of a program as it is now; None for an address, and when the command names no file that can be read (it is not
    found on the path, or it is a folder). A `PATH` in the entry's environment is the one searched. .NET:
    `McpProgramPinner.Pin`."""
    if entry.command is None:
        return None
    return observe(entry.command, entry.arguments, entry.working_folder, path_of(entry.environment))


def compare(pin: McpProgramPin, observed: McpProgramPin | None, *, windows: bool | None = None) -> McpProgramChange:
    """What differs between `pin` and `observed` (the program as it is now; None: not found or not readable). The path of the
    program and of a script is checked before its content. .NET: `McpProgramPinner.Compare`."""
    if observed is None:
        return McpProgramChange.MISSING
    if not same_path(pin.path, observed.path, windows=windows):
        return McpProgramChange.PATH
    if (pin.script_path is None) != (observed.script_path is None):
        # The pin had a script that is gone (the first argument is no file now), or a file appeared where there was none.
        return McpProgramChange.MISSING if pin.script_path is not None else McpProgramChange.PATH
    if pin.script_path is not None and not same_path(pin.script_path, observed.script_path, windows=windows):
        return McpProgramChange.PATH
    same_content = pin.sha256 == observed.sha256 and pin.script_sha256 == observed.script_sha256
    return McpProgramChange.NONE if same_content else McpProgramChange.HASH


def only_runner_checked(entry: McpServerRecord) -> bool:
    """The program is a runner that fetches what its arguments name, and no script among them is pinned: the person is told
    that only the runner is checked, because the package it fetches can change. .NET: `McpProgramPinner.OnlyRunnerChecked`."""
    scripted = entry.program_pin is not None and entry.program_pin.script_path is not None
    if entry.command is None or len(entry.arguments) == 0 or scripted:
        return False
    trimmed = entry.command.rstrip("/\\").replace("\\", "/")
    name = trimmed[trimmed.rfind("/") + 1 :]
    dot = name.rfind(".")
    return (name[:dot] if dot > 0 else name).lower() in _RUNNERS
