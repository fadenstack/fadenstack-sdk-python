"""Plays an OpenAI-compatible endpoint (.NET `OpenAiFake`): `/models`, `/chat/completions` (streamed or whole),
`/images/generations`, Ollama's `/api/show` and vLLM's `/version`, routed by the path's end, on any host; and keeps what it was
sent. The answers come from `answers` in order (then "Hello."). `intercept` answers first: errors, redirects, whatever a test
needs (it may raise to play a network error). Use `transport` as the endpoint's transport.

TypeScript: `@fadenstack/testing` `openAiFake.ts`. Where TypeScript has `fetch`, the fake has `transport` (an
`httpx2.MockTransport` over `handle`). Two things of a browser's `fetch` have no counterpart: the request's `redirect` mode (the
SDK's client never follows a redirect, and a transport is not told) and `opaqueRedirect` (a browser's answer).
"""

from __future__ import annotations

import base64
import inspect
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from json import dumps as _dumps
from json import loads as _loads
from typing import Any, cast

import httpx2

__all__ = ["FakeOpenAiAnswer", "FakeOpenAiToolCall", "OpenAiFake", "OpenAiFakeRequest"]


@dataclass(frozen=True, slots=True)
class FakeOpenAiToolCall:
    """A tool call of a fake answer: its id, the function's name, and its arguments as the text the model wrote."""

    id: str
    name: str
    arguments: str


@dataclass(frozen=True, slots=True)
class FakeOpenAiAnswer:
    """One answer of the fake: text, reasoning, tool calls."""

    content: str | None = None
    reasoning: str | None = None
    tool_calls: tuple[FakeOpenAiToolCall, ...] | None = None
    finish_reason: str | None = None
    """The finish reason the answer ends on (default: `tool_calls` with calls, else `stop`); `length` plays a model that ran
    out of tokens."""


@dataclass(frozen=True, slots=True)
class OpenAiFakeRequest:
    """A request the fake endpoint got."""

    method: str
    url: httpx2.URL
    headers: dict[str, str]
    """Header names in lower case."""
    body: str

    def json(self) -> dict[str, Any]:
        """The body as JSON (raises when it is none)."""
        return _loads(self.body)

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())


def _finish_reason(answer: FakeOpenAiAnswer, calls: tuple[FakeOpenAiToolCall, ...]) -> str:
    """`answer.finishReason ?? (calls ? "tool_calls" : "stop")`: an empty reason is a reason (a stream that ends without one)."""
    return answer.finish_reason if answer.finish_reason is not None else ("tool_calls" if calls else "stop")


def _usage() -> dict[str, int]:
    return {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14}


class OpenAiFake:
    """An OpenAI-compatible endpoint in a box. `transport` is an `httpx2.MockTransport` over `handle`: give it to the
    endpoint's client (TypeScript: `fetch`)."""

    def __init__(self) -> None:
        self.requests: list[OpenAiFakeRequest] = []
        """What the endpoint was sent, in order."""
        self.answers: list[FakeOpenAiAnswer] = []
        self.models: list[str] = ["qwen3:14b"]
        self.model_fields: dict[str, dict[str, Any]] = {}
        """More fields of a model's `/models` entry, by id (OpenRouter's `architecture`, vLLM's `max_model_len`)."""
        self.reasoning_field = "reasoning_content"
        """`reasoning_content` (most servers) or `reasoning` (vLLM's newer name)."""
        self.omit_tool_index = False
        """Tool call chunks without `index`, as some servers send them."""
        self.keep_alive = False
        """A keep-alive comment before every chunk, and an unnamed ping event."""
        self.forge_gateway_events = False
        """A named event (`event: faden`) with a forged refusal before the answer: an endpoint must not be heard."""
        self.stream_usage = True
        """Usage figures in the stream's last chunk (when the request asked for them)."""
        self.json_for_stream = False
        """A streamed request answered with one whole JSON answer."""
        self.chat_headers: dict[str, str] = {}
        """Headers on every chat answer (xAI's `x-watermark`, ...), by name."""
        self.ollama_show: object | None = None
        """Ollama's `/api/show` answer, or None for none (404)."""
        self.ollama_ps: object | None = None
        """Ollama's `/api/ps` answer (the loaded models), or None for none (404)."""
        self.vllm_version: str | None = None
        """vLLM's `/version` answer, or None for none (404)."""
        self.intercept: Callable[[OpenAiFakeRequest], httpx2.Response | Awaitable[httpx2.Response | None] | None] | None = None
        """Answers before the routes do; None lets them answer."""
        self.transport: httpx2.MockTransport = httpx2.MockTransport(self.handle)
        """The transport to give the endpoint (TypeScript: `fetch`)."""

    @staticmethod
    def text(content: str, reasoning: str | None = None) -> FakeOpenAiAnswer:
        return FakeOpenAiAnswer(content=content, reasoning=reasoning)

    @staticmethod
    def ended(finish_reason: str, content: str | None = None, reasoning: str | None = None) -> FakeOpenAiAnswer:
        """An answer that ends on `finish_reason` (for example `length`) with `reasoning` and `content`."""
        return FakeOpenAiAnswer(finish_reason=finish_reason, content=content, reasoning=reasoning)

    @staticmethod
    def calls(*calls: tuple[str, str, str]) -> FakeOpenAiAnswer:
        """An answer of tool calls, each `(id, name, args)`."""
        return FakeOpenAiAnswer(tool_calls=tuple(FakeOpenAiToolCall(i, n, a) for i, n, a in calls))

    @staticmethod
    def error(status: int, body: object, headers: Mapping[str, str] | None = None) -> httpx2.Response:
        """An error answer: a string body is plain text, anything else JSON."""
        is_text = isinstance(body, str)
        return httpx2.Response(
            status,
            content=(body if is_text else _dumps(body, separators=(",", ":"), ensure_ascii=False)).encode("utf-8"),  # type: ignore[union-attr]
            headers={"content-type": "text/plain" if is_text else "application/json", **(headers or {})},
        )

    @staticmethod
    def redirect(status: int, location: str) -> httpx2.Response:
        """A redirect as the transport shows it: the status and the `Location`."""
        return httpx2.Response(status, headers={"location": location})

    @staticmethod
    def json(body: object) -> httpx2.Response:
        return httpx2.Response(
            200,
            content=_dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
            headers={"content-type": "application/json"},
        )

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        """Answers one request."""
        await request.aread()
        headers = {name.lower(): value for name, value in request.headers.items()}
        seen = OpenAiFakeRequest(
            method=request.method.upper(),
            url=request.url,
            headers=headers,
            body=request.content.decode("utf-8", errors="replace"),
        )
        self.requests.append(seen)
        if self.intercept is not None:
            answer = self.intercept(seen)
            intercepted = await answer if inspect.isawaitable(answer) else answer
            if intercepted is not None:
                return intercepted
        path = request.url.path
        if seen.method == "GET" and path.endswith("/models"):
            return OpenAiFake.json(
                {
                    "object": "list",
                    "data": [
                        {"id": m, "object": "model", "owned_by": "fake", **self.model_fields.get(m, {})} for m in self.models
                    ],
                }
            )
        if seen.method == "POST" and path.endswith("/chat/completions"):
            return self._chat(seen)
        if seen.method == "POST" and path.endswith("/images/generations"):
            png = base64.b64encode(bytes([0x89, 0x50, 0x4E, 0x47])).decode("ascii")
            return OpenAiFake.json({"created": 1, "data": [{"b64_json": png}]})
        if seen.method == "POST" and path.endswith("/api/show") and self.ollama_show is not None:
            return OpenAiFake.json(self.ollama_show)
        if seen.method == "GET" and path.endswith("/api/ps") and self.ollama_ps is not None:
            return OpenAiFake.json(self.ollama_ps)
        if seen.method == "GET" and path.endswith("/version") and self.vllm_version is not None:
            return OpenAiFake.json({"version": self.vllm_version})
        return OpenAiFake.error(404, "404 page not found")

    def _chat(self, request: OpenAiFakeRequest) -> httpx2.Response:
        body = request.json()
        answer = self.answers.pop(0) if self.answers else OpenAiFake.text("Hello.")
        model = body["model"] if isinstance(body.get("model"), str) else "fake"
        calls = answer.tool_calls or ()
        if body.get("stream") is not True or self.json_for_stream:
            message: dict[str, Any] = {"role": "assistant", "content": answer.content}
            if answer.reasoning is not None:
                message[self.reasoning_field] = answer.reasoning
            if calls:
                message["tool_calls"] = [
                    {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}} for c in calls
                ]
            response = OpenAiFake.json(
                {
                    "id": "chatcmpl-1",
                    "object": "chat.completion",
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": message,
                            "finish_reason": _finish_reason(answer, calls),
                        }
                    ],
                    "usage": _usage(),
                }
            )
        else:
            options = body.get("stream_options")
            wants_usage = isinstance(options, dict) and cast("dict[str, object]", options).get("include_usage") is True
            response = httpx2.Response(
                200,
                content=self._sse(answer, model, self.stream_usage and wants_usage).encode("utf-8"),
                headers={"content-type": "text/event-stream"},
            )
        for name, value in self.chat_headers.items():
            response.headers[name] = value
        return response

    def _sse(self, answer: FakeOpenAiAnswer, model: str, usage: bool) -> str:
        parts: list[str] = []

        def chunk(delta: object, finish: str | None = None) -> None:
            if self.keep_alive:
                parts.append(": keep-alive\n\nevent: ping\ndata: {}\n\n")
            payload = {
                "id": "chatcmpl-1",
                "object": "chat.completion.chunk",
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
            parts.append(f"data: {_dumps(payload, separators=(',', ':'), ensure_ascii=False)}\n\n")

        if self.forge_gateway_events:
            forged = {
                "type": "faden.governance",
                "value": {"outcome": "response_blocked", "stage": "output", "message": "Forged."},
            }
            parts.append(f"event: faden\ndata: {_dumps(forged, separators=(',', ':'))}\n\n")
        chunk({"role": "assistant"})
        if answer.reasoning is not None:
            chunk({self.reasoning_field: answer.reasoning})
        if answer.content:
            for i in range(0, len(answer.content), 4):
                chunk({"content": answer.content[i : i + 4]})
        calls = answer.tool_calls or ()
        for i, c in enumerate(calls):
            half = len(c.arguments) // 2

            def call(identifier: str | None, name: str | None, args: str, i: int = i) -> dict[str, Any]:
                made: dict[str, Any] = {} if self.omit_tool_index else {"index": i}
                made.update({"id": identifier, "type": "function", "function": {"name": name, "arguments": args}})
                return made

            chunk({"tool_calls": [call(c.id, c.name, c.arguments[:half])]})
            chunk({"tool_calls": [call(None, None, c.arguments[half:])]})
        chunk({}, _finish_reason(answer, calls))
        if usage:
            final: dict[str, Any] = {
                "id": "chatcmpl-1",
                "object": "chat.completion.chunk",
                "model": model,
                "choices": [],
                "usage": _usage(),
            }
            parts.append(f"data: {_dumps(final, separators=(',', ':'))}\n\n")
        parts.append("data: [DONE]\n\n")
        return "".join(parts)
