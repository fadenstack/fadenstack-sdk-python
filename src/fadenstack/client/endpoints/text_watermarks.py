"""Whether text from a connection carries the server's own watermark (F03 item 8; part of D18, owner 14 Nov), and the sourced
table behind it. TypeScript: `@fadenstack/client` `endpoints/textWatermarks.ts`. .NET: `TextWatermark`, `WatermarkStatus` and
`TextWatermarks`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from fadenstack.client.endpoints.endpoint import EndpointServer

__all__ = ["EndpointWatermarkStatus", "TextWatermark", "TextWatermarks"]

_Version = tuple[int, int, int]
_VLLM_FIRST: Final[_Version] = (0, 30, 0)
_SGLANG_FIRST: Final[_Version] = (0, 5, 22)
_VERSION_START: Final = re.compile(r"^[vV]*([0-9.]*)")


class TextWatermark(StrEnum):
    """Whether text from a connection carries the server's own watermark (F03 item 8; part of D18, owner 14 Nov). The
    strings are .NET's `TextWatermark` names. TypeScript: the `TextWatermark` object and its string union (same values)."""

    UNKNOWN = "Unknown"
    """Nobody has documented it for this server, or it depends on a provider behind it."""
    MARKS = "Marks"
    """The provider marks text by default (Anthropic)."""
    IF_ACCOUNT_ENABLED = "IfAccountEnabled"
    """Only when the account turned text watermarking on (OpenAI, xAI)."""
    IF_OPERATOR_CONFIGURED = "IfOperatorConfigured"
    """Only when the server's operator configured it (vLLM 0.30+, SGLang 0.5.22+)."""
    NEVER = "Never"
    """The server has no text watermark (Ollama, llama.cpp, LM Studio, LocalAI; vLLM and SGLang before it)."""


@dataclass(frozen=True, slots=True)
class EndpointWatermarkStatus:
    """A connection's text watermark status, with the source it rests on; kept for the records (F10). .NET:
    `WatermarkStatus` (named `EndpointWatermarkStatus` here: `WatermarkStatus` is already the provenance contract's type)."""

    status: TextWatermark
    source: str | None
    """Where the status comes from: the provider's or project's own page."""
    checked: str | None
    """When the source was read (ISO date)."""
    requested: bool
    """Whether every request for text people read asks for the mark (SGLang's per-request setting)."""
    confirmed: bool | None
    """What the server said of the check's answer, where it says (xAI's `x-watermark`); None: nothing."""


class TextWatermarks:
    """The sourced table by server type (F03 item 8), read 14 November 2026. Update the row and its source when a provider
    changes; never claim a mark the source does not give. .NET: `TextWatermarks`."""

    CHECKED: Final = "2026-11-14"
    """When the sources were read. TypeScript: `checked`."""

    @staticmethod
    def for_(server: EndpointServer, version: str | None, requested: bool, confirmed: bool | None) -> EndpointWatermarkStatus:
        """The status of a server type; `version` is the server's own, where it says (vLLM's and SGLang's `/version`).
        TypeScript: `for`."""
        status, source = _row(server, version)
        return EndpointWatermarkStatus(status, source, TextWatermarks.CHECKED, requested, confirmed)

    @staticmethod
    def parse(version: str | None) -> _Version | None:
        """A version's first three numbers (`0.33.0rc1+cu130` is 0.33.0), or None when there are not two."""
        if version is None or version.strip() == "":
            return None
        found = _VERSION_START.match(version.strip())
        core = found.group(1) if found is not None else ""
        parts = [p for p in core.split(".") if p != ""]
        if len(parts) < 2:
            return None
        numbers = [_parse_int(p) for p in parts]
        major, minor = numbers[0], numbers[1]
        if major is None or minor is None:
            return None
        patch = numbers[2] if len(numbers) > 2 else None
        return (major, minor, 0 if patch is None else patch)


def _parse_int(text: str) -> int | None:
    """`Number.parseInt(text, 10)`: the leading digits, or None when there are none."""
    found = re.match(r"[0-9]+", text)
    return int(found.group(0)) if found is not None else None


def _row(server: EndpointServer, version: str | None) -> tuple[TextWatermark, str | None]:
    if server == EndpointServer.ANTHROPIC:
        return TextWatermark.MARKS, "https://support.claude.com/en/articles/16266773"
    if server == EndpointServer.OPEN_AI:
        return (
            TextWatermark.IF_ACCOUNT_ENABLED,
            "https://techcrunch.com/2026/10/05/openai-will-start-watermarking-chatgpts-text-in-the-eu/",
        )
    if server == EndpointServer.X_AI:
        return TextWatermark.IF_ACCOUNT_ENABLED, "https://docs.x.ai/developers/advanced-api-usage/watermarking"
    if server == EndpointServer.VLLM:
        return _at_least(version, _VLLM_FIRST), "https://docs.vllm.ai/en/latest/features/watermarking/"
    if server == EndpointServer.SGLANG:
        return _at_least(version, _SGLANG_FIRST), "https://docs.sglang.io/docs/advanced_features/text_watermarking"
    # No watermark shipped (searched 14 Nov 2026): the projects' own pages.
    if server == EndpointServer.OLLAMA:
        return TextWatermark.NEVER, "https://github.com/ollama/ollama"
    if server == EndpointServer.LM_STUDIO:
        return TextWatermark.NEVER, "https://lmstudio.ai/docs/developer"
    if server == EndpointServer.LOCAL_AI:
        return TextWatermark.NEVER, "https://github.com/mudler/LocalAI"
    if server == EndpointServer.LLAMA_CPP:
        return TextWatermark.NEVER, "https://github.com/ggml-org/llama.cpp/pull/28350"
    if server == EndpointServer.AZURE_OPEN_AI:
        return (
            TextWatermark.UNKNOWN,
            "https://learn.microsoft.com/azure/foundry/responsible-ai/content-safety/provenance-disclosure",
        )
    if server == EndpointServer.GOOGLE:
        return (
            TextWatermark.UNKNOWN,
            "https://discuss.ai.google.dev/t/does-gemini-api-text-output-carry-synthid-watermarking-gemini-2-5-flash-lite-"
            "gemini-3-1-flash-lite-eu-ai-act-art-50-2/177241",
        )
    return TextWatermark.UNKNOWN, None  # Mistral, OpenRouter, LiteLLM, unknown: none found, or the provider behind it decides


def _at_least(version: str | None, first: _Version) -> TextWatermark:
    """A known version before the first with the feature: never; at or after it, or unknown: only if configured."""
    v = TextWatermarks.parse(version)
    return TextWatermark.NEVER if v is not None and v < first else TextWatermark.IF_OPERATOR_CONFIGURED
