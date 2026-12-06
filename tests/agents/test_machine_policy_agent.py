"""The machine policy, enforced in the SDK. TypeScript: `test/machinePolicy.test.ts` (the section "enforced in the SDK"; the
section "reading" is in `test_machine_policy.py`). .NET: `MachinePolicyTests.cs`.

Adaptations: the endpoint's transport is the `OpenAiFake`'s; the standalone agents are built on an endpoint it plays. .NET's
`Plain_http_forbidden_also_forbids_a_key_to_this_computer` is
`test_the_policys_plain_http_forbidden_stops_even_a_key_to_this_computer` in `tests/client/test_endpoint_client.py`.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approval_store import MemoryApprovalStore
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.definition import AgentDefinition
from fadenstack.agents.local_backend import LocalProfileOptions
from fadenstack.agents.machine_policy import MachinePolicy, MachinePolicyError, PolicyAccess
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.client.endpoints.direct_chat_client import DirectChatClient
from fadenstack.client.endpoints.endpoint import ModelEndpoint
from fadenstack.client.endpoints.endpoint_errors import EndpointPlainHttpRefusedError
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent, FakeUser
from fadenstack.testing.open_ai_fake import OpenAiFake

from .helpers import setup

DEFINITION = '{"slug":"docs-assistant","version":{"instructions":"Hi."}}'


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def standalone(
    policy: MachinePolicy,
    base_url: str = "http://localhost:11434/v1",
    lan: bool = False,
    options: LocalProfileOptions | None = None,
    fake: OpenAiFake | None = None,
) -> AgentBuilder:
    given = fake or OpenAiFake()
    endpoint = ModelEndpoint(base_url=base_url, model="m", transport=given.transport, allow_plain_http_in_lan=lan)
    return (
        FadenstackAgent.create_builder()
        .use_endpoint(endpoint)
        .use_local_profile(AgentDefinition.from_json(DEFINITION), None, options)
        .use_session_store(MemorySessionStore())
        .use_approval_store(MemoryApprovalStore())
        .use_machine_policy(policy)
    )


def key_of(build: AgentBuilder) -> str | None:
    try:
        build.build()
    except MachinePolicyError as error:
        return error.key
    return None


class TestEnforcedInTheSdk:
    def test_a_forbidden_standalone_is_refused_at_build(self) -> None:
        builder = standalone(MachinePolicy.from_json('{"server":"https://ai.example.test"}'))

        with pytest.raises(MachinePolicyError) as refused:
            builder.build()

        assert refused.value.key == "standalone"

    def test_an_unreadable_policy_refuses_a_standalone_agent_at_build(self) -> None:
        assert key_of(standalone(MachinePolicy.UNREADABLE)) == "standalone"

    def test_an_endpoint_the_policy_does_not_list_is_refused_and_a_hosts_client_too(self) -> None:
        policy = MachinePolicy.from_json('{"endpoints":["https://llm.example.test"]}')

        assert key_of(standalone(policy)) == "endpoints"
        host = (
            FadenstackAgent.create_builder()
            .use_chat_streamer(DirectChatClient(ModelEndpoint(base_url="https://llm.example.test/v1", model="m")))
            .use_local_profile(AgentDefinition.from_json(DEFINITION))
            .use_machine_policy(policy)
        )
        assert key_of(host) == "endpoints"
        assert standalone(policy, "https://llm.example.test/v1").build()

    async def test_plain_http_in_the_lan_forbidden_takes_the_opt_in_away(self) -> None:
        fake = OpenAiFake()
        agent = standalone(
            MachinePolicy.from_json('{"plainHttp":"forbidden"}'), "http://192.168.1.20:8000/v1", True, None, fake
        ).build()
        session = await agent.start_session()

        with pytest.raises(EndpointPlainHttpRefusedError) as refused:
            await session.send("Hi")

        assert refused.value.reason == "forbiddenByPolicy"
        assert fake.requests == []
        # Without the policy the same opt-in is honoured.
        allowed_fake = OpenAiFake()
        allowed = standalone(MachinePolicy.NONE, "http://192.168.1.20:8000/v1", True, None, allowed_fake).build()
        assert (await (await allowed.start_session()).send("Hi")).text == "Hello."
        # This computer stays.
        loopback = standalone(MachinePolicy.from_json('{"plainHttp":"forbidden"}')).build()
        assert (await (await loopback.start_session()).send("Hi")).text == "Hello."

    async def test_mcp_and_skills_the_policy_forbids_are_off_whatever_the_person_set(self) -> None:
        on = LocalProfileOptions(local_mcp=True, local_skills=True)
        agent = standalone(MachinePolicy.from_json('{"mcp":"forbidden","skills":[]}'), options=on).build()
        open_ = standalone(MachinePolicy.from_json('{"mcp":["notes-db"]}'), options=LocalProfileOptions(local_mcp=True)).build()
        free = standalone(MachinePolicy.NONE, options=LocalProfileOptions(local_mcp=True)).build()

        await agent.start()
        await open_.start()
        await free.start()

        assert agent.profile.local_mcp.mode == "disable"
        assert agent.profile.local_skills is not None
        assert agent.profile.local_skills.mode == "disable"
        assert open_.profile.local_mcp.mode == "allow"
        assert open_.machine_policy.mcp.access == PolicyAccess.LISTED  # the module enforces the list
        assert free.profile.local_mcp.mode == "allow"
        assert free.profile.local_skills is not None
        assert free.profile.local_skills.mode == "allow"

    async def test_built_in_skills_the_policy_forbids_are_off_and_the_policy_never_turns_them_on(self) -> None:
        forbidden = standalone(MachinePolicy.from_json('{"builtinSkills":"forbidden"}')).build()
        free = standalone(MachinePolicy.NONE).build()
        server = await setup(
            {"agents": [FakeAgent(slug="docs", builtin_skills={"mode": "disable"})]},
            configure=lambda b: b.use_machine_policy(MachinePolicy.from_json('{"builtinSkills":"allowed"}')),
        )
        governed_off = await setup(
            {"agents": [FakeAgent(slug="docs")]},
            configure=lambda b: b.use_machine_policy(MachinePolicy.from_json('{"builtinSkills":"forbidden"}')),
        )

        await forbidden.start()
        await free.start()
        await server.agent.start()
        await governed_off.agent.start()

        assert forbidden.profile.builtin_skills is not None
        assert forbidden.profile.builtin_skills.mode == "disable"
        assert (
            free.profile.builtin_skills.mode if free.profile.builtin_skills is not None else "allow"
        ) == "allow"  # absent: allow
        assert server.agent.profile.builtin_skills is not None
        assert server.agent.profile.builtin_skills.mode == "disable"  # the server's disable stays
        assert governed_off.agent.profile.builtin_skills is not None
        assert governed_off.agent.profile.builtin_skills.mode == "disable"

    async def test_the_policy_never_turns_on_what_the_person_left_off(self) -> None:
        agent = standalone(MachinePolicy.from_json('{"mcp":"allowed"}')).build()
        await agent.start()
        assert agent.profile.local_mcp.mode == "disable"

    async def test_with_a_server_the_policy_narrows_what_the_server_allows_on_read_and_on_refresh_and_never_widens(self) -> None:
        mine = await setup(
            {
                "agents": [FakeAgent(slug="docs", local_mcp_mode="allow")],
                "users": [FakeUser(email="user@example.com", password="secret", developer_mode=True)],
            },
            configure=lambda b: b.use_machine_policy(MachinePolicy.from_json('{"server":"https://faden.test"}')),
        )
        free = await setup(
            {"agents": [FakeAgent(slug="docs", local_mcp_mode="allow")]},
            configure=lambda b: b.use_machine_policy(MachinePolicy.from_json("{}")),
        )
        off = await setup(
            {"agents": [FakeAgent(slug="docs")]},
            configure=lambda b: b.use_machine_policy(MachinePolicy.from_json('{"mcp":"allowed"}')),
        )

        await mine.agent.start()
        await free.agent.start()
        await off.agent.start()

        local = mine.agent.profile.local_mcp
        assert (local.mode, local.developer_mode, local.plain_http.value) == ("disable", False, "deny")
        assert free.agent.profile.local_mcp.mode == "allow"
        assert off.agent.profile.local_mcp.mode == "disable"  # the policy never turns on what the server left off
        await mine.agent.refresh_policy()
        assert mine.agent.profile.local_mcp.mode == "disable"

    def test_without_a_policy_nothing_changes(self) -> None:
        agent = (
            FadenstackAgent.create_builder()
            .use_endpoint(ModelEndpoint(base_url="http://localhost:11434/v1", model="m", transport=OpenAiFake().transport))
            .use_local_profile(AgentDefinition.from_json(DEFINITION))
            .build()
        )

        assert agent.machine_policy is MachinePolicy.NONE

    def test_the_builder_takes_only_a_machine_policy(self) -> None:
        with pytest.raises(TypeError):
            FadenstackAgent.create_builder().use_machine_policy({})  # type: ignore[arg-type]
