"""Server-held grants and the Bypass step-up wire. TypeScript: `test/grants.test.ts`.

Not yet ported (they need `FadenstackClient`, `AgentResource` and its grant and step-up routes, and a transport):
`maps only the returned scope, server clock and narrowed limits`,
`implements inspection, pause/resume, revocation and extension without creating another grant`,
`parses lists with the server clock and rejects malformed status/scope/budgets` (its `toAgentGrant` loop is ported below as
`test_to_agent_grant_rejects_malformed_status_scope_and_budgets`, its `listGrants` line needs the client),
`never resends create on a server failure and preserves the typed refusal`, `reports device calls with the exact wire names`,
and the group `Bypass step-up wire` (all three cases).

Added for the port, on the readers alone: the same grant read as a value, and `to_wire_grant` with the body the first case
expects.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from fadenstack.client.errors import FadenstackError
from fadenstack.client.grants import (
    AgentGrant,
    EvidenceLevel,
    GrantClass,
    GrantKind,
    GrantRequest,
    GrantStatus,
    GrantTarget,
    GrantTargetType,
    to_agent_grant,
    to_wire_grant,
)
from fadenstack.client.tools.tool_modes import ToolClass

NOW = "2026-11-11T12:00:00+00:00"
GRANT: dict[str, Any] = {
    "object": "agent.grant",
    "id": "synthetic",
    "kind": "time",
    "status": "active",
    "agent_id": "agent",
    "agent_version": 1,
    "device_id": "device",
    "conversation_id": None,
    "scope": {"tools": ["read_page"], "classes": ["read"]},
    "issued_at": NOW,
    "expires_at": "2026-11-11T12:30:00+00:00",
    "remaining_s": 1800,
    "max_calls": 20,
    "calls_used": 0,
    "paused_at": None,
    "revoked_at": None,
    "revoked_by": None,
    "evidence_level": "decisions",
    "step_up": None,
    "server_now": NOW,
    "narrowed": ["minutes"],
}


@pytest.mark.parametrize(
    "patch",
    [{"status": "unknown"}, {"remaining_s": -1}, {"scope": {}}, {"max_calls": -1}, {"server_now": "not-a-date"}],
)
def test_to_agent_grant_rejects_malformed_status_scope_and_budgets(patch: dict[str, Any]) -> None:
    with pytest.raises(FadenstackError):
        to_agent_grant({**GRANT, **patch})


def test_to_agent_grant_maps_the_returned_scope_server_clock_and_narrowed_limits() -> None:
    grant = to_agent_grant(GRANT)
    assert grant == AgentGrant(
        id="synthetic",
        kind=GrantKind.TIME,
        status=GrantStatus.ACTIVE,
        agent_id="agent",
        agent_version=1,
        device_id="device",
        conversation_id=None,
        scope=grant.scope,
        issued_at=datetime(2026, 11, 11, 12, 0, tzinfo=UTC),
        expires_at=datetime(2026, 11, 11, 12, 30, tzinfo=UTC),
        remaining=timedelta(seconds=1800),
        max_calls=20,
        calls_used=0,
        paused_at=None,
        revoked_at=None,
        revoked_by=None,
        evidence_level=EvidenceLevel.DECISIONS,
        step_up=None,
        server_now=datetime(2026, 11, 11, 12, 0, tzinfo=UTC),
        narrowed=["minutes"],
    )
    assert grant.scope.tools == ["read_page"]
    assert grant.scope.classes == [ToolClass.READ]


def test_to_agent_grant_takes_the_lists_server_clock_when_given() -> None:
    without = {k: v for k, v in GRANT.items() if k != "server_now"}
    assert to_agent_grant(without, NOW).server_now == datetime(2026, 11, 11, 12, 0, tzinfo=UTC)
    with pytest.raises(FadenstackError):
        to_agent_grant(without)


def test_to_agent_grant_reads_a_work_grant_with_its_targets() -> None:
    work = {
        **GRANT,
        "kind": "work",
        "scope": {
            "targets": [{"type": "folder", "identifiers": ["/a"], "actions": ["read"]}, {"type": "app", "identifiers": ["x"]}],
            "classes": ["read", "write"],
        },
    }
    scope = to_agent_grant(work).scope
    assert scope.targets == [
        GrantTarget(type=GrantTargetType.FOLDER, identifiers=["/a"], actions=[GrantClass.READ]),
        GrantTarget(type=GrantTargetType.APP, identifiers=["x"]),
    ]


def test_to_wire_grant_sends_only_what_is_set() -> None:
    request = GrantRequest(
        kind=GrantKind.TIME, minutes=120, tools=["read_page"], max_calls=20, shown_text_sha256="a" * 64, client_version="test"
    )
    assert to_wire_grant(request) == {
        "kind": "time",
        "minutes": 120,
        "tools": ["read_page"],
        "max_calls": 20,
        "shown_text_sha256": "a" * 64,
        "client_version": "test",
    }


def test_to_wire_grant_keeps_a_targets_absent_and_null_actions_apart() -> None:
    request = GrantRequest(
        kind=GrantKind.WORK,
        minutes=30,
        classes=[GrantClass.READ],
        targets=[
            GrantTarget(type=GrantTargetType.SITE, identifiers=["s"]),
            GrantTarget(type=GrantTargetType.DESK, identifiers=["d"], actions=None),
        ],
    )
    assert to_wire_grant(request)["targets"] == [
        {"type": "site", "identifiers": ["s"]},
        {"type": "desk", "identifiers": ["d"], "actions": None},
    ]
