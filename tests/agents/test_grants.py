"""Server-held grant execution: what a gateway's word that a grant covers a call needs before the native effect runs, and what the
copy of the grants keeps. TypeScript: `test/grants.test.ts`.

Adaptations: TypeScript's `vi.spyOn` on the server's client (`getProfile`, `checkHostTool`, `getGrant`, `createGrant`,
`listGrants`,
`pauseGrant`...) is `Spy` of `grant_helpers.py` put in the place of the method of the client's agent resource. The grant
TypeScript
changes in place (`grant.status = "revoked"`) is replaced by a changed copy (`Held.change`), as `AgentGrant` is frozen. The
`AbortSignal` of the stopped turn is `session.stop()`.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.grants import GrantPlace
from fadenstack.agents.tools import ToolCallContext, define_tool
from fadenstack.agents.transcript import EntryTypes
from fadenstack.client import (
    HOST_TOOL_DISPATCH_FEATURE,
    AgentGrant,
    AgentPrincipal,
    ApprovalSettings,
    GrantList,
    JsonSchema,
    StandingApproval,
    ToolClass,
    ToolMode,
)
from fadenstack.client.grants import EvidenceLevel, GrantClass, GrantKind, GrantScope, GrantStatus, GrantTarget, GrantTargetType
from fadenstack.client.resources.agent import HostToolDecision, HostToolDecisionKind
from fadenstack.testing import FakeAgent, FakeReply, last_tool_results
from fadenstack.testing.fake_gateway import FakeModelRequest

from .grant_helpers import (
    Spy,
    isolated_root,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from .helpers import Setup, setup

ID = "11111111-1111-4111-8111-111111111111"
PRINCIPAL = AgentPrincipal(tenant_id="tenant", user_id="user", agent_id="agent-1", device_id="device")
MIN = timedelta(minutes=1)
MARKER: dict[str, Any] = {
    "type": "CUSTOM",
    "name": "faden.grant_used",
    "value": {"toolCallId": "write-1", "toolCallName": "write_resource", "grantId": ID},
}


def policy(tool_class: ToolClass = ToolClass.WRITE, required_by_rule: bool = False) -> HostToolDecision:
    return HostToolDecision(
        decision=HostToolDecisionKind.ASK,
        tool_class=tool_class,
        effective_tool_mode=ToolMode.ASK,
        required_by_rule=required_by_rule,
        message="Review",
        profile_stamp="a" * 64,
        arguments_stamp="b" * 64,
        decision_stamp="c" * 64,
        principal=PRINCIPAL,
    )


def initial() -> AgentGrant:
    now = datetime.now(UTC)
    return AgentGrant(
        id=ID,
        kind=GrantKind.TIME,
        status=GrantStatus.ACTIVE,
        agent_id=PRINCIPAL.agent_id,
        agent_version=1,
        device_id="device",
        conversation_id=None,
        scope=GrantScope(tools=["write_resource"], classes=[ToolClass.READ, ToolClass.WRITE]),
        issued_at=now,
        expires_at=now + timedelta(seconds=1800),
        remaining=timedelta(seconds=1800),
        max_calls=20,
        calls_used=1,
        paused_at=None,
        revoked_at=None,
        revoked_by=None,
        evidence_level=EvidenceLevel.DECISIONS,
        step_up=None,
        server_now=now,
        narrowed=[],
    )


@dataclass(slots=True)
class Held:
    """The grant the server holds in this case: the one `get_grant` shows and `create_grant` makes."""

    grant: AgentGrant

    def change(self, **change: Any) -> None:
        self.grant = replace(self.grant, **change)


@dataclass(slots=True)
class Case(Setup):
    invoke: list[str]
    check: Spy
    held: Held
    get: Spy
    create: Spy
    session: Any
    api: Any

    @property
    def grant(self) -> AgentGrant:
        return self.held.grant


_made: list[Setup] = []


@pytest.fixture(autouse=True)
async def _dispose() -> AsyncIterator[None]:
    yield
    for s in _made:
        await s.agent.dispose()
    _made.clear()


async def fixture(
    monkeypatch: pytest.MonkeyPatch,
    *,
    marked: bool = True,
    answer: Callable[[ApprovalRequest], ApprovalDecision] | None = None,
    destructive: bool = False,
    resolve: bool = False,
) -> Case:
    invoke: list[str] = []
    tool_class = ToolClass.DESTRUCTIVE if destructive else ToolClass.WRITE

    def model(request: FakeModelRequest) -> FakeReply:
        if last_tool_results(request):
            return FakeReply(text="Finished")
        return FakeReply(
            events=[MARKER] if marked else None,
            tool_calls=[
                {
                    "id": "write-1",
                    "name": "write_resource",
                    "arguments": {"resource_id": "nextcloud:files:2", "text": "Reviewed content"},
                }
            ],
        )

    def run(_args: dict[str, object], _context: ToolCallContext) -> str:
        invoke.append("write_resource")
        return "Native result"

    async def place(p: GrantPlace) -> GrantPlace | None:
        return p

    tool = define_tool(
        name="write_resource",
        tool_class=tool_class,
        parameters=JsonSchema(
            type="object",
            properties={"resource_id": JsonSchema(type="string"), "text": JsonSchema(type="string")},
            required=["resource_id", "text"],
            additionalProperties=False,
        ),
        run=run,
    )

    def configure(b: Any) -> Any:
        b.require_host_tool_policy_checks().add_tools(tool)
        return b.use_grant_place_resolver(place) if resolve else b

    s = await setup(
        {"model": model, "agents": [FakeAgent(slug="docs", contract=[{"name": "write_resource", "risk": tool_class.value}])]},
        answer if answer is not None else (lambda _r: ApprovalDecision.deny()),
        configure,
    )
    _made.append(s)
    api = s.client.agent
    assert api is not None
    original = api.get_profile

    async def get_profile() -> Any:
        profile = await original()
        return replace(
            profile,
            principal=PRINCIPAL,
            features=[*profile.features, "approval_scopes.grant", HOST_TOOL_DISPATCH_FEATURE],
            approvals=ApprovalSettings(
                standing=[StandingApproval.TIME, StandingApproval.GRANT],
                longest_grant_minutes=60,
                grant_classes=[GrantClass.READ, GrantClass.WRITE],
            ),
            host_tool_contract=[
                replace(entry, target_type=GrantTargetType.DOCUMENT, target_argument="/resource_id")
                for entry in profile.host_tool_contract
            ],
        )

    monkeypatch.setattr(api, "get_profile", get_profile)
    check = Spy(lambda *_a, **_k: policy(tool_class))
    monkeypatch.setattr(api, "check_host_tool", check)
    held = Held(initial())
    get = Spy(lambda *_a, **_k: held.grant)
    monkeypatch.setattr(api, "get_grant", get)
    create = Spy(lambda *_a, **_k: replace(held.grant, calls_used=0))
    monkeypatch.setattr(api, "create_grant", create)
    session = await s.agent.start_session()
    return Case(
        gateway=s.gateway,
        client=s.client,
        pages=s.pages,
        store=s.store,
        asked=s.asked,
        agent=s.agent,
        invoke=invoke,
        check=check,
        held=held,
        get=get,
        create=create,
        session=session,
        api=api,
    )


def doc_scope(*identifiers: str) -> GrantScope:
    return GrantScope(
        classes=[ToolClass.WRITE], targets=[GrantTarget(type=GrantTargetType.DOCUMENT, identifiers=list(identifiers))]
    )


def decision_data(s: Case) -> dict[str, Any]:
    return next(dict(e.data) for e in s.session.transcript if e.type == EntryTypes.APPROVAL_DECISION)


class TestServerHeldGrantExecution:
    async def test_a_repeated_call_id_in_one_model_round_cannot_spend_one_grant_reservation_twice(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        s = await fixture(monkeypatch)

        def model(request: FakeModelRequest) -> FakeReply:
            if last_tool_results(request):
                return FakeReply(text="Finished")
            return FakeReply(
                events=[MARKER],
                tool_calls=[
                    {
                        "id": "write-1",
                        "name": "write_resource",
                        "arguments": {"resource_id": "nextcloud:files:2", "text": "Reviewed"},
                    }
                    for _ in (1, 2)
                ],
            )

        s.gateway.set_model(model)
        await s.session.send("write")
        # The calls get ids of their own (a shared id cannot be told apart), so the gateway's word on "write-1" covers neither:
        # one reservation is never spent twice, and both calls ask (as .NET does).
        assert s.invoke == []
        assert len(s.asked) == 2

    async def test_a_missing_grant_or_a_denied_card_creates_no_replacement_permission(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        s = await fixture(monkeypatch)
        s.get.error = RuntimeError("grant_not_found")
        await s.session.send("write")
        assert len(s.asked) == 1
        assert s.create.call_count == 0
        assert s.invoke == []

    async def test_malformed_snapshots_clear_cached_display_state_rather_than_retaining_stale_authority(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        s = await fixture(monkeypatch)
        monkeypatch.setattr(s.api, "list_grants", Spy(lambda *_a, **_k: GrantList(data=[s.grant], server_now=s.grant.server_now)))
        await s.agent.grants.refresh()
        assert len(s.agent.grants.live) == 1
        s.agent.grants.snapshot({"serverNow": s.grant.server_now.isoformat(), "grants": [{"id": "invalid"}]})
        assert len(s.agent.grants.live) == 0

    async def test_does_not_cache_a_broader_or_different_grant_than_the_person_requested(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        s = await fixture(monkeypatch, marked=False)
        s.create.answer = lambda *_a, **_k: replace(s.grant, remaining=timedelta(seconds=3600))  # pyright: ignore[reportUnknownLambdaType]
        with pytest.raises(RuntimeError, match="exceeds"):
            await s.agent.grants.grant_for_time("write_resource", 30 * MIN)
        assert len(s.agent.grants.live) == 0
        s.create.answer = lambda *_a, **_k: replace(s.grant, scope=GrantScope(tools=["other_tool"]))  # pyright: ignore[reportUnknownLambdaType]
        with pytest.raises(RuntimeError, match="differs"):
            await s.agent.grants.grant_for_time("write_resource", 30 * MIN)
        assert len(s.agent.grants.live) == 0

    async def test_stores_server_confirmed_pause_resume_revoke_states_and_never_fabricates_an_extension(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        s = await fixture(monkeypatch)
        monkeypatch.setattr(s.api, "pause_grant", Spy(lambda *_a, **_k: replace(s.grant, status=GrantStatus.PAUSED)))
        monkeypatch.setattr(s.api, "resume_grant", Spy(lambda *_a, **_k: replace(s.grant, status=GrantStatus.ACTIVE)))
        monkeypatch.setattr(s.api, "revoke_grant", Spy(lambda *_a, **_k: replace(s.grant, status=GrantStatus.REVOKED)))
        extend = Spy(lambda *_a, **_k: s.grant)
        extend.error = RuntimeError("grant_at_longest")
        monkeypatch.setattr(s.api, "extend_grant", extend)
        await s.agent.grants.pause(ID)
        assert s.agent.grants.live[0].status == "paused"
        await s.agent.grants.resume(ID)
        assert s.agent.grants.live[0].status == "active"
        with pytest.raises(RuntimeError, match="grant_at_longest"):
            await s.agent.grants.extend(ID, 15 * MIN)
        assert extend.call_count == 1
        await s.agent.grants.revoke(ID)
        assert len(s.agent.grants.live) == 0

    async def test_creates_only_canonical_work_grants_and_refuses_a_broader_returned_place(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        s = await fixture(monkeypatch, resolve=True)
        places = [GrantPlace.document("nextcloud:files:2", "Selected native resource")]
        s.create.answer = lambda *_a, **_k: replace(  # pyright: ignore[reportUnknownLambdaType]
            s.grant, kind=GrantKind.WORK, conversation_id=s.session.id, scope=doc_scope("nextcloud:files:2")
        )
        made = await s.agent.grants.grant_work(places, 30 * MIN, s.session.id, "Read/write only the selected native resource")
        assert made.kind == "work"
        s.create.answer = lambda *_a, **_k: replace(  # pyright: ignore[reportUnknownLambdaType]
            s.grant, kind=GrantKind.WORK, conversation_id=s.session.id, scope=doc_scope("nextcloud:files:99")
        )
        with pytest.raises(RuntimeError, match="exceeds"):
            await s.agent.grants.grant_work(places, 30 * MIN, s.session.id, "Only resource 2")

    async def test_stop_is_not_held_by_a_grant_api_that_ignores_abort(self, monkeypatch: pytest.MonkeyPatch) -> None:
        s = await fixture(monkeypatch, marked=False, answer=lambda _r: ApprovalDecision.approve_for(30 * MIN))

        async def never(*_a: Any, **_k: Any) -> Any:
            await asyncio.Event().wait()

        s.create.answer = never
        running = asyncio.ensure_future(s.session.send("write"))
        for _ in range(500):
            if s.create.call_count == 1:
                break
            await asyncio.sleep(0.01)
        assert s.create.call_count == 1
        s.session.stop()
        done, _pending = await asyncio.wait({running}, timeout=5)
        assert running in done
        with contextlib.suppress(asyncio.CancelledError):
            running.result()
        assert s.invoke == []

    async def test_requires_the_matching_gateway_event_and_rereads_the_grant_before_dispatch(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        s = await fixture(monkeypatch)
        await s.session.send("write")
        assert len(s.asked) == 0
        assert s.get.call_count == 2
        assert len(s.invoke) == 1
        data = decision_data(s)
        assert (data["scope"], data["asked"], data["grant_id"]) == ("grant", False, ID)
        await s.agent.flush()
        assert s.agent.last_report_error is None

    async def test_a_cached_active_grant_alone_cannot_suppress_the_approval(self, monkeypatch: pytest.MonkeyPatch) -> None:
        s = await fixture(monkeypatch, marked=False)
        monkeypatch.setattr(s.api, "list_grants", Spy(lambda *_a, **_k: GrantList(data=[s.grant], server_now=s.grant.server_now)))
        await s.agent.grants.refresh()
        await s.session.send("write")
        assert len(s.asked) == 1
        assert s.get.call_count == 0
        assert s.invoke == []

    @pytest.mark.parametrize("status", [GrantStatus.REVOKED, GrantStatus.PAUSED, GrantStatus.EXPIRED])
    async def test_grants_cannot_authorize_dispatch(self, monkeypatch: pytest.MonkeyPatch, status: GrantStatus) -> None:
        s = await fixture(monkeypatch)
        s.held.change(status=status)
        await s.session.send("write")
        assert s.invoke == []
        assert len(s.asked) == 1

    async def test_revocation_after_initial_coverage_still_prevents_the_native_effect(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        s = await fixture(monkeypatch)
        s.get.once = [s.grant, replace(s.grant, status=GrantStatus.REVOKED)]
        await s.session.send("write")
        assert len(s.asked) == 0
        assert s.invoke == []

    async def test_does_not_let_a_server_grant_suppress_an_individual_destructive_action_or_a_rule_floor(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for floor in (False, True):
            with monkeypatch.context() as patch:
                s = await fixture(patch, destructive=not floor)
                if floor:
                    s.check.answer = lambda *_a, **_k: policy(required_by_rule=True)  # pyright: ignore[reportUnknownLambdaType]
                await s.session.send("write")
                assert s.get.call_count == 0
                assert len(s.asked) == 1
                assert s.asked[0].grant_durations is None
                assert s.invoke == []

    async def test_supports_the_final_already_charged_call_but_rejects_an_impossible_budget(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for impossible in (False, True):
            with monkeypatch.context() as patch:
                s = await fixture(patch)
                s.held.change(status=GrantStatus.SPENT, max_calls=1, calls_used=2 if impossible else 1)
                await s.session.send("write")
                assert len(s.invoke) == (0 if impossible else 1)

    async def test_work_coverage_needs_native_canonical_resolution_and_the_correct_resource(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for accepted in (False, True):
            with monkeypatch.context() as patch:
                s = await fixture(patch, resolve=accepted)
                s.held.change(kind=GrantKind.WORK, scope=doc_scope("nextcloud:files:2"))
                await s.session.send("write")
                assert len(s.invoke) == (1 if accepted else 0)

    async def test_mismatched_native_resources_principal_and_conversation_do_not_inherit_another_grant(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for changed in ("resource", "device", "conversation"):
            with monkeypatch.context() as patch:
                s = await fixture(patch, resolve=True)
                if changed == "resource":
                    s.held.change(kind=GrantKind.WORK, scope=doc_scope("nextcloud:files:99"))
                if changed == "device":
                    s.held.change(device_id="other")
                if changed == "conversation":
                    s.held.change(conversation_id="other")
                await s.session.send("write")
                assert s.invoke == []

    async def test_creates_time_grants_only_from_an_offered_human_answer_narrows_to_once_on_failure(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for failed in (False, True):
            with monkeypatch.context() as patch:
                s = await fixture(patch, marked=False, answer=lambda _r: ApprovalDecision.approve_for(30 * MIN))
                if failed:
                    s.create.error = RuntimeError("Grant unavailable")
                await s.session.send("write")
                assert s.create.call_count == 1
                assert s.asked[0].grant_durations is not None
                assert list(s.asked[0].grant_durations) == [minutes * MIN for minutes in (15, 30, 60)]
                assert len(s.invoke) == 1
                assert decision_data(s)["scope"] == ("once" if failed else "grant")
                assert len(s.agent.grants.live) == (0 if failed else 1)

    async def test_does_not_create_a_grant_from_an_unoffered_duration_or_a_rejected_approval(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        s = await fixture(monkeypatch, marked=False, answer=lambda _r: ApprovalDecision.approve_for(120 * MIN))
        await s.session.send("write")
        assert s.create.call_count == 0
        assert len(s.invoke) == 1  # the explicit answer permits this call once only
        assert decision_data(s)["scope"] == "once"
