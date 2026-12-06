"""Server-held grants and the Bypass step-up wire. TypeScript: `test/grants.test.ts`.

Added for the port, on the readers alone: the same grant read as a value, and `to_wire_grant` with the body the first case
expects. The cases that go through `AgentResource` follow them, under the TypeScript names; the grant they return is a value
(`remaining` is a `timedelta`, the server's clock a `datetime`), as are the step-up's durations.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest

from fadenstack.client.client import FadenstackClient
from fadenstack.client.errors import FadenstackApiError, FadenstackError
from fadenstack.client.grants import (
    AgentGrant,
    EvidenceLevel,
    GrantClass,
    GrantExtension,
    GrantKind,
    GrantReport,
    GrantRequest,
    GrantStatus,
    GrantTarget,
    GrantTargetType,
    StepUpPoll,
    StepUpPollError,
    StepUpProof,
    to_agent_grant,
    to_wire_grant,
)
from fadenstack.client.resources.agent import AgentResource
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


# -- server-held grants through the agent's resource ---------------------------------------------------


@dataclass
class Seen:
    path: str
    method: str
    body: Any
    headers: dict[str, str]


@dataclass
class Fixture:
    api: AgentResource
    requests: list[Seen]


def fixture(reply: Callable[[str, str, Any], httpx2.Response] | None = None) -> Fixture:
    requests: list[Seen] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else None
        requests.append(Seen(path, method, body, dict(request.headers)))
        return reply(path, method, body) if reply is not None else httpx2.Response(200, json=GRANT)

    client = FadenstackClient(server_url="https://offline.test", agent="nc", transport=httpx2.MockTransport(handler))
    assert client.agent is not None
    return Fixture(client.agent, requests)


async def test_maps_only_the_returned_scope_server_clock_and_narrowed_limits() -> None:
    f = fixture()
    result = await f.api.create_grant(
        GrantRequest(
            kind=GrantKind.TIME,
            minutes=120,
            tools=["read_page"],
            max_calls=20,
            shown_text_sha256="a" * 64,
            client_version="test",
        ),
        conversation_id="chat",
    )
    assert result.remaining == timedelta(seconds=1800)
    assert result.server_now == datetime(2026, 11, 11, 12, 0, tzinfo=UTC)
    assert result.narrowed == ["minutes"]
    assert result.scope.tools == ["read_page"]
    assert (f.requests[0].path, f.requests[0].method) == ("/v1/agents/nc/grants", "POST")
    assert f.requests[0].body == {
        "kind": "time",
        "minutes": 120,
        "tools": ["read_page"],
        "max_calls": 20,
        "shown_text_sha256": "a" * 64,
        "client_version": "test",
    }
    assert f.requests[0].headers["x-faden-conversation-id"] == "chat"


async def test_implements_inspection_pause_resume_revocation_and_extension_without_creating_another_grant() -> None:
    f = fixture()
    await f.api.get_grant("synthetic")
    await f.api.pause_grant("synthetic")
    await f.api.resume_grant("synthetic")
    await f.api.extend_grant("synthetic", GrantExtension(minutes=15, shown_text_sha256="b" * 64))
    await f.api.revoke_grant("synthetic")
    assert [(r.method, r.path) for r in f.requests] == [
        ("GET", "/v1/agents/nc/grants/synthetic"),
        ("POST", "/v1/agents/nc/grants/synthetic/pause"),
        ("POST", "/v1/agents/nc/grants/synthetic/resume"),
        ("POST", "/v1/agents/nc/grants/synthetic/extend"),
        ("DELETE", "/v1/agents/nc/grants/synthetic"),
    ]
    assert f.requests[3].body == {"minutes": 15, "shown_text_sha256": "b" * 64}


async def test_parses_lists_with_the_server_clock_and_rejects_malformed_status_scope_and_budgets() -> None:
    f = fixture(lambda _path, _method, _body: httpx2.Response(200, json={"object": "list", "data": [GRANT], "server_now": NOW}))
    assert (await f.api.list_grants()).data[0].server_now == datetime(2026, 11, 11, 12, 0, tzinfo=UTC)
    patches: list[dict[str, Any]] = [
        {"status": "unknown"},
        {"remaining_s": -1},
        {"scope": {}},
        {"max_calls": -1},
        {"server_now": "not-a-date"},
    ]
    for patch in patches:
        with pytest.raises(FadenstackError):
            to_agent_grant({**GRANT, **patch})


async def test_never_resends_create_on_a_server_failure_and_preserves_the_typed_refusal() -> None:
    f = fixture(
        lambda _path, _method, _body: httpx2.Response(
            503, json={"error": {"message": "Unavailable", "code": "grant_limits_unavailable", "type": "server_error"}}
        )
    )
    with pytest.raises(FadenstackApiError) as raised:
        await f.api.create_grant(GrantRequest(kind=GrantKind.TIME, minutes=30, tools=["read_page"]))
    assert (raised.value.status, raised.value.code) == (503, "grant_limits_unavailable")
    assert len(f.requests) == 1


async def test_reports_device_calls_with_the_exact_wire_names() -> None:
    f = fixture(
        lambda _path, _method, _body: httpx2.Response(
            200, json={"object": "agent.grant_report", "matched": 1, "device_only": 0, "gateway_only": 0}
        )
    )
    assert await f.api.report_grant("synthetic", ["call-one"]) == GrantReport(matched=1, device_only=0, gateway_only=0)
    assert f.requests[0].body == {"calls": ["call-one"]}


# -- the Bypass step-up wire ---------------------------------------------------------------------------

START: dict[str, Any] = {
    "step_up_code": "synthetic-private-code",
    "user_code": "AAAA-BBBB",
    "verification_uri": "https://offline.test/step-up",
    "verification_uri_complete": "https://offline.test/step-up#AAAA-BBBB",
    "expires_in": 600,
    "interval": 5,
}


async def test_starts_only_on_explicit_request_and_prevents_a_foreign_sign_in_origin() -> None:
    f = fixture(lambda _path, _method, _body: httpx2.Response(200, json=START))
    assert f.requests == []
    started = await f.api.start_step_up(30, "test")
    assert (started.user_code, started.interval) == ("AAAA-BBBB", timedelta(seconds=5))
    assert f.requests[0].path == "/api/agent-tokens/step-ups"
    assert f.requests[0].body == {"longest_minutes": 30, "client_version": "test"}
    foreign = fixture(
        lambda _path, _method, _body: httpx2.Response(
            200, json={**START, "verification_uri_complete": "https://foreign.test/step-up"}
        )
    )
    with pytest.raises(FadenstackError, match="origin changed"):
        await foreign.api.start_step_up()


async def test_returns_polling_states_and_sends_the_proof_only_as_the_grant_header() -> None:
    f = fixture(
        lambda path, _method, _body: (
            httpx2.Response(400, json={"error": "slow_down", "interval": 10})
            if path.endswith("/token")
            else httpx2.Response(200, json=GRANT)
        )
    )
    assert await f.api.poll_step_up("synthetic-private-code") == StepUpPoll(
        proof=None, error=StepUpPollError.SLOW_DOWN, interval=timedelta(seconds=10)
    )
    await f.api.create_grant(
        GrantRequest(kind=GrantKind.BYPASS, minutes=30), conversation_id="chat", step_up_proof="synthetic-proof"
    )
    assert f.requests[1].headers["x-faden-step-up"] == "synthetic-proof"
    assert f.requests[1].headers["x-faden-conversation-id"] == "chat"
    assert "synthetic-proof" not in json.dumps(f.requests[1].body)


async def test_parses_a_completed_proof_and_exposes_invalid_states_as_failures() -> None:
    f = fixture(
        lambda _path, _method, _body: httpx2.Response(
            200, json={"proof": "synthetic-proof", "expires_in": 300, "signed_in_at": NOW, "method": "password"}
        )
    )
    assert await f.api.poll_step_up("synthetic-private-code") == StepUpPoll(
        proof=StepUpProof(
            proof="synthetic-proof",
            expires_in=timedelta(seconds=300),
            signed_in_at=datetime(2026, 11, 11, 12, 0, tzinfo=UTC),
            method="password",
        ),
        error=None,
        interval=None,
    )
    bad = fixture(lambda _path, _method, _body: httpx2.Response(400, json={"error": "unexpected"}))
    with pytest.raises(FadenstackApiError):
        await bad.api.poll_step_up("synthetic-private-code")
