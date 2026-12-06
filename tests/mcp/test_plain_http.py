"""Where an MCP server over HTTP may be reached (OWASP ASVS 5.0 V12): https anywhere; plain http to this computer, and to the
local network only with the person's switch, where the agent's profile and this computer's policy allow it, and never with a
header value. Every change of the switch goes into the device's audit log and, governed and where the profile lists the feature,
to the server. .NET: `McpPlainHttpTests`. TypeScript: `packages/mcp/test/plainHttp.test.ts`.

PARITY: a browser cannot resolve names, so the TypeScript rule sorts a host by its spelling (`hostScope`); Python resolves a
name as .NET does (`check_mcp_plain_http` is a coroutine and takes a `resolve`), so the cases with a name (`nas`, `nas.local`,
`printer.lan`, `box.home.arpa`, `mcp.example.com`) give the name an address through a resolver of the test (no test reaches real
DNS). `check_server` still sorts by spelling, as TypeScript does.
"""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx2
import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approval_store import MemoryApprovalStore
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.machine_policy import MachinePolicy
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.mcp import (
    PLAIN_HTTP_EVENT_FEATURE,
    McpConfigError,
    McpConfigProblem,
    McpImportSkipKind,
    McpPlainHttpRefusal,
    McpPlainHttpRefusedError,
    McpServerState,
    MemoryMcpServerStore,
    check_mcp_plain_http,
    check_server,
    mcp_module,
    mcp_origin,
)
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeReply

from ..client.clock import resolving
from ..client.signed_in import signed_in
from .fake_server import FakeMcpServer
from .rig import ask, server, standalone

LAN = "http://192.168.1.5:8931/mcp"  # the fake server answers by path: nothing leaves the process
WARNING = "2026-11-15"

RESOLVE = resolving(
    {
        "nas": ["192.168.1.7"],
        "nas.local": ["192.168.1.8"],
        "printer.lan": ["10.0.0.9"],
        "box.home.arpa": ["192.168.1.10"],
        "mcp.example.com": ["93.184.216.34"],
    }
)


async def check(url: str, *, headers: dict[str, str] | None = None, lan: bool = False, permitted: bool = False) -> bool:
    return await check_mcp_plain_http(
        httpx2.URL(url), headers=headers, plain_http_in_lan=lan, permitted=permitted, resolve=RESOLVE
    )


async def refusal(
    url: str, *, headers: dict[str, str] | None = None, lan: bool = False, permitted: bool = False
) -> McpPlainHttpRefusal | None:
    try:
        await check(url, headers=headers, lan=lan, permitted=permitted)
    except McpPlainHttpRefusedError as error:
        return error.reason
    return None


async def test_the_rule_lets_https_go_anywhere_and_plain_http_to_this_computer_a_header_only_to_the_three_spellings() -> None:
    assert await check("https://mcp.example.com/mcp", headers={"A": "b"}) is False
    assert await check("http://localhost:3000/mcp", headers={"A": "b"}) is False
    assert await check("http://127.0.0.1:3000/mcp", headers={"A": "b"}) is False
    assert await check("http://[::1]:3000/mcp", headers={"A": "b"}) is False
    assert await check("http://127.0.0.2:3000/mcp") is False
    assert await refusal("http://127.0.0.2:3000/mcp", headers={"A": "b"}) == McpPlainHttpRefusal.SECRET
    assert await refusal("http://app.localhost:3000/mcp", headers={"A": "b"}) == McpPlainHttpRefusal.SECRET


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.5:8080/mcp",
        "http://10.0.0.7/mcp",
        "http://172.16.4.2/mcp",
        "http://169.254.10.1/mcp",
        "http://[fd00::7]:3000/mcp",
        "http://[fe80::1]/mcp",
        "http://nas/mcp",
        "http://nas.local:8080/mcp",
        "http://printer.lan/mcp",
        "http://box.home.arpa/mcp",
    ],
)
async def test_the_rule_lets_the_local_network_through_with_the_switch_where_it_is_allowed(url: str) -> None:
    assert await check(url, lan=True, permitted=True) is True


async def test_the_rule_refuses_the_local_network_with_a_header_without_the_switch_or_where_it_is_not_allowed() -> None:
    url = "http://192.168.1.5:8080/mcp"
    assert await refusal(url, headers={"A": "b"}, lan=True, permitted=True) == McpPlainHttpRefusal.SECRET
    assert await refusal(url, permitted=True) == McpPlainHttpRefusal.NO_OPT_IN
    assert await refusal(url, lan=True, permitted=False) == McpPlainHttpRefusal.NOT_ALLOWED


@pytest.mark.parametrize(
    "url", ["http://8.8.8.8/mcp", "http://100.64.0.1/mcp", "http://[2001:db8::1]/mcp", "http://mcp.example.com/mcp"]
)
async def test_the_rule_refuses_outside_the_local_network_with_the_switch_too(url: str) -> None:
    assert await refusal(url, lan=True, permitted=True) == McpPlainHttpRefusal.NOT_LOCAL


def test_the_rule_gives_the_origin_only() -> None:
    assert mcp_origin(httpx2.URL("http://192.168.10.20:8080/mcp?token=x#y")) == "http://192.168.10.20:8080"
    assert mcp_origin(httpx2.URL("http://[fd00::7]:3000/mcp")) == "http://[fd00::7]:3000"
    assert mcp_origin(httpx2.URL("http://nas.local/mcp")) == "http://nas.local"


def test_the_entry_keeps_a_local_network_host_to_wait_for_the_switch_and_never_one_with_a_header_or_outside_it() -> None:
    check_server("nas", LAN)
    check_server("far", "https://mcp.example.com/mcp", {"A": "b"})
    with pytest.raises(McpConfigError) as with_header:
        check_server("nas", LAN, {"A": "b"})
    assert with_header.value.problem == McpConfigProblem.PLAIN_HTTP_WITH_HEADERS
    with pytest.raises(McpConfigError) as outside:
        check_server("far", "http://8.8.8.8/mcp")
    assert outside.value.problem == McpConfigProblem.PLAIN_HTTP_NOT_LOCAL


async def test_the_entry_is_imported_without_the_switch_plain_http_beyond_this_computer_is_left_out() -> None:
    outcome = await mcp_module(store=MemoryMcpServerStore()).import_config(
        json.dumps(
            {
                "mcpServers": {
                    "remote": {"type": "http", "url": "https://mcp.example.com/mcp"},
                    "nas": {"type": "http", "url": LAN},
                }
            }
        )
    )
    assert outcome.added == ["remote"]
    assert [(s.label, s.kind) for s in outcome.skipped] == [("nas", McpImportSkipKind.PLAIN_HTTP)]


async def test_the_agent_attaches_a_local_network_server_with_the_switch_and_stops_it_once_the_switch_is_off(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    rig = standalone(fake)
    await rig.store.save(server("nas", LAN, plain_http_in_lan=True))

    await ask(rig, "hello")
    status = rig.module.statuses[0]
    assert (status.label, status.state, status.plain_http_in_lan) == ("nas", McpServerState.RUNNING, True)

    await rig.module.set_plain_http_in_lan("nas", False)
    seen = len(fake.seen)
    await ask(rig, "again")
    assert rig.module.statuses[0].state == McpServerState.NOT_ALLOWED
    assert rig.module.statuses[0].plain_http == McpPlainHttpRefusal.NO_OPT_IN
    assert len(fake.seen) == seen  # refused before anything was sent


async def test_the_agent_refuses_the_server_where_this_computers_policy_forbids_plain_http_before_anything_is_sent(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    rig = standalone(fake, policy=MachinePolicy.from_json('{"plainHttp":"forbidden"}'))
    await rig.store.save(server("nas", LAN, plain_http_in_lan=True))

    await ask(rig, "hello")

    assert rig.module.statuses[0].state == McpServerState.NOT_ALLOWED
    assert rig.module.statuses[0].plain_http == McpPlainHttpRefusal.NOT_ALLOWED
    assert len(fake.seen) == 0


async def test_the_agent_refuses_a_server_without_the_switch_before_anything_is_sent(fakes: Callable[..., FakeMcpServer]) -> None:
    fake = fakes()
    rig = standalone(fake)
    await rig.store.save(server("nas", LAN))
    await ask(rig, "hello")
    assert rig.module.statuses[0].state == McpServerState.NOT_ALLOWED
    assert rig.module.statuses[0].plain_http == McpPlainHttpRefusal.NO_OPT_IN
    assert len(fake.seen) == 0


async def test_the_switch_needs_the_warnings_version_to_turn_on_and_audits_every_change_with_the_origin_only() -> None:
    store = MemoryMcpServerStore()
    module = mcp_module(store=store)
    await store.save(server("nas", "http://192.168.1.5:8931/mcp?x=1", enabled=False))

    with pytest.raises(McpConfigError, match="version of the warning"):
        await module.set_plain_http_in_lan("nas", True)
    assert await store.audit() == []
    await module.set_plain_http_in_lan("nas", True, WARNING)
    found = await store.get("nas")
    assert found is not None
    assert found.plain_http_in_lan is True
    await module.set_plain_http_in_lan("nas", False)
    await module.set_plain_http_in_lan("nas", False)  # no change: no line

    audit = await store.audit()
    assert len(audit) == 2
    assert (audit[0].event, audit[0].source, audit[0].state, audit[0].warning_version, audit[0].person) == (
        "local_mcp.plain_http",
        "http://192.168.1.5:8931",
        "on",
        WARNING,
        "standalone",
    )
    assert (audit[1].state, audit[1].warning_version) == ("off", None)
    assert "x=1" not in repr(audit)


async def test_the_switch_is_refused_for_a_server_sent_a_header_value() -> None:
    store = MemoryMcpServerStore()
    module = mcp_module(store=store)
    await store.save(server("api", "http://127.0.0.1:3000/mcp", headers={"Authorization": "Bearer t"}))
    with pytest.raises(McpConfigError, match="header over plain http"):
        await module.set_plain_http_in_lan("api", True, WARNING)
    assert await store.audit() == []


@pytest.mark.parametrize("listed", [True, False])
async def test_the_switch_goes_to_the_server_governed_only_where_the_profile_lists_the_feature(listed: bool) -> None:
    store = MemoryMcpServerStore()
    module = mcp_module(store=store)
    await store.save(server("nas", LAN, enabled=False))
    gateway = FakeGateway(
        agents=[FakeAgent(slug="docs", local_mcp_mode="allow")],
        model=lambda _request: FakeReply(text="Hello."),
        features=[PLAIN_HTTP_EVENT_FEATURE] if listed else [],
    )
    client = await signed_in(gateway, "docs")

    async def approve(_request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(approved=True)

    agent = (
        FadenstackAgent.create_builder()
        .use_client(client)
        .use_session_store(MemorySessionStore())
        .use_approval_store(MemoryApprovalStore())
        .use_approvals(approve)
        .use(module)
        .build()
    )
    try:
        await (await agent.start_session()).send("hello")

        await module.set_plain_http_in_lan("nas", True, WARNING)
        await (await agent.start_session()).send("again")

        sent = [e for e in gateway.reported if e.get("type") == "local_mcp.plain_http"]
        if listed:
            assert len(sent) == 1
            assert (sent[0]["source"], sent[0]["state"]) == ("http://192.168.1.5:8931", "on")
        else:
            assert sent == []
    finally:
        await agent.dispose()
