"""The gateway's chat client: streaming and whole answers, and the client's options. TypeScript: `test/chat.test.ts`.

Added for the port: `test_a_failed_connection_is_unreachable_for_a_stream`.

Adaptations: an update is a dataclass (`TextUpdate`, ...), so the cases that match its shape read its fields; a message is a
`UserMessage`, and a tool a `ToolDefinition`; the rate limit's wait is a `timedelta` (`retry_after`, TypeScript:
`retryAfterMs`); the client is made with keyword options, and the one that needs a model passes `StaticTokenProvider`.
"""

from datetime import timedelta
from typing import Any

import httpx2
import pytest

from fadenstack.client.auth.tokens import StaticTokenProvider
from fadenstack.client.chat.types import (
    ChatOptions,
    EventUpdate,
    FinishUpdate,
    JsonSchema,
    ReasoningUpdate,
    RefusedUpdate,
    TextUpdate,
    ToolCallsUpdate,
    ToolDefinition,
    UsageUpdate,
    UserMessage,
)
from fadenstack.client.client import FadenstackClient
from fadenstack.client.errors import FadenstackRateLimitedError, FadenstackStreamError, FadenstackUnreachableError
from fadenstack.client.tools.tool_modes import ToolMode
from fadenstack.testing import FakeAgent, FakeGateway, FakeModelRequest, FakeReply

from .clock import failing
from .signed_in import collect, signed_in


def say(text: str) -> UserMessage:
    return UserMessage(role="user", content=text)


def hello(_request: FakeModelRequest) -> FakeReply:
    return FakeReply(text="ok")


async def test_streams_reasoning_text_whole_tool_calls_usage_and_the_finish() -> None:
    gateway = FakeGateway(
        model=lambda _r: FakeReply(
            reasoning="Let me look.", text="Reading page 7.", tool_calls=[{"name": "read_page", "arguments": {"page": 7}}]
        )
    )
    client = await signed_in(gateway)
    updates = await collect(
        client.chat.stream(
            [say("What is on page 7?")],
            ChatOptions(
                tools=[
                    ToolDefinition(
                        "read_page", parameters=JsonSchema(type="object", properties={"page": JsonSchema(type="integer")})
                    )
                ]
            ),
        )
    )
    text = "".join(u.text for u in updates if isinstance(u, TextUpdate))
    reasoning = "".join(u.text for u in updates if isinstance(u, ReasoningUpdate))
    assert reasoning == "Let me look."
    assert text == "Reading page 7."
    calls = next(u for u in updates if isinstance(u, ToolCallsUpdate))
    assert [(c.name, c.arguments, c.arguments_json) for c in calls.calls] == [("read_page", {"page": 7}, '{"page":7}')]
    finish = updates[-2]
    assert isinstance(finish, FinishUpdate)
    assert finish.reason == "tool_calls"
    assert isinstance(updates[-1], UsageUpdate)


async def test_sends_the_agent_route_the_tool_mode_the_events_header_and_the_conversation() -> None:
    gateway = FakeGateway()
    client = await signed_in(gateway)
    await collect(client.chat.stream([say("Hi")], ChatOptions(tool_mode=ToolMode.AUTO, conversation_id="c1", turn_id="t1")))
    request = next(r for r in gateway.requests if r.path.endswith("/chat/completions"))
    assert request.path == "/v1/agents/test-agent/chat/completions"
    assert request.headers["x-faden-tool-mode"] == "auto"
    assert request.headers["x-faden-events"] == "ag-ui"
    assert request.headers["x-faden-conversation-id"] == "c1"
    assert request.headers["x-faden-turn-id"] == "t1"
    body: Any = request.body
    assert body["model"] == "agent"
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}


async def test_hands_over_the_gateways_events_in_order() -> None:
    gateway = FakeGateway(
        model=lambda _r: FakeReply(
            events=[{"type": "CUSTOM", "name": "faden.pii", "value": {"entities": {"PERSON": 2}}}], text="ok"
        )
    )
    client = await signed_in(gateway)
    updates = await collect(client.chat.stream([say("Hi")]))
    first = updates[0]
    assert isinstance(first, EventUpdate)
    assert (first.event.type, first.event.name) == ("CUSTOM", "faden.pii")


async def test_returns_a_refused_prompt_as_a_refusal_not_an_error() -> None:
    gateway = FakeGateway(model=lambda _r: FakeReply(refuse={"stage": "input", "message": "No customer data here."}))
    client = await signed_in(gateway)
    updates = await collect(client.chat.stream([say("secret")]))
    assert len(updates) == 2
    refused, finish = updates
    assert isinstance(refused, RefusedUpdate)
    assert (refused.notice.outcome, refused.notice.stage, refused.notice.message) == (
        "prompt_blocked",
        "input",
        "No customer data here.",
    )
    assert finish == FinishUpdate("content_filter")


async def test_returns_a_stopped_answer_as_a_refusal_and_a_content_filter_finish() -> None:
    gateway = FakeGateway(model=lambda _r: FakeReply(text="Partial", refuse={"stage": "output", "message": "Stopped."}))
    client = await signed_in(gateway)
    updates = await collect(client.chat.stream([say("x")]))
    refused = next(u for u in updates if isinstance(u, RefusedUpdate))
    assert (refused.notice.outcome, refused.notice.message) == ("response_blocked", "Stopped.")
    assert next(u for u in updates if isinstance(u, FinishUpdate)).reason == "content_filter"


async def test_throws_a_stream_error_when_the_answer_breaks_off() -> None:
    gateway = FakeGateway(
        model=lambda _r: FakeReply(text="Half", stream_error={"message": "Upstream went away.", "code": "upstream_error"})
    )
    client = await signed_in(gateway)
    with pytest.raises(FadenstackStreamError):
        await collect(client.chat.stream([say("x")]))


async def test_throws_a_typed_error_for_a_rate_limit_with_its_wait() -> None:
    gateway = FakeGateway(
        agents=[FakeAgent(slug="test-agent", contract=[{"name": "read_page", "risk": "read"}])],
        model=lambda _r: FakeReply(rate_limit={"retry_after": timedelta(seconds=7)}),
    )
    client = await signed_in(gateway)
    with pytest.raises(FadenstackRateLimitedError) as raised:
        await collect(client.chat.stream([say("x")]))
    assert raised.value.retry_after == timedelta(milliseconds=7000)


async def test_is_answered_without_a_tool_the_contract_does_not_list_the_gateway_holds_it_back() -> None:
    gateway = FakeGateway(agents=[FakeAgent(slug="test-agent", contract=[{"name": "read_page", "risk": "read"}])], model=hello)
    client = await signed_in(gateway)
    updates = await collect(
        client.chat.stream([say("x")], ChatOptions(tools=[ToolDefinition("read_page"), ToolDefinition("delete_page")]))
    )
    assert any(isinstance(u, TextUpdate) for u in updates)
    assert [t.name for t in gateway.model_calls[0].tools] == ["read_page"]
    assert gateway.held_tools == ["delete_page"]


# The SDKs' own tools follow the profile, not the contract (core b8d54846): one test per tool, both ways.
SDK_TOOLS = ["find_tool", "load_skill", "read_skill_resource", "web_search", "run_skill_script"]


async def test_never_holds_back_an_sdk_tool_the_profile_allows_contract_or_not_run_skill_script_never_goes() -> None:
    gateway = FakeGateway(
        agents=[
            FakeAgent(
                slug="test-agent",
                contract=[{"name": "read_page", "risk": "read"}],
                local_skills={"mode": "allow"},
                local_mcp_mode="allow",
            )
        ],
        model=hello,
    )
    client = await signed_in(gateway)
    await collect(
        client.chat.stream([say("x")], ChatOptions(tools=[ToolDefinition(n) for n in [*SDK_TOOLS, "read_page", "delete_page"]]))
    )
    assert [t.name for t in gateway.model_calls[0].tools] == [
        "find_tool",
        "load_skill",
        "read_skill_resource",
        "web_search",
        "read_page",
    ]
    assert gateway.held_tools == ["run_skill_script", "delete_page"]


async def test_holds_back_an_sdk_tool_the_profile_forbids_even_where_the_contract_lists_it() -> None:
    gateway = FakeGateway(
        agents=[
            FakeAgent(
                slug="test-agent", contract=[{"name": "load_skill", "risk": "read"}, {"name": "web_search", "risk": "read"}]
            )
        ],
        model=hello,
    )
    client = await signed_in(gateway)
    await collect(client.chat.stream([say("x")], ChatOptions(tools=[ToolDefinition(n) for n in SDK_TOOLS])))
    assert [t.name for t in gateway.model_calls[0].tools] == ["find_tool"]
    assert gateway.held_tools == ["load_skill", "read_skill_resource", "web_search", "run_skill_script"]


async def test_returns_the_whole_answer_with_its_tool_calls() -> None:
    gateway = FakeGateway(model=lambda _r: FakeReply(text="Done.", tool_calls=[{"name": "f", "arguments": "{bad"}]))
    client = await signed_in(gateway)
    answer = await client.chat.complete([say("x")], ChatOptions(tools=[ToolDefinition("f")]))
    assert answer.text == "Done."
    assert answer.finish_reason == "tool_calls"
    assert answer.tool_calls[0].name == "f"
    assert answer.tool_calls[0].arguments is None
    assert answer.tool_calls[0].arguments_error


async def test_returns_a_refused_prompt_as_a_refusal_when_complete() -> None:
    gateway = FakeGateway(model=lambda _r: FakeReply(refuse={"stage": "input", "message": "No."}))
    client = await signed_in(gateway)
    answer = await client.chat.complete([say("x")])
    assert answer.refused is not None
    assert (answer.refused.outcome, answer.refused.message) == ("prompt_blocked", "No.")


async def test_needs_a_model_on_the_plain_routes() -> None:
    client = FadenstackClient(server_url="https://faden.test", credentials=StaticTokenProvider("t"))
    with pytest.raises(TypeError, match="model"):
        await client.chat.complete([say("x")])


# -- the client's options ----------------------------------------------------------------------------------


def test_refuses_http_unless_allowed() -> None:
    with pytest.raises(ValueError, match="https"):
        FadenstackClient(server_url="http://faden.test")
    client = FadenstackClient(server_url="http://localhost:8000", allow_insecure_http=True)
    url = client.transport.server_url  # httpx2 writes the address without the root's slash; the path is there
    assert (url.scheme, url.host, url.port, url.path) == ("http", "localhost", 8000, "/")


def test_keeps_a_path_in_the_server_url() -> None:
    client = FadenstackClient(server_url="https://host.example/faden", agent="a b")
    assert str(client.chat.endpoint) == "https://host.example/faden/v1/agents/a%20b/chat/completions"


# -- added for the port ---------------------------------------------------------------------------------------


async def test_a_failed_connection_is_unreachable_for_a_stream() -> None:
    client = FadenstackClient(
        server_url="https://faden.test", credentials=StaticTokenProvider("t"), transport=failing(httpx2.ConnectError("down"))
    )
    with pytest.raises(FadenstackUnreachableError):
        await collect(client.chat.stream([say("x")], ChatOptions(model="m")))
