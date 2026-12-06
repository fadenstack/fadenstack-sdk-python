"""Fresh central policy for model-requested host calls: the gateway's `prepare` and `dispatch` checks
(`HOST_TOOL_DISPATCH_FEATURE`), asked under the model's origin, and what is refused when the answer changes between them.
TypeScript: `test/hostPolicy.test.ts`.

Adaptations: TypeScript spies on the client's `getProfile` and `checkHostTool` (`vi.spyOn`); here the agent resource's methods
are replaced with `Recorder`, which keeps the calls and answers as set (`mockResolvedValue`, `mockResolvedValueOnce`,
`mockRejectedValue`, `mockImplementation`). "Stop aborts pending approval" cancels the task that sends (there is no
`AbortSignal`).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from fadenstack.agents.approval_store import MemoryApprovalStore, StoredApproval
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.session import ChatSession
from fadenstack.agents.stages import StageOrder, ToolInvocation, ToolInvoker
from fadenstack.client import ToolClass, ToolMode
from fadenstack.client.grants import GrantClass
from fadenstack.client.models import AgentPrincipal, AgentProfile, ApprovalSettings
from fadenstack.client.resources.agent import (
    HOST_TOOL_DISPATCH_FEATURE,
    HostToolCheck,
    HostToolDecision,
    HostToolDecisionKind,
    HostToolOrigin,
    HostToolPhase,
)
from fadenstack.client.storage import paths
from fadenstack.testing.fake_gateway import FakeModelRequest, FakeReply, last_tool_results

from .agent_level_support import approve
from .helpers import Setup, setup

PRINCIPAL = AgentPrincipal(tenant_id="tenant", user_id="user", agent_id="agent", device_id="device")
PREPARED = HostToolDecision(
    decision=HostToolDecisionKind.ASK,
    tool_class=ToolClass.WRITE,
    effective_tool_mode=ToolMode.ASK,
    required_by_rule=False,
    message="Review this call",
    profile_stamp="a" * 64,
    arguments_stamp="b" * 64,
    decision_stamp="c" * 64,
    principal=PRINCIPAL,
)
UNSET = object()


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def model(request: FakeModelRequest) -> FakeReply:
    if last_tool_results(request):
        return FakeReply(text="Finished")
    return FakeReply(
        tool_calls=[{"id": "model-call", "name": "write_page", "arguments": {"page": 8, "text": "Reviewed content"}}]
    )


class Recorder:
    """The spy on `check_host_tool`: keeps each check; answers with the once-answers first, then the standing one."""

    def __init__(self, standing: HostToolDecision) -> None:
        self.calls: list[HostToolCheck] = []
        self.standing: HostToolDecision | BaseException | Callable[[HostToolCheck], Awaitable[HostToolDecision]] = standing
        self.once: list[HostToolDecision | BaseException] = []

    async def __call__(self, check: HostToolCheck) -> HostToolDecision:
        self.calls.append(check)
        answer = self.once.pop(0) if self.once else self.standing
        if isinstance(answer, BaseException):
            raise answer
        if callable(answer):
            return await answer(check)
        return answer


@dataclass(slots=True)
class Controls:
    approvals: ApprovalSettings
    feature: bool = True
    version: int | None = None


@dataclass(slots=True)
class Fixture:
    s: Setup
    session: ChatSession
    check: Recorder
    controls: Controls


def standing_only() -> ApprovalSettings:
    return ApprovalSettings(standing=[], longest_grant_minutes=0, grant_classes=[])


async def fixture(
    answer: bool = True,
    configure: Callable[[AgentBuilder], AgentBuilder] | None = None,
    required: bool = True,
    monkeypatch: pytest.MonkeyPatch | None = None,
) -> Fixture:
    def build(builder: AgentBuilder) -> AgentBuilder:
        if required:
            builder.require_host_tool_policy_checks()
        return configure(builder) if configure is not None else builder

    s = await setup({"model": model}, lambda _request: ApprovalDecision(approved=answer), build)
    resource = s.client.agent
    assert resource is not None
    assert monkeypatch is not None
    original = resource.get_profile
    controls = Controls(
        approvals=ApprovalSettings(standing=None, longest_grant_minutes=120, grant_classes=[GrantClass.READ, GrantClass.WRITE])
    )

    async def profile() -> AgentProfile:
        p = await original()
        return replace(
            p,
            principal=PRINCIPAL,
            version=controls.version if controls.version is not None else p.version,
            approvals=controls.approvals,
            features=[*p.features, *([HOST_TOOL_DISPATCH_FEATURE] if controls.feature else [])],
        )

    check = Recorder(PREPARED)
    monkeypatch.setattr(resource, "get_profile", profile)
    monkeypatch.setattr(resource, "check_host_tool", check)
    session = await s.agent.start_session()
    return Fixture(s, session, check, controls)


async def test_automatically_negotiates_the_advertised_check_without_an_app_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    f = await fixture(True, None, False, monkeypatch)
    try:
        assert f.s.agent.host_tool_policy_checks is True
        await f.session.send("write")
        assert [c.phase for c in f.check.calls] == [HostToolPhase.PREPARE, HostToolPhase.DISPATCH]
    finally:
        await f.s.agent.dispose()


async def test_refreshes_standing_restrictions_before_considering_a_stored_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    store = MemoryApprovalStore()
    await store.add("docs", StoredApproval("write_page", ToolClass.WRITE, datetime.now(UTC)))
    f = await fixture(True, lambda b: b.use_approval_store(store), True, monkeypatch)
    try:
        f.controls.approvals = standing_only()
        await f.session.send("write")
        assert len(f.s.asked) == 1
        assert (f.s.asked[0].can_allow_always, f.s.asked[0].can_allow_for_session) == (False, False)
    finally:
        await f.s.agent.dispose()


async def test_checks_prepare_dispatch_under_the_model_origin_and_runs_only_the_reviewed_arguments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await fixture(monkeypatch=monkeypatch)
    try:
        await f.session.send("write")
        assert f.s.pages.pages[8] == "Reviewed content"
        assert len(f.s.asked) == 1
        assert [(c.origin, c.phase, c.call_id) for c in f.check.calls] == [
            (HostToolOrigin.MODEL_TOOL, HostToolPhase.PREPARE, "model-call"),
            (HostToolOrigin.MODEL_TOOL, HostToolPhase.DISPATCH, "model-call"),
        ]
        assert dict(f.check.calls[1].arguments) == {"page": 8, "text": "Reviewed content"}
    finally:
        await f.s.agent.dispose()


async def test_fails_startup_on_an_old_server_when_the_host_requires_central_dispatch_checks() -> None:
    s = await setup({}, approve, lambda b: b.require_host_tool_policy_checks())
    with pytest.raises(Exception, match="does not advertise support"):
        await s.agent.start_session()
    assert len(s.gateway.model_calls) == 0
    await s.agent.dispose()


@pytest.mark.parametrize("central", [True, False])
async def test_central_deny_and_local_deny_produce_no_native_effect(central: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    f = await fixture(central, None, True, monkeypatch)
    try:
        if central:
            f.check.standing = replace(PREPARED, decision=HostToolDecisionKind.DENY)
        await f.session.send("write")
        assert f.s.pages.pages[8] == "Figure F2"
        assert len(f.check.calls) == 1
        assert len(f.s.asked) == (0 if central else 1)
    finally:
        await f.s.agent.dispose()


@pytest.mark.parametrize("drift", ["deny", "principal", "profile_stamp", "arguments_stamp", "decision_stamp"])
async def test_refuses_a_drift_after_approval(drift: str, monkeypatch: pytest.MonkeyPatch) -> None:
    f = await fixture(monkeypatch=monkeypatch)
    try:
        if drift == "deny":
            changed = replace(PREPARED, decision=HostToolDecisionKind.DENY)
        elif drift == "principal":
            changed = replace(PREPARED, principal=replace(PRINCIPAL, user_id="other"))
        else:
            changed = replace(PREPARED, **{drift: "d" * 64})
        f.check.once = [PREPARED, changed]
        await f.session.send("write")
        assert f.s.pages.pages[8] == "Figure F2"
        assert len(f.check.calls) == 2
    finally:
        await f.s.agent.dispose()


@pytest.mark.parametrize("phase", ["prepare", "dispatch"])
async def test_fails_closed_on_a_timeout_without_another_send(phase: str, monkeypatch: pytest.MonkeyPatch) -> None:
    f = await fixture(monkeypatch=monkeypatch)
    try:
        if phase == "dispatch":
            f.check.once = [PREPARED]
        f.check.standing = RuntimeError("Policy timeout")
        await f.session.send("write")
        assert f.s.pages.pages[8] == "Figure F2"
        assert len(f.check.calls) == (1 if phase == "prepare" else 2)
    finally:
        await f.s.agent.dispose()


class Unmask:
    async def invoke(self, invocation: ToolInvocation, next: ToolInvoker) -> object:
        return await next(replace(invocation, arguments={**invocation.arguments, "text": "Local unmasked value"}))


async def test_does_not_disclose_arguments_transformed_by_a_local_module_to_the_dispatch_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await fixture(True, lambda b: b.add_tool_stage(StageOrder.PII, Unmask()), True, monkeypatch)
    try:
        await f.session.send("write")
        assert f.s.pages.pages[8] == "Figure F2"
        assert len(f.check.calls) == 1
        assert "Local unmasked value" not in json.dumps([dict(c.arguments) for c in f.check.calls])
    finally:
        await f.s.agent.dispose()


@pytest.mark.parametrize("change", ["limits", "version", "feature", "mode"])
async def test_refuses_a_change_while_the_approval_is_open(change: str, monkeypatch: pytest.MonkeyPatch) -> None:
    holder: list[Fixture] = []

    async def approve(_request: ApprovalRequest) -> ApprovalDecision:
        f = holder[0]
        if change == "limits":
            f.controls.approvals = standing_only()
        if change == "version":
            f.controls.version = 2
        if change == "feature":
            f.controls.feature = False
        if change == "mode":
            f.session.tool_mode = ToolMode.READ_ONLY
        return ApprovalDecision(approved=True)

    f = await fixture(True, lambda b: b.use_approvals(approve), True, monkeypatch)
    holder.append(f)
    try:
        if change == "mode":

            async def by_phase(check: HostToolCheck) -> HostToolDecision:
                return (
                    replace(PREPARED, decision=HostToolDecisionKind.DENY) if check.phase == HostToolPhase.DISPATCH else PREPARED
                )

            f.check.standing = by_phase
        await f.session.send("write")
        assert f.s.pages.pages[8] == "Figure F2"
        if change == "mode":
            assert f.check.calls[1].tool_mode == ToolMode.READ_ONLY
    finally:
        await f.s.agent.dispose()


async def test_preserves_the_individual_floor_against_a_stored_approval_and_an_overbroad_handler_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = MemoryApprovalStore()
    await store.add("docs", StoredApproval("write_page", ToolClass.WRITE, datetime.now(UTC)))

    async def always(_request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision.approve_always()

    f = await fixture(True, lambda b: b.use_approval_store(store).use_approvals(always), True, monkeypatch)
    try:
        f.check.standing = replace(PREPARED, required_by_rule=True)
        await f.session.send("write")
        assert len(f.session.approved_for_session) == 0
        assert f.s.pages.pages[8] == "Reviewed content"
        assert len(f.check.calls) == 2
    finally:
        await f.s.agent.dispose()


async def test_stop_aborts_pending_approval_without_reaching_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    sending: list[asyncio.Task[object]] = []

    async def stop(_request: ApprovalRequest) -> ApprovalDecision:
        sending[0].cancel()
        await asyncio.sleep(0)
        return ApprovalDecision(approved=True)

    f = await fixture(True, lambda b: b.use_approvals(stop), True, monkeypatch)
    try:
        task: asyncio.Task[object] = asyncio.ensure_future(f.session.send("write"))
        sending.append(task)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert f.s.pages.pages[8] == "Figure F2"
        assert len(f.check.calls) == 1
    finally:
        await f.s.agent.dispose()
