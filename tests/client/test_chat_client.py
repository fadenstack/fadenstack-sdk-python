"""The chat client's pieces: the request body, the tool calls, a whole answer and the stream assembler. TypeScript tests them
through `chat.test.ts` and `endpointClient.test.ts` (ported as `test_chat.py` and `test_endpoint_client.py`); these cases
are written for the port."""

import json
from typing import Any

import pytest

from fadenstack.client.chat.chat_client import (
    StreamAssembler,
    request_body,
    to_fadenstack_event,
    to_response,
    tool_call,
)
from fadenstack.client.chat.sse import SseEvent
from fadenstack.client.chat.types import (
    ChatOptions,
    ChatUpdate,
    FinishUpdate,
    JsonObjectResponseFormat,
    JsonSchema,
    JsonSchemaResponseFormat,
    NamedToolChoice,
    ReasoningEffort,
    ReasoningUpdate,
    RefusedUpdate,
    SystemMessage,
    TextUpdate,
    ToolCallsUpdate,
    ToolChoiceMode,
    ToolDefinition,
    UsageUpdate,
    UserMessage,
)
from fadenstack.client.errors import FadenstackStreamError
from fadenstack.client.provenance.receipts import SignedReceiptNote

HI = UserMessage(role="user", content="Hi")


def test_writes_the_body_in_typescripts_key_order_and_only_what_is_set() -> None:
    assert list(request_body([HI], ChatOptions(), "m", False)) == ["model", "messages"]
    options = ChatOptions(
        temperature=0.5,
        top_p=0.9,
        max_tokens=50,
        seed=7,
        stop=["x"],
        reasoning_effort=ReasoningEffort.NONE,
        response_format=JsonObjectResponseFormat(),
        tools=[ToolDefinition("t", "Does t.", JsonSchema(type="object"))],
        tool_choice=ToolChoiceMode.REQUIRED,
        session_id="s",
        skills=["pivot"],
        extra={"top_k": 3},
    )
    body = request_body([HI], options, "m", True)
    assert list(body) == [
        "model",
        "messages",
        "stream",
        "stream_options",
        "temperature",
        "top_p",
        "max_tokens",
        "seed",
        "stop",
        "reasoning_effort",
        "response_format",
        "tools",
        "tool_choice",
        "session_id",
        "skills",
        "top_k",
    ]
    assert json.dumps(body, separators=(",", ":")) == (
        '{"model":"m","messages":[{"role":"user","content":"Hi"}],"stream":true,"stream_options":{"include_usage":true},'
        '"temperature":0.5,"top_p":0.9,"max_tokens":50,"seed":7,"stop":["x"],"reasoning_effort":"none",'
        '"response_format":{"type":"json_object"},'
        '"tools":[{"type":"function","function":{"name":"t","description":"Does t.","parameters":{"type":"object"}}}],'
        '"tool_choice":"required","session_id":"s","skills":["pivot"],"top_k":3}'
    )


def test_puts_the_instructions_first_names_a_schema_and_a_tool_choice_and_gives_a_tool_without_parameters_an_empty_object() -> (
    None
):
    options = ChatOptions(
        instructions="Be brief.",
        response_format=JsonSchemaResponseFormat(schema=JsonSchema(type="object")),
        tools=[ToolDefinition("t")],
        tool_choice=NamedToolChoice("t"),
        stop=[],
    )
    body = request_body([HI], options, "m", False)
    assert body["messages"] == [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Hi"}]
    assert body["response_format"] == {"type": "json_schema", "json_schema": {"name": "response", "schema": {"type": "object"}}}
    assert body["tools"] == [{"type": "function", "function": {"name": "t", "parameters": {"type": "object", "properties": {}}}}]
    assert body["tool_choice"] == {"type": "function", "function": {"name": "t"}}
    assert "stop" not in body
    named = ChatOptions(response_format=JsonSchemaResponseFormat(schema=JsonSchema(), name="answer"))
    assert (
        request_body([SystemMessage(role="system", content="s")], named, "m", False)["response_format"]["json_schema"]["name"]
        == "answer"
    )


def test_parses_a_tool_calls_arguments_and_says_why_it_could_not() -> None:
    assert tool_call("1", "f", "").arguments == {}
    assert tool_call("1", "f", ' {"a": 1} ', 2).arguments == {"a": 1}
    assert tool_call("1", "f", ' {"a": 1} ', 2).index == 2
    for bad in ("[1]", "3", "null"):
        call = tool_call("1", "f", bad)
        assert (call.arguments, call.arguments_error) == (None, "Tool arguments are not a JSON object.")
    assert tool_call("1", "f", "{bad").arguments_error
    assert tool_call("1", "f", "NaN").arguments_error


def test_reads_a_whole_answer_and_a_gateways_refusal_in_its_faden_block() -> None:
    root: dict[str, Any] = {
        "id": "r1",
        "model": "m",
        "choices": [
            {
                "finish_reason": "stop",
                "message": {
                    "content": "Hi",
                    "reasoning": "thought",
                    "tool_calls": [{"id": "c", "function": {"name": "f", "arguments": "{}"}}],
                },
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3, "prompt_tokens_details": {"cached_tokens": 1}},
        "faden": {
            "events": [
                {"type": "CUSTOM", "name": "faden.pii", "value": {}},
                "x",
                {"type": "CUSTOM", "name": "faden.provenance", "value": {"receipt": {"id": "r-1"}, "signature": "a.b.c"}},
            ],
            "governance": {"outcome": "response_blocked", "message": "Stopped."},
        },
    }
    answer = to_response(root)
    assert (answer.id, answer.model, answer.text, answer.reasoning, answer.finish_reason) == (
        "r1",
        "m",
        "Hi",
        "thought",
        "content_filter",
    )
    assert [c.name for c in answer.tool_calls] == ["f"]
    assert answer.usage is not None
    assert (answer.usage.total_tokens, answer.usage.cached_prompt_tokens) == (3, 1)
    assert answer.refused is not None
    assert answer.refused.outcome == "response_blocked"
    assert [e.name for e in answer.events] == ["faden.pii", "faden.provenance"]
    assert isinstance(answer.receipts[0], SignedReceiptNote)
    # An outcome that only informs does not refuse; a person's own endpoint's faden block is not read at all.
    informs: dict[str, Any] = {**root, "faden": {"governance": {"outcome": "tool_denied", "message": "x"}}}
    assert to_response(informs).refused is None
    assert to_response(root, gateway=False).refused is None
    assert to_response(root, gateway=False).events == []
    assert to_response([]).text == ""


def test_makes_an_event_of_any_object() -> None:
    event = to_fadenstack_event({"type": "CUSTOM", "name": "n", "value": 1})
    assert (event.type, event.name, event.value, event.raw) == ("CUSTOM", "n", 1, {"type": "CUSTOM", "name": "n", "value": 1})
    assert to_fadenstack_event({}).type == ""


def chunk(**fields: Any) -> SseEvent:
    return SseEvent(None, json.dumps(fields))


def feed(assembler: StreamAssembler, *events: SseEvent) -> list[ChatUpdate]:
    out: list[ChatUpdate] = []
    for e in events:
        out.extend(assembler.read(e))
    out.extend(assembler.flush())
    return out


def test_assembles_parallel_calls_by_index_and_by_new_id_and_never_merges_them() -> None:
    def call(index: int | None, id_: str | None, name: str | None, args: str) -> dict[str, object]:
        fn: dict[str, object] = {"arguments": args}
        if name:
            fn["name"] = name
        c: dict[str, object] = {"function": fn}
        if index is not None:
            c["index"] = index
        if id_:
            c["id"] = id_
        return c

    by_index = feed(
        StreamAssembler(None),
        chunk(id="r", model="m", choices=[{"delta": {"tool_calls": [call(0, "a", "f", '{"x"')]}}]),
        chunk(choices=[{"delta": {"tool_calls": [call(1, "b", "g", "{}"), call(0, None, None, ":1}")]}}]),
        chunk(choices=[{"delta": {}, "finish_reason": "tool_calls"}]),
    )
    calls = next(u for u in by_index if isinstance(u, ToolCallsUpdate)).calls
    assert [(c.index, c.id, c.name, c.arguments) for c in calls] == [(0, "a", "f", {"x": 1}), (1, "b", "g", {})]
    finish = next(u for u in by_index if isinstance(u, FinishUpdate))
    assert (finish.reason, finish.response_id, finish.model) == ("tool_calls", "r", "m")
    # A server that omits the index: a new id starts the next call; the same id continues it.
    without = feed(
        StreamAssembler(None),
        chunk(choices=[{"delta": {"tool_calls": [call(None, "a", "f", "{")]}}]),
        chunk(choices=[{"delta": {"tool_calls": [call(None, "a", None, "}")]}}]),
        chunk(choices=[{"delta": {"tool_calls": [call(None, "b", "g", "{}")]}}]),
    )
    flushed = next(u for u in without if isinstance(u, ToolCallsUpdate)).calls
    assert [(c.id, c.name, c.arguments_json) for c in flushed] == [("a", "f", "{}"), ("b", "g", "{}")]
    # A new id under an index already used starts a new call too.
    reused = feed(
        StreamAssembler(None),
        chunk(choices=[{"delta": {"tool_calls": [call(0, "a", "f", "{}"), call(0, "b", "g", "{}")]}}]),
    )
    assert [c.id for c in next(u for u in reused if isinstance(u, ToolCallsUpdate)).calls] == ["a", "b"]


def test_reads_text_reasoning_usage_and_the_gateways_own_events_and_stops_at_done() -> None:
    assembler = StreamAssembler(None)
    out = feed(
        assembler,
        chunk(choices=[{"delta": {"reasoning_content": "t", "content": "a"}}], usage={"prompt_tokens": 1}),
        SseEvent(
            "faden",
            json.dumps({"type": "CUSTOM", "name": "faden.governance", "value": {"outcome": "prompt_blocked", "message": "No."}}),
        ),
        SseEvent("faden", "not json"),
        SseEvent("faden", "[1]"),
        SseEvent(None, "[DONE]"),
    )
    kinds = [type(u) for u in out]
    assert kinds[:3] == [UsageUpdate, ReasoningUpdate, TextUpdate]
    assert any(isinstance(u, RefusedUpdate) for u in out)
    assert assembler.done is True


def test_ends_the_answer_with_a_typed_error_for_what_is_not_an_answer_or_says_it_broke_off() -> None:
    with pytest.raises(FadenstackStreamError) as odd:
        feed(StreamAssembler(None), SseEvent(None, "not json"))
    assert (odd.value.code, str(odd.value)) == (
        "invalid_stream",
        "The answer broke off: the server sent something that is not part of an answer.",
    )
    with pytest.raises(FadenstackStreamError) as broke:
        feed(StreamAssembler(None), chunk(error={"message": "Upstream.", "code": 502}))
    assert (str(broke.value), broke.value.code, broke.value.from_endpoint) == ("Upstream.", "502", False)
    with pytest.raises(FadenstackStreamError, match=r"The answer broke off\."):
        feed(StreamAssembler(None), chunk(error=""))


def test_keeps_an_endpoints_own_words_out_of_the_message_and_ignores_its_faden_events() -> None:
    endpoint = StreamAssembler(None, gateway=False)
    assert feed(endpoint, SseEvent("ping", "{}"), SseEvent("faden", json.dumps({"type": "CUSTOM", "name": "x"}))) == []
    with pytest.raises(FadenstackStreamError) as raised:
        feed(endpoint, chunk(error={"message": "raw='{secret}'", "code": "bad code!"}))
    error = raised.value
    assert str(error) == "The endpoint's answer broke off."
    assert (error.code, error.from_endpoint, error.endpoint_message) == (None, True, "raw='{secret}'")
    with pytest.raises(FadenstackStreamError) as vllm:
        feed(StreamAssembler(None, gateway=False), chunk(object="error", message="m", type="BadRequest"))
    assert str(vllm.value) == "The endpoint's answer broke off: BadRequest"


def test_refuses_a_tool_calls_arguments_past_the_limit() -> None:
    assembler = StreamAssembler(None)
    limit = StreamAssembler.MAX_ARGUMENT_CHARS
    big = "x" * (limit // 2 + 1)
    first = {"index": 0, "id": "a", "function": {"name": "f", "arguments": big}}
    with pytest.raises(FadenstackStreamError) as raised:
        feed(assembler, chunk(choices=[{"delta": {"tool_calls": [first]}}]), chunk(choices=[{"delta": {"tool_calls": [first]}}]))
    assert raised.value.code == "stream_too_large"
