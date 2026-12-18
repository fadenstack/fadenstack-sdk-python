"""A person's own OpenAI-compatible endpoint as a `ChatStreamer`. TypeScript: `@fadenstack/client`
`endpoints/directChatClient.ts`. .NET: `DirectChatClient`.

There is no `signal` (Python cancels the task, and a cancelled stream closes the answer), and the body of an `httpx2` answer is
never missing, so TypeScript's check for a missing body has no counterpart. Close the client (`aclose`, or `async with`) when
done; a transport it was given stays the caller's.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Sequence
from contextlib import aclosing
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Final, NoReturn, Self, cast

import fadenstack.client.chat.chat_client as _chat  # a module, not its names: that package imports this one while it loads
from fadenstack.client.chat.sse import SSE_ENDPOINT_LIMITS, SseEvent, read_sse
from fadenstack.client.chat.types import (
    ChatMessage,
    ChatOptions,
    ChatResponse,
    ChatUpdate,
    EndpointMarkingUpdate,
    FinishUpdate,
    ReasoningUpdate,
    TextUpdate,
    ToolCallsUpdate,
    UsageUpdate,
)
from fadenstack.client.endpoints.endpoint_errors import EndpointNotCompatibleError
from fadenstack.client.endpoints.endpoint_transport import EndpointRequest, EndpointTransport, text_of, to_endpoint_error
from fadenstack.client.endpoints.endpoint_url import endpoint_chat_completions
from fadenstack.client.endpoints.endpoint_wire import endpoint_marking, endpoint_request

if TYPE_CHECKING:
    from types import TracebackType

    import httpx2

    from fadenstack.client.endpoints.endpoint import EndpointDialect, ModelEndpoint

__all__ = ["DirectChatClient"]

Json = dict[str, Any]

_ACCEPT: Final = "text/event-stream, application/json"

_NO_LEVELS: Final = re.compile(r"think value\b[^\n]{0,40}\bis not supported", re.IGNORECASE)
"""Ollama's answer to a thinking level the model does not have (0.17: `think value "low" is not supported for this model`)."""


class DirectChatClient:
    """A person's own OpenAI-compatible endpoint as a `ChatStreamer`: `{base}/chat/completions`, with the endpoint's model and
    dialect, under the transport rules of `ModelEndpoint`. Unlike the gateway's client it sends no `X-Faden-*` header and none
    of the gateway's fields (`session_id`, `skills`, the person's name), and it reads nothing of the gateway's from the
    answer: an endpoint cannot hand the agent a refusal, an approval, an event or a provenance receipt. The system message
    comes from `ChatOptions.instructions`, which the agent's session sets above the chat stages. Every answer ends with an
    `endpoint_marking` update (and `ChatResponse.endpoint_marking`). .NET: `DirectChatClient`."""

    def __init__(self, endpoint: ModelEndpoint, transport: EndpointTransport | None = None) -> None:
        """`transport` is for the endpoint check, which shares one transport between its steps; the client then leaves it
        open."""
        self._owns = transport is None
        self._transport = transport if transport is not None else EndpointTransport(endpoint)
        self.endpoint: ModelEndpoint = endpoint
        """The endpoint this client talks to."""
        self.url: httpx2.URL = endpoint_chat_completions(self._transport.base)
        """The chat completions route."""
        self._levels_refused = False

    @property
    def effort_levels_refused(self) -> bool:
        """Whether the endpoint refused a thinking level (Ollama with qwen3: 400, `think value "low" is not supported for this
        model`), so this client sends no level from then on (`EndpointDialect.effort_levels` False). The endpoint check reads
        it. TypeScript: `effortLevelsRefused`."""
        return self._levels_refused

    @property
    def _dialect(self) -> EndpointDialect:
        """The endpoint's dialect, without levels once the endpoint refused one."""
        dialect = self._transport.dialect
        return replace(dialect, effort_levels=False) if self._levels_refused and dialect.effort_levels is not False else dialect

    def _refuses_levels(
        self, status: int, text: str, sent: str, messages: Sequence[ChatMessage], *, options: ChatOptions, stream: bool
    ) -> bool:
        """After a 400 that says the model takes no thinking level: True, once, when the request without levels differs from
        the one refused, so the caller sends it again to the same endpoint through the same transport (ASVS 5.0 V12). Nothing
        was generated, so nothing is sent twice. Any other answer stays an error."""
        if status != 400 or self._levels_refused or _NO_LEVELS.search(text) is None:
            return False
        dialect = replace(self._transport.dialect, effort_levels=False)
        if _dumps(endpoint_request(messages, options, self._model(options), stream, dialect)) == sent:
            return False
        self._levels_refused = True
        return True

    async def aclose(self) -> None:
        """Closes the connections this client opened (not a transport it was given)."""
        if self._owns:
            await self._transport.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None) -> None:
        await self.aclose()

    async def complete(self, messages: Sequence[ChatMessage], options: ChatOptions | None = None) -> ChatResponse:
        """The whole answer at once."""
        opts = options if options is not None else ChatOptions()
        body = _dumps(endpoint_request(messages, opts, self._model(opts), False, self._dialect))
        response, text = await self._transport.request(self.url, lambda _: _build(body))
        if not response.is_success and self._refuses_levels(
            response.status_code, text, body, messages, options=opts, stream=False
        ):
            body = _dumps(endpoint_request(messages, opts, self._model(opts), False, self._dialect))
            response, text = await self._transport.request(self.url, lambda _: _build(body))
        if not response.is_success:
            raise to_endpoint_error(response, text, self.endpoint.key is not None)
        answer = _to_answer(text)
        return replace(answer, endpoint_marking=endpoint_marking(self._dialect, response, opts))

    async def stream(self, messages: Sequence[ChatMessage], options: ChatOptions | None = None) -> AsyncIterator[ChatUpdate]:
        """The answer as it streams: text, reasoning, whole tool calls, usage, the finish, then the endpoint's marking."""
        opts = options if options is not None else ChatOptions()
        body = _dumps(endpoint_request(messages, opts, self._model(opts), True, self._dialect))
        response = await self._transport.open(self.url, lambda _: _build(body))
        try:
            if not response.is_success:
                text = await text_of(response)
                if not self._refuses_levels(response.status_code, text, body, messages, options=opts, stream=True):
                    raise to_endpoint_error(response, text, self.endpoint.key is not None)
                await response.aclose()
                body = _dumps(endpoint_request(messages, opts, self._model(opts), True, self._dialect))
                response = await self._transport.open(self.url, lambda _: _build(body))
                if not response.is_success:
                    raise to_endpoint_error(response, await text_of(response), self.endpoint.key is not None)
            marking = endpoint_marking(self._dialect, response, opts)
            if _media_type(response) == "application/json":
                # A server that answers a streamed request with one whole answer (review R2): read it as one, never as nothing.
                for update in _updates_of(_to_answer(await text_of(response))):
                    yield update
                yield EndpointMarkingUpdate(marking)
                return
            assembler = _chat.StreamAssembler(self.endpoint.logger, False)
            # A read on a dead connection cannot be cancelled: the idle watchdog gives the stream up when it stays silent.
            async with aclosing(
                cast(
                    "AsyncGenerator[SseEvent]",
                    read_sse(response.aiter_bytes(), self._transport.stream_idle_timeout, SSE_ENDPOINT_LIMITS),
                )
            ) as events:
                async for sse in events:
                    for update in assembler.read(sse):
                        yield update
                    if assembler.done:
                        break
            for update in assembler.flush():
                yield update
            yield EndpointMarkingUpdate(marking)
        finally:
            await response.aclose()

    def _model(self, options: ChatOptions) -> str:
        """The request's model, else the endpoint's; the gateway's `"agent"` never goes to an endpoint."""
        model = options.model or self.endpoint.model
        if not model:
            raise TypeError("Set ModelEndpoint.model (or ChatOptions.model): the endpoint needs to know which model.")
        return model


def _no_constant(name: str) -> NoReturn:
    raise ValueError(name)  # JSON has no NaN or Infinity


def _dumps(body: object) -> str:
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False)


def _build(body: str) -> EndpointRequest:
    return EndpointRequest("POST", {"accept": _ACCEPT, "content-type": "application/json"}, body)


def _media_type(response: httpx2.Response) -> str:
    return response.headers.get("content-type", "").split(";")[0].strip().lower()


def _to_answer(text: str) -> ChatResponse:
    """A whole answer, read as an OpenAI chat completion; anything else is not compatible."""
    try:
        root: object = json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise EndpointNotCompatibleError(
            200, "The endpoint's answer is not an OpenAI chat completion (not JSON): check the base, which includes /v1."
        ) from None
    if not isinstance(root, dict) or "choices" not in root:
        raise EndpointNotCompatibleError(
            200, "The endpoint's answer is not an OpenAI chat completion (no choices): check the base, which includes /v1."
        )
    return _chat.to_response(cast("Json", root), False)


def _updates_of(answer: ChatResponse) -> Iterator[ChatUpdate]:
    """The updates of a whole answer, in the order a stream brings them."""
    if answer.usage:
        yield UsageUpdate(answer.usage)
    if answer.reasoning:
        yield ReasoningUpdate(answer.reasoning)
    if answer.text:
        yield TextUpdate(answer.text)
    if answer.tool_calls:
        yield ToolCallsUpdate(answer.tool_calls)
    if answer.finish_reason:
        yield FinishUpdate(answer.finish_reason, answer.id or None, answer.model or None)
