"""Explicit governed host commands through a whole agent. TypeScript: `test/commands.test.ts`. The command text itself
(`command_json`, the schema hash) is tested in `test_commands_unit.py`.

Adaptations: `vi.spyOn(resource, ...)` is `monkeypatch.setattr` of an `AsyncMock` on the agent resource; stopping during the
approval is cancelling the task that runs the command (TypeScript: `AbortController.abort(reason)`, whose reason the promise
rejects with), so the command raises `asyncio.CancelledError`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from fadenstack.agents.approvals import ApprovalDecision
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.session import ChatSession
from fadenstack.agents.stages import StageOrder, ToolInvocation, ToolInvoker
from fadenstack.client import AgentPrincipal, AgentProfile, HostToolDecision, ToolClass, ToolMode
from fadenstack.client.resources.agent import HostToolDecisionKind

from .approval_support import isolated_storage as isolated_storage  # noqa: PLC0414 -- an autouse fixture
from .approval_support import show
from .helpers import Setup, setup

PRINCIPAL = AgentPrincipal(tenant_id="tenant-test", user_id="user-test", agent_id="agent-test", device_id="device-test")
DECISION = HostToolDecision(
    decision=HostToolDecisionKind.ASK,
    tool_class=ToolClass.DESTRUCTIVE,
    effective_tool_mode=ToolMode.AUTO,
    required_by_rule=False,
    message="Individual approval",
    profile_stamp="a" * 64,
    arguments_stamp="b" * 64,
    decision_stamp="c" * 64,
    principal=PRINCIPAL,
)


@dataclass(slots=True)
class Fixture:
    s: Setup
    session: ChatSession
    check: AsyncMock

    @property
    def pages(self) -> Any:
        return self.s.pages

    @property
    def asked(self) -> Any:
        return self.s.asked


async def fixture(
    monkeypatch: pytest.MonkeyPatch, answer: bool = True, configure: Callable[[AgentBuilder], AgentBuilder] | None = None
) -> Fixture:
    s = await setup({}, lambda _r: ApprovalDecision(approved=answer), configure if configure is not None else (lambda b: b))
    resource = s.client.agent
    assert resource is not None
    get_profile = resource.get_profile

    async def with_principal() -> AgentProfile:
        return replace(await get_profile(), principal=PRINCIPAL)

    monkeypatch.setattr(resource, "get_profile", with_principal)
    check = AsyncMock(return_value=DECISION)
    monkeypatch.setattr(resource, "check_host_tool", check)
    session = await s.agent.start_session(ToolMode.AUTO)
    return Fixture(s=s, session=session, check=check)


def no_model_request(s: Fixture) -> bool:
    return not any("/chat/completions" in r.path for r in s.s.gateway.requests)


async def test_rejects_multiline_command_labels_before_policy_or_native_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    s = await fixture(monkeypatch)
    with pytest.raises(ValueError, match="single line"):
        await s.session.invoke_tool("delete_page", {"page": 7}, label="Undo\nforged command")
    s.check.assert_not_called()
    assert s.pages.deleted == []


async def test_checks_twice_asks_individually_and_runs_without_a_model_request(monkeypatch: pytest.MonkeyPatch) -> None:
    s = await fixture(monkeypatch)
    result = await s.session.invoke_tool("delete_page", {"page": 7}, origin="user_history")
    assert result.outcome == "ok"
    assert s.pages.deleted == [7]
    assert len(s.asked) == 1
    show(s.asked[0], can_allow_always=False, can_allow_for_session=False, arguments={"page": 7})
    assert [c.args[0].phase for c in s.check.call_args_list] == ["prepare", "dispatch"]
    show(s.check.call_args_list[0].args[0], origin="user_history", arguments={"page": 7})
    assert no_model_request(s)
    assert s.session.history == []


@pytest.mark.parametrize("mode", [ToolMode.OFF, ToolMode.READ_ONLY])
async def test_refuses_a_consequential_command_in(mode: ToolMode, monkeypatch: pytest.MonkeyPatch) -> None:
    s = await fixture(monkeypatch)
    s.session.tool_mode = mode
    assert (await s.session.invoke_tool("delete_page", {"page": 7})).outcome == "denied"
    assert s.pages.deleted == []
    s.check.assert_not_called()


async def test_a_central_deny_and_user_deny_both_produce_no_native_effect(monkeypatch: pytest.MonkeyPatch) -> None:
    central = await fixture(monkeypatch)
    central.check.return_value = replace(DECISION, decision=HostToolDecisionKind.DENY)
    assert (await central.session.invoke_tool("delete_page", {"page": 7})).outcome == "denied"
    assert central.pages.deleted == []
    assert len(central.asked) == 0
    user = await fixture(monkeypatch, False)
    assert (await user.session.invoke_tool("delete_page", {"page": 7})).outcome == "denied"
    assert user.pages.deleted == []
    user.check.assert_called_once()


@pytest.mark.parametrize("kind", ["principal", "profile", "arguments", "decision"])
async def test_rejects_drift_while_awaiting_approval(kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    s = await fixture(monkeypatch)
    if kind == "principal":
        changed = replace(DECISION, principal=replace(PRINCIPAL, user_id="another-user"))
    elif kind == "profile":
        changed = replace(DECISION, profile_stamp="d" * 64)
    elif kind == "arguments":
        changed = replace(DECISION, arguments_stamp="d" * 64)
    else:
        changed = replace(DECISION, decision_stamp="d" * 64)
    s.check.side_effect = [DECISION, changed]
    assert (await s.session.invoke_tool("delete_page", {"page": 7})).outcome == "error"
    assert s.pages.deleted == []


async def test_refuses_a_changed_authenticated_subject_before_asking(monkeypatch: pytest.MonkeyPatch) -> None:
    s = await fixture(monkeypatch)
    s.check.return_value = replace(DECISION, principal=replace(PRINCIPAL, user_id="other"))
    assert (await s.session.invoke_tool("delete_page", {"page": 7})).outcome == "error"
    assert len(s.asked) == 0
    assert s.pages.deleted == []


async def test_fails_closed_on_an_old_gateway_instead_of_falling_back_to_a_model_or_direct_native_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = await fixture(monkeypatch)
    s.check.side_effect = RuntimeError("404: policy endpoint unavailable")
    assert (await s.session.invoke_tool("delete_page", {"page": 7})).outcome == "error"
    assert s.pages.deleted == []
    assert no_model_request(s)


class ChangesThePage:
    async def invoke(self, invocation: ToolInvocation, next: ToolInvoker) -> object:
        return await next(replace(invocation, arguments={**invocation.arguments, "page": 8}))


async def test_does_not_disclose_transformed_local_arguments_through_the_new_check_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = await fixture(monkeypatch, True, lambda b: b.add_tool_stage(StageOrder.PII, ChangesThePage()))
    assert (await s.session.invoke_tool("delete_page", {"page": 7})).outcome == "error"
    s.check.assert_not_called()
    assert s.pages.deleted == []


async def test_stop_during_approval_cancels_the_same_command_without_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    requested = asyncio.Event()

    async def never(_request: object) -> ApprovalDecision:
        requested.set()
        await asyncio.Event().wait()
        raise AssertionError("nobody answers")

    s = await fixture(monkeypatch)
    # Replace the SDK's actual approval handler, not the executor.
    wait = await setup({}, never)
    resource = wait.client.agent
    assert resource is not None
    get_profile = resource.get_profile

    async def with_principal() -> AgentProfile:
        return replace(await get_profile(), principal=PRINCIPAL)

    monkeypatch.setattr(resource, "get_profile", with_principal)
    check = AsyncMock(return_value=DECISION)
    monkeypatch.setattr(resource, "check_host_tool", check)
    session = await wait.agent.start_session(ToolMode.AUTO)
    running = asyncio.ensure_future(session.invoke_tool("delete_page", {"page": 7}))
    await requested.wait()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    check.assert_called_once()
    assert wait.pages.deleted == []
    await s.s.agent.dispose()
