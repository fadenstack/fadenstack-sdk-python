"""One of the person's HTTP MCP servers, the app's own, and the rules an entry's label, address and headers must keep.
TypeScript: `@fadenstack/mcp` `servers.ts`. .NET: `LocalMcpServer.Http`, `McpServerEntry`, `McpServerValidator`.
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import Final

import httpx2

from fadenstack.client.endpoints.host_scope import AddressScope
from fadenstack.mcp.errors import McpConfigError, McpConfigProblem
from fadenstack.mcp.program_pin import McpProgramPin

__all__ = [
    "DEFAULT_CALL_TIMEOUT",
    "HEADERS_MAX",
    "LABEL_MAX",
    "MAX_CALL_TIMEOUT",
    "URL_MAX",
    "McpAppServer",
    "McpServerRecord",
    "RaisedClass",
    "call_timeout_of",
    "check_server",
    "is_loopback_url",
    "record_of",
    "spelling_scope",
]


class RaisedClass(StrEnum):
    """What the person may raise a tool to: never below what a destructive hint sets (`tool_class_for`). TypeScript: the string
    union `RaisedClass` (same values)."""

    READ = "read"
    WRITE = "write"


@dataclass(frozen=True, slots=True, kw_only=True)
class McpServerRecord:
    """One of the person's HTTP MCP servers, as the module and the store hold it. The header values are secrets (a token): the
    store seals them, the module sends them, and nothing logs or reports them. .NET: `LocalMcpServer.Http` plus the desktop's
    `McpServerEntry`."""

    label: str
    """What the person and the model see it as; unique in the list without regard to case."""
    url: str = field(default="", repr=False)
    """The endpoint: https anywhere; plain http to this computer, or to the local network with `plain_http_in_lan`. Empty for a
    program."""
    command: str | None = None
    """The program a stdio server starts (a file name on the path, or a path); None for an address. .NET: `Command`."""
    arguments: tuple[str, ...] = field(default=(), repr=False)
    """The program's arguments, as a list (never one string handed to a shell)."""
    working_folder: str | None = field(default=None, repr=False)
    """The folder the program starts in (an absolute path), else this process's."""
    environment: Mapping[str, str] = field(default_factory=dict[str, str], repr=False)
    """The program's environment variables, set over this process's. Values are secrets: sealed in the store, never logged."""
    program_pin: McpProgramPin | None = field(default=None, repr=False)
    """The program as the person added or last confirmed it; checked before every start."""
    headers: Mapping[str, str] = field(default_factory=dict[str, str], repr=False)
    """Sent with every request. Not in the record's `repr`: a header value is a secret, and a log line or a traceback must never
    print it (.NET: `McpSecretPair.ToString` masks the value)."""
    enabled: bool = False
    """Whether the server is attached. A server that was imported arrives off."""
    trusted: bool = False
    """The person's word that this server tells the truth about its tools: its `readOnlyHint` then counts. It means nothing in
    governed mode, where only the administrator's list counts."""
    tool_classes: Mapping[str, RaisedClass] = field(default_factory=dict[str, RaisedClass])
    """The person's raise of single tools, by the name the server knows them by; never below a destructive hint. TypeScript:
    `toolClasses`."""
    call_timeout: timedelta | None = None
    """How long one call may take (default 120 seconds, at most 600). TypeScript: `callTimeoutS`."""
    imported_from: str | None = None
    """Where the record came from, when it was imported: `mcpServers` or `servers`. TypeScript: `importedFrom`."""
    reviewed: bool = True
    """False for a server that was imported and that the person has not switched on yet ("not reviewed")."""
    plain_http_in_lan: bool = False
    """The person's switch under Advanced, "Allow plain http on the local network": then plain http may go to a host on the local
    network, never with a header value, and only where the agent and this computer's policy allow it (`check_mcp_plain_http`).
    Off by default; an import never sets it. Set through `McpModule.set_plain_http_in_lan`, which asks for the warning's
    version. TypeScript: `plainHttpInLan`."""

    @property
    def is_program(self) -> bool:
        """The entry starts a program (`command` is set). .NET: `McpServerEntry.IsProgram`."""
        return self.command is not None

    @property
    def where(self) -> str:
        """What a Tools view shows of where it is: the program's file name or the address, never arguments, environment or
        headers. .NET: `McpServerEntry.Where`."""
        if self.command is None:
            return self.url
        name = self.command.rstrip("/\\").replace("\\", "/").rsplit("/", 1)[-1]
        return name if name != "" else self.command


@dataclass(frozen=True, slots=True, kw_only=True)
class McpAppServer:
    """A server an app brings itself (a fixed entry of `McpOptions.servers`): always listed, never stored, on."""

    label: str
    url: str
    headers: Mapping[str, str] | None = field(default=None, repr=False)
    """Not in `repr`: a header value is a secret."""
    trusted: bool = False
    """The app's word that the server's hints are true (standalone only; in governed mode the administrator's list decides)."""
    call_timeout: timedelta | None = None
    """TypeScript: `callTimeoutS`."""


LABEL_MAX: Final = 40
URL_MAX: Final = 2048
HEADERS_MAX: Final = 20
DEFAULT_CALL_TIMEOUT: Final = timedelta(seconds=120)
"""TypeScript: `DEFAULT_CALL_TIMEOUT_S`."""
MAX_CALL_TIMEOUT: Final = timedelta(seconds=600)
"""TypeScript: `MAX_CALL_TIMEOUT_S`."""

# Headers the transport owns: a server entry cannot override them.
_TRANSPORT_HEADERS: Final = frozenset(
    {
        "host",
        "content-length",
        "content-type",
        "accept",
        "connection",
        "transfer-encoding",
        "mcp-session-id",
        "mcp-protocol-version",
        "mcp-method",
        "mcp-name",
        "origin",
        "cookie",
    }
)
_TOKEN: Final = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_SENDABLE: Final = re.compile(r"[\t\x20-\x7e]*")
"""A header value `httpx2` can send: printable ASCII and a tab. It encodes a value as ASCII and the HTTP/1.1 layer refuses any
other control character."""
_IPV4: Final = re.compile(r"[0-9]{1,3}(\.[0-9]{1,3}){3}")
_LOOPBACK_V4: Final = re.compile(r"127(\.[0-9]{1,3}){3}")


def _host_of(url: httpx2.URL) -> str:
    return url.host.removeprefix("[").removesuffix("]").lower()


def is_loopback_url(url: httpx2.URL) -> bool:
    """Whether `url` is on this computer: http or https to `localhost`, 127.0.0.0/8 or `::1`. .NET: `LocalMcpServer.IsLoopback`.
    TypeScript: `isLoopbackUrl`."""
    if url.scheme not in ("http", "https"):
        return False
    host = _host_of(url)
    return (
        host == "localhost"
        or host.endswith(".localhost")
        or _LOOPBACK_V4.fullmatch(host) is not None
        or host in ("::1", "::ffff:127.0.0.1")
    )


def spelling_scope(host: str) -> AddressScope:
    """The scope of a host by how it is written, as TypeScript's `hostScope` sorts it (`check_server` is a plain function and
    does not resolve a name). An address literal is sorted by its range; `localhost` and `*.localhost` are loopback; any other
    name is private only as a single label (`nas`) or when it ends in `.local`, `.lan`, `.home.arpa` or `.internal`.

    PARITY: `fadenstack.client.endpoints.host_scope` follows .NET and resolves names; the checks that run at connect time use
    it (`check_mcp_plain_http`), this one only gates what an entry may be saved as."""
    name = host.strip().lower()
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1]
    name = name.removesuffix(".")
    if _IPV4.fullmatch(name):
        try:
            return _scope_of_address(ipaddress.IPv4Address(name))
        except ValueError:
            return AddressScope.PUBLIC
    if ":" in name:
        try:
            return _scope_of_address(ipaddress.IPv6Address(name.split("%", 1)[0]))
        except ValueError:
            return AddressScope.PUBLIC  # not an address we can read
    if name == "localhost" or name.endswith(".localhost"):
        return AddressScope.LOOPBACK
    if "." not in name:
        return AddressScope.PUBLIC if name == "" else AddressScope.PRIVATE
    private = any(name.endswith(suffix) for suffix in (".local", ".lan", ".home.arpa", ".internal"))
    return AddressScope.PRIVATE if private else AddressScope.PUBLIC


def _scope_of_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> AddressScope:
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return _scope_of_address(address.ipv4_mapped)
        if address == ipaddress.IPv6Address("::1"):
            return AddressScope.LOOPBACK
        first = int(address) >> 112
        if (first & 0xFFC0) == 0xFE80 or (first & 0xFE00) == 0xFC00:
            return AddressScope.PRIVATE
        return AddressScope.PUBLIC
    a, b = address.packed[0], address.packed[1]
    if a == 127:
        return AddressScope.LOOPBACK
    private = a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168) or (a == 169 and b == 254)
    return AddressScope.PRIVATE if private else AddressScope.PUBLIC


def _label_ok(label: str) -> bool:
    """`^[\\p{L}\\p{N}][\\p{L}\\p{N} ._-]*$`."""
    if label == "":
        return False
    letter_or_number = [unicodedata.category(c)[0] in "LN" for c in label]
    return letter_or_number[0] and all(ok or c in " ._-" for ok, c in zip(letter_or_number[1:], label[1:], strict=True))


def check_server(label: str, url: str, headers: Mapping[str, str] | None = None) -> httpx2.URL:
    """Checks a server's label, address and headers; raises `McpConfigError` for the first rule it breaks. The address is https
    anywhere, or plain http: to this computer, or to a host on the local network that is kept and waits for the person's switch
    (whether it may connect is decided when it does, `check_mcp_plain_http`). Plain http beyond this computer never carries a
    header value and never goes to a host outside the local network, which no switch could change. No user name or password in
    it, at most 2,048 characters. .NET: `McpServerValidator`. TypeScript: `checkServer`, which takes one object with the three."""
    if label.strip() == "":
        raise McpConfigError("A server needs a label.", McpConfigProblem.LABEL_MISSING)
    if label != label.strip() or len(label) > LABEL_MAX or not _label_ok(label):
        raise McpConfigError(
            f"A label is letters, digits, space, dot, dash and underscore, at most {LABEL_MAX} characters: '{label[:60]}'.",
            McpConfigProblem.LABEL_INVALID,
        )
    if len(url) > URL_MAX:
        raise McpConfigError(f"The address of '{label}' is missing or too long.", McpConfigProblem.ADDRESS_INVALID)
    try:
        parsed = httpx2.URL(url)
    except httpx2.InvalidURL:
        parsed = None
    if parsed is None or parsed.scheme == "" or (parsed.scheme in ("http", "https") and parsed.host == ""):
        raise McpConfigError(f"The address of '{label}' is not a web address.", McpConfigProblem.ADDRESS_INVALID)
    if parsed.scheme not in ("https", "http"):
        raise McpConfigError(f"The address of '{label}' must be http or https.", McpConfigProblem.ADDRESS_INVALID)
    if parsed.username != "" or parsed.password != "":
        raise McpConfigError(
            f"The address of '{label}' carries a user name or password: put it in a header.", McpConfigProblem.ADDRESS_INVALID
        )
    header_map = headers or {}
    if parsed.scheme == "http" and not is_loopback_url(parsed):
        if len(header_map) > 0:
            raise McpConfigError(
                f"'{label}' sends a header over plain http to another computer: use https.",
                McpConfigProblem.PLAIN_HTTP_WITH_HEADERS,
            )
        if spelling_scope(parsed.host) != AddressScope.PRIVATE:
            raise McpConfigError(
                f"'{label}' uses plain http to an address outside the local network: use https.",
                McpConfigProblem.PLAIN_HTTP_NOT_LOCAL,
            )
    if len(header_map) > HEADERS_MAX:
        raise McpConfigError(f"'{label}' has more than {HEADERS_MAX} headers.", McpConfigProblem.TOO_MANY_HEADERS)
    for name, value in header_map.items():
        if _TOKEN.fullmatch(name) is None:
            raise McpConfigError(f"A header name of '{label}' is not valid.", McpConfigProblem.NAME_INVALID)
        if name.lower() in _TRANSPORT_HEADERS:
            raise McpConfigError(
                f"The header '{name}' of '{label}' is set by the transport and cannot be given.", McpConfigProblem.NAME_INVALID
            )
        # the value is never put in the message: it is a secret
        # PARITY: TypeScript refuses only a line break or NUL here; a browser's `fetch` refuses a value outside Latin-1 when it
        # sends, which would fail the connection with the value in the error. httpx2 encodes a value as ASCII, so a value with
        # any other character (a letter with an accent, an emoji, a control character) is refused here, before it is kept.
        if any(c in value for c in "\r\n\0") or len(value) > 4096 or _SENDABLE.fullmatch(value) is None:
            raise McpConfigError(f"The value of header '{name}' of '{label}' is not valid.", McpConfigProblem.VALUE_INVALID)
    return parsed


def call_timeout_of(timeout: timedelta | None, fallback: timedelta = DEFAULT_CALL_TIMEOUT) -> timedelta:
    """A server's call time limit: the default for none (or one that is not above zero), at most 10 minutes. TypeScript:
    `callTimeoutMs`, which answers milliseconds."""
    chosen = timeout if timeout is not None and timeout > timedelta(0) else fallback
    return min(chosen, MAX_CALL_TIMEOUT)


def record_of(
    *,
    label: str,
    url: str = "",
    headers: Mapping[str, str] | None = None,
    enabled: bool = False,
    trusted: bool = False,
    tool_classes: Mapping[str, RaisedClass] | None = None,
    call_timeout: timedelta | None = None,
    imported_from: str | None = None,
    reviewed: bool = True,
    plain_http_in_lan: bool = False,
    command: str | None = None,
    arguments: Sequence[str] = (),
    working_folder: str | None = None,
    environment: Mapping[str, str] | None = None,
    program_pin: McpProgramPin | None = None,
) -> McpServerRecord:
    """A record with every field present, from a partial one (what the store and the import hand over). The mappings are
    copied."""
    return McpServerRecord(
        label=label,
        url=url,
        command=command,
        arguments=tuple(arguments),
        working_folder=working_folder,
        environment=dict(environment or {}),
        program_pin=program_pin,
        headers=dict(headers or {}),
        enabled=enabled,
        trusted=trusted,
        tool_classes=dict(tool_classes or {}),
        call_timeout=call_timeout,
        imported_from=imported_from,
        reviewed=reviewed,
        plain_http_in_lan=plain_http_in_lan,
    )
