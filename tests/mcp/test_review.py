"""The review findings of the MCP port, one regression test each. Python-only: TypeScript has no counterpart for any of them (its
store is the browser's, it logs no address, and its errors keep the original as `cause`).

1. A pasted configuration whose names the shared file refuses: the labels are made to fit (`label_from`, `free_label`), and one
   server the store refuses never stops the import.
2. The address of a connection (its query is where a token goes) is kept out of the loggers `httpx2` and `mcp` write to.
3. No dataclass of the package prints a header value or a key made of them.
4. Cancelling `close()` still closes the HTTP client, and passes the cancellation on.
5. JSON nested deeper than the interpreter reads, and a schema nested thousands deep.
6. The entries the .NET reader leaves out of the list are not offered.
7. A file of a newer version is read and never changed.
8. `list_tools` is one request.
9. A header value the HTTP library cannot send is refused, and no error of the module carries a header value in its chain.
10. A name lookup that never answers is a name that does not resolve.
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib
import json
import logging
import os
import pkgutil
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from mcp.types import Tool

import fadenstack.mcp as mcp_package
from fadenstack.agents.local_tools import SecretPairDraft, ServerProblem, new_server_draft
from fadenstack.mcp import (
    FileMcpServerStore,
    McpConfigError,
    McpConnectError,
    McpPlainHttpRefusal,
    McpPlainHttpRefusedError,
    McpStoreError,
    McpToolsCatalog,
    MemoryMcpServerStore,
    check_mcp_plain_http,
    check_server,
    mcp_module,
)
from fadenstack.mcp.address_log import install_address_filter, watch_address
from fadenstack.mcp.connection import ListedTool, McpConnection
from fadenstack.mcp.errors import McpCause, McpConfigProblem, McpConnectFailure, McpStoreNewerVersionError
from fadenstack.mcp.import_config import (
    MAX_IMPORT_CHARS,
    SharedListLabels,
    free_label,
    label_from,
    parse_mcp_config,
)
from fadenstack.mcp.module import _Entry  # pyright: ignore[reportPrivateUsage]
from fadenstack.mcp.text import MAX_SCHEMA_DEPTH, clean_schema

from .fake_server import FakeMcpServer
from .rig import server
from .test_store import FILE, Reversing, read_file, write_file

SECRET = "Bearer s3cret-token-value-0123456789"
URL = "https://mcp.example.com/mcp"


def pasted(**names: str) -> str:
    """A configuration of Claude Desktop with one server at a local address under each name."""
    return json.dumps({"mcpServers": {name: {"url": url} for name, url in names.items()}})


def local(name: str, port: int = 8931) -> dict[str, Any]:
    return {name: {"url": f"http://127.0.0.1:{port}/mcp"}}


def file_module(folder: Path) -> tuple[Any, FileMcpServerStore]:
    store = FileMcpServerStore(folder, Reversing())
    return mcp_module(store=store), store


def chain(error: BaseException) -> list[BaseException]:
    """The error and everything it names as its cause or its context."""
    found: list[BaseException] = []
    todo: list[BaseException | None] = [error]
    while todo:
        current = todo.pop()
        if current is None or any(current is f for f in found):
            continue
        found.append(current)
        todo += [current.__cause__, current.__context__]
    return found


def shows(error: BaseException, secret: str) -> bool:
    """Whether the secret is in anything printed or kept of an error in the chain: its text, its arguments, its attributes."""
    for part in chain(error):
        seen = [repr(part), str(part), *(repr(a) for a in part.args), *(repr(v) for v in vars(part).values())]
        if any(secret in s for s in seen):
            return True
    return False


# ---- 1. labels of an import ----


def test_a_name_is_made_into_a_label_of_the_shared_list() -> None:
    assert label_from("My Server") == "my-server"
    assert label_from("Notes/v2.0 (beta)") == "notes-v2-0-beta"
    assert label_from("--a---b--") == "a-b"
    assert label_from("\u00dcber") == "ber"
    assert label_from("") == "server"
    assert label_from("***") == "server"
    long = label_from("a" * 31 + "-" + "b" * 20)
    assert long == "a" * 31
    assert len(label_from("x" * 80)) == 32


def test_a_taken_label_gets_the_next_free_number_within_32_characters() -> None:
    assert free_label("notes", []) == "notes"
    assert free_label("notes", ["notes"]) == "notes-2"
    assert free_label("notes", ["notes", "notes-2", "notes-3"]) == "notes-4"
    assert free_label("Notes", ["notes"]) == "Notes-2"  # the labels in the file are compared without regard to case
    wanted = "a" * 32
    free = free_label(wanted, [wanted])
    assert free == "a" * 30 + "-2"
    assert len(free) == 32
    assert "--" not in free_label("a" * 30 + "-b", ["a" * 30 + "-b"])


async def test_an_import_into_the_shared_file_makes_each_label_fit_it(tmp_path: Path) -> None:
    module, store = file_module(tmp_path)
    text = pasted(
        **{"My Server": "http://127.0.0.1:1/mcp", "notes/v2": "http://127.0.0.1:2/mcp", "x" * 50: "http://127.0.0.1:3/mcp"}
    )

    outcome = await module.import_config(text)

    assert outcome.added == ["my-server", "notes-v2", "x" * 32]
    assert outcome.existing == []
    assert [s.label for s in await store.list()] == ["my-server", "notes-v2", "x" * 32]
    assert all(not s.enabled for s in await store.list())


async def test_an_import_takes_the_free_label_against_every_entry_of_the_file_programs_too(tmp_path: Path) -> None:
    write_file(
        tmp_path,
        {"version": 1, "servers": [{"label": "files", "command": "node", "arguments": ["x.js"], "enabled": True}]},
    )
    module, store = file_module(tmp_path)

    outcome = await module.import_config(pasted(Files="http://127.0.0.1:1/mcp", FILES="http://127.0.0.1:2/mcp"))

    assert outcome.added == ["files-2", "files-3"]
    assert [s.label for s in await store.list()] == ["files", "files-2", "files-3"]  # the program is listed now
    assert read_file(tmp_path / FILE)["servers"][0] == {
        "label": "files",
        "command": "node",
        "arguments": ["x.js"],
        "enabled": True,
    }


async def test_an_import_into_memory_keeps_the_labels_as_typescript_does() -> None:
    store = MemoryMcpServerStore()
    module = mcp_module(store=store)

    outcome = await module.import_config(pasted(**{"My Server": "http://127.0.0.1:1/mcp"}))

    assert outcome.added == ["My Server"]


async def test_the_preview_shows_the_label_that_will_be_used(tmp_path: Path) -> None:
    module, store = file_module(tmp_path)
    catalog = McpToolsCatalog(module)
    try:
        preview = await catalog.read_import(pasted(**{"My Server": "http://127.0.0.1:1/mcp"}))
        assert [c.label for c in preview.servers] == ["my-server"]

        assert await catalog.import_(preview, ["my-server"]) == 1
        assert [s.label for s in await store.list()] == ["my-server"]
    finally:
        catalog.dispose()


class _RefusesOne(MemoryMcpServerStore):
    """A store that refuses one label, as a store may (the file store refuses labels outside its rule)."""

    def __init__(self, refused: str) -> None:
        super().__init__()
        self._refused = refused

    async def save(self, server: Any, previous_label: str | None = None) -> None:
        if server.label == self._refused:
            raise McpConfigError(f"The label '{server.label}' cannot be kept.", McpConfigProblem.LABEL_INVALID)
        await super().save(server, previous_label)


async def test_a_server_the_store_refuses_is_skipped_with_a_reason_and_the_import_goes_on() -> None:
    store = _RefusesOne("second")
    module = mcp_module(store=store)

    outcome = await module.import_config(
        pasted(first="http://127.0.0.1:1/mcp", second="http://127.0.0.1:2/mcp", third="http://127.0.0.1:3/mcp")
    )

    assert outcome.added == ["first", "third"]
    refused = [s for s in outcome.skipped if s.label == "second"]
    assert len(refused) == 1
    assert "cannot be kept" in refused[0].reason
    assert refused[0].why == McpConfigProblem.LABEL_INVALID
    assert [s.label for s in await store.list()] == ["first", "third"]


async def test_the_catalog_import_goes_on_past_a_server_the_store_refuses() -> None:
    store = _RefusesOne("second")
    module = mcp_module(store=store)
    catalog = McpToolsCatalog(module)
    try:
        preview = await catalog.read_import(
            pasted(first="http://127.0.0.1:1/mcp", second="http://127.0.0.1:2/mcp", third="http://127.0.0.1:3/mcp")
        )
        assert await catalog.import_(preview, ["first", "second", "third"]) == 2
        assert [s.label for s in await store.list()] == ["first", "third"]
    finally:
        catalog.dispose()


async def test_saving_a_label_the_file_refuses_is_a_label_problem_not_an_address_problem(tmp_path: Path) -> None:
    module, _ = file_module(tmp_path)
    catalog = McpToolsCatalog(module)
    try:
        draft = new_server_draft()
        draft.label, draft.url = "My Notes", URL
        assert await catalog.save(None, draft) == ServerProblem.LABEL_INVALID
        assert not (tmp_path / FILE).exists()
    finally:
        catalog.dispose()


def test_labels_of_a_parse_are_only_kept_for_servers_that_come_in() -> None:
    labels = SharedListLabels([])
    parse_mcp_config(
        json.dumps({"mcpServers": {"Far": {"url": "http://10.0.0.5/mcp"}, "Near": {"url": "http://127.0.0.1/mcp"}}}),
        labels=labels,
    )
    assert labels.free("far") == "far"  # skipped (plain http to another computer): no label was kept for it
    assert labels.free("near") == "near-2"


# ---- 2. the address in the logs ----


async def test_the_query_of_a_connection_is_not_logged(
    fakes: Callable[..., FakeMcpServer], caplog: pytest.LogCaptureFixture
) -> None:
    fake = fakes()
    caplog.set_level(logging.DEBUG)
    url = httpx2.URL(fake.urls["both"] + "?token=QUERYSECRET#frag")

    connection = await McpConnection.open(
        label="notes", url=url, headers={}, transport=fake, timeout=timedelta(seconds=10), version="test"
    )
    try:
        await connection.list_tools()
    finally:
        await connection.close()

    requests = [r.getMessage() for r in caplog.records if r.name == "httpx2" and "HTTP Request" in r.getMessage()]
    assert requests, "the HTTP client logged no request"
    assert all("/mcp" in r for r in requests)
    assert "QUERYSECRET" not in caplog.text
    assert "frag" not in "".join(requests)


async def test_other_traffic_of_the_process_is_logged_as_it_was(
    fakes: Callable[..., FakeMcpServer], caplog: pytest.LogCaptureFixture
) -> None:
    fake = fakes()
    caplog.set_level(logging.INFO)
    connection = await McpConnection.open(
        label="notes",
        url=httpx2.URL(fake.urls["both"] + "?token=QUERYSECRET"),
        headers={},
        transport=fake,
        timeout=timedelta(seconds=10),
        version="test",
    )
    try:
        other = httpx2.AsyncClient(transport=httpx2.MockTransport(lambda _request: httpx2.Response(200)))
        async with other:
            await other.get("http://elsewhere.example/path?page=2")
    finally:
        await connection.close()

    assert any("http://elsewhere.example/path?page=2" in r.getMessage() for r in caplog.records)


async def test_a_closed_connection_no_longer_changes_what_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    install_address_filter()
    caplog.set_level(logging.INFO)
    url = httpx2.URL("http://127.0.0.1:8931/mcp?token=QUERYSECRET")
    release = watch_address(url)
    logger = logging.getLogger("httpx2")

    logger.info("HTTP Request: POST %s", url)
    release()
    release()  # a second call changes nothing
    logger.info("HTTP Request: POST %s", url)

    messages = [r.getMessage() for r in caplog.records]
    assert messages[0] == "HTTP Request: POST http://127.0.0.1:8931/mcp"
    assert messages[1] == "HTTP Request: POST http://127.0.0.1:8931/mcp?token=QUERYSECRET"


def test_the_filter_takes_out_the_user_name_and_the_fragment_too(caplog: pytest.LogCaptureFixture) -> None:
    install_address_filter()
    caplog.set_level(logging.INFO)
    url = httpx2.URL("https://user:PASSWORD@mcp.example.com:8443/a/b?token=1#frag")
    release = watch_address(url)
    try:
        logging.getLogger("mcp.client.streamable_http").info(f"Connecting to StreamableHTTP endpoint: {url}")
    finally:
        release()

    assert [r.getMessage() for r in caplog.records] == ["Connecting to StreamableHTTP endpoint: https://mcp.example.com:8443/a/b"]


def test_the_filter_is_installed_once_and_changes_no_level() -> None:
    names = ("httpx2", "mcp.client.streamable_http")
    levels = [logging.getLogger(n).level for n in names]

    for _ in range(3):
        install_address_filter()

    for name, level in zip(names, levels, strict=True):
        logger = logging.getLogger(name)
        assert [type(f).__name__ for f in logger.filters].count("_AddressFilter") == 1
        assert logger.level == level


# ---- 3. repr of what holds a header ----


def test_no_dataclass_of_the_package_prints_a_header_or_a_key_made_of_them() -> None:
    secretive = {"headers", "key", "secret", "token", "password", "value"}
    checked = 0
    for info in pkgutil.iter_modules(mcp_package.__path__, "fadenstack.mcp."):
        module = importlib.import_module(info.name)
        for found in vars(module).values():
            if isinstance(found, type) and dataclasses.is_dataclass(found) and found.__module__ == module.__name__:
                for f in dataclasses.fields(found):
                    checked += 1
                    if f.name in secretive:
                        assert f.repr is False, f"{found.__name__}.{f.name} is in the repr"
    assert checked > 50
    assert dataclasses.fields(SecretPairDraft)[1].repr is False


def test_an_entry_does_not_print_its_key() -> None:
    record = server("notes", URL, headers={"Authorization": SECRET})
    entry = _Entry(
        record=record,  # type: ignore[arg-type]
        source=None,  # type: ignore[arg-type]
        status=None,  # type: ignore[arg-type]
        key=(record.url, tuple(sorted(record.headers.items())), None, False),
    )

    assert SECRET not in repr(entry)
    assert SECRET not in repr(record)
    assert SECRET not in repr(SecretPairDraft("Authorization", SECRET, False))


# ---- 4. cancelling close() ----


async def test_cancelling_close_still_closes_the_http_client_and_passes_the_cancellation_on(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    connection = await McpConnection.open(
        label="notes", url=httpx2.URL(fake.urls["both"]), headers={}, transport=fake, timeout=timedelta(seconds=10), version="t"
    )
    http = connection._http  # pyright: ignore[reportPrivateUsage]
    assert http is not None
    runner = connection._runner  # pyright: ignore[reportPrivateUsage]
    assert not http.is_closed

    closing = asyncio.create_task(connection.close())
    await asyncio.sleep(0)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing

    assert http.is_closed
    assert runner.done()


async def test_close_that_is_not_cancelled_closes_everything(fakes: Callable[..., FakeMcpServer]) -> None:
    fake = fakes()
    connection = await McpConnection.open(
        label="notes", url=httpx2.URL(fake.urls["both"]), headers={}, transport=fake, timeout=timedelta(seconds=10), version="t"
    )
    http = connection._http  # pyright: ignore[reportPrivateUsage]
    assert http is not None
    runner = connection._runner  # pyright: ignore[reportPrivateUsage]

    await connection.close()
    await connection.close()  # twice is fine

    assert http.is_closed
    assert runner.done()


# ---- 5. deep JSON ----


def test_json_nested_deeper_than_the_interpreter_reads_is_not_json() -> None:
    text = "[" * 100_000 + "]" * 100_000
    assert len(text) <= MAX_IMPORT_CHARS

    with pytest.raises(McpConfigError) as raised:
        parse_mcp_config(text)

    assert raised.value.problem == McpConfigProblem.IMPORT_NOT_JSON


@pytest.mark.parametrize(("levels", "read"), [(32, True), (33, False)])
def test_json_is_read_up_to_32_levels_deep_on_every_interpreter(levels: int, read: bool) -> None:
    """.NET's import reads up to 32 levels (`MaxDepth = 32`); from Python 3.14 `json` alone reads as deep as the C stack allows,
    which differs between Windows and Linux or macOS."""
    nested = "[" * (levels - 1) + "]" * (levels - 1)
    text = '{"mcpServers":{"a":{"url":"https://example.com/mcp"}},"x":' + nested + "}"

    if read:
        assert [s.label for s in parse_mcp_config(text).servers] == ["a"]
    else:
        with pytest.raises(McpConfigError) as raised:
            parse_mcp_config(text)
        assert raised.value.problem == McpConfigProblem.IMPORT_NOT_JSON


def test_a_schema_nested_thousands_deep_is_cut_and_the_tool_is_kept() -> None:
    deep: Any = {"type": "string", "description": "leaf"}
    for _ in range(5000):
        deep = {"type": "object", "properties": {"x": deep}}
    top = {"type": "object", "properties": {"x": deep}, "description": "  top\u200b text "}

    cleaned = clean_schema(top)

    assert cleaned["description"] == "top text"
    level: Any = cleaned
    depth = 0
    while "properties" in level:
        level = level["properties"]["x"]
        depth += 1
    assert depth <= MAX_SCHEMA_DEPTH
    assert level == {}


def test_a_listed_tool_with_a_very_deep_schema_is_kept_whole() -> None:
    from fadenstack.mcp.connection import _listed  # noqa: PLC0415  # pyright: ignore[reportPrivateUsage]

    deep: Any = {"type": "string"}
    for _ in range(3000):
        deep = {"type": "array", "items": deep}
    tool = SimpleNamespace(
        name="deep",
        title=None,
        description="A tool.",
        annotations=None,
        input_schema={"type": "object", "properties": {"a": deep}},
    )

    listed = _listed(tool)  # type: ignore[arg-type]

    assert isinstance(listed, ListedTool)
    assert listed.name == "deep"
    assert listed.description == "A tool."
    assert "a" in listed.input_schema["properties"]


def test_a_real_tool_object_with_an_ordinary_schema_is_unchanged() -> None:
    from fadenstack.mcp.connection import _listed  # noqa: PLC0415  # pyright: ignore[reportPrivateUsage]

    schema = {"type": "object", "properties": {"text": {"type": "string", "description": "What to say"}}, "required": ["text"]}
    tool = Tool(name="echo", description="Echo", input_schema=schema)

    assert _listed(tool).input_schema == schema


# ---- 6. entries the .NET reader leaves out ----


async def test_an_entry_with_a_label_the_dotnet_reader_drops_is_not_offered_and_stays_in_the_file(tmp_path: Path) -> None:
    hidden = {"label": "My Notes", "url": "https://hidden.example.com/mcp", "enabled": True, "futureKey": [1, 2]}
    upper = {"label": "UPPER", "url": "https://upper.example.com/mcp", "enabled": True}
    shown = {"label": "visible", "url": "https://visible.example.com/mcp", "enabled": True}
    path = write_file(tmp_path, {"version": 1, "servers": [hidden, shown, upper]})
    store = FileMcpServerStore(tmp_path, Reversing())

    assert [s.label for s in await store.list()] == ["visible"]
    assert await store.get("My Notes") is None
    assert await store.get("UPPER") is None
    assert await store.remove("My Notes") is False
    assert await store.remove("UPPER") is False

    await store.save(server("another", "https://another.example.com/mcp"))
    await store.remove("visible")

    assert [s.label for s in await store.list()] == ["another"]
    kept = read_file(path)["servers"]
    assert kept[0] == hidden
    assert kept[1] == upper
    assert [e["label"] for e in kept] == ["My Notes", "UPPER", "another"]


async def test_a_label_that_differs_from_a_hidden_entry_only_in_case_is_free(tmp_path: Path) -> None:
    write_file(tmp_path, {"version": 1, "servers": [{"label": "UPPER", "url": "https://upper.example.com/mcp"}]})
    store = FileMcpServerStore(tmp_path, Reversing())

    await store.save(server("upper", "https://lower.example.com/mcp"))

    assert [s.label for s in await store.list()] == ["upper"]
    assert await store.labels_in_use() == ["upper", "upper"]


async def test_the_module_is_never_offered_a_hidden_entry(tmp_path: Path) -> None:
    write_file(tmp_path, {"version": 1, "servers": [{"label": "My Notes", "url": "https://hidden.example.com/mcp"}]})
    module = mcp_module(store=FileMcpServerStore(tmp_path, Reversing()))

    assert await module.servers() == []


# ---- 7. a file of a newer version ----


def newer(folder: Path) -> Path:
    return write_file(
        folder,
        {"version": 2, "servers": [{"label": "notes", "url": "https://n.example.com/mcp", "enabled": True, "extra": {"a": 1}}]},
    )


async def test_a_file_of_a_newer_version_is_listed(tmp_path: Path) -> None:
    newer(tmp_path)
    store = FileMcpServerStore(tmp_path, Reversing())

    assert [s.label for s in await store.list()] == ["notes"]
    assert not store.unreadable


async def test_a_file_of_a_newer_version_is_never_changed(tmp_path: Path) -> None:
    path = newer(tmp_path)
    before = path.read_bytes()
    store = FileMcpServerStore(tmp_path, Reversing())
    heard: list[str] = []
    store.on_changed(lambda: heard.append("changed"))

    with pytest.raises(McpStoreNewerVersionError) as saved:
        await store.save(server("other", "https://o.example.com/mcp"))
    with pytest.raises(McpStoreNewerVersionError):
        await store.save(server("notes", "https://n.example.com/mcp", enabled=False))
    with pytest.raises(McpStoreError):
        await store.remove("notes")

    assert path.read_bytes() == before
    assert sorted(os.listdir(tmp_path)) == [FILE, FILE + ".lock"]  # nothing moved aside, nothing new
    assert heard == []
    assert [s.label for s in await store.list()] == ["notes"]
    assert str(saved.value) == (
        "The list of servers on this computer was written by a newer version of Fadenstack (file version 2). "
        "It is shown but not changed here: update this app to change it."
    )


async def test_a_change_through_the_module_or_the_catalog_of_a_newer_file_is_refused_with_that_error(tmp_path: Path) -> None:
    newer(tmp_path)
    module = mcp_module(store=FileMcpServerStore(tmp_path, Reversing()))
    catalog = McpToolsCatalog(module)
    try:
        with pytest.raises(McpStoreNewerVersionError):
            await module.set_enabled("notes", False)
        with pytest.raises(McpStoreNewerVersionError):
            await module.add("more", URL)
        draft = new_server_draft()
        draft.label, draft.url = "more", URL
        with pytest.raises(McpStoreNewerVersionError):
            await catalog.save(None, draft)
        with pytest.raises(McpStoreNewerVersionError):
            await catalog.remove("notes")
    finally:
        catalog.dispose()


async def test_a_file_of_version_1_is_still_changed(tmp_path: Path) -> None:
    path = write_file(tmp_path, {"version": 1, "servers": []})
    store = FileMcpServerStore(tmp_path, Reversing())

    await store.save(server("notes", URL))

    assert read_file(path)["version"] == 1
    assert [e["label"] for e in read_file(path)["servers"]] == ["notes"]


# ---- 8. one tools/list request ----


async def test_listing_the_tools_is_one_request_whatever_the_server_says_of_more_pages(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    connection = await McpConnection.open(
        label="notes", url=httpx2.URL(fake.urls["both"]), headers={}, transport=fake, timeout=timedelta(seconds=10), version="t"
    )
    asked: list[Any] = []

    async def list_tools(*args: Any, **kwargs: Any) -> Any:
        asked.append((args, kwargs))
        return SimpleNamespace(tools=[Tool(name="a", input_schema={"type": "object"})], next_cursor="more")

    connection._client = SimpleNamespace(list_tools=list_tools)  # type: ignore[assignment]  # pyright: ignore[reportPrivateUsage]
    try:
        listed = await connection.list_tools()
    finally:
        await connection.close()

    assert [t.name for t in listed] == ["a"]
    assert asked == [((), {})]


async def test_listing_against_a_real_server_asks_for_tools_once(fakes: Callable[..., FakeMcpServer]) -> None:
    fake = fakes()
    connection = await McpConnection.open(
        label="notes", url=httpx2.URL(fake.urls["both"]), headers={}, transport=fake, timeout=timedelta(seconds=10), version="t"
    )
    try:
        listed = await connection.list_tools()
    finally:
        await connection.close()

    assert [t.name for t in listed] == ["echo", "delete_file", "write_note"]
    assert fake.rpcs.count("tools/list") == 1


# ---- 9. a header value the HTTP library cannot send ----


@pytest.mark.parametrize(
    "value",
    ["caf\u00e9", "token-\u4e2d", "emoji-\U0001f600", "bell\x07", "esc\x1b[0m", "del\x7f", "nel\x85"],
)
def test_a_header_value_httpx2_cannot_send_is_refused_before_it_is_kept(value: str) -> None:
    with pytest.raises(McpConfigError) as raised:
        check_server("notes", URL, {"X-Token": value})

    assert raised.value.problem == McpConfigProblem.VALUE_INVALID
    assert str(raised.value) == "The value of header 'X-Token' of 'notes' is not valid."
    assert value not in str(raised.value)


def test_an_ordinary_header_value_and_a_tab_are_still_accepted() -> None:
    check_server("notes", URL, {"Authorization": SECRET, "X-Note": "a\tb", "X-Empty": ""})


async def test_a_value_that_gets_past_the_check_fails_without_the_value_in_the_error(fakes: Callable[..., FakeMcpServer]) -> None:
    fake = fakes()
    value = "caf\u00e9-SECRETVALUE"

    with pytest.raises(McpConfigError) as raised:
        await McpConnection.open(
            label="notes",
            url=httpx2.URL(fake.urls["both"]),
            headers={"X-Token": value},
            transport=fake,
            timeout=timedelta(seconds=5),
            version="t",
        )

    assert raised.value.problem == McpConfigProblem.VALUE_INVALID
    assert not shows(raised.value, "SECRETVALUE")
    assert not shows(raised.value, value)


class _RaisesWithRequest(httpx2.AsyncBaseTransport):
    """A transport whose error carries the request, headers and all (what httpx2's own errors do)."""

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection failed", request=request)


async def test_no_header_value_sits_in_the_chain_of_a_connect_error() -> None:
    with pytest.raises(McpConnectError) as raised:
        await McpConnection.open(
            label="notes",
            url=httpx2.URL("http://127.0.0.1:8931/mcp"),
            headers={"Authorization": SECRET},
            transport=_RaisesWithRequest(),
            timeout=timedelta(seconds=5),
            version="t",
        )

    error = raised.value
    assert error.reason == McpConnectFailure.UNREACHABLE
    assert not shows(error, SECRET)
    assert not shows(error, "127.0.0.1")
    assert all(not isinstance(part, httpx2.HTTPError) for part in chain(error))
    assert isinstance(error.__cause__, McpCause)
    assert error.__cause__.kind
    assert error.__context__ is None or error.__suppress_context__


async def test_a_listing_that_fails_has_no_header_value_in_its_chain(fakes: Callable[..., FakeMcpServer]) -> None:
    fake = fakes()
    connection = await McpConnection.open(
        label="notes",
        url=httpx2.URL(fake.urls["both"]),
        headers={"Authorization": SECRET},
        transport=fake,
        timeout=timedelta(seconds=5),
        version="t",
    )

    async def broken(*_: Any, **__: Any) -> Any:
        request = httpx2.Request("POST", "http://127.0.0.1:8931/mcp", headers={"Authorization": SECRET})
        raise httpx2.ReadError("boom", request=request)

    connection._client = SimpleNamespace(list_tools=broken)  # type: ignore[assignment]  # pyright: ignore[reportPrivateUsage]
    try:
        with pytest.raises(McpConnectError) as raised:
            await connection.list_tools()
    finally:
        await connection.close()

    assert not shows(raised.value, SECRET)
    assert raised.value.__context__ is None


def test_a_cause_keeps_its_status_for_the_failure_it_stands_for() -> None:
    from fadenstack.mcp import McpFailure, mcp_failure_of  # noqa: PLC0415

    class WithStatusError(Exception):
        status = 403

    refused = McpConnectError("x", McpConnectFailure.UNREACHABLE, cause=WithStatusError("held " + SECRET))

    assert isinstance(refused.__cause__, McpCause)
    assert not shows(refused, SECRET)
    assert mcp_failure_of(refused) == McpFailure.SIGN_IN_REFUSED


def test_a_time_limit_stays_a_time_limit_in_the_cause() -> None:
    error = McpConnectError("x", McpConnectFailure.TIMEOUT, cause=httpx2.ReadTimeout("slow"))

    assert isinstance(error.__cause__, TimeoutError)


# ---- 10. the name lookup ----


async def _never(_host: str) -> list[str]:
    await asyncio.sleep(3600)
    return ["192.168.1.5"]


async def _unknown(_host: str) -> list[str]:
    raise OSError("no such name")


async def test_a_lookup_that_never_answers_counts_as_a_name_that_does_not_resolve() -> None:
    url = httpx2.URL("http://nas.example/mcp")

    async def refusal(resolve: Callable[[str], Any], limit: timedelta) -> McpPlainHttpRefusal:
        with pytest.raises(McpPlainHttpRefusedError) as raised:
            await check_mcp_plain_http(url, plain_http_in_lan=True, permitted=True, resolve=resolve, resolve_timeout=limit)
        return raised.value.reason

    slow = await asyncio.wait_for(refusal(_never, timedelta(seconds=0.05)), timeout=10)
    missing = await refusal(_unknown, timedelta(seconds=5))

    assert slow == missing == McpPlainHttpRefusal.NOT_LOCAL


async def test_a_lookup_that_answers_in_time_is_used() -> None:
    async def near(_host: str) -> list[str]:
        return ["192.168.1.5"]

    assert (
        await check_mcp_plain_http(
            httpx2.URL("http://nas.example/mcp"),
            plain_http_in_lan=True,
            permitted=True,
            resolve=near,
            resolve_timeout=timedelta(seconds=5),
        )
        is True
    )
