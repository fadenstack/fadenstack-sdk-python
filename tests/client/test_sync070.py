"""The client-side fixes of the SDK sync against core 0.7.0. TypeScript: `test/sync070.test.ts`.

The `toAgentGrants` line of `keeps the others and leaves that one out` is also played on its own, on the reader, as
`test_to_agent_grants_keeps_the_others_and_leaves_that_one_out`.
"""

from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from fadenstack.client.client import FadenstackClient
from fadenstack.client.errors import FadenstackApiError, FadenstackHttpsRequiredError
from fadenstack.client.grants import GrantKind, GrantRequest, to_agent_grants
from fadenstack.client.resources.agent import AgentResource

from .clock import json_response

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


class CountingTokens:
    """A provider whose token changes each time it is asked, and that keeps the ones it was told were refused."""

    def __init__(self) -> None:
        self.issued = 0
        self.invalidated: list[str] = []

    async def get_access_token(self) -> str:
        self.issued += 1
        return f"token-{self.issued}"

    async def invalidate(self, rejected_token: str) -> None:
        self.invalidated.append(rejected_token)


def client(reply: Callable[[], httpx2.Response]) -> tuple[AgentResource, CountingTokens, list[str]]:
    tokens = CountingTokens()
    sent: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.headers.get("authorization", ""))
        return reply()

    c = FadenstackClient(
        server_url="https://offline.test", agent="nc", credentials=tokens, transport=httpx2.MockTransport(handler)
    )
    assert c.agent is not None
    return c.agent, tokens, sent


# -- a step-up challenge (T4) ----------------------------------------------------------------------------


def challenge() -> httpx2.Response:
    return json_response(
        401,
        {
            "error": {
                "message": "Switching on Bypass needs a fresh sign-in.",
                "code": "bypass_step_up_required",
                "type": "authentication_error",
            }
        },
        {"www-authenticate": 'Bearer error="insufficient_user_authentication", max_age="300"'},
    )


async def test_is_not_a_bad_token_no_refresh_and_no_second_request_and_the_caller_gets_the_code() -> None:
    api, tokens, sent = client(challenge)
    with pytest.raises(FadenstackApiError) as raised:
        await api.create_grant(GrantRequest(kind=GrantKind.BYPASS, minutes=30), step_up_proof="stale-proof")
    assert (raised.value.status, raised.value.code) == (401, "bypass_step_up_required")
    assert sent == ["Bearer token-1"]
    assert tokens.invalidated == []


async def test_while_any_other_401_still_gets_one_retry_with_a_fresh_token() -> None:
    first = True

    def reply() -> httpx2.Response:
        nonlocal first
        if first:
            first = False
            return json_response(401, {"error": {"message": "expired", "type": "authentication_error"}})
        return json_response(200, {"object": "list", "data": [], "server_now": NOW})

    api, tokens, sent = client(reply)
    await api.list_grants()
    assert sent == ["Bearer token-1", "Bearer token-2"]
    assert tokens.invalidated == ["token-1"]


# -- a grant list with a grant this SDK cannot read (T5) -------------------------------------------------


async def test_keeps_the_others_and_leaves_that_one_out() -> None:
    later: list[dict[str, Any]] = [
        {**GRANT, "id": "plan", "kind": "plan"},
        {**GRANT, "id": "odd", "status": "queued"},
        {**GRANT, "id": "level", "evidence_level": "full"},
        {**GRANT, "id": "bad", "remaining_s": -1},
    ]
    api, _, _ = client(lambda: json_response(200, {"object": "list", "data": [GRANT, *later], "server_now": NOW}))
    assert [g.id for g in (await api.list_grants()).data] == ["one"]
    assert to_agent_grants([*later], NOW) == []


# -- a development server over http (T6) -----------------------------------------------------------------


def test_signs_in_where_the_app_allows_it_as_the_client_does() -> None:
    FadenstackClient.for_agent(server_url="http://dev.lan:8080", agent="nc", allow_insecure_http=True)
    with pytest.raises(FadenstackHttpsRequiredError, match="https"):
        FadenstackClient.for_agent(server_url="http://dev.lan:8080", agent="nc")
