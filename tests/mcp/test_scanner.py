"""The scanner: other apps' files from fixtures in a temporary folder, loopback ports against servers in this process, no network
beyond loopback. .NET: `McpScannerTests`.

Every location the scanner reads is a folder under `tmp_path`: the locations are built with `McpOs.LINUX`, no environment
variable and `home=tmp_path`, so nothing of the person's own folders or files is looked at (.NET: `TestRoot`). The only thing the
scanner reads beside those files is the operating system's table of listening ports (`test_this_computers_listener_table...`),
which is the .NET test's too; every other test gives its own table (`listeners=`).

PARITY: `Scanner(...)` here defaults to `listeners=lambda: None` (a connect to each port) where .NET's tests use the operating
system's table; the test of the table and the ones that give a table of their own cover the other way.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import socket
import time
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from fadenstack.client.logging import LogEvent
from fadenstack.mcp.importer import McpImporter, McpImportLocations, McpImportNote, McpImportSource, McpOs, McpSkipReason
from fadenstack.mcp.scanner import (
    McpFinding,
    McpFindingState,
    McpPortRange,
    McpScanner,
    McpScanOptions,
    McpScanProgress,
    McpScanTimings,
    expand_ports,
    listening_endpoints,
    parse_netstat,
    parse_proc_net_tcp,
    reachable,
)
from fadenstack.mcp.servers import record_of
from fadenstack.mcp.validator import validate

SECRET = "SUPERSECRET-VALUE-123"
HEADER_SECRET = "Bearer HEADERSECRET-456"
ARGUMENT_SECRET = "ARGSECRET-789"

FAST = McpScanTimings(timedelta(milliseconds=300), timedelta(seconds=3), timedelta(seconds=30), 64)

Listeners = Callable[[], Sequence[Any] | None]


class _Home:
    """A temporary home folder the scanner reads its app files from."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def scanner(
        self,
        timings: McpScanTimings | None = None,
        logger: _CapturingLogger | None = None,
        os: McpOs = McpOs.LINUX,
        listeners: Listeners | None = None,
    ) -> McpScanner:
        return McpScanner(
            McpImportLocations(McpOs.LINUX, lambda _: None, str(self.root)),
            os,
            timings if timings is not None else FAST,
            logger,
            listeners if listeners is not None else (lambda: None),
        )


@pytest.fixture
def home(tmp_path: Path) -> _Home:
    return _Home(tmp_path / "home")


APPS_ONLY = McpScanOptions(other_apps=True, this_computer=False)


def ports(*numbers: int) -> McpScanOptions:
    return McpScanOptions(other_apps=False, this_computer=True, ports=[McpPortRange(n, n) for n in numbers])


@dataclass
class _CapturingLogger:
    lines: list[str] = field(default_factory=list[str])

    def log(self, event: LogEvent) -> None:
        self.lines.append(event.message)


# ---- fakes: servers on loopback ports, in this process


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@dataclass
class Seen:
    method: str
    authorization: str | None
    cookie: bool


class FakeServer:
    """A streamable HTTP MCP server at `path` that answers `initialize` and `tools/list`, and nothing at other paths."""

    def __init__(self, path: str, name: str, tools: int) -> None:
        self.path = path
        self.name = name
        self.tools = tools
        self.requests: list[Seen] = []
        self.port = 0
        self._server: asyncio.Server | None = None

    async def start(self) -> FakeServer:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self

    async def aclose(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                async with asyncio.timeout(2):
                    await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
            headers = {k.lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:] if ":" in line)}
            body = await reader.readexactly(int(headers.get("content-length", "0")))
            status, payload = self._answer(method, target.split("?")[0], headers, body)
            data = payload.encode()
            head_out = f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\n"
            writer.write(f"{head_out}Connection: close\r\n\r\n".encode() + data)
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, OSError, ValueError):
            pass
        finally:
            writer.close()

    def _answer(self, method: str, path: str, headers: dict[str, str], body: bytes) -> tuple[int, str]:
        if path != self.path or method != "POST":
            return (404 if path != self.path else 405), ""
        message: dict[str, Any] = json.loads(body)
        rpc = str(message["method"])
        self.requests.append(Seen(rpc, headers.get("authorization"), "cookie" in headers))
        if "id" not in message:
            return 202, ""
        result: dict[str, Any] | None
        if rpc == "initialize":
            result = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": self.name, "version": "1.2.3"},
            }
        elif rpc == "tools/list":
            result = {"tools": [{"name": f"tool{n}", "inputSchema": {"type": "object"}} for n in range(1, self.tools + 1)]}
        else:
            result = None
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
        if result is None:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        else:
            reply["result"] = result
        return 200, json.dumps(reply)


class Silent:
    """A port that accepts connections and never answers (or closes at once)."""

    def __init__(self, *, close: bool) -> None:
        self._close = close
        self.port = 0
        self._server: asyncio.Server | None = None
        self._held: list[asyncio.StreamWriter] = []

    async def start(self) -> Silent:
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._close:
            writer.close()
        else:
            self._held.append(writer)
            with contextlib.suppress(Exception):
                await reader.read()

    async def aclose(self) -> None:
        if self._server is not None:
            self._server.close()
        for writer in self._held:
            writer.close()


@pytest.fixture
async def serve() -> AsyncIterator[Callable[[str, str, int], Any]]:
    made: list[FakeServer | Silent] = []

    async def make(path: str, name: str, tools: int) -> FakeServer:
        server = await FakeServer(path, name, tools).start()
        made.append(server)
        return server

    try:
        yield make
    finally:
        for server in made:
            await server.aclose()


@pytest.fixture
async def silent() -> AsyncIterator[Callable[..., Any]]:
    made: list[Silent] = []

    async def make(*, close: bool = False) -> int:
        server = await Silent(close=close).start()
        made.append(server)
        return server.port

    try:
        yield make
    finally:
        for server in made:
            await server.aclose()


def finding_of(findings: Sequence[McpFinding], label: str) -> McpFinding:
    (found,) = [f for f in findings if f.label == label]
    return found


# ---- where each program keeps its list


def test_the_further_apps_are_looked_for_where_their_vendors_keep_the_list_on_each_os() -> None:
    windows = McpImportLocations(McpOs.WINDOWS, lambda _: None, r"C:\Users\a")
    mac = McpImportLocations(McpOs.MAC_OS, lambda _: None, "/Users/a")
    linux = McpImportLocations(McpOs.LINUX, lambda _: None, "/home/a")
    xdg = McpImportLocations(McpOs.LINUX, lambda n: "/cfg" if n == "XDG_CONFIG_HOME" else None, "/home/a")

    def p(path: str) -> str:
        return path.replace("\\", "/")

    for locations, home in ((windows, "C:/Users/a"), (mac, "/Users/a"), (linux, "/home/a"), (xdg, "/home/a")):
        assert [p(x) for x in locations.paths_of(McpImportSource.WINDSURF)] == [
            home + "/.codeium/windsurf/mcp_config.json",
            home + "/.codeium/mcp_config.json",
        ]
        assert [p(x) for x in locations.paths_of(McpImportSource.CLAUDE_CODE)] == [home + "/.claude.json"]
        assert [p(x) for x in locations.paths_of(McpImportSource.GEMINI_CLI)] == [home + "/.gemini/settings.json"]
        assert [p(x) for x in locations.paths_of(McpImportSource.LM_STUDIO)] == [home + "/.lmstudio/mcp.json"]


# ---- parsing of the further apps


def test_gemini_cli_reads_httpurl_and_url_and_keeps_network_addresses_out() -> None:
    text = """
        {"theme":"x","mcpServers":{
          "stream":{"httpUrl":"http://localhost:3100/mcp","headers":{"X-Key":"k1"}},
          "events":{"url":"http://127.0.0.1:3200/sse"},
          "run":{"command":"node","args":["server.js"],"cwd":"/srv/a","env":{"A":"b"},"timeout":3000,"trust":true},
          "far":{"httpUrl":"https://example.com/mcp?token=LEAKME"}}}
        """
    result = McpImporter.parse(McpImportSource.GEMINI_CLI, "s.json", text, [])

    assert [s.entry.label for s in result.servers] == ["stream", "events", "run"]
    assert result.servers[0].entry.url == "http://localhost:3100/mcp"
    assert list(result.servers[0].entry.headers) == ["X-Key"]
    assert result.servers[1].entry.url == "http://127.0.0.1:3200/sse"
    assert result.servers[0].entry.imported_from == "Gemini CLI"
    assert result.servers[2].detail == "timeout, trust"
    (far,) = result.skipped
    assert far.reason == McpSkipReason.NETWORK_SERVER
    assert far.detail == "https://example.com/mcp"


def test_windsurf_reads_serverurl_and_claude_code_reads_type() -> None:
    windsurf = McpImporter.parse(
        McpImportSource.WINDSURF,
        "w.json",
        '{"mcpServers":{"local":{"serverUrl":"http://localhost:5000/mcp","headers":{"Authorization":"Bearer x"}},'
        '"gh":{"command":"npx","args":["-y","gh-mcp"],"env":{"GITHUB_TOKEN":"t"}}}}',
        [],
    )
    assert windsurf.servers[0].entry.url == "http://localhost:5000/mcp"
    assert windsurf.servers[1].entry.command == "npx"

    code = McpImporter.parse(
        McpImportSource.CLAUDE_CODE,
        "c.json",
        """
        {"numStartups":3,"projects":{"/p":{"mcpServers":{"hidden":{"command":"x"}}}},
         "mcpServers":{
           "a":{"type":"stdio","command":"uvx","args":["tool"]},
           "b":{"type":"http","url":"http://localhost:6000/mcp","headers":{"X":"y"}},
           "c":{"type":"sse","url":"http://[::1]:6001/sse"},
           "d":{"type":"http","url":"https://api.example.com/mcp"},
           "e":{"type":"ws","url":"ws://localhost:6002"}}}
        """,
        [],
    )
    assert [s.entry.label for s in code.servers] == ["a", "b", "c"]
    assert code.servers[0].entry.imported_from == "Claude Code"
    assert [s.reason for s in code.skipped] == [McpSkipReason.NETWORK_SERVER, McpSkipReason.NOT_UNDERSTOOD]


# ---- other apps


async def test_other_apps_give_findings_with_secret_names_only_and_not_installed_apps_are_named(home: _Home) -> None:
    home.write(
        ".cursor/mcp.json",
        """
        {"mcpServers":{
          "gh":{"command":"npx","args":["-y","@x/github","--token","@A@","--api-key=@A@"],"env":{"GITHUB_TOKEN":"@S@"}},
          "local":{"url":"http://localhost:4000/mcp","headers":{"Authorization":"@H@"}},
          "cloud":{"url":"https://x.example.com/mcp?key=@S@"}}}
        """.replace("@S@", SECRET)
        .replace("@H@", HEADER_SECRET)
        .replace("@A@", ARGUMENT_SECRET),
    )
    home.write(
        ".claude.json",
        '{"mcpServers":{"docs":{"type":"stdio","command":"node","args":["docs.js"]}},"history":"' + "x" * 1_200_000 + '"}',
    )

    result = await home.scanner().scan(APPS_ONLY, [])

    assert len(result.apps) == 7
    cursor = next(a for a in result.apps if a.source == McpImportSource.CURSOR)
    assert (cursor.installed, cursor.found) == (True, 3)
    code = next(a for a in result.apps if a.source == McpImportSource.CLAUDE_CODE)
    assert (code.installed, code.found) == (True, 1)
    for a in result.apps:
        if a.source in (McpImportSource.WINDSURF, McpImportSource.LM_STUDIO, McpImportSource.GEMINI_CLI):
            assert (a.installed, a.found) == (False, 0)

    gh = finding_of(result.findings, "gh")
    assert (gh.found_in, gh.state) == ("Cursor", McpFindingState.NEW)
    assert gh.secret_names == ("GITHUB_TOKEN",)
    assert gh.entry is not None
    assert next(iter(gh.entry.environment.values())) == SECRET
    assert gh.where == "npx -y @x/github --token … --api-key=…"
    local = finding_of(result.findings, "local")
    assert local.secret_names == ("Authorization",)
    assert local.where == "http://localhost:4000/mcp"
    (cloud,) = [f for f in result.findings if f.found_in == "Cursor" and f.state == McpFindingState.NETWORK_LATER]
    assert cloud.where == "https://x.example.com/mcp"
    assert cloud.entry is None
    assert finding_of(result.findings, "docs").state == McpFindingState.NEW


async def test_a_server_the_person_has_is_already_added_by_program_and_arguments_or_by_address(home: _Home) -> None:
    home.write(
        ".cursor/mcp.json",
        json.dumps(
            {
                "mcpServers": {
                    "fs": {"command": "C:\\Tools\\NPX.cmd", "args": ["-y", "fs", "C:\\a"]},
                    "fs-other-args": {"command": "npx", "args": ["-y", "fs", "D:\\b"]},
                    "api": {"url": "http://LOCALHOST:7000/mcp/"},
                    "api-other-port": {"url": "http://localhost:7001/mcp"},
                }
            }
        ),
    )
    mine = [
        record_of(label="mine", command="c:/tools/npx", arguments=["-y", "fs", "C:\\a"]),
        record_of(label="web", url="http://127.0.0.1:7000/mcp"),
    ]

    windows = await home.scanner(os=McpOs.WINDOWS).scan(APPS_ONLY, mine)
    assert [(f.label, f.state) for f in windows.findings] == [
        ("fs", McpFindingState.ALREADY_ADDED),
        ("fs-other-args", McpFindingState.NEW),
        ("api", McpFindingState.ALREADY_ADDED),
        ("api-other-port", McpFindingState.NEW),
    ]

    # on Linux a different case is a different file
    linux = await home.scanner(os=McpOs.LINUX).scan(APPS_ONLY, mine)
    assert finding_of(linux.findings, "fs").state == McpFindingState.NEW


async def test_labels_are_free_among_the_persons_servers_and_the_other_findings(home: _Home) -> None:
    home.write(".cursor/mcp.json", '{"mcpServers":{"github":{"command":"a"}}}')
    home.write(".lmstudio/mcp.json", '{"mcpServers":{"github":{"command":"b"}}}')

    result = await home.scanner().scan(APPS_ONLY, [record_of(label="github", command="z")])

    assert [f.label for f in result.findings] == ["github-2", "github-3"]
    for f in result.findings:
        assert f.entry is not None
        assert validate(f.entry, ["github"]).is_valid or f.entry.label.startswith("github-")


async def test_a_vs_code_value_to_ask_for_is_a_needs_value_finding_and_a_broken_file_a_not_understood_one(home: _Home) -> None:
    home.write(".gemini/settings.json", "{ not json")
    home.write(".cursor/mcp.json", '{"mcpServers":{"empty":{}}}')

    result = await home.scanner().scan(APPS_ONLY, [])

    (broken,) = [f for f in result.findings if f.found_in == "Gemini CLI"]
    assert (broken.state, broken.where, broken.detail) == (McpFindingState.NOT_UNDERSTOOD, "settings.json", "Unreadable")
    (empty,) = [f for f in result.findings if f.found_in == "Cursor"]
    assert empty.detail == "NothingToStart"

    needs = McpImporter.parse(
        McpImportSource.VS_CODE, "m.json", '{"inputs":[],"servers":{"s":{"command":"x","env":{"K":"${input:k}"}}}}', []
    )
    (only,) = needs.servers
    assert McpImportNote.NEEDS_VALUE in only.notes


# ---- ports


def test_at_most_2000_ports_in_total_and_only_valid_ones() -> None:
    assert len(expand_ports([McpPortRange(3000, 3999), McpPortRange(8000, 8999)])) == 2000
    assert len(expand_ports([McpPortRange(1, 2000), McpPortRange(100, 200)])) == 2000
    for bad in (
        [McpPortRange(1, 2001)],
        [McpPortRange(3000, 3999), McpPortRange(8000, 9000)],
        [McpPortRange(0, 10)],
        [McpPortRange(65000, 65536)],
        [McpPortRange(20, 10)],
    ):
        with pytest.raises(ValueError, match="port"):
            expand_ports(bad)


async def test_too_many_ports_are_refused_before_anything_is_read_or_probed(home: _Home) -> None:
    home.write(".cursor/mcp.json", '{"mcpServers":{"a":{"command":"x"}}}')
    progress: list[McpScanProgress] = []

    with pytest.raises(ValueError, match="2000"):
        await home.scanner().scan(McpScanOptions(True, True, [McpPortRange(1000, 3500)]), [], progress.append)

    assert progress == []


async def test_an_mcp_server_on_a_loopback_port_is_found_with_its_name_and_tool_count_and_no_credentials_are_sent(
    home: _Home, serve: Callable[[str, str, int], Any]
) -> None:
    mcp: FakeServer = await serve("/mcp", "My Demo Server!", 3)
    plain: FakeServer = await serve("/other", "x", 1)
    closed = free_port()
    progress: list[McpScanProgress] = []

    result = await home.scanner().scan(ports(mcp.port, plain.port, closed), [], progress.append)

    (found,) = result.findings
    assert (found.label, found.found_in, found.state, found.server_name, found.tool_count) == (
        "my-demo-server",
        "This computer",
        McpFindingState.NEW,
        "My Demo Server! 1.2.3",
        3,
    )
    assert found.source is None
    assert found.entry is not None
    assert found.entry.url == f"http://127.0.0.1:{mcp.port}/mcp"
    assert found.where == found.entry.url
    assert not found.entry.enabled  # a found server arrives off, like an import
    assert result.ports_checked == 3
    assert not result.cut_short
    assert all(r.authorization is None and not r.cookie for r in mcp.requests)
    assert any(r.method == "tools/list" for r in mcp.requests)
    assert max(p.done for p in progress) == 3
    assert all(p.total == 3 for p in progress)


def test_a_listener_is_reached_at_the_loopback_address_its_socket_takes() -> None:
    def ep(address: str, port: int) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, int]:
        return ipaddress.ip_address(address), port

    table = [
        ep("127.0.0.1", 5000),
        ep("0.0.0.0", 5001),  # noqa: S104
        ep("::1", 5002),
        ep("::", 5003),
        ep("10.0.0.5", 5004),
        ep("127.0.0.5", 5005),
        ep("127.0.0.1", 5007),
        ep("::1", 5007),
    ]
    v4 = ipaddress.ip_address("127.0.0.1")
    v6 = ipaddress.ip_address("::1")

    assert reachable(table, 5000) == [v4]
    assert reachable(table, 5001) == [v4]
    assert reachable(table, 5002) == [v6, v4]
    assert reachable(table, 5003) == [v6, v4]
    assert reachable(table, 5004) == []  # another interface only
    assert reachable(table, 5005) == []  # another loopback address: not 127.0.0.1
    assert reachable(table, 5006) == []  # nothing listens
    assert reachable(table, 5007) == [v4, v6]


async def test_with_the_systems_listener_table_a_port_it_does_not_list_is_not_connected_to_and_without_one_every_port_is_tried(
    home: _Home, serve: Callable[[str, str, int], Any]
) -> None:
    server: FakeServer = await serve("/mcp", "Table", 1)

    not_listed = await home.scanner(listeners=list).scan(ports(server.port), [])
    assert not_listed.findings == ()
    assert not_listed.ports_checked == 1
    assert server.requests == []  # the table said nothing listens: not even a connect reached the server

    listed = await home.scanner(listeners=lambda: [(ipaddress.ip_address("127.0.0.1"), server.port)]).scan(ports(server.port), [])
    no_table = await home.scanner(listeners=lambda: None).scan(ports(server.port), [])

    assert [f.label for f in listed.findings] == ["table"]
    assert [f.label for f in no_table.findings] == ["table"]


def test_this_computers_listener_table_is_read_where_the_platform_has_one() -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    try:
        port = int(listener.getsockname()[1])

        table = listening_endpoints()

        if table is None:
            return  # no table, or a filtered one: the scan connects instead (covered above)
        assert ipaddress.ip_address("127.0.0.1") in reachable(table, port)  # a table that is used is a full one
    finally:
        listener.close()


def test_the_tables_of_the_systems_are_read() -> None:
    proc4 = (
        "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
        "   0: 0100007F:0BB8 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 1 1 1\n"
        "   1: 0100007F:0BB9 0100007F:C350 01 00000000:00000000 00:00000000 00000000  1000        0 1 1 1\n"
    )
    proc6 = (
        "  sl  local_address                         remote_address                        st\n"
        "   0: 00000000000000000000000001000000:0BBA 00000000000000000000000000000000:0000 0A 0:0 0:0 0 0 0 1\n"
    )
    assert parse_proc_net_tcp(proc4, v6=False) == [(ipaddress.ip_address("127.0.0.1"), 3000)]
    assert parse_proc_net_tcp(proc6, v6=True) == [(ipaddress.ip_address("::1"), 3002)]
    bsd = (
        "tcp4       0      0  127.0.0.1.3000         *.*                    LISTEN\n"
        "tcp46      0      0  *.3001                 *.*                    LISTEN\n"
        "tcp6       0      0  ::1.3002               *.*                    LISTEN\n"
        "tcp4       0      0  127.0.0.1.3003         127.0.0.1.50000        ESTABLISHED\n"
    )
    assert parse_netstat(bsd) == [
        (ipaddress.ip_address("127.0.0.1"), 3000),
        (ipaddress.ip_address("::"), 3001),
        (ipaddress.ip_address("::1"), 3002),
    ]
    windows = (
        "  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING\n"
        "  TCP    [::1]:3000             [::]:0                 LISTENING\n"
        "  TCP    127.0.0.1:3001         127.0.0.1:50000        ESTABLISHED\n"
    )
    assert parse_netstat(windows) == [(ipaddress.ip_address("0.0.0.0"), 135), (ipaddress.ip_address("::1"), 3000)]  # noqa: S104


async def test_the_handshake_tries_mcp_then_mcp_slash_and_the_found_server_is_already_added_when_the_person_has_the_address(
    home: _Home, serve: Callable[[str, str, int], Any]
) -> None:
    server: FakeServer = await serve("/mcp/", "slash", 0)

    fresh = await home.scanner().scan(ports(server.port), [])
    (only,) = fresh.findings
    assert only.entry is not None
    assert only.entry.url == f"http://127.0.0.1:{server.port}/mcp/"
    assert only.tool_count == 0

    mine = record_of(label="slash", url=f"http://localhost:{server.port}/mcp")
    again = await home.scanner().scan(ports(server.port), [mine])
    assert [f.state for f in again.findings] == [McpFindingState.ALREADY_ADDED]


async def test_a_port_that_is_open_but_says_nothing_or_is_not_mcp_gives_no_finding(
    home: _Home, silent: Callable[..., Any]
) -> None:
    quiet = await silent()
    closing = await silent(close=True)
    timings = replace(FAST, handshake=timedelta(milliseconds=300))

    start = time.monotonic()
    result = await home.scanner(timings).scan(ports(quiet, closing), [])

    assert result.findings == ()
    assert not result.cut_short
    assert time.monotonic() - start < 10


async def test_an_sse_server_that_points_to_an_outside_address_is_never_followed_there(home: _Home) -> None:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            if head.startswith("GET /sse"):
                body = b"event: endpoint\ndata: http://203.0.113.7:9/message\n\n"
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n" + body)
                await writer.drain()
                await asyncio.sleep(1.5)
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = int(server.sockets[0].getsockname()[1])
    try:
        result = await home.scanner(replace(FAST, handshake=timedelta(seconds=1))).scan(ports(port), [])
        assert result.findings == ()
    finally:
        server.close()


async def test_cancel_stops_the_scan_at_once(home: _Home, silent: Callable[..., Any]) -> None:
    quiet = await silent()
    timings = replace(FAST, handshake=timedelta(seconds=30), total=timedelta(minutes=5))
    task = asyncio.create_task(home.scanner(timings).scan(ports(quiet), []))
    await asyncio.sleep(0.3)
    start = time.monotonic()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - start < 3


async def test_the_scan_is_cut_at_the_time_limit_and_returns_what_it_found_so_far(
    home: _Home, silent: Callable[..., Any]
) -> None:
    home.write(".cursor/mcp.json", '{"mcpServers":{"a":{"command":"x"}}}')
    quiet = await silent()
    # The silent port holds the handshake (30 s), so the scan can only end at the cut.
    timings = McpScanTimings(timedelta(milliseconds=300), timedelta(seconds=30), timedelta(seconds=4), 64)
    warm = await home.scanner().scan(APPS_ONLY, [])
    assert not warm.cut_short
    assert [f.label for f in warm.findings] == ["a"]

    start = time.monotonic()
    result = await home.scanner(timings).scan(McpScanOptions(True, True, [McpPortRange(quiet, quiet)]), [])

    assert result.cut_short
    assert time.monotonic() - start < 25
    assert [f.label for f in result.findings] == ["a"]


async def test_no_secret_value_is_in_a_findings_text_or_in_the_log(home: _Home, serve: Callable[[str, str, int], Any]) -> None:
    home.write(
        ".cursor/mcp.json",
        """
        {"mcpServers":{
          "gh":{"command":"npx","args":["-y","pkg","--token","@A@","postgres://user:@A@@db/x","--label=@S@"],"env":{"GITHUB_TOKEN":"@S@"}},
          "local":{"url":"http://localhost:4000/mcp?key=@S@","headers":{"Authorization":"@H@"}},
          "cloud":{"url":"https://u:@S@@x.example.com/@S@-@S@/mcp?k=@S@"}}}
        """.replace("@S@", SECRET)
        .replace("@H@", HEADER_SECRET)
        .replace("@A@", ARGUMENT_SECRET),
    )
    log = _CapturingLogger()
    server: FakeServer = await serve("/mcp", "srv", 1)

    result = await home.scanner(logger=log).scan(McpScanOptions(True, True, [McpPortRange(server.port, server.port)]), [])

    assert len(result.findings) == 4
    for f in result.findings:
        shown = "|".join([f.label, f.found_in, f.where, str(f.server_name), str(f.detail), ",".join(f.secret_names)])
        for value in (SECRET, HEADER_SECRET, ARGUMENT_SECRET, "HEADERSECRET", "ARGSECRET"):
            # the values are in the entry, which is the person's to add; no text a view shows and no repr holds one
            assert value not in shown
            # PARITY: .NET's `McpServerEntry` prints only its label and switch; `McpServerRecord`'s `repr` also prints `url`, and
            # an address can carry a token in its query (the `local` entry's does), so the address is taken out first.
            url = f.entry.url if f.entry is not None else ""
            assert value not in repr(f).replace(url, "<url>")
            assert value not in repr(f.entry).replace(url, "<url>")
    for value in (SECRET, HEADER_SECRET, ARGUMENT_SECRET, "HEADERSECRET", "ARGSECRET"):
        assert value not in " ".join(log.lines)
        assert value not in " ".join(repr(a) for a in result.apps)
    assert log.lines


async def test_nothing_is_read_or_probed_when_neither_is_asked_for(home: _Home) -> None:
    home.write(".cursor/mcp.json", '{"mcpServers":{"a":{"command":"x"}}}')

    result = await home.scanner().scan(McpScanOptions(False, False), [])

    assert result.apps == ()
    assert result.findings == ()
    assert result.ports_checked == 0


def test_the_apps_are_in_the_order_the_sheet_lists_them(home: _Home) -> None:
    assert home.scanner().apps == (
        McpImportSource.CLAUDE_DESKTOP,
        McpImportSource.VS_CODE,
        McpImportSource.CURSOR,
        McpImportSource.WINDSURF,
        McpImportSource.CLAUDE_CODE,
        McpImportSource.GEMINI_CLI,
        McpImportSource.LM_STUDIO,
    )


async def test_a_port_that_answers_with_more_than_the_cap_is_no_mcp_server_and_the_stream_is_cut() -> None:
    from fadenstack.mcp.scanner import MAX_ANSWER_BYTES, _scan_client  # noqa: PLC0415

    sent = 0

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal sent
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\n")
            for _ in range(64):
                writer.write(b"x" * 65536)
                sent += 65536
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            writer.close()

    listener = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = int(listener.sockets[0].getsockname()[1])
    try:
        async with _scan_client() as http:
            with pytest.raises(Exception, match="too long"):
                await http.get(f"http://127.0.0.1:{port}/mcp")
        assert MAX_ANSWER_BYTES == 1024 * 1024
        assert sent <= 64 * 65536
    finally:
        listener.close()


async def test_an_endless_answer_from_a_port_gives_no_finding(home: _Home) -> None:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n")
            for _ in range(200):
                writer.write(b" " * 65536)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            writer.close()

    listener = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = int(listener.sockets[0].getsockname()[1])
    try:
        result = await home.scanner().scan(ports(port), [])
        assert result.findings == ()
    finally:
        listener.close()


async def test_a_skipped_entrys_name_loses_its_control_characters_in_where(home: _Home) -> None:
    home.write(".cursor/mcp.json", json.dumps({"mcpServers": {"bad\u0007\nname\u202e": {"nothing": 1}}}))

    result = await home.scanner().scan(APPS_ONLY, [])

    (found,) = result.findings
    assert found.state == McpFindingState.NOT_UNDERSTOOD
    assert found.where == "badname"


def test_on_macos_netstat_is_started_by_its_absolute_path_in_the_list_form(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess  # noqa: PLC0415

    from fadenstack.mcp import scanner as scanner_module  # noqa: PLC0415

    calls: list[Any] = []

    def fake_run(command: Any, **options: Any) -> subprocess.CompletedProcess[str]:
        calls.append((command, options))
        return subprocess.CompletedProcess(command, 1, "", "")

    monkeypatch.setattr(scanner_module.sys, "platform", "darwin")
    monkeypatch.setattr(scanner_module.subprocess, "run", fake_run)

    assert scanner_module._table() is None  # pyright: ignore[reportPrivateUsage]
    ((command, options),) = calls
    assert command == ["/usr/sbin/netstat", "-an", "-p", "tcp"]
    assert options["timeout"] == 5
    assert not options.get("shell")
