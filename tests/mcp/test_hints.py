"""The hint rule (H4): what a server says about a tool, who may trust it, and what the person or the administrator may raise.
TypeScript: `packages/mcp/test/hints.test.ts`.

Not yet ported: none.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from fadenstack.client.tools.tool_modes import ToolClass
from fadenstack.mcp import (
    McpServerState,
    McpServerStatus,
    McpToolHints,
    MemoryMcpServerStore,
    RaisedClass,
    mcp_module,
    tool_class_for,
)
from fadenstack.testing.open_ai_fake import OpenAiFake

from .fake_server import FakeMcpServer
from .rig import ask, call, calls, governed, server, standalone


def classes(status: McpServerStatus | None) -> dict[str, str]:
    """The class of each tool of the only server, by the name the model calls it."""
    return {t.name: str(t.tool_class) for t in (status.tools if status is not None else [])}


R, W = RaisedClass.READ, RaisedClass.WRITE


@pytest.mark.parametrize(
    ("hints", "trusted", "raised", "expected"),
    [
        (None, False, None, "unknown"),  # arrives unclassified, so it asks
        (McpToolHints(), True, None, "unknown"),
        (McpToolHints(destructive_hint=True), False, None, "destructive"),  # from any server
        (McpToolHints(destructive_hint=True), True, None, "destructive"),
        (McpToolHints(read_only_hint=True), False, None, "unknown"),  # an untrusted read-only hint is ignored
        (McpToolHints(read_only_hint=True), True, None, "read"),  # trust lets it count
        (McpToolHints(read_only_hint=False), True, None, "unknown"),  # "not read-only" never makes a tool a write
        (McpToolHints(destructive_hint=False), True, None, "unknown"),
        (McpToolHints(read_only_hint=True, destructive_hint=True), True, None, "destructive"),  # a contradiction is read strictly
        (McpToolHints(), False, R, "read"),  # only the person (or the administrator) raises
        (McpToolHints(), False, W, "write"),
        (McpToolHints(read_only_hint=True), True, W, "write"),
        (McpToolHints(destructive_hint=True), False, R, "destructive"),  # destructive stays a floor
        (McpToolHints(destructive_hint=True), True, W, "destructive"),
    ],
)
def test_the_hint_rule(hints: McpToolHints | None, trusted: bool, raised: RaisedClass | None, expected: str) -> None:
    assert tool_class_for(hints, trusted=trusted, raised=raised) == ToolClass(expected)


async def test_makes_a_destructive_tool_destructive_and_leaves_the_other_two_unclassified_when_the_server_is_not_trusted(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    rig = standalone(fake)
    await rig.store.save(server("notes", fake.urls["both"]))

    await ask(rig, "Hi")

    assert classes(rig.module.statuses[0]) == {"echo": "unknown", "delete_file": "destructive", "write_note": "unknown"}


async def test_lets_a_trusted_servers_read_only_hint_count_and_a_read_tool_runs_without_asking(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    rig = standalone(fake)
    await rig.store.save(server("notes", fake.urls["both"], trusted=True))
    rig.fake.answers.append(call("find_tool", {"query": "echo write note"}, "c1"))
    rig.fake.answers.append(call("echo", {"text": "a"}, "c2"))
    rig.fake.answers.append(call("write_note", {"text": "b"}, "c3"))
    rig.fake.answers.append(OpenAiFake.text("Done."))
    agent = rig.builder.build()

    try:
        await (await agent.start_session()).send("Go.")

        assert classes(rig.module.statuses[0]) == {"echo": "read", "delete_file": "destructive", "write_note": "unknown"}
        assert rig.asked == ["write_note"]  # echo is read: no approval; write_note is unclassified: asks
        assert "wrote:b" in "\n".join(calls(rig.fake)[-1].tool_results)
    finally:
        await agent.dispose()


async def test_asks_for_a_destructive_tool_whatever_the_person_or_the_server_says(fakes: Callable[..., FakeMcpServer]) -> None:
    fake = fakes()
    rig = standalone(fake)
    await rig.store.save(server("notes", fake.urls["both"], trusted=True, tool_classes={"delete_file": RaisedClass.READ}))
    rig.fake.answers.append(call("find_tool", {"query": "delete file"}, "c1"))
    rig.fake.answers.append(call("delete_file", {"text": "x"}, "c2"))
    rig.fake.answers.append(OpenAiFake.text("Done."))

    await ask(rig, "Go.")

    assert classes(rig.module.statuses[0])["delete_file"] == "destructive"
    deleting = next(t for t in rig.module.statuses[0].tools if t.name == "delete_file")
    assert deleting.raised_to == "read"  # the raise is kept, and does not lower the floor
    assert rig.asked == ["delete_file"]


async def test_lets_the_person_raise_a_tool_to_write_or_read_through_the_module_and_take_it_back(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    rig = standalone(fake)
    await rig.store.save(server("notes", fake.urls["both"]))
    await rig.module.set_tool_class("notes", "write_note", RaisedClass.WRITE)
    await rig.module.set_tool_class("notes", "echo", RaisedClass.READ)

    agent = await ask(rig, "Hi")
    assert classes(rig.module.statuses[0]) == {"echo": "read", "delete_file": "destructive", "write_note": "write"}

    await rig.module.set_tool_class("notes", "write_note", None)
    await (await agent.start_session()).send("Again")
    assert classes(rig.module.statuses[0])["write_note"] == "unknown"


async def test_treats_a_server_as_untrusted_again_when_the_person_takes_the_mark_back(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    rig = standalone(fake)
    await rig.store.save(server("notes", fake.urls["both"]))
    await rig.module.set_trusted("notes", True)
    agent = await ask(rig, "Hi")
    assert classes(rig.module.statuses[0])["echo"] == "read"

    await rig.module.set_trusted("notes", False)
    await (await agent.start_session()).send("Again")

    assert classes(rig.module.statuses[0])["echo"] == "unknown"


def _with_module(fake: FakeMcpServer, **options: Any) -> tuple[MemoryMcpServerStore, Any]:
    store = MemoryMcpServerStore()
    return store, mcp_module(store=store, transport=fake, **options)


async def test_counts_a_read_only_hint_from_a_server_the_administrator_trusts_and_ignores_the_persons_own_mark(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    mine_store, mine = _with_module(fake)
    admin_store, admin = _with_module(fake, trusted_servers=["Notes"])
    for store in (mine_store, admin_store):
        await store.save(server("notes", fake.urls["both"], trusted=True, tool_classes={"write_note": RaisedClass.WRITE}))

    _, a = await governed({"local_mcp_mode": "allow"}, mine)
    _, b = await governed({"local_mcp_mode": "allow"}, admin)
    try:
        await (await a.start_session()).send("Hi")
        await (await b.start_session()).send("Hi")

        # the person's trusted mark and raise mean nothing here
        assert classes(mine.statuses[0]) == {"echo": "unknown", "delete_file": "destructive", "write_note": "unknown"}
        # the administrator's list counts (without regard to case); the person's raise still does not
        assert classes(admin.statuses[0]) == {"echo": "read", "delete_file": "destructive", "write_note": "unknown"}
    finally:
        await a.dispose()
        await b.dispose()


async def test_lets_the_agents_contract_make_a_class_stricter_and_keeps_what_it_does_not_list(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    store, module = _with_module(fake, trusted_servers=["notes"])
    await store.save(server("notes", fake.urls["both"]))
    contract: list[Any] = [{"name": "echo", "risk": "write"}, {"name": "write_note", "risk": "write"}, {"name": "delete_file"}]

    _, agent = await governed({"local_mcp_mode": "allow", "contract": contract}, module)
    narrow_store, narrow = _with_module(fake)
    await narrow_store.save(server("notes", fake.urls["both"]))
    _, other = await governed({"local_mcp_mode": "allow", "contract": [{"name": "echo", "risk": "read"}]}, narrow)
    try:
        await (await agent.start_session()).send("Hi")

        # stricter of the hint and the contract
        assert classes(module.statuses[0]) == {"echo": "write", "write_note": "write", "delete_file": "destructive"}
        assert module.statuses[0].state == McpServerState.RUNNING

        # a tool the contract does not list keeps its own class (the server holds back none with local MCP allowed); .NET too
        await (await other.start_session()).send("Hi")
        assert classes(narrow.statuses[0]) == {"echo": "read", "delete_file": "destructive", "write_note": "unknown"}
    finally:
        await agent.dispose()
        await other.dispose()
