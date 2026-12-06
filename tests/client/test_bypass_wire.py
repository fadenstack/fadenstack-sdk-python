"""Bypass as a tool mode, and the profile's levels. TypeScript: `test/bypassWire.test.ts`.

Adaptations: the second sign-in's durations are `timedelta` values, and a page that is not on the API's origin is a
`FadenstackError` as in TypeScript; `recorder` answers through an `httpx2.MockTransport`.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest

from fadenstack.client.client import FadenstackClient
from fadenstack.client.errors import FadenstackApiError, FadenstackError
from fadenstack.client.grants import StepUpPoll, StepUpPollError, StepUpProof
from fadenstack.client.http.transport import BYPASS_SUPPORTS, CLIENT_SUPPORTS_HEADER, FadenstackTransport, RequestSpec
from fadenstack.client.models import to_agent_profile
from fadenstack.client.tools.tool_modes import (
    TOOL_MODES,
    ToolClass,
    ToolMode,
    ToolModeDecision,
    decide_tool,
    narrowest_mode,
    parse_tool_mode,
)
from fadenstack.testing import FakeAgent, FakeGateway

from .signed_in import login


def test_runs_reads_and_writes_like_auto_and_asks_for_the_rest_the_conversations_grant_covers_those() -> None:
    classes = [ToolClass.READ, ToolClass.WRITE, ToolClass.DESTRUCTIVE, ToolClass.UNKNOWN]
    assert [decide_tool(ToolMode.BYPASS, c) for c in classes] == [decide_tool(ToolMode.AUTO, c) for c in classes]
    assert [decide_tool(ToolMode.BYPASS, c) for c in classes] == ["run", "run", "ask", "ask"]
    # a contract's hint never unhides or loosens what the class asks
    assert decide_tool(ToolMode.BYPASS, ToolClass.DESTRUCTIVE, "never") == ToolModeDecision.ASK
    assert decide_tool(ToolMode.BYPASS, ToolClass.WRITE, "always") == ToolModeDecision.ASK


def test_is_the_widest_mode_and_a_ceiling_never_widens() -> None:
    assert narrowest_mode(ToolMode.BYPASS, ToolMode.AUTO) == ToolMode.AUTO
    assert narrowest_mode(ToolMode.BYPASS, None) == ToolMode.BYPASS
    assert narrowest_mode(ToolMode.AUTO, ToolMode.BYPASS) == ToolMode.AUTO
    assert narrowest_mode(ToolMode.BYPASS, ToolMode.READ_ONLY) == ToolMode.READ_ONLY
    assert parse_tool_mode("bypass") == ToolMode.BYPASS
    assert parse_tool_mode("later") is None


def test_is_on_no_menu_nobody_picks_it_from_a_list() -> None:
    assert list(TOOL_MODES) == ["off", "read_only", "ask", "auto"]


def test_is_never_the_default_level_a_profile_names() -> None:
    assert to_agent_profile({"tool_modes": {"default": "bypass"}}).tool_modes.default == ToolMode.ASK
    modes = to_agent_profile({"tool_modes": {"default": "bypass", "ceiling": "bypass", "max": "bypass"}}).tool_modes
    assert modes.ceiling is None
    assert modes.max == ToolMode.BYPASS


def recorder(body: object = None, status: int = 200) -> tuple[httpx2.MockTransport, list[httpx2.Request]]:
    """A transport that answers every request with `body` and keeps what it was asked."""
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(status, json={} if body is None else body)

    return httpx2.MockTransport(handler), seen


async def test_announces_nothing_until_told_to_and_then_on_every_request() -> None:
    transport_, seen = recorder()
    transport = FadenstackTransport(server_url="https://faden.test", transport=transport_)
    await transport.get(transport.gateway("v1/features"))
    transport.announce(*BYPASS_SUPPORTS)
    await transport.get(transport.gateway("v1/features"))
    await transport.post(transport.api("api/x"), {})
    opened = await transport.open(lambda: RequestSpec("GET", transport.gateway("v1/x")))
    await opened.aread()

    announced = "tool_mode.bypass, bypass.step_up"
    assert [r.headers.get(CLIENT_SUPPORTS_HEADER) for r in seen] == [None, announced, announced, announced]
    assert transport.announced == ("tool_mode.bypass", "bypass.step_up")


def test_takes_only_feature_names() -> None:
    transport = FadenstackTransport(server_url="https://faden.test")
    with pytest.raises(ValueError, match="is not a feature name"):
        transport.announce("Not a name, really")
    with pytest.raises(ValueError, match="is not a feature name"):
        transport.announce("a\r\nX-Injected: 1")


async def test_does_not_announce_the_flow_by_itself_a_plain_client_sends_no_header() -> None:
    gateway = FakeGateway(agents=[FakeAgent(slug="docs")])
    client, tokens = FadenstackClient.for_agent(server_url=gateway.server_url, agent="docs", transport=gateway.transport)
    await tokens.sign_in(await login(gateway))
    assert client.agent is not None
    await client.agent.get_profile()
    assert [r for r in gateway.requests if CLIENT_SUPPORTS_HEADER.lower() in r.headers] == []


# -- the second sign-in ------------------------------------------------------------------------------------


def started(origin: str) -> dict[str, Any]:
    return {
        "step_up_code": "code",
        "user_code": "BCDF-GHJK",
        "verification_uri": f"{origin}/step-up",
        "verification_uri_complete": f"{origin}/step-up#code=BCDF-GHJK",
        "expires_in": 600,
        "interval": 1,
    }


def agent(body: object, status: int = 201) -> Any:
    transport, _ = recorder(body, status)
    resource = FadenstackClient(server_url="https://faden.test", agent="docs", transport=transport).agent
    assert resource is not None
    return resource


async def test_starts_on_the_apis_own_origin() -> None:
    result = await agent(started("https://faden.test")).start_step_up(60, "x/1")
    assert (result.step_up_code, result.user_code, result.interval) == ("code", "BCDF-GHJK", timedelta(seconds=1))


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.test",
        "https://faden.test:8443",
        "http://faden.test",
        "https://faden.test.evil.test",
        "https://faden.test@evil.test",
        "javascript:alert(1)",
        "not a url",
        "//faden.test",
        "https://user:pw@faden.test",
    ],
)
async def test_refuses_a_page_at(origin: str) -> None:
    body = (
        {**started("https://faden.test"), "verification_uri_complete": origin}
        if origin in ("//faden.test", "not a url") or origin.startswith("javascript") or "@faden.test" in origin
        else started(origin)
    )
    with pytest.raises(FadenstackError):
        await agent(body).start_step_up(60)
    with pytest.raises(FadenstackError, match="origin changed"):
        await agent(body).start_step_up(60)


async def test_reads_the_polls_rfc_8628_answers_slow_down_with_its_interval() -> None:
    def poll(body: object, status: int) -> Any:
        return agent(body, status).poll_step_up("code")

    assert await poll({"error": "slow_down", "interval": 7}, 400) == StepUpPoll(
        proof=None, error=StepUpPollError.SLOW_DOWN, interval=timedelta(seconds=7)
    )
    assert await poll({"error": "authorization_pending"}, 400) == StepUpPoll(
        proof=None, error=StepUpPollError.AUTHORIZATION_PENDING, interval=None
    )
    assert await poll(
        {"proof": "p", "expires_in": 290, "signed_in_at": "2026-11-12T10:00:00Z", "method": "password"}, 200
    ) == StepUpPoll(
        proof=StepUpProof(
            proof="p",
            expires_in=timedelta(seconds=290),
            signed_in_at=datetime(2026, 11, 12, 10, 0, tzinfo=UTC),
            method="password",
        ),
        error=None,
        interval=None,
    )
    with pytest.raises(FadenstackApiError):
        await poll({"error": "later_error"}, 400)
