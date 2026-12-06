"""The client-side fixes of the SDK sync against core 0.7.0 (fadenstack-dev sdk/43 §2: T4, T5, T6). TypeScript:
`test/sync070.test.ts`.

Not yet ported (they need `FadenstackClient`, `AgentResource` and a token provider): the group `a step-up challenge (T4)` (both
cases), `a grant list with a grant this SDK cannot read (T5)` as a whole (its `toAgentGrants` line is ported below as
`test_to_agent_grants_keeps_the_others_and_leaves_that_one_out`), and the group `a development server over http (T6)`.
"""

from typing import Any

from fadenstack.client.grants import to_agent_grants

NOW = "2026-11-11T12:00:00+00:00"
GRANT: dict[str, Any] = {
    "object": "agent.grant",
    "id": "one",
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
    "max_calls": None,
    "calls_used": 0,
    "paused_at": None,
    "revoked_at": None,
    "revoked_by": None,
    "evidence_level": "decisions",
    "step_up": None,
    "server_now": NOW,
    "narrowed": [],
}


def test_to_agent_grants_keeps_the_others_and_leaves_that_one_out() -> None:
    later: list[object] = [
        {**GRANT, "id": "plan", "kind": "plan"},
        {**GRANT, "id": "odd", "status": "queued"},
        {**GRANT, "id": "level", "evidence_level": "full"},
        {**GRANT, "id": "bad", "remaining_s": -1},
    ]
    assert [g.id for g in to_agent_grants([GRANT, *later], NOW)] == ["one"]
    assert to_agent_grants([*later], NOW) == []
