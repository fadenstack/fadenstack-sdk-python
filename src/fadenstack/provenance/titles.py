"""How a mark's title reads, and how to find the record id in one again. TypeScript: `@fadenstack/provenance` `titles.ts`."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, TypeAlias

from fadenstack.provenance.content import JS_SPACE, RECORD_ID
from fadenstack.provenance.strings import MarkStrings, built_in_mark_strings, mark_strings_for

__all__ = [
    "MarkStringsOption",
    "TitleTemplate",
    "record_id_in_title",
    "resolve_strings",
    "title_templates",
]

MarkStringsOption: TypeAlias = MarkStrings | Callable[[], MarkStrings]
"""The host's texts, or a function that returns them as the user's language changes; the runtime's language by default."""

_PLACEHOLDER: Final = "RECORDIDPLACEHOLDER"


def resolve_strings(option: MarkStringsOption | None) -> MarkStrings:
    """The texts `option` gives: a function is called each time (the user's language may change), none is the host's language."""
    if option is None:
        return mark_strings_for()
    if callable(option):
        return option()
    return option


@dataclass(frozen=True, slots=True)
class TitleTemplate:
    """How each language's title reads around the record's id, to find the id in a title again."""

    prefix: str
    suffix: str


def title_templates(strings: Sequence[MarkStrings] | None = None) -> list[TitleTemplate]:
    """The title templates of `strings`: every built-in language by default."""
    given = list(built_in_mark_strings.values()) if strings is None else strings
    templates: list[TitleTemplate] = []
    for s in given:
        text = s.ai_generated_title(_PLACEHOLDER)
        at = text.find(_PLACEHOLDER)
        if at >= 0:
            templates.append(TitleTemplate(text[:at], text[at + len(_PLACEHOLDER) :]))
    return templates


def record_id_in_title(title: str, templates: Sequence[TitleTemplate]) -> str | None:
    """The record id a title of ours names, in any of the templates' languages; None for any other title."""
    text = title.strip(JS_SPACE)
    for template in templates:
        prefix, suffix = template.prefix, template.suffix
        if len(text) > len(prefix) + len(suffix) and text.startswith(prefix) and text.endswith(suffix):
            found = text[len(prefix) : len(text) - len(suffix)]
            if RECORD_ID.fullmatch(found):
                return found
    return None
