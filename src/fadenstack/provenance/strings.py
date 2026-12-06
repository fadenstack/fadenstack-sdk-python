"""The words a mark shows people, in one language: the visible label, and the title on marked HTML -- the label, a space, the
record's id, in every language, so readers find the id. The module owns them; a host gives its own words with any object of this
shape (the chat's `UiStrings` of an earlier SDK fit it too). TypeScript: `@fadenstack/provenance` `strings.ts`. .NET:
`ProvenanceTexts`.

PARITY: TypeScript reads the host's languages from `navigator`; here `host_languages` reads them from the operating system
(Windows: the user's locale name; elsewhere `LANGUAGE`, `LC_ALL`, `LC_MESSAGES` and `LANG`). TypeScript matches tags with
`Intl.Locale`; there is no counterpart here, so the tag is parsed by BCP 47's shape and only the likely script of Chinese is
added (`zh` and `zh-CN` are Simplified, `zh-TW`, `zh-HK` and `zh-MO` Traditional), which is the only script a built-in language
has.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Protocol

__all__ = ["MarkStrings", "built_in_mark_strings", "host_languages", "mark_strings_for"]


class MarkStrings(Protocol):
    """The words a mark shows people, in one language. TypeScript: `MarkStrings`."""

    @property
    def ai_generated(self) -> str:
        """TypeScript: `aiGenerated`."""
        ...

    def ai_generated_title(self, record: str) -> str:
        """TypeScript: `aiGeneratedTitle`."""
        ...


@dataclass(frozen=True, slots=True)
class _Strings:
    ai_generated: str

    def ai_generated_title(self, record: str) -> str:
        return f"{self.ai_generated} {record}"


_LABELS: Final[Mapping[str, str]] = {
    "en": "AI-generated",
    "de": "KI-generiert",
    "fr": "G\u00e9n\u00e9r\u00e9 par IA",
    "es": "Generado por IA",
    "zh-Hans": "\u4eba\u5de5\u667a\u80fd\u751f\u6210",
}
"""The label in each language the module ships, by BCP 47 tag."""

built_in_mark_strings: Final[Mapping[str, MarkStrings]] = MappingProxyType(
    {tag: _Strings(label) for tag, label in _LABELS.items()}
)
"""The mark texts of every language the module ships, by BCP 47 tag. TypeScript: `builtInMarkStrings`."""

_TAG: Final = re.compile(
    r"(?P<language>[a-z]{2,3}|[a-z]{5,8})(?:-(?P<script>[a-z]{4}))?(?:-(?P<region>[a-z]{2}|[0-9]{3}))?"
    r"(?:-(?:[a-z0-9]{5,8}|[0-9][a-z0-9]{3}))*(?:-[a-wy-z0-9](?:-[a-z0-9]{2,8})+)*(?:-x(?:-[a-z0-9]{1,8})+)?",
    re.IGNORECASE | re.ASCII,
)
_TRADITIONAL: Final = ("TW", "HK", "MO")


def mark_strings_for(locales: str | Sequence[str] | None = None) -> MarkStrings:
    """The mark texts for the first of `locales` the module has: "de-AT" gets "de", "zh-CN" gets "zh-Hans" (its script), "zh-TW"
    does not (Traditional is another script). English when none fits. Without `locales`, the host's languages, best first
    (`host_languages`). TypeScript: `markStringsFor`."""
    wanted = host_languages() if locales is None else [locales] if isinstance(locales, str) else list(locales)
    by_tag = {tag.lower(): strings for tag, strings in built_in_mark_strings.items()}
    for locale in wanted:
        for tag in _candidates(locale):
            found = by_tag.get(tag.lower())
            if found is not None:
                return found
    return built_in_mark_strings["en"]


def _candidates(locale: str) -> list[str]:
    """ "zh-TW": zh-TW, zh-Hant-TW, zh-Hant, zh. `de_DE` is read as `de-DE`."""
    tag = locale.strip().replace("_", "-")
    if not tag:
        return []
    parsed = _TAG.fullmatch(tag)
    if parsed is None:
        return [tag, tag.split("-")[0]]
    language = parsed.group("language").lower()
    script = parsed.group("script")
    region = parsed.group("region")
    if script is None and language == "zh":
        script = "Hant" if region is not None and region.upper() in _TRADITIONAL else "Hans"
    tags = [tag]
    if script is not None:
        script = script.capitalize()
        tags.append("-".join(part for part in (language, script, region.upper() if region else None) if part))
        tags.append(f"{language}-{script}")
    tags.append(language)
    return tags


def host_languages() -> Sequence[str]:
    """The host's languages, best first, where the system has them; none elsewhere. Not in TypeScript's exports: it is the
    place TypeScript's `navigator.languages` is read."""
    if sys.platform == "win32":
        return _windows_languages()
    languages: list[str] = []
    for name in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        for part in os.environ.get(name, "").split(":"):
            tag = part.split(".")[0].split("@")[0].replace("_", "-")
            if tag and tag not in ("C", "POSIX") and tag not in languages:
                languages.append(tag)
    return languages


def _windows_languages() -> Sequence[str]:
    import ctypes  # noqa: PLC0415

    buffer = ctypes.create_unicode_buffer(85)
    if ctypes.WinDLL("kernel32").GetUserDefaultLocaleName(buffer, len(buffer)) > 0:  # type: ignore[attr-defined]
        return [buffer.value]
    return []
