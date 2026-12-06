"""0.7 approval wire compatibility. TypeScript: `test/approval070.test.ts`.

Adaptations: the legacy overload of `answerApproval` (a signal in the place of the scope) has no counterpart: Python passes no
signal, so its two calls are the ones without a scope; the profile's fields are snake_case, and its enums are the members of
`StandingApproval`, `GrantClass` and `ToolMode`.
"""

import json
from typing import Any

import httpx2
import pytest

from fadenstack.client.client import FadenstackClient
from fadenstack.client.grants import GrantClass, GrantTargetType
from fadenstack.client.models import ApprovalSettings, StandingApproval, ToolContractEntry, to_agent_profile
from fadenstack.client.resources.agent import HostToolCheck, HostToolOrigin, HostToolPhase
from fadenstack.client.tools.tool_modes import ToolClass, ToolMode, ToolModeDecision, decide_tool

from .clock import json_response


def test_retains_the_reviewed_json_pointer_target_mapping_for_work_grants() -> None:
    profile = to_agent_profile(
        {"host_tool_contract": [{"name": "read", "risk": "read", "target_type": "document", "target_argument": "/resource~1id"}]}
    )
    entry = profile.host_tool_contract[0]
    assert (entry.target_type, entry.target_argument) == (GrantTargetType.DOCUMENT, "/resource~1id")
    # A mapping this SDK cannot read is left out (a work grant never covers that tool), and the profile still loads.
    for bad in (
        {"target_type": "document", "target_argument": "/bad~2key"},
        {"target_type": "mailbox", "target_argument": "/id"},
        {"target_type": "document", "target_argument": "id"},
    ):
        loaded = to_agent_profile({"host_tool_contract": [{"name": "read", "risk": "read", **bad}]}).host_tool_contract[0]
        assert loaded == ToolContractEntry(name="read", risk="read")


def test_retains_the_maximum_and_standing_restrictions_without_enabling_unsupported_modes() -> None:
    p = to_agent_profile(
        {
            "tool_modes": {"default": "ask", "ceiling": "ask", "max": "auto"},
            "approvals": {"standing": [], "longest_grant_minutes": 0, "grant_classes": []},
        }
    )
    assert (p.tool_modes.default, p.tool_modes.ceiling, p.tool_modes.max) == (ToolMode.ASK, ToolMode.ASK, ToolMode.AUTO)
    assert p.approvals == ApprovalSettings(standing=[], longest_grant_minutes=0, grant_classes=[])
    assert to_agent_profile({}).approvals is None


def settings(standing: list[StandingApproval], minutes: int, classes: list[GrantClass]) -> ApprovalSettings:
    return ApprovalSettings(standing=standing, longest_grant_minutes=minutes, grant_classes=classes)


@pytest.mark.parametrize(
    ("approvals", "expected"),
    [
        (
            {"standing": ["unexpected"], "longest_grant_minutes": 120, "grant_classes": ["read"]},
            settings([], 120, [GrantClass.READ]),
        ),
        (
            {"standing": ["chat", "later"], "longest_grant_minutes": 120, "grant_classes": ["read"]},
            settings([StandingApproval.CHAT], 120, [GrantClass.READ]),
        ),
        ({"standing": [], "longest_grant_minutes": -1, "grant_classes": ["read"]}, settings([], 0, [GrantClass.READ])),
        ({"standing": [], "longest_grant_minutes": 1.5, "grant_classes": ["read"]}, settings([], 0, [GrantClass.READ])),
        ({"standing": [], "longest_grant_minutes": 120, "grant_classes": ["destructive"]}, settings([], 120, [])),
        ({"standing": [], "longest_grant_minutes": 120, "grant_classes": "read"}, settings([], 120, [])),
        (
            {"standing": "chat", "longest_grant_minutes": 120, "grant_classes": ["read"]},
            settings([], 120, [GrantClass.READ]),
        ),
        (
            {"standing": ["chat", "chat"], "longest_grant_minutes": 120, "grant_classes": ["read"]},
            settings([StandingApproval.CHAT], 120, [GrantClass.READ]),
        ),
        (None, settings([], 0, [])),
        ("any", settings([], 0, [])),
    ],
)
def test_narrows_malformed_or_unknown_approval_limits_never_widens_them_and_never_fails_the_profile(
    approvals: object, expected: ApprovalSettings
) -> None:
    assert to_agent_profile({"approvals": approvals}).approvals == expected


def test_reads_an_unknown_level_as_read_only_and_no_level_or_bypass_as_no_limit() -> None:
    unknown = to_agent_profile({"tool_modes": {"ceiling": "supervised", "max": "later"}}).tool_modes
    assert (unknown.ceiling, unknown.max) == (ToolMode.READ_ONLY, ToolMode.READ_ONLY)
    bypass = to_agent_profile({"tool_modes": {"ceiling": "bypass", "max": "bypass"}}).tool_modes
    assert (bypass.ceiling, bypass.max) == (None, ToolMode.BYPASS)
    none = to_agent_profile({"tool_modes": {"ceiling": None}}).tool_modes
    assert none.ceiling is None
    assert none.max is None
    assert to_agent_profile({"tool_modes": {"default": "bypass"}}).tool_modes.default == ToolMode.ASK


def test_does_not_allow_bypass_the_server_describes_incompletely_or_with_another_sign_in_route() -> None:
    def bypass(b: object) -> Any:
        approvals = to_agent_profile(
            {"approvals": {"standing": None, "longest_grant_minutes": 120, "grant_classes": ["read"], "bypass": b}}
        ).approvals
        assert approvals is not None
        return approvals.bypass

    step: dict[str, Any] = {"required": True, "max_age": 300, "start": "/api/agent-tokens/step-ups"}
    full = bypass({"allowed": True, "longest_minutes": 60, "evidence": "calls", "step_up": step})
    assert (full.allowed, full.longest_minutes) == (True, 60)
    elsewhere = bypass(
        {"allowed": True, "longest_minutes": 60, "evidence": "calls", "step_up": {**step, "start": "https://elsewhere.test/x"}}
    )
    assert elsewhere.allowed is False
    not_required = bypass({"allowed": True, "longest_minutes": 60, "evidence": "calls", "step_up": {**step, "required": False}})
    assert not_required.allowed is False
    assert bypass({"allowed": "yes", "step_up": step}).allowed is False
    detailed = bypass({"allowed": True, "longest_minutes": 60, "evidence": "full", "step_up": step})
    assert (detailed.allowed, detailed.evidence) == (True, "full")


def test_keeps_bypass_metadata_without_treating_it_as_a_legacy_auto_permission() -> None:
    p = to_agent_profile(
        {
            "tool_modes": {"max": "bypass"},
            "approvals": {
                "standing": None,
                "longest_grant_minutes": 120,
                "grant_classes": ["read", "write"],
                "bypass": {
                    "allowed": False,
                    "longest_minutes": 120,
                    "evidence": "calls",
                    "step_up": {"required": True, "max_age": 300, "start": "/api/agent-tokens/step-ups"},
                },
            },
        }
    )
    assert p.tool_modes.max == ToolMode.BYPASS
    assert p.approvals is not None
    assert p.approvals.bypass is not None
    assert p.approvals.bypass.allowed is False
    assert (p.approvals.bypass.step_up.required, p.approvals.bypass.step_up.max_age) == (True, 300)
    assert p.tool_modes.default == ToolMode.ASK
    assert to_agent_profile({"tool_modes": {"max": "unreviewed"}}).tool_modes.max == ToolMode.READ_ONLY


async def test_preserves_the_legacy_call_and_sends_explicit_scopes_with_the_new_one() -> None:
    bodies: list[object] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return json_response(200, {"status": "approved"})

    client = FadenstackClient(server_url="https://offline.test", agent="nc", transport=httpx2.MockTransport(handler))
    assert client.agent is not None
    await client.agent.answer_approval("one", True)
    await client.agent.answer_approval("two", True, "once")
    await client.agent.answer_approval("three", False, "once")
    assert bodies == [{"approved": True}, {"approved": True, "scope": "once"}, {"approved": False, "scope": "once"}]


def test_contract_approval_never_bypasses_a_hidden_mode_or_a_destructive_unknown_class() -> None:
    assert decide_tool(ToolMode.OFF, ToolClass.READ, "never") == ToolModeDecision.HIDDEN
    assert decide_tool(ToolMode.READ_ONLY, ToolClass.WRITE, "never") == ToolModeDecision.HIDDEN
    assert decide_tool(ToolMode.ASK, ToolClass.WRITE, "never") == ToolModeDecision.RUN
    assert decide_tool(ToolMode.AUTO, ToolClass.READ, "always") == ToolModeDecision.ASK
    assert decide_tool(ToolMode.AUTO, ToolClass.WRITE, "ask") == ToolModeDecision.ASK
    assert decide_tool(ToolMode.AUTO, ToolClass.DESTRUCTIVE, "never") == ToolModeDecision.ASK
    assert decide_tool(ToolMode.AUTO, ToolClass.UNKNOWN, "never") == ToolModeDecision.ASK


async def test_attributes_model_host_checks_with_the_native_tool_call_id_and_session_headers() -> None:
    captured: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return json_response(
            200,
            {
                "decision": "ask",
                "tool_class": "destructive",
                "effective_tool_mode": "ask",
                "required_by_rule": True,
                "message": "Review",
                "profile_stamp": "a" * 64,
                "arguments_stamp": "b" * 64,
                "decision_stamp": "c" * 64,
                "principal": {"tenant_id": "tenant", "user_id": "user", "agent_id": "agent", "device_id": "device"},
            },
        )

    client = FadenstackClient(server_url="https://offline.test", agent="nc", transport=httpx2.MockTransport(handler))
    assert client.agent is not None
    decision = await client.agent.check_host_tool(
        HostToolCheck(
            name="nc_test",
            arguments={"value": "reviewed"},
            tool_mode=ToolMode.ASK,
            origin=HostToolOrigin.MODEL_TOOL,
            call_id="model-call",
            phase=HostToolPhase.PREPARE,
            schema_sha256="d" * 64,
            conversation_id="chat",
            turn_id="turn",
        )
    )
    body = json.loads(captured[0].content)
    assert (body["origin"], body["call_id"], body["arguments"]) == ("model_tool", "model-call", {"value": "reviewed"})
    assert captured[0].headers["x-faden-conversation-id"] == "chat"
    assert captured[0].headers["x-faden-turn-id"] == "turn"
    assert (decision.decision, decision.tool_class, decision.required_by_rule) == ("ask", ToolClass.DESTRUCTIVE, True)
    assert decision.principal.device_id == "device"
