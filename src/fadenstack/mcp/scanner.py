"""Looks for MCP servers on this computer: in the settings of other apps that use MCP, and on loopback ports with an MCP
handshake. Runs only when the person asks; reads and probes, never starts a program, never sends anything off this computer. .NET:
`McpScanner`, `McpScanTimings`, `McpScanOptions`, `McpPortRange`, `McpFinding`, `McpFindingState`, `McpScanApp`, `McpScanResult`,
`McpScanProgress` and `IMcpScanner` (`McpScanner.cs`, `IMcpScanner.cs`, `Fadenstack.Mcp`). TypeScript has none.

Other apps: each one's file is read with the `McpImporter`. This computer: the ports the operating system lists as listening on
loopback or on every address (where it cannot list them, a TCP connect to each port, 127.0.0.1 and ::1), and only such a port gets
an MCP handshake at `/mcp`, `/mcp/`, `/sse` with the `mcp` package's client, without credentials and without following
redirects; a request to any address that is not loopback is refused before it is sent. The scan never starts a program and never
writes a secret's value into a finding's text or the log (findings carry the names; the values travel only inside
`McpFinding.entry`, whose `repr` prints none of them).

OWASP ASVS 5.0 V13 (configuration) and V12 (secure communication): only loopback is talked to, with no credential of any kind.

PARITY:

- .NET lists the listening TCP ports with `IPGlobalProperties`; the standard library has no such call, so
  `listening_endpoints` asks the operating system for its table (`GetExtendedTcpTable` on Windows, `/proc/net/tcp` and `tcp6`
  on Linux, `netstat -an` on macOS and the BSDs, started without a shell, by its absolute path `/usr/sbin/netstat`, and cut
  off after 5 seconds). Where that fails it gives None, and the scan connects.
- .NET's scan messages are logged with no event id; here they are entries of id 0 in the category `Fadenstack.Mcp`, with .NET's
  message texts, so a logger sees them as it sees the others.
- A time limit is the event loop's (`asyncio.timeout`); the person's Cancel is the cancellation of the task that awaits `scan`.
  Every handshake runs in a task of its own whose end is waited for only a short while after it is cancelled, so a silent port
  cannot hold a cancelled scan.
- .NET puts no limit on what a probed port answers; here the answer of one probe is cut off at 1 MiB (`MAX_ANSWER_BYTES`), counted
  in the loopback-only transport, and a port that sends more is treated as no MCP server (OWASP ASVS 5.0 V13, V15).
- `McpScanProgress` is reported by a plain call (a callable the host gives), not posted to a synchronisation context.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import ipaddress
import os
import socket
import struct
import subprocess
import sys
import time
import unicodedata
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Final, Protocol, TypeAlias, cast

import httpx2
from mcp.client.client import Client
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import Implementation

from fadenstack.client.logging import FadenstackLogger, LogLevel, define_log, write_log
from fadenstack.mcp.import_config import free_label, label_from
from fadenstack.mcp.importer import (
    McpImporter,
    McpImportLocations,
    McpImportNote,
    McpImportProblem,
    McpImportSource,
    McpOs,
    McpSkipReason,
    current_os,
    source_name,
)
from fadenstack.mcp.log import MCP_LOG_CATEGORY
from fadenstack.mcp.scan_matching import display, same_address, same_program, where
from fadenstack.mcp.servers import McpServerRecord, record_of

__all__ = [
    "DEFAULT_PORTS",
    "DEFAULT_TIMINGS",
    "MAX_PORTS",
    "THIS_COMPUTER_NAME",
    "McpFinding",
    "McpFindingState",
    "McpPortRange",
    "McpScanApp",
    "McpScanOptions",
    "McpScanProgress",
    "McpScanResult",
    "McpScanTimings",
    "McpScanner",
    "McpScannerProtocol",
    "expand_ports",
    "listening_endpoints",
    "parse_netstat",
    "parse_proc_net_tcp",
    "reachable",
]

MAX_PORTS: Final = 2000
"""The most ports one scan checks, over all ranges together."""
THIS_COMPUTER_NAME: Final = "This computer"
"""The origin of an entry made from a port."""

_PATHS: Final = ("/mcp", "/mcp/", "/sse")
_APPS: Final = (
    McpImportSource.CLAUDE_DESKTOP,
    McpImportSource.VS_CODE,
    McpImportSource.CURSOR,
    McpImportSource.WINDSURF,
    McpImportSource.CLAUDE_CODE,
    McpImportSource.GEMINI_CLI,
    McpImportSource.LM_STUDIO,
)
_CLIENT_NAME: Final = "Fadenstack Desktop scan"
_CLEAN_REMOVED: Final = frozenset({"Cc", "Cf", "Zl", "Zp", "Cn", "Co", "Cs"})

IpAddress: TypeAlias = ipaddress.IPv4Address | ipaddress.IPv6Address
Endpoint: TypeAlias = tuple[IpAddress, int]
"""An address and a port this computer listens on."""

_LOOPBACK_V4: Final = ipaddress.IPv4Address("127.0.0.1")
_LOOPBACK_V6: Final = ipaddress.IPv6Address("::1")
_ANY_V4: Final = ipaddress.IPv4Address("0.0.0.0")  # noqa: S104 - the address a listener on every interface shows
_ANY_V6: Final = ipaddress.IPv6Address("::")


class _ScanLog:
    """The scan's messages: .NET logs them without an event id."""

    HOW: Final = define_log(MCP_LOG_CATEGORY, 0, "ScanPortsHow", LogLevel.INFORMATION, "MCP scan: ports checked {How}")
    APP: Final = define_log(MCP_LOG_CATEGORY, 0, "ScanApp", LogLevel.INFORMATION, "MCP scan: {App} has {Count} servers")
    PORT: Final = define_log(MCP_LOG_CATEGORY, 0, "ScanPortOpen", LogLevel.INFORMATION, "MCP scan: port {Port} is open")
    DONE: Final = define_log(
        MCP_LOG_CATEGORY,
        0,
        "ScanDone",
        LogLevel.INFORMATION,
        "MCP scan: {Apps} apps read, {Ports} ports checked, {Findings} findings{Cut}",
    )


@dataclass(frozen=True, slots=True)
class McpScanTimings:
    """The times a scan keeps to; tests give short ones. `connect`: the longest a TCP connect to a loopback port may take.
    `handshake`: the longest one MCP handshake (negotiating and listing the tools) at one path may take. `total`: the longest
    the whole scan may take; what it found by then is returned. `concurrency`: how many ports are checked at once. .NET:
    `McpScanTimings`."""

    connect: timedelta
    handshake: timedelta
    total: timedelta
    concurrency: int


DEFAULT_TIMINGS: Final = McpScanTimings(timedelta(milliseconds=300), timedelta(seconds=2), timedelta(seconds=30), 128)
"""The limits a scan keeps to unless it is given others. .NET: `McpScanTimings.Default`."""


@dataclass(frozen=True, slots=True)
class McpPortRange:
    """A range of loopback ports to look for MCP servers on, both ends included. .NET: `McpPortRange`."""

    from_port: int
    to_port: int


DEFAULT_PORTS: Final = (McpPortRange(3000, 3999), McpPortRange(8000, 8999))
"""The ports looked at unless the person names others: the ranges local MCP servers use most. .NET: `DefaultPorts`."""


@dataclass(frozen=True, slots=True)
class McpScanOptions:
    """What a scan looks at; the person chooses on the scan sheet. `ports`: None for `DEFAULT_PORTS`. .NET: `McpScanOptions`."""

    other_apps: bool = True
    this_computer: bool = True
    ports: Sequence[McpPortRange] | None = None


class McpFindingState(StrEnum):
    """What the person can do with a finding. .NET: `McpFindingState`."""

    NEW = "New"
    """Not among the person's servers: it can be ticked and added."""
    ALREADY_ADDED = "AlreadyAdded"
    """The person has a server that starts the same program with the same arguments, or has the same address."""
    NETWORK_LATER = "NetworkLater"
    """An address that is not on this computer: online servers are typed in by the person."""
    NEEDS_VALUE = "NeedsValue"
    """It can be added, but a value it needs is empty (VS Code `${input:...}`); it is added switched off."""
    NOT_UNDERSTOOD = "NotUnderstood"
    """The entry could not be read; shown with the reason, not addable."""


@dataclass(frozen=True, slots=True)
class McpFinding:
    """One MCP server a scan found: in another app's settings (`source` set) or answering on a loopback port (`source` None).
    Never carries a secret's value in what a view shows: `secret_names` are names only; the values travel inside `entry`, which
    prints none of them. .NET: `McpFinding`."""

    label: str
    found_in: str
    source: McpImportSource | None
    entry: McpServerRecord | None
    state: McpFindingState
    where: str
    secret_names: tuple[str, ...]
    server_name: str | None = None
    tool_count: int | None = None
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class McpScanApp:
    """One app the scan looked in: whether it is on this computer, and how many servers it had. .NET: `McpScanApp`."""

    source: McpImportSource
    name: str
    installed: bool
    found: int


@dataclass(frozen=True, slots=True)
class McpScanResult:
    """What a scan found. `cut_short`: it hit the time limit, so the findings are those found by then. .NET: `McpScanResult`."""

    apps: tuple[McpScanApp, ...]
    ports_checked: int
    findings: tuple[McpFinding, ...]
    took: timedelta
    cut_short: bool = False


@dataclass(frozen=True, slots=True)
class McpScanProgress:
    """How far a scan is: `done` of `total` steps (apps read, then ports checked). .NET: `McpScanProgress`."""

    done: int
    total: int


def expand_ports(ranges: Sequence[McpPortRange]) -> list[int]:
    """The ports of `ranges`, each once, ascending. Raises `ValueError` (.NET: `ArgumentException`) for a range outside 1-65535 or
    reversed, or more than `MAX_PORTS` ports. .NET: `ExpandPorts`."""
    wanted: set[int] = set()
    for r in ranges:
        if r.from_port < 1 or r.to_port > 65535 or r.from_port > r.to_port:
            raise ValueError(f"A port range must lie within 1 and 65535, from low to high (got {r.from_port}-{r.to_port}).")
        wanted.update(range(r.from_port, r.to_port + 1))
    if len(wanted) > MAX_PORTS:
        raise ValueError(f"A scan looks at {MAX_PORTS} ports at most (got {len(wanted)}).")
    return sorted(wanted)


def reachable(listeners: Iterable[Endpoint], port: int) -> list[IpAddress]:
    """The loopback addresses a listener on `port` can be reached at: 127.0.0.1 for one on 127.0.0.1 or 0.0.0.0, ::1 for one on
    ::1 or :: (a dual-stack socket on :: may take 127.0.0.1 too; the handshake tries both). Empty: nothing listens there. .NET:
    `Reachable`."""
    v4 = False
    v6 = False
    for address, at in listeners:
        if at != port:
            continue
        v4 = v4 or address in (_LOOPBACK_V4, _ANY_V4)
        v6 = v6 or address in (_LOOPBACK_V6, _ANY_V6)
    if v4 and v6:
        return [_LOOPBACK_V4, _LOOPBACK_V6]
    if v4:
        return [_LOOPBACK_V4]
    if v6:
        return [_LOOPBACK_V6, _LOOPBACK_V4]
    return []


# ---- the operating system's table of listeners


def parse_proc_net_tcp(text: str, *, v6: bool) -> list[Endpoint]:
    """The listening sockets of `/proc/net/tcp` (or `tcp6` with `v6`): the lines whose state is 0A."""
    found: list[Endpoint] = []
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 4 or fields[3] != "0A" or ":" not in fields[1]:
            continue
        host, _, port = fields[1].partition(":")
        try:
            if v6:
                raw = b"".join(bytes.fromhex(host[i : i + 8])[::-1] for i in range(0, 32, 8))
                found.append((ipaddress.IPv6Address(raw), int(port, 16)))
            else:
                found.append((ipaddress.IPv4Address(bytes.fromhex(host)[::-1]), int(port, 16)))
        except ValueError:
            continue
    return found


def parse_netstat(text: str) -> list[Endpoint]:
    """The listening sockets of `netstat -an` as macOS and the BSDs print it (`tcp4  0  0  127.0.0.1.3000  *.*  LISTEN`; `*`
    is every address) and as Windows prints it (`TCP  127.0.0.1:3000  0.0.0.0:0  LISTENING`)."""
    found: list[Endpoint] = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 4 or not fields[0].lower().startswith("tcp") or fields[-1] not in ("LISTEN", "LISTENING"):
            continue
        if fields[0] == "TCP":  # Windows: address:port
            host, _, port = fields[1].rpartition(":")
        else:
            host, _, port = fields[3].rpartition(".")
        host = host.strip("[]")
        dual = fields[0].lower() in ("tcp6", "tcp46")
        try:
            address: IpAddress = (_ANY_V6 if dual else _ANY_V4) if host == "*" else ipaddress.ip_address(host.split("%", 1)[0])
            found.append((address, int(port)))
        except ValueError:
            continue
    return found


def _windows_table(family: int) -> bytes | None:
    if sys.platform != "win32":
        return None
    from ctypes import wintypes  # noqa: PLC0415 - only where it exists

    function = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    function.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.BOOL,
        wintypes.ULONG,
        ctypes.c_int,
        wintypes.ULONG,
    ]
    function.restype = wintypes.DWORD
    size = wintypes.DWORD(0)
    insufficient = 122
    for _ in range(5):
        buffer = ctypes.create_string_buffer(size.value) if size.value else None
        result = int(function(buffer, ctypes.byref(size), False, family, 3, 0))  # 3: TCP_TABLE_OWNER_PID_LISTENER
        if result == 0 and buffer is not None:
            return buffer.raw[: size.value]
        if result != insufficient:
            return None
    return None


def _windows_listeners() -> list[Endpoint] | None:
    v4 = _windows_table(2)
    v6 = _windows_table(23)
    if v4 is None or v6 is None:
        return None
    found: list[Endpoint] = []
    (count4,) = struct.unpack_from("<I", v4, 0)
    for i in range(count4):
        base = 4 + i * 24
        found.append((ipaddress.IPv4Address(v4[base + 4 : base + 8]), int.from_bytes(v4[base + 8 : base + 10], "big")))
    (count6,) = struct.unpack_from("<I", v6, 0)
    for i in range(count6):
        base = 4 + i * 56
        found.append((ipaddress.IPv6Address(v6[base : base + 16]), int.from_bytes(v6[base + 20 : base + 22], "big")))
    return found


def _table() -> list[Endpoint] | None:
    if sys.platform == "win32":
        return _windows_listeners()
    if sys.platform.startswith("linux"):
        with open("/proc/net/tcp", encoding="ascii") as stream:
            found = parse_proc_net_tcp(stream.read(), v6=False)
        with contextlib.suppress(OSError), open("/proc/net/tcp6", encoding="ascii") as stream:
            found += parse_proc_net_tcp(stream.read(), v6=True)
        return found
    run = subprocess.run(
        ["/usr/sbin/netstat", "-an", "-p", "tcp"],  # by its absolute path, never through PATH (OWASP ASVS 5.0 V13)
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return parse_netstat(run.stdout) if run.returncode == 0 else None


def listening_endpoints() -> list[Endpoint] | None:
    """The TCP endpoints this computer listens on, from the operating system's own table, or None where the platform cannot give
    it or gives only part of it. With the table a scan needs no connect per port: a closed loopback port on Windows can answer a
    connect only after its timeout. The table can be filtered (a sandboxed or packaged process sees only some listeners, without
    an error), so a listener of our own is opened first and the table is used only when it shows that one too. .NET:
    `ListeningEndpoints`."""
    canary = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        canary.bind(("127.0.0.1", 0))
        canary.listen(1)
        mine = cast("int", canary.getsockname()[1])
        table = _table()
        if table is None:
            return None
        return table if any(p == mine and a in (_LOOPBACK_V4, _ANY_V4) for a, p in table) else None
    except (OSError, subprocess.SubprocessError, ValueError, struct.error):
        return None
    finally:
        canary.close()


# ---- the handshake


MAX_ANSWER_BYTES: Final = 1024 * 1024
"""The most bytes one probe reads from a port before it is treated as no MCP server. No .NET counterpart (see PARITY)."""


class _CappedStream(httpx2.AsyncByteStream):
    """The body of an answer, ending the read with an error once more than `MAX_ANSWER_BYTES` came for the whole probe."""

    def __init__(self, inner: httpx2.AsyncByteStream, count: list[int]) -> None:
        self._inner = inner
        self._count = count

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._inner:
            self._count[0] += len(chunk)
            if self._count[0] > MAX_ANSWER_BYTES:
                raise httpx2.ReadError("The answer of the port is too long.")
            yield chunk

    async def aclose(self) -> None:
        await self._inner.aclose()


class _LoopbackOnly(httpx2.AsyncBaseTransport):
    """Refuses a request to anything but a loopback address, whatever a server's reply tells the client to fetch next."""

    def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
        self._inner = inner
        self._count = [0]

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        host = request.url.host.strip("[]")
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise httpx2.ConnectError("The scan talks to this computer only.")
        response = await self._inner.handle_async_request(request)
        return httpx2.Response(
            response.status_code,
            headers=response.headers,
            stream=_CappedStream(cast("httpx2.AsyncByteStream", response.stream), self._count),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self._inner.aclose()


def _scan_client(
    headers: dict[str, str] | None = None, timeout: httpx2.Timeout | None = None, auth: httpx2.Auth | None = None
) -> httpx2.AsyncClient:
    """The HTTP client of one probe: no proxy, no cookie, no credential of any kind, no redirect, loopback only."""
    return httpx2.AsyncClient(
        transport=_LoopbackOnly(httpx2.AsyncHTTPTransport()),
        headers=headers,
        timeout=timeout,
        auth=auth,
        follow_redirects=False,
        trust_env=False,
        cookies=httpx2.Cookies(CookieJar(DefaultCookiePolicy(allowed_domains=[]))),
    )


@dataclass(frozen=True, slots=True)
class _Probe:
    port: int
    address: IpAddress
    path: str
    name: str
    version: str | None
    tools: int | None


def _clean(text: str | None) -> str:
    """What a server calls itself is its own say: no control, format or line-break characters, and not long."""
    if text is None:
        return ""
    kept = "".join(c for c in text if unicodedata.category(c) not in _CLEAN_REMOVED).strip()
    return kept[:64]


def _clean_name(text: str) -> str:
    """A name from another app's file, as shown in `where`: no control or format characters (as `where` strips arguments)."""
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf"))


def _is_cancel(error: BaseException) -> bool:
    """Whether `error` is, or only wraps, a cancellation: the client's task groups wrap what they end in."""
    if isinstance(error, BaseExceptionGroup):
        members = cast("BaseExceptionGroup[BaseException]", error).exceptions
        return any(_is_cancel(e) for e in members)
    return isinstance(error, (asyncio.CancelledError, KeyboardInterrupt, SystemExit))


async def _bounded(work: Awaitable[_Probe | None], seconds: float) -> _Probe | None:
    """Runs `work` in a task of its own for at most `seconds`; a task that does not end within a moment of its cancellation is
    left to end by itself (its outcome is never read). The caller's own cancellation cancels the task and goes on."""
    task = asyncio.ensure_future(work)
    task.add_done_callback(lambda done: done.cancelled() or done.exception())
    try:
        done, _ = await asyncio.wait({task}, timeout=seconds)
    except BaseException:
        task.cancel()
        await asyncio.wait({task}, timeout=2)
        raise
    if task not in done:
        task.cancel()
        await asyncio.wait({task}, timeout=2)
        return None
    if task.cancelled() or task.exception() is not None:
        return None
    return task.result()


async def _handshake(address: IpAddress, port: int, path: str, handshake: timedelta) -> _Probe | None:
    host = f"[{address}]" if address.version == 6 else str(address)
    url = f"http://{host}:{port}{path}"
    http = _scan_client()
    try:
        transport = (
            sse_client(
                url,
                timeout=handshake.total_seconds(),
                sse_read_timeout=handshake.total_seconds(),
                httpx_client_factory=_scan_client,
            )
            if path == "/sse"
            else streamable_http_client(url, http_client=http)
        )
        async with Client(transport, mode="auto", client_info=Implementation(name=_CLIENT_NAME, version="1.0")) as client:
            info = client.server_info
            tools: int | None = None
            try:
                tools = len((await client.list_tools()).tools)
            except Exception:
                tools = None
            name = _clean(info.name if info is not None else None)
            version = _clean(info.version if info is not None else None)
            return _Probe(port, address, path, name if name else "server", version if version else None, tools)
    except BaseException as error:
        if _is_cancel(error):
            raise
        return None  # not MCP here
    finally:
        with contextlib.suppress(Exception):
            await http.aclose()


class McpScanner:
    """The scanner. .NET: `McpScanner` and `IMcpScanner`."""

    def __init__(
        self,
        locations: McpImportLocations,
        os: McpOs,
        timings: McpScanTimings | None = None,
        logger: FadenstackLogger | None = None,
        listeners: Callable[[], Sequence[Endpoint] | None] | None = None,
    ) -> None:
        """`locations`: where each app keeps its server list. `os`: this computer's operating system (how program paths
        compare). `timings`: the scan's time limits (`DEFAULT_TIMINGS` if not given). `logger`: counts, app names and port
        numbers only. `listeners`: the TCP endpoints this computer listens on (`listening_endpoints`; tests give their own); None
        from it: each port is tried with a connect instead."""
        self._locations = locations
        self._importer = McpImporter(locations)
        self._os = os
        self._timings = timings if timings is not None else DEFAULT_TIMINGS
        self._logger = logger
        self._listeners: Callable[[], Sequence[Endpoint] | None] = listeners if listeners is not None else listening_endpoints

    @staticmethod
    def for_this_computer(
        logger: FadenstackLogger | None = None, os: McpOs | None = None, env: Callable[[str], str | None] | None = None
    ) -> McpScanner:
        """A scanner for this computer's own app files. .NET: `ForThisComputer`."""
        this_os = os if os is not None else current_os()
        return McpScanner(McpImportLocations.for_this_computer(this_os, env), this_os, None, logger)

    @property
    def apps(self) -> tuple[McpImportSource, ...]:
        """The apps it can look in on this operating system, in the order the sheet lists them."""
        return _APPS

    async def scan(
        self,
        options: McpScanOptions,
        current: Sequence[McpServerRecord],
        progress: Callable[[McpScanProgress], None] | None = None,
    ) -> McpScanResult:
        """Looks where `options` says. `current`: the person's servers, to mark findings already added. `progress`: steps done.
        Raises `ValueError` when the port ranges break the limits (nothing is read or probed then); cancelling the task that
        awaits this is the sheet's Cancel. .NET: `ScanAsync`."""
        ports = expand_ports(options.ports if options.ports is not None else DEFAULT_PORTS) if options.this_computer else []
        apps = _APPS if options.other_apps else ()
        total = len(apps) + len(ports)
        started = time.monotonic()
        done = 0
        used = {e.label for e in current}
        scan_apps: list[McpScanApp] = []
        findings: list[McpFinding] = []
        timed_out = False
        checked = 0
        probed: list[_Probe] = []
        try:
            async with asyncio.timeout(self._timings.total.total_seconds()):
                for source in apps:
                    scan_apps.append(await self._read_app(source, current, used, findings))
                    done += 1
                    if progress is not None:
                        progress(McpScanProgress(done, total))

                # The operating system's list of listeners, when it has one: closed ports are then counted without a connect.
                listening = None if not ports else await asyncio.to_thread(self._listeners)
                write_log(
                    self._logger,
                    _ScanLog.HOW,
                    {"How": "by connecting" if listening is None else "from the system's listener table"},
                )
                gate = asyncio.Semaphore(max(1, self._timings.concurrency))

                async def check(port: int) -> None:
                    nonlocal checked
                    try:
                        at = None if listening is None else reachable(listening, port)
                        if at is None or len(at) > 0:
                            probe = await self._probe_port(port, at)
                            if probe is not None:
                                probed.append(probe)
                        checked += 1
                        if (checked % 8 == 0 or checked == len(ports)) and progress is not None:
                            progress(McpScanProgress(len(apps) + checked, total))
                    finally:
                        gate.release()

                async with asyncio.TaskGroup() as group:
                    for port in ports:
                        await gate.acquire()
                        group.create_task(check(port))
        except TimeoutError:
            timed_out = True  # the time limit: what was found by then is returned
        self._add_probe_findings(probed, current, used, findings)
        write_log(
            self._logger,
            _ScanLog.DONE,
            {
                "Apps": len(scan_apps),
                "Ports": checked,
                "Findings": len(findings),
                "Cut": ", cut at the time limit" if timed_out else "",
            },
        )
        return McpScanResult(
            tuple(scan_apps),
            checked,
            tuple(findings),
            timedelta(seconds=time.monotonic() - started),
            cut_short=timed_out,
        )

    async def _read_app(
        self, source: McpImportSource, current: Sequence[McpServerRecord], used: set[str], findings: list[McpFinding]
    ) -> McpScanApp:
        name = source_name(source)
        if not await asyncio.to_thread(self._installed, source):
            return McpScanApp(source, name, installed=False, found=0)
        # labels are made free here, against the person's servers and the other findings, not by the importer
        result = await self._importer.read(source, None, [])
        if result.problem in (McpImportProblem.UNREADABLE, McpImportProblem.TOO_LARGE):
            findings.append(
                McpFinding(
                    "",
                    name,
                    source,
                    None,
                    McpFindingState.NOT_UNDERSTOOD,
                    "" if result.path is None else _file_name(result.path),
                    (),
                    detail=result.problem.value,
                )
            )
            return McpScanApp(source, name, installed=True, found=0)
        found = 0
        for candidate in result.servers:
            found += 1
            entry = candidate.entry
            already = any(self._same(c, entry) for c in current)
            if already:
                state = McpFindingState.ALREADY_ADDED
            elif McpImportNote.NEEDS_VALUE in candidate.notes:
                state = McpFindingState.NEEDS_VALUE
            else:
                state = McpFindingState.NEW
            if not already:
                label = free_label(entry.label, used)
                used.add(label)
                entry = record_of(
                    label=label,
                    url=entry.url,
                    command=entry.command,
                    arguments=entry.arguments,
                    working_folder=entry.working_folder,
                    environment=entry.environment,
                    headers=entry.headers,
                    imported_from=entry.imported_from,
                    enabled=entry.enabled,
                    reviewed=entry.reviewed,
                )
            twin = next(
                (
                    f
                    for f in findings
                    if f.entry is not None and f.state != McpFindingState.ALREADY_ADDED and self._same(f.entry, entry)
                ),
                None,
            )
            findings.append(
                McpFinding(
                    entry.label,
                    name,
                    source,
                    entry,
                    state,
                    where(entry),
                    _secret_names(entry),
                    detail=candidate.detail if twin is None else "Same as " + twin.found_in,
                )
            )
        for skip in result.skipped:
            found += 1
            network = skip.reason == McpSkipReason.NETWORK_SERVER
            findings.append(
                McpFinding(
                    label_from(skip.name),
                    name,
                    source,
                    None,
                    McpFindingState.NETWORK_LATER if network else McpFindingState.NOT_UNDERSTOOD,
                    (skip.detail or "") if network else _clean_name(skip.name),
                    (),
                    detail=None if network else skip.reason.value + ("" if skip.detail is None else ":" + skip.detail),
                )
            )
        write_log(self._logger, _ScanLog.APP, {"App": name, "Count": found})
        return McpScanApp(source, name, installed=True, found=found)

    def _installed(self, source: McpImportSource) -> bool:
        return any(os.path.isfile(p) for p in self._locations.paths_of(source))

    def _same(self, a: McpServerRecord, b: McpServerRecord) -> bool:
        if a.is_program:
            return same_program(a, b, windows=self._os == McpOs.WINDOWS)
        return not b.is_program and same_address(a.url, b.url)

    # ---- this computer

    async def _probe_port(self, port: int, listening: list[IpAddress] | None) -> _Probe | None:
        """`listening`: the addresses the system's table says a listener takes on this port; None: no table, each address is
        tried with a connect first."""
        open_at = listening if listening is not None else []
        if listening is None:
            # Without the table: both loopback addresses at once, so a closed port costs one connect timeout, not two.
            v4, v6 = await asyncio.gather(self._is_open("127.0.0.1", port), self._is_open("::1", port))
            open_at = [a for a, ok in ((_LOOPBACK_V4, v4), (_LOOPBACK_V6, v6)) if ok]
        for address in open_at:
            write_log(self._logger, _ScanLog.PORT, {"Port": port})
            for path in _PATHS:
                probe = await _bounded(
                    _handshake(address, port, path, self._timings.handshake), self._timings.handshake.total_seconds()
                )
                if probe is not None:
                    return probe
        return None

    async def _is_open(self, address: str, port: int) -> bool:
        try:
            async with asyncio.timeout(self._timings.connect.total_seconds()):
                _, writer = await asyncio.open_connection(address, port)
        except (OSError, TimeoutError):
            return False
        writer.close()
        with contextlib.suppress(Exception):
            async with asyncio.timeout(1):
                await writer.wait_closed()
        return True

    @staticmethod
    def _add_probe_findings(
        probed: Sequence[_Probe], current: Sequence[McpServerRecord], used: set[str], findings: list[McpFinding]
    ) -> None:
        for probe in sorted(probed, key=lambda p: p.port):
            host = "[::1]" if probe.address.version == 6 else "127.0.0.1"
            url = f"http://{host}:{probe.port}{probe.path}"
            already = any(not c.is_program and same_address(c.url, url) for c in current)
            label = label_from(probe.name)
            if not already:
                label = free_label(label, used)
                used.add(label)
            entry = record_of(
                label=label, url=url, imported_from=THIS_COMPUTER_NAME, enabled=False, reviewed=False
            )  # arrives off, like an import
            findings.append(
                McpFinding(
                    label,
                    THIS_COMPUTER_NAME,
                    None,
                    entry,
                    McpFindingState.ALREADY_ADDED if already else McpFindingState.NEW,
                    display(url),
                    (),
                    probe.name if probe.version is None else f"{probe.name} {probe.version}",
                    probe.tools,
                )
            )


def _file_name(path: str) -> str:
    return path[max(path.rfind("/"), path.rfind("\\")) + 1 :]


def _secret_names(entry: McpServerRecord) -> tuple[str, ...]:
    return tuple(dict.fromkeys([*entry.environment, *entry.headers]))


class McpScannerProtocol(Protocol):
    """What a host asks of a scanner. .NET: `IMcpScanner`."""

    @property
    def apps(self) -> tuple[McpImportSource, ...]: ...

    async def scan(
        self,
        options: McpScanOptions,
        current: Sequence[McpServerRecord],
        progress: Callable[[McpScanProgress], None] | None = None,
    ) -> McpScanResult: ...
