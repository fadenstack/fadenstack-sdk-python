"""The whole agent on the fake gateway, for `test_agent_unit.py`: settings built directly (not through the builder), a signed-in
client, a scripted model, and a logger that keeps its lines. TypeScript: `setup()` of `test/helpers.ts`. The stand-ins of
`session_support.py` and `grant_support.py` stay for the cases that were written on them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approvals import DENY_ALL_APPROVALS, PermissionMode
from fadenstack.agents.backend import ServerBackend, ServerTransportRules
from fadenstack.agents.builder import AgentSettings, AppDescription
from fadenstack.agents.grants import GrantPlace
from fadenstack.agents.stages import ToolSource
from fadenstack.agents.tools import AgentTool
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_grants import FakeGrantsOptions

from ..client.signed_in import signed_in
from .grant_support import OFFERED
from .my_data_support import PROTECTOR, ListLogger
from .session_support import FakeChat, answer


async def _same_place(place: GrantPlace) -> GrantPlace | None:
    """The place as it is: the app's resolver would turn a name into the one the person means."""
    return place


@dataclass(slots=True)
class AgentRig:
    """An agent, the fake gateway behind it, and what the test reads."""

    gateway: FakeGateway
    agent: FadenstackAgent
    chat: FakeChat
    logger: ListLogger = field(default_factory=ListLogger)


async def make_agent(
    *,
    slug: str = "docs",
    agent: FakeAgent | None = None,
    gateway: FakeGateway | None = None,
    tools: Sequence[AgentTool] = (),
    sources: Sequence[ToolSource] = (),
    protector: bool = True,
    logger: ListLogger | None = None,
    grants: bool = False,
    **settings: Any,
) -> AgentRig:
    """An agent that talks to a fake gateway with one agent `slug`, signed in as the fake's user. `settings` are fields of
    `AgentSettings` that replace the defaults. `protector` False leaves the platform's own protector (which may not encrypt)."""
    fake = gateway or FakeGateway(
        agents=[agent or FakeAgent(slug=slug, max_level="bypass")],
        grants=FakeGrantsOptions(approvals=OFFERED) if grants else False,
        principal=True,
    )
    client = await signed_in(fake, slug)
    backend = ServerBackend(client)
    log = logger or ListLogger()
    backend.apply_transport_rules(ServerTransportRules(logger=log, announces_bypass=grants))
    chat = FakeChat(answer("Hello."))
    base: dict[str, Any] = {
        "backend": backend,
        "agent": slug,
        "chat": chat,
        "tools": list(tools),
        "sources": list(sources),
        "tool_stages": [],
        "tool_services": {},
        "modules": [],
        "approvals": DENY_ALL_APPROVALS,
        "permission_mode": PermissionMode.ASK,
        "require_host_tool_policy_checks": False,
        "max_rounds": 5,
        "history_tokens": 100_000,
        "report": False,
        "reasoning": None,
        "app": AppDescription(name="Test app", version="1.0"),
        "plugins": [],
        "logger": log,
        "secret_protector": PROTECTOR if protector else None,
    }
    if grants:
        base["grant_place_resolver"] = _same_place
    base.update(settings)
    built = FadenstackAgent.create(AgentSettings(**base))
    built.approval_answer_timeout = timedelta(seconds=1)
    return AgentRig(gateway=fake, agent=built, chat=chat, logger=log)
