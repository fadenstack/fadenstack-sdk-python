"""Bypass as a tool mode, and the profile's levels. TypeScript: `test/bypassWire.test.ts` (its first group).

Not yet ported: in the group `the client announces what it can do`, the case `does not announce the flow by itself: a plain
client sends no header` (needs `FadenstackClient.for_agent`), and the group `the second sign-in` (needs `FadenstackClient`,
`AgentResource.start_step_up` and `poll_step_up`).
"""

import httpx2
import pytest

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
