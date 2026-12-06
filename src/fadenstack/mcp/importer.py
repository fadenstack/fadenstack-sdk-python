"""Reads another program's MCP server list from its file into candidates for the person to tick: Claude Desktop, VS Code, Cursor,
Windsurf, Claude Code, Gemini CLI, LM Studio, and a `.mcp.json` the person picks. .NET: `McpImporter`, `McpImportLocations`,
`McpImportSource`, `McpOs`, `McpSkip`, `McpImportCandidate` and `McpImportResult` (`McpImport.cs`). TypeScript has
none (a browser reads no file). The paste import is `import_config.parse_mcp_config`.

Nothing is copied here: the import sheet adds the ticked ones to the store. Claude Desktop, Cursor and a `.mcp.json` use
`mcpServers`; VS Code uses `servers` with `inputs` (`${input:id}` becomes an empty value and the server is added switched off).
Every candidate arrives off and not reviewed. Skipped, with the reason: addresses that are not on this computer, entries with
nothing to start, entries that break a rule (`validator.validate`). Fields this app does not use are named in a note. Nothing is
started, hashed or looked up.

The values of the enums here are .NET's names (`NothingToStart`, `Unreadable`...): the scan writes them into a finding's detail.

PARITY: .NET reads the file with `System.Text.Json` (comments skipped, trailing commas allowed, nesting up to 32 deep, an object
key that comes twice kept twice); this reads it with Python's `json` after the same comment and comma handling as the paste
import, a nesting deeper than 32 is "Unreadable" as there, and a key that comes twice keeps its last value. A value that is not a
text is kept as its JSON text written compactly (.NET keeps the text as it stands in the file).
"""

from __future__ import annotations

import asyncio
import glob as globbing
import json
import os
import re
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Final, cast

import httpx2

from fadenstack.mcp.import_config import (
    _reject_constant,  # pyright: ignore[reportPrivateUsage]
    _strip_jsonc,  # pyright: ignore[reportPrivateUsage]
    free_label,
    label_from,
)
from fadenstack.mcp.program_pin import is_path_rooted
from fadenstack.mcp.scan_matching import display
from fadenstack.mcp.servers import McpServerRecord, is_loopback_url, record_of
from fadenstack.mcp.validator import validate

__all__ = [
    "McpImportCandidate",
    "McpImportLocations",
    "McpImportNote",
    "McpImportProblem",
    "McpImportResult",
    "McpImportSource",
    "McpImporter",
    "McpOs",
    "McpSkip",
    "McpSkipReason",
    "current_os",
    "source_name",
]


class McpImportSource(StrEnum):
    """The programs the person can import MCP servers from. .NET: `McpImportSource`."""

    CLAUDE_DESKTOP = "ClaudeDesktop"
    VS_CODE = "VsCode"
    CURSOR = "Cursor"
    PROJECT_FILE = "ProjectFile"
    """A `.mcp.json` (or any file of that shape) the person picks."""
    WINDSURF = "Windsurf"
    CLAUDE_CODE = "ClaudeCode"
    GEMINI_CLI = "GeminiCli"
    LM_STUDIO = "LmStudio"


class McpOs(StrEnum):
    """The operating system, as the locations see it. .NET: `McpOs`."""

    WINDOWS = "Windows"
    MAC_OS = "MacOs"
    LINUX = "Linux"


def current_os() -> McpOs:
    """The operating system this runs on. .NET: `McpOsExtensions.Current`."""
    if sys.platform == "win32":
        return McpOs.WINDOWS
    return McpOs.MAC_OS if sys.platform == "darwin" else McpOs.LINUX


def _own_glob(pattern: str) -> list[str]:
    folder = os.path.dirname(pattern)
    if not os.path.isdir(folder):
        return []
    return sorted(p for p in globbing.glob(pattern) if os.path.isdir(p))


class McpImportLocations:
    """Where each program keeps its server list on this computer, per operating system:

    - Claude Desktop: `~/Library/Application Support/Claude/claude_desktop_config.json`, `%APPDATA%\\Claude\\...`,
      `~/.config/Claude/...` (`$XDG_CONFIG_HOME` when it is an absolute path). The Windows Store build keeps it below
      `%LOCALAPPDATA%\\Packages\\Claude_*\\LocalCache\\Roaming\\Claude`, tried second.
    - VS Code: `mcp.json` in the user data folder `Code/User`: `%APPDATA%\\Code\\User`, `~/Library/Application Support/Code/User`,
      `~/.config/Code/User`. A named profile keeps its own file: pick it as a file.
    - Cursor: `~/.cursor/mcp.json`.
    - Windsurf: `~/.codeium/windsurf/mcp_config.json`, then `~/.codeium/mcp_config.json`.
    - Claude Code: `~/.claude.json` (user-scoped servers are its top-level `mcpServers`; local-scope ones sit under `projects` and
      are not read).
    - Gemini CLI: `~/.gemini/settings.json`, key `mcpServers`.
    - LM Studio: `~/.lmstudio/mcp.json`.

    The paths are not read here. `env` and `home` stand in for the process's own (tests give a temporary folder); `glob` lists
    the folders that match a pattern. .NET: `McpImportLocations` and `IMcpImportLocations.PathsOf`."""

    def __init__(
        self,
        os: McpOs,
        env: Callable[[str], str | None],
        home: str,
        glob: Callable[[str], Sequence[str]] | None = None,
    ) -> None:
        self._os = os
        self._env = env
        self._home = home
        self._glob = glob if glob is not None else _own_glob

    @staticmethod
    def for_this_computer(
        os: McpOs | None = None, env: Callable[[str], str | None] | None = None, home: str | None = None
    ) -> McpImportLocations:
        """The locations on this computer; each argument can be given instead (tests, or a host that knows better)."""
        return McpImportLocations(
            os if os is not None else current_os(),
            env if env is not None else _process_env,
            home if home is not None else str(Path.home()),
        )

    def paths_of(self, source: McpImportSource) -> list[str]:
        """The files to try for `source`, best first; none for a file the person picks. .NET: `PathsOf`."""
        join = _join
        home = self._home
        if self._os == McpOs.WINDOWS:
            appdata = self._env("APPDATA")
            roaming = appdata if appdata else join(home, "AppData", "Roaming")
        elif self._os == McpOs.MAC_OS:
            roaming = join(home, "Library", "Application Support")
        else:
            xdg = self._env("XDG_CONFIG_HOME")
            roaming = xdg if xdg and is_path_rooted(xdg) else join(home, ".config")
        match source:
            case McpImportSource.CLAUDE_DESKTOP:
                paths = [join(roaming, "Claude", "claude_desktop_config.json")]
                if self._os == McpOs.WINDOWS:
                    local_app = self._env("LOCALAPPDATA")
                    local = local_app if local_app else join(home, "AppData", "Local")
                    paths.extend(
                        join(p, "LocalCache", "Roaming", "Claude", "claude_desktop_config.json")
                        for p in self._glob(join(local, "Packages", "Claude_*"))
                    )
                return paths
            case McpImportSource.VS_CODE:
                return [join(roaming, "Code", "User", "mcp.json")]
            case McpImportSource.CURSOR:
                return [join(home, ".cursor", "mcp.json")]
            case McpImportSource.WINDSURF:
                return [join(home, ".codeium", "windsurf", "mcp_config.json"), join(home, ".codeium", "mcp_config.json")]
            case McpImportSource.CLAUDE_CODE:
                return [join(home, ".claude.json")]
            case McpImportSource.GEMINI_CLI:
                return [join(home, ".gemini", "settings.json")]
            case McpImportSource.LM_STUDIO:
                return [join(home, ".lmstudio", "mcp.json")]
            case _:
                return []


def _process_env(name: str) -> str | None:
    return os.environ.get(name)


def _join(*parts: str) -> str:
    return os.path.join(*parts)


class McpSkipReason(StrEnum):
    """Why a server of a file was not offered for import; a view turns it into a text. .NET: `McpSkipReason`."""

    NETWORK_SERVER = "NetworkServer"
    """An address beyond this computer: the person types such a server in (another app's file often carries its token in the
    address, and plain http there needs the person's switch, which an import never sets)."""
    NOTHING_TO_START = "NothingToStart"
    """Neither a command nor an address."""
    NOT_UNDERSTOOD = "NotUnderstood"
    """Not an object, or a kind the SDK does not speak."""
    NOT_VALID = "NotValid"
    """The entry breaks a rule (`McpSkip.detail` names the field)."""


class McpImportNote(StrEnum):
    """Something the person should know about a server before they tick it. .NET: `McpImportNote`."""

    NEEDS_VALUE = "NeedsValue"
    """VS Code asks for a value (`${input:...}`) when the server starts; it is empty here and the server stays off."""
    HAS_PLACEHOLDERS = "HasPlaceholders"
    """Other placeholders (`${env:HOME}`, `${workspaceFolder}`) that this app does not expand; they are kept as written."""
    IGNORED_FIELDS = "IgnoredFields"
    """Fields this app does not use were left out (`McpImportCandidate.detail`)."""
    RENAMED = "Renamed"
    """The name was not a valid label and became the entry's label."""
    WAS_OFF = "WasOff"
    """The other program had the server switched off."""


class McpImportProblem(StrEnum):
    """Why a file gave no list. .NET: `McpImportProblem`."""

    NONE = "None"
    NOT_FOUND = "NotFound"
    """The file is not there."""
    UNREADABLE = "Unreadable"
    """It cannot be read or is not JSON."""
    NO_SERVER_LIST = "NoServerList"
    """It is JSON without a server list."""
    TOO_LARGE = "TooLarge"
    """Bigger than a server list can be."""


@dataclass(frozen=True, slots=True)
class McpImportCandidate:
    """A server of a file the person can tick. .NET: `McpImportCandidate`."""

    entry: McpServerRecord
    original_name: str
    notes: tuple[McpImportNote, ...]
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class McpSkip:
    """A server of a file that was left out. `detail`: the field that broke a rule; for `NETWORK_SERVER` the address without
    user, query or fragment. .NET: `McpSkip`."""

    name: str
    reason: McpSkipReason
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class McpImportResult:
    """What a file holds. .NET: `McpImportResult`."""

    source: McpImportSource
    path: str | None
    problem: McpImportProblem
    servers: tuple[McpImportCandidate, ...] = field(default=())
    skipped: tuple[McpSkip, ...] = field(default=())

    @staticmethod
    def failed(source: McpImportSource, path: str | None, problem: McpImportProblem) -> McpImportResult:
        return McpImportResult(source, path, problem)


_MAX_BYTES: Final = 1024 * 1024
_MAX_BYTES_CLAUDE_CODE: Final = 32 * 1024 * 1024
"""Claude Code keeps its whole history and every project's settings in `~/.claude.json`, far bigger than a server list."""
_MAX_DEPTH: Final = 32
_INPUT: Final = re.compile(r"\$\{input:[^}]*\}")
_PLACEHOLDER: Final = re.compile(r"\$\{[^}]*\}")
_KNOWN: Final = frozenset({"type", "command", "args", "env", "cwd", "url", "httpUrl", "serverUrl", "headers", "disabled", "name"})
_ADDRESS_TYPES: Final = frozenset({"http", "sse", "streamable-http", "streamablehttp"})
_UNSUPPORTED_TYPES: Final = frozenset({"ws", "wss", "websocket", "sdk"})

_NAMES: Final = {
    McpImportSource.CLAUDE_DESKTOP: "Claude Desktop",
    McpImportSource.VS_CODE: "VS Code",
    McpImportSource.CURSOR: "Cursor",
    McpImportSource.WINDSURF: "Windsurf",
    McpImportSource.CLAUDE_CODE: "Claude Code",
    McpImportSource.GEMINI_CLI: "Gemini CLI",
    McpImportSource.LM_STUDIO: "LM Studio",
}


def source_name(source: McpImportSource) -> str:
    """The program's name, which is also the entry's origin (`imported_from`). .NET: `McpImporter.Name`."""
    return _NAMES.get(source, ".mcp.json")


def _depth(value: object) -> int:
    """How deeply objects and arrays are nested (a bare value is 0)."""
    deepest = 0
    pending: list[tuple[object, int]] = [(value, 0)]
    while pending:
        item, level = pending.pop()
        if isinstance(item, dict):
            children: Iterable[object] = cast("dict[str, object]", item).values()
        elif isinstance(item, list):
            children = cast("list[object]", item)
        else:
            continue
        deepest = max(deepest, level + 1)
        pending.extend((child, level + 1) for child in children)
    return deepest


def _json_text(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


class McpImporter:
    """Reads other programs' server lists. .NET: `McpImporter`."""

    def __init__(self, locations: McpImportLocations) -> None:
        self._locations = locations

    def find_file(self, source: McpImportSource) -> str | None:
        """The file this computer has for `source`, or None (none there, or a file the person picks). .NET: `FindFile`."""
        return next((p for p in self._locations.paths_of(source) if os.path.isfile(p)), None)

    async def read(self, source: McpImportSource, path: str | None, taken: Iterable[str]) -> McpImportResult:
        """Reads `path` (this computer's own file for the source if not given). `taken`: the labels the person has already, so
        imported ones get free labels. A missing, broken or too large file is a `problem`, not an exception. .NET: `ReadAsync`."""
        return await asyncio.to_thread(self._read_and_parse, source, path, list(taken))

    def _read_and_parse(self, source: McpImportSource, path: str | None, taken: list[str]) -> McpImportResult:
        """The read and the parse in one worker thread, so a file of tens of megabytes never holds the event loop. PARITY: .NET
        reads and parses on the thread of the caller's await."""
        chosen, text, problem = self._load(source, path)
        if text is None:
            return McpImportResult.failed(source, chosen, problem)
        return self.parse(source, chosen, text, taken)

    def _load(self, source: McpImportSource, path: str | None) -> tuple[str | None, str | None, McpImportProblem]:
        """The file and its text, or the problem with it. At most one byte more than the limit is read: a file that grows between
        a size check and the read cannot get past the limit (OWASP ASVS 5.0 V5 file handling)."""
        chosen = path if path is not None else self.find_file(source)
        if chosen is None or not os.path.isfile(chosen):
            return chosen, None, McpImportProblem.NOT_FOUND
        try:
            limit = _MAX_BYTES_CLAUDE_CODE if source == McpImportSource.CLAUDE_CODE else _MAX_BYTES
            with open(chosen, "rb") as stream:
                data = stream.read(limit + 1)
            if len(data) > limit:
                return chosen, None, McpImportProblem.TOO_LARGE
            return chosen, data.decode("utf-8-sig", errors="replace"), McpImportProblem.NONE
        except OSError:
            return chosen, None, McpImportProblem.UNREADABLE

    @staticmethod
    def parse(source: McpImportSource, path: str | None, text: str, taken: Iterable[str]) -> McpImportResult:
        """Parses the text of a file. .NET: `McpImporter.Parse`."""
        try:
            root: object = json.loads(_strip_jsonc(text.removeprefix("\ufeff")), parse_constant=_reject_constant)
        except (ValueError, RecursionError):
            return McpImportResult.failed(source, path, McpImportProblem.UNREADABLE)
        if _depth(root) > _MAX_DEPTH:
            return McpImportResult.failed(source, path, McpImportProblem.UNREADABLE)
        key = "servers" if source == McpImportSource.VS_CODE else "mcpServers"
        servers = cast("dict[str, Any]", root).get(key) if isinstance(root, dict) else None
        if not isinstance(servers, dict):
            return McpImportResult.failed(source, path, McpImportProblem.NO_SERVER_LIST)
        used = set(taken)
        found: list[McpImportCandidate] = []
        skipped: list[McpSkip] = []
        origin = source_name(source)
        for name, value in cast("dict[str, object]", servers).items():
            candidate, skip = _read(name, value, origin, used)
            if skip is not None:
                skipped.append(skip)
            elif candidate is not None:
                used.add(candidate.entry.label)
                found.append(candidate)
        return McpImportResult(source, path, McpImportProblem.NONE, tuple(found), tuple(skipped))


class _Flags:
    """What reading one server's values found."""

    def __init__(self) -> None:
        self.needs_input = False
        self.placeholders = False

    def convert(self, value: object) -> str:
        text = value if isinstance(value, str) else _json_text(value)
        if _INPUT.search(text):
            self.needs_input = True
            text = _INPUT.sub("", text)
        if _PLACEHOLDER.search(text):
            self.placeholders = True
        return text


def _is_local_address(url: str) -> bool:
    try:
        return is_loopback_url(httpx2.URL(url.strip()))
    except httpx2.InvalidURL:
        return False


def _read(name: str, server: object, origin: str, used: set[str]) -> tuple[McpImportCandidate | None, McpSkip | None]:
    if not isinstance(server, dict):
        return None, McpSkip(name, McpSkipReason.NOT_UNDERSTOOD)
    fields = cast("dict[str, object]", server)
    notes: list[McpImportNote] = []
    flags = _Flags()

    def text(field_name: str) -> str | None:
        value = fields.get(field_name)
        return None if value is None else flags.convert(value)

    def pairs(field_name: str) -> dict[str, str]:
        mapping = fields.get(field_name)
        if not isinstance(mapping, dict):
            return {}
        return {k: flags.convert(v) for k, v in cast("dict[str, object]", mapping).items()}

    command = text("command")
    # Gemini CLI: httpUrl is streamable HTTP and url is SSE; Windsurf: serverUrl (url also works there); Claude Code: type + url.
    url = text("httpUrl")
    if url is None:
        url = text("url")
    if url is None:
        url = text("serverUrl")
    type_text = text("type")
    kind = type_text.lower() if type_text is not None else None
    if kind in _UNSUPPORTED_TYPES:
        return None, McpSkip(name, McpSkipReason.NOT_UNDERSTOOD, "type")
    as_address = url is not None and (command is None or kind in _ADDRESS_TYPES)
    if not as_address and (command is None or command.strip() == ""):
        return None, McpSkip(name, McpSkipReason.NOTHING_TO_START)
    # Only servers on this computer arrive (off). A server elsewhere is typed in by the person: another app's file often
    # carries its token in the address, and such servers mostly need OAuth; plain http beyond this computer needs the person's
    # switch, which an import never sets.
    if as_address and (url is None or not _is_local_address(url)):
        return None, McpSkip(name, McpSkipReason.NETWORK_SERVER, display(url or ""))

    label = free_label(label_from(name), used)
    if label != name:
        notes.append(McpImportNote.RENAMED)
    cwd = text("cwd")
    arguments: list[str] = []
    if not as_address:
        raw = fields.get("args")
        arguments = [flags.convert(a) for a in cast("list[object]", raw)] if isinstance(raw, list) else []
    folder = None if as_address or cwd is None or cwd.strip() == "" or not is_path_rooted(cwd) else cwd
    entry = record_of(
        label=label,
        command=None if as_address else (command or "").strip(),
        arguments=arguments,
        working_folder=folder,
        environment={} if as_address else pairs("env"),
        url=(url or "").strip() if as_address else "",
        headers=pairs("headers") if as_address else {},
        imported_from=origin,
        enabled=False,  # an imported server arrives off; the person switches each one on
        reviewed=False,
    )
    if fields.get("disabled") is True:
        notes.append(McpImportNote.WAS_OFF)
    if flags.needs_input:
        notes.append(McpImportNote.NEEDS_VALUE)
    if flags.placeholders:
        notes.append(McpImportNote.HAS_PLACEHOLDERS)
    ignored = [n for n in fields if n not in _KNOWN]
    if ignored:
        notes.append(McpImportNote.IGNORED_FIELDS)
    check = validate(entry, [])
    if not check.is_valid:
        return None, McpSkip(name, McpSkipReason.NOT_VALID, check.field)
    return McpImportCandidate(entry, name, tuple(notes), ", ".join(ignored) if ignored else None), None
