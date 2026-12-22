"""What the agent-level tests of this round share: two people on one fake gateway, an agent signed in as one of them built through
the builder, and the efforts a gateway's model calls carried. TypeScript: the `agentFor` and `gatewayWith` that
`reasoning.test.ts`, `chatRetention.test.ts` and others write inline.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.definition import AgentDefinition
from fadenstack.agents.machine_policy import MachinePolicy
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.client.auth.tokens import login_with_password
from fadenstack.client.client import FadenstackClient
from fadenstack.client.endpoints.endpoint import EndpointDialect, ModelEndpoint
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent, FakeGateway, FakeUser
from fadenstack.testing.fake_gateway import FakeModelRequest, FakeReply
from fadenstack.testing.open_ai_fake import OpenAiFake

from .my_data_support import PROTECTOR

USERS = [FakeUser(email="anna@example.com", password="secret"), FakeUser(email="ben@example.com", password="secret")]

FAKE_SERVER = "https://faden.test"
"""The address the fake gateway answers for by default."""


def kept_id(user: str = "user-1", server: str = FAKE_SERVER) -> str:
    """The id the SDK keeps for a person of the fake gateway (`paths.server_user_id`): their folder's id."""
    return paths.server_user_id(server, user)


async def signed_in_as(gateway: FakeGateway, email: str = "anna@example.com", agent: str = "docs") -> FadenstackClient:
    client, tokens = FadenstackClient.for_agent(server_url=gateway.server_url, agent=agent, transport=gateway.transport)
    token = await login_with_password(api_url=gateway.server_url, email=email, password="secret", transport=gateway.transport)
    await tokens.sign_in(token, "Test device")
    return client


DEFINITION: dict[str, Any] = {
    "slug": "docs-assistant",
    "name": "Docs assistant",
    "version": {"instructions": "You are the docs assistant.", "host_tool_contract": [], "ui": {}},
}
SLUG = "docs-assistant"


def standalone_agent(
    policy: MachinePolicy | None = None,
    configure: Callable[[AgentBuilder], AgentBuilder] | None = None,
    fake: OpenAiFake | None = None,
) -> FadenstackAgent:
    """An agent on the person's own endpoint (Ollama on this computer, played by `OpenAiFake`), with the test protector."""
    given = fake or OpenAiFake()
    builder = (
        FadenstackAgent.create_builder()
        .use_endpoint(
            ModelEndpoint(
                base_url="http://localhost:11434/v1", model="qwen3:14b", dialect=EndpointDialect.OLLAMA, transport=given.transport
            )
        )
        .use_local_profile(AgentDefinition.from_json(DEFINITION))
        .use_secret_protector(PROTECTOR)
    )
    if policy is not None:
        builder.use_machine_policy(policy)
    return (configure(builder) if configure is not None else builder).build()


def approve(_request: ApprovalRequest) -> ApprovalDecision:
    """The approvals `setup` answers with by default: yes."""
    return ApprovalDecision(approved=True)


def file_exists(path: str | os.PathLike[str]) -> bool:
    """Whether a file is there (a plain function: an async test may not call `os.path` itself)."""
    return os.path.isfile(path)


def _as_is(builder: AgentBuilder) -> AgentBuilder:
    return builder


async def agent_for(
    gateway: FakeGateway,
    email: str = "anna@example.com",
    configure: Callable[[AgentBuilder], AgentBuilder] = _as_is,
    agent: str = "docs",
    memory_sessions: bool = True,
) -> FadenstackAgent:
    """An agent of the gateway for one of its people, with a memory session store (the defaults if `memory_sessions` is off)."""
    client = await signed_in_as(gateway, email, agent)
    builder = FadenstackAgent.create_builder().use_client(client)
    return configure(builder.use_session_store(MemorySessionStore()) if memory_sessions else builder).build()


def _hello(_request: FakeModelRequest) -> FakeReply:
    return FakeReply(text="Hello.")


def gateway_with(agent: Mapping[str, Any] | None = None, **options: Any) -> FakeGateway:
    """A gateway with anna and ben, a principal, one agent `docs` (with `agent`'s fields) and a model that says `Hello.`."""
    given: dict[str, Any] = {
        "users": USERS,
        "principal": True,
        "agents": [FakeAgent(slug="docs", **(agent or {}))],
        "model": _hello,
        **options,
    }
    return FakeGateway(**given)


def efforts(gateway: FakeGateway) -> list[object]:
    """The `reasoning_effort` each model call carried (None where it carried none)."""
    return [call.body.get("reasoning_effort") for call in gateway.model_calls]
