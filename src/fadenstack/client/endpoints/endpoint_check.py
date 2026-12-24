"""Checks a person's own endpoint step by step, and the report that comes of it. TypeScript: `@fadenstack/client`
`endpoints/endpointCheck.ts`. .NET: `EndpointCheck`.

There is no `signal` (Python cancels the task). A report keeps its lists as tuples and its time as an aware UTC `datetime`
(TypeScript: arrays, and milliseconds since the epoch). `EndpointCheck.place_of` is a coroutine: it resolves the name, as .NET's
`PlaceOfAsync` does (see `host_scope`). Unreadable saved data is a `ValueError` (TypeScript: a `TypeError`).
"""

from __future__ import annotations

import json
import re
from contextlib import AsyncExitStack
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, NamedTuple, NoReturn, Self, cast
from urllib.parse import quote

import httpx2

from fadenstack.client.chat.types import (
    ChatMessage,
    ChatOptions,
    ContentPart,
    EndpointMarkingUpdate,
    FinishUpdate,
    ImageUrl,
    ImageUrlPart,
    JsonSchema,
    ReasoningEffort,
    ReasoningUpdate,
    TextPart,
    TextUpdate,
    ToolCallsUpdate,
    ToolChoiceMode,
    ToolDefinition,
    UsageUpdate,
    UserMessage,
)
from fadenstack.client.endpoints.direct_chat_client import DirectChatClient
from fadenstack.client.endpoints.endpoint import (
    EndpointDialect,
    EndpointServer,
    ModelEndpoint,
    ThinkingSwitch,
    endpoint_server_by_host,
)
from fadenstack.client.endpoints.endpoint_errors import (
    EndpointKeyRejectedError,
    EndpointModelNotFoundError,
    EndpointNotCompatibleError,
    EndpointOriginRefusedError,
    EndpointPlainHttpRefusedError,
    EndpointUnreachableError,
    ServerCertificateError,
)
from fadenstack.client.endpoints.endpoint_transport import (
    OPEN_AI_ERROR_404S,
    EndpointRequest,
    EndpointTransport,
    to_endpoint_error,
)
from fadenstack.client.endpoints.endpoint_url import endpoint_models, endpoint_root
from fadenstack.client.endpoints.host_scope import AddressResolver, AddressScope, host_scope
from fadenstack.client.endpoints.text_watermarks import EndpointWatermarkStatus, TextWatermark, TextWatermarks
from fadenstack.client.errors import FadenstackApiError, FadenstackError, FadenstackRateLimitedError

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "GREEN_PICTURE",
    "EndpointCheck",
    "EndpointCheckOptions",
    "EndpointPlace",
    "EndpointProblem",
    "EndpointReport",
    "EndpointReportData",
    "names_green",
]

Json = dict[str, Any]

_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)


class EndpointProblem(StrEnum):
    """What the check found wrong or worth saying, for the wizard to say in plain words. The strings are .NET's
    `EndpointProblem` names. TypeScript: the `EndpointProblem` object and its string union (same values)."""

    UNREACHABLE = "Unreachable"
    CERTIFICATE_NOT_TRUSTED = "CertificateNotTrusted"
    PLAIN_HTTP_REFUSED = "PlainHttpRefused"
    KEY_REJECTED = "KeyRejected"
    ORIGIN_REFUSED = "OriginRefused"
    NOT_COMPATIBLE = "NotCompatible"
    RATE_LIMITED = "RateLimited"
    MODEL_NOT_FOUND = "ModelNotFound"
    NO_TOOL_CALLS = "NoToolCalls"
    """The model answered, but no tool call came back: the agent can only talk ("chat only")."""
    NO_USAGE = "NoUsage"
    """A stream brought no usage figures: the token counts stay unknown."""
    CONTEXT_TOO_SHORT = "ContextTooShort"
    """The context is shorter than the instructions, tools and history need."""
    OLLAMA_DEFAULT_CONTEXT = "OllamaDefaultContext"
    """Ollama runs the model with its default context length, which cuts long prompts without a word."""
    WATERMARK_REQUEST_REFUSED = "WatermarkRequestRefused"
    """The server refused the request for its watermark; requests go without it."""
    KEY_UNENCRYPTED_ON_THIS_COMPUTER = "KeyUnencryptedOnThisComputer"
    """The key travels unencrypted, on this computer only (plain http to loopback; owner, 14 Nov)."""
    FAILED = "Failed"


class EndpointPlace(StrEnum):
    """Where an endpoint's address points (`EndpointCheck.place_of`). The strings are .NET's `EndpointPlace` names.
    TypeScript: the `EndpointPlace` object and its string union (same values)."""

    THIS_COMPUTER = "thisComputer"
    """Loopback: 127.0.0.0/8, ::1, `localhost`."""
    LOCAL_NETWORK = "localNetwork"
    """A private range: RFC 1918, link-local, fc00::/7."""
    INTERNET = "internet"
    """Anything else, CGNAT included."""


@dataclass(frozen=True, slots=True, kw_only=True)
class EndpointCheckOptions:
    """What the check is to do."""

    probe_vision: bool = False
    """Also send a small green picture and ask for its colour; the model sees pictures only if the answer says "green". The
    connection wizard sets it for the model the person picked. Skipped where /models says what the model takes in.
    TypeScript: `probeVision`."""
    context_length: int | None = None
    """The context length the person set, which wins over what the server says. TypeScript: `contextLength`."""
    required_context_tokens: int | None = None
    """About how many tokens the instructions, the tools and the history need: below it the check warns. TypeScript:
    `requiredContextTokens`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class EndpointReportData:
    """The fields of a report; absent values are None (`null` in the JSON, as .NET writes them)."""

    base_url: str
    """TypeScript: `baseUrl`."""
    model: str
    checked_at: datetime
    """When the check ran (UTC). TypeScript: `checkedAt` (ms since the epoch)."""
    server: EndpointServer
    server_version: str | None
    """TypeScript: `serverVersion`."""
    dialect: str
    """The dialect the check found fits (a preset's, or the server's own when the check recognised it)."""
    reachable: bool
    key_accepted: bool | None
    """Whether the key (or no key) was accepted; None when the check did not get that far. TypeScript: `keyAccepted`."""
    models: tuple[str, ...]
    """The models `/models` lists; empty when it lists none or has no such route."""
    chat: bool | None
    """Whether the chosen model answered a one-token streamed chat."""
    usage: bool | None
    """Whether a stream brought usage figures."""
    tool_calls: bool | None
    """Whether the model calls tools; False means the agent can only talk; None when the probe could not tell (it ended on the
    length limit, or was not run). TypeScript: `toolCalls`."""
    vision: bool | None
    """Whether the model saw a picture: what /models says it takes in, else its answer to a solid green picture named "green"
    (False for any other answer, an empty one, a refusal or an API error); None when not known."""
    thinks_when_off: bool | None
    """Whether the model thinks although the dialect's off switch was sent (the tool probe sends `reasoning_effort: "none"` and
    saw reasoning anyway: gpt-oss). None: the dialect sends no switch, or the probe did not run. Reports saved before this field
    read as None. TypeScript: `thinksWhenOff`."""
    effort_levels: bool | None = None
    """Whether the model takes a `reasoning_effort` level: False when the server answered `low` with a 400 that says the model has
    none (Ollama with qwen3), True when it took it, None when not known (another error, a dialect without that switch, or the
    probe did not run). Optional: reports saved before this field, and data an app makes, read as None. TypeScript:
    `effortLevels`."""
    context_length: int | None
    """The context length that applies: the person's, else the server's running setting (Ollama: the model's `num_ctx`, else
    the loaded model's length in `/api/ps`), else None (unknown). TypeScript: `contextLength`."""
    model_context_length: int | None
    """The model's own maximum, where the server says (Ollama's model_info, vLLM's max_model_len). TypeScript:
    `modelContextLength`."""
    pictures: bool
    """Pictures: off in standalone until D17 (owner, 14 Nov), so always False here."""
    watermark: EndpointWatermarkStatus
    problems: tuple[EndpointProblem, ...]


_SERVERS: Final = frozenset(str(s) for s in EndpointServer)
_PROBLEMS: Final = frozenset(str(p) for p in EndpointProblem)
_WATERMARKS: Final = frozenset(str(w) for w in TextWatermark)
_EXCESS_FRACTION: Final = re.compile(r"(\.[0-9]{6})[0-9]+")


@dataclass(frozen=True, slots=True, kw_only=True)
class EndpointReport(EndpointReportData):
    """The check's result: serialisable, so the app keeps it with the connection and the records cite it (F10). `to_json()`
    writes the same keys (camelCase) and enum strings as .NET's `EndpointReport.ToJson()`; `checked_at` is an ISO date-time in
    UTC (`...Z`) where .NET writes its own offset form, and `from_json` reads both. .NET: `EndpointReport`."""

    @classmethod
    def of(cls, data: EndpointReportData) -> Self:
        """A report with the fields of `data`. TypeScript: `new EndpointReport(data)`."""
        return cls(**{f.name: getattr(data, f.name) for f in fields(EndpointReportData)})

    @property
    def chat_only(self) -> bool:
        """The agent can only talk: the model calls no tools. TypeScript: `chatOnly`."""
        return self.tool_calls is False

    @property
    def usable(self) -> bool:
        """Everything the agent needs worked: reachable, the key, a chat."""
        return self.reachable and self.key_accepted is not False and self.chat is True

    def to_json(self) -> str:
        """The report as JSON, with .NET's keys in .NET's order. TypeScript: `toJson`."""
        w = self.watermark
        return json.dumps(
            {
                "baseUrl": self.base_url,
                "model": self.model,
                "checkedAt": self.checked_at.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "server": self.server,
                "serverVersion": self.server_version,
                "dialect": self.dialect,
                "reachable": self.reachable,
                "keyAccepted": self.key_accepted,
                "models": list(self.models),
                "chat": self.chat,
                "usage": self.usage,
                "toolCalls": self.tool_calls,
                "vision": self.vision,
                "thinksWhenOff": self.thinks_when_off,
                "effortLevels": self.effort_levels,
                "contextLength": self.context_length,
                "modelContextLength": self.model_context_length,
                "pictures": self.pictures,
                "watermark": {
                    "status": w.status,
                    "source": w.source,
                    "checked": w.checked,
                    "requested": w.requested,
                    "confirmed": w.confirmed,
                },
                "problems": list(self.problems),
            },
            separators=(",", ":"),
            ensure_ascii=False,
        )

    @classmethod
    def from_json(cls, text: str) -> Self:
        """A report from `to_json()`'s text (or .NET's); raises a `ValueError` when it is not one. TypeScript: `fromJson` (a
        `TypeError`)."""
        root: object = json.loads(text, parse_constant=_no_constant)
        if not isinstance(root, dict):
            raise ValueError("Not an endpoint report.")
        r = cast("Json", root)
        watermark = r.get("watermark")
        w = cast("Json", watermark) if isinstance(watermark, dict) else {}
        server = _text(r.get("server"))
        status = _text(w.get("status"))
        models = r.get("models")
        problems = r.get("problems")
        return cls(
            base_url=_text(r.get("baseUrl")),
            model=_text(r.get("model")),
            checked_at=_parse_date(_text(r.get("checkedAt"))),
            server=EndpointServer(server) if server in _SERVERS else EndpointServer.UNKNOWN,
            server_version=_text_or_none(r.get("serverVersion")),
            dialect=_text(r.get("dialect"), EndpointDialect.OPEN_AI_COMPATIBLE.name),
            reachable=r.get("reachable") is True,
            key_accepted=_flag(r.get("keyAccepted")),
            models=tuple(m for m in cast("list[object]", models) if isinstance(m, str)) if isinstance(models, list) else (),
            chat=_flag(r.get("chat")),
            usage=_flag(r.get("usage")),
            tool_calls=_flag(r.get("toolCalls")),
            vision=_flag(r.get("vision")),
            thinks_when_off=_flag(r.get("thinksWhenOff")),
            effort_levels=_flag(r.get("effortLevels")),
            context_length=_count(r.get("contextLength")),
            model_context_length=_count(r.get("modelContextLength")),
            pictures=r.get("pictures") is True,
            watermark=EndpointWatermarkStatus(
                status=TextWatermark(status) if status in _WATERMARKS else TextWatermark.UNKNOWN,
                source=_text_or_none(w.get("source")),
                checked=_text_or_none(w.get("checked")),
                requested=w.get("requested") is True,
                confirmed=_flag(w.get("confirmed")),
            ),
            problems=tuple(EndpointProblem(p) for p in cast("list[object]", problems) if isinstance(p, str) and p in _PROBLEMS)
            if isinstance(problems, list)
            else (),
        )


def _no_constant(name: str) -> NoReturn:
    raise ValueError(name)  # JSON has no NaN or Infinity


def _text(value: object, fallback: str = "") -> str:
    return value if isinstance(value, str) else fallback


def _text_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _flag(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _count(value: object) -> int | None:
    """A whole number (JSON has one number type, so 40960.0 counts), or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return int(value) if isinstance(value, float) and value.is_integer() else None


def _now() -> datetime:
    """Now, in whole milliseconds (TypeScript: `Date.now()`)."""
    now = datetime.now(UTC)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def _parse_date(text: str) -> datetime:
    """`Date.parse` for the forms a report carries (ISO 8601, with `Z` or an offset, any number of fraction digits), cut to
    milliseconds as JavaScript does; the epoch for anything else."""
    try:
        parsed = datetime.fromisoformat(_EXCESS_FRACTION.sub(r"\1", text))
    except ValueError:
        return _EPOCH
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).replace(microsecond=parsed.microsecond // 1000 * 1000)


_PROBE_TOOL: Final = "report_ready"

GREEN_PICTURE: Final = (
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAATElEQVR42u3PQQkAAAgAseufwqhG8C0MVmA1/SYgICAgICAgICAgICAgICAgICAgICAgICAg"
    "ICAgICAgICAgICAgICAgICAgICAgcFlT0gCXrcLQywAAAABJRU5ErkJggg=="
)
"""A 64x64 PNG of one solid green (#00A000) for the vision probe, base64 (SHA-256 of the bytes:
931d03be1da351bf941b2244ee433b9e69215f8294432340c1c64ab818d2a119; the .NET SDK carries the same bytes). A model that cannot see
the picture has nothing to name, and the probe asks it for the colour."""

_VISION_QUESTION: Final = "What colour is this picture? One word."
"""The probe's question: one line, the colour in one word."""

_VISION_MAX_TOKENS: Final = 256
"""Enough for a reasoning model to think and then answer; only the answer text is read."""

_TOOL_PROBE_MAX_TOKENS: Final = 1024
"""Room for a model that cannot stop thinking to reason and still make the call (gpt-oss reasons for 256 tokens and more)."""

_GREEN: Final = re.compile(r"\bgreen\b", re.IGNORECASE | re.ASCII)
_INT_32_MAX: Final = 2_147_483_647
_NUM_CTX: Final = re.compile(r"^[+-]?[0-9]+$", re.ASCII)
_SPACES: Final = re.compile(r"[ \t]+")


def names_green(answer: str | None) -> bool:
    """The model saw the picture when its answer names the colour: the word "green", whole, in any case."""
    return _GREEN.search(answer or "") is not None


class _Stop(NamedTuple):
    reachable: bool
    key_accepted: bool | None


class EndpointCheck:
    """Checks an endpoint step by step: `/models` (reachable, the key, the models), a one-token streamed chat (usage figures),
    the tool-call probe (a dummy function with `tool_choice: "required"`), optionally a picture (a green one: the model has to
    name the colour), the context length (Ollama's `/api/show` for the maximum and `/api/ps` for the length the loaded model
    runs with, vLLM's `/models`, LM Studio's own API, or the person's setting), and the text watermark status from the sourced
    table. Every request goes to the endpoint's own origin and nowhere else.

    There is **no local search** here (.NET's `FindLocalAsync`, which tries the loopback ports of Ollama, LM Studio, vLLM and
    llama.cpp): a browser may not scan ports, so in TypeScript the check covers only the configured origin, and so it does here.

    .NET: `EndpointCheck`."""

    def __init__(self, endpoint: ModelEndpoint) -> None:
        self._endpoint = endpoint

    @staticmethod
    def watermark_of(endpoint: ModelEndpoint) -> EndpointWatermarkStatus:
        """The text watermark status of an endpoint from the sourced table alone, by its host and dialect, with no request: what
        applies when no check report is at hand (a vLLM or SGLang server of unknown version: only if its operator configured
        it). .NET: `EndpointCheck.WatermarkOf`. TypeScript: `watermarkOf`."""
        if endpoint is None:  # pyright: ignore[reportUnnecessaryComparison]
            raise TypeError("An endpoint is needed.")
        dialect = endpoint.dialect if endpoint.dialect is not None else EndpointDialect.OPEN_AI_COMPATIBLE
        return TextWatermarks.for_(EndpointCheck.server_of(endpoint), None, dialect.request_watermark, None)

    @staticmethod
    async def place_of(url: str | httpx2.URL, resolve: AddressResolver | None = None) -> EndpointPlace:
        """Where an endpoint's address points, for the wizard's plain-http step (D3; OWASP ASVS 5.0 V12): decided on the
        addresses a name resolves to (`host_scope`; `resolve` is the resolver, the system's by default), so a name that
        resolves to one public address is the internet. An address that cannot be resolved is the internet too. The transport
        decides again on what it sends. .NET: `EndpointCheck.PlaceOfAsync`. TypeScript: `placeOf`, which sorts a name by its
        spelling because a browser cannot resolve it."""
        if url is None:  # pyright: ignore[reportUnnecessaryComparison]
            raise TypeError("An address is needed.")
        try:
            host = httpx2.URL(str(url)).host
        except httpx2.InvalidURL:
            raise ValueError(f"Invalid URL: {url}") from None
        scope = await host_scope(host, resolve)
        if scope == AddressScope.LOOPBACK:
            return EndpointPlace.THIS_COMPUTER
        return EndpointPlace.LOCAL_NETWORK if scope == AddressScope.PRIVATE else EndpointPlace.INTERNET

    @staticmethod
    def server_of(endpoint: ModelEndpoint) -> EndpointServer:
        """The kind of server behind an endpoint by its host and dialect alone, with no request. .NET:
        `EndpointCheck.ServerOf`. TypeScript: `serverOf`."""
        by_host = endpoint_server_by_host(endpoint.base_url) if endpoint.base_url else None
        if by_host is not None:
            return by_host
        return _by_dialect(endpoint.dialect if endpoint.dialect is not None else EndpointDialect.OPEN_AI_COMPATIBLE)

    async def run(self, options: EndpointCheckOptions | None = None) -> EndpointReport:
        """Runs the check. The connections it opens are closed when it ends."""
        async with AsyncExitStack() as stack:
            return await self._run(options if options is not None else EndpointCheckOptions(), stack)

    async def _run(self, options: EndpointCheckOptions, stack: AsyncExitStack) -> EndpointReport:  # noqa: PLR0915 -- one function, as in TypeScript
        endpoint = self._endpoint
        dialect = endpoint.dialect if endpoint.dialect is not None else EndpointDialect.OPEN_AI_COMPATIBLE
        model = endpoint.model or ""
        problems: list[EndpointProblem] = []
        server = endpoint_server_by_host(endpoint.base_url) or _by_dialect(dialect)
        report = EndpointReportData(
            base_url=str(endpoint.base_url),
            model=model,
            checked_at=_now(),
            server=server,
            server_version=None,
            dialect=dialect.name,
            reachable=False,
            key_accepted=None,
            models=(),
            chat=None,
            usage=None,
            tool_calls=None,
            vision=None,
            thinks_when_off=None,
            effort_levels=None,
            context_length=None,
            model_context_length=None,
            pictures=False,
            watermark=TextWatermarks.for_(server, None, dialect.request_watermark, None),
            problems=(),
        )
        transport = EndpointTransport(endpoint)
        stack.push_async_callback(transport.aclose)
        if endpoint.key is not None and httpx2.URL(str(endpoint.base_url)).scheme == "http":
            problems.append(EndpointProblem.KEY_UNENCRYPTED_ON_THIS_COMPUTER)  # said, even where it is allowed

        # 1. /models: reachable, the key, the models.
        listing: Json | None = None
        try:
            models, owner, listing = await _models_with_raw(transport)
            if server == EndpointServer.UNKNOWN:
                server = _recognise(owner, server)
            report = replace(report, reachable=True, key_accepted=True, models=tuple(models), server=server)
            if len(models) > 0 and len(model) > 0 and model not in models:
                problems.append(EndpointProblem.MODEL_NOT_FOUND)
        except EndpointNotCompatibleError:
            report = replace(report, reachable=True)  # some servers have no /models; the chat decides
        except Exception as e:
            stop = _stop_of(e, problems)
            if stop is None:
                raise
            return _finish(replace(report, reachable=stop.reachable, key_accepted=stop.key_accepted), problems)

        # The server's version where it says (vLLM's and SGLang's /version), for the watermark table. It sends nothing to a model.
        version: str | None = None
        if server in (EndpointServer.VLLM, EndpointServer.SGLANG):
            version = await _version_of(transport)

        # No model named yet (the wizard checks before the person picks one): nothing goes to a model the person did not
        # pick. The check ends with what /models said (reachable, the key, the models, the server); chat, usage, tools and
        # pictures stay unknown until a model is named. A server that lists no model goes on as before. .NET: the same block.
        if len(model) == 0 and len(report.models) > 0:
            return _finish(report, problems, version)

        # 2. A one-token streamed chat: does it answer, do usage figures come back?
        client = DirectChatClient(endpoint, transport)
        watermark_requested = dialect.request_watermark
        confirmed: bool | None = None
        try:
            usage, confirmed = await _probe_chat(client)
            report = replace(report, reachable=True, key_accepted=True, chat=True, usage=usage)
            if not usage:
                problems.append(EndpointProblem.NO_USAGE)
        except Exception as e:
            if watermark_requested and isinstance(e, FadenstackApiError) and e.status in (400, 422) and _mentions(e, "watermark"):
                # The server refused the request for its mark (not configured): requests go without it, the report says so.
                watermark_requested = False
                problems.append(EndpointProblem.WATERMARK_REQUEST_REFUSED)
                without = replace(endpoint, dialect=replace(dialect, request_watermark=False))
                without_transport = EndpointTransport(without)
                stack.push_async_callback(without_transport.aclose)
                client = DirectChatClient(without, without_transport)
                try:
                    usage, confirmed = await _probe_chat(client)
                    report = replace(report, reachable=True, key_accepted=True, chat=True, usage=usage)
                except Exception as again:
                    stop = _stop_of(_model_gone(again, listing), problems)
                    if stop is None:
                        raise
                    return _finish(
                        replace(report, reachable=stop.reachable, key_accepted=stop.key_accepted, chat=False),
                        problems,
                        version,
                        watermark_requested,
                        confirmed,
                    )
            else:
                stop = _stop_of(_model_gone(e, listing), problems)
                if stop is None:
                    raise
                return _finish(
                    replace(report, reachable=stop.reachable, key_accepted=stop.key_accepted, chat=False),
                    problems,
                    version,
                    watermark_requested,
                    confirmed,
                )

        # 3. The tool-call probe. It sends the dialect's own off switch (never the "lowest level" stand-in), and notes whether the
        # model reasoned anyway (thinks_when_off).
        off_taken = False
        try:
            tool_calls, thinks_when_off = await _probe_tools(client, dialect, endpoint, stack)
            report = replace(report, tool_calls=tool_calls, thinks_when_off=thinks_when_off)
            off_taken = True
        except FadenstackApiError as e:
            if e.status not in (400, 422, 500):
                raise
            report = replace(report, tool_calls=False)  # "does not support tools"
        if report.tool_calls is False:
            problems.append(EndpointProblem.NO_TOOL_CALLS)

        # 4. Pictures. Where /models says what the model takes in (OpenRouter's `architecture.input_modalities`), that decides and
        # no picture is sent. Otherwise, when asked for, a picture: only an answer that names the colour (green) counts; a model
        # that cannot see answers anyway.
        modalities = _input_modalities_of(listing, model)
        if modalities is not None:
            report = replace(report, vision="image" in modalities)
        elif options.probe_vision:
            try:
                parts: list[ContentPart] = [
                    TextPart(type="text", text=_VISION_QUESTION),
                    ImageUrlPart(type="image_url", image_url=ImageUrl(url=f"data:image/png;base64,{GREEN_PICTURE}")),
                ]
                picture: ChatMessage = UserMessage(role="user", content=parts)
                answer = await client.complete([picture], ChatOptions(max_tokens=_VISION_MAX_TOKENS))
                report = replace(report, vision=names_green(answer.text))  # the answer text only, not the reasoning
            except FadenstackApiError:
                report = replace(report, vision=False)

        # 5. Thinking levels: where the off switch was taken, one token at "low". A model with no levels (qwen3 on Ollama) gets a
        # 400 for it, and then Low, Medium and High send no field (effort_levels).
        if dialect.thinking == ThinkingSwitch.REASONING_EFFORT and off_taken:
            report = replace(report, effort_levels=await _probe_levels(endpoint, dialect, stack))

        # 6. The context length.
        running, maximum = await _context_of(transport, model, server, listing)
        context = options.context_length if options.context_length is not None else running
        report = replace(report, context_length=context, model_context_length=maximum)
        if server == EndpointServer.OLLAMA and options.context_length is None and running is None:
            problems.append(EndpointProblem.OLLAMA_DEFAULT_CONTEXT)
        have = context if context is not None else maximum
        if options.required_context_tokens is not None and have is not None and have < options.required_context_tokens:
            problems.append(EndpointProblem.CONTEXT_TOO_SHORT)
        return _finish(report, problems, version, watermark_requested, confirmed)


def _finish(
    report: EndpointReportData,
    problems: Sequence[EndpointProblem],
    version: str | None = None,
    requested: bool | None = None,
    confirmed: bool | None = None,
) -> EndpointReport:
    return EndpointReport.of(
        replace(
            report,
            server_version=version if version is not None else report.server_version,
            watermark=TextWatermarks.for_(
                report.server, version, requested if requested is not None else report.watermark.requested, confirmed
            ),
            problems=tuple(dict.fromkeys(problems)),
            pictures=False,  # standalone has no pictures until D17 (owner, 14 Nov)
        )
    )


def _model_gone(e: BaseException, listing: Json | None) -> BaseException:
    """A chat answered 404 with an OpenAI error object, where /models answered as an OpenAI list: the server has the chat API
    but not this model (OpenRouter's retired models). Any other error as it is. TypeScript: `modelGone`."""
    if listing is None or not isinstance(e, EndpointNotCompatibleError) or e not in OPEN_AI_ERROR_404S:
        return e
    gone = EndpointModelNotFoundError(e.status, "The endpoint does not have that model (404)", e.code)
    gone.from_endpoint = e.from_endpoint
    gone.endpoint_message = e.endpoint_message
    return gone


def _stop_of(e: BaseException, problems: list[EndpointProblem]) -> _Stop | None:
    """The problem an error means, and whether the check goes on; None for an error the check does not know."""

    def add(problem: EndpointProblem, reachable: bool, key_accepted: bool | None) -> _Stop:
        problems.append(problem)
        return _Stop(reachable, key_accepted)

    if isinstance(e, EndpointUnreachableError):
        return add(EndpointProblem.UNREACHABLE, False, None)
    if isinstance(e, ServerCertificateError):
        return add(EndpointProblem.CERTIFICATE_NOT_TRUSTED, False, None)
    if isinstance(e, EndpointPlainHttpRefusedError):
        return add(EndpointProblem.PLAIN_HTTP_REFUSED, False, None)
    if isinstance(e, EndpointKeyRejectedError):
        return add(EndpointProblem.KEY_REJECTED, True, False)
    if isinstance(e, EndpointOriginRefusedError):
        return add(EndpointProblem.ORIGIN_REFUSED, True, None)
    if isinstance(e, EndpointModelNotFoundError):
        return add(EndpointProblem.MODEL_NOT_FOUND, True, True)
    if isinstance(e, EndpointNotCompatibleError):
        return add(EndpointProblem.NOT_COMPATIBLE, True, None)
    if isinstance(e, FadenstackRateLimitedError):
        return add(EndpointProblem.RATE_LIMITED, True, True)
    if isinstance(e, FadenstackError):
        return add(EndpointProblem.FAILED, True, None)
    return None


def _mentions(e: FadenstackApiError, word: str) -> bool:
    # The endpoint's own words too: they are no longer in the message (sdk 0.3.1-rc.4), and only this check reads them.
    return (
        word in e.message.lower()
        or (e.endpoint_message is not None and word in e.endpoint_message.lower())
        or (e.code is not None and word in e.code.lower())
    )


async def _probe_chat(client: DirectChatClient) -> tuple[bool, bool | None]:
    usage = False
    confirmed: bool | None = None
    async for update in client.stream([UserMessage(role="user", content="Reply with OK.")], ChatOptions(max_tokens=1)):
        if isinstance(update, UsageUpdate):
            usage = True
        if isinstance(update, EndpointMarkingUpdate):
            confirmed = update.marking.confirmed
    return usage, confirmed


async def _probe_tools(
    chat: DirectChatClient, dialect: EndpointDialect, endpoint: ModelEndpoint, stack: AsyncExitStack
) -> tuple[bool | None, bool | None]:
    """The tool-call probe: `tool_calls` is True when the model calls the tool, False only when it finished its answer
    ("stop") without a call, None when that is not known (the answer ended on the length limit, or with no finish reason, for
    example while thinking). `thinks_when_off` says whether reasoning came although the off switch (`reasoning_effort:
    "none"`) was sent; None when the dialect sends no switch."""
    options = ChatOptions(
        tools=[
            ToolDefinition(
                name=_PROBE_TOOL,
                description="Reports that the assistant is ready. Call it now.",
                parameters=JsonSchema(type="object", properties={}),
            )
        ],
        tool_choice=ToolChoiceMode.REQUIRED,
        max_tokens=_TOOL_PROBE_MAX_TOKENS,
        reasoning_effort=ReasoningEffort.NONE,
    )
    client = chat
    if dialect.thinks_when_off:
        # A dialect that already knows the model thinks would send "low" for "none": the probe asks with the real off switch.
        bare = replace(endpoint, dialect=replace(dialect, thinks_when_off=False))
        bare_transport = EndpointTransport(bare)
        stack.push_async_callback(bare_transport.aclose)
        client = DirectChatClient(bare, bare_transport)
    called = False
    finished = False
    reasoned = False
    answer_text = ""
    asked = [UserMessage(role="user", content=f"Call the tool {_PROBE_TOOL} now, with no arguments.")]
    async for update in client.stream(asked, options):
        if isinstance(update, ToolCallsUpdate) and any(c.name == _PROBE_TOOL for c in update.calls):
            called = True
        if isinstance(update, FinishUpdate) and update.reason == "stop":
            finished = True
        if isinstance(update, ReasoningUpdate) and update.text.strip() != "":
            reasoned = True
        if isinstance(update, TextUpdate) and len(answer_text) < _THINK_END_SCAN:
            answer_text += update.text
    # A model that cannot stop thinking, told "none", may write its reasoning into the answer, ended by `</think>` (qwen3:4b on
    # Ollama 0.17): it reasoned too.
    if _THINK_END in answer_text:
        reasoned = True
    return (True if called else False if finished else None), (None if dialect.thinking == ThinkingSwitch.NONE else reasoned)


_THINK_END: Final = "</think>"
"""The end of a reasoning block that a server left in the answer text."""
_THINK_END_SCAN: Final = 64 * 1024
"""How much of the probe's answer text is searched for it (the probe allows `_TOOL_PROBE_MAX_TOKENS` tokens)."""


async def _probe_levels(endpoint: ModelEndpoint, dialect: EndpointDialect, stack: AsyncExitStack) -> bool | None:
    """Whether the model takes a thinking level: one token at `low`. False when the endpoint refused it as a level the model
    does not have (the chat client then sent the request again without it), True when it took it, None on any other error."""
    # Its own client, with the levels assumed and the real off switch, so the answer is about "low" itself.
    probe = replace(endpoint, dialect=replace(dialect, thinks_when_off=False, effort_levels=True))
    transport = EndpointTransport(probe)
    stack.push_async_callback(transport.aclose)
    client = DirectChatClient(probe, transport)
    try:
        await client.complete(
            [UserMessage(role="user", content="Reply with OK.")],
            ChatOptions(max_tokens=1, reasoning_effort=ReasoningEffort.LOW),
        )
    except FadenstackError:
        return False if client.effort_levels_refused else None
    return not client.effort_levels_refused


def _parse_json(text: str) -> object:
    return json.loads(text, parse_constant=_no_constant)


async def _models_with_raw(transport: EndpointTransport) -> tuple[list[str], str | None, Json]:
    parsed = await _get_json(transport, endpoint_models(transport.base))
    data: object = cast("Json", parsed).get("data") if isinstance(parsed, dict) else None
    if not isinstance(parsed, dict) or not isinstance(data, list):
        raise EndpointNotCompatibleError(200, "The endpoint's /models is not an OpenAI model list.")
    models: list[str] = []
    owner: str | None = None
    for item in cast("list[object]", data):
        if isinstance(item, dict):
            entry = cast("Json", item)
            identifier = entry.get("id")
            if isinstance(identifier, str):
                models.append(identifier)
                owned_by = entry.get("owned_by")
                if owner is None and isinstance(owned_by, str):
                    owner = owned_by
    return models, owner, cast("Json", parsed)


def _input_modalities_of(listing: Json | None, model: str) -> list[str] | None:
    """What a model takes in, as /models says it (`architecture.input_modalities`, e.g. `["text", "image"]`); None where the
    listing does not say, so the probe decides."""
    data = listing.get("data") if listing is not None else None
    for item in cast("list[object]", data) if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        entry = cast("Json", item)
        if entry.get("id") != model:
            continue
        architecture = entry.get("architecture")
        modalities = cast("Json", architecture).get("input_modalities") if isinstance(architecture, dict) else None
        if isinstance(modalities, list):
            return [m.lower() for m in cast("list[object]", modalities) if isinstance(m, str)]
        return None
    return None


async def _get_json(transport: EndpointTransport, url: httpx2.URL, body: Json | None = None) -> object:
    headers = {"accept": "application/json"}
    if body is not None:
        headers["content-type"] = "application/json"
    text_body = json.dumps(body, separators=(",", ":"), ensure_ascii=False) if body is not None else None
    response, text = await transport.request(
        url, lambda _: EndpointRequest("GET" if body is None else "POST", headers, text_body)
    )
    if not response.is_success:
        raise to_endpoint_error(response, text, transport.endpoint.key is not None)
    try:
        return _parse_json(text)
    except (ValueError, RecursionError):
        raise EndpointNotCompatibleError(response.status_code, "The endpoint's answer is not JSON.") from None


async def _version_of(transport: EndpointTransport) -> str | None:
    try:
        parsed = await _get_json(transport, endpoint_root(transport.base, "version"))
    except FadenstackError:
        return None
    version = cast("Json", parsed).get("version") if isinstance(parsed, dict) else None
    return version if isinstance(version, str) else None


def _int32(value: object) -> int | None:
    number = _count(value)
    return number if number is not None and abs(number) <= _INT_32_MAX else None


async def _context_of(
    transport: EndpointTransport, model: str, server: EndpointServer, listing: Json | None
) -> tuple[int | None, int | None]:
    """The running context length and the model's maximum, where the server says."""
    none: tuple[int | None, int | None] = (None, None)
    try:
        if server == EndpointServer.OLLAMA:
            show = await _get_json(transport, endpoint_root(transport.base, "api/show"), {"model": model})
            if not isinstance(show, dict):
                return none
            shown = cast("Json", show)
            maximum: int | None = None
            info = shown.get("model_info")
            if isinstance(info, dict):
                for name, value in cast("Json", info).items():
                    if name.endswith(".context_length") and _int32(value) is not None:
                        maximum = _int32(value)
            running: int | None = None
            parameters = shown.get("parameters")
            if isinstance(parameters, str):
                for line in parameters.split("\n"):
                    parts = [p for p in _SPACES.split(line) if p != ""]
                    if len(parts) == 2 and parts[0] == "num_ctx" and _NUM_CTX.fullmatch(parts[1]):
                        running = int(parts[1])
            # No num_ctx in the model: the server's own default (OLLAMA_CONTEXT_LENGTH) applies, which only /api/ps of the
            # loaded model shows.
            if running is None:
                running = await _ollama_running(transport, model)
            return running, maximum
        if server in (EndpointServer.VLLM, EndpointServer.SGLANG):
            if listing is None:
                return none
            data = listing.get("data")
            for item in cast("list[object]", data) if isinstance(data, list) else []:
                if isinstance(item, dict):
                    entry = cast("Json", item)
                    length = _int32(entry.get("max_model_len"))
                    if entry.get("id") == model and length is not None:
                        return length, length  # the server runs with it
            return none
        if server == EndpointServer.LM_STUDIO:
            info = await _get_json(transport, endpoint_root(transport.base, f"api/v0/models/{quote(model, safe='')}"))
            fields_ = cast("Json", info) if isinstance(info, dict) else {}
            return _int32(fields_.get("loaded_context_length")), _int32(fields_.get("max_context_length"))
        return none
    except FadenstackError:
        return none


async def _ollama_running(transport: EndpointTransport, model: str) -> int | None:
    """The length Ollama runs the loaded model with (`/api/ps`, after the chat probe loaded it); None when it does not say."""
    try:
        ps = await _get_json(transport, endpoint_root(transport.base, "api/ps"))
    except FadenstackError:
        return None
    models = cast("Json", ps).get("models") if isinstance(ps, dict) else None

    def same(name: object) -> bool:
        return isinstance(name, str) and name in (model, f"{model}:latest")

    for item in cast("list[object]", models) if isinstance(models, list) else []:
        if isinstance(item, dict):
            entry = cast("Json", item)
            length = _int32(entry.get("context_length"))
            if (same(entry.get("name")) or same(entry.get("model"))) and length is not None:
                return length
    return None


def _by_dialect(dialect: EndpointDialect) -> EndpointServer:
    return {
        "openai": EndpointServer.OPEN_AI,
        "azure-openai": EndpointServer.AZURE_OPEN_AI,
        "ollama": EndpointServer.OLLAMA,
        "lm-studio": EndpointServer.LM_STUDIO,
        "vllm": EndpointServer.VLLM,
        "sglang": EndpointServer.SGLANG,
        "llama.cpp": EndpointServer.LLAMA_CPP,
        "litellm": EndpointServer.LITE_LLM,
        "openrouter": EndpointServer.OPEN_ROUTER,
        "mistral": EndpointServer.MISTRAL,
    }.get(dialect.name, EndpointServer.UNKNOWN)


def _recognise(owner: str | None, fallback: EndpointServer) -> EndpointServer:
    """The server by `/models`' `owned_by`, where it says one."""
    match owner.lower() if owner is not None else None:
        case "vllm":
            return EndpointServer.VLLM
        case "sglang":
            return EndpointServer.SGLANG
        case "llamacpp" | "llama.cpp":
            return EndpointServer.LLAMA_CPP
        case _:
            return fallback
