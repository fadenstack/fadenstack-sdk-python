"""What an agent tells the server about the device in the manifest's `device` block: the operating system, the app's version,
the plugins and the MCP programs, cut to the server's limits. TypeScript: `@fadenstack/agents` `device.ts`. .NET:
`DeviceReport` (`Fadenstack.Agents`).

Python adaptation: TypeScript reads the browser's `navigator` and Node's `process`; here `OsSource` carries what the
`platform` and `sys` modules say, in Node's words (`win32`, `darwin`, `linux`; `x64`, `arm64`), and a test gives its own.
"""

from __future__ import annotations

import platform
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Literal

from fadenstack.client import DEVICE_LIMITS, SHA256_PATTERN, ManifestDevice, ManifestMcpProgram, ManifestPlugin

__all__ = [
    "DeviceDropReason",
    "DeviceInput",
    "OsSource",
    "build_device",
    "default_os_source",
    "describe_device_os",
    "mcp_program_problem",
    "plugin_problem",
]

# JavaScript's white space (what `trim` takes), not Python's.
_JS_WHITESPACE: Final = "".join(
    chr(c)
    for c in (
        0x09,
        0x0A,
        0x0B,
        0x0C,
        0x0D,
        0x20,
        0xA0,
        0x1680,
        *range(0x2000, 0x200B),
        0x2028,
        0x2029,
        0x202F,
        0x205F,
        0x3000,
        0xFEFF,
    )
)
_CONTROL: Final = re.compile("[" + chr(0) + "-" + chr(0x1F) + chr(0x7F) + "]")


@dataclass(frozen=True, slots=True, kw_only=True)
class OsSource:
    """Where the device's operating system is read from. TypeScript: `OsSource` (the browser's `navigator` and Node's
    `process`); here the `platform` and `sys` modules' data, in Node's vocabulary. Tests give their own; the default is the
    runtime's (`default_os_source`)."""

    platform: str | None = None
    """Node's `process.platform`: `win32`, `darwin`, `linux`."""
    arch: str | None = None
    """Node's `process.arch`: `x64`, `arm64`, `ia32`."""
    os_info: Callable[[], tuple[str, str]] | None = None
    """Node's `os.type()` and `os.release()` (`Windows_NT`, `10.0.26100`); may raise, as where Node cannot say."""


def _node_platform() -> str:
    name = sys.platform
    return name if name in ("win32", "darwin", "cygwin") else re.sub(r"\d+$", "", name)


def _node_arch() -> str:
    machine = platform.machine().lower()
    if machine in ("amd64", "x86_64", "x64"):
        return "x64"
    if machine in ("arm64", "aarch64"):
        return "arm64"
    if machine in ("i386", "i686", "x86"):
        return "ia32"
    if machine in ("arm", "armv7l"):
        return "arm"
    return machine


def _node_os_info() -> tuple[str, str]:
    system = platform.system()
    if system == "Windows":
        return "Windows_NT", platform.version()
    return system, platform.release()


def default_os_source() -> OsSource:
    """The running interpreter's own data, in Node's words."""
    return OsSource(platform=_node_platform(), arch=_node_arch(), os_info=_node_os_info)


def describe_device_os(source: OsSource | None = None) -> str:
    """A short description of the operating system for the manifest's `device.os`, cut to 100 characters, never anything
    else. Where the system can name itself: its type, release and architecture (`Windows_NT 10.0.26100 x64`); where it
    cannot, its platform and architecture. A source that knows nothing gives `unknown`. .NET: the runtime's `OSDescription`
    and architecture.

    PARITY: TypeScript names the operating system as Node does (`Windows_NT 10.0.26100 x64`), and `Browser` where there is no
    runtime data; .NET says `Microsoft Windows 10.0.26100 X64` and `unknown`. Python follows TypeScript's Node wording
    and .NET's `unknown`.
    """
    src = default_os_source() if source is None else source
    if src.platform is None and src.arch is None and src.os_info is None:
        return _cut("unknown", DEVICE_LIMITS.os)
    arch = src.arch or ""
    if src.os_info is not None:
        try:
            os_type, os_release = src.os_info()
        except Exception:  # noqa: S110 - the platform and architecture are the fallback
            pass
        else:
            return _cut(f"{os_type} {os_release} {arch}", DEVICE_LIMITS.os)
    return _cut(f"{'node' if src.platform is None else src.platform} {arch}", DEVICE_LIMITS.os)


class DeviceDropReason(StrEnum):
    """Why an entry is left out of the device block (the log says it, with the kind of entry; never the entry)."""

    NAME_INVALID = "name_invalid"
    VERSION_TOO_LONG = "version_too_long"
    PROGRAM_INVALID = "program_invalid"
    SHA256_INVALID = "sha256_invalid"
    TOO_MANY = "too_many"


def _raw(value: object) -> object:
    return value


def _is_name(value: object) -> bool:
    return isinstance(value, str) and len(value.strip(_JS_WHITESPACE)) > 0 and len(value) <= DEVICE_LIMITS.name


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and SHA256_PATTERN.fullmatch(value.lower()) is not None


def plugin_problem(plugin: ManifestPlugin) -> DeviceDropReason | None:
    """Whether a plugin the app declared fits the server's limits; the reason when it does not. TypeScript:
    `pluginProblem`."""
    if not _is_name(_raw(plugin.name)):
        return DeviceDropReason.NAME_INVALID
    version = _raw(plugin.version)
    if not isinstance(version, str) or len(version) > DEVICE_LIMITS.version:
        return DeviceDropReason.VERSION_TOO_LONG
    if not _is_sha256(_raw(plugin.sha256)):
        return DeviceDropReason.SHA256_INVALID
    return None


def mcp_program_problem(entry: ManifestMcpProgram) -> DeviceDropReason | None:
    """Whether an MCP program entry fits the server's limits; the reason when it does not. TypeScript:
    `mcpProgramProblem`."""
    if not _is_name(_raw(entry.name)):
        return DeviceDropReason.NAME_INVALID
    program = _raw(entry.program)
    if not isinstance(program, str) or len(program) == 0 or len(program) > DEVICE_LIMITS.program:
        return DeviceDropReason.PROGRAM_INVALID
    if not _is_sha256(_raw(entry.sha256)):
        return DeviceDropReason.SHA256_INVALID
    return None


@dataclass(frozen=True, slots=True, kw_only=True)
class DeviceInput:
    """What goes into a manifest's `device`: the sources, before the limits."""

    os: str
    app_version: str | None
    """TypeScript: `appVersion`."""
    plugins: Sequence[ManifestPlugin]
    mcp_programs: Sequence[ManifestMcpProgram] | None = None
    """TypeScript: `mcpPrograms`."""


DropKind = Literal["plugin", "mcp_program"]
"""The kind of entry a drop is told for."""


def build_device(input: DeviceInput, dropped: Callable[[DropKind, DeviceDropReason], None] | None = None) -> ManifestDevice:
    """The device block, cut to the server's limits: the operating system and the app's version cut, each plugin and program
    checked (one that does not fit is left out and `dropped` is told its kind and the reason, never the entry), the SHA-256
    in lower case, at most 100 of each. Nothing else is ever put in: no path, user name, argument or environment value.
    .NET: `DeviceReport.Build`. TypeScript: `buildDevice`."""

    def told(kind: DropKind, reason: DeviceDropReason) -> None:
        if dropped is not None:
            dropped(kind, reason)

    plugins: list[ManifestPlugin] = []
    for p in input.plugins:
        problem = plugin_problem(p)
        if problem is not None:
            told("plugin", problem)
        elif len(plugins) >= DEVICE_LIMITS.entries:
            told("plugin", DeviceDropReason.TOO_MANY)
        else:
            plugins.append(ManifestPlugin(name=p.name, version=p.version, sha256=p.sha256.lower()))
    mcp_programs: list[ManifestMcpProgram] = []
    for m in input.mcp_programs or ():
        problem = mcp_program_problem(m)
        if problem is not None:
            told("mcp_program", problem)
        elif len(mcp_programs) >= DEVICE_LIMITS.entries:
            told("mcp_program", DeviceDropReason.TOO_MANY)
        else:
            mcp_programs.append(ManifestMcpProgram(name=m.name, program=m.program, sha256=m.sha256.lower()))
    return ManifestDevice(
        os=_cut(input.os, DEVICE_LIMITS.os),
        app_version=_cut(input.app_version or "", DEVICE_LIMITS.app_version),
        plugins=plugins,
        mcp_programs=mcp_programs,
    )


def _cut(text: str, max_length: int) -> str:
    """Control characters become spaces, the ends are trimmed, and the text is cut to `max_length` code points."""
    clean = _CONTROL.sub(" ", text).strip(_JS_WHITESPACE)
    return clean[:max_length] if len(clean) > max_length else clean
