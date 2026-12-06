"""The person's servers on disk: the .NET SDK's file, `users/<user>/mcp/servers.dat`, sealed whole by the secret protector, read
again under a lock before every change, with an audit log beside it; the rules a server must keep. TypeScript:
`packages/mcp/test/store.test.ts`. .NET: `McpStoreTests`, `McpStoreFormatTests` (the file format), `McpSharedListTests` (several
apps, one list) in `tests/Fadenstack.Mcp.Tests`.

PARITY (what the .NET file store does differently from TypeScript's IndexedDB store; each case below that depends on it says so):

- The whole file is sealed, not only the header values, so the address and the header names are unreadable too (TypeScript keeps
  them readable "for the list to show").
- A key that is gone, or another key, makes the whole file unreadable (`unreadable`, an empty list, the file kept aside as
  `servers.dat.unreadable` at the next save); there is no single record that opens without its headers (`headers_unreadable`
  is only set by a store that seals per record).
- A protector that fails to seal does not make `save` fail: the list stays in memory for the run, as .NET's does.
- The listing is by label (TypeScript's too); the file keeps its own order, which a rename keeps.
- Entries this SDK does not run (a program with its command, arguments, environment and pin; a key a later version wrote) stay in
  the file as they are: see "an entry this SDK does not run".
- .NET's own rules of an entry (`McpServerValidator`: a label of a-z, digits and hyphens up to 32; a timeout of 5 to 600 seconds;
  commands, folders) are not the module's: TypeScript's rules apply (`check_server`), and a label that is valid here but not
  there (`My Notes`) is kept by this store and dropped by a .NET save.

Not portable (a browser's):

- "seals with the person's own key (the one the sessions use), and keeps it across opens": the key database. The part that reads
  the headers back after the store is opened again is below.
- "does not decrypt a record moved to another label": a per-record seal with the label as additional data. The file is sealed
  whole.
- "picks IndexedDB where there is one and memory where there is not": the choice is the protector's `encrypts` (below).
- sharedList: "does not tell a context of another person's database, nor where broadcasting is off": a `BroadcastChannel`. The
  person's own folder is below.

Not ported from .NET (`McpStoreTests`): the validator of programs (command, working folder, environment names, a timeout of 5 to
600 seconds), `LabelFrom` and `FreeLabel`, and the host rows (`McpHost`), none of which this round runs.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from fadenstack.agents.user_data import PrincipalIds
from fadenstack.client.storage import paths
from fadenstack.mcp import (
    MCP_AUDIT_MAX,
    FileMcpServerStore,
    McpAuditEntry,
    McpConfigError,
    McpStoreError,
    MemoryMcpServerStore,
    RaisedClass,
    StoredMcpServer,
    UserMcpServerStore,
    check_server,
    mcp_module,
    open_mcp_server_store,
)
from fadenstack.secrets import SecretProtectionError

from .rig import server

SECRET = "Bearer s3cret-token-value-0123456789"
FILE = "servers.dat"


class Reversing:
    """Reverses the bytes: unreadable as text, and "encrypts" for the store's purposes (.NET: `Reversing`)."""

    def __init__(self, encrypts: bool = True) -> None:
        self.encrypts = encrypts

    def protect(self, data: bytes) -> bytes:
        return data[::-1]

    def unprotect(self, data: bytes) -> bytes:
        return data[::-1]


class Failing:
    """A protector that cannot seal (no key)."""

    encrypts = True

    def protect(self, data: bytes) -> bytes:
        raise SecretProtectionError("no key")

    def unprotect(self, data: bytes) -> bytes:
        raise SecretProtectionError("no key")


def write_file(folder: Path, document: Any) -> Path:
    """A file as .NET would have left it: the JSON, sealed."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / FILE
    text = document if isinstance(document, str) else json.dumps(document, separators=(",", ":"))
    path.write_bytes(Reversing().protect(text.encode("utf-8")))
    return path


def read_file(path: Path) -> Any:
    return json.loads(Reversing().unprotect(path.read_bytes()).decode("utf-8"))


def labels(listed: list[StoredMcpServer]) -> list[str]:
    return [s.label for s in listed]


# ---- TypeScript: the person's servers (store.test.ts) ----


async def test_adds_lists_and_removes_a_server_by_label_with_its_headers_back_in_the_clear(tmp_path: Path) -> None:
    store = FileMcpServerStore(tmp_path, Reversing())

    await store.save(server("zeta", "https://z.example.com/mcp"))
    await store.save(
        server(
            "alpha",
            "https://a.example.com/mcp",
            headers={"Authorization": SECRET, "X-Team": "red"},
            trusted=True,
            tool_classes={"read_it": RaisedClass.READ},
        )
    )
    await store.save(server("alpha", "https://a.example.com/v2", headers={"Authorization": SECRET}))  # the same label replaces

    alpha, zeta = await store.list()
    assert alpha == StoredMcpServer(
        label="alpha",
        url="https://a.example.com/v2",
        headers={"Authorization": SECRET},
        enabled=True,
        trusted=False,
        tool_classes={},
        reviewed=True,
    )
    assert zeta.label == "zeta"
    found = await store.get("alpha")
    assert found is not None
    assert dict(found.headers) == {"Authorization": SECRET}
    assert await store.get("nothing") is None
    assert await store.remove("zeta") is True
    assert await store.remove("zeta") is False
    assert labels(await store.list()) == ["alpha"]


async def test_does_not_keep_a_header_value_readable_in_the_stored_file(tmp_path: Path) -> None:
    store = FileMcpServerStore(tmp_path, Reversing())
    await store.save(
        server("notes", "https://mcp.example.com/mcp", headers={"Authorization": SECRET, "X-Api-Key": "key-0123456789-abcdef"})
    )

    raw = (tmp_path / FILE).read_bytes()

    # PARITY: the whole file is sealed, so the address and the header names are unreadable too (TypeScript: readable)
    for needle in ("s3cret", "Bearer", "key-0123456789", "https://mcp.example.com/mcp", "Authorization"):
        assert needle.encode() not in raw
    assert b'"servers"' not in raw
    assert b'"servers"' in Reversing().unprotect(raw)  # and it is the sealed JSON, not an empty file


async def test_reads_the_headers_back_when_the_store_is_opened_again(tmp_path: Path) -> None:
    first = FileMcpServerStore(tmp_path, Reversing())
    await first.save(server("notes", "https://mcp.example.com/mcp", headers={"Authorization": SECRET}))
    first.close()

    second = FileMcpServerStore(tmp_path, Reversing())
    found = await second.get("notes")
    assert found is not None
    assert dict(found.headers) == {"Authorization": SECRET}


async def test_keeps_a_folder_per_person_and_standalone_is_its_own_person(tmp_path: Path) -> None:
    person: PrincipalIds | None = None
    store = UserMcpServerStore(lambda: person, Reversing())
    await store.save(server("mine", "https://a.example.com/"))
    person = PrincipalIds(tenant_id="t1", user_id="anna")
    await store.save(server("annas", "https://b.example.com/", headers={"Authorization": SECRET}))
    person = PrincipalIds(tenant_id="t1", user_id="ben")

    assert await store.list() == []  # another person sees nothing
    person = PrincipalIds(tenant_id="t1", user_id="anna")
    assert labels(await store.list()) == ["annas"]
    person = None
    assert labels(await store.list()) == ["mine"]
    assert os.path.isfile(os.path.join(paths.user_folder("anna"), "mcp", FILE))  # noqa: ASYNC240
    assert os.path.isfile(os.path.join(paths.user_folder("standalone"), "mcp", FILE))  # noqa: ASYNC240
    store.close()


@pytest.mark.xfail(
    strict=True,
    reason="PARITY: the .NET file is sealed whole, so a key that is gone makes the whole list unreadable (`unreadable`), not one "
    "record open without its headers (`headers_unreadable`)",
)
async def test_lists_a_record_whose_key_is_gone_without_its_headers_and_off(tmp_path: Path) -> None:
    store = FileMcpServerStore(tmp_path, Reversing())
    await store.save(server("notes", "https://mcp.example.com/mcp", headers={"Authorization": SECRET}))
    # the key is gone: another protector
    again = FileMcpServerStore(tmp_path, Failing())

    [kept] = await again.list()

    assert (kept.label, dict(kept.headers), kept.enabled, kept.headers_unreadable) == ("notes", {}, False, True)


async def test_keeps_a_list_it_cannot_read_aside_instead_of_over_writing_it(tmp_path: Path) -> None:
    """The .NET shape of the case above: what a lost key leaves."""
    store = FileMcpServerStore(tmp_path, Reversing())
    await store.save(server("notes", "https://mcp.example.com/mcp", headers={"Authorization": SECRET}))
    before = (tmp_path / FILE).read_bytes()

    again = FileMcpServerStore(tmp_path, Failing())

    assert again.unreadable is True
    assert await again.list() == []
    assert (tmp_path / FILE).read_bytes() == before  # nothing is written until something is saved


@pytest.mark.xfail(
    strict=True,
    reason="PARITY: a protector that cannot seal does not make `save` fail; the .NET store keeps the list in memory for the run "
    "(and never writes the headers in the clear)",
)
async def test_refuses_to_keep_headers_it_cannot_seal_rather_than_keep_them_in_the_clear(tmp_path: Path) -> None:
    store = FileMcpServerStore(tmp_path, Failing())

    with pytest.raises(SecretProtectionError):
        await store.save(server("notes", "https://a.example.com/", headers={"Authorization": SECRET}))


async def test_never_writes_headers_it_cannot_seal_in_the_clear(tmp_path: Path) -> None:
    """What the .NET store does instead of refusing: the list stays in memory, and the folder holds nothing readable."""
    store = FileMcpServerStore(tmp_path, Failing())

    await store.save(server("notes", "https://a.example.com/", headers={"Authorization": SECRET}))

    for where, _, files in os.walk(tmp_path):
        for name in files:
            assert b"s3cret" not in (Path(where) / name).read_bytes()
    await store.save(server("plain", "https://a.example.com/"))  # a server without headers has nothing to seal
    assert labels(await store.list()) == ["notes", "plain"]


@pytest.mark.parametrize(
    "kind",
    [
        pytest.param(
            "file",
            marks=pytest.mark.xfail(
                strict=True, reason="PARITY: the shared file holds lowercase labels only (.NET's reader leaves out the rest)"
            ),
        ),
        "memory",
    ],
)
async def test_takes_a_label_without_regard_to_case_once_and_renames_in_one_step(tmp_path: Path, kind: str) -> None:
    store = FileMcpServerStore(tmp_path, Reversing()) if kind == "file" else MemoryMcpServerStore()

    await store.save(server("Notes", "https://a.example.com/"))
    with pytest.raises(McpStoreError):
        await store.save(server("notes", "https://b.example.com/"))
    await store.save(server("Files", "https://b.example.com/"), "Notes")  # a rename
    assert labels(await store.list()) == ["Files"]
    store.close()


async def test_tells_the_listeners_about_a_change_and_a_listener_that_fails_does_not_fail_it() -> None:
    store = MemoryMcpServerStore()
    told = 0

    def bad() -> None:
        nonlocal told
        told += 1
        raise RuntimeError("a bad listener")

    stop = store.on_changed(bad)
    await store.save(server("a", "https://a.example.com/"))
    await store.remove("a")
    stop()
    await store.save(server("b", "https://a.example.com/"))
    assert told == 2


def test_keeps_the_list_in_memory_where_the_protector_does_not_encrypt() -> None:
    """TypeScript picks IndexedDB or memory by the browser; here the protector decides (`keeps_on_disk`)."""
    assert isinstance(open_mcp_server_store(None, Reversing()), UserMcpServerStore)
    assert FileMcpServerStore.for_standalone(Reversing(True)).keeps_on_disk is True
    assert FileMcpServerStore.for_standalone(Reversing(False)).keeps_on_disk is False


# ---- TypeScript: the rules a server must keep (store.test.ts) ----

LONG = "https://a.example.com/" + "a" * 2100


@pytest.mark.parametrize(
    ("label", "url", "headers", "message"),
    [
        ("", "https://a.example.com/", None, "needs a label"),
        (" x", "https://a.example.com/", None, "A label is"),
        ("x" * 41, "https://a.example.com/", None, "A label is"),
        ("x<y>", "https://a.example.com/", None, "A label is"),
        ("x", "ftp://a.example.com/", None, "http or https"),
        ("x", "javascript:alert(1)", None, "http or https"),
        ("x", "", None, "not a web address"),
        ("x", LONG, None, "too long"),
        ("x", "https://a.example.com/", {"Bad Name": "v"}, "header name"),
        ("x", "https://a.example.com/", {"Host": "evil"}, "set by the transport"),
        ("x", "https://a.example.com/", {"Authorization": "a\nb"}, "not valid"),
    ],
)
def test_refuses_a_server_that_breaks_a_rule(label: str, url: str, headers: dict[str, str] | None, message: str) -> None:
    with pytest.raises(McpConfigError, match=message):
        check_server(label, url, headers)


def test_never_puts_a_header_value_in_an_error() -> None:
    with pytest.raises(McpConfigError) as error:
        check_server("x", "https://a.example.com/", {"Authorization": "line one\nSECRET-VALUE"})
    assert "SECRET-VALUE" not in str(error.value)


def test_allows_plain_http_for_this_computer_https_anywhere_and_keeps_a_local_network_host_to_wait_for_the_switch() -> None:
    for url in (
        "http://localhost:3000/mcp",
        "http://127.0.0.1/mcp",
        "http://[::1]:8080/mcp",
        "https://a.example.com/mcp",
        "http://10.0.0.5/mcp",
    ):
        check_server("x", url)
    with pytest.raises(McpConfigError, match="plain http"):
        check_server("x", "http://localhost.evil.com/mcp")
    with pytest.raises(McpConfigError, match="plain http"):
        check_server("x", "http://10.0.0.5/mcp", {"X-Key": "k"})


def test_does_not_print_a_header_value() -> None:
    """.NET: `A_secret_is_not_printed_by_the_entry_or_its_pairs`."""
    record = server("notes", "https://a.example.com/", headers={"Authorization": SECRET, "X-Key": "key-123"})

    printed = repr(record) + str(record) + repr(replace(record, enabled=False))

    assert "s3cret" not in printed
    assert "key-123" not in printed


# ---- .NET: McpStoreTests ----


async def test_the_list_survives_a_new_store_and_the_file_holds_no_plain_text(tmp_path: Path) -> None:
    store = FileMcpServerStore(tmp_path, Reversing())
    await store.save(
        server(
            "notes-db", "https://mcp.example.com/mcp", headers={"Authorization": "Bearer s3cret-header"}, imported_from="Cursor"
        )
    )
    await store.save(server("local-web", "http://127.0.0.1:8123/mcp", headers={"Authorization": "Bearer s3cret-header"}))
    await store.save(replace(await _need(store, "local-web"), enabled=False))

    text = (tmp_path / FILE).read_bytes().decode("latin-1")
    assert "s3cret" not in text
    assert "notes-db" not in text
    assert "http" not in text

    again = FileMcpServerStore(tmp_path, Reversing())
    assert labels(await again.list()) == ["local-web", "notes-db"]
    web = await _need(again, "local-web")
    assert (web.enabled, dict(web.headers)) == (False, {"Authorization": "Bearer s3cret-header"})
    assert (await _need(again, "notes-db")).imported_from == "Cursor"


async def _need(store: Any, label: str) -> StoredMcpServer:
    found = await store.get(label)
    assert found is not None
    return found


async def test_without_a_key_store_the_list_stays_in_memory_and_the_store_says_so(tmp_path: Path) -> None:
    folder = tmp_path / "list"
    store = FileMcpServerStore(folder, Reversing(False))
    assert store.keeps_on_disk is False

    await store.save(server("notes", "https://a.example.com/"))

    assert len(await store.list()) == 1
    assert not folder.exists()
    assert await FileMcpServerStore(folder, Reversing(False)).list() == []


async def test_a_file_that_cannot_be_read_gives_an_empty_list_and_is_kept_aside_at_the_next_save(tmp_path: Path) -> None:
    (tmp_path / FILE).write_text("not json at all", encoding="utf-8")
    store = FileMcpServerStore(tmp_path, Reversing())

    assert store.unreadable is True
    assert await store.list() == []
    await store.save(server("notes", "https://a.example.com/"))

    assert store.unreadable is False
    assert (tmp_path / (FILE + ".unreadable")).exists()
    assert len(await FileMcpServerStore(tmp_path, Reversing()).list()) == 1


async def test_a_rename_keeps_its_place_a_taken_label_is_refused_remove_forgets_and_changes_are_announced(tmp_path: Path) -> None:
    store = FileMcpServerStore(tmp_path, Reversing())
    raised = 0

    def heard() -> None:
        nonlocal raised
        raised += 1

    store.on_changed(heard)
    await store.save(server("one", "https://a.example.com/"))
    await store.save(server("two", "https://a.example.com/"))

    await store.save(server("uno", "https://a.example.com/"), "one")  # a rename
    assert [s["label"] for s in read_file(tmp_path / FILE)["servers"]] == ["uno", "two"]  # the file keeps the place
    assert labels(await store.list()) == ["two", "uno"]  # PARITY: the listing is by label (.NET lists in file order)
    with pytest.raises(McpStoreError):
        await store.save(server("two", "https://a.example.com/"), "uno")
    assert await store.remove("two") is True
    assert await store.remove("two") is False
    assert raised == 4


_NAME_KEPT = pytest.mark.xfail(
    strict=True,
    reason="PARITY: TypeScript's `check_server` sorts a host by its spelling and refuses a name that does not say it is on the "
    "local network; .NET keeps any plain-http name and decides when it connects (by what the name resolves to: "
    "`check_mcp_plain_http`)",
)


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.5:8000/mcp",
        pytest.param("http://mcp.example.com/", marks=_NAME_KEPT),
        "http://192.168.1.2/mcp",
        pytest.param("http://localhost.evil.example/mcp", marks=_NAME_KEPT),
    ],
)
async def test_a_plain_http_address_beyond_this_computer_is_kept_with_the_switch_off_and_waits_for_it(
    tmp_path: Path, url: str
) -> None:
    module = mcp_module(store=FileMcpServerStore(tmp_path, Reversing()))

    await module.add("notes", url)

    [kept] = await module.servers()
    assert kept.plain_http_in_lan is False  # its connection is refused until the person switches it on


@pytest.mark.parametrize(
    "url", ["http://localhost:3000/mcp", "http://127.0.0.1/mcp", "http://127.5.5.5:9/mcp", "http://[::1]:8080/mcp"]
)
def test_addresses_on_this_computer_are_accepted(url: str) -> None:
    check_server("local-web", url)


async def test_the_file_of_the_person_is_in_the_users_folder_as_the_desktop_had_it() -> None:
    anna = FileMcpServerStore.for_user("anna", Reversing())
    await anna.save(server("anna-server", "https://a.example.com/"))
    standalone = FileMcpServerStore.for_standalone(Reversing())
    await standalone.save(server("mine", "https://a.example.com/"))

    assert os.path.isfile(os.path.join(paths.user_folder("anna"), "mcp", FILE))  # noqa: ASYNC240
    assert os.path.isfile(os.path.join(paths.user_folder("standalone"), "mcp", FILE))  # noqa: ASYNC240
    assert labels(await FileMcpServerStore.for_user("anna", Reversing()).list()) == ["anna-server"]
    assert labels(await FileMcpServerStore.for_standalone(Reversing()).list()) == ["mine"]


# ---- .NET: McpStoreFormatTests ----

PROGRAM_ENTRY: dict[str, Any] = {
    "label": "notes-db",
    "enabled": True,
    "command": "node",
    "arguments": ["server.js", "--token=abc"],
    "workingFolder": "C:\\work",
    "environment": [{"name": "API_KEY", "value": "s3cret-key-123"}],
    "headers": [],
    "callTimeoutSeconds": 90,
    "origin": "Cursor",
}
ADDRESS_ENTRY: dict[str, Any] = {
    "label": "local-web",
    "enabled": False,
    "arguments": [],
    "environment": [],
    "url": "http://127.0.0.1:8123/mcp",
    "headers": [{"name": "Authorization", "value": "Bearer s3cret-header"}],
    "callTimeoutSeconds": 120,
    "origin": "typed",
}
DESKTOP_FILE: dict[str, Any] = {"version": 1, "servers": [PROGRAM_ENTRY, ADDRESS_ENTRY]}


async def test_a_file_the_desktop_wrote_loads_unchanged_with_nothing_trusted_and_nothing_raised(tmp_path: Path) -> None:
    write_file(tmp_path, DESKTOP_FILE)

    store = FileMcpServerStore(tmp_path, Reversing())

    assert store.unreadable is False
    web, notes = await store.list()  # (by label) the entry that starts a program is listed as .NET lists it
    assert (notes.label, notes.enabled, notes.command, notes.arguments, notes.working_folder) == (
        "notes-db",
        True,
        "node",
        ("server.js", "--token=abc"),
        "C:\\work",
    )
    assert dict(notes.environment) == {"API_KEY": "s3cret-key-123"}
    assert (notes.url, notes.call_timeout, notes.imported_from) == ("", timedelta(seconds=90), "Cursor")
    assert notes.program_pin is None  # kept before pins: pinned at its next successful start
    assert (web.label, web.enabled, web.trusted, dict(web.tool_classes), web.imported_from) == (
        "local-web",
        False,
        False,
        {},
        None,
    )
    assert web.url == "http://127.0.0.1:8123/mcp"
    assert dict(web.headers) == {"Authorization": "Bearer s3cret-header"}
    assert web.call_timeout is None  # 120 seconds is the default


async def test_saving_an_untouched_list_writes_the_desktops_format_and_no_new_keys(tmp_path: Path) -> None:
    path = write_file(tmp_path, DESKTOP_FILE)
    store = FileMcpServerStore(tmp_path, Reversing())

    await store.save(replace(await _need(store, "local-web"), enabled=True))  # any save
    document = read_file(path)

    text = json.dumps(document)
    assert "trusted" not in text
    assert "toolClasses" not in text
    assert document["version"] == 1
    assert [s["label"] for s in document["servers"]] == ["notes-db", "local-web"]
    assert document["servers"][0] == PROGRAM_ENTRY  # not this SDK's: not one byte of it changed
    assert document["servers"][1] == {**ADDRESS_ENTRY, "enabled": True}  # and only the key that changed in the address entry


async def test_trust_and_raises_survive_a_reload_and_a_reader_that_does_not_know_them_still_reads_the_file(
    tmp_path: Path,
) -> None:
    store = FileMcpServerStore(tmp_path, Reversing())
    await store.save(server("alpha", "https://a.example.com/"))
    await store.save(server("beta", "https://b.example.com/"))
    await store.save(replace(await _need(store, "alpha"), trusted=True))
    await store.save(replace(await _need(store, "alpha"), tool_classes={"plain": RaisedClass.WRITE, "peek": RaisedClass.READ}))

    again = FileMcpServerStore(tmp_path, Reversing())
    alpha = await _need(again, "alpha")
    assert alpha.trusted is True
    assert (alpha.tool_classes["plain"], alpha.tool_classes["peek"]) == (RaisedClass.WRITE, RaisedClass.READ)
    assert (await _need(again, "beta")).trusted is False

    text = Reversing().unprotect((tmp_path / FILE).read_bytes()).decode("utf-8")
    document = json.loads(text)  # the desktop's earlier reader ignores a key it does not know
    assert document["version"] == 1
    assert [(s["label"], s["origin"]) for s in document["servers"]] == [("alpha", "typed"), ("beta", "typed")]
    assert '"trusted":true' in text
    assert '"toolClasses"' in text


async def test_only_read_and_write_are_kept_from_the_file(tmp_path: Path) -> None:
    """.NET: `Only_read_and_write_are_kept_from_the_file_and_a_raise_is_only_ever_read_or_write`; the second half (a raise to
    `destructive` or `unknown` is an `ArgumentException`) cannot be said in Python: `RaisedClass` has two members."""
    write_file(
        tmp_path,
        {
            "version": 1,
            "servers": [
                {
                    "label": "alpha",
                    "enabled": True,
                    "arguments": [],
                    "environment": [],
                    "url": "https://a.example.com/",
                    "headers": [],
                    "callTimeoutSeconds": 120,
                    "origin": "typed",
                    "trusted": True,
                    "toolClasses": {"a": "read", "b": "WRITE", "c": "destructive", "d": "unknown", "e": "banana"},
                }
            ],
        },
    )
    store = FileMcpServerStore(tmp_path, Reversing())

    raised = (await _need(store, "alpha")).tool_classes

    assert sorted(raised) == ["a", "b"]
    assert (raised["a"], raised["b"]) == (RaisedClass.READ, RaisedClass.WRITE)


async def test_taking_a_raise_back_and_a_trust_change_are_saved_and_announced(tmp_path: Path) -> None:
    store = FileMcpServerStore(tmp_path, Reversing())
    await store.save(server("alpha", "https://a.example.com/"))
    raised = 0

    def heard() -> None:
        nonlocal raised
        raised += 1

    store.on_changed(heard)

    alpha = await _need(store, "alpha")
    await store.save(replace(alpha, tool_classes={"plain": RaisedClass.WRITE}))
    await store.save(alpha)
    await store.save(replace(alpha, trusted=True))
    await store.save(replace(alpha, trusted=True))  # no change, no event
    await store.save(alpha)

    assert raised == 4
    text = Reversing().unprotect((tmp_path / FILE).read_bytes()).decode("utf-8")
    assert "trusted" not in text
    assert "toolClasses" not in text
    assert (await _need(FileMcpServerStore(tmp_path, Reversing()), "alpha")).tool_classes == {}


# ---- an entry this SDK does not run ----

PIN: dict[str, Any] = {
    "path": "C:\\work\\node.exe",
    "sha256": "ab" * 32,
    "pinnedAt": "2026-12-01T10:00:00.0000000+00:00",
    "later": [1, {"x": None}],
}
RUNNING_PROGRAM: dict[str, Any] = {
    **PROGRAM_ENTRY,
    "trusted": True,
    "toolClasses": {"plain": "write"},
    "programPin": PIN,
    "futureProgramKey": {"a": [True]},
}
HTTP_WITH_EXTRAS: dict[str, Any] = {
    "label": "web",
    "enabled": True,
    "arguments": [],
    "environment": [],
    "url": "http://127.0.0.1:8123/mcp",
    "headers": [{"name": "X-A", "value": "1"}, {"name": "X-A", "value": "2"}],  # a duplicate name, in this order
    "callTimeoutSeconds": 120,
    "origin": "typed",
    "futureKey": "kept",
}


def _mixed(tmp_path: Path) -> Path:
    return write_file(tmp_path, {"version": 1, "futureTopLevel": {"x": 1}, "servers": [RUNNING_PROGRAM, HTTP_WITH_EXTRAS]})


async def test_an_entry_this_sdk_does_not_run_survives_every_kind_of_change(tmp_path: Path) -> None:
    path = _mixed(tmp_path)
    store = FileMcpServerStore(tmp_path, Reversing())
    assert labels(await store.list()) == ["notes-db", "web"]  # the program is listed

    web = await _need(store, "web")
    await store.save(replace(web, trusted=True))  # change a server
    await store.save(server("another", "https://a.example.com/"))  # add one
    await store.save(server("renamed", "https://r.example.com/"), "another")  # rename it
    await store.remove("renamed")  # remove it

    document = read_file(path)
    assert document["servers"][0] == RUNNING_PROGRAM  # byte for byte: the command, the pin, the keys no one knows here
    assert document["futureTopLevel"] == {"x": 1}
    kept = document["servers"][1]
    assert kept["futureKey"] == "kept"
    assert kept["trusted"] is True
    assert kept["headers"] == HTTP_WITH_EXTRAS["headers"]  # the order and the duplicate stay while nothing about them changed
    assert kept["callTimeoutSeconds"] == 120
    assert len(document["servers"]) == 2


async def test_an_entry_this_sdk_does_not_run_keeps_its_label(tmp_path: Path) -> None:
    """The program entries are listed now, so its label is the person's own: a save under it is an edit (here a program made an
    address, which rewrites the entry), and a case variant is no label the file holds."""
    _mixed(tmp_path)
    store = FileMcpServerStore(tmp_path, Reversing())

    with pytest.raises(McpConfigError):
        await store.save(server("Notes-DB", "https://a.example.com/"))  # a case variant: no label the file holds

    assert read_file(tmp_path / FILE)["servers"][0] == RUNNING_PROGRAM
    await store.save(server("notes-db", "https://a.example.com/"))  # the same label: the edit of that server
    rewritten = read_file(tmp_path / FILE)["servers"][0]
    assert (rewritten["label"], rewritten["url"], "command" in rewritten) == ("notes-db", "https://a.example.com/", False)


async def test_a_header_that_is_changed_is_written_and_the_rest_of_the_entry_stays(tmp_path: Path) -> None:
    path = _mixed(tmp_path)
    store = FileMcpServerStore(tmp_path, Reversing())

    await store.save(replace(await _need(store, "web"), headers={"X-A": "3"}))

    kept = read_file(path)["servers"][1]
    assert kept["headers"] == [{"name": "X-A", "value": "3"}]
    assert (kept["futureKey"], kept["callTimeoutSeconds"], kept["origin"]) == ("kept", 120, "typed")


async def test_call_timeouts_are_whole_seconds_as_in_dotnet(tmp_path: Path) -> None:
    store = FileMcpServerStore(tmp_path, Reversing())
    await store.save(server("a", "https://a.example.com/", call_timeout=timedelta(seconds=0.1)))
    await store.save(server("b", "https://a.example.com/", call_timeout=timedelta(seconds=30)))
    await store.save(server("c", "https://a.example.com/", call_timeout=timedelta(seconds=120)))
    await store.save(server("d", "https://a.example.com/"))

    # PARITY: TypeScript keeps any positive number of seconds; the file has whole seconds, a fraction is rounded up, and 120 (the
    # default) reads back as none.
    seconds = {s["label"]: s["callTimeoutSeconds"] for s in read_file(tmp_path / FILE)["servers"]}
    assert seconds == {"a": 1, "b": 30, "c": 120, "d": 120}
    listed = {s.label: s.call_timeout for s in await FileMcpServerStore(tmp_path, Reversing()).list()}
    assert listed == {"a": timedelta(seconds=1), "b": timedelta(seconds=30), "c": None, "d": None}


async def test_refuses_a_label_valid_here_that_dotnet_would_leave_out_of_the_shared_list(tmp_path: Path) -> None:
    """PARITY: `check_server` takes letters, digits, space, dot, dash and underscore up to 40 (TypeScript); .NET's `LabelPattern`
    is `^[a-z0-9-]{1,32}$` and its reader leaves out what does not match, so its next save would delete the server from every
    app's list. The file store refuses such a label; the memory store keeps it."""
    check_server("My Notes", "https://a.example.com/")
    store = FileMcpServerStore(tmp_path, Reversing())

    with pytest.raises(McpConfigError):
        await store.save(server("My Notes", "https://a.example.com/"))
    for label in ["a" * 33, "notes.db", "notes_db", "Notes"]:
        with pytest.raises(McpConfigError):
            await store.save(server(label, "https://a.example.com/"))

    assert await store.list() == []
    assert not (tmp_path / FILE).exists()
    memory = MemoryMcpServerStore()
    await memory.save(server("My Notes", "https://a.example.com/"))
    assert labels(await memory.list()) == ["My Notes"]


# ---- the audit log ----


def _entry(source: str = "http://192.168.1.5:8931", state: str = "on", version: str | None = "2026-11-15") -> McpAuditEntry:
    return McpAuditEntry(
        event="local_mcp.plain_http",
        at=datetime(2026, 12, 6, 10, 0, 0, tzinfo=UTC),
        source=source,
        state=state,
        warning_version=version,
        person="standalone",
    )


async def test_the_audit_log_is_a_file_beside_the_list_and_reads_back(tmp_path: Path) -> None:
    store = FileMcpServerStore(tmp_path, Reversing())

    await store.append_audit(_entry())
    await store.append_audit(_entry(state="off", version=None))

    assert (tmp_path / "audit.jsonl").exists()
    lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["state"] for line in lines] == ["on", "off"]
    assert json.loads(lines[1])["warning_version"] is None
    assert await FileMcpServerStore(tmp_path, Reversing()).audit() == [_entry(), _entry(state="off", version=None)]


async def test_the_audit_log_rotates_at_a_mebibyte_and_keeps_three_older_files(tmp_path: Path) -> None:
    store = FileMcpServerStore(tmp_path, Reversing())

    for i in range(60):
        await store.append_audit(_entry(source="http://" + "h" * 100_000 + f"{i}"))

    names = sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("audit"))  # noqa: ASYNC240
    assert names == ["audit.jsonl", "audit.jsonl.1", "audit.jsonl.2", "audit.jsonl.3"]
    assert all(p.stat().st_size <= 1024 * 1024 + 200_000 for p in tmp_path.iterdir() if p.name.startswith("audit"))  # noqa: ASYNC240


async def test_the_audit_log_lives_in_memory_where_the_list_does(tmp_path: Path) -> None:
    store = FileMcpServerStore(tmp_path / "x", Reversing(False))

    for _ in range(MCP_AUDIT_MAX + 5):
        await store.append_audit(_entry())

    assert len(await store.audit()) == MCP_AUDIT_MAX
    assert not (tmp_path / "x").exists()


# ---- .NET: McpSharedListTests (several apps, one list) and TypeScript: sharedList.test.ts ----


def app(tmp_path: Path) -> FileMcpServerStore:
    """Another app's store on the same file: a store of its own, as another process has."""
    return FileMcpServerStore(tmp_path / "standalone", Reversing())


async def test_two_apps_saving_one_list_keep_both_changes(tmp_path: Path) -> None:
    word, excel = app(tmp_path), app(tmp_path)

    await word.save(server("alpha", "https://a.example.com/"))
    await excel.save(server("beta", "https://b.example.com/"))

    assert labels(await app(tmp_path).list()) == ["alpha", "beta"]
    assert labels(await excel.list()) == ["alpha", "beta"]
    assert await word.reload() is True  # word had not read excel's change yet
    assert labels(await word.list()) == ["alpha", "beta"]


async def test_tells_the_other_apps_of_a_server_added_or_removed_and_they_read_it_on_request(tmp_path: Path) -> None:
    """TypeScript: "tells the other contexts of a server added or removed, and they read it" (a `BroadcastChannel` there; here the
    other app asks, `reload`)."""
    panel, worker = app(tmp_path), app(tmp_path)
    heard = 0

    def listened() -> None:
        nonlocal heard
        heard += 1

    panel.on_changed(listened)

    await worker.save(server("alpha", "https://a.example.com/"))
    assert await panel.reload() is True
    assert heard == 1
    assert labels(await panel.list()) == ["alpha"]

    await worker.remove("alpha")
    assert await panel.reload() is True
    assert heard == 2
    assert await panel.list() == []


async def test_a_server_removed_by_another_app_does_not_come_back_with_the_next_save(tmp_path: Path) -> None:
    word = app(tmp_path)
    await word.save(server("alpha", "https://a.example.com/"))
    await word.save(server("beta", "https://b.example.com/"))
    excel = app(tmp_path)

    assert await excel.remove("alpha") is True
    await word.save(replace(await _need(word, "beta"), enabled=False))

    [kept] = await app(tmp_path).list()
    assert (kept.label, kept.enabled) == ("beta", False)
    assert labels(await word.list()) == ["beta"]


async def test_a_change_to_a_server_another_app_removed_finds_it_gone(tmp_path: Path) -> None:
    word = app(tmp_path)
    await word.save(server("alpha", "https://a.example.com/"))
    await app(tmp_path).remove("alpha")
    module = mcp_module(store=word)

    with pytest.raises(McpStoreError, match="no server 'alpha'"):
        await module.set_enabled("alpha", False)
    assert await app(tmp_path).list() == []


@pytest.mark.xfail(strict=True, reason="PARITY: the shared file holds lowercase labels only, so no case variant reaches it")
async def test_a_label_another_app_took_meanwhile_is_refused_in_any_case(tmp_path: Path) -> None:
    word = app(tmp_path)
    await app(tmp_path).save(server("alpha", "https://a.example.com/"))

    with pytest.raises(McpStoreError):
        await word.save(server("Alpha", "https://b.example.com/"))

    assert [s.url for s in await app(tmp_path).list()] == ["https://a.example.com/"]


@pytest.mark.xfail(strict=True, reason="PARITY: the shared file holds lowercase labels only, so no case variant reaches it")
async def test_refuses_a_label_another_context_takes_at_the_same_moment_in_any_case(tmp_path: Path) -> None:
    panel, worker = app(tmp_path), app(tmp_path)

    results = await asyncio.gather(
        panel.save(server("alpha", "https://a.example.com/mcp")),
        worker.save(server("Alpha", "https://b.example.com/mcp")),
        return_exceptions=True,
    )

    assert len([r for r in results if r is None]) == 1
    refused = next(r for r in results if r is not None)
    assert isinstance(refused, McpStoreError)
    assert len(await panel.list()) == 1


async def test_reading_again_after_the_stores_own_save_finds_nothing_new(tmp_path: Path) -> None:
    word = app(tmp_path)
    await word.save(server("alpha", "https://a.example.com/"))
    changed = 0

    def listened() -> None:
        nonlocal changed
        changed += 1

    word.on_changed(listened)

    assert await word.reload() is False
    assert changed == 0


async def test_a_list_deleted_by_another_app_is_empty_when_read_again(tmp_path: Path) -> None:
    word = app(tmp_path)
    await word.save(server("alpha", "https://a.example.com/"))
    (tmp_path / "standalone" / FILE).unlink()

    assert await word.reload() is True
    assert await word.list() == []


async def test_many_changes_from_two_apps_at_once_lose_none_and_the_lock_file_stays_empty(tmp_path: Path) -> None:
    word, excel = app(tmp_path), app(tmp_path)

    await asyncio.gather(
        *(word.save(server(f"w-{i}", "https://a.example.com/")) for i in range(25)),
        *(excel.save(server(f"x-{i}", "https://a.example.com/")) for i in range(25)),
    )

    assert len(await app(tmp_path).list()) == 50
    lock = tmp_path / "standalone" / (FILE + ".lock")
    assert lock.exists()
    assert lock.stat().st_size == 0


async def test_the_module_of_one_app_asks_again_when_another_app_changes_the_list_and_it_reads_again(tmp_path: Path) -> None:
    """TypeScript: "the module of one context asks again when another context changes the list"; .NET:
    `Reading_again_on_request_brings_the_module_in_line_at_once`."""
    panel, worker = app(tmp_path), app(tmp_path)
    module = mcp_module(store=panel)
    asked = 0

    def listened() -> None:
        nonlocal asked
        asked += 1

    module.on_changed(listened)

    await worker.save(server("gamma", "https://g.example.com/mcp"))
    await panel.reload()

    assert asked > 0
    assert [s.label for s in await module.servers()] == ["gamma"]
    await module.dispose()


@pytest.mark.xfail(
    strict=True,
    reason="PARITY: nothing watches the file (TypeScript has a BroadcastChannel, .NET a `Reload` the host calls); another app's "
    "change reaches the module when the store reads again (`reload`)",
)
async def test_the_module_asks_again_on_its_own_when_another_app_changes_the_list(tmp_path: Path) -> None:
    panel, worker = app(tmp_path), app(tmp_path)
    module = mcp_module(store=panel)
    asked = 0

    def listened() -> None:
        nonlocal asked
        asked += 1

    module.on_changed(listened)

    await worker.save(server("gamma", "https://g.example.com/mcp"))
    await asyncio.sleep(0.3)

    assert asked > 0
    await module.dispose()
