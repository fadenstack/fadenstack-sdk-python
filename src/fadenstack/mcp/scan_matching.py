"""How a scan shows and compares addresses and programs: a short text without anything secret, and the test for "the person
already has this server". .NET: `McpAddresses` (`McpScanMatching.cs`, `Fadenstack.Mcp`). TypeScript has none.

PARITY: .NET reads an address with `System.Uri`; this reads it with `urllib.parse.urlsplit`. Both give the scheme, the lower-case
host, the port (the scheme's default when none is written) and the path; an address either cannot read is "(address)" in a
display and equal to nothing. Dot segments in a path (`/a/../b`) are not resolved here, and a host that is an IPv4 shorthand
(`127.1`) is not known as loopback here.
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from typing import TYPE_CHECKING, Final
from urllib.parse import SplitResult, urlsplit

if TYPE_CHECKING:
    from fadenstack.mcp.servers import McpServerRecord

__all__ = ["display", "same_address", "same_program", "where"]

_LONG_SEGMENT: Final = 20
_MAX_ARGUMENTS: Final = 6
_MAX_ARGUMENT: Final = 40
_SECRET_FLAG: Final = re.compile("token|key|secret|pass|auth|credential|bearer|cookie|session", re.IGNORECASE)
_USER_IN_ADDRESS: Final = re.compile(r"://[^/@\s]*@")
_DEFAULT_PORTS: Final = {"http": 80, "https": 443}


def _parse(url: str) -> tuple[SplitResult, int] | None:
    """The parts of an absolute address and its port (-1 when the scheme has no default and none is written)."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme == "":
        return None
    return parts, port if port is not None else _DEFAULT_PORTS.get(parts.scheme, -1)


def display(url: str) -> str:
    """An address as the scan sheet shows it: scheme, host, port and path, without a user, query or fragment (they carry
    tokens), and a long path segment (often a token) as an ellipsis. .NET: `McpAddresses.Display`."""
    parsed = _parse(url)
    if parsed is None or parsed[0].scheme not in ("http", "https") or parsed[0].hostname is None or parsed[0].hostname == "":
        return "(address)"
    parts, port = parsed
    path = "/".join("…" if len(s) > _LONG_SEGMENT else s for s in (parts.path or "/").split("/"))
    host = parts.hostname or ""
    shown = f"[{host}]" if ":" in host else host
    server = f"{parts.scheme}://{shown}" + (f":{port}" if port != _DEFAULT_PORTS[parts.scheme] else "")
    return server + ("" if path == "/" else path)


def _hidden(argument: str, secrets: list[str]) -> bool:
    return (
        any(s in argument for s in secrets)
        or _USER_IN_ADDRESS.search(argument) is not None
        or ("://" in argument and "?" in argument)
    )


def _cut(argument: str) -> str:
    return argument[:_MAX_ARGUMENT] + "…" if len(argument) > _MAX_ARGUMENT else argument


def _strip(text: str) -> str:
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf"))


def _file_name(command: str) -> str:
    trimmed = command.rstrip("/\\")
    return trimmed[max(trimmed.rfind("/"), trimmed.rfind("\\")) + 1 :]


def where(entry: McpServerRecord) -> str:
    """The program's name and a short, secret-free summary of its arguments, or the address. An argument that holds a value of
    the environment or the headers, a user in an address or a query, or that follows a flag named like a secret, is an
    ellipsis. .NET: `McpAddresses.Where`."""
    if entry.command is None:
        return display(entry.url)
    secrets = [v for v in (*entry.environment.values(), *entry.headers.values()) if len(v) >= 4]
    name = _file_name(entry.command)
    text = [name if name != "" else entry.command]
    hide = False
    for shown, argument in enumerate(entry.arguments):
        if shown == _MAX_ARGUMENTS:
            text.append(" …")
            break
        flag = argument.startswith("-")
        eq = argument.find("=")
        if hide or _hidden(argument, secrets):
            part = "…"
        elif flag and eq > 0:
            part = argument[: eq + 1] + "…" if _SECRET_FLAG.search(argument[:eq]) else _cut(argument)
        else:
            part = _cut(argument)
        hide = flag and eq < 0 and _SECRET_FLAG.search(argument) is not None
        text.append(" " + _strip(part))
    return "".join(text)


def _key(url: str | None) -> str | None:
    if url is None:
        return None
    parsed = _parse(url)
    if parsed is None:
        return None
    parts, port = parsed
    host = (parts.hostname or "").strip("[]")
    loopback = host.lower() == "localhost"
    if not loopback:
        try:
            ip = ipaddress.ip_address(host.split("%", 1)[0])
        except ValueError:
            pass
        else:
            mapped = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else None
            loopback = ip.is_loopback or (mapped is not None and mapped.is_loopback)
    path = (parts.path or "/").rstrip("/")
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme.lower()}|{'loopback' if loopback else host.lower()}|{port}|{path}|{query}"


def same_address(a: str | None, b: str | None) -> bool:
    """The same address: scheme, host (every loopback name is one host), port, path without a trailing slash, query. .NET:
    `McpAddresses.SameAddress`."""
    key = _key(a)
    return key is not None and key == _key(b)


def _program(command: str, *, windows: bool) -> str:
    path = command.strip().replace("\\", "/").rstrip("/")
    if not windows:
        return path
    path = path.lower()
    for extension in (".exe", ".cmd", ".bat"):
        if path.endswith(extension):
            return path[: -len(extension)]
    return path


def same_program(a: McpServerRecord, b: McpServerRecord, *, windows: bool) -> bool:
    """The same program with the same arguments; the program compared by its path, case-insensitive and without `.exe`, `.cmd`
    or `.bat` on Windows. .NET: `McpAddresses.SameProgram`."""
    if a.command is None or b.command is None or len(a.arguments) != len(b.arguments):
        return False
    return _program(a.command, windows=windows) == _program(b.command, windows=windows) and a.arguments == b.arguments
