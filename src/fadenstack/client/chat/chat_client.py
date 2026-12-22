"""The gateway's chat completions, over the SDK's own transport. TypeScript: `@fadenstack/client` `chat/chatClient.ts`. .NET:
`ChatWire.Messages`, `StreamAssembler`.

Not the OpenAI SDK: the gateway's events (tool rounds, approvals, notices) arrive as `event` updates, and a refused prompt or
answer as a `refused` update, not an error. For an agent it calls `/v1/agents/{agent}/chat/completions`; otherwise
`/v1/chat/completions`. There is no `signal` (Python cancels the task, and a cancelled stream closes the answer), and the
body of an `httpx2` answer is never missing, so TypeScript's check for a missing body has no counterpart.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Sequence
from contextlib import aclosing
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final, NoReturn, cast

from fadenstack.client.chat.sse import SseEvent, read_sse, stream_too_large
from fadenstack.client.chat.types import (
    ChatMessage,
    ChatOptions,
    ChatResponse,
    ChatUpdate,
    EventUpdate,
    FadenstackEvent,
    FinishReason,
    FinishUpdate,
    JsonSchemaResponseFormat,
    NamedToolChoice,
    ReasoningUpdate,
    ReceiptUpdate,
    RefusedUpdate,
    TextUpdate,
    ToolCall,
    ToolCallsUpdate,
    ToolDefinition,
    Usage,
    UsageUpdate,
)
from fadenstack.client.endpoints.endpoint_text import clean_endpoint_text, safe_endpoint_code
from fadenstack.client.errors import FadenstackStreamError
from fadenstack.client.governance import GovernanceNotice, is_refusal, read_notice
from fadenstack.client.http.error_reader import parse_error, to_api_error
from fadenstack.client.http.transport import FadenstackTransport, RequestSpec, encode_uri_component, read_capped
from fadenstack.client.logging import ClientLog, FadenstackLogger, write_log
from fadenstack.client.provenance.receipts import (
    RECEIPT_EVENT,
    RECEIPT_HEADER,
    ReceiptNote,
    read_receipt_event,
    read_receipt_header,
)
from fadenstack.client.tools.tool_modes import TOOL_MODE_HEADER, ToolMode

if TYPE_CHECKING:
    import httpx2

__all__ = [
    "ChatClientSettings",
    "FadenstackChatClient",
    "StreamAssembler",
    "request_body",
    "to_fadenstack_event",
    "to_response",
    "tool_call",
]

Json = dict[str, Any]


@dataclass(frozen=True, slots=True, kw_only=True)
class ChatClientSettings:
    """How a `FadenstackChatClient` talks to the gateway."""

    tool_mode: ToolMode
    """The tool mode sent with each request unless a request says otherwise. TypeScript: `toolMode`."""
    gateway_events: bool
    """Ask for the gateway's events (`X-Faden-Events: ag-ui`). TypeScript: `gatewayEvents`."""
    agent: str | None = None
    """The agent this client works for: chat goes to `/v1/agents/{agent}/chat/completions`."""
    model: str | None = None


class FadenstackChatClient:
    """The gateway's chat completions, over the SDK's transport -- not the OpenAI SDK: the gateway's events (tool rounds,
    approvals, notices) arrive as `event` updates, and a refused prompt or answer as a `refused` update, not an error. For an
    agent it calls `/v1/agents/{agent}/chat/completions`; otherwise `/v1/chat/completions`."""

    def __init__(self, transport: FadenstackTransport, settings: ChatClientSettings) -> None:
        self._transport = transport
        self._settings = settings
        self.endpoint: httpx2.URL = (
            transport.gateway(f"v1/agents/{encode_uri_component(settings.agent)}/chat/completions")
            if settings.agent
            else transport.gateway("v1/chat/completions")
        )

    async def complete(self, messages: Sequence[ChatMessage], options: ChatOptions | None = None) -> ChatResponse:
        """The whole answer at once."""
        opts = options if options is not None else ChatOptions()
        body = _dumps(request_body(messages, opts, self._model(opts), False))
        response, text = await self._transport.request(lambda: self._build(body, opts))
        if not response.is_success:
            refused = _refusal(response, text)
            if refused is not None:
                return ChatResponse(
                    text="", reasoning="", tool_calls=[], events=[], receipts=[], refused=refused, finish_reason="content_filter"
                )
            raise to_api_error(response, text)
        answer = to_response(_parse(text))
        answer.receipts[0:0] = read_receipt_header(response.headers.get(RECEIPT_HEADER))
        return answer

    async def stream(self, messages: Sequence[ChatMessage], options: ChatOptions | None = None) -> AsyncIterator[ChatUpdate]:
        """The answer as it streams: text, reasoning, whole tool calls, the gateway's events, usage, the finish."""
        opts = options if options is not None else ChatOptions()
        body = _dumps(request_body(messages, opts, self._model(opts), True))
        response = await self._transport.open(lambda: self._build(body, opts))
        try:
            if not response.is_success:
                text = (await read_capped(response)).decode("utf-8", errors="replace")
                refused = _refusal(response, text)
                if refused is None:
                    raise to_api_error(response, text)
                yield RefusedUpdate(refused)
                yield FinishUpdate("content_filter")
                return
            for receipt in read_receipt_header(response.headers.get(RECEIPT_HEADER)):
                yield ReceiptUpdate(receipt)
            assembler = StreamAssembler(self._transport.logger)
            async with aclosing(
                cast("AsyncGenerator[SseEvent]", read_sse(response.aiter_bytes(), self._transport.stream_idle_timeout))
            ) as events:
                async for sse in events:
                    for update in assembler.read(sse):
                        yield update
                    if assembler.done:
                        break
            for update in assembler.flush():
                yield update
        finally:
            await response.aclose()

    def _model(self, options: ChatOptions) -> str:
        model = options.model if options.model is not None else self._settings.model
        if model is None and self._settings.agent:
            model = "agent"  # An agent's model is the agent's; the field is required by the API, so it says "agent".
        if not model:
            raise TypeError("Set the client's model or ChatOptions.model.")
        return model

    def _build(self, body: str, options: ChatOptions) -> RequestSpec:
        headers: dict[str, str] = {
            "accept": "text/event-stream, application/json",
            "content-type": "application/json",
            TOOL_MODE_HEADER: str(options.tool_mode if options.tool_mode is not None else self._settings.tool_mode),
        }
        if self._settings.gateway_events:
            headers["X-Faden-Events"] = "ag-ui"
        if options.conversation_id:
            headers["X-Faden-Conversation-Id"] = options.conversation_id
        if options.turn_id:
            headers["X-Faden-Turn-Id"] = options.turn_id
        return RequestSpec("POST", self.endpoint, headers, body)


def request_body(messages: Sequence[ChatMessage], options: ChatOptions, model: str, stream: bool) -> Json:
    """The request body in the OpenAI shape, with the gateway's own fields. `options.instructions`, when there is one, becomes
    the leading system message (.NET: `ChatWire.Messages`). The keys come in the order TypeScript writes them."""
    wire = [m.model_dump(mode="json", exclude_unset=True) for m in messages]
    body: Json = {
        "model": model,
        "messages": [{"role": "system", "content": options.instructions}, *wire] if options.instructions else wire,
    }
    if stream:
        body["stream"] = True
        body["stream_options"] = {"include_usage": True}

    def put(key: str, value: object) -> None:
        if value is not None:
            body[key] = value

    put("temperature", options.temperature)
    put("top_p", options.top_p)
    put("max_tokens", options.max_tokens)
    put("seed", options.seed)
    if options.stop:
        body["stop"] = options.stop
    # OpenAI's field; the gateway turns "none" into a vLLM template's own switch (Qwen's enable_thinking).
    put("reasoning_effort", options.reasoning_effort)
    fmt = options.response_format
    if fmt is not None:
        body["response_format"] = (
            {
                "type": "json_schema",
                "json_schema": {"name": fmt.name if fmt.name is not None else "response", "schema": fmt.schema.to_wire()},
            }
            if isinstance(fmt, JsonSchemaResponseFormat)
            else {"type": "json_object"}
        )
    if options.tools:
        body["tools"] = [_tool(tool) for tool in options.tools]
        choice = options.tool_choice
        if choice is not None:
            body["tool_choice"] = (
                {"type": "function", "function": {"name": choice.name}} if isinstance(choice, NamedToolChoice) else str(choice)
            )
    put("session_id", options.session_id)
    if options.skills:
        body["skills"] = options.skills
    for key, value in (options.extra or {}).items():
        body[key] = value
    return body


def _tool(tool: ToolDefinition) -> Json:
    function: Json = {"name": tool.name}
    if tool.description:
        function["description"] = tool.description
    function["parameters"] = tool.parameters.to_wire() if tool.parameters is not None else {"type": "object", "properties": {}}
    return {"type": "function", "function": function}


def _refusal(response: httpx2.Response, body: str) -> GovernanceNotice | None:
    """A prompt the gateway refused (422 `policy_blocked`) is an answer, not an error."""
    if response.status_code != 422:
        return None
    parsed = parse_error(body, "The prompt was refused.")
    if parsed.code != "policy_blocked":
        return None
    notice = (
        read_notice(parsed.faden["governance"])
        if parsed.faden is not None and _truthy(parsed.faden.get("governance"))
        else GovernanceNotice(outcome="prompt_blocked", stage="input", message=parsed.message)
    )
    return replace(notice, outcome=notice.outcome or "prompt_blocked", message=notice.message or parsed.message)


def _str(o: object, key: str) -> str | None:
    v = cast("Json", o).get(key) if isinstance(o, dict) else None
    return v if isinstance(v, str) else None


def _code_text(o: object) -> str | None:
    """An error's `code` as text: a string as it is, a number as its digits (OpenRouter sends `502`); anything else is no
    code."""
    v = cast("Json", o).get("code") if isinstance(o, dict) else None
    if isinstance(v, str):
        return v
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    return str(int(v)) if float(v).is_integer() else str(v)


def _truthy(value: object) -> bool:
    """JavaScript's truthiness for a JSON value: an empty object or list is true, `0`, `""`, `null` and `false` are not."""
    if value is None or value is False or value == "":
        return False
    return not (isinstance(value, int | float) and not isinstance(value, bool) and value == 0)


def _object(value: object) -> Json:
    """The JSON object, or an empty one for anything else (a member of it is then missing, as in TypeScript)."""
    return cast("Json", value) if isinstance(value, dict) else {}


def _no_constant(name: str) -> NoReturn:
    raise ValueError(name)  # JSON has no NaN or Infinity


def _parse(text: str) -> object:
    """`JSON.parse`: no NaN, no Infinity. Raises `ValueError`."""
    return json.loads(text, parse_constant=_no_constant)


def _dumps(body: object) -> str:
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False)


def _is_integer(value: object) -> bool:
    return not isinstance(value, bool) and (isinstance(value, int) or (isinstance(value, float) and value.is_integer()))


def to_fadenstack_event(raw: Json) -> FadenstackEvent:
    """The gateway's event from its JSON object, which is kept whole as `raw`."""
    return FadenstackEvent(
        type=_str(raw, "type") or "",
        raw=raw,
        name=_str(raw, "name"),
        value=raw.get("value"),
    )


def _receipt_of(event: FadenstackEvent) -> ReceiptNote | None:
    """The receipt a `faden.provenance` event carries, or None for any other event."""
    return read_receipt_event(event.value) if event.type == "CUSTOM" and event.name == RECEIPT_EVENT else None


def tool_call(id: str, name: str, arguments_json: str, index: int | None = None) -> ToolCall:
    """A tool call with its arguments parsed: `arguments` is the JSON object the model wrote (`{}` for none), or None with
    `arguments_error` saying why not."""
    if arguments_json.strip() == "":
        return ToolCall(id, name, arguments_json, {}, None, index)
    try:
        parsed = _parse(arguments_json)
    except (ValueError, RecursionError) as error:
        return ToolCall(id, name, arguments_json, None, str(error), index)
    if isinstance(parsed, dict):
        return ToolCall(id, name, arguments_json, cast("dict[str, object]", parsed), None, index)
    return ToolCall(id, name, arguments_json, None, "Tool arguments are not a JSON object.", index)


def _usage(root: Json) -> Usage | None:
    u = root.get("usage")
    if not isinstance(u, dict):
        return None
    fields = cast("Json", u)

    def n(key: str) -> int:
        v = fields.get(key)
        return int(v) if isinstance(v, int | float) and not isinstance(v, bool) else 0

    details = fields.get("prompt_tokens_details")
    cached = cast("Json", details).get("cached_tokens") if isinstance(details, dict) else None
    return Usage(
        prompt_tokens=n("prompt_tokens"),
        completion_tokens=n("completion_tokens"),
        total_tokens=n("total_tokens"),
        cached_prompt_tokens=int(cached) if isinstance(cached, int | float) and not isinstance(cached, bool) else None,
    )


def to_response(root: object, gateway: bool = True) -> ChatResponse:
    """A whole answer. With `gateway` false (a person's own endpoint, which may be anything) its `faden` block is not read: an
    endpoint cannot hand the session a refusal, an event or a receipt."""
    root = _object(root)
    events: list[FadenstackEvent] = []
    receipts: list[ReceiptNote] = []
    faden = _object(root.get("faden")) if gateway else {}
    listed = faden.get("events")
    if isinstance(listed, list):
        # TypeScript also lets an array through as an event; a wire event is an object.
        events = [to_fadenstack_event(cast("Json", e)) for e in cast("list[Any]", listed) if isinstance(e, dict)]
        for event in events:
            receipt = _receipt_of(event)
            if receipt is not None:
                receipts.append(receipt)
    text = ""
    reasoning = ""
    tool_calls: list[ToolCall] = []
    finish_reason: FinishReason | None = None
    choices = root.get("choices")
    choice = _object(cast("list[Any]", choices)[0]) if isinstance(choices, list) and choices else {}
    finish = _str(choice, "finish_reason")
    if finish:
        finish_reason = finish
    message = choice.get("message")
    if isinstance(message, dict):
        m = cast("Json", message)
        reasoning = _first(_str(m, "reasoning_content"), _str(m, "reasoning")) or ""
        text = _str(m, "content") or ""
        calls = m.get("tool_calls")
        if isinstance(calls, list):
            for i, c in enumerate(cast("list[Any]", calls)):
                fn = _object(_object(c).get("function"))
                tool_calls.append(tool_call(_str(c, "id") or "", _str(fn, "name") or "", _str(fn, "arguments") or "", i))
    refused: GovernanceNotice | None = None
    governance = faden.get("governance")
    if _truthy(governance):
        # Only a refusal refuses; any other outcome informs (it stays in the events).
        notice = read_notice(governance)
        if is_refusal(notice.outcome):
            refused = notice
            finish_reason = "content_filter"
    return ChatResponse(
        text=text,
        reasoning=reasoning,
        tool_calls=tool_calls,
        events=events,
        receipts=receipts,
        id=_str(root, "id") or None,
        model=_str(root, "model") or None,
        finish_reason=finish_reason,
        usage=_usage(root),
        refused=refused,
    )


def _first(first: str | None, second: str | None) -> str | None:
    """`first ?? second`: the first unless it is missing (an empty text is a value)."""
    return first if first is not None else second


@dataclass(slots=True)
class _Call:
    id: str = ""
    name: str = ""
    args: str = ""


class StreamAssembler:
    """Turns the chunks of a stream into updates; tool calls come out whole, at their end. Used for the gateway and, with
    `gateway` false, for a person's own endpoint, which may be anything: it cannot speak the gateway's own events (a forged
    refusal, approval or receipt), and what is not an OpenAI chunk ends the answer with a typed error. .NET:
    `StreamAssembler`."""

    MAX_ARGUMENT_CHARS: Final = 8 * 1024 * 1024
    """The longest a tool call's arguments may grow, in characters (N9). TypeScript: `maxArgumentChars`."""

    def __init__(self, logger: FadenstackLogger | None, gateway: bool = True) -> None:
        self.done = False
        self._logger = logger
        self._gateway = gateway
        self._calls: dict[int, _Call] = {}
        self._slots: dict[int, int] = {}
        """The wire's `index` -> the slot its call lives in (they differ only when a server reuses an index)."""
        self._current = -1
        self._response_id: str | None = None
        self._model: str | None = None

    def _stream_error(self, text: str | None, code: str | None) -> FadenstackStreamError:
        """An error inside the stream. The gateway's words are the server's own, as before. An endpoint's are kept out of the
        message (sdk 0.3.1-rc.4; ASVS 5.0 V16): they can echo what was sent, so they go to `endpoint_message`."""
        if self._gateway:
            return FadenstackStreamError(text or "The answer broke off.", code)
        safe = safe_endpoint_code(code)
        error = FadenstackStreamError(f"The endpoint's answer broke off{'.' if safe is None else f': {safe}'}", safe)
        error.from_endpoint = True
        error.endpoint_message = clean_endpoint_text(text)
        return error

    def read(self, sse: SseEvent) -> Iterator[ChatUpdate]:  # noqa: PLR0915 -- one function, as in TypeScript
        """The updates one server-sent event gives."""
        if sse.name and sse.name != "message" and not self._gateway:
            return  # an endpoint's own named events (a ping, its progress) are no part of the answer
        if sse.name == "faden":
            try:
                raw = _parse(sse.data)
            except (ValueError, RecursionError):
                write_log(self._logger, ClientLog.EVENT_SKIPPED, {"Reason": "not valid JSON"})
                return  # a malformed event is skipped, as clients that do not know it do
            if not isinstance(raw, dict):
                write_log(self._logger, ClientLog.EVENT_SKIPPED, {"Reason": "not a JSON object"})
                return
            event = to_fadenstack_event(cast("Json", raw))
            yield EventUpdate(event)
            if event.type == "CUSTOM" and event.name == "faden.governance" and _truthy(event.value):
                # Only a refusal refuses; any other outcome is for the session to show, and the turn goes on.
                notice = read_notice(event.value)
                if is_refusal(notice.outcome):
                    yield RefusedUpdate(notice)
            receipt = _receipt_of(event)
            if receipt is not None:
                yield ReceiptUpdate(receipt)
            return
        if sse.data == "[DONE]":
            self.done = True
            return
        try:
            parsed = _parse(sse.data)
        except (ValueError, RecursionError):
            raise _not_an_answer() from None  # the parser's message could quote what was sent
        if not isinstance(parsed, dict):
            raise _not_an_answer()
        root = cast("Json", parsed)
        listed = root.get("choices")
        choices: list[Any] = cast("list[Any]", listed) if isinstance(listed, list) else []
        error = root.get("error")
        if error is not None and not choices:
            # OpenAI's {"error": {...}}; Ollama's {"error": "..."}
            if isinstance(error, str):
                raise self._stream_error(error, None)
            if isinstance(error, dict | list):
                reported = cast("object", error)
                raise self._stream_error(_str(reported, "message"), _code_text(reported))
        if not self._gateway and _str(root, "object") == "error" and not choices:
            # vLLM's and SGLang's {"object": "error", "message": ...}
            raise self._stream_error(_str(root, "message"), _str(root, "type"))
        if self._response_id is None:
            self._response_id = _str(root, "id")
        if self._model is None:
            self._model = _str(root, "model")
        usage = _usage(root)
        if usage is not None:
            yield UsageUpdate(usage)
        for item in choices:
            choice = _object(item)
            delta = choice.get("delta")
            if isinstance(delta, dict):
                d = cast("Json", delta)
                reasoning = _first(_str(d, "reasoning_content"), _str(d, "reasoning"))
                if reasoning:
                    yield ReasoningUpdate(reasoning)
                text = _str(d, "content")
                if text:
                    yield TextUpdate(text)
                calls = d.get("tool_calls")
                if isinstance(calls, list):
                    for call in cast("list[Any]", calls):
                        self._collect(_object(call))
            finish = _str(choice, "finish_reason")
            if finish:
                taken = self._take_calls()
                if taken:
                    yield ToolCallsUpdate(taken)
                yield self._finish(finish)

    def flush(self) -> Iterator[ChatUpdate]:
        """The tool calls still held when the stream ended."""
        calls = self._take_calls()
        if calls:
            yield ToolCallsUpdate(calls)

    def _collect(self, call: Json) -> None:
        """Adds a tool call's chunk. A chunk names its call by `index` (the gateway always does); one without an index belongs
        to the call before it unless it brings a new id, which starts the next call (servers that omit the index), and a new
        id under an index already used starts a new call too (review R2), so parallel calls are never merged into one."""
        call_id = _str(call, "id")
        has_id = bool(call_id)
        wire = call.get("index")
        if _is_integer(wire):
            wire_index = int(cast("int", wire))
            known = self._slots.get(wire_index)
            if known is None:
                slot = self._next() if wire_index in self._calls else wire_index  # the gateway's own index whenever it is free
                self._slots[wire_index] = slot
            else:
                slot = known
                had = self._calls[slot].id if slot in self._calls else None
                if has_id and had and had != call_id:
                    slot = self._next()
                    self._slots[wire_index] = slot
        else:
            had = self._calls[self._current].id if self._current >= 0 and self._current in self._calls else None
            slot = self._current if self._current >= 0 and not (has_id and had and had != call_id) else self._next()
        self._current = slot
        entry = self._calls.get(slot) or _Call()
        fn = call.get("function")
        name = _str(cast("object", fn), "name")
        args = _str(cast("object", fn), "arguments")
        if len(entry.args) + len(args or "") > StreamAssembler.MAX_ARGUMENT_CHARS:
            raise stream_too_large("a tool call's arguments")
        if call_id:
            entry.id = call_id
        entry.name = name or entry.name
        entry.args += args or ""
        self._calls[slot] = entry

    def _next(self) -> int:
        return 0 if not self._calls else max(self._calls) + 1

    def _take_calls(self) -> list[ToolCall]:
        self._slots.clear()
        self._current = -1
        calls = [tool_call(c.id, c.name, c.args, index) for index, c in sorted(self._calls.items())]
        self._calls.clear()
        return calls

    def _finish(self, reason: FinishReason) -> ChatUpdate:
        return FinishUpdate(reason, self._response_id or None, self._model or None)


def _not_an_answer() -> FadenstackStreamError:
    return FadenstackStreamError(
        "The answer broke off: the server sent something that is not part of an answer.", "invalid_stream"
    )
