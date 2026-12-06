"""Policy: governed follows the profile's `local_mcp.mode` as the .NET module reads it; standalone follows the person's settings
under the machine policy's `mcp`; a server that was imported is off until the person switches it on. TypeScript:
`packages/mcp/test/policy.test.ts`.

PARITY: `LocalMcpPolicy.decide` takes the server's label and address as two arguments (TypeScript: one `{label, url}` object).
The "profile that says nothing about local MCP" is a profile whose mode is empty and developer mode off (a Python profile always
has its `local_mcp` settings).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest

from fadenstack.agents.machine_policy import MachinePolicy
from fadenstack.client import AgentProfile
from fadenstack.client.models import LocalMcpSettings, PlainHttpMode
from fadenstack.mcp import (
    CORE_LOCAL_MCP_POLICY,
    LocalMcpDecision,
    McpPolicyError,
    McpServerState,
    MemoryMcpServerStore,
    mcp_module,
)

from .fake_server import FakeMcpServer
from .rig import ask, governed, server, standalone


def profile_of(mode: str, developer_mode: bool) -> AgentProfile:
    settings = LocalMcpSettings(mode=mode, developer_mode=developer_mode, plain_http=PlainHttpMode.DENY)
    return cast("AgentProfile", SimpleNamespace(local_mcp=settings))


def decide(mode: str | None, developer_mode: bool, policy: MachinePolicy = MachinePolicy.NONE) -> LocalMcpDecision:
    return CORE_LOCAL_MCP_POLICY.decide("notes", "https://notes.example.test/mcp", profile_of(mode or "", developer_mode), policy)


@pytest.mark.parametrize(
    ("mode", "developer", "allowed"),
    [
        ("allow", False, True),
        ("allow", True, True),
        ("disable", True, True),  # developer mode
        ("disable", False, False),
        ("", False, False),
        (None, False, False),
        ("mystery", False, False),  # unknown is off
        ("mystery", True, True),
    ],
)
def test_reads_the_mode_and_developer_mode_as_dotnet_does(mode: str | None, developer: bool, allowed: bool) -> None:
    assert decide(mode, developer).allowed is allowed


def test_says_why_in_the_words_the_person_is_shown() -> None:
    assert decide("mystery", False).reason == "The agent's local MCP mode 'mystery' needs a policy this app does not have."
    assert decide("disable", False).reason == "The agent does not allow local MCP servers."
    assert decide("allow", False).reason == "The agent allows local MCP servers."
    assert decide("disable", True).reason == "Developer mode."


def test_is_off_for_a_profile_that_says_nothing_about_local_mcp() -> None:
    assert (
        CORE_LOCAL_MCP_POLICY.decide("x", "https://x.example.test/mcp", profile_of("", False), MachinePolicy.NONE).allowed
        is False
    )


def test_lets_the_machine_policy_forbid_every_server_or_allow_the_listed_sources_only() -> None:
    assert decide("allow", True, MachinePolicy.from_json('{"mcp":"forbidden"}')).allowed is False
    assert decide("allow", False, MachinePolicy.from_json('{"mcp":["https://notes.example.test"]}')).allowed is True
    assert decide("allow", False, MachinePolicy.from_json('{"mcp":["https://notes.example.test/mcp"]}')).allowed is True
    # The label is the person's own word: listing it allows nothing (.NET McpSources).
    assert decide("allow", False, MachinePolicy.from_json('{"mcp":["notes"]}')).allowed is False
    other = CORE_LOCAL_MCP_POLICY.decide(
        "files",
        "https://files.example.test/mcp",
        profile_of("allow", False),
        MachinePolicy.from_json('{"mcp":["https://notes.example.test"]}'),
    )
    assert other == LocalMcpDecision(allowed=False, reason="The machine policy does not list this MCP source.")


async def _governed_state(fake: FakeMcpServer, local_mcp_mode: str | None) -> tuple[Any, Any, Any]:
    store = MemoryMcpServerStore()
    await store.save(server("notes", fake.urls["both"]))
    module = mcp_module(store=store, transport=fake)
    _, agent = await governed({"local_mcp_mode": local_mcp_mode} if local_mcp_mode else {}, module)
    await (await agent.start_session()).send("Hi")
    return module, agent, fake


async def test_governed_attaches_the_persons_servers_when_the_profile_says_allow(fakes: Callable[..., FakeMcpServer]) -> None:
    module, agent, fake = await _governed_state(fakes(), "allow")
    try:
        assert module.statuses[0].state == McpServerState.RUNNING
        assert any(t.name == "find_tool" for t in agent.tools)
        assert len(fake.rpcs) > 0
    finally:
        await agent.dispose()


@pytest.mark.parametrize("mode", ["disable", None])
async def test_governed_never_contacts_a_server_when_the_profile_does_not_allow_and_reports_why(
    fakes: Callable[..., FakeMcpServer], mode: str | None
) -> None:
    module, agent, fake = await _governed_state(fakes(), mode)
    try:
        status = module.statuses[0]
        assert status.state == McpServerState.NOT_ALLOWED
        assert status.detail == "The agent does not allow local MCP servers."
        assert fake.seen == []
        assert not any(t.source == "mcp" for t in agent.tools)
        with pytest.raises(McpPolicyError, match="is not allowed: The agent does not allow"):
            module.assert_allowed("notes")
    finally:
        await agent.dispose()


async def test_standalone_is_on_when_the_person_turned_local_mcp_on_and_off_when_they_did_not(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    on = standalone(fake, local_mcp=True)
    await on.store.save(server("notes", fake.urls["both"]))
    await ask(on, "Hi")
    assert on.module.statuses[0].state == McpServerState.RUNNING

    off = standalone(fakes(), local_mcp=False)
    await off.store.save(server("notes", fake.urls["both"]))
    seen = len(fake.seen)
    await ask(off, "Hi")
    assert off.module.statuses[0].state == McpServerState.NOT_ALLOWED
    assert len(fake.seen) == seen


async def test_standalone_is_off_whatever_the_person_set_when_the_machine_policy_forbids_local_mcp(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    rig = standalone(fake, policy=MachinePolicy.from_json('{"mcp":"forbidden"}'))
    await rig.store.save(server("notes", fake.urls["both"]))

    await ask(rig, "Hi")

    assert rig.module.statuses[0].state == McpServerState.NOT_ALLOWED
    assert fake.seen == []


async def test_standalone_attaches_only_the_sources_the_machine_policy_lists(fakes: Callable[..., FakeMcpServer]) -> None:
    fake = fakes()
    rig = standalone(
        fake, policy=MachinePolicy.from_json(json.dumps({"mcp": [fake.urls["both"]]}))
    )  # by its address, not its label
    await rig.store.save(server("notes", fake.urls["both"]))
    await rig.store.save(server("other", fake.urls["legacy"]))

    await ask(rig, "Hi")

    by_label = {s.label: s for s in rig.module.statuses}
    assert by_label["notes"].state == McpServerState.RUNNING
    assert by_label["other"].state == McpServerState.NOT_ALLOWED
    assert by_label["other"].detail == "The machine policy does not list this MCP source."
    assert all(s.path == "/mcp" for s in fake.seen)  # nothing reached the other one


async def test_standalone_leaves_a_server_off_that_the_person_has_not_switched_on_and_contacts_nothing(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    rig = standalone(fake)
    await rig.store.save(server("notes", fake.urls["both"], enabled=False, reviewed=False))

    await ask(rig, "Hi")

    assert rig.module.statuses[0].state == McpServerState.OFF
    assert fake.seen == []

    await rig.module.set_enabled("notes", True)
    first = (await rig.module.servers())[0]
    assert (first.enabled, first.reviewed) == (True, True)


async def test_standalone_accepts_a_replacement_policy(fakes: Callable[..., FakeMcpServer]) -> None:
    class OnlyYes:
        def decide(self, label: str, url: str, profile: AgentProfile, machine_policy: MachinePolicy) -> LocalMcpDecision:
            return LocalMcpDecision(allowed=label == "yes", reason="Only yes.")

    fake = fakes()
    rig = standalone(fake, mcp={"policy": OnlyYes()})
    await rig.store.save(server("yes", fake.urls["both"]))
    await rig.store.save(server("no", fake.urls["legacy"]))

    await ask(rig, "Hi")

    assert [(s.label, s.state) for s in rig.module.statuses] == [
        ("no", McpServerState.NOT_ALLOWED),
        ("yes", McpServerState.RUNNING),
    ]
