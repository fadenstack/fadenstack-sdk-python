"""The person's own endpoint as a chat streamer, and its transport rules. TypeScript: `test/endpointClient.test.ts` (one test for
each of the .NET `EndpointClientTests`, plus the browser's cases), every group and every case.

Adaptations: an update is a dataclass (`TextUpdate`, ...), so the cases that match its shape read its fields; the endpoint's
`fetch` is the fake's `transport`; a duration is a `timedelta` (`retry_after`, TypeScript: `retryAfterMs`); a failed connection
is an `httpx2.ConnectError` where TypeScript throws a `TypeError("fetch failed")`; the SSE limit cases read through `read_sse`
with an async iterator of bytes.

Not applicable to Python: the request's `redirect: "manual"` mode (the SDK's client never follows a redirect, and an `httpx2`
transport is not told), and TypeScript's browser-only case, an opaque redirect (status 0, no headers:
`OpenAiFake.opaqueRedirect`).

Changed: TypeScript's case "a host name over plain http is decided by the name" (a browser cannot resolve names, so it sorts a
name by its spelling) follows .NET: the name is decided by the addresses a resolver gives it. Each case keeps its name, its
opt-in and its outcome, and gives the name the address that makes the outcome what it was.

Ported from .NET's `EndpointClientTests` (they need a resolver): a name that resolves to this computer, to a private network,
to a public address or to nothing, and a key to a name that resolves beyond this computer. Not ported:
`A_second_dns_answer_cannot_move_a_keyed_connection`, `A_name_that_keeps_resolving_to_this_computer_stays_on_the_first_address`
and `A_key_to_localhost_goes_to_the_address_it_resolves_to_and_the_name_stays_in_the_host_header` (a key's host is decided by
how it is written, as in TypeScript, and the connection is not pinned to an address; see the `PARITY` note of `check_plain_http`).

Added for the port: the timeout, the validation of `stream_idle_timeout`, and the closing of a client.
"""

import asyncio
import dataclasses
import json
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import asdict, replace
from datetime import timedelta
from typing import Any, cast

import httpx2
import pytest

from fadenstack.client.auth.tokens import StaticTokenProvider, TokenProvider
from fadenstack.client.chat.chat_client import StreamAssembler
from fadenstack.client.chat.sse import SseEvent, SseLimits, read_sse
from fadenstack.client.chat.types import (
    ChatMessage,
    ChatOptions,
    ChatUpdate,
    EndpointMarkingUpdate,
    EventUpdate,
    FinishUpdate,
    ReasoningEffort,
    ReasoningUpdate,
    ReceiptUpdate,
    RefusedUpdate,
    TextUpdate,
    ToolCallsUpdate,
    UsageUpdate,
    UserMessage,
)
from fadenstack.client.endpoints.direct_chat_client import DirectChatClient
from fadenstack.client.endpoints.endpoint import (
    EndpointDialect,
    KeyHeader,
    MaxTokensField,
    ModelEndpoint,
    ThinkingSwitch,
    WatermarkSwitchOff,
)
from fadenstack.client.endpoints.endpoint_check import EndpointCheck
from fadenstack.client.endpoints.endpoint_errors import (
    EndpointContextLengthError,
    EndpointKeyRejectedError,
    EndpointModelNotFoundError,
    EndpointNotCompatibleError,
    EndpointOriginRefusedError,
    EndpointPlainHttpRefusedError,
    EndpointUnreachableError,
    PlainHttpRefusal,
    ServerCertificateError,
)
from fadenstack.client.endpoints.endpoint_url import (
    endpoint_base,
    endpoint_chat_completions,
    endpoint_models,
    endpoint_root,
)
from fadenstack.client.errors import (
    FadenstackApiError,
    FadenstackError,
    FadenstackRateLimitedError,
    FadenstackStreamError,
    FadenstackUnreachableError,
)
from fadenstack.client.tools.tool_modes import ToolMode
from fadenstack.testing.open_ai_fake import OpenAiFake, OpenAiFakeRequest

from .clock import never_resolves, resolving

HI: list[ChatMessage] = [UserMessage(role="user", content="Hi")]

NAMES = {
    "nas.local": ["192.168.1.5"],
    "workstation": ["192.168.1.6"],
    "gpu.lan": ["10.0.0.7"],
    "gpu.home.arpa": ["10.0.0.8"],
    "gpu.corp.internal": ["172.20.0.3"],
    "api.example.com": ["93.184.216.34"],
    "notlocal.example.org.evil.com": ["203.0.113.9"],
}


def make(
    base_url: str = "http://localhost:11434/v1",
    *,
    dialect: EndpointDialect | None = None,
    key: TokenProvider | None = None,
    lan: bool = False,
    forbidden: bool = False,
    model: str = "qwen3:14b",
    resolve: Callable[[str], Awaitable[Sequence[str]]] = never_resolves,
) -> tuple[DirectChatClient, OpenAiFake]:
    fake = OpenAiFake()
    client = DirectChatClient(
        ModelEndpoint(
            base_url=base_url,
            model=model,
            dialect=dialect or EndpointDialect.OPEN_AI_COMPATIBLE,
            allow_plain_http_in_lan=lan,
            transport=fake.transport,
            plain_http_forbidden=forbidden,
            key=key,
            resolve=resolve,
        )
    )
    return client, fake


async def collect(updates: AsyncIterator[ChatUpdate]) -> list[ChatUpdate]:
    return [u async for u in updates]


async def streamed(
    client: DirectChatClient, options: ChatOptions | None = None, messages: list[ChatMessage] | None = None
) -> tuple[str, list[ChatUpdate]]:
    updates = await collect(client.stream(messages if messages is not None else HI, options))
    return "".join(u.text for u in updates if isinstance(u, TextUpdate)), updates


async def failure(work: Callable[[], Awaitable[object]]) -> BaseException | None:
    try:
        await work()
    except Exception as error:
        return error
    return None


def event_stream(text: str, status: int = 200) -> httpx2.Response:
    return httpx2.Response(status, content=text.encode("utf-8"), headers={"content-type": "text/event-stream"})


# ---- the URLs ----


@pytest.mark.parametrize(
    ("base_url", "chat", "root"),
    [
        ("http://localhost:11434/v1", "http://localhost:11434/v1/chat/completions", "http://localhost:11434/api/show"),
        ("http://localhost:11434/v1/", "http://localhost:11434/v1/chat/completions", "http://localhost:11434/api/show"),
        (
            "https://res.openai.azure.com/openai/v1",
            "https://res.openai.azure.com/openai/v1/chat/completions",
            "https://res.openai.azure.com/openai/api/show",
        ),
        ("https://openrouter.ai/api/v1/", "https://openrouter.ai/api/v1/chat/completions", "https://openrouter.ai/api/api/show"),
        ("http://[::1]:8000/v1", "http://[::1]:8000/v1/chat/completions", "http://[::1]:8000/api/show"),
        ("https://llm.example/proxy", "https://llm.example/proxy/chat/completions", "https://llm.example/proxy/api/show"),
    ],
)
def test_a_base_resolves_with_or_without_a_slash(base_url: str, chat: str, root: str) -> None:
    assert str(endpoint_chat_completions(base_url)) == chat
    assert str(endpoint_models(base_url)) == chat.replace("chat/completions", "models")
    assert str(endpoint_root(base_url, "api/show")) == root


@pytest.mark.parametrize(
    "base_url",
    ["https://host/v1?api-version=1", "https://host/v1#x", "https://user:secret@host/v1", "ftp://host/v1"],
)
def test_a_base_with_a_query_fragment_user_info_or_another_scheme_is_refused(base_url: str) -> None:
    with pytest.raises(ValueError, match="endpoint's address"):
        endpoint_base(base_url)


# ---- the request ----


async def test_the_request_carries_nothing_of_the_gateway_and_the_endpoints_model() -> None:
    client, fake = make()
    options = ChatOptions(
        instructions="Ours first.\n\nThen the person's.",
        conversation_id="conv-1",
        turn_id="turn-1",
        tool_mode=ToolMode.AUTO,
        session_id="s-1",
        skills=["house-style"],
        extra={"faden.something": "x", "user": "someone@example.com", "top_k": 40, "model": "evil", "messages": []},
    )

    text, _ = await streamed(client, options, [UserMessage(role="user", content="Hi", name="Ana")])

    assert text == "Hello."
    assert len(fake.requests) == 1
    request = fake.requests[0]
    assert str(request.url) == "http://localhost:11434/v1/chat/completions"
    assert [h for h in request.headers if h.startswith("x-faden")] == []
    assert request.header("authorization") is None
    body = request.json()
    assert body["model"] == "qwen3:14b"
    for field in ["session_id", "skills", "user", "faden.something", "watermark", "watermarking"]:
        assert field not in body, field
    assert body["top_k"] == 40
    messages = body["messages"]
    assert len(messages) == 2  # the extra "messages" overwrote nothing
    assert messages[0]["role"] == "system"
    assert messages[0]["content"] == "Ours first.\n\nThen the person's."
    assert "name" not in messages[1]  # the person's name stays on the device


async def test_a_request_model_wins_and_no_model_at_all_is_refused() -> None:
    client, fake = make()
    await streamed(client, ChatOptions(model="llama3.3"))
    assert fake.requests[0].json()["model"] == "llama3.3"

    none_client, none_fake = make(model="")
    with pytest.raises(TypeError):
        await none_client.complete(HI)
    assert len(none_fake.requests) == 0


@pytest.mark.parametrize("field", ["reasoning_content", "reasoning"])
async def test_both_reasoning_field_names_are_read(field: str) -> None:
    client, fake = make()
    fake.reasoning_field = field
    fake.answers.extend([OpenAiFake.text("Four.", "Two and two."), OpenAiFake.text("Four.", "Two and two.")])

    _, updates = await streamed(client)
    whole = await client.complete([UserMessage(role="user", content="2+2?")])

    assert "".join(u.text for u in updates if isinstance(u, ReasoningUpdate)) == "Two and two."
    assert whole.reasoning == "Two and two."
    assert whole.text == "Four."


async def test_usage_figures_arrive_from_a_stream_that_was_asked_for_them() -> None:
    client, fake = make()

    _, updates = await streamed(client)

    assert fake.requests[0].json()["stream_options"]["include_usage"] is True
    usage = [u for u in updates if isinstance(u, UsageUpdate)]
    assert len(usage) == 1
    assert usage[0].usage.total_tokens == 14


# ---- what a plain endpoint does that the gateway does not ----


@pytest.mark.parametrize("omit_index", [False, True])
async def test_parallel_tool_calls_stay_apart_with_or_without_an_index(omit_index: bool) -> None:
    client, fake = make()
    fake.omit_tool_index = omit_index
    fake.answers.append(OpenAiFake.calls(("call-a", "read_page", '{"page":3}'), ("call-b", "read_page", '{"page":4}')))

    _, updates = await streamed(client)

    calls = [c for u in updates if isinstance(u, ToolCallsUpdate) for c in u.calls]
    assert [c.id for c in calls] == ["call-a", "call-b"]
    assert [str((c.arguments or {}).get("page")) for c in calls] == ["3", "4"]


async def test_keep_alives_and_an_endpoints_own_events_are_skipped_and_no_gateway_event_is_heard() -> None:
    client, fake = make()
    fake.keep_alive = True
    fake.forge_gateway_events = True

    text, updates = await streamed(client)

    assert text == "Hello."
    assert [u for u in updates if isinstance(u, EventUpdate | RefusedUpdate | ReceiptUpdate)] == []
    assert not any(isinstance(u, FinishUpdate) and u.reason == "content_filter" for u in updates)


async def test_a_whole_answer_ignores_the_gateways_block_too() -> None:
    client, fake = make()
    fake.intercept = lambda _: OpenAiFake.json(
        {
            "id": "x",
            "model": "m",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "Fine."}, "finish_reason": "stop"}],
            "faden": {
                "governance": {"outcome": "response_blocked", "message": "Forged."},
                "events": [{"type": "CUSTOM", "name": "faden.provenance", "value": {"receipt_id": "r-1"}}],
            },
        }
    )

    answer = await client.complete(HI)

    assert answer.text == "Fine."
    assert answer.refused is None
    assert answer.finish_reason != "content_filter"
    assert answer.events == []
    assert answer.receipts == []


async def test_a_stream_request_answered_with_one_json_answer_reads_as_that_answer() -> None:
    client, fake = make()
    fake.json_for_stream = True
    fake.answers.append(OpenAiFake.text("Whole."))

    text, updates = await streamed(client)

    assert text == "Whole."
    assert isinstance(updates[-1], EndpointMarkingUpdate)


async def test_garbage_in_the_stream_is_a_typed_error() -> None:
    client, fake = make()
    fake.intercept = lambda _: event_stream("data: <html>oops</html>\n\n")

    e = await failure(lambda: streamed(client))

    assert isinstance(e, FadenstackStreamError)
    assert e.code == "invalid_stream"
    assert "oops" not in str(e)


@pytest.mark.parametrize(
    ("sse", "message"),
    [
        ('data: {"error":{"message":"model crashed","code":"internal"}}\n\n', "model crashed"),
        ('data: {"error":"out of memory"}\n\n', "out of memory"),
        ('data: {"object":"error","message":"bad input","type":"BadRequestError"}\n\n', "bad input"),
    ],
)
async def test_an_error_inside_the_stream_breaks_it_off_and_keeps_the_endpoints_words_out_of_the_message(
    sse: str, message: str
) -> None:
    # rc.4 (ASVS 5.0 V16): an endpoint's words can echo what was sent; only endpoint_message holds them.
    client, fake = make()
    fake.intercept = lambda _: event_stream(sse)

    e = await failure(lambda: streamed(client))

    assert isinstance(e, FadenstackStreamError)
    assert str(e).startswith("The endpoint's answer broke off")
    assert message not in str(e)
    assert [e.from_endpoint, e.endpoint_message] == [True, message]


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (500, '{"error":"error parsing tool call: raw=\'{\\"iban\\":\\"DE02120300000000202051\\"}\', err=x"}'),
        (
            400,
            '{"error":{"message":"Invalid \'messages[3].content\': Herr Mustermann","type":"invalid_request_error",'
            '"code":"bad value: Herr Mustermann"}}',
        ),
        (502, "<html>upstream for Herr Mustermann DE02120300000000202051</html>"),
    ],
)
async def test_an_endpoints_error_text_stays_out_of_the_message_and_its_code_only_when_it_is_a_plain_token(
    status: int, body: str
) -> None:
    client, fake = make()
    fake.intercept = lambda _: httpx2.Response(status, content=body.encode("utf-8"))

    e = await failure(lambda: streamed(client))

    assert isinstance(e, FadenstackApiError)
    assert "Mustermann" not in str(e)
    assert "DE0212" not in str(e)
    assert str(status) in str(e)
    assert e.from_endpoint is True
    assert e.endpoint_message is not None
    assert len(e.endpoint_message) <= 303
    assert e.code is None or e.code == "invalid_request_error"  # "bad value: Herr Mustermann" is no code


@pytest.mark.parametrize(
    ("sse", "code"),
    [
        ('data: {"error":{"message":"upstream down","code":502}}\n\n', "502"),  # OpenRouter sends a number
        ('data: {"error":{"message":"upstream down","code":"internal"}}\n\n', "internal"),
        ('data: {"error":{"message":"upstream down","code":null}}\n\n', None),
    ],
)
async def test_an_error_inside_the_stream_keeps_its_code_as_text(sse: str, code: str | None) -> None:
    client, fake = make()
    fake.intercept = lambda _: event_stream(sse)

    e = await failure(lambda: streamed(client))

    assert isinstance(e, FadenstackStreamError)
    assert e.code == code


async def read_all(text: str, limits: SseLimits) -> list[SseEvent]:
    async def body() -> AsyncIterator[bytes]:
        yield text.encode("utf-8")

    return [e async for e in read_sse(body(), None, limits)]


async def test_a_line_longer_than_the_limit_ends_the_stream() -> None:
    limits = SseLimits(max_line_chars=64, max_event_chars=128, max_total_chars=1024)

    async def too_large(text: str) -> None:
        e = await failure(lambda: read_all(text, limits))
        assert isinstance(e, FadenstackStreamError)
        assert e.code == "stream_too_large"

    await too_large(f"data: {'x' * 100}\n\n")
    await too_large(f"data: {'x' * 50}\ndata: {'y' * 50}\ndata: {'z' * 50}\n\n")
    await too_large("data: {}\n\n" * 200)
    assert len(await read_all("data: a\r\n\r\ndata: b\r\r", limits)) == 2  # CRLF and CR end lines too


async def test_tool_arguments_past_the_limit_end_the_stream() -> None:
    client, fake = make()
    huge = "a" * (StreamAssembler.MAX_ARGUMENT_CHARS // 2 + 10)
    fake.answers.append(OpenAiFake.calls(("c", "t", f'{{"x":"{huge}{huge}"}}')))

    e = await failure(lambda: streamed(client))

    assert isinstance(e, FadenstackStreamError)
    assert e.code == "stream_too_large"


# ---- the dialects ----


async def body_of(dialect: EndpointDialect, options: ChatOptions) -> dict[str, Any]:
    client, fake = make("https://api.example.test/v1", dialect=dialect, key=StaticTokenProvider("k-123"))
    await streamed(client, options)
    return fake.requests[0].json()


async def test_each_dialect_shapes_the_request_its_way() -> None:
    options = ChatOptions(max_tokens=100, reasoning_effort=ReasoningEffort.XHIGH)

    openai = await body_of(EndpointDialect.OPEN_AI, options)
    assert openai["max_completion_tokens"] == 100
    assert "max_tokens" not in openai
    assert openai["reasoning_effort"] == "xhigh"

    ollama = await body_of(EndpointDialect.OLLAMA, options)
    assert ollama["max_tokens"] == 100
    assert ollama["reasoning_effort"] == "high"  # xhigh only where it is known

    vllm = await body_of(EndpointDialect.VLLM, ChatOptions(reasoning_effort=ReasoningEffort.NONE))
    assert vllm["chat_template_kwargs"]["enable_thinking"] is False
    assert "reasoning_effort" not in vllm
    vllm_on = await body_of(EndpointDialect.VLLM, options)
    assert vllm_on["chat_template_kwargs"]["enable_thinking"] is True
    assert vllm_on["reasoning_effort"] == "high"  # these servers know low, medium and high
    for level, sent in (
        (ReasoningEffort.MINIMAL, "low"),
        (ReasoningEffort.LOW, "low"),
        (ReasoningEffort.MEDIUM, "medium"),
        (ReasoningEffort.HIGH, "high"),
    ):
        for dialect in (EndpointDialect.VLLM, EndpointDialect.SGLANG, EndpointDialect.LLAMA_CPP):
            body = await body_of(dialect, ChatOptions(reasoning_effort=level))
            assert body["chat_template_kwargs"] == {"enable_thinking": True}
            assert body["reasoning_effort"] == sent
    sglang_off = await body_of(EndpointDialect.SGLANG, ChatOptions(reasoning_effort=ReasoningEffort.NONE))
    assert sglang_off["chat_template_kwargs"] == {"enable_thinking": False}  # Off: the switch alone, as before
    assert "reasoning_effort" not in sglang_off
    no_levels = await body_of(dataclasses.replace(EndpointDialect.VLLM, effort_levels=False), options)
    assert no_levels["chat_template_kwargs"] == {"enable_thinking": True}
    assert "reasoning_effort" not in no_levels

    lmstudio = await body_of(EndpointDialect.LM_STUDIO, options)
    assert "reasoning_effort" not in lmstudio
    assert "chat_template_kwargs" not in lmstudio

    mistral = await body_of(EndpointDialect.MISTRAL, options)
    assert "stream_options" not in mistral
    assert "reasoning_effort" not in mistral

    sglang = await body_of(EndpointDialect.SGLANG, options)
    assert sglang["watermark"]["enabled"] is True
    assert "watermark" not in openai

    plain = await body_of(EndpointDialect.OLLAMA, ChatOptions())
    assert "reasoning_effort" not in plain  # nothing asked, nothing sent


async def test_the_key_goes_in_the_dialects_header() -> None:
    bearer, bearer_fake = make("https://api.example.test/v1", dialect=EndpointDialect.OPEN_AI, key=StaticTokenProvider("k-1"))
    azure, azure_fake = make(
        "https://res.openai.azure.com/openai/v1", dialect=EndpointDialect.AZURE_OPEN_AI, key=StaticTokenProvider("k-2")
    )

    await streamed(bearer)
    await streamed(azure)

    assert bearer_fake.requests[0].header("authorization") == "Bearer k-1"
    assert bearer_fake.requests[0].header("api-key") is None
    assert azure_fake.requests[0].header("api-key") == "k-2"
    assert azure_fake.requests[0].header("authorization") is None


def test_every_dialect_is_found_by_its_name_and_an_unknown_name_is_the_plain_one() -> None:
    for dialect in EndpointDialect.ALL:
        assert EndpointDialect.named(dialect.name) is dialect
    assert [d.name for d in EndpointDialect.ALL] == [
        "openai-compatible",
        "openai",
        "azure-openai",
        "ollama",
        "lm-studio",
        "vllm",
        "sglang",
        "llama.cpp",
        "litellm",
        "openrouter",
        "mistral",
    ]
    assert EndpointDialect.named("something-new") is EndpointDialect.OPEN_AI_COMPATIBLE
    assert EndpointDialect.named(None) is EndpointDialect.OPEN_AI_COMPATIBLE
    assert EndpointDialect.named("OLLAMA") is EndpointDialect.OLLAMA
    text = json.dumps(asdict(EndpointDialect.AZURE_OPEN_AI))
    assert '"ApiKey"' in text
    data = json.loads(text)
    back = EndpointDialect(
        name=data["name"],
        max_tokens=MaxTokensField(data["max_tokens"]),
        thinking=ThinkingSwitch(data["thinking"]),
        stream_usage=data["stream_usage"],
        key_header=KeyHeader(data["key_header"]),
        extra_high_effort=data["extra_high_effort"],
        request_watermark=data["request_watermark"],
        watermark_switch_off=WatermarkSwitchOff(data["watermark_switch_off"]),
        thinks_when_off=data["thinks_when_off"],
    )
    assert back == EndpointDialect.AZURE_OPEN_AI


# ---- thinking levels a model does not have (Ollama with qwen3) ----


def no_levels() -> httpx2.Response:
    """Ollama 0.17.1's answer to `reasoning_effort: "low"` for qwen3 (measured 18 Dec 2026, also for "medium" and "high")."""
    return OpenAiFake.error(
        400,
        {
            "error": {
                "message": 'think value "low" is not supported for this model',
                "type": "api_error",
                "param": None,
                "code": None,
            }
        },
    )


def effort_of(request: OpenAiFakeRequest) -> object:
    return request.json().get("reasoning_effort")


def chats_of(fake: OpenAiFake) -> list[OpenAiFakeRequest]:
    return [r for r in fake.requests if r.url.path.endswith("/chat/completions")]


@pytest.mark.parametrize("effort", [ReasoningEffort.LOW, ReasoningEffort.MEDIUM, ReasoningEffort.HIGH, ReasoningEffort.XHIGH])
async def test_with_effort_levels_false_a_level_sends_no_field(effort: ReasoningEffort) -> None:
    client, fake = make(dialect=replace(EndpointDialect.OLLAMA, effort_levels=False))
    await streamed(client, ChatOptions(reasoning_effort=effort))
    assert "reasoning_effort" not in fake.requests[0].json()


async def test_off_sends_none_low_where_the_model_thinks_anyway_and_has_levels_and_nothing_where_it_has_none() -> None:
    async def off(dialect: EndpointDialect) -> object:
        client, fake = make(dialect=dialect)
        await streamed(client, ChatOptions(reasoning_effort=ReasoningEffort.NONE))
        return effort_of(fake.requests[0])

    assert await off(EndpointDialect.OLLAMA) == "none"
    assert await off(replace(EndpointDialect.OLLAMA, effort_levels=False)) == "none"  # qwen3:8b stops
    assert await off(replace(EndpointDialect.OLLAMA, thinks_when_off=True)) == "low"  # gpt-oss
    assert await off(replace(EndpointDialect.OLLAMA, thinks_when_off=True, effort_levels=False)) is None  # qwen3:4b


async def test_streamed_the_refused_level_is_sent_once_more_without_the_field_and_never_again() -> None:
    client, fake = make(dialect=EndpointDialect.OLLAMA)
    fake.intercept = lambda r: no_levels() if r.url.path.endswith("/chat/completions") and effort_of(r) is not None else None
    fake.answers.extend([OpenAiFake.text("391"), OpenAiFake.text("392")])

    assert (await streamed(client, ChatOptions(reasoning_effort=ReasoningEffort.HIGH)))[0] == "391"
    assert [effort_of(r) for r in chats_of(fake)] == ["high", None]
    assert client.effort_levels_refused is True

    assert (await streamed(client, ChatOptions(reasoning_effort=ReasoningEffort.LOW)))[0] == "392"
    assert [effort_of(r) for r in chats_of(fake)] == ["high", None, None]


async def test_whole_answers_too() -> None:
    client, fake = make(dialect=EndpointDialect.OLLAMA)
    fake.intercept = lambda r: no_levels() if r.url.path.endswith("/chat/completions") and effort_of(r) is not None else None
    fake.answers.append(OpenAiFake.text("391"))
    assert (await client.complete(HI, ChatOptions(reasoning_effort=ReasoningEffort.MEDIUM))).text == "391"
    assert [effort_of(r) for r in chats_of(fake)] == ["medium", None]
    assert client.effort_levels_refused is True


async def test_a_level_is_not_sent_again_where_the_request_would_not_change_nor_after_another_400() -> None:
    off, off_fake = make(dialect=EndpointDialect.OLLAMA)
    off_fake.intercept = lambda _: no_levels()  # Off sends none, which is the same without levels
    error = await failure(lambda: streamed(off, ChatOptions(reasoning_effort=ReasoningEffort.NONE)))
    assert isinstance(error, FadenstackApiError)
    assert error.status == 400
    assert len(chats_of(off_fake)) == 1
    assert off.effort_levels_refused is False

    other, other_fake = make(dialect=EndpointDialect.OLLAMA)
    other_fake.intercept = lambda _: OpenAiFake.error(400, {"error": {"message": "invalid request"}})
    error = await failure(lambda: streamed(other, ChatOptions(reasoning_effort=ReasoningEffort.LOW)))
    assert isinstance(error, FadenstackApiError)
    assert error.status == 400
    assert len(chats_of(other_fake)) == 1
    assert other.effort_levels_refused is False


async def test_a_second_refusal_after_the_retry_is_the_error() -> None:
    client, fake = make(dialect=EndpointDialect.OLLAMA)
    fake.intercept = lambda _: no_levels()
    error = await failure(lambda: streamed(client, ChatOptions(reasoning_effort=ReasoningEffort.LOW)))
    assert isinstance(error, FadenstackApiError)
    assert error.status == 400
    assert len(chats_of(fake)) == 2


# ---- the transport rules ----


@pytest.mark.parametrize("base_url", ["http://127.0.0.1:1234/v1", "http://localhost:11434/v1", "http://[::1]:8000/v1"])
async def test_a_key_goes_over_plain_http_to_this_computer(base_url: str) -> None:
    client, fake = make(base_url, key=StaticTokenProvider("k-123"))

    text, _ = await streamed(client)

    assert text == "Hello."
    assert len(fake.requests) == 1
    assert fake.requests[0].header("authorization") == "Bearer k-123"


@pytest.mark.parametrize(
    ("base_url", "lan"),
    [
        ("http://192.168.1.20:8000/v1", False),
        ("http://192.168.1.20:8000/v1", True),
        ("http://nas.local/v1", False),
        ("http://nas.local/v1", True),
        ("http://nas/v1", True),
        ("http://203.0.113.5/v1", True),
        ("http://api.example.test/v1", False),
        ("http://app.localhost:8000/v1", False),
        ("http://127.0.0.2:8000/v1", False),
        ("http://[::ffff:127.0.0.1]:8000/v1", False),
    ],
)
async def test_a_key_to_anywhere_but_this_computer_is_refused_before_any_request(base_url: str, lan: bool) -> None:
    client, fake = make(base_url, key=StaticTokenProvider("k-123"), lan=lan)

    e = await failure(lambda: streamed(client))

    assert isinstance(e, EndpointPlainHttpRefusedError)
    assert e.reason == "keyOverPlainHttp"
    assert len(fake.requests) == 0


@pytest.mark.parametrize("resolves_to", [["10.0.0.5"], ["127.0.0.1", "192.168.1.9"]])
async def test_a_key_to_a_name_that_resolves_beyond_this_computer_is_refused(resolves_to: list[str]) -> None:
    # .NET: A_key_to_a_name_that_resolves_beyond_this_computer_is_refused. A key's host is decided by how it is written here, so
    # the name is refused whatever it resolves to; the resolver is never asked.
    client, fake = make(
        "http://llm.lan:8000/v1", key=StaticTokenProvider("k"), lan=True, resolve=resolving({"llm.lan": resolves_to})
    )

    e = await failure(lambda: streamed(client))

    assert isinstance(e, EndpointPlainHttpRefusedError)
    assert e.reason == "keyOverPlainHttp"
    assert len(fake.requests) == 0


@pytest.mark.parametrize("base_url", ["http://127.0.0.1:1234/v1", "http://localhost:11434/v1", "http://[::1]:8000/v1"])
async def test_the_policys_plain_http_forbidden_stops_even_a_key_to_this_computer(base_url: str) -> None:
    client, fake = make(base_url, key=StaticTokenProvider("k-123"), forbidden=True)

    e = await failure(lambda: streamed(client))

    assert isinstance(e, EndpointPlainHttpRefusedError)
    assert e.reason == "forbiddenByPolicy"
    assert len(fake.requests) == 0


@pytest.mark.parametrize(
    ("base_url", "lan", "reason"),
    [
        ("http://192.168.1.20:8000/v1", False, "noOptIn"),
        ("http://10.0.0.5/v1", False, "noOptIn"),
        ("http://[fd00::5]:8000/v1", False, "noOptIn"),
        ("http://203.0.113.5/v1", True, "notLocal"),
        ("http://100.64.0.1/v1", True, "notLocal"),
    ],
)
async def test_plain_http_beyond_this_device_needs_the_opt_in_and_a_private_address(
    base_url: str, lan: bool, reason: PlainHttpRefusal
) -> None:
    client, fake = make(base_url, lan=lan)

    e = await failure(lambda: streamed(client))

    assert isinstance(e, EndpointPlainHttpRefusedError)
    assert e.reason == reason
    assert len(fake.requests) == 0


@pytest.mark.parametrize(
    ("base_url", "lan"),
    [
        ("http://localhost:11434/v1", False),
        ("http://127.0.0.1:1234/v1", False),
        ("http://[::1]:8000/v1", False),
        ("http://192.168.1.20:8000/v1", True),
        ("http://169.254.10.1:8000/v1", True),
    ],
)
async def test_plain_http_to_this_device_or_with_the_opt_in_to_the_lan_is_sent(base_url: str, lan: bool) -> None:
    client, fake = make(base_url, lan=lan)

    text, _ = await streamed(client)

    assert text == "Hello."
    assert len(fake.requests) == 1


async def test_a_redirect_to_another_origin_is_refused_and_the_key_never_follows() -> None:
    client, fake = make("https://api.example.test/v1", key=StaticTokenProvider("k-123"))
    fake.intercept = lambda r: (
        OpenAiFake.redirect(307, "https://evil.example/v1/chat/completions") if r.url.host == "api.example.test" else None
    )

    e = await failure(lambda: streamed(client))

    assert isinstance(e, FadenstackApiError)
    assert e.code == "redirect"
    assert "evil.example" in str(e)
    assert not any(r.url.host == "evil.example" for r in fake.requests)


@pytest.mark.parametrize(
    "location",
    [
        "http://api.example.test/v1/chat/completions",  # https to http is another origin
        "https://api.example.test:8443/v1/chat/completions",
    ],
)
async def test_a_redirect_to_another_scheme_or_port_is_another_origin(location: str) -> None:
    client, fake = make("https://api.example.test/v1", key=StaticTokenProvider("k-123"))
    fake.intercept = lambda r: (
        OpenAiFake.redirect(308, location) if str(r.url) == "https://api.example.test/v1/chat/completions" else None
    )

    with pytest.raises(FadenstackApiError):
        await streamed(client)

    assert len(fake.requests) == 1


async def test_a_redirect_on_the_same_origin_is_followed_with_the_body_and_the_key() -> None:
    client, fake = make("https://api.example.test/v1", key=StaticTokenProvider("k-123"))
    fake.intercept = lambda r: OpenAiFake.redirect(307, "/v2/chat/completions") if r.url.path == "/v1/chat/completions" else None

    text, _ = await streamed(client)

    assert text == "Hello."
    assert len(fake.requests) == 2
    assert fake.requests[1].header("authorization") == "Bearer k-123"
    assert fake.requests[1].body == fake.requests[0].body


async def test_redirects_go_round_at_most_three_times() -> None:
    client, fake = make("https://api.example.test/v1")
    hops: list[int] = []

    def hop(_: OpenAiFakeRequest) -> httpx2.Response:
        hops.append(1)
        return OpenAiFake.redirect(307, f"/hop{len(hops)}/chat/completions")

    fake.intercept = hop

    e = await failure(lambda: streamed(client))

    assert isinstance(e, FadenstackApiError)
    assert e.code == "redirect"
    assert len(fake.requests) == 4


@pytest.mark.parametrize(
    ("base_url", "lan", "outcome"),
    [
        ("http://nas.local:8000/v1", False, "noOptIn"),
        ("http://nas.local:8000/v1", True, "sent"),
        ("http://workstation:8000/v1", False, "noOptIn"),
        ("http://workstation:8000/v1", True, "sent"),
        ("http://gpu.lan/v1", True, "sent"),
        ("http://gpu.home.arpa/v1", True, "sent"),
        ("http://gpu.corp.internal/v1", True, "sent"),
        ("http://api.example.com/v1", True, "notLocal"),
        ("http://api.example.com/v1", False, "notLocal"),
        ("http://notlocal.example.org.evil.com/v1", True, "notLocal"),
        ("http://chat.localhost:3000/v1", False, "sent"),
        ("http://localhost./v1", False, "sent"),
    ],
)
async def test_a_host_name_over_plain_http_is_decided_by_the_addresses_it_resolves_to(
    base_url: str, lan: bool, outcome: str
) -> None:
    client, fake = make(base_url, lan=lan, resolve=resolving(NAMES))

    if outcome == "sent":
        assert (await streamed(client))[0] == "Hello."
        assert len(fake.requests) == 1
    else:
        e = await failure(lambda: streamed(client))
        assert isinstance(e, EndpointPlainHttpRefusedError)
        assert e.reason == outcome
        assert len(fake.requests) == 0


@pytest.mark.parametrize(
    ("resolves_to", "lan", "outcome"),
    [
        (["127.0.0.1"], False, "sent"),  # the name points at this computer
        (["::1", "127.0.0.1"], False, "sent"),
        (["127.0.0.1", "192.168.1.9"], False, "noOptIn"),  # the widest scope of its addresses
        (["127.0.0.1", "192.168.1.9"], True, "sent"),
        (["10.0.0.5", "8.8.8.8"], True, "notLocal"),  # one public address makes the name public
        ([], True, "notLocal"),  # it resolves to nothing
        (None, True, "notLocal"),  # it does not resolve
    ],
)
async def test_a_name_takes_the_widest_scope_of_its_addresses_and_an_unresolved_name_is_public(
    resolves_to: list[str] | None, lan: bool, outcome: str
) -> None:
    table = {} if resolves_to is None else {"model-box": resolves_to}
    client, fake = make("http://model-box:8000/v1", lan=lan, resolve=resolving(table))

    if outcome == "sent":
        assert (await streamed(client))[0] == "Hello."
        assert len(fake.requests) == 1
    else:
        e = await failure(lambda: streamed(client))
        assert isinstance(e, EndpointPlainHttpRefusedError)
        assert e.reason == outcome
        assert len(fake.requests) == 0


async def test_the_policy_forbids_plain_http_to_a_name_in_the_local_network_even_with_the_opt_in() -> None:
    client, fake = make("http://nas.local:8000/v1", lan=True, forbidden=True, resolve=resolving(NAMES))

    e = await failure(lambda: streamed(client))

    assert isinstance(e, EndpointPlainHttpRefusedError)
    assert e.reason == "forbiddenByPolicy"
    assert len(fake.requests) == 0


# ---- the errors ----


@pytest.mark.parametrize(
    ("status", "body", "error_type"),
    [
        (401, {"error": {"message": "Incorrect API key provided", "code": "invalid_api_key"}}, EndpointKeyRejectedError),
        (403, {"error": {"message": "Key not allowed", "code": "forbidden"}}, EndpointKeyRejectedError),
        (404, {"error": {"message": "The model `gpt-9` does not exist", "code": "model_not_found"}}, EndpointModelNotFoundError),
        (404, {"error": 'model "qwen9" not found, try pulling it first'}, EndpointModelNotFoundError),
        (404, "404 page not found", EndpointNotCompatibleError),
        (405, "Method Not Allowed", EndpointNotCompatibleError),
        (
            400,
            {"error": {"message": "This model's maximum context length is 4096 tokens.", "code": "context_length_exceeded"}},
            EndpointContextLengthError,
        ),
        (
            400,
            {"object": "error", "message": "the request exceeds the available context size", "type": "exceed_context_size_error"},
            EndpointContextLengthError,
        ),
        (500, {"error": {"message": "boom"}}, FadenstackApiError),
    ],
)
async def test_each_error_maps_to_its_type(status: int, body: object, error_type: type[FadenstackApiError]) -> None:
    client, fake = make("https://api.example.test/v1", key=StaticTokenProvider("k-123"))
    fake.intercept = lambda _: OpenAiFake.error(status, body)

    e = await failure(lambda: streamed(client))

    assert isinstance(e, error_type)
    if error_type is FadenstackApiError:
        assert type(e) is FadenstackApiError  # exactly the plain one
    assert isinstance(e, FadenstackApiError)
    assert e.status == status
    assert "k-123" not in str(e)


async def test_a_403_without_a_key_is_the_origin_refused() -> None:
    client, fake = make()
    fake.intercept = lambda _: OpenAiFake.error(403, "")

    with pytest.raises(EndpointOriginRefusedError):
        await streamed(client)


async def test_a_429_is_the_rate_limit_with_its_retry_after() -> None:
    client, fake = make("https://api.example.test/v1", key=StaticTokenProvider("k"))
    fake.intercept = lambda _: OpenAiFake.error(
        429, {"error": {"message": "slow down", "code": "rate_limit_exceeded"}}, {"Retry-After": "7"}
    )

    e = await failure(lambda: streamed(client))

    assert isinstance(e, FadenstackRateLimitedError)
    assert e.retry_after == timedelta(seconds=7)
    assert e.code == "rate_limit_exceeded"


async def test_a_401_is_tried_once_more_only_with_a_new_key() -> None:
    class Rotating:
        key = "old"

        async def get_access_token(self) -> str:
            return self.key

        async def invalidate(self, rejected_token: str) -> None:
            self.key = "new"

    client, fake = make("https://api.example.test/v1", key=Rotating())
    fake.intercept = lambda r: (
        OpenAiFake.error(401, {"error": {"message": "expired"}}) if r.header("authorization") == "Bearer old" else None
    )

    text, _ = await streamed(client)
    assert text == "Hello."
    assert len(fake.requests) == 2

    same_client, same_fake = make("https://api.example.test/v1", key=StaticTokenProvider("same"))
    same_fake.intercept = lambda _: OpenAiFake.error(401, {"error": {"message": "bad key"}})
    with pytest.raises(EndpointKeyRejectedError):
        await streamed(same_client)
    assert len(same_fake.requests) == 1


def refused_connection(_: OpenAiFakeRequest) -> httpx2.Response:
    try:
        raise ConnectionRefusedError("connect ECONNREFUSED")
    except ConnectionRefusedError as cause:
        raise httpx2.ConnectError("All connection attempts failed") from cause


def untrusted_certificate(_: OpenAiFakeRequest) -> httpx2.Response:
    try:
        raise ssl.SSLCertVerificationError(1, "unable to verify the first certificate")
    except ssl.SSLCertVerificationError as cause:
        raise httpx2.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed") from cause


async def test_nothing_answering_is_unreachable_and_a_bad_certificate_says_so() -> None:
    down, down_fake = make("https://api.example.test/v1")
    down_fake.intercept = refused_connection
    tls, tls_fake = make("https://api.example.test/v1")
    tls_fake.intercept = untrusted_certificate

    with pytest.raises(EndpointUnreachableError):
        await streamed(down)
    with pytest.raises(ServerCertificateError):
        await streamed(tls)


async def test_an_error_of_the_apps_own_transport_is_not_the_endpoint_unreachable() -> None:
    guarded, guarded_fake = make("https://api.example.test/v1")
    refused = Exception("Access to this source ended.")

    def refuse(_: OpenAiFakeRequest) -> httpx2.Response:
        raise refused

    guarded_fake.intercept = refuse

    error = await failure(lambda: streamed(guarded))

    assert isinstance(error, FadenstackError)
    assert not isinstance(error, FadenstackUnreachableError)
    assert error.__cause__ is refused


async def test_an_answer_that_is_no_chat_completion_is_not_compatible() -> None:
    client, fake = make()
    fake.intercept = lambda _: httpx2.Response(200, content=b"<html>router login</html>", headers={"content-type": "text/html"})

    with pytest.raises(EndpointNotCompatibleError):
        await client.complete(HI)


async def test_an_endpoint_that_does_not_answer_in_time_is_unreachable() -> None:
    fake = OpenAiFake()

    async def silent(_: OpenAiFakeRequest) -> httpx2.Response | None:
        await asyncio.sleep(30)
        return None

    fake.intercept = silent
    client = DirectChatClient(
        ModelEndpoint(
            base_url="https://api.example.test/v1", model="m", transport=fake.transport, timeout=timedelta(milliseconds=600)
        )
    )

    e = await failure(lambda: client.complete(HI))

    assert isinstance(e, EndpointUnreachableError)
    assert str(e) == "The endpoint did not answer within 1 s."


def test_an_idle_timeout_that_is_not_positive_is_refused() -> None:
    with pytest.raises(ValueError, match=r"stream_idle_timeout must be positive, or None\."):
        DirectChatClient(ModelEndpoint(base_url="https://api.example.test/v1", stream_idle_timeout=timedelta(0)))


async def test_a_client_made_from_an_endpoint_closes_its_own_connections_and_leaves_the_apps_transport_open() -> None:
    client, fake = make("https://api.example.test/v1")
    async with client:
        await streamed(client)
    assert len(fake.requests) == 1
    await streamed(client)  # a closed client opens a new connection on the next request, as the gateway's does
    assert len(fake.requests) == 2


# ---- the watermark as an answer reports it (F03 item 8, F10) ----


@pytest.mark.parametrize("name", ["vllm", "sglang", "ollama"])
async def test_a_request_for_text_people_read_never_switches_the_watermark_off(name: str) -> None:
    # .NET: A_request_for_text_people_read_never_switches_the_watermark_off. Here the app's extras cannot reach the wire at all.
    client, fake = make("https://api.example.test/v1", dialect=EndpointDialect.named(name), key=StaticTokenProvider("k"))
    options = ChatOptions(extra={"watermarking": False, "watermark": {"enabled": False}})

    await streamed(client, options)

    body = fake.requests[0].json()
    assert "watermarking" not in body
    if name == "sglang":
        assert body["watermark"] == {"enabled": True}
    else:
        assert "watermark" not in body


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("vllm", {"watermarking": False}),
        ("sglang", {"watermark": {"enabled": False}}),
        ("ollama", {}),
    ],
)
async def test_an_answer_nobody_reads_may_go_without_the_watermark_where_the_server_has_the_switch(
    name: str, expected: dict[str, object]
) -> None:
    client, fake = make("https://api.example.test/v1", dialect=EndpointDialect.named(name), key=StaticTokenProvider("k"))

    _, updates = await streamed(client, ChatOptions(unread=True))

    body = fake.requests[0].json()
    for field, value in expected.items():
        assert body[field] == value
    if name == "ollama":
        assert "watermarking" not in body
        assert "watermark" not in body
    assert "unread" not in body
    last = updates[-1]
    assert isinstance(last, EndpointMarkingUpdate)
    assert last.marking.requested is False


async def test_only_exactly_true_is_unread_anything_else_keeps_the_watermark() -> None:
    client, fake = make("https://api.example.test/v1", dialect=EndpointDialect.VLLM, key=StaticTokenProvider("k"))
    await streamed(client, ChatOptions(unread=cast("bool", "true")))
    await streamed(client, ChatOptions(unread=False))
    await streamed(client, ChatOptions())
    for request in fake.requests:
        assert "watermarking" not in request.json()


def test_the_dialects_switch_offs_are_the_dotnet_names() -> None:
    assert EndpointDialect.VLLM.watermark_switch_off == "WatermarkingFalse"
    assert EndpointDialect.SGLANG.watermark_switch_off == "WatermarkEnabledFalse"
    assert EndpointDialect.OLLAMA.watermark_switch_off == "None"
    assert EndpointDialect.OPEN_AI_COMPATIBLE.watermark_switch_off == "None"


def test_the_status_and_the_server_come_from_the_sourced_table_by_host_and_dialect_with_no_request() -> None:
    def status(base_url: str, dialect: EndpointDialect) -> str:
        return EndpointCheck.watermark_of(ModelEndpoint(base_url=base_url, model="m", dialect=dialect)).status

    assert status("http://localhost:11434/v1", EndpointDialect.OLLAMA) == "Never"
    assert status("https://api.anthropic.com/v1", EndpointDialect.OPEN_AI_COMPATIBLE) == "Marks"
    assert status("https://api.x.ai/v1", EndpointDialect.OPEN_AI_COMPATIBLE) == "IfAccountEnabled"
    assert status("http://localhost:8000/v1", EndpointDialect.VLLM) == "IfOperatorConfigured"
    assert EndpointCheck.server_of(ModelEndpoint(base_url="https://api.anthropic.com/v1", model="m")) == "Anthropic"
    assert (
        EndpointCheck.server_of(ModelEndpoint(base_url="http://localhost:8000/v1", model="m", dialect=EndpointDialect.VLLM))
        == "Vllm"
    )
    assert EndpointCheck.server_of(ModelEndpoint(base_url="https://llm.example/v1", model="m")) == "Unknown"
    sglang = ModelEndpoint(base_url="http://localhost:30000/v1", model="m", dialect=EndpointDialect.SGLANG)
    assert EndpointCheck.watermark_of(sglang).requested is True


@pytest.mark.parametrize(("header", "confirmed"), [("true", True), ("false", False), (None, None)])
async def test_the_x_watermark_header_is_read_per_answer(header: str | None, confirmed: bool | None) -> None:
    client, fake = make("https://api.example.test/v1")
    if header is not None:
        fake.chat_headers["x-watermark"] = header

    _, updates = await streamed(client, ChatOptions(temperature=0))
    last = updates[-1]
    whole = await client.complete(HI, ChatOptions(extra={"top_k": 1}))

    assert isinstance(last, EndpointMarkingUpdate)
    assert last.marking.confirmed is confirmed
    assert last.marking.deterministic is True
    assert last.marking.requested is False
    assert whole.endpoint_marking is not None
    assert whole.endpoint_marking.confirmed is confirmed
    assert whole.endpoint_marking.deterministic is True  # top_k 1
