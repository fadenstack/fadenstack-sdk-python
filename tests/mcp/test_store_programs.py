"""The program entries of the list the .NET apps share: what .NET writes survives a save of this SDK key for key, and what
this SDK writes for a program has .NET's keys in .NET's order and reads back there. .NET: `McpStoreFormatTests`,
`McpSharedListTests` and `McpStoreTests` (the program parts).

PARITY: the file is compared as the JSON text the store writes (the keys in the order of the text), the way a reader of the
other SDK sees it. The one key only this SDK writes is `reviewed` (an imported server that is not switched on yet): a .NET save
drops it, and the test of the order leaves it out by saving a reviewed server.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fadenstack.mcp import FileMcpServerStore, StoredMcpServer
from fadenstack.mcp.program_pin import McpProgramPin

from .rig import server
from .test_store import FILE, Reversing, read_file, write_file

DOTNET_PROGRAM: dict[str, Any] = {
    "label": "notes-db",
    "enabled": True,
    "command": "node",
    "arguments": ["server.js", "--token=abc"],
    "workingFolder": "C:\\work",
    "environment": [{"name": "API_KEY", "value": "s3cret-key-123"}, {"name": "API_KEY", "value": "second"}],
    "headers": [],
    "callTimeoutSeconds": 90,
    "origin": "Cursor",
    "trusted": True,
    "toolClasses": {"read_file": "read"},
    "plainHttpInLan": False,
    "programPin": {
        "path": "C:\\tools\\node.exe",
        "sha256": "ab" * 32,
        "scriptPath": "C:\\work\\server.js",
        "scriptSha256": "cd" * 32,
        "pinnedAt": "2026-12-01T10:00:00.1234567+00:00",
        "futurePinKey": [1, 2],
    },
    "futureKey": {"later": True},
}
OTHER: dict[str, Any] = {
    "label": "web",
    "enabled": False,
    "arguments": [],
    "environment": [],
    "url": "https://mcp.example.com/mcp",
    "headers": [{"name": "Authorization", "value": "Bearer s3cret-header"}],
    "callTimeoutSeconds": 120,
    "origin": "typed",
}


def store_of(folder: Path) -> FileMcpServerStore:
    return FileMcpServerStore(folder, Reversing())


async def need(store: FileMcpServerStore, label: str) -> StoredMcpServer:
    found = await store.get(label)
    assert found is not None
    return found


async def test_a_program_the_dotnet_apps_wrote_is_listed_with_everything_it_holds(tmp_path: Path) -> None:
    write_file(tmp_path, {"version": 1, "servers": [DOTNET_PROGRAM, OTHER]})

    notes = await need(store_of(tmp_path), "notes-db")

    assert (notes.is_program, notes.command, notes.arguments, notes.working_folder) == (
        True,
        "node",
        ("server.js", "--token=abc"),
        "C:\\work",
    )
    assert dict(notes.environment) == {"API_KEY": "second"}  # a name twice: the last value counts, as a dictionary does
    assert (notes.trusted, dict(notes.tool_classes), notes.call_timeout, notes.imported_from) == (
        True,
        {"read_file": "read"},
        timedelta(seconds=90),
        "Cursor",
    )
    assert notes.program_pin == McpProgramPin(
        path="C:\\tools\\node.exe",
        sha256="ab" * 32,
        script_path="C:\\work\\server.js",
        script_sha256="cd" * 32,
        pinned_at=datetime(2026, 12, 1, 10, 0, 0, 123456, tzinfo=UTC),
    )
    assert "s3cret" not in repr(notes)
    assert "node.exe" not in repr(notes)


async def test_a_save_of_another_server_leaves_a_dotnet_program_entry_as_it_was_key_for_key(tmp_path: Path) -> None:
    path = write_file(tmp_path, {"version": 1, "servers": [DOTNET_PROGRAM, OTHER]})
    before = read_file(path)["servers"][0]
    store = store_of(tmp_path)

    await store.save(replace(await need(store, "web"), enabled=True))
    await store.save(server("another", "https://a.example.com/"))
    await store.remove("another")

    after = read_file(path)["servers"][0]
    assert after == before
    assert list(after) == list(before)  # the keys keep their order too
    assert list(after["programPin"]) == list(before["programPin"])
    assert after["environment"] == DOTNET_PROGRAM["environment"]  # the duplicate stays while nothing about it changed


async def test_an_edit_of_a_programs_timeout_keeps_its_pin_and_the_keys_this_sdk_does_not_know(tmp_path: Path) -> None:
    path = write_file(tmp_path, {"version": 1, "servers": [DOTNET_PROGRAM]})
    store = store_of(tmp_path)
    notes = await need(store, "notes-db")

    await store.save(replace(notes, call_timeout=timedelta(seconds=45)))

    entry = read_file(path)["servers"][0]
    assert entry["callTimeoutSeconds"] == 45
    assert entry["programPin"] == DOTNET_PROGRAM["programPin"]  # the same program: not pinned again
    assert entry["futureKey"] == {"later": True}
    assert {k: v for k, v in entry.items() if k != "callTimeoutSeconds"} == {
        k: v for k, v in DOTNET_PROGRAM.items() if k != "callTimeoutSeconds"
    }


async def test_confirming_and_pinning_a_program_changes_the_pin_alone(tmp_path: Path) -> None:
    program = tmp_path / "bin" / "tool.exe"
    program.parent.mkdir()
    program.write_bytes(b"v2")
    entry: dict[str, Any] = {**DOTNET_PROGRAM, "command": str(program), "arguments": []}
    path = write_file(tmp_path / "list", {"version": 1, "servers": [entry]})
    store = store_of(tmp_path / "list")

    assert await store.repin("notes-db") is True  # "Use the new program"

    written = read_file(path)["servers"][0]
    assert written["programPin"]["path"] == str(program)
    assert written["programPin"]["sha256"] != DOTNET_PROGRAM["programPin"]["sha256"]
    assert list(written["programPin"]) == ["path", "sha256", "pinnedAt"]  # no script: the keys of a pin without one
    assert {k: v for k, v in written.items() if k != "programPin"} == {k: v for k, v in entry.items() if k != "programPin"}
    assert await store.pin_if_missing("notes-db", McpProgramPin(path="x", sha256="0" * 64, pinned_at=datetime.now(UTC))) is False


async def test_a_program_this_sdk_writes_has_the_keys_of_dotnet_in_its_order_and_reads_back(tmp_path: Path) -> None:
    program = tmp_path / "bin" / "tool.exe"
    script = tmp_path / "app" / "server.js"
    program.parent.mkdir()
    script.parent.mkdir()
    program.write_bytes(b"exe")
    script.write_bytes(b"js")
    store = store_of(tmp_path / "list")

    await store.save(
        server(
            "tool",
            "",
            command=str(program),
            arguments=(str(script), "--flag"),
            working_folder=str(tmp_path),
            environment={"KEY": "s3cret-env-value"},
            call_timeout=timedelta(seconds=30),
            imported_from="Cursor",
            trusted=True,
        )
    )

    document = read_file(tmp_path / "list" / FILE)
    entry = document["servers"][0]
    assert list(entry) == [
        "label",
        "enabled",
        "command",
        "arguments",
        "workingFolder",
        "environment",
        "headers",
        "callTimeoutSeconds",
        "origin",
        "trusted",
        "programPin",
    ]
    assert list(entry["programPin"]) == ["path", "sha256", "scriptPath", "scriptSha256", "pinnedAt"]
    assert entry["environment"] == [{"name": "KEY", "value": "s3cret-env-value"}]
    assert entry["arguments"] == [str(script), "--flag"]
    assert entry["programPin"]["path"] == str(program)
    assert entry["programPin"]["scriptPath"] == str(script)
    # the time as System.Text.Json writes a DateTimeOffset: the fraction without trailing zeros, then the offset
    pinned_at = entry["programPin"]["pinnedAt"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,7})?\+00:00", pinned_at) is not None
    # the file is sealed whole: no value is readable in it
    raw = (tmp_path / "list" / FILE).read_bytes()
    assert b"s3cret-env-value" not in raw
    assert b"tool.exe" not in raw
    again = await need(store_of(tmp_path / "list"), "tool")
    assert (again.command, again.arguments, dict(again.environment)) == (
        str(program),
        (str(script), "--flag"),
        {"KEY": "s3cret-env-value"},
    )
    assert again.program_pin is not None
    assert (again.program_pin.script_path, again.trusted, again.imported_from) == (str(script), True, "Cursor")


async def test_a_program_made_into_an_address_and_back_is_rewritten_with_the_keys_of_its_kind(tmp_path: Path) -> None:
    path = write_file(tmp_path, {"version": 1, "servers": [DOTNET_PROGRAM]})
    store = store_of(tmp_path)

    await store.save(server("notes-db", "https://a.example.com/"))
    as_address = read_file(path)["servers"][0]
    assert "command" not in as_address
    assert "programPin" not in as_address
    assert as_address["url"] == "https://a.example.com/"

    await store.save(server("notes-db", "", command="node", arguments=("x.js",)))
    as_program = read_file(path)["servers"][0]
    assert "url" not in as_program or as_program["url"] in ("", None)
    assert (as_program["command"], as_program["arguments"]) == ("node", ["x.js"])


async def test_two_apps_each_adding_a_program_keep_both(tmp_path: Path) -> None:
    first, second = store_of(tmp_path), store_of(tmp_path)

    await first.save(server("one", "", command="node", arguments=("a.js",)))
    await second.save(server("two", "", command="python", arguments=("b.py",)))

    assert [s.label for s in await first.list()] == ["one", "two"]
    assert [s.label for s in await second.list()] == ["one", "two"]
    document = json.dumps(read_file(tmp_path / FILE))
    assert '"command": "node"' in document
    assert '"command": "python"' in document
