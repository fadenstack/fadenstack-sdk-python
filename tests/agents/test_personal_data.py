"""What the export reads of the person's other data. Added for the port: TypeScript's `test/personalExport.test.ts` runs the
whole export over IndexedDB (`fake-indexeddb`), which has no counterpart here; the cases below test the allowlist reader over
files, as .NET's export (`DataRights.cs`) reads them, and the pure functions of `personalData.ts`.

Not yet ported: the export itself (`dataRights.ts`, `DataRights.cs`) and the cases of `personalExport.test.ts` that go through it;
the databases of the modules that are not ported yet (skills, MCP servers, provenance, the log).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents.personal_data import (
    ALLOWED,
    PersonalDatabases,
    is_plain_data,
    mcp_server_for_export,
    read_personal_databases,
    safe_address,
)
from fadenstack.agents.user_data import PrincipalIds
from fadenstack.client.storage import paths


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path):
        yield


# -- is_plain_data -------------------------------------------------------------------------------------------------------


def test_what_is_plain_data() -> None:
    plain: list[object] = [None, "x", True, 3, 1.5, [], {}, {"a": [1, {"b": None}]}, (1, 2)]
    not_plain: list[object] = [float("nan"), float("inf"), b"x", object(), {"a": object()}, [object()], {1, 2}]
    assert all(is_plain_data(v) for v in plain)
    assert not any(is_plain_data(v) for v in not_plain)


def test_data_nested_deeper_than_thirty_two_levels_is_not_plain() -> None:
    value: object = 1
    for _ in range(32):
        value = [value]
    assert is_plain_data(value)
    assert not is_plain_data([value])


# -- safe_address --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com/mcp", "https://example.com/mcp"),
        ("https://user:secret@example.com:8443/mcp?token=abc#frag", "https://example.com:8443/mcp"),
        ("http://EXAMPLE.com", "http://example.com/"),
        ("https://example.com:443/a/", "https://example.com/a/"),
        ("http://example.com:80/a", "http://example.com/a"),
        ("http://[::1]:11434/v1", "http://[::1]:11434/v1"),
        ("https://example.com/a/./b/../c", "https://example.com/a/c"),
        ("  https://example.com/x  ", "https://example.com/x"),
        ("ftp://example.com/x", None),
        ("file:///etc/passwd", None),
        ("not a url", None),
        ("https:///nohost", None),
        ("", None),
        (None, None),
        (5, None),
    ],
)
def test_the_address_has_no_user_password_query_or_fragment(url: object, expected: str | None) -> None:
    assert safe_address(url) == expected


# -- mcp_server_for_export -----------------------------------------------------------------------------------------------


def test_an_mcp_server_goes_out_with_the_named_fields_only() -> None:
    row = {
        "label": "Docs",
        "url": "https://user:pw@mcp.example.com/sse?key=1",
        "enabled": True,
        "trusted": False,
        "reviewed": True,
        "plainHttpInLan": False,
        "callTimeoutS": 30,
        "importedFrom": "claude-desktop",
        "toolClasses": {"read_page": "read", "write_page": "write", "wipe": "destructive"},
        "headerNames": ["Authorization", 3, "X-Key"],
        "sealed": "SECRET-HEADER-VALUES",
        "headers": {"Authorization": "Bearer abc"},
        "env": {"TOKEN": "abc"},
    }
    assert mcp_server_for_export(row) == {
        "label": "Docs",
        "url": "https://mcp.example.com/sse",
        "enabled": True,
        "trusted": False,
        "reviewed": True,
        "plainHttpInLan": False,
        "callTimeoutS": 30,
        "importedFrom": "claude-desktop",
        "toolClasses": {"read_page": "read", "write_page": "write"},
        "headerNames": ["Authorization", "X-Key"],
    }


def test_an_mcp_row_that_is_not_an_object_or_has_wrong_kinds_leaves_the_field_out() -> None:
    assert mcp_server_for_export(None) is None
    assert mcp_server_for_export("x") is None
    assert (
        mcp_server_for_export({"label": 3, "url": "ftp://x", "enabled": "yes", "callTimeoutS": float("nan"), "toolClasses": []})
        == {}
    )


# -- read_personal_databases ---------------------------------------------------------------------------------------------


def write(folder: Path, name: str, text: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(text.encode("utf-8"))


def person(tmp_path: Path, *parts: str) -> Path:
    return Path(tmp_path, "data", "users", "u-1", *parts)


async def test_nothing_is_read_where_the_person_has_no_folder(tmp_path: Path) -> None:
    assert await read_personal_databases(PrincipalIds("t-1", "u-1")) == PersonalDatabases({}, 0, 0, 0)
    assert not Path(tmp_path, "data", "users").exists()  # reading creates nothing  # noqa: ASYNC240


async def test_the_preferences_and_the_apps_are_read_file_by_file(tmp_path: Path) -> None:
    write(person(tmp_path, "preferences"), "reasoning.json", '{"docs":"high"}')
    write(person(tmp_path, "preferences"), "retention.json", '{"autoDelete":true,"maxAgeDays":90,"maxSessions":50}')
    write(person(tmp_path, "apps"), "docs.json", '{"name":"Docs","slug":"docs"}')
    result = await read_personal_databases(PrincipalIds("t-1", "u-1"))
    assert result == PersonalDatabases(
        databases={
            "preferences": {
                "reasoning": [{"docs": "high"}],
                "retention": [{"autoDelete": True, "maxAgeDays": 90, "maxSessions": 50}],
            },
            "apps": {"docs": [{"name": "Docs", "slug": "docs"}]},
        },
        found=2,
        records=3,
        unreadable=0,
    )


async def test_what_is_not_on_the_list_is_never_read(tmp_path: Path) -> None:
    write(person(tmp_path, "keys"), "data.key", '{"key":"SECRET"}')
    write(person(tmp_path, "sessions", "docs"), "s1.jsonl", "line")
    write(person(tmp_path, "approvals"), "docs.json", '{"tool":"x"}')
    write(person(tmp_path, "audit"), "tool-calls.json", "{}")
    write(person(tmp_path, "mcp"), "servers.dat", "sealed")
    write(person(tmp_path, "preferences", "nested"), "inner.json", '{"deep":1}')  # only the files directly in the folder
    write(person(tmp_path, "preferences"), ".reasoning.json.0123.tmp", "{}")  # a write in progress
    write(person(tmp_path, "preferences"), "reasoning.json.lock", "")
    write(person(tmp_path, "preferences"), "notes.txt", "text")
    result = await read_personal_databases(PrincipalIds("t-1", "u-1"))
    assert result == PersonalDatabases({"preferences": {}}, 1, 0, 0)
    assert "SECRET" not in json.dumps(result.databases)
    assert {allowed.folder for allowed in ALLOWED} == {"preferences", "apps"}


async def test_a_file_that_is_damaged_is_counted_not_handed_over(tmp_path: Path) -> None:
    folder = person(tmp_path, "preferences")
    write(folder, "good.json", "[1,2]")
    write(folder, "damaged.json", "{not json")
    write(folder, "nan.json", '{"a":NaN}')
    write(folder, "deep.json", "[" * 40 + "]" * 40)
    result = await read_personal_databases(PrincipalIds("t-1", "u-1"))
    assert result.databases == {"preferences": {"good": [[1, 2]]}}
    assert (result.found, result.records, result.unreadable) == (1, 1, 3)


async def test_a_server_that_names_no_user_has_the_shared_folder(tmp_path: Path) -> None:
    write(Path(tmp_path, "data", "preferences"), "reasoning.json", '{"docs":"low"}')
    write(person(tmp_path, "preferences"), "reasoning.json", '{"docs":"high"}')
    result = await read_personal_databases(None)
    assert result.databases == {"preferences": {"reasoning": [{"docs": "low"}]}}


async def test_one_person_never_reads_anothers(tmp_path: Path) -> None:
    write(person(tmp_path, "preferences"), "reasoning.json", '{"docs":"high"}')
    other = await read_personal_databases(PrincipalIds("t-1", "u-2"))
    assert other.databases == {}
    marked = await read_personal_databases(PrincipalIds("standalone", paths.governed_user_id("standalone")))
    assert marked.databases == {}
