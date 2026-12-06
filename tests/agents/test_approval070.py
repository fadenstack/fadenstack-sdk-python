"""0.7 approval restrictions. TypeScript: `test/approval070.test.ts`."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from fadenstack.agents.approval_store import MemoryApprovalStore, StoredApproval
from fadenstack.agents.approvals import ApprovalDecision
from fadenstack.agents.transcript import EntryTypes
from fadenstack.client import AgentProfile, ToolClass, ToolMode
from fadenstack.client.models import ApprovalSettings
from fadenstack.testing import FakeAgent, FakeModelRequest, FakeReply, last_tool_results

from .approval_support import always_reply, show
from .approval_support import isolated_storage as isolated_storage  # noqa: PLC0414 -- an autouse fixture
from .helpers import setup


def once(request: FakeModelRequest) -> FakeReply:
    if last_tool_results(request):
        return FakeReply(text="Finished")
    return FakeReply(tool_calls=[{"name": "write_page", "arguments": {"page": 8, "text": "New content"}}])


def stored() -> StoredApproval:
    return StoredApproval(tool="write_page", tool_class=ToolClass.WRITE, approved_at=datetime.now(UTC))


async def test_does_not_reuse_or_create_a_standing_approval_the_agent_disallows(monkeypatch: pytest.MonkeyPatch) -> None:
    store = MemoryApprovalStore()
    await store.add("docs", stored())
    s = await setup({"model": once}, lambda _r: ApprovalDecision.approve_always(), lambda b: b.use_approval_store(store))
    resource = s.client.agent
    assert resource is not None
    get = resource.get_profile

    async def narrowed() -> AgentProfile:
        return replace(await get(), approvals=ApprovalSettings(standing=[], longest_grant_minutes=0, grant_classes=[]))

    monkeypatch.setattr(resource, "get_profile", narrowed)
    try:
        session = await s.agent.start_session()
        await session.send("write")
        await session.send("write again")
        assert len(s.asked) == 2
        show(s.asked[0], can_allow_always=False, can_allow_for_session=False)
        assert [e.data["scope"] for e in session.transcript if e.type == EntryTypes.APPROVAL_DECISION] == ["once", "once"]
    finally:
        await s.agent.dispose()


async def test_contract_always_asks_in_auto_even_without_a_server_event_despite_a_stored_approval() -> None:
    store = MemoryApprovalStore()
    await store.add("docs", stored())
    s = await setup(
        {
            "model": once,
            "agents": [FakeAgent(slug="docs", contract=[{"name": "write_page", "risk": "write", "approval": "always"}])],
        },
        lambda _r: ApprovalDecision.approve_for_session(),
        lambda b: b.use_approval_store(store),
    )
    try:
        session = await s.agent.start_session(ToolMode.AUTO)
        await session.send("write")
        await session.send("write again")
        assert len(s.asked) == 2
        show(s.asked[0], required_by_rule=True, can_allow_always=False, can_allow_for_session=False)
    finally:
        await s.agent.dispose()


@pytest.mark.parametrize("approved", [True, False])
async def test_answers_gateway_destructive_approvals_explicitly_once_approved(approved: bool) -> None:
    s = await setup(
        {
            "model": always_reply(
                gateway_tool={
                    "name": "mcp_wiki.delete",
                    "approval": {"message": "Delete", "rule": False, "tool_class": "destructive"},
                },
                text="Finished",
            )
        },
        lambda _r: ApprovalDecision.approve_always() if approved else ApprovalDecision.deny(),
    )
    try:
        session = await s.agent.start_session()
        await session.send("delete")
        answers = [r for r in s.gateway.requests if "/approvals/" in r.path]
        assert len(answers) == 1
        assert answers[0].body == {"approved": approved, "scope": "once"}
    finally:
        await s.agent.dispose()
