"""Importing the server lists of Claude Desktop, VS Code, Cursor and a .mcp.json (and the further apps) from fixtures. .NET:
`McpImportTests`; the paste import is `test_import.py`.

Every file is written under `tmp_path`, and the locations are built with `McpOs.LINUX`, no environment variable and
`home=tmp_path`: nothing of the person's own folders is looked at (.NET: `TestRoot`).
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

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
from fadenstack.mcp.store import MemoryMcpServerStore

CLAUDE_DESKTOP = r"""
{"globalShortcut":"Ctrl+Space","mcpServers":{
  "filesystem":{"command":"npx","args":["-y","@modelcontextprotocol/server-filesystem","C:\\Users\\anna\\Desktop"]},
  "Brave Search":{"command":"npx","args":["-y","@modelcontextprotocol/server-brave-search"],"env":{"BRAVE_API_KEY":"key-123"}},
  "empty":{}
}}
"""

VS_CODE = """
// the user's mcp.json has comments
{
  "inputs":[{"type":"promptString","id":"api-key","description":"API key","password":true}],
  "servers":{
    "localTool":{"type":"stdio","command":"npx","args":["-y","some-mcp-server"],"env":{"API_KEY":"${input:api-key}"},"envFile":"x.env"},
    "viaHttp":{"type":"http","url":"http://localhost:7000/mcp","headers":{"Authorization":"Bearer ${input:api-key}"}},
    "remote":{"type":"http","url":"https://example.com/mcp"},
    "withVars":{"command":"${env:HOME}/bin/tool","args":["${workspaceFolder}"]},
  }
}
"""

CURSOR = """
{"mcpServers":{"docs":{"command":"python","args":["-m","docs_server"],"cwd":"/home/anna/docs"},
               "off":{"command":"tool","disabled":true},
               "net":{"url":"http://192.168.0.9:9000/sse"}}}
"""

PROJECT_FILE = """
{"mcpServers":{"local-api":{"type":"http","url":"http://127.0.0.1:5000/mcp","headers":{"X-Key":"k"}},
               "remote-api":{"type":"http","url":"https://api.example.com/mcp"}}}
"""


def importer_at(home: Path) -> McpImporter:
    return McpImporter(McpImportLocations(McpOs.LINUX, lambda _: None, str(home)))


def test_claude_desktop_servers_come_as_candidates_with_their_origin_and_the_odd_ones_are_skipped() -> None:
    result = McpImporter.parse(McpImportSource.CLAUDE_DESKTOP, "x.json", CLAUDE_DESKTOP, [])

    assert result.problem == McpImportProblem.NONE
    assert [s.entry.label for s in result.servers] == ["filesystem", "brave-search"]
    files = result.servers[0].entry
    assert (files.command, files.imported_from, files.enabled) == ("npx", "Claude Desktop", False)  # imported servers arrive off
    assert files.arguments == ("-y", "@modelcontextprotocol/server-filesystem", "C:\\Users\\anna\\Desktop")
    brave = result.servers[1]
    assert brave.original_name == "Brave Search"
    assert McpImportNote.RENAMED in brave.notes
    assert list(brave.entry.environment.values()) == ["key-123"]
    (skip,) = result.skipped
    assert (skip.name, skip.reason) == ("empty", McpSkipReason.NOTHING_TO_START)


def test_vs_code_inputs_become_empty_values_and_the_server_waits_switched_off() -> None:
    result = McpImporter.parse(McpImportSource.VS_CODE, "mcp.json", VS_CODE, [])

    assert [s.entry.label for s in result.servers] == ["localtool", "viahttp", "withvars"]
    local = result.servers[0]
    assert list(local.entry.environment.values()) == [""]
    assert not local.entry.enabled
    assert McpImportNote.NEEDS_VALUE in local.notes
    assert McpImportNote.IGNORED_FIELDS in local.notes
    assert local.detail == "envFile"
    http = result.servers[1]
    assert http.entry.url == "http://localhost:7000/mcp"
    assert list(http.entry.headers.values()) == ["Bearer "]
    assert http.entry.imported_from == "VS Code"
    variables = result.servers[2]
    assert McpImportNote.HAS_PLACEHOLDERS in variables.notes
    assert not variables.entry.enabled
    (network,) = result.skipped
    assert (network.name, network.reason) == ("remote", McpSkipReason.NETWORK_SERVER)


def test_cursor_servers_keep_their_folder_a_switched_off_one_stays_off_and_a_network_one_is_skipped() -> None:
    result = McpImporter.parse(McpImportSource.CURSOR, "mcp.json", CURSOR, [])

    assert [s.entry.label for s in result.servers] == ["docs", "off"]
    assert result.servers[0].entry.working_folder == "/home/anna/docs"
    assert not result.servers[1].entry.enabled
    assert McpImportNote.WAS_OFF in result.servers[1].notes
    assert [s.reason for s in result.skipped] == [McpSkipReason.NETWORK_SERVER]
    assert all(s.entry.imported_from == "Cursor" for s in result.servers)


async def test_a_project_file_is_read_from_the_path_the_person_picks_and_labels_avoid_the_ones_taken(tmp_path: Path) -> None:
    path = tmp_path / ".mcp.json"
    path.write_text(PROJECT_FILE, encoding="utf-8")

    result = await importer_at(tmp_path).read(McpImportSource.PROJECT_FILE, str(path), ["local-api"])

    (server,) = result.servers
    assert server.entry.label == "local-api-2"
    assert server.entry.imported_from == ".mcp.json"
    assert list(server.entry.headers) == ["X-Key"]
    assert [s.reason for s in result.skipped] == [McpSkipReason.NETWORK_SERVER]


async def test_files_that_are_missing_broken_or_without_a_server_list_give_a_problem_not_a_throw(tmp_path: Path) -> None:
    broken = tmp_path / "broken.json"
    none = tmp_path / "none.json"
    broken.write_text("{ not json", encoding="utf-8")
    none.write_text('{"servers":{}}', encoding="utf-8")
    importer = importer_at(tmp_path)

    assert (await importer.read(McpImportSource.CURSOR, None, [])).problem == McpImportProblem.NOT_FOUND
    assert (await importer.read(McpImportSource.PROJECT_FILE, str(broken), [])).problem == McpImportProblem.UNREADABLE
    assert (await importer.read(McpImportSource.PROJECT_FILE, str(none), [])).problem == McpImportProblem.NO_SERVER_LIST


async def test_a_file_bigger_than_a_server_list_is_too_large_and_claude_codes_may_be_bigger(tmp_path: Path) -> None:
    big = tmp_path / "big.json"
    big.write_text('{"mcpServers":{},"pad":"' + "x" * (1024 * 1024) + '"}', encoding="utf-8")
    importer = importer_at(tmp_path)

    assert (await importer.read(McpImportSource.PROJECT_FILE, str(big), [])).problem == McpImportProblem.TOO_LARGE
    assert (await importer.read(McpImportSource.CLAUDE_CODE, str(big), [])).problem == McpImportProblem.NONE


def test_json_nested_deeper_than_32_levels_is_unreadable() -> None:
    deep = '{"mcpServers":{"a":{"command":"x","args":' + "[" * 40 + "]" * 40 + "}}}"

    assert McpImporter.parse(McpImportSource.CURSOR, "d.json", deep, []).problem == McpImportProblem.UNREADABLE


def test_every_config_shape_arrives_switched_off_and_not_trusted_whatever_the_file_says() -> None:
    shapes = [
        McpImporter.parse(McpImportSource.CLAUDE_DESKTOP, "x.json", CLAUDE_DESKTOP, []),
        McpImporter.parse(McpImportSource.VS_CODE, "mcp.json", VS_CODE, []),
        McpImporter.parse(McpImportSource.CURSOR, "mcp.json", CURSOR, []),
        McpImporter.parse(McpImportSource.PROJECT_FILE, ".mcp.json", PROJECT_FILE, []),
        McpImporter.parse(McpImportSource.CLAUDE_CODE, ".claude.json", CLAUDE_DESKTOP, []),
        McpImporter.parse(McpImportSource.WINDSURF, "mcp_config.json", CURSOR, []),
        McpImporter.parse(McpImportSource.GEMINI_CLI, "settings.json", CURSOR, []),
        McpImporter.parse(McpImportSource.LM_STUDIO, "mcp.json", CURSOR, []),
    ]

    everything = [c for s in shapes for c in s.servers]
    assert len(everything) >= 12
    assert all(not c.entry.enabled for c in everything)
    assert all(not c.entry.trusted for c in everything)
    assert all(len(c.entry.tool_classes) == 0 for c in everything)
    assert all(not c.entry.reviewed for c in everything)


def test_nothing_is_added_by_reading(tmp_path: Path) -> None:
    store = MemoryMcpServerStore()
    before = sorted(tmp_path.iterdir())

    McpImporter.parse(McpImportSource.CLAUDE_DESKTOP, "x", CLAUDE_DESKTOP, [s.label for s in asyncio.run(store.list())])

    assert asyncio.run(store.list()) == []
    assert sorted(tmp_path.iterdir()) == before


def test_each_program_is_looked_for_where_its_vendor_keeps_the_list_on_each_os() -> None:
    def env(name: str) -> str | None:
        return {"APPDATA": r"C:\Users\a\AppData\Roaming", "LOCALAPPDATA": r"C:\Users\a\AppData\Local"}.get(name)

    windows = McpImportLocations(McpOs.WINDOWS, env, r"C:\Users\a", lambda _: [r"C:\Users\a\AppData\Local\Packages\Claude_x"])
    mac = McpImportLocations(McpOs.MAC_OS, lambda _: None, "/Users/a")
    linux = McpImportLocations(McpOs.LINUX, lambda _: None, "/home/a")
    xdg = McpImportLocations(McpOs.LINUX, lambda n: "/cfg" if n == "XDG_CONFIG_HOME" else None, "/home/a")

    def p(paths: list[str]) -> list[str]:
        return [x.replace("\\", "/") for x in paths]

    assert p(windows.paths_of(McpImportSource.CLAUDE_DESKTOP)) == [
        "C:/Users/a/AppData/Roaming/Claude/claude_desktop_config.json",
        "C:/Users/a/AppData/Local/Packages/Claude_x/LocalCache/Roaming/Claude/claude_desktop_config.json",
    ]
    assert p(windows.paths_of(McpImportSource.VS_CODE)) == ["C:/Users/a/AppData/Roaming/Code/User/mcp.json"]
    assert p(windows.paths_of(McpImportSource.CURSOR)) == ["C:/Users/a/.cursor/mcp.json"]
    assert p(mac.paths_of(McpImportSource.CLAUDE_DESKTOP)) == [
        "/Users/a/Library/Application Support/Claude/claude_desktop_config.json"
    ]
    assert p(mac.paths_of(McpImportSource.VS_CODE)) == ["/Users/a/Library/Application Support/Code/User/mcp.json"]
    assert p(mac.paths_of(McpImportSource.CURSOR)) == ["/Users/a/.cursor/mcp.json"]
    assert p(linux.paths_of(McpImportSource.CLAUDE_DESKTOP)) == ["/home/a/.config/Claude/claude_desktop_config.json"]
    assert p(linux.paths_of(McpImportSource.VS_CODE)) == ["/home/a/.config/Code/User/mcp.json"]
    assert p(xdg.paths_of(McpImportSource.VS_CODE)) == ["/cfg/Code/User/mcp.json"]
    assert linux.paths_of(McpImportSource.PROJECT_FILE) == []


def test_the_names_of_the_programs_are_the_origins() -> None:
    assert [source_name(s) for s in McpImportSource] == [
        "Claude Desktop",
        "VS Code",
        "Cursor",
        ".mcp.json",
        "Windsurf",
        "Claude Code",
        "Gemini CLI",
        "LM Studio",
    ]
    assert current_os() in tuple(McpOs)


async def test_commas_inside_strings_survive_a_file_and_trailing_commas_outside_are_accepted(tmp_path: Path) -> None:
    path = tmp_path / "commas.json"
    path.write_text(
        '{"mcpServers": {"tool": {"command": "node", "args": ["a,}", "x,]",], "env": {"V": "p,}",},},},}', encoding="utf-8"
    )

    result = await importer_at(tmp_path).read(McpImportSource.PROJECT_FILE, str(path), [])

    (server,) = result.servers
    assert server.entry.arguments == ("a,}", "x,]")
    assert dict(server.entry.environment) == {"V": "p,}"}


def _small(_path: str) -> int:
    return 10


async def test_the_read_is_bounded_to_the_limit_plus_one_byte_whatever_the_size_check_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    big = tmp_path / "grows.json"
    big.write_text('{"mcpServers":{},"pad":"' + "x" * (1024 * 1024) + '"}', encoding="utf-8")
    monkeypatch.setattr("os.path.getsize", _small)

    result = await importer_at(tmp_path).read(McpImportSource.PROJECT_FILE, str(big), [])

    assert result.problem == McpImportProblem.TOO_LARGE
