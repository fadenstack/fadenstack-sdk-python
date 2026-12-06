"""Import: paste a JSON config; HTTP servers come in off, stdio ones are listed as not possible. TypeScript:
`packages/mcp/test/import.test.ts`.

PARITY: the stdio reason says "which this SDK does not do" where TypeScript says "which a browser cannot do" (a browser word,
PORTING.md section 6; `import_config.py` says so as well).
"""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest

from fadenstack.mcp import (
    McpConfigError,
    McpImportShape,
    McpImportSkipKind,
    McpServerRecord,
    McpServerState,
    McpStoreError,
    MemoryMcpServerStore,
    mcp_module,
    parse_mcp_config,
)

from .fake_server import FakeMcpServer
from .rig import ask, standalone

CLAUDE_DESKTOP = json.dumps(
    {
        "mcpServers": {
            "notes": {"url": "https://mcp.example.com/notes", "headers": {"Authorization": "Bearer abc"}},
            "files": {
                "command": "npx",
                "args": ["-y", "@modelcontextprotocol/server-filesystem", "C:\\Users"],
                "env": {"TOKEN": "t"},
            },
            "old-sse": {"type": "sse", "url": "https://mcp.example.com/sse"},
        }
    }
)

VS_CODE = """{
  // VS Code's mcp.json, with a comment and a trailing comma
  "inputs": [{ "id": "key", "type": "promptString" }],
  "servers": {
    "docs": { "type": "http", "url": "https://docs.example.com/mcp",
      "headers": { "X-Api-Key": "${input:key}", "X-Team": "red" } },
    "local-tool": { "type": "stdio", "command": "uvx", "args": ["mcp-server-time"] },
    "lan": { "type": "http", "url": "http://localhost:3001/mcp" },
  }
}"""


def test_reads_the_mcp_servers_shape_http_and_a_program_come_in_off_and_the_old_sse_transport_is_listed_as_skipped() -> None:
    """PARITY: TypeScript lists a program as skipped (a browser starts none); the .NET SDK, and so this one, takes it in, off and
    not reviewed, with its command, arguments and environment (`McpImportTests`: `filesystem`, `Brave Search`)."""
    result = parse_mcp_config(CLAUDE_DESKTOP)

    assert result.shape == McpImportShape.MCP_SERVERS
    assert result.servers == [
        McpServerRecord(
            label="notes",
            url="https://mcp.example.com/notes",
            headers={"Authorization": "Bearer abc"},
            enabled=False,
            trusted=False,
            tool_classes={},
            reviewed=False,
            imported_from="mcpServers",
        ),
        McpServerRecord(
            label="files",
            command="npx",
            arguments=("-y", "@modelcontextprotocol/server-filesystem", "C:\\Users"),
            environment={"TOKEN": "t"},
            enabled=False,
            trusted=False,
            tool_classes={},
            reviewed=False,
            imported_from="mcpServers",
        ),
    ]
    assert result.servers[1].is_program
    assert result.servers[1].program_pin is None  # the store pins it when it keeps it
    assert [(s.label, s.kind, s.reason) for s in result.skipped] == [
        ("old-sse", McpImportSkipKind.SSE, "It uses the old SSE transport, which this app does not support."),
    ]


def test_reads_vs_codes_servers_shape_with_its_type_comments_and_trailing_commas_and_leaves_out_a_placeholder_header() -> None:
    """PARITY: the program `local-tool` (`type: stdio`) comes in off, as .NET takes it; TypeScript skips it."""
    result = parse_mcp_config(VS_CODE)

    assert result.shape == McpImportShape.SERVERS
    assert [(s.label, s.url, dict(s.headers), s.imported_from) for s in result.servers] == [
        ("docs", "https://docs.example.com/mcp", {"X-Team": "red"}, "servers"),
        ("local-tool", "", {}, "servers"),
        ("lan", "http://localhost:3001/mcp", {}, "servers"),
    ]
    tool = result.servers[1]
    assert (tool.command, tool.arguments, tool.enabled, tool.reviewed) == ("uvx", ("mcp-server-time",), False, False)
    assert result.skipped == []
    assert result.notes == [
        "docs: the header 'X-Api-Key' was left out (its value is a placeholder this app cannot fill; add it by hand)."
    ]


def test_reads_vs_codes_settings_json_form_mcp_servers() -> None:
    result = parse_mcp_config('{"editor.fontSize":12,"mcp":{"servers":{"a":{"url":"https://a.example.com/mcp"}}}}')
    assert result.shape == McpImportShape.MCP_DOT_SERVERS
    assert [s.label for s in result.servers] == ["a"]


def test_brings_every_server_in_off_and_not_reviewed_whatever_the_other_app_said() -> None:
    result = parse_mcp_config(
        json.dumps(
            {
                "mcpServers": {
                    "a": {
                        "url": "https://a.example.com/",
                        "disabled": False,
                        "enabled": True,
                        "trusted": True,
                        "alwaysAllow": ["x"],
                    }
                }
            }
        )
    )
    first = result.servers[0]
    assert (first.enabled, first.reviewed, first.trusted, dict(first.tool_classes)) == (False, False, False, {})


def test_skips_what_is_not_usable_with_a_reason_and_never_puts_a_header_value_in_it() -> None:
    result = parse_mcp_config(
        json.dumps(
            {
                "mcpServers": {
                    "no url": {"type": "http"},
                    "bad url": {"url": "not a url"},
                    "plain": {"url": "http://mcp.example.com/", "headers": {"Authorization": "Bearer topsecret"}},
                    "creds": {"url": "https://user:pw@mcp.example.com/"},
                    "weird": {"type": "carrier-pigeon", "url": "https://a.example.com/"},
                    "bad name!": {"url": "https://a.example.com/"},
                    "number": 7,
                }
            }
        )
    )

    assert result.servers == []
    assert [(s.label, s.kind) for s in result.skipped] == [
        (label, McpImportSkipKind.INVALID) for label in ("no url", "bad url", "plain", "creds", "weird", "bad name!", "number")
    ]
    assert "topsecret" not in repr(result)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "nothing to import"),
        ("   ", "nothing to import"),
        ("not json", "not JSON"),
        ("[1,2]", "no 'mcpServers' or 'servers'"),
        ('{"other": {}}', "no 'mcpServers' or 'servers'"),
        ('{"mcpServers":{}}' + " " * (300 * 1024), "too long"),
    ],
)
def test_refuses_with_a_typed_error(text: str, message: str) -> None:
    with pytest.raises(McpConfigError, match=message):
        parse_mcp_config(text)


def test_keeps_the_first_of_two_entries_with_the_same_label_without_regard_to_case() -> None:
    result = parse_mcp_config(
        '{"mcpServers":{"Notes":{"url":"https://a.example.com/"},"notes":{"url":"https://b.example.com/"}}}'
    )
    assert [s.url for s in result.servers] == ["https://a.example.com/"]
    assert [(s.label, s.kind, s.reason) for s in result.skipped] == [
        ("notes", McpImportSkipKind.INVALID, "Another entry has the same label.")
    ]


def test_reads_at_most_100_servers() -> None:
    many = {f"s{i}": {"url": "https://a.example.com/"} for i in range(120)}
    result = parse_mcp_config(json.dumps({"mcpServers": many}))
    assert len(result.servers) == 100
    assert result.notes == ["Only the first 100 servers were read."]


async def test_keeps_the_http_servers_off_leaves_a_label_the_list_has_and_contacts_nothing_until_the_person_switches_one_on(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    rig = standalone(fake)
    await rig.module.add("Notes", fake.urls["legacy"], enabled=True)

    outcome = await rig.module.import_config(
        json.dumps(
            {
                "mcpServers": {
                    "notes": {"url": fake.urls["both"]},  # the label exists (without regard to case)
                    "docs": {"url": fake.urls["both"], "headers": {"X-Team": "red"}},
                    "tool": {"command": "uvx"},
                }
            }
        )
    )

    assert outcome.added == ["docs", "tool"]  # a program comes in too (PARITY: TypeScript skips it)
    assert outcome.existing == ["notes"]
    assert outcome.skipped == []
    kept = await rig.module.servers()
    assert [(s.label, s.enabled, s.reviewed) for s in kept] == [
        ("Notes", True, True),
        ("docs", False, False),
        ("tool", False, False),
    ]
    assert next(s for s in kept if s.label == "Notes").url == fake.urls["legacy"]  # the existing one was not replaced

    await ask(rig, "Hi")
    assert {s.label: s.state for s in rig.module.statuses} == {
        "docs": McpServerState.OFF,
        "Notes": McpServerState.RUNNING,
        "tool": McpServerState.OFF,  # the program was not started
    }
    assert all(s.path == "/legacy" for s in fake.seen)  # the imported one was never contacted


async def test_refuses_without_a_store() -> None:
    with pytest.raises(McpStoreError, match="keeps no list"):
        await mcp_module(store=False).import_config(CLAUDE_DESKTOP)
    with pytest.raises(McpConfigError):
        await mcp_module(store=MemoryMcpServerStore()).import_config("nope")


def test_a_comma_before_a_bracket_inside_a_string_is_kept_and_one_outside_is_dropped() -> None:
    result = parse_mcp_config('{"mcpServers": {"tool": {"command": "node", "args": ["a,}", "x,]", "q,\\"}",],},},}')

    (tool,) = result.servers
    assert tool.arguments == ("a,}", "x,]", 'q,"}')
