"""What the approval, hook and audit tests share. TypeScript: `test/grantHelpers.ts` (`Card`, `Script`, `fixture`, `grantUsed`,
`ruleMark`, `decisions`) and the small helpers at the top of `approvals.test.ts` (`once`, `decisions`) and `hookAsk.test.ts`.
Private to this group of tests: the grant tests keep their own.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.grants import GrantAnswer, GrantOffer
from fadenstack.agents.session import ChatSession
from fadenstack.agents.step_up import StepUpRequest, StepUpStage
from fadenstack.agents.transcript import EntryTypes
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent, FakeModel, FakeModelRequest, FakeReply, last_tool_results
from fadenstack.testing.fake_gateway import FakeContractEntry, FakeToolCall
from fadenstack.testing.fake_grants import FakeGrants, FakeGrantsOptions

from .helpers import PAGE_CONTRACT, Setup, setup

__all__ = [
    "OFFERED",
    "Card",
    "Fixture",
    "Script",
    "always_reply",
    "calls_once",
    "decisions",
    "fixture",
    "grant_used",
    "isolated_storage",
    "once",
    "rule_mark",
    "show",
]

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


def show(value: object, **expected: object) -> None:
    """TypeScript: `expect(value).toMatchObject({...})` for one object: every named attribute (or key) has the value."""
    for name, want in expected.items():
        got = value[name] if isinstance(value, Mapping) else getattr(value, name)  # pyright: ignore[reportUnknownVariableType]
        assert got == want, f"{name}: {got!r} != {want!r}"  # pyright: ignore[reportUnknownVariableType]


def once(call: Mapping[str, Any], **extra: Any) -> FakeModel:
    """A model that makes `call` once, then answers with what the tool said."""

    def model(request: FakeModelRequest) -> FakeReply:
        results = last_tool_results(request)
        if results:
            return FakeReply(text=f"Done: {' | '.join(results.values())}")
        return FakeReply(text="On it.", tool_calls=[cast("FakeToolCall", dict(call))], **extra)

    return model


def decisions(session: ChatSession) -> list[Mapping[str, object]]:
    """The data of the session's approval decisions."""
    return [e.data for e in session.transcript if e.type == EntryTypes.APPROVAL_DECISION]


def grant_used(call_id: str, tool_call_name: str, grant_id: str) -> dict[str, Any]:
    return {
        "type": "CUSTOM",
        "name": "faden.grant_used",
        "value": {"toolCallId": call_id, "toolCallName": tool_call_name, "grantId": grant_id},
    }


def rule_mark(call_id: str, tool_call_name: str, message: str = "Needs approval.") -> dict[str, Any]:
    """The gateway marks a call of the agent's own tool as an admin's "Ask first" rule."""
    return {
        "type": "CUSTOM",
        "name": "faden.approval_required",
        "value": {"toolCallId": call_id, "toolCallName": tool_call_name, "message": message, "rule": True},
    }


class Card:
    """An approval handler that is also the grant card and the step-up handler, as a UI's broker is."""

    def __init__(
        self,
        allow: bool = True,
        approve: bool = False,
        place: Callable[[GrantOffer], GrantAnswer] | None = None,
    ) -> None:
        self.allow = allow
        self.approve = approve
        self.place = place
        self.offers: list[GrantOffer] = []
        self.opened: list[StepUpRequest] = []
        """The links of second sign-ins it opened (never in a real browser)."""
        self.stages: list[StepUpStage] = []
        self.asked: list[ApprovalRequest] = []
        self.can_open = True
        self.reason: str | None = None

    async def open(self, request: StepUpRequest) -> bool:
        self.opened.append(request)
        return self.can_open

    def report(self, request: StepUpRequest, stage: StepUpStage) -> None:
        self.stages.append(stage)

    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        self.asked.append(request)
        return ApprovalDecision.approve() if self.approve else ApprovalDecision.deny()

    async def request_grant(self, offer: GrantOffer) -> GrantAnswer:
        self.offers.append(offer)
        if self.place is not None:
            return self.place(offer)
        if not self.allow:
            return GrantAnswer.NOT_NOW
        return GrantAnswer(
            allowed=True, places=[], duration=offer.preselected, shown_text="Bypass for 30 minutes.", reason=self.reason
        )


@dataclass(slots=True)
class Script:
    """The model's replies in order; when they are used up it says "Done."."""

    queue: list[FakeReply] = field(default_factory=list[FakeReply])

    def model(self, _request: FakeModelRequest) -> FakeReply:
        return self.queue.pop(0) if self.queue else FakeReply(text="Done.")

    def says(self, text: str) -> Script:
        self.queue.append(FakeReply(text=text))
        return self

    def calls(self, *calls: Mapping[str, Any]) -> Script:
        self.queue.append(FakeReply(tool_calls=[cast("FakeToolCall", dict(c)) for c in calls]))
        return self

    def reply(self, reply: FakeReply) -> Script:
        """One reply with raw gateway events, and the calls the model makes in it."""
        self.queue.append(reply)
        return self

    def covered(self, id: str, name: str, args: dict[str, Any], grant_id: str) -> Script:
        """The gateway says a grant covers the call, then the model calls the tool."""
        return self.reply(
            FakeReply(events=[grant_used(id, name, grant_id)], tool_calls=[{"id": id, "name": name, "arguments": args}])
        )


@dataclass(slots=True)
class Fixture:
    s: Setup
    script: Script
    card: Card
    grants: FakeGrants

    @property
    def agent(self):
        return self.s.agent

    @property
    def gateway(self):
        return self.s.gateway

    @property
    def pages(self):
        return self.s.pages


def _as_is(builder: AgentBuilder) -> AgentBuilder:
    return builder


async def fixture(
    *,
    approvals: dict[str, object] | None = None,
    max_level: str = "bypass",
    card: Card | None = None,
    grants: FakeGrantsOptions | None = None,
    contract: Sequence[FakeContractEntry] | None = None,
    configure: Callable[[AgentBuilder], AgentBuilder] | None = None,
) -> Fixture:
    """An agent on a fake server that holds grants and offers Bypass; the second sign-in polls without waiting."""
    script = Script()
    the_card = card if card is not None else Card()
    own: Callable[[AgentBuilder], AgentBuilder] = configure if configure is not None else _as_is
    s = await setup(
        {
            "model": script.model,
            "grants": FakeGrantsOptions(approvals=approvals if approvals is not None else OFFERED) if grants is None else grants,
            "agents": [
                FakeAgent(
                    slug="docs",
                    contract=list(contract) if contract is not None else list(PAGE_CONTRACT),
                    max_level=max_level,
                )
            ],
        },
        _approve_nothing,
        lambda b: own(b.use_approvals(the_card)),
    )

    async def no_wait(_interval: timedelta) -> None:
        return None

    s.agent.step_ups.delay = no_wait
    assert s.gateway.grants is not None
    return Fixture(s=s, script=script, card=the_card, grants=s.gateway.grants)


def _approve_nothing(_request: ApprovalRequest) -> ApprovalDecision | Awaitable[ApprovalDecision]:
    return ApprovalDecision.approve()


def calls_once(tool: str, args: dict[str, Any]) -> FakeModel:
    """A model that calls `tool` once (id `call-1`), then says "Done." (TypeScript: `callsOnce` of `hooks.test.ts`)."""

    def model(request: FakeModelRequest) -> FakeReply:
        if last_tool_results(request):
            return FakeReply(text="Done.")
        return FakeReply(text="", tool_calls=[{"id": "call-1", "name": tool, "arguments": args}])

    return model


@pytest.fixture(autouse=True)
def isolated_storage(tmp_path: Path) -> Iterator[None]:
    """An agent without stores of its own keeps its approvals and its record of tool calls in the person's folder: the tests of
    this group never write into the OS user's own (`paths.use_root_for_tests`). Not in TypeScript, whose agents keep them in
    IndexedDB databases that live as long as the test."""
    with paths.use_root_for_tests(tmp_path):
        yield


def always_reply(**fields: Any) -> FakeModel:
    """A model that answers every call with the same reply."""
    reply = FakeReply(**fields)
    return lambda _request: reply
