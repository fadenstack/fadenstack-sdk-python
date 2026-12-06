"""How a scan shows and compares addresses and programs. .NET: `McpAddresses` (`McpScanMatching.cs`); its cases are tested through
`McpScannerTests` there, and are given their own tests here."""

from __future__ import annotations

from fadenstack.mcp.scan_matching import display, same_address, same_program, where
from fadenstack.mcp.servers import record_of


def test_an_address_is_shown_without_user_query_or_fragment_and_a_long_segment_is_an_ellipsis() -> None:
    assert display("http://localhost:4000/mcp") == "http://localhost:4000/mcp"
    assert display("https://x.example.com/mcp?key=SECRET#frag") == "https://x.example.com/mcp"
    assert display("https://u:pw@x.example.com/abcdefghijklmnopqrstuvwxyz/mcp") == "https://x.example.com/…/mcp"
    assert display("http://127.0.0.1:80/") == "http://127.0.0.1"
    assert display("http://[::1]:6001/sse") == "http://[::1]:6001/sse"
    assert display("not an address") == "(address)"
    assert display("ftp://example.com/x") == "(address)"


def test_a_program_is_shown_with_its_file_name_and_arguments_without_secrets() -> None:
    entry = record_of(
        label="gh",
        command=r"C:\Tools\npx.cmd",
        arguments=["-y", "--token", "VALUE", "--api-key=VALUE", "postgres://u:p@db/x"],
        environment={"K": "ENVSECRET"},
    )
    assert where(entry) == "npx.cmd -y --token … --api-key=… …"

    other = record_of(label="o", command="tool", arguments=["--mine=ENVSECRET", "x" * 50], environment={"K": "ENVSECRET"})
    assert where(other) == "tool … " + "x" * 40 + "…"


def test_at_most_six_arguments_are_shown() -> None:
    entry = record_of(label="a", command="/usr/bin/tool", arguments=["1", "2", "3", "4", "5", "6", "7", "8"])

    assert where(entry) == "tool 1 2 3 4 5 6 …"


def test_an_address_entry_is_shown_as_its_address() -> None:
    assert where(record_of(label="a", url="https://x.example.com/mcp?k=1")) == "https://x.example.com/mcp"


def test_the_same_address_ignores_loopback_names_a_trailing_slash_and_case() -> None:
    assert same_address("http://LOCALHOST:7000/mcp/", "http://127.0.0.1:7000/mcp")
    assert same_address("http://[::1]:7000/mcp", "http://localhost:7000/mcp")
    assert not same_address("http://localhost:7000/mcp", "http://localhost:7001/mcp")
    assert not same_address("http://localhost:7000/mcp", "https://localhost:7000/mcp")
    assert not same_address("http://localhost:7000/mcp?a=1", "http://localhost:7000/mcp")
    assert not same_address("nonsense", "nonsense")
    assert not same_address(None, None)


def test_the_same_program_needs_the_same_arguments_and_on_windows_ignores_case_and_extension() -> None:
    a = record_of(label="a", command=r"C:\Tools\NPX.cmd", arguments=["-y", "fs"])
    b = record_of(label="b", command="c:/tools/npx", arguments=["-y", "fs"])
    c = record_of(label="c", command="c:/tools/npx", arguments=["-y"])

    assert same_program(a, b, windows=True)
    assert not same_program(a, b, windows=False)
    assert not same_program(b, c, windows=True)
    assert not same_program(a, record_of(label="u", url="http://localhost:1/mcp"), windows=True)
