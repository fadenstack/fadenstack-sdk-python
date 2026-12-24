"""The person's own model endpoint, for standalone mode: any server that speaks the OpenAI chat completions API, such as Ollama,
LM Studio, vLLM, an OpenAI-compatible cloud. TypeScript: `@fadenstack/client` `endpoints/endpoint.ts`. .NET: `ModelEndpoint`.

The transport rules (OWASP ASVS 5.0 V12, V13): https, or plain http to this device (loopback); plain http to a private
network only with `allow_plain_http_in_lan`; a key never over plain http; no redirect to another origin.

TypeScript's `fetch` option is `transport` here (an `httpx2` transport, PORTING.md section 5), and its `*Ms` durations are
`timedelta`s. The built-in dialects and presets are class attributes (`EndpointDialect.OLLAMA`,
`EndpointPreset.OPEN_AI`); `EndpointDialect.ALL` and `EndpointPreset.ALL` list them in TypeScript's order.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, ClassVar, Final

import httpx2

if TYPE_CHECKING:
    from fadenstack.client.auth.tokens import TokenProvider
    from fadenstack.client.endpoints.host_scope import AddressResolver
    from fadenstack.client.logging import FadenstackLogger

__all__ = [
    "EndpointDialect",
    "EndpointPreset",
    "EndpointServer",
    "KeyHeader",
    "MaxTokensField",
    "ModelEndpoint",
    "ThinkingSwitch",
    "WatermarkSwitchOff",
    "endpoint_server_by_host",
]

_DEFAULT_TIMEOUT: Final = timedelta(minutes=5)


class MaxTokensField(StrEnum):
    """Which field caps an answer's length. The strings are .NET's `MaxTokensField` names, so settings travel between the
    SDKs. TypeScript: the string union `MaxTokensField` (same values)."""

    MAX_TOKENS = "MaxTokens"
    """`max_tokens`: most servers."""
    MAX_COMPLETION_TOKENS = "MaxCompletionTokens"
    """`max_completion_tokens`: OpenAI and Azure OpenAI, whose reasoning models refuse `max_tokens`."""


class ThinkingSwitch(StrEnum):
    """How the request says how much the model reasons (`ChatOptions.reasoning_effort`). TypeScript: the string union
    `ThinkingSwitch` (same values)."""

    NONE = "None"
    """Not sent: the model's own default."""
    REASONING_EFFORT = "ReasoningEffort"
    """OpenAI's `reasoning_effort` (`none`, `low`, `medium`, `high`)."""
    CHAT_TEMPLATE_KWARGS = "ChatTemplateKwargs"
    """The chat template's own switch, `chat_template_kwargs.enable_thinking` (Qwen and others on vLLM, SGLang, llama.cpp):
    `false` for no reasoning, `true` for any level, which also goes as `reasoning_effort` (`low`, `medium` or `high`) for a model
    that reads it (gpt-oss); a model whose template does not (Qwen3) thinks the same at every level."""


class WatermarkSwitchOff(StrEnum):
    """How a request asks a server to leave its text watermark off; sent only for calls no person reads
    (`ChatOptions.unread`, F10). The strings are .NET's `WatermarkSwitchOff` names. TypeScript: the string union
    `WatermarkSwitchOff` (same values)."""

    NONE = "None"
    """The server has no such switch, or the SDK never sends it."""
    WATERMARKING_FALSE = "WatermarkingFalse"
    """`watermarking: false`: vLLM (0.30+) and TensorRT-LLM."""
    WATERMARK_ENABLED_FALSE = "WatermarkEnabledFalse"
    """`watermark: {"enabled": false}`: SGLang (0.5.22+)."""


class KeyHeader(StrEnum):
    """Which header carries the key. TypeScript: the string union `KeyHeader` (same values)."""

    BEARER = "Bearer"
    """`Authorization: Bearer {key}`."""
    API_KEY = "ApiKey"
    """`api-key: {key}`: Azure OpenAI's API keys."""


@dataclass(frozen=True, slots=True, kw_only=True)
class EndpointDialect:
    """What a kind of OpenAI-compatible server expects in a chat request where they differ: the length field, the thinking
    switch, whether a stream may ask for usage figures, the key's header, and whether the request asks for the server's text
    watermark. A preset or the endpoint check picks one; an app may keep it with the endpoint. A frozen value: make a variant
    with `dataclasses.replace(EndpointDialect.SGLANG, request_watermark=False)`. .NET: `EndpointDialect`."""

    name: str
    """The dialect's name, as kept in settings: `openai`, `ollama`, `vllm`, ..."""
    max_tokens: MaxTokensField = MaxTokensField.MAX_TOKENS
    """TypeScript: `maxTokens`."""
    thinking: ThinkingSwitch = ThinkingSwitch.NONE
    stream_usage: bool = True
    """Whether a streamed request sends `stream_options.include_usage` (servers that refuse unknown fields may not take it).
    TypeScript: `streamUsage`."""
    key_header: KeyHeader = KeyHeader.BEARER
    """TypeScript: `keyHeader`."""
    extra_high_effort: bool = False
    """Whether `reasoning_effort` may say `xhigh`; elsewhere the highest level is sent as `high`. TypeScript:
    `extraHighEffort`."""
    request_watermark: bool = False
    """Whether every request for text people read asks the server for its text watermark: SGLang's per-request `watermark`
    setting (`{"enabled": true}`; part of D18, owner 14 Nov). Other servers mark, or not, by their own configuration.
    TypeScript: `requestWatermark`."""
    watermark_switch_off: WatermarkSwitchOff = WatermarkSwitchOff.NONE
    """How a request for an answer no person reads (`ChatOptions.unread`) asks the server to leave its watermark off. Never
    sent for text people read (owner, 14 Nov; part of D18). TypeScript: `watermarkSwitchOff`."""
    thinks_when_off: bool | None = None
    """The check found that the model thinks although the off switch was sent (gpt-oss ignores `reasoning_effort: "none"`; it
    knows only low, medium and high). With a `REASONING_EFFORT` switch, Off then sends `low`, the lowest level the model has,
    or no field where the model has no levels (`effort_levels` False: the server then keeps the reasoning out of the answer);
    a `CHAT_TEMPLATE_KWARGS` switch has no lower level and still sends the off switch. Set from the check's report
    (`EndpointReport.thinks_when_off`); None means no. TypeScript: `thinksWhenOff`. .NET: `EndpointDialect.ThinksWhenOff`."""
    effort_levels: bool | None = None
    """False: the model takes no `reasoning_effort` level, only the off switch (Ollama with qwen3 answers 400, `think value
    "low" is not supported for this model`). Low, medium and high then send no field, so the model thinks as it does by
    default. Set from the check's report (`EndpointReport.effort_levels`), or by the chat client after that answer; None means
    the levels are sent. TypeScript: `effortLevels`. .NET: `EndpointDialect.EffortLevels`."""

    OPEN_AI_COMPATIBLE: ClassVar[EndpointDialect]
    """Any server that speaks the OpenAI chat completions API: nothing beyond the common fields. TypeScript:
    `openAiCompatible`."""
    OPEN_AI: ClassVar[EndpointDialect]
    AZURE_OPEN_AI: ClassVar[EndpointDialect]
    """Azure OpenAI's v1 API (`https://{resource}.openai.azure.com/openai/v1`) with an API key."""
    OLLAMA: ClassVar[EndpointDialect]
    LM_STUDIO: ClassVar[EndpointDialect]
    VLLM: ClassVar[EndpointDialect]
    SGLANG: ClassVar[EndpointDialect]
    LLAMA_CPP: ClassVar[EndpointDialect]
    LITE_LLM: ClassVar[EndpointDialect]
    OPEN_ROUTER: ClassVar[EndpointDialect]
    MISTRAL: ClassVar[EndpointDialect]
    """Mistral's API, which refuses fields it does not know: no thinking switch, no usage request."""
    ALL: ClassVar[tuple[EndpointDialect, ...]]
    """Every built-in dialect."""

    @staticmethod
    def named(name: str | None) -> EndpointDialect:
        """The built-in dialect of that name (case does not matter), or the plain OpenAI-compatible one when there is none."""
        wanted = (name or "").lower()
        return next((d for d in EndpointDialect.ALL if d.name.lower() == wanted), EndpointDialect.OPEN_AI_COMPATIBLE)


EndpointDialect.OPEN_AI_COMPATIBLE = EndpointDialect(name="openai-compatible")
EndpointDialect.OPEN_AI = EndpointDialect(
    name="openai",
    max_tokens=MaxTokensField.MAX_COMPLETION_TOKENS,
    thinking=ThinkingSwitch.REASONING_EFFORT,
    extra_high_effort=True,
)
EndpointDialect.AZURE_OPEN_AI = EndpointDialect(
    name="azure-openai",
    max_tokens=MaxTokensField.MAX_COMPLETION_TOKENS,
    thinking=ThinkingSwitch.REASONING_EFFORT,
    key_header=KeyHeader.API_KEY,
    extra_high_effort=True,
)
EndpointDialect.OLLAMA = EndpointDialect(name="ollama", thinking=ThinkingSwitch.REASONING_EFFORT)
EndpointDialect.LM_STUDIO = EndpointDialect(name="lm-studio")
EndpointDialect.VLLM = EndpointDialect(
    name="vllm", thinking=ThinkingSwitch.CHAT_TEMPLATE_KWARGS, watermark_switch_off=WatermarkSwitchOff.WATERMARKING_FALSE
)
EndpointDialect.SGLANG = EndpointDialect(
    name="sglang",
    thinking=ThinkingSwitch.CHAT_TEMPLATE_KWARGS,
    request_watermark=True,
    watermark_switch_off=WatermarkSwitchOff.WATERMARK_ENABLED_FALSE,
)
EndpointDialect.LLAMA_CPP = EndpointDialect(name="llama.cpp", thinking=ThinkingSwitch.CHAT_TEMPLATE_KWARGS)
EndpointDialect.LITE_LLM = EndpointDialect(name="litellm", thinking=ThinkingSwitch.REASONING_EFFORT)
EndpointDialect.OPEN_ROUTER = EndpointDialect(name="openrouter", thinking=ThinkingSwitch.REASONING_EFFORT)
EndpointDialect.MISTRAL = EndpointDialect(name="mistral", stream_usage=False)  # Mistral's API refuses fields it does not know
EndpointDialect.ALL = (
    EndpointDialect.OPEN_AI_COMPATIBLE,
    EndpointDialect.OPEN_AI,
    EndpointDialect.AZURE_OPEN_AI,
    EndpointDialect.OLLAMA,
    EndpointDialect.LM_STUDIO,
    EndpointDialect.VLLM,
    EndpointDialect.SGLANG,
    EndpointDialect.LLAMA_CPP,
    EndpointDialect.LITE_LLM,
    EndpointDialect.OPEN_ROUTER,
    EndpointDialect.MISTRAL,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelEndpoint:
    """The person's own model endpoint, for standalone mode: any server that speaks the OpenAI chat completions API, such as
    Ollama, LM Studio, vLLM, an OpenAI-compatible cloud. .NET: `ModelEndpoint`.

    The transport rules (OWASP ASVS 5.0 V12, V13): https, or plain http to this device (loopback); plain http to a private
    network only with `allow_plain_http_in_lan`; a key never over plain http; no redirect to another origin."""

    base_url: str | httpx2.URL
    """The base, including `/v1` (the OpenAI convention): `http://localhost:11434/v1`. TypeScript: `baseUrl`."""
    model: str | None = None
    """The model's id on that server (`qwen3:14b`); `ChatOptions.model` overrides it per request."""
    key: TokenProvider | None = None
    """Where the key comes from (the app's own store, an environment variable, the system's secret store); None for a server
    without one. It never goes over plain http. The SDK never stores a key."""
    dialect: EndpointDialect | None = None
    """What the server expects where servers differ (a preset or the check gives it). Default:
    `EndpointDialect.OPEN_AI_COMPATIBLE`."""
    allow_plain_http_in_lan: bool = False
    """Plain http to a private network (RFC 1918, link-local, fc00::/7; a host name counts by the addresses it resolves to),
    after the person opted in for this endpoint and saw the warning (D3). Never with a key; a machine policy can forbid it
    (F09). TypeScript: `allowPlainHttpInLan` (where a browser, which cannot resolve names, also counted a single-label name or
    one ending in `.local`, `.lan`, `.home.arpa`, `.internal`)."""
    plain_http_forbidden: bool = False
    """The machine policy forbids plain http in the local network (F09): such a request is refused, saying so
    (`EndpointPlainHttpRefusedError`, reason `forbiddenByPolicy`). `AgentBuilder.use_machine_policy` sets it, together with
    `allow_plain_http_in_lan=False`; an app has no reason to. TypeScript: `plainHttpForbidden`. .NET: internal
    `PlainHttpForbidden`."""
    timeout: timedelta = _DEFAULT_TIMEOUT
    """How long a request may take (default 5 min); for a streamed answer, the wait for its headers. TypeScript:
    `timeoutMs`."""
    stream_idle_timeout: timedelta | None = _DEFAULT_TIMEOUT
    """How long a streamed answer may send nothing at all before it is given up (default 5 min; None turns it off).
    TypeScript: `streamIdleTimeoutMs` (`Infinity` there)."""
    transport: httpx2.AsyncBaseTransport | None = None
    """The transport requests go through instead of httpx2's own (tests, a host's proxy). The SDK still applies the transport
    rules and never follows a redirect. TypeScript: `fetch`."""
    logger: FadenstackLogger | None = None
    """Where requests are logged (method, route, status, duration; never content or the key). Default: nowhere."""
    resolve: AddressResolver | None = None
    """How a host name is resolved for the plain-http rule (the system's resolver, asked through the event loop, by default);
    a test or a host with its own resolver gives one. Not in TypeScript, where a browser cannot resolve names. .NET:
    internal `ModelEndpoint.Resolve`."""


class EndpointServer(StrEnum):
    """The kind of server behind an endpoint, as far as the SDK can tell; it decides the watermark status (F03 item 8). The
    strings are .NET's `EndpointServer` names. TypeScript: the `EndpointServer` object and its string union (same values)."""

    UNKNOWN = "Unknown"
    OPEN_AI = "OpenAI"
    AZURE_OPEN_AI = "AzureOpenAI"
    ANTHROPIC = "Anthropic"
    X_AI = "XAi"
    GOOGLE = "Google"
    MISTRAL = "Mistral"
    OPEN_ROUTER = "OpenRouter"
    LITE_LLM = "LiteLlm"
    OLLAMA = "Ollama"
    LM_STUDIO = "LMStudio"
    LLAMA_CPP = "LlamaCpp"
    LOCAL_AI = "LocalAI"
    VLLM = "Vllm"
    SGLANG = "Sglang"


@dataclass(frozen=True, slots=True, kw_only=True)
class EndpointPreset:
    """A ready-made endpoint: its base and dialect, and whether it needs a key. The connection wizard offers them. (.NET also
    has a local search over the `local` ones; a browser has none, see `EndpointCheck`.)"""

    id: str
    """Kept in settings: `ollama`, `azure-openai`, ..."""
    name: str
    """The product's own name (not translated)."""
    dialect: EndpointDialect
    server: EndpointServer
    base_url: str | None = None
    """The usual base; None where it is the person's own (Azure's resource, LiteLLM's host). TypeScript: `baseUrl`."""
    needs_key: bool = False
    """TypeScript: `needsKey`."""
    local: bool = False
    """A server on this computer."""

    OPEN_AI: ClassVar[EndpointPreset]
    AZURE_OPEN_AI: ClassVar[EndpointPreset]
    """Azure OpenAI's v1 API: `https://{resource}.openai.azure.com/openai/v1`."""
    OLLAMA: ClassVar[EndpointPreset]
    LM_STUDIO: ClassVar[EndpointPreset]
    VLLM: ClassVar[EndpointPreset]
    SGLANG: ClassVar[EndpointPreset]
    LLAMA_CPP: ClassVar[EndpointPreset]
    LITE_LLM: ClassVar[EndpointPreset]
    OPEN_ROUTER: ClassVar[EndpointPreset]
    MISTRAL: ClassVar[EndpointPreset]
    ALL: ClassVar[tuple[EndpointPreset, ...]]
    """The built-in presets."""

    @staticmethod
    def named(id: str | None) -> EndpointPreset | None:
        """The preset of that id (case does not matter), or None."""
        wanted = (id or "").lower()
        return next((p for p in EndpointPreset.ALL if p.id.lower() == wanted), None)


EndpointPreset.OPEN_AI = EndpointPreset(
    id="openai",
    name="OpenAI",
    base_url="https://api.openai.com/v1",
    dialect=EndpointDialect.OPEN_AI,
    server=EndpointServer.OPEN_AI,
    needs_key=True,
)
EndpointPreset.AZURE_OPEN_AI = EndpointPreset(
    id="azure-openai",
    name="Azure OpenAI",
    dialect=EndpointDialect.AZURE_OPEN_AI,
    server=EndpointServer.AZURE_OPEN_AI,
    needs_key=True,
)
EndpointPreset.OLLAMA = EndpointPreset(
    id="ollama",
    name="Ollama",
    base_url="http://localhost:11434/v1",
    dialect=EndpointDialect.OLLAMA,
    server=EndpointServer.OLLAMA,
    local=True,
)
EndpointPreset.LM_STUDIO = EndpointPreset(
    id="lm-studio",
    name="LM Studio",
    base_url="http://localhost:1234/v1",
    dialect=EndpointDialect.LM_STUDIO,
    server=EndpointServer.LM_STUDIO,
    local=True,
)
EndpointPreset.VLLM = EndpointPreset(
    id="vllm",
    name="vLLM",
    base_url="http://localhost:8000/v1",
    dialect=EndpointDialect.VLLM,
    server=EndpointServer.VLLM,
    local=True,
)
EndpointPreset.SGLANG = EndpointPreset(
    id="sglang",
    name="SGLang",
    base_url="http://localhost:30000/v1",
    dialect=EndpointDialect.SGLANG,
    server=EndpointServer.SGLANG,
)
EndpointPreset.LLAMA_CPP = EndpointPreset(
    id="llama.cpp",
    name="llama.cpp",
    base_url="http://localhost:8080/v1",
    dialect=EndpointDialect.LLAMA_CPP,
    server=EndpointServer.LLAMA_CPP,
    local=True,
)
EndpointPreset.LITE_LLM = EndpointPreset(
    id="litellm", name="LiteLLM", dialect=EndpointDialect.LITE_LLM, server=EndpointServer.LITE_LLM, needs_key=True
)
EndpointPreset.OPEN_ROUTER = EndpointPreset(
    id="openrouter",
    name="OpenRouter",
    base_url="https://openrouter.ai/api/v1",
    dialect=EndpointDialect.OPEN_ROUTER,
    server=EndpointServer.OPEN_ROUTER,
    needs_key=True,
)
EndpointPreset.MISTRAL = EndpointPreset(
    id="mistral",
    name="Mistral",
    base_url="https://api.mistral.ai/v1",
    dialect=EndpointDialect.MISTRAL,
    server=EndpointServer.MISTRAL,
    needs_key=True,
)
EndpointPreset.ALL = (
    EndpointPreset.OPEN_AI,
    EndpointPreset.AZURE_OPEN_AI,
    EndpointPreset.OLLAMA,
    EndpointPreset.LM_STUDIO,
    EndpointPreset.VLLM,
    EndpointPreset.SGLANG,
    EndpointPreset.LLAMA_CPP,
    EndpointPreset.LITE_LLM,
    EndpointPreset.OPEN_ROUTER,
    EndpointPreset.MISTRAL,
)


def endpoint_server_by_host(base_url: str | httpx2.URL) -> EndpointServer | None:
    """The server by the endpoint's host, for the clouds whose host says it; None for any other host. Raises a `ValueError`
    for an address that is not a URL. TypeScript: `byHost` (exported as `endpointServerByHost`; a `TypeError` for a bad URL)."""
    try:
        host = httpx2.URL(str(base_url)).host.lower()
    except httpx2.InvalidURL:
        raise ValueError(f"Invalid URL: {base_url}") from None

    def is_(domain: str) -> bool:
        return host == domain or host.endswith(f".{domain}")

    if is_("api.openai.com"):
        return EndpointServer.OPEN_AI
    if is_("openai.azure.com") or is_("cognitiveservices.azure.com") or is_("services.ai.azure.com"):
        return EndpointServer.AZURE_OPEN_AI
    if is_("api.anthropic.com"):
        return EndpointServer.ANTHROPIC
    if is_("api.x.ai"):
        return EndpointServer.X_AI
    if is_("generativelanguage.googleapis.com"):
        return EndpointServer.GOOGLE
    if is_("api.mistral.ai"):
        return EndpointServer.MISTRAL
    if is_("openrouter.ai"):
        return EndpointServer.OPEN_ROUTER
    return None
