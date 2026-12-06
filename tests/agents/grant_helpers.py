"""What the grant tests share: an agent on a fake server that holds grants and offers Bypass, the card that answers for
the person, and the model's replies in order. TypeScript: `test/grantHelpers.ts` (`OFFERED`, `WITHOUT_BYPASS`, `Card`, `Script`,
`grantUsed`, `ruleMark`, `Fixture`, `fixture`, `decisions`, `grantPosts`).

`grant_support.py` keeps the stand-in agent of the cases written before the agent was ported; `OFFERED` and `WITHOUT_BYPASS` are
the same values and come from there. Added for the port: `Spy` (TypeScript's `vi.spyOn` on the server's client) and `watch_pages`
(`vi.spyOn(pages.read, "invoke")`), and `isolated_root`: the agent's own stores (sessions, approvals, the audit log) are
in the person's folders unless a test points them elsewhere, so every module that builds an agent imports this autouse
fixture.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.grants import GrantAnswer, GrantOffer
from fadenstack.agents.session import ChatSession
from fadenstack.agents.step_up import StepUpRequest, StepUpStage
from fadenstack.agents.transcript import EntryTypes
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent, FakeGrants, FakeGrantsOptions, FakeModelRequest, FakeReply
from fadenstack.testing.fake_gateway import FakeContractEntry, FakeToolCall

from .grant_support import OFFERED, WITHOUT_BYPASS
from .helpers import PAGE_CONTRACT, Setup, setup

__all__ = [
    "OFFERED",
    "WITHOUT_BYPASS",
    "Card",
    "Fixture",
    "Script",
    "Spy",
    "WatchedPages",
    "decisions",
    "fixture",
    "grant_posts",
    "grant_used",
    "isolated_root",
    "rule_mark",
    "watch_pages",
]


class Card:
    """An approval handler that is also the grant card and the step-up handler, as a UI's broker is (.NET: `BypassTests.Card`)."""

    def __init__(
        self,
        allow: bool = True,
        approve: bool = False,
        place: Callable[[GrantOffer], GrantAnswer] | None = None,
    ) -> None:
        """`allow`: the answer to an offer (the Bypass confirmation). `approve`: the answer to a question about one call."""
        self.allow = allow
        self.approve = approve
        self.place = place
        self.offers: list[GrantOffer] = []
        self.opened: list[StepUpRequest] = []
        """The links of second sign-ins it opened (never in a real browser), and what it was told."""
        self.stages: list[StepUpStage] = []
        self.asked: list[ApprovalRequest] = []
        self.can_open = True
        """Whether it can open the browser."""
        self.reason: str | None = None
        """The person's own words on the Bypass card, if any."""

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
            allowed=True,
            places=[],
            duration=offer.preselected,
            shown_text="Bypass for 30 minutes.",
            reason=self.reason if self.reason else None,
        )


class Script:
    """The model's replies in order, as the .NET tests script their gateway; when they are used up it says "Done."."""

    def __init__(self) -> None:
        self._queue: list[FakeReply] = []

    def model(self, request: FakeModelRequest) -> FakeReply:
        return self._queue.pop(0) if self._queue else FakeReply(text="Done.")

    def says(self, text: str) -> Script:
        self._queue.append(FakeReply(text=text))
        return self

    def calls(self, *calls: Mapping[str, Any]) -> Script:
        self._queue.append(FakeReply(tool_calls=[_call(c) for c in calls]))
        return self

    def reply(self, reply: FakeReply) -> Script:
        """One reply with raw gateway events, and the calls the model makes in it."""
        self._queue.append(reply)
        return self

    def covered(self, id: str, name: str, args: Mapping[str, Any], grant_id: str) -> Script:
        """The gateway says a grant covers the call, then the model calls the tool."""
        return self.reply(
            FakeReply(events=[grant_used(id, name, grant_id)], tool_calls=[{"id": id, "name": name, "arguments": dict(args)}])
        )


def _call(call: Mapping[str, Any]) -> FakeToolCall:
    made: FakeToolCall = {"name": str(call["name"]), "arguments": dict(call["arguments"])}
    if "id" in call:
        made["id"] = str(call["id"])
    return made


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


@dataclass(slots=True)
class Fixture(Setup):
    script: Script
    card: Card
    grants: FakeGrants


async def _instant(_interval: timedelta) -> None:
    return None


async def fixture(
    *,
    approvals: Mapping[str, object] | None = None,
    max_level: str | None = None,
    card: Card | None = None,
    contract: Sequence[FakeContractEntry] | None = None,
    configure: Callable[[AgentBuilder], AgentBuilder] | None = None,
    principal: bool | None = None,
) -> Fixture:
    """An agent on a fake server that holds grants and offers Bypass; the second sign-in polls without waiting."""
    script = Script()
    used = card if card is not None else Card()

    def build(builder: AgentBuilder) -> AgentBuilder:
        builder = builder.use_approvals(used)
        return configure(builder) if configure is not None else builder

    options: dict[str, Any] = {
        "model": script.model,
        "grants": FakeGrantsOptions(approvals=dict(approvals) if approvals is not None else dict(OFFERED)),
        "agents": [
            FakeAgent(
                slug="docs",
                contract=list(contract) if contract is not None else list(PAGE_CONTRACT),
                max_level=max_level if max_level is not None else "bypass",
            )
        ],
    }
    if principal is not None:
        options["principal"] = principal
    s = await setup(options, configure=build)
    s.agent.step_ups.delay = _instant
    assert s.gateway.grants is not None
    return Fixture(
        gateway=s.gateway,
        client=s.client,
        pages=s.pages,
        store=s.store,
        asked=s.asked,
        agent=s.agent,
        script=script,
        card=used,
        grants=s.gateway.grants,
    )


def decisions(session: ChatSession) -> list[dict[str, Any]]:
    return [dict(e.data) for e in session.transcript if e.type == EntryTypes.APPROVAL_DECISION]


def grant_posts(s: Setup) -> list[Any]:
    """The requests the fake got that made grants (the refused ones too)."""
    return [r for r in s.gateway.requests if r.method == "POST" and r.path.endswith("/grants")]


class Spy:
    """A function a test puts in the place of a method of the server's client: it records its calls and answers as set
    (TypeScript: `vi.spyOn(object, "method")` with `mockImplementation`, `mockResolvedValue`, `mockRejectedValue` and the
    `Once` forms)."""

    def __init__(self, answer: Callable[..., Any]) -> None:
        self.answer = answer
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.error: Exception | None = None
        """Every call raises this (`mockRejectedValue`)."""
        self.once: list[Any] = []
        """The answers of the next calls, one each, before `answer` again (`mockResolvedValueOnce`); an exception is raised."""

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((args, kwargs))
        if self.once:
            first = self.once.pop(0)
            if isinstance(first, Exception):
                raise first
            return first
        if self.error is not None:
            raise self.error
        result = self.answer(*args, **kwargs)
        return await result if inspect.isawaitable(result) else result

    @property
    def call_count(self) -> int:
        return len(self.calls)


class WatchedPages(dict[int, str]):
    """The page document with its reads and writes counted: the tools of `Pages` keep their bodies, so what ran is seen here
    (TypeScript: `vi.spyOn(pages.read, "invoke")`)."""

    def __init__(self, pages: Mapping[int, str]) -> None:
        super().__init__(pages)
        self.reads: list[int] = []
        self.writes: list[int] = []
        self.on_read: Callable[[int], None] | None = None
        """Called after each read: a test's own doing while the tool runs."""

    def get(self, key: int, default: Any = None, /) -> Any:
        self.reads.append(key)
        found = super().get(key, default)
        if self.on_read is not None:
            self.on_read(key)
        return found

    def __setitem__(self, key: int, value: str) -> None:
        self.writes.append(key)
        super().__setitem__(key, value)


def watch_pages(s: Setup) -> WatchedPages:
    """Puts a counting document in the place of the agent's pages."""
    watched = WatchedPages(s.pages.pages)
    s.pages.pages = watched
    return watched


@pytest.fixture(autouse=True)
def isolated_root(tmp_path: Path) -> Iterator[None]:
    """Points the SDK's data, settings and log folders below `tmp_path`, so a test never writes into the person's own."""
    with paths.use_root_for_tests(tmp_path):
        yield
