"""The chat request for a person's own endpoint, in the endpoint's dialect, and what an answer says about the watermark.
TypeScript: `@fadenstack/client` `endpoints/endpointWire.ts`. .NET: `EndpointWire`.

The marking reads an `httpx2.Response` where TypeScript reads a `fetch` `Response`.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Final, cast

import fadenstack.client.chat.chat_client as _chat  # a module, not its names: that package imports this one while it loads
from fadenstack.client.chat.types import ChatMessage, ChatOptions, EndpointMarking
from fadenstack.client.endpoints.endpoint import (
    EndpointDialect,
    MaxTokensField,
    ThinkingSwitch,
    WatermarkSwitchOff,
)

if TYPE_CHECKING:
    import httpx2

__all__ = [
    "ENDPOINT_PASS_THROUGH",
    "endpoint_marking",
    "endpoint_request",
    "is_deterministic",
    "is_unread",
    "parse_watermark_header",
]

ENDPOINT_PASS_THROUGH: Final[tuple[str, ...]] = ("top_k", "min_p", "repetition_penalty", "parallel_tool_calls")
"""The extra request fields an app may pass through `ChatOptions.extra`: sampling knobs that many servers know. Nothing else
goes to the endpoint; in particular never a field that switches a watermark off (F10), and (review R2) never one that could
overwrite `model` or `messages`, which `request_body` copies last. Immutable, as TypeScript freezes it."""

_DECIMAL: Final = re.compile(r"^[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?$", re.ASCII)
_PREFIXED: Final = re.compile(r"^0([xX][0-9a-fA-F]+|[bB][01]+|[oO][0-7]+)$")


def endpoint_request(
    messages: Sequence[ChatMessage],
    options: ChatOptions,
    model: str,
    stream: bool,
    dialect: EndpointDialect,
) -> dict[str, Any]:
    """The chat request for a person's own endpoint: `request_body`'s OpenAI shape, without anything that is the gateway's
    (`session_id`, `skills`, any `faden.*` key, the message's `name`), and in the endpoint's dialect. .NET:
    `EndpointWire.Request`."""
    unread = is_unread(options)
    body = _chat.request_body(messages, _clean_options(options), model, stream)
    if not dialect.stream_usage:
        body.pop("stream_options", None)
    if dialect.max_tokens == MaxTokensField.MAX_COMPLETION_TOKENS and "max_tokens" in body:
        body["max_completion_tokens"] = body.pop("max_tokens")
    effort = body.pop("reasoning_effort", None)
    if isinstance(effort, str):
        effort = str(effort)
        if dialect.thinking == ThinkingSwitch.REASONING_EFFORT:
            levels = dialect.effort_levels is not False
            if effort == "none":
                # A model that thinks when told "none" (gpt-oss) has "low" as its lowest level: Off sends that. One with no
                # levels (qwen3 on Ollama) cannot stop: Off sends no field, so the server keeps the reasoning out of the answer.
                if dialect.thinks_when_off is not True:
                    body["reasoning_effort"] = "none"
                elif levels:
                    body["reasoning_effort"] = "low"
            elif levels:
                body["reasoning_effort"] = "high" if effort == "xhigh" and not dialect.extra_high_effort else effort
            # No levels: a level sends no field, and the model thinks as it does by default.
        elif dialect.thinking == ThinkingSwitch.CHAT_TEMPLATE_KWARGS:
            body["chat_template_kwargs"] = {"enable_thinking": effort != "none"}
            # A level also goes as `reasoning_effort`, for a model that reads one (gpt-oss on vLLM and SGLang); a chat template
            # that does not (Qwen3) ignores it. These servers know low, medium and high: minimal goes as low, xhigh as high. Off
            # is the switch alone.
            if effort != "none" and dialect.effort_levels is not False:
                body["reasoning_effort"] = {"minimal": "low", "xhigh": "high"}.get(effort, effort)
    wire = body.get("messages")
    if isinstance(wire, list):
        # The person's name stays on the device (data minimisation).
        body["messages"] = [
            {key: value for key, value in message.items() if key != "name"} if "name" in message else message
            for message in cast("list[dict[str, Any]]", wire)
        ]
    # Text people read: the mark is asked for where the server takes a request, and never switched off. Only an answer nobody
    # reads (the caller said so) may go without it, and only where the server has the switch (F10).
    if not unread and dialect.request_watermark:
        body["watermark"] = {"enabled": True}
    elif unread and dialect.watermark_switch_off == WatermarkSwitchOff.WATERMARKING_FALSE:
        body["watermarking"] = False
    elif unread and dialect.watermark_switch_off == WatermarkSwitchOff.WATERMARK_ENABLED_FALSE:
        body["watermark"] = {"enabled": False}
    return body


def is_unread(options: ChatOptions | None) -> bool:
    """Whether the caller said no person reads this answer (`ChatOptions.unread`, exactly True). .NET:
    `EndpointWire.IsUnread`."""
    return options is not None and options.unread is True


def _clean_options(options: ChatOptions) -> ChatOptions:
    """The options without the gateway's fields and without any extra key that is not passed through."""
    kept = {key: options.extra[key] for key in ENDPOINT_PASS_THROUGH if key in options.extra} if options.extra else {}
    return replace(options, session_id=None, skills=None, extra=kept or None)


def is_deterministic(options: ChatOptions | None) -> bool:
    """Whether the request's sampling is deterministic (temperature 0, `top_k` 1), which defeats a text watermark (F10): the
    record then says the endpoint's mark may not apply."""
    if options is None:
        return False
    if options.temperature == 0:
        return True
    k = options.extra.get("top_k") if options.extra else None
    if isinstance(k, bool):
        return False
    if isinstance(k, int | float):
        return k == 1
    return isinstance(k, str) and k.strip() != "" and _number(k) == 1


def _number(text: str) -> float | None:
    """JavaScript's `Number(text)` for the forms a request would carry: decimal (with an exponent), or `0x`, `0b`, `0o`."""
    stripped = text.strip()
    if _PREFIXED.fullmatch(stripped):
        return float(int(stripped, 0))
    return float(stripped) if _DECIMAL.fullmatch(stripped) else None


def parse_watermark_header(value: str | None) -> bool | None:
    """`x-watermark`'s value as a yes or no; None when the server said nothing or something else."""
    word = value.strip().lower() if value is not None else None
    if word in ("true", "1", "yes", "on", "watermarked", "applied"):
        return True
    if word in ("false", "0", "no", "off", "none", "not_applied"):
        return False
    return None


def endpoint_marking(dialect: EndpointDialect, response: httpx2.Response, options: ChatOptions | None) -> EndpointMarking:
    """What an answer says about the watermark: the request, the `x-watermark` header and the sampling."""
    return EndpointMarking(
        requested=dialect.request_watermark and not is_unread(options),
        deterministic=is_deterministic(options),
        confirmed=parse_watermark_header(response.headers.get("x-watermark")),
    )
