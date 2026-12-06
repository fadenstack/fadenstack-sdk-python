"""The Tools view's side of the MCP module: the person's servers with their state, tools and classes, the trust mark and the
raises, the plain-http switch, the draft with kept header values, the test, the pasted import, the cloud tools. .NET:
`McpToolsCatalogTests`. TypeScript: `packages/mcp/test/toolsCatalog.test.ts`.

PARITY: the draft's `callTimeoutSeconds` is `call_timeout`, a `timedelta` of whole seconds (5 to 600); a record's `call_timeout`
is a `timedelta`, and `None` where the draft said the default. `TestOutcome` is imported as `Outcome`: pytest would take a class
named `Test...` for a test class.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest

from fadenstack.agents.backend import AgentConnection
from fadenstack.agents.local_tools import (
    AppToolInfo,
    CloudToolsStatus,
    ImportCandidateInfo,
    ImportNote,
    ImportPreview,
    ImportProblem,
    ImportSkipReason,
    LocalPlainHttpRefusal,
    LocalServerState,
    LocalToolClass,
    LocalToolRaise,
    SecretPairDraft,
    ServerDraft,
    ServerProblem,
    ToolsPolicy,
    new_server_draft,
)
from fadenstack.agents.local_tools import TestOutcome as Outcome
from fadenstack.agents.machine_policy import MachinePolicy
from fadenstack.agents.tools import AgentTool
from fadenstack.client import AgentToolInfo
from fadenstack.client.tools.tool_modes import ToolClass
from fadenstack.mcp import McpToolsCatalog, RaisedClass, agent_tools_view
from fadenstack.mcp.tools_catalog import AgentToolsView

from .fake_server import FakeMcpServer
from .rig import Rig, ask, server, standalone

URL_OK = "http://127.0.0.1:8931/mcp"
LAN = "http://192.168.1.5:8931/mcp"
WARNING = "2026-11-15"
SECRET = "Bearer s3cr3t-token"

CATALOGS: list[McpToolsCatalog] = []


@pytest.fixture(autouse=True)
def _catalogs_disposed() -> Iterator[None]:
    yield
    while CATALOGS:
        CATALOGS.pop().dispose()


def catalog_of(rig: Rig, agent: AgentToolsView | None = None) -> McpToolsCatalog:
    made = McpToolsCatalog(rig.module, agent)
    CATALOGS.append(made)
    return made


async def started(fake: FakeMcpServer, *, policy: MachinePolicy | None = None) -> tuple[Rig, McpToolsCatalog, FakeMcpServer]:
    rig = standalone(fake, policy=policy)
    await rig.store.save(server("files", URL_OK))
    agent = await ask(rig, "hello")
    catalog = catalog_of(rig, agent_tools_view(agent))
    await catalog.refresh()
    return rig, catalog, fake


def draft(**more: Any) -> ServerDraft:
    """A new draft with a label and an address, and what the test changes."""
    made = new_server_draft()
    made.label, made.url = "notes", "https://mcp.example.com/mcp"
    for name, value in more.items():
        setattr(made, name, value)
    return made


def pair(name: str, value: str, *, kept: bool = False) -> SecretPairDraft:
    return SecretPairDraft(name, value, kept)


# ---- the page's lists ----


async def test_lists_a_running_server_with_its_tools_their_classes_and_the_policy(fakes: Callable[..., FakeMcpServer]) -> None:
    _, catalog, _ = await started(fakes())

    assert catalog.signed_in is True
    assert catalog.policy == ToolsPolicy.ALLOWED
    assert catalog.marks_are_yours is True
    assert catalog.servers_kept_on_disk is False  # the rig's store is in memory
    [files] = catalog.local_servers
    assert (files.label, files.state, files.enabled, files.origin, files.where, files.plain_http_applies) == (
        "files",
        LocalServerState.RUNNING,
        True,
        "typed",
        URL_OK,
        False,
    )
    assert isinstance(files.running_since, datetime)
    assert [(t.name, t.class_) for t in files.tools] == [
        ("echo", LocalToolClass.UNKNOWN),
        ("delete_file", LocalToolClass.DESTRUCTIVE),
        ("write_note", LocalToolClass.UNKNOWN),
    ]
    assert (files.tools[0].read_only, files.tools[0].raise_) == (True, LocalToolRaise.NONE)


async def test_is_not_signed_in_without_a_running_agent_and_says_so_for_a_policy_that_is_not_known(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    rig = standalone(fakes())
    catalog = catalog_of(rig)

    assert catalog.signed_in is False
    assert catalog.policy == ToolsPolicy.UNKNOWN
    assert catalog.plain_http_permitted is False
    assert (await catalog.get_cloud_tools()).status == CloudToolsStatus.NOT_SIGNED_IN


async def test_says_starting_for_a_server_that_is_on_and_not_attached_yet_and_off_for_one_that_is_off(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    rig, catalog, _ = await started(fakes())
    await rig.store.save(server("later", "https://later.example.com/mcp"))
    await rig.store.save(server("quiet", "https://quiet.example.com/mcp", enabled=False))
    await catalog.refresh()

    def state(label: str) -> LocalServerState:
        return next(s for s in catalog.local_servers if s.label == label).state

    assert state("later") == LocalServerState.STARTING
    assert state("quiet") == LocalServerState.OFF


async def test_says_not_allowed_where_the_machine_policy_forbids_mcp(fakes: Callable[..., FakeMcpServer]) -> None:
    _, catalog, _ = await started(fakes(), policy=MachinePolicy.from_json('{"mcp":"forbidden"}'))

    assert catalog.policy == ToolsPolicy.NOT_ALLOWED
    assert catalog.local_servers[0].state == LocalServerState.NOT_ALLOWED


async def test_carries_names_of_headers_never_a_value_and_strips_a_query_from_the_address(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    rig = standalone(fakes())
    await rig.store.save(server("api", "https://mcp.example.com/mcp?token=abc", headers={"Authorization": SECRET, "X-Empty": ""}))
    catalog = catalog_of(rig)
    await catalog.refresh()

    [api] = catalog.local_servers

    assert (api.secret_names, api.missing_values, api.where) == (
        ("Authorization", "X-Empty"),
        ("X-Empty",),
        "https://mcp.example.com/mcp",
    )
    assert "s3cr3t" not in repr(catalog.local_servers)
    assert "token=abc" not in repr(catalog.local_servers)


async def test_tells_the_view_when_something_moved_and_stops_after_dispose(fakes: Callable[..., FakeMcpServer]) -> None:
    rig, catalog, _ = await started(fakes())
    told = 0

    def heard() -> None:
        nonlocal told
        told += 1

    stop = catalog.on_changed(heard)
    await rig.store.save(server("more", "https://more.example.com/mcp"))
    await catalog.refresh()
    assert told > 0
    stop()
    before = told
    await catalog.set_enabled("more", False)
    assert told == before
    catalog.dispose()


# ---- the marks ----


async def test_raises_a_tool_and_takes_it_back_trusts_a_server_so_its_read_only_hint_counts_and_never_raises_a_destructive_one(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    _, catalog, _ = await started(fakes())
    rig_store = catalog._module.store
    assert rig_store is not None
    await catalog.set_tool_class("files", "write_note", LocalToolRaise.WRITE)
    await catalog.set_tool_class("files", "delete_file", LocalToolRaise.READ)
    await catalog.set_tool_class("files", "no-such-tool", LocalToolRaise.READ)

    def tool(name: str) -> Any:
        return next(t for t in catalog.local_servers[0].tools if t.name == name)

    assert (tool("write_note").class_, tool("write_note").raise_) == (LocalToolClass.WRITE, LocalToolRaise.WRITE)
    assert (tool("delete_file").class_, tool("delete_file").raise_) == (LocalToolClass.DESTRUCTIVE, LocalToolRaise.NONE)
    kept = await rig_store.get("files")
    assert kept is not None
    assert dict(kept.tool_classes) == {"write_note": RaisedClass.WRITE}

    assert tool("echo").class_ == LocalToolClass.UNKNOWN  # the server's own word is not enough
    await catalog.set_trusted("files", True)
    assert catalog.local_servers[0].trusted is True
    assert tool("echo").class_ == LocalToolClass.READ

    await catalog.set_tool_class("files", "write_note", LocalToolRaise.NONE)
    assert (tool("write_note").class_, tool("write_note").raise_) == (LocalToolClass.UNKNOWN, LocalToolRaise.NONE)


# ---- the switch ----


async def test_the_switch_turns_on_with_the_warnings_version_writes_the_audit_line_and_off_with_none(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    rig = standalone(fakes())
    await rig.store.save(server("nas", LAN, enabled=False))
    agent = await ask(rig, "hi")
    catalog = catalog_of(rig, agent_tools_view(agent))
    await catalog.refresh()
    assert catalog.plain_http_permitted is True
    assert (catalog.local_servers[0].plain_http_applies, catalog.local_servers[0].plain_http_in_lan) == (True, False)

    assert await catalog.set_plain_http_in_lan("nas", True, WARNING) == ServerProblem.NONE
    assert catalog.local_servers[0].plain_http_in_lan is True
    assert await catalog.set_plain_http_in_lan("nas", False) == ServerProblem.NONE
    assert catalog.local_servers[0].plain_http_in_lan is False
    assert [(a.state, a.warning_version) for a in await rig.store.audit()] == [("on", WARNING), ("off", None)]


async def test_the_switch_is_refused_for_a_server_that_is_sent_a_header_and_says_it_as_a_problem(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    rig = standalone(fakes())
    await rig.store.save(server("api", "http://127.0.0.1:3000/mcp", headers={"Authorization": SECRET}))
    catalog = catalog_of(rig)

    assert await catalog.set_plain_http_in_lan("api", True, WARNING) == ServerProblem.PLAIN_HTTP_WITH_HEADERS


async def test_the_switch_shows_each_refusal_the_module_gives_and_that_the_policy_forbids_it(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    rig = standalone(fake, policy=MachinePolicy.from_json('{"plainHttp":"forbidden"}'))
    await rig.store.save(server("off-switch", LAN))
    await rig.store.save(server("on-switch", "http://192.168.1.6:8931/mcp", plain_http_in_lan=True))
    agent = await ask(rig, "hi")
    catalog = catalog_of(rig, agent_tools_view(agent))
    await catalog.refresh()

    assert catalog.plain_http_permitted is False

    def refusal(label: str) -> Any:
        return next(s for s in catalog.local_servers if s.label == label)

    assert (refusal("off-switch").state, refusal("off-switch").plain_http_refusal) == (
        LocalServerState.NOT_ALLOWED,
        LocalPlainHttpRefusal.NO_OPT_IN,
    )
    assert (refusal("on-switch").state, refusal("on-switch").plain_http_refusal) == (
        LocalServerState.NOT_ALLOWED,
        LocalPlainHttpRefusal.NOT_ALLOWED,
    )
    assert fake.seen == []


# ---- the sheet ----


async def test_checks_a_draft_for_each_rule_and_says_which(fakes: Callable[..., FakeMcpServer]) -> None:
    _, catalog, _ = await started(fakes())

    def problem(original: str | None = None, **more: Any) -> ServerProblem:
        return catalog.validate(draft(**more), original)

    assert problem() == ServerProblem.NONE
    assert problem(label=" ") == ServerProblem.LABEL_MISSING
    assert problem(label="-bad") == ServerProblem.LABEL_INVALID
    assert problem(label="FILES") == ServerProblem.LABEL_TAKEN
    assert problem("files", label="files") == ServerProblem.NONE
    assert problem(url="") == ServerProblem.ADDRESS_MISSING
    assert problem(url="not a url") == ServerProblem.ADDRESS_INVALID
    assert problem(url="ftp://x.example.com") == ServerProblem.ADDRESS_INVALID
    assert problem(call_timeout=timedelta(seconds=4)) == ServerProblem.TIMEOUT_OUT_OF_RANGE
    assert problem(call_timeout=timedelta(seconds=601)) == ServerProblem.TIMEOUT_OUT_OF_RANGE
    assert problem(headers=[pair("bad name", "x")]) == ServerProblem.NAME_INVALID
    assert problem(headers=[pair("A", "x\ny")]) == ServerProblem.VALUE_INVALID
    assert problem(headers=[pair("A", "1"), pair("a", "2")]) == ServerProblem.NAME_INVALID
    assert problem(url=LAN, headers=[pair("A", "x")]) == ServerProblem.PLAIN_HTTP_WITH_HEADERS
    assert problem(url="http://8.8.8.8/mcp") == ServerProblem.PLAIN_HTTP_NOT_LOCAL
    assert problem(headers=[pair(f"H{i}", "x") for i in range(21)]) == ServerProblem.TOO_MANY_HEADERS


async def test_saves_a_new_server_off_or_on_replaces_one_and_renames_it(fakes: Callable[..., FakeMcpServer]) -> None:
    rig, catalog, _ = await started(fakes())

    assert await catalog.save(None, draft(enabled=False)) == ServerProblem.NONE
    notes = await rig.store.get("notes")
    assert notes is not None
    assert (notes.enabled, notes.reviewed, notes.url, notes.call_timeout) == (
        False,
        True,
        "https://mcp.example.com/mcp",
        timedelta(seconds=120),
    )
    renamed = draft(label="notes-2", url="https://other.example.com/mcp", call_timeout=timedelta(seconds=30))
    assert await catalog.save("notes", renamed) == ServerProblem.NONE
    assert await rig.store.get("notes") is None
    second = await rig.store.get("notes-2")
    assert second is not None
    assert (second.url, second.call_timeout) == ("https://other.example.com/mcp", timedelta(seconds=30))
    assert await catalog.save(None, draft(label="NOTES-2")) == ServerProblem.LABEL_TAKEN


async def test_opens_a_draft_with_header_names_and_kept_marks_never_a_value_and_keeps_the_saved_value_unless_it_is_replaced(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    rig, catalog, _ = await started(fakes())
    await catalog.save(None, draft(headers=[pair("Authorization", SECRET), pair("X-Org", "acme")]))

    opened = await catalog.get_draft("notes")
    assert opened is not None
    assert opened.headers == [pair("Authorization", "", kept=True), pair("X-Org", "", kept=True)]
    assert "s3cr3t" not in repr(opened)
    assert "acme" not in repr(opened)

    opened.headers[1] = pair("X-Org", "globex")
    assert await catalog.save("notes", opened) == ServerProblem.NONE
    saved = await rig.store.get("notes")
    assert saved is not None
    assert dict(saved.headers) == {"Authorization": SECRET, "X-Org": "globex"}
    assert await catalog.get_draft("missing") is None


async def test_keeps_the_marks_and_the_switch_of_a_saved_server_on_an_edit_and_turns_the_switch_off_when_the_address_moved(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    rig, catalog, _ = await started(fakes())
    await rig.store.save(server("nas", LAN, trusted=True, tool_classes={"write_note": RaisedClass.WRITE}, plain_http_in_lan=True))
    await catalog.refresh()
    same = await catalog.get_draft("nas")
    assert same is not None
    same.call_timeout = timedelta(seconds=45)
    await catalog.save("nas", same)
    kept = await rig.store.get("nas")
    assert kept is not None
    assert (kept.trusted, dict(kept.tool_classes), kept.plain_http_in_lan, kept.call_timeout) == (
        True,
        {"write_note": RaisedClass.WRITE},
        True,
        timedelta(seconds=45),
    )

    moved = await catalog.get_draft("nas")
    assert moved is not None
    moved.url = "http://192.168.1.99:8931/mcp"
    await catalog.save("nas", moved)
    after = await rig.store.get("nas")
    assert after is not None
    assert after.plain_http_in_lan is False
    assert [a.state for a in await rig.store.audit()] == ["off"]


async def test_tests_a_draft_the_tools_of_a_running_server_a_refusal_of_plain_http_a_failure_and_a_policy_that_forbids_it(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    _, catalog, fake = await started(fakes())
    ok = await catalog.test(draft(url=URL_OK), None)
    assert (ok.outcome, ok.tools) == (Outcome.STARTED, ("echo", "delete_file", "write_note"))

    refused = await catalog.test(draft(url=LAN), None)
    assert (refused.outcome, refused.plain_http) == (Outcome.FAILED, LocalPlainHttpRefusal.NO_OPT_IN)
    assert all(s.headers.get("host") != "192.168.1.5:8931" for s in fake.seen)

    failed = await catalog.test(draft(url="http://127.0.0.1:8931/nope"), None)
    assert failed.outcome == Outcome.FAILED
    assert failed.error
    assert "127.0.0.1" not in failed.error

    _, blocked, _ = await started(fakes(), policy=MachinePolicy.from_json('{"mcp":"forbidden"}'))
    assert (await blocked.test(draft(url=URL_OK), None)).outcome == Outcome.NOT_ALLOWED


async def test_sends_a_header_to_the_server_when_it_tests_and_never_puts_its_value_in_the_result(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    _, catalog, _ = await started(fakes(require_authorization=SECRET))

    result = await catalog.test(draft(url=URL_OK, headers=[pair("Authorization", SECRET)]), None)
    assert result.outcome == Outcome.STARTED
    wrong = await catalog.test(draft(url=URL_OK, headers=[pair("Authorization", "Bearer nope")]), None)
    assert wrong.outcome == Outcome.FAILED
    text = repr([result, wrong])
    assert "s3cr3t" not in text
    assert "nope" not in text


async def test_removes_a_server_and_restarts_one_by_connecting_again_at_the_next_message(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    rig, catalog, fake = await started(fakes())

    def initializes() -> int:
        return len([r for r in fake.rpcs if r in ("initialize", "server/discover")])

    before = initializes()
    await ask(rig, "again")
    assert initializes() == before  # the connection is kept between messages
    await catalog.restart("files")
    await ask(rig, "after restart")
    assert initializes() == before + 1
    await catalog.restart("no-such-server")
    await catalog.remove("files")
    assert list(catalog.local_servers) == []


# ---- the pasted import ----

PASTED = json.dumps(
    {
        "mcpServers": {
            "remote": {
                "type": "http",
                "url": "https://remote.example.com/mcp",
                "headers": {"Authorization": "Bearer pasted-secret", "X-Key": "${env:KEY}"},
            },
            "files": {"type": "http", "url": "https://files-clash.example.com/mcp"},
            "nas": {"type": "http", "url": LAN},
            "prog": {"command": "npx", "args": ["x"]},
            "old": {"type": "sse", "url": "https://sse.example.com/mcp"},
            "none": {"type": "http"},
            "weird": {"type": "http", "url": "ftp://x.example.com"},
        }
    }
)


async def test_previews_names_only_says_why_each_other_server_is_not_offered_and_copies_nothing(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    rig, catalog, _ = await started(fakes())

    preview = await catalog.read_import(PASTED)

    assert preview.problem == ImportProblem.NONE
    assert preview.servers == (
        ImportCandidateInfo(
            label="remote", where="https://remote.example.com/mcp", notes=(ImportNote.HEADERS_LEFT_OUT,), detail="X-Key"
        ),
        ImportCandidateInfo(label="prog", where="npx", notes=()),  # a program is offered now, as .NET offers it
    )
    assert [(s.name, s.reason) for s in preview.skipped] == [
        ("nas", ImportSkipReason.NETWORK_SERVER),
        ("old", ImportSkipReason.SSE),
        ("none", ImportSkipReason.NOTHING_TO_START),
        ("weird", ImportSkipReason.NOT_VALID),
        ("files", ImportSkipReason.LABEL_TAKEN),
    ]
    assert next(s for s in preview.skipped if s.name == "weird").problem == ServerProblem.ADDRESS_INVALID
    assert "pasted-secret" not in repr(preview)
    assert [s.label for s in await rig.store.list()] == ["files"]


async def test_adds_only_the_ticked_ones_switched_off_not_reviewed_not_trusted_the_switch_off_with_the_header_values_kept(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    rig, catalog, _ = await started(fakes())
    preview = await catalog.read_import(PASTED)

    assert await catalog.import_(preview, ["remote", "files", "prog"]) == 2
    assert await catalog.import_(preview, ["remote"]) == 0  # a preview is used once
    program = await rig.store.get("prog")
    assert program is not None
    assert (program.command, program.arguments, program.enabled, program.reviewed, program.trusted) == (
        "npx",
        ("x",),
        False,
        False,
        False,
    )
    added = await rig.store.get("remote")
    assert added is not None
    assert (added.enabled, added.reviewed, added.trusted, dict(added.tool_classes), added.imported_from) == (
        False,
        False,
        False,
        {},
        "mcpServers",
    )
    assert dict(added.headers) == {"Authorization": "Bearer pasted-secret"}
    assert added.plain_http_in_lan is False
    listed = next(s for s in catalog.local_servers if s.label == "remote")
    assert (listed.origin, listed.state) == ("mcpServers", LocalServerState.OFF)


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("", ImportProblem.EMPTY),
        ("not json", ImportProblem.NOT_JSON),
        ("{}", ImportProblem.NO_SERVER_LIST),
        ("x" * (300 * 1024), ImportProblem.TOO_LARGE),
    ],
)
async def test_says_why_a_text_cannot_be_read(fakes: Callable[..., FakeMcpServer], text: str, problem: ImportProblem) -> None:
    _, catalog, _ = await started(fakes())

    assert await catalog.read_import(text) == ImportPreview(problem=problem, servers=(), skipped=())


# ---- the cloud tools ----


async def _nothing() -> list[AgentToolInfo]:
    return []


@dataclass(slots=True)
class View:
    """What a test says of the running agent."""

    list_cloud_tools: Callable[[], Any] = field(default=_nothing)
    is_running: bool = True
    connection: AgentConnection = AgentConnection.GOVERNED
    context: Any = None
    tools: Sequence[AgentTool] = ()

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        return lambda: None


def tool_info(name: str, **more: Any) -> AgentToolInfo:
    fields: dict[str, Any] = {
        "name": name,
        "server": "crm",
        "description": f"{name} tool",
        "allowed": True,
        "enabled": True,
        **more,
    }
    return AgentToolInfo(**fields)


async def test_lists_the_cloud_tools_and_says_when_the_server_lists_none_or_cannot_be_read(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    rig = standalone(fakes())

    async def list_it(answer: Callable[[], Any]) -> Any:
        return await catalog_of(rig, cast("AgentToolsView", View(list_cloud_tools=answer))).get_cloud_tools()

    async def two() -> list[AgentToolInfo]:
        return [tool_info("find"), tool_info("off", enabled=False)]

    async def none() -> None:
        return None

    async def down() -> list[AgentToolInfo]:
        raise RuntimeError("down")

    listed = await list_it(two)
    assert listed.status == CloudToolsStatus.LISTED
    assert [(t.name, t.server, t.allowed, t.enabled) for t in listed.tools] == [
        ("find", "crm", True, True),
        ("off", "crm", True, False),
    ]
    assert (await list_it(none)).status == CloudToolsStatus.NOT_LISTED
    assert (await list_it(down)).status == CloudToolsStatus.UNAVAILABLE


async def test_leaves_the_marks_to_the_administrator_when_governed(fakes: Callable[..., FakeMcpServer]) -> None:
    rig = standalone(fakes())
    await rig.store.save(server("files", URL_OK))
    catalog = catalog_of(rig, cast("AgentToolsView", View()))
    assert catalog.marks_are_yours is False

    await catalog.set_trusted("files", True)
    await catalog.set_tool_class("files", "echo", LocalToolRaise.WRITE)

    kept = await rig.store.get("files")
    assert kept is not None
    assert (kept.trusted, dict(kept.tool_classes)) == (False, {})


# ---- the app's tools and the connection ----


def entry(name: str, source: str) -> AgentTool:
    return cast("AgentTool", SimpleNamespace(name=name, description=f"{name} d", tool_class=ToolClass.READ, source=source))


async def test_lists_only_the_host_tools_of_a_started_agent(fakes: Callable[..., FakeMcpServer]) -> None:
    rig = standalone(fakes())
    tools = [entry("read_page", "host"), entry("search", "mcp"), entry("load_skill", "skills"), entry("gw", "gateway")]

    running = catalog_of(rig, cast("AgentToolsView", View(tools=tools)))
    stopped = catalog_of(rig, cast("AgentToolsView", View(tools=tools, is_running=False)))

    assert list(running.app_tools) == [AppToolInfo(name="read_page", description="read_page d", tool_class=ToolClass.READ)]
    assert list(stopped.app_tools) == []
    assert list(catalog_of(rig).app_tools) == []


async def test_is_governed_only_when_the_agents_connection_is(fakes: Callable[..., FakeMcpServer]) -> None:
    rig = standalone(fakes())

    assert catalog_of(rig, cast("AgentToolsView", View(connection=AgentConnection.GOVERNED))).governed is True
    assert catalog_of(rig, cast("AgentToolsView", View(connection=AgentConnection.STANDALONE))).governed is False
    assert catalog_of(rig).governed is False


async def test_reads_the_host_tools_of_a_real_agent(fakes: Callable[..., FakeMcpServer]) -> None:
    _, catalog, _ = await started(fakes())

    assert catalog.governed is False  # the rig is standalone
    assert all(len(t.name) > 0 for t in catalog.app_tools)
