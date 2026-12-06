"""An agent's place in the grant tests, without the agent: a stand-in that has the members `AgentGrants`, `GrantLifecycle` and
`StepUpProofs` read (`profile`, `backend`, `clock`, `find`, `step_up_handler`, `step_ups`, `turned_off`), on a client signed in to
the fake gateway that holds grants. Not in TypeScript, whose tests build the whole agent (`fixture()` of `test/grantHelpers.ts`).
`FadenstackAgent` is a skeleton until a later round; the cases that use this stand-in move to the real agent then.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast

from fadenstack.agents.backend import ServerBackend, ServerTransportRules
from fadenstack.agents.grants import AgentGrants, GrantPlaceResolver
from fadenstack.agents.step_up import StepUpHandler, StepUpProofs
from fadenstack.client import AgentProfile
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_grants import FakeGrants, FakeGrantsOptions

from ..client.signed_in import signed_in

if TYPE_CHECKING:
    from fadenstack.agents.agent import FadenstackAgent

OFFERED: dict[str, object] = {
    "standing": None,
    "longest_grant_minutes": 120,
    "grant_classes": ["read", "write"],
    "bypass": {
        "allowed": True,
        "longest_minutes": 60,
        "evidence": "calls",
        "step_up": {"required": True, "max_age": 300, "start": "/api/agent-tokens/step-ups"},
    },
}
"""What a 0.7 server offers an agent that announced Bypass: up to an hour, the second sign-in, calls as evidence."""

WITHOUT_BYPASS: dict[str, object] = {"standing": None, "longest_grant_minutes": 120, "grant_classes": ["read", "write"]}
"""The same without Bypass: a server of 0.7.0 before the flow."""


class StubAgent:
    """What the grants read of `FadenstackAgent`."""

    def __init__(self, backend: ServerBackend, profile: AgentProfile, resolver: GrantPlaceResolver | None) -> None:
        self.backend = backend
        self.profile = profile
        self.is_started = True
        self.turned_off = False
        self.step_up_handler: StepUpHandler | None = None
        self.now = datetime(2026, 11, 12, 9, 0, 0, tzinfo=UTC)
        self.clock: Callable[[], datetime] = lambda: self.now
        self.grants = AgentGrants(cast("FadenstackAgent", self), resolver)
        self.step_ups = StepUpProofs(cast("FadenstackAgent", self))

    def find(self, name: str) -> None:
        return None


class Rig:
    """An agent's grants on a fake server that holds grants and offers Bypass; time is a fake clock that moves the device's and
    the server's together."""

    def __init__(self, gateway: FakeGateway, agent: StubAgent) -> None:
        self.gateway = gateway
        self.agent = agent
        assert gateway.grants is not None
        self.grants: FakeGrants = gateway.grants
        self.grants.server_now = agent.now

    @staticmethod
    async def start(approvals: dict[str, object] | None = None, resolver: GrantPlaceResolver | None = None) -> Rig:
        gateway = FakeGateway(
            agents=[FakeAgent(slug="docs", max_level="bypass")],
            grants=FakeGrantsOptions(approvals=approvals if approvals is not None else OFFERED),
            principal=True,
        )
        client = await signed_in(gateway, "docs")
        backend = ServerBackend(client)
        backend.apply_transport_rules(ServerTransportRules(logger=None, announces_bypass=True))
        profile = await backend.get_profile()
        return Rig(gateway, StubAgent(backend, profile, resolver))

    @property
    def now(self) -> datetime:
        return self.agent.now

    def advance(self, by: timedelta) -> None:
        self.agent.now += by
        self.grants.server_now = self.agent.now

    def requests(self, method: str, suffix: str) -> int:
        return len([r for r in self.gateway.requests if r.method == method and r.path.endswith(suffix)])

    @property
    def revokes(self) -> int:
        return len([r for r in self.gateway.requests if r.method == "DELETE"])
