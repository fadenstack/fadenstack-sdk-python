"""The endpoint check, the presets and the watermark status. TypeScript: `test/endpointCheck.test.ts`; one test for each of the
.NET `EndpointCheckTests`, minus the local search (a browser may not scan ports: the check covers only the configured origin).

Adaptations: a report keeps its lists as tuples and its time as an aware UTC `datetime` (TypeScript: arrays, and milliseconds);
the endpoint's `fetch` is the fake's `transport`; a failed connection is an `httpx2.ConnectError`; the fake's answers are frozen,
so a changed copy is `dataclasses.replace(...)`.

Changed: TypeScript's `placeOf` cases for names (`http://nas.local`, `http://example.com`: a browser sorts a name by its spelling)
follow .NET's `PlaceOfAsync`: the name is decided by the addresses a resolver gives it (no test reaches real DNS). .NET's own
cases (`[fe80::1]`, an address that does not resolve, a name that needs no address) are ported with them.
"""

import base64
import hashlib
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Final

import httpx2
import pytest

from fadenstack.client.auth.tokens import StaticTokenProvider, TokenProvider
from fadenstack.client.endpoints.endpoint import (
    EndpointDialect,
    EndpointPreset,
    EndpointServer,
    ModelEndpoint,
)
from fadenstack.client.endpoints.endpoint_check import (
    EndpointCheck,
    EndpointCheckOptions,
    EndpointPlace,
    EndpointProblem,
    EndpointReport,
)
from fadenstack.client.endpoints.text_watermarks import TextWatermark, TextWatermarks
from fadenstack.testing.open_ai_fake import FakeOpenAiAnswer, OpenAiFake, OpenAiFakeRequest

from .clock import never_resolves, resolving

CALL = OpenAiFake.calls(("call-1", "report_ready", "{}"))


def make(
    base_url: str = "http://localhost:11434/v1",
    dialect: EndpointDialect = EndpointDialect.OLLAMA,
    key: TokenProvider | None = None,
    model: str = "qwen3:14b",
) -> tuple[EndpointCheck, OpenAiFake]:
    fake = OpenAiFake()
    check = EndpointCheck(ModelEndpoint(base_url=base_url, model=model, dialect=dialect, transport=fake.transport, key=key))
    return check, fake


def is_chat(request: OpenAiFakeRequest) -> bool:
    return request.url.path.endswith("/chat/completions")


def with_reasoning(answer: FakeOpenAiAnswer, reasoning: str) -> FakeOpenAiAnswer:
    return replace(answer, reasoning=reasoning)


def refuse_connection(_: OpenAiFakeRequest) -> httpx2.Response:
    raise httpx2.ConnectError("fetch failed")


# ---- the endpoint check ----


async def test_never_asks_anything_but_the_configured_origin_there_is_no_local_search_in_a_browser() -> None:
    check, fake = make("http://localhost:11434/v1")
    fake.answers.extend([OpenAiFake.text("OK"), CALL])
    fake.ollama_show = {"model_info": {"qwen3.context_length": 40960}, "parameters": "num_ctx 16384"}

    await check.run(EndpointCheckOptions(probe_vision=True))

    assert len(fake.requests) > 3
    assert {f"{r.url.scheme}://{r.url.host}:{r.url.port}" for r in fake.requests} == {"http://localhost:11434"}


async def test_each_step_runs_against_the_endpoint_and_nothing_else() -> None:
    check, fake = make()
    fake.answers.extend([OpenAiFake.text("OK"), CALL])
    fake.ollama_show = {"model_info": {"qwen3.context_length": 40960}, "parameters": "num_ctx 16384\ntemperature 0.6"}

    report = await check.run(EndpointCheckOptions(required_context_tokens=8000))

    assert report.reachable is True
    assert report.key_accepted is True
    assert report.models == ("qwen3:14b",)
    assert report.chat is True
    assert report.usage is True
    assert report.tool_calls is True
    assert report.chat_only is False
    assert report.context_length == 16384
    assert report.model_context_length == 40960
    assert report.pictures is False
    assert report.problems == ()
    assert report.usable is True
    assert all(r.url.host == "localhost" and r.url.port == 11434 for r in fake.requests)
    probe = [r for r in fake.requests if "report_ready" in r.body]
    assert len(probe) == 1
    assert probe[0].json()["tool_choice"] == "required"
    assert next(r for r in fake.requests if is_chat(r)).json()["max_tokens"] == 1


async def test_an_ollama_endpoint_does_not_mark_text_and_its_default_context_is_said() -> None:
    check, fake = make()
    fake.ollama_show = {"model_info": {"qwen3.context_length": 40960}, "parameters": "temperature 0.6"}

    report = await check.run()

    assert report.server == EndpointServer.OLLAMA
    assert report.watermark.status == TextWatermark.NEVER
    assert report.watermark.source is not None
    assert report.watermark.checked == "2026-11-14"
    assert EndpointProblem.OLLAMA_DEFAULT_CONTEXT in report.problems
    assert report.context_length is None


async def test_a_model_that_cannot_call_tools_is_chat_only() -> None:
    check, fake = make()
    fake.answers.extend([OpenAiFake.text("OK"), OpenAiFake.text("I am ready.")])

    report = await check.run()

    assert report.tool_calls is False
    assert report.chat_only is True
    assert EndpointProblem.NO_TOOL_CALLS in report.problems
    assert report.usable is True  # it can still talk


async def test_the_tool_probe_leaves_a_thinking_model_room_1024_tokens() -> None:
    check, fake = make()
    fake.answers.extend([OpenAiFake.text("OK"), CALL])
    await check.run()
    probe = next(r for r in fake.requests if "report_ready" in r.body)
    assert probe.json()["max_tokens"] == 1024


async def test_a_probe_that_reasons_and_ends_on_the_length_limit_without_a_call_is_not_known_not_chat_only() -> None:
    check, fake = make()
    fake.answers.extend(
        [
            OpenAiFake.text("OK"),
            OpenAiFake.ended("length", None, "I should call the tool, but first let me think about it for a long time"),
        ]
    )

    report = await check.run()

    assert report.tool_calls is None
    assert report.chat_only is False
    assert EndpointProblem.NO_TOOL_CALLS not in report.problems
    assert report.usable is True


async def test_a_probe_that_ends_with_no_finish_reason_and_no_call_is_not_known() -> None:
    check, fake = make()
    fake.answers.extend([OpenAiFake.text("OK"), OpenAiFake.ended("", "...")])
    report = await check.run()
    assert report.tool_calls is None
    assert EndpointProblem.NO_TOOL_CALLS not in report.problems


async def test_a_finished_answer_without_a_call_is_false_and_a_call_after_reasoning_is_true() -> None:
    said, said_fake = make()
    said_fake.answers.extend([OpenAiFake.text("OK"), OpenAiFake.text("I am ready.", "thinking")])
    no = await said.run()
    assert no.tool_calls is False
    assert EndpointProblem.NO_TOOL_CALLS in no.problems

    called, called_fake = make()
    called_fake.answers.extend([OpenAiFake.text("OK"), with_reasoning(CALL, "thinking")])
    assert (await called.run()).tool_calls is True


async def test_a_model_the_server_says_has_no_tools_is_chat_only() -> None:
    check, fake = make()
    fake.intercept = lambda r: (
        OpenAiFake.error(400, {"error": {"message": "registry.ollama.ai/library/gemma:2b does not support tools"}})
        if "report_ready" in r.body
        else None
    )

    report = await check.run()

    assert report.chat_only is True


@pytest.mark.parametrize(
    ("base_url", "keyed", "said"),
    [
        ("http://127.0.0.1:1234/v1", True, True),
        ("http://localhost:11434/v1", True, True),
        ("https://api.example.test/v1", True, False),
        ("http://localhost:11434/v1", False, False),
    ],
)
async def test_says_a_key_travels_unencrypted_on_this_computer_only_for_a_keyed_http_endpoint(
    base_url: str, keyed: bool, said: bool
) -> None:
    check, fake = make(base_url, EndpointDialect.OPEN_AI_COMPATIBLE, StaticTokenProvider("k-1") if keyed else None)
    fake.answers.extend([OpenAiFake.text("OK"), CALL])

    report = await check.run()

    assert (EndpointProblem.KEY_UNENCRYPTED_ON_THIS_COMPUTER in report.problems) is said


async def test_a_bad_key_stops_the_check_there() -> None:
    check, fake = make("https://api.example.test/v1", EndpointDialect.OPEN_AI, StaticTokenProvider("k-bad"))
    fake.intercept = lambda _: OpenAiFake.error(401, {"error": {"message": "Incorrect API key"}})

    report = await check.run()

    assert report.reachable is True
    assert report.key_accepted is False
    assert report.problems == (EndpointProblem.KEY_REJECTED,)
    assert report.usable is False
    assert len(fake.requests) == 1


async def test_nothing_listening_is_unreachable() -> None:
    check, fake = make()
    fake.intercept = refuse_connection

    report = await check.run()

    assert report.reachable is False
    assert report.problems == (EndpointProblem.UNREACHABLE,)


async def test_a_model_the_server_does_not_list_is_named() -> None:
    check, _ = make(model="qwen9:1t")

    report = await check.run()

    assert EndpointProblem.MODEL_NOT_FOUND in report.problems


_RETIRED: Final = {"error": {"message": "Qwen3 8B was deprecated on Oct 9, 2026. Please use another model.", "code": 404}}


async def test_a_chat_answered_404_with_an_openai_error_object_names_the_model_not_the_address() -> None:
    check, fake = make("https://openrouter.example/api/v1", EndpointDialect.OPEN_AI_COMPATIBLE, model="qwen/qwen3-8b")
    fake.models = ["qwen/qwen3-8b"]  # a list can lag behind the retirement
    fake.intercept = lambda r: OpenAiFake.error(404, _RETIRED) if is_chat(r) else None

    report = await check.run()

    assert report.chat is False
    assert EndpointProblem.MODEL_NOT_FOUND in report.problems
    assert EndpointProblem.NOT_COMPATIBLE not in report.problems


@pytest.mark.parametrize("body", [{"detail": "Not Found"}, {"error": "not found"}, ""], ids=["fastapi", "text error", "empty"])
async def test_a_chat_answered_404_without_an_openai_error_object_stays_not_compatible(body: object) -> None:
    check, fake = make("https://embed.example/v1", EndpointDialect.OPEN_AI_COMPATIBLE)
    fake.intercept = lambda r: OpenAiFake.error(404, body) if is_chat(r) else None

    report = await check.run()

    assert EndpointProblem.NOT_COMPATIBLE in report.problems
    assert EndpointProblem.MODEL_NOT_FOUND not in report.problems


async def test_a_chat_answered_404_where_models_gave_no_list_stays_not_compatible() -> None:
    check, fake = make("https://embed.example/v1", EndpointDialect.OPEN_AI_COMPATIBLE)
    fake.intercept = lambda r: (
        httpx2.Response(404, content=b"")
        if r.url.path.endswith("/models")
        else OpenAiFake.error(404, _RETIRED)
        if is_chat(r)
        else None
    )

    report = await check.run()

    assert EndpointProblem.NOT_COMPATIBLE in report.problems
    assert EndpointProblem.MODEL_NOT_FOUND not in report.problems


async def test_a_stream_without_usage_figures_is_said_and_a_short_context_warned() -> None:
    check, fake = make(dialect=EndpointDialect.OPEN_AI_COMPATIBLE)
    fake.stream_usage = False

    report = await check.run(EndpointCheckOptions(context_length=4096, required_context_tokens=12000))

    assert report.usage is False
    assert report.context_length == 4096
    assert EndpointProblem.NO_USAGE in report.problems
    assert EndpointProblem.CONTEXT_TOO_SHORT in report.problems


@pytest.mark.parametrize(
    ("version", "status"),
    [
        ("0.29.1", TextWatermark.NEVER),
        ("0.30.0", TextWatermark.IF_OPERATOR_CONFIGURED),
        ("0.33.0", TextWatermark.IF_OPERATOR_CONFIGURED),
        (None, TextWatermark.IF_OPERATOR_CONFIGURED),
    ],
)
async def test_a_vllm_server_marks_only_from_0_30_and_only_if_configured(version: str | None, status: TextWatermark) -> None:
    check, fake = make("http://localhost:8000/v1", EndpointDialect.OPEN_AI_COMPATIBLE)
    fake.vllm_version = version
    fake.intercept = lambda r: (
        OpenAiFake.json({"object": "list", "data": [{"id": "qwen3:14b", "owned_by": "vllm", "max_model_len": 32768}]})
        if r.url.path == "/v1/models"
        else None
    )

    report = await check.run()

    assert report.server == EndpointServer.VLLM
    assert report.server_version == version
    assert report.watermark.status == status
    assert report.context_length == 32768


async def test_an_sglang_server_is_asked_for_the_mark_and_a_refusal_is_said() -> None:
    check, fake = make("http://localhost:30000/v1", EndpointDialect.SGLANG)
    fake.intercept = lambda r: (
        OpenAiFake.error(
            400, {"object": "error", "message": "Watermarking is not enabled on this server.", "type": "BadRequestError"}
        )
        if '"watermark"' in r.body
        else None
    )

    report = await check.run()

    assert report.chat is True
    assert EndpointProblem.WATERMARK_REQUEST_REFUSED in report.problems
    assert report.watermark.requested is False
    assert any('"watermark"' in r.body for r in fake.requests)
    assert any(is_chat(r) and '"watermark"' not in r.body for r in fake.requests)


async def test_an_sglang_server_that_takes_the_request_keeps_it() -> None:
    check, _ = make("http://localhost:30000/v1", EndpointDialect.SGLANG)

    report = await check.run()

    assert report.watermark.requested is True
    assert report.watermark.status == TextWatermark.IF_OPERATOR_CONFIGURED


@pytest.mark.parametrize(
    ("base_url", "status"),
    [
        ("https://api.anthropic.com/v1", TextWatermark.MARKS),
        ("https://api.openai.com/v1", TextWatermark.IF_ACCOUNT_ENABLED),
        ("https://api.x.ai/v1", TextWatermark.IF_ACCOUNT_ENABLED),
        ("https://res.openai.azure.com/openai/v1", TextWatermark.UNKNOWN),
        ("https://api.mistral.ai/v1", TextWatermark.UNKNOWN),
        ("https://openrouter.ai/api/v1", TextWatermark.UNKNOWN),
    ],
)
async def test_the_cloud_is_known_by_its_host(base_url: str, status: TextWatermark) -> None:
    check, _ = make(base_url, EndpointDialect.OPEN_AI_COMPATIBLE, StaticTokenProvider("k"))

    report = await check.run()

    assert report.watermark.status == status


async def test_the_x_watermark_header_is_read() -> None:
    check, fake = make("https://api.x.ai/v1", EndpointDialect.OPEN_AI_COMPATIBLE, StaticTokenProvider("k"))
    fake.chat_headers["x-watermark"] = "true"

    report = await check.run()

    assert report.watermark.confirmed is True


async def test_the_vision_probe_runs_only_when_asked() -> None:
    check, fake = make()
    without = await check.run()
    assert without.vision is None
    assert not any("image_url" in r.body for r in fake.requests)

    asked, asked_fake = make()
    asked_fake.answers.extend([OpenAiFake.text("OK"), CALL, OpenAiFake.text("Green.")])
    with_picture = await asked.run(EndpointCheckOptions(probe_vision=True))
    assert with_picture.vision is True
    assert any("image_url" in r.body for r in asked_fake.requests)


async def seeing(answer: str, reasoning: str | None = None) -> tuple[EndpointReport, OpenAiFake]:
    """The probe against a model that answers the picture with `answer`."""
    check, fake = make()
    fake.answers.extend([OpenAiFake.text("OK"), CALL, OpenAiFake.text(answer, reasoning)])
    report = await check.run(EndpointCheckOptions(probe_vision=True))
    return report, fake


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("Green.", True),
        ("green", True),
        ("It is GREEN", True),
        ("Blue", False),
        ("I cannot see images.", False),
        ("", False),
        ("greenish", False),
    ],
)
async def test_the_vision_probe_the_answer_gives_vision(answer: str, expected: bool) -> None:
    assert (await seeing(answer))[0].vision is expected


async def test_the_vision_probe_reads_the_answer_not_the_reasoning() -> None:
    assert (await seeing("", "The picture is green, I think."))[0].vision is False
    assert (await seeing("Green", "Hmm, blue?"))[0].vision is True


async def test_the_vision_probe_sends_a_64x64_green_png_as_an_image_part_and_leaves_room_for_a_reasoning_model() -> None:
    _, fake = await seeing("Green")
    picture = next(r for r in fake.requests if is_chat(r) and "image_url" in r.body).json()
    assert picture["max_tokens"] == 256
    parts = picture["messages"][0]["content"]
    assert next(p for p in parts if p["type"] == "text")["text"] == "What colour is this picture? One word."
    url = next(p for p in parts if p["type"] == "image_url")["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    data = base64.b64decode(url[len("data:image/png;base64,") :])
    assert int.from_bytes(data[16:20], "big") == 64  # width
    assert int.from_bytes(data[20:24], "big") == 64  # height
    # The same literal as in the .NET tests: the two SDKs send the same picture.
    assert hashlib.sha256(data).hexdigest() == "931d03be1da351bf941b2244ee433b9e69215f8294432340c1c64ab818d2a119"


async def test_the_vision_probe_is_false_on_an_api_error() -> None:
    check, fake = make()
    fake.answers.extend([OpenAiFake.text("OK"), CALL])
    fake.intercept = lambda r: OpenAiFake.error(400, "images are not supported") if is_chat(r) and "image_url" in r.body else None
    assert (await check.run(EndpointCheckOptions(probe_vision=True))).vision is False


# ---- Ollama's context length ----


def loaded(name: str, length: int) -> dict[str, Any]:
    return {"models": [{"name": name, "model": name, "context_length": length}]}


async def test_num_ctx_of_the_model_wins_over_api_ps() -> None:
    check, fake = make()
    fake.ollama_show = {"model_info": {"qwen3.context_length": 40960}, "parameters": "num_ctx 16384"}
    fake.ollama_ps = loaded("qwen3:14b", 4096)
    report = await check.run()
    assert report.context_length == 16384
    assert EndpointProblem.OLLAMA_DEFAULT_CONTEXT not in report.problems


async def test_without_num_ctx_the_loaded_models_length_in_api_ps_is_the_running_one_after_the_chat_probe() -> None:
    check, fake = make()
    fake.ollama_show = {"model_info": {"qwen3.context_length": 40960}, "parameters": "temperature 0.6"}
    fake.ollama_ps = {
        "models": [{"name": "other:1b", "context_length": 2048}, {"name": "x", "model": "qwen3:14b", "context_length": 8192}]
    }
    report = await check.run()
    assert report.context_length == 8192
    assert report.model_context_length == 40960
    assert EndpointProblem.OLLAMA_DEFAULT_CONTEXT not in report.problems
    order = ["chat" if is_chat(r) else "/".join(r.url.path.split("/")[-2:]) for r in fake.requests]
    assert order.index("api/ps") > len(order) - 1 - order[::-1].index("chat")


async def test_the_persons_setting_wins_over_api_ps() -> None:
    check, fake = make()
    fake.ollama_show = {"parameters": "temperature 0.6"}
    fake.ollama_ps = loaded("qwen3:14b", 8192)
    assert (await check.run(EndpointCheckOptions(context_length=32000))).context_length == 32000


async def test_api_ps_without_the_model_leaves_the_length_unknown_and_the_problem() -> None:
    check, fake = make()
    fake.ollama_show = {"model_info": {"qwen3.context_length": 40960}, "parameters": "temperature 0.6"}
    fake.ollama_ps = loaded("other:1b", 8192)
    report = await check.run()
    assert report.context_length is None
    assert EndpointProblem.OLLAMA_DEFAULT_CONTEXT in report.problems


async def test_a_failing_api_ps_leaves_the_length_unknown_and_the_problem() -> None:
    check, fake = make()
    fake.ollama_show = {"model_info": {"qwen3.context_length": 40960}, "parameters": "temperature 0.6"}
    report = await check.run()  # the fake answers 404
    assert report.context_length is None
    assert report.model_context_length == 40960
    assert EndpointProblem.OLLAMA_DEFAULT_CONTEXT in report.problems


# ---- the report ----


async def test_the_report_round_trips_as_json() -> None:
    check, fake = make()
    fake.ollama_show = {"parameters": "num_ctx 8192"}
    report = await check.run()

    back = EndpointReport.from_json(report.to_json())

    assert back.to_json() == report.to_json()
    assert '"watermark":{"status":"Never"' in report.to_json()
    assert back.context_length == 8192
    assert back == report
    # .NET's keys, in .NET's order, and its enum strings.
    data = json.loads(report.to_json())
    assert list(data) == [
        "baseUrl",
        "model",
        "checkedAt",
        "server",
        "serverVersion",
        "dialect",
        "reachable",
        "keyAccepted",
        "models",
        "chat",
        "usage",
        "toolCalls",
        "vision",
        "thinksWhenOff",
        "effortLevels",
        "contextLength",
        "modelContextLength",
        "pictures",
        "watermark",
        "problems",
    ]
    assert data["server"] == "Ollama"
    assert data["dialect"] == "ollama"
    assert data["vision"] is None
    assert list(data["watermark"]) == ["status", "source", "checked", "requested", "confirmed"]
    assert data["checkedAt"].endswith("Z")


def test_a_dotnet_report_reads_back() -> None:
    dotnet = (
        '{"baseUrl":"http://localhost:11434/v1","model":"m","checkedAt":"2026-11-14T10:20:30.1234567+00:00","server":"Ollama",'
        '"serverVersion":null,"dialect":"ollama","reachable":true,"keyAccepted":true,"models":["m"],"chat":true,"usage":true,'
        '"toolCalls":false,"vision":null,"contextLength":null,"modelContextLength":40960,"pictures":false,'
        '"watermark":{"status":"Never","source":"https://github.com/ollama/ollama","checked":"2026-11-14","requested":false,"confirmed":null},'
        '"problems":["NoToolCalls","OllamaDefaultContext"]}'
    )

    report = EndpointReport.from_json(dotnet)

    assert report.server == EndpointServer.OLLAMA
    assert report.chat_only is True
    assert report.problems == (EndpointProblem.NO_TOOL_CALLS, EndpointProblem.OLLAMA_DEFAULT_CONTEXT)
    assert report.checked_at == datetime(2026, 11, 14, 10, 20, 30, 123000, tzinfo=UTC)
    assert report.thinks_when_off is None  # a report saved without the field
    assert report.effort_levels is None


@pytest.mark.parametrize("text", ["[]", "null", '"report"', "3"])
def test_a_text_that_is_no_report_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match=r"Not an endpoint report\."):
        EndpointReport.from_json(text)


def test_a_report_with_unknown_values_reads_with_the_defaults() -> None:
    report = EndpointReport.from_json(
        '{"server":"Nope","checkedAt":"yesterday","models":["a",1],"watermark":{"status":"Weird"},"problems":["Failed","Nope",3],'
        '"contextLength":1.5,"modelContextLength":2048.0}'
    )

    assert report.server == EndpointServer.UNKNOWN
    assert report.checked_at == datetime(1970, 1, 1, tzinfo=UTC)
    assert report.models == ("a",)
    assert report.watermark.status == TextWatermark.UNKNOWN
    assert report.problems == (EndpointProblem.FAILED,)
    assert report.context_length is None
    assert report.model_context_length == 2048
    assert report.dialect == "openai-compatible"
    assert report.reachable is False


async def test_thinks_when_off_round_trips_and_a_report_without_it_reads_as_none() -> None:
    check, fake = make()
    fake.answers.extend([OpenAiFake.text("OK"), with_reasoning(CALL, "hmm")])
    report = await check.run()
    assert report.thinks_when_off is True
    assert json.loads(report.to_json())["thinksWhenOff"] is True
    assert EndpointReport.from_json(report.to_json()).thinks_when_off is True
    without = json.loads(report.to_json())
    del without["thinksWhenOff"]
    assert EndpointReport.from_json(json.dumps(without)).thinks_when_off is None


# ---- thinking under the off switch (F10) ----


def tool_probe(request: OpenAiFakeRequest) -> bool:
    return "report_ready" in request.body


async def test_a_probe_stream_that_reasons_under_none_gives_thinks_when_off_true_and_the_probe_sent_none() -> None:
    check, fake = make()
    fake.reasoning_field = "reasoning"
    fake.answers.extend([OpenAiFake.text("OK"), with_reasoning(CALL, "The user wants a call.")])
    report = await check.run()
    assert report.thinks_when_off is True
    assert next(r for r in fake.requests if tool_probe(r)).json()["reasoning_effort"] == "none"


async def test_a_probe_with_no_reasoning_gives_false() -> None:
    check, fake = make()
    fake.answers.extend([OpenAiFake.text("OK"), CALL])
    assert (await check.run()).thinks_when_off is False


async def test_a_dialect_with_no_switch_gives_none_even_when_reasoning_came() -> None:
    check, fake = make("http://localhost:1234/v1", EndpointDialect.LM_STUDIO)
    fake.answers.extend([OpenAiFake.text("OK"), with_reasoning(CALL, "hmm")])
    report = await check.run()
    assert report.thinks_when_off is None
    assert "reasoning_effort" not in next(r for r in fake.requests if tool_probe(r)).json()


async def test_a_chat_template_dialect_sends_its_off_switch_and_notes_the_reasoning_too() -> None:
    check, fake = make("http://localhost:8000/v1", EndpointDialect.VLLM)
    fake.answers.extend([OpenAiFake.text("OK"), with_reasoning(CALL, "hmm")])
    report = await check.run()
    assert report.thinks_when_off is True
    assert next(r for r in fake.requests if tool_probe(r)).json()["chat_template_kwargs"] == {"enable_thinking": False}


async def test_the_probe_keeps_the_real_off_switch_when_the_dialect_already_knows_the_model_thinks() -> None:
    fake = OpenAiFake()
    fake.answers.extend([OpenAiFake.text("OK"), CALL])
    check = EndpointCheck(
        ModelEndpoint(
            base_url="http://localhost:11434/v1",
            model="m",
            dialect=replace(EndpointDialect.OLLAMA, thinks_when_off=True),
            transport=fake.transport,
        )
    )
    await check.run()
    assert next(r for r in fake.requests if tool_probe(r)).json()["reasoning_effort"] == "none"


# ---- thinking levels the model does not have (Ollama with qwen3, 18 Dec 2026) ----


def no_levels() -> httpx2.Response:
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
    return [r for r in fake.requests if is_chat(r)]


def refuse_levels(fake: OpenAiFake) -> None:
    fake.intercept = lambda r: no_levels() if is_chat(r) and effort_of(r) in ("low", "medium", "high") else None


async def test_a_400_for_low_gives_effort_levels_false_the_probe_asked_one_token_at_low_then_without_it() -> None:
    check, fake = make()
    refuse_levels(fake)
    fake.answers.extend([OpenAiFake.text("OK"), CALL])
    report = await check.run()
    assert report.effort_levels is False
    assert report.usable is True
    probe = [r for r in chats_of(fake) if r.json().get("max_tokens") == 1 and effort_of(r) in ("low", None)][-2:]
    assert [effort_of(r) for r in probe] == ["low", None]


async def test_a_model_that_takes_low_gpt_oss_gives_true() -> None:
    check, fake = make()
    fake.answers.extend([OpenAiFake.text("OK"), CALL])
    report = await check.run()
    assert report.effort_levels is True
    assert len([r for r in chats_of(fake) if effort_of(r) == "low"]) == 1


async def test_another_error_leaves_it_unknown() -> None:
    check, fake = make()
    fake.intercept = lambda r: (
        OpenAiFake.error(500, {"error": {"message": "boom"}}) if is_chat(r) and effort_of(r) == "low" else None
    )
    fake.answers.extend([OpenAiFake.text("OK"), CALL])
    assert (await check.run()).effort_levels is None


@pytest.mark.parametrize(
    ("base_url", "dialect"),
    [("http://localhost:8000/v1", EndpointDialect.VLLM), ("http://localhost:1234/v1", EndpointDialect.LM_STUDIO)],
)
async def test_a_dialect_without_reasoning_effort_sends_no_level_probe_and_leaves_it_unknown(
    base_url: str, dialect: EndpointDialect
) -> None:
    check, fake = make(base_url, dialect)
    fake.answers.extend([OpenAiFake.text("OK"), CALL])
    report = await check.run()
    assert report.effort_levels is None
    assert [r for r in chats_of(fake) if effort_of(r) == "low"] == []


async def test_reasoning_left_in_the_answer_text_ended_by_think_counts_as_thinking_when_off_qwen3_4b() -> None:
    check, fake = make()
    refuse_levels(fake)
    fake.answers.extend([OpenAiFake.text("OK"), replace(CALL, content="Okay, the user wants a call.\n</think>\n\n")])
    report = await check.run()
    assert report.thinks_when_off is True
    assert report.effort_levels is False


async def test_effort_levels_round_trips_and_a_report_without_it_reads_as_none() -> None:
    check, fake = make()
    refuse_levels(fake)
    fake.answers.extend([OpenAiFake.text("OK"), CALL])
    report = await check.run()
    assert json.loads(report.to_json())["effortLevels"] is False
    assert EndpointReport.from_json(report.to_json()).effort_levels is False
    without = json.loads(report.to_json())
    del without["effortLevels"]
    assert EndpointReport.from_json(json.dumps(without)).effort_levels is None


# ---- pictures: what /models says, else the probe (F2) ----


def with_listing(fields: dict[str, Any], answers: Sequence[FakeOpenAiAnswer]) -> tuple[EndpointCheck, OpenAiFake]:
    fake = OpenAiFake()
    fake.models = ["vision-model"]
    fake.model_fields["vision-model"] = fields
    fake.answers.extend(answers)
    check = EndpointCheck(
        ModelEndpoint(
            base_url="https://openrouter.ai/api/v1",
            model="vision-model",
            dialect=EndpointDialect.OPEN_ROUTER,
            transport=fake.transport,
        )
    )
    return check, fake


PROBES = [OpenAiFake.text("OK"), CALL]


async def test_input_modalities_with_an_image_gives_vision_true_and_no_picture_is_sent() -> None:
    check, fake = with_listing({"architecture": {"input_modalities": ["text", "image"]}}, PROBES)
    report = await check.run(EndpointCheckOptions(probe_vision=True))
    assert report.vision is True
    assert not any("image_url" in r.body for r in fake.requests)


async def test_input_modalities_with_text_only_gives_vision_false_and_no_picture_is_sent() -> None:
    check, fake = with_listing({"architecture": {"input_modalities": ["text"]}}, PROBES)
    report = await check.run(EndpointCheckOptions(probe_vision=True))
    assert report.vision is False
    assert not any("image_url" in r.body for r in fake.requests)


async def test_the_listing_decides_even_when_the_check_was_not_asked_to_probe() -> None:
    check, _ = with_listing({"architecture": {"input_modalities": ["image", "text"]}}, PROBES)
    assert (await check.run()).vision is True


async def test_a_listing_that_does_not_say_leaves_it_to_the_probe() -> None:
    check, fake = with_listing({"architecture": {}}, [*PROBES, OpenAiFake.text("Green")])
    assert (await check.run(EndpointCheckOptions(probe_vision=True))).vision is True
    assert any("image_url" in r.body for r in fake.requests)


# ---- the presets and the versions ----


def test_every_preset_has_its_dialect_and_the_local_ones_their_loopback_base() -> None:
    assert [p.id for p in EndpointPreset.ALL] == [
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
    for p in EndpointPreset.ALL:
        assert p.dialect.name == p.id
    for p in (x for x in EndpointPreset.ALL if x.local):
        assert p.base_url is not None
        assert httpx2.URL(p.base_url).host == "localhost"
    for p in (x for x in EndpointPreset.ALL if x.base_url is not None and x.base_url.startswith("https:")):
        assert p.needs_key is True
    assert EndpointPreset.named("MISTRAL") is EndpointPreset.MISTRAL
    assert EndpointPreset.named("nope") is None
    assert EndpointPreset.named(None) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0.30.0", (0, 30, 0)),
        ("v0.5.22", (0, 5, 22)),
        ("0.33.0rc1+cu130", (0, 33, 0)),
        ("nightly", None),
        ("1", None),
        (None, None),
        ("  ", None),
    ],
)
def test_versions_read_as_numbers(text: str | None, expected: tuple[int, int, int] | None) -> None:
    assert TextWatermarks.parse(text) == expected


# ---- no model named yet, and where an address points ----


async def test_sends_nothing_to_a_model_before_the_pick_with_no_model_named_only_models_is_asked() -> None:
    fake = OpenAiFake()
    fake.models = ["llama3:8b", "qwen3:14b"]
    check = EndpointCheck(
        ModelEndpoint(base_url="http://localhost:11434/v1", model="", dialect=EndpointDialect.OLLAMA, transport=fake.transport)
    )

    report = await check.run(EndpointCheckOptions(probe_vision=True))

    assert len(fake.requests) == 1
    assert fake.requests[0].url.path == "/v1/models"
    assert not any(is_chat(r) for r in fake.requests)
    assert report.reachable is True
    assert report.key_accepted is True
    assert report.models == ("llama3:8b", "qwen3:14b")
    assert report.server == EndpointServer.OLLAMA
    assert report.model == ""
    assert report.chat is None
    assert report.usage is None
    assert report.tool_calls is None
    assert report.vision is None
    assert report.usable is False


async def test_before_the_pick_a_vllm_servers_version_is_still_read_after_it_the_probes_go_to_the_picked_model_only() -> None:
    fake = OpenAiFake()
    fake.models = ["a", "b"]
    fake.vllm_version = "0.31.0"
    open_check = EndpointCheck(
        ModelEndpoint(base_url="http://localhost:8000/v1", dialect=EndpointDialect.VLLM, transport=fake.transport)
    )
    before = await open_check.run()
    assert before.server_version == "0.31.0"
    assert [r.url.path for r in fake.requests] == ["/v1/models", "/version"]

    picked = EndpointCheck(
        ModelEndpoint(base_url="http://localhost:8000/v1", model="b", dialect=EndpointDialect.VLLM, transport=fake.transport)
    )
    fake.answers.extend([OpenAiFake.text("OK"), CALL, OpenAiFake.text("Green")])
    after = await picked.run(EndpointCheckOptions(probe_vision=True))
    assert after.model == "b"
    assert after.chat is True
    chats = [r for r in fake.requests if is_chat(r)]
    assert len(chats) == 3
    assert all(r.json()["model"] == "b" for r in chats)


async def test_keeps_a_model_the_endpoint_names() -> None:
    check, fake = make("http://localhost:11434/v1", EndpointDialect.OLLAMA, None, "qwen3:14b")
    fake.models = ["llama3:8b", "qwen3:14b"]

    report = await check.run()

    assert report.model == "qwen3:14b"
    assert all(r.json()["model"] == "qwen3:14b" for r in fake.requests if is_chat(r))


@pytest.mark.parametrize(
    ("url", "place"),
    [
        ("http://127.0.0.1:11434/v1", EndpointPlace.THIS_COMPUTER),
        ("http://[::1]:1234", EndpointPlace.THIS_COMPUTER),
        ("http://localhost:8000", EndpointPlace.THIS_COMPUTER),
        ("http://192.168.1.20", EndpointPlace.LOCAL_NETWORK),
        ("http://10.0.0.5", EndpointPlace.LOCAL_NETWORK),
        ("http://[fe80::1]", EndpointPlace.LOCAL_NETWORK),
        ("http://8.8.8.8", EndpointPlace.INTERNET),
        ("http://100.64.0.1", EndpointPlace.INTERNET),
    ],
)
async def test_place_of_decides_on_the_address(url: str, place: EndpointPlace) -> None:
    assert await EndpointCheck.place_of(url, never_resolves) == place
    assert await EndpointCheck.place_of(httpx2.URL(url), never_resolves) == place


@pytest.mark.parametrize(
    ("url", "addresses", "place"),
    [
        ("http://nas.local", ["192.168.1.5"], EndpointPlace.LOCAL_NETWORK),
        ("http://example.com", ["93.184.216.34"], EndpointPlace.INTERNET),
        ("http://nas.local", ["203.0.113.5"], EndpointPlace.INTERNET),  # a name that looks local but points outside
        ("http://llm.example", ["10.0.0.5", "8.8.8.8"], EndpointPlace.INTERNET),  # one public address makes it public
        ("http://llm.example", ["127.0.0.1", "10.0.0.5"], EndpointPlace.LOCAL_NETWORK),
        ("http://model-box", ["127.0.0.1"], EndpointPlace.THIS_COMPUTER),
        ("http://llm.example", [], EndpointPlace.INTERNET),
    ],
)
async def test_place_of_decides_a_name_on_the_addresses_it_resolves_to(
    url: str, addresses: list[str], place: EndpointPlace
) -> None:
    host = httpx2.URL(url).host
    assert await EndpointCheck.place_of(url, resolving({host: addresses})) == place


async def test_place_of_an_address_that_does_not_resolve_is_the_internet() -> None:
    assert await EndpointCheck.place_of("http://nowhere.example", resolving({})) == EndpointPlace.INTERNET


async def test_place_of_needs_an_address() -> None:
    resolver: Callable[[str], Awaitable[Sequence[str]]] = never_resolves
    with pytest.raises(TypeError):
        await EndpointCheck.place_of(None, resolver)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
    with pytest.raises(ValueError, match="Invalid URL"):
        await EndpointCheck.place_of("http://[::1/", resolver)
