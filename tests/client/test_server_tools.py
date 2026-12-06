"""The organisation's MCP tools the server lists for the signed-in user (.NET AgentToolsTests). TypeScript:
`test/serverTools.test.ts`.
"""

from collections.abc import Callable

import httpx2
import pytest

from fadenstack.client.auth.tokens import AgentTokenProvider, StaticTokenProvider
from fadenstack.client.client import FadenstackClient
from fadenstack.client.errors import FadenstackApiError, FadenstackPermissionError
from fadenstack.client.server_tools import AgentToolInfo, to_agent_tool_list
from fadenstack.testing import FakeAgent, FakeGateway

from .clock import json_response
from .signed_in import login


def client_for(handler: Callable[[httpx2.Request], httpx2.Response]) -> FadenstackClient:
    return FadenstackClient(
        server_url="https://faden.test",
        agent="excel",
        credentials=StaticTokenProvider("t"),
        transport=httpx2.MockTransport(handler),
    )


async def test_lists_the_tools_with_whether_each_is_allowed_and_switched_on_from_get_v1_agents_agent_tools() -> None:
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append((str(request.url), request.headers.get("authorization")))
        return json_response(
            200,
            {
                "tools": [
                    {
                        "name": "mcp.github.search",
                        "server": "github",
                        "description": "Searches code.",
                        "allowed": True,
                        "enabled": True,
                    },
                    {
                        "name": "mcp.github.delete_repo",
                        "server": "github",
                        "description": "Deletes a repository.",
                        "allowed": False,
                        "enabled": True,
                    },
                    {"name": "mcp.time.now", "server": "time", "description": "The time.", "allowed": True, "enabled": False},
                ]
            },
        )

    client = client_for(handler)
    assert client.agent is not None
    assert await client.agent.list_tools() == [
        AgentToolInfo(name="mcp.github.search", server="github", description="Searches code.", allowed=True, enabled=True),
        AgentToolInfo(
            name="mcp.github.delete_repo", server="github", description="Deletes a repository.", allowed=False, enabled=True
        ),
        AgentToolInfo(name="mcp.time.now", server="time", description="The time.", allowed=True, enabled=False),
    ]
    assert seen == [("https://faden.test/v1/agents/excel/tools", "Bearer t")]


async def test_answers_an_empty_list_for_a_server_with_no_tools_and_null_for_one_that_cannot_list_them() -> None:
    empty = client_for(lambda _r: json_response(200, {"tools": []}))
    assert empty.agent is not None
    assert await empty.agent.list_tools() == []
    no_route = client_for(lambda _r: json_response(404, {"detail": "Not Found"}))  # no route: a server from before the list
    assert no_route.agent is not None
    assert await no_route.agent.list_tools() is None
    other = client_for(lambda _r: json_response(404, {"error": {"code": "other", "message": "x"}}))
    assert other.agent is not None
    assert await other.agent.list_tools() is None


async def test_an_unknown_agent_is_still_an_error() -> None:
    gone = client_for(lambda _r: json_response(404, {"error": {"code": "agent_not_found", "message": "No agent 'excel'."}}))
    assert gone.agent is not None
    with pytest.raises(FadenstackApiError) as raised:
        await gone.agent.list_tools()
    assert (raised.value.status, raised.value.code) == (404, "agent_not_found")


async def test_a_forbidden_user_is_an_error_not_an_empty_list() -> None:
    forbidden = client_for(lambda _r: json_response(403, {"error": {"code": "permission_denied", "message": "No."}}))
    assert forbidden.agent is not None
    with pytest.raises(FadenstackPermissionError):
        await forbidden.agent.list_tools()


def test_never_throws_on_what_a_server_wrote_an_entry_without_a_name_is_left_out_anything_but_true_reads_as_no() -> None:
    assert to_agent_tool_list(
        {
            "tools": [
                None,
                3,
                {},
                {"name": ""},
                {"name": "a", "allowed": "yes", "enabled": 1, "server": 5, "description": None},
                {"name": "b", "allowed": True},
            ]
        }
    ) == [
        AgentToolInfo(name="a", server="", description="", allowed=False, enabled=False),
        AgentToolInfo(name="b", server="", description="", allowed=True, enabled=False),
    ]


@pytest.mark.parametrize("wire", [None, 7, "x", [], {}, {"tools": "x"}, {"tools": {}}])
def test_an_answer_that_is_not_a_list_of_tools_is_an_empty_list(wire: object) -> None:
    assert to_agent_tool_list(wire) == []


async def test_works_against_the_fake_server_listed_when_the_agent_has_them_404_as_null_when_it_does_not() -> None:
    gateway = FakeGateway(
        agents=[
            FakeAgent(
                slug="listed",
                server_tools=[{"name": "mcp.time.now", "server": "time", "description": "The time.", "enabled": False}],
            ),
            FakeAgent(slug="plain"),
        ]
    )

    async def log_in(agent: str) -> FadenstackClient:
        tokens = AgentTokenProvider(api_url=gateway.server_url, agent=agent, transport=gateway.transport)
        await tokens.sign_in(await login(gateway))
        return FadenstackClient(server_url=gateway.server_url, agent=agent, credentials=tokens, transport=gateway.transport)

    listed = await log_in("listed")
    assert listed.agent is not None
    assert await listed.agent.list_tools() == [
        AgentToolInfo(name="mcp.time.now", server="time", description="The time.", allowed=True, enabled=False)
    ]
    plain = await log_in("plain")
    assert plain.agent is not None
    assert await plain.agent.list_tools() is None
