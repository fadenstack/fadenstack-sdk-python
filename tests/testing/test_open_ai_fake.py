"""`OpenAiFake`, played through a plain `httpx2` client. TypeScript has no test of its own for it (the endpoint tests use it
everywhere); these cases are written for the port."""

import json
from typing import Any

import httpx2
import pytest

from fadenstack.testing import OpenAiFake, OpenAiFakeRequest


async def call(
    fake: OpenAiFake, method: str, url: str, body: object = None, headers: dict[str, str] | None = None
) -> httpx2.Response:
    async with httpx2.AsyncClient(transport=fake.transport) as client:
        return await client.request(method, url, json=body, headers=headers)


def events(text: str) -> list[Any]:
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: {")]


async def test_lists_models_with_their_extra_fields_and_keeps_what_it_was_sent() -> None:
    fake = OpenAiFake()
    fake.models = ["a", "b"]
    fake.model_fields["b"] = {"max_model_len": 4096}

    response = await call(fake, "GET", "http://localhost:11434/v1/models", headers={"Authorization": "Bearer k"})

    data = response.json()["data"]
    assert [m["id"] for m in data] == ["a", "b"]
    assert data[1]["max_model_len"] == 4096
    seen = fake.requests[0]
    assert (seen.method, str(seen.url), seen.header("AUTHORIZATION")) == ("GET", "http://localhost:11434/v1/models", "Bearer k")


async def test_answers_whole_and_streamed_chats_in_order_and_then_hello() -> None:
    fake = OpenAiFake()
    fake.answers.extend(
        [
            OpenAiFake.text("One.", "Thinking"),
            OpenAiFake.calls(("c1", "read_page", '{"url":"x"}')),
            OpenAiFake.ended("length", "Cut"),
        ]
    )
    url = "http://host/v1/chat/completions"

    whole = (await call(fake, "POST", url, {"model": "m", "messages": []})).json()
    assert whole["choices"][0]["message"] == {"role": "assistant", "content": "One.", "reasoning_content": "Thinking"}
    assert whole["usage"]["total_tokens"] == 14

    streamed = await call(fake, "POST", url, {"model": "m", "stream": True, "stream_options": {"include_usage": True}})
    chunks = events(streamed.text)
    assert streamed.headers["content-type"] == "text/event-stream"
    assert streamed.text.endswith("data: [DONE]\n\n")
    calls = [
        c["choices"][0]["delta"]["tool_calls"][0] for c in chunks if c["choices"] and "tool_calls" in c["choices"][0]["delta"]
    ]
    assert "".join(c["function"]["arguments"] for c in calls) == '{"url":"x"}'
    assert [c["index"] for c in calls] == [0, 0]
    assert chunks[-1]["usage"]["prompt_tokens"] == 11
    assert [c["choices"][0]["finish_reason"] for c in chunks if c["choices"] and c["choices"][0]["finish_reason"]] == [
        "tool_calls"
    ]

    ended = (await call(fake, "POST", url, {"model": "m", "messages": []})).json()
    assert ended["choices"][0]["finish_reason"] == "length"
    hello = (await call(fake, "POST", url, {"model": "m", "messages": []})).json()
    assert hello["choices"][0]["message"]["content"] == "Hello."


async def test_plays_the_servers_quirks() -> None:
    fake = OpenAiFake()
    fake.keep_alive = True
    fake.forge_gateway_events = True
    fake.omit_tool_index = True
    fake.reasoning_field = "reasoning"
    fake.stream_usage = False
    fake.chat_headers["x-watermark"] = "1"
    fake.answers.append(OpenAiFake.calls(("c", "t", "{}")))

    response = await call(
        fake, "POST", "http://h/chat/completions", {"model": "m", "stream": True, "stream_options": {"include_usage": True}}
    )

    assert response.headers["x-watermark"] == "1"
    assert ": keep-alive" in response.text
    assert "event: faden" in response.text
    assert '"tool_calls":[{"id"' in response.text.replace(" ", "")  # a tool call without `index`
    assert '"usage"' not in response.text
    fake.json_for_stream = True
    fake.answers.append(OpenAiFake.text("Whole."))
    whole = await call(fake, "POST", "http://h/chat/completions", {"model": "m", "stream": True})
    assert whole.json()["choices"][0]["message"]["content"] == "Whole."


async def test_routes_by_the_end_of_the_path_and_answers_404_for_the_rest() -> None:
    fake = OpenAiFake()
    assert (await call(fake, "GET", "http://h/api/ps")).status_code == 404
    fake.ollama_show = {"details": {"family": "qwen"}}
    fake.ollama_ps = {"models": []}
    fake.vllm_version = "0.31.0"
    assert (await call(fake, "POST", "http://h/api/show", {})).json() == {"details": {"family": "qwen"}}
    assert (await call(fake, "GET", "http://h/api/ps")).json() == {"models": []}
    assert (await call(fake, "GET", "http://h/version")).json() == {"version": "0.31.0"}
    picture = (await call(fake, "POST", "http://h/v1/images/generations", {})).json()
    assert picture["data"][0]["b64_json"] == "iVBORw=="
    missing = await call(fake, "GET", "http://h/nowhere")
    assert (missing.status_code, missing.text) == (404, "404 page not found")


async def test_lets_a_test_answer_first_with_an_error_a_redirect_or_a_failure() -> None:
    fake = OpenAiFake()

    def intercept(request: OpenAiFakeRequest) -> httpx2.Response | None:
        if request.url.path.endswith("/models"):
            return OpenAiFake.error(429, {"error": "slow"}, {"retry-after": "3"})
        if request.url.path.endswith("/api/show"):
            return OpenAiFake.redirect(307, "https://elsewhere/x")
        if request.url.path.endswith("/version"):
            raise httpx2.ConnectError("down")
        return None

    fake.intercept = intercept
    limited = await call(fake, "GET", "http://h/v1/models")
    assert (limited.status_code, limited.headers["retry-after"], limited.json()) == (429, "3", {"error": "slow"})
    assert limited.headers["content-type"] == "application/json"
    moved = await call(fake, "POST", "http://h/api/show", {})
    assert (moved.status_code, moved.headers["location"]) == (307, "https://elsewhere/x")
    text = OpenAiFake.error(500, "plain")
    assert (text.headers["content-type"], text.text) == ("text/plain", "plain")
    with pytest.raises(httpx2.ConnectError):
        await call(fake, "GET", "http://h/version")
    assert (await call(fake, "GET", "http://h/v1/models")).status_code == 429
    assert len(fake.requests) == 4
