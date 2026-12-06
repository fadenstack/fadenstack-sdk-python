"""Which skills a request gets: the pre-selection, ported from core. TypeScript: `@fadenstack/skills` `skillResolver.ts`. .NET:
`Fadenstack.Skills/SkillResolver.cs` (`SkillResolver`).

Python adaptations: TypeScript's `choose`, `mentions` and `select` are exported as `chooseSkills`, `skillMentions` and
`selectSkills`; they are `choose_skills`, `skill_mentions` and `select_skills` in `fadenstack.skills`, and keep their own names
here. The `$slug` of a message is found with a pattern and its two neighbours are checked by hand (`is_word_character`), because
Python's `re` has no `\\p{L}`. A name sorts by code point, where TypeScript sorts by UTF-16 unit (the same for a skill name, which
is ASCII).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from fadenstack.agents.approvals import js_trim
from fadenstack.skills.skill_extension import Activation, SkillExtension, is_word_character

__all__ = [
    "ALWAYS",
    "EXPLICIT",
    "MAX_MATCHED",
    "MAX_NAMED",
    "MAX_PRELOADED",
    "TRIGGER",
    "MatchedBy",
    "SkillCandidate",
    "SkillMatch",
    "SkillRequest",
    "SkillSelection",
    "choose",
    "mentions",
    "select",
]


class MatchedBy(StrEnum):
    """Why a skill was given: `explicit`, `always` or `trigger`. TypeScript: `MatchedBy`."""

    EXPLICIT = "explicit"
    ALWAYS = "always"
    TRIGGER = "trigger"


EXPLICIT: Final = MatchedBy.EXPLICIT
ALWAYS: Final = MatchedBy.ALWAYS
TRIGGER: Final = MatchedBy.TRIGGER

MAX_MATCHED: Final = 3
MAX_NAMED: Final = 5
MAX_PRELOADED: Final = 1

_TRIGGER_BOOST: Final = 30
_TAG_BOOST: Final = 20

# ``$code-review`` in a message: not after a word character or another $ ("US$5", "$$"), and the slug holds a letter ("$100" is a
# price). The neighbours are checked in `mentions`.
_MENTION: Final = re.compile(r"\$([a-z0-9]+(?:-[a-z0-9]+)*)", re.IGNORECASE)


class SkillCandidate:
    """A skill the person can use on this device, with what its `faden.yaml` says (`SkillExtension.EMPTY` without one)."""

    __slots__ = ("description", "extension", "has_file", "name")

    def __init__(self, name: str, description: str, extension: SkillExtension | None = None) -> None:
        self.name = name
        self.description = description
        self.extension: SkillExtension = extension if extension is not None else SkillExtension.EMPTY
        self.has_file = extension is not None
        """Whether a `faden.yaml` was read for the skill. TypeScript: `hasFile`."""

    @property
    def priority(self) -> int:
        return self.extension.priority

    @property
    def unfiltered(self) -> bool:
        """A skill the pre-selection does not filter: `auto` with no keywords and no file types, which is every skill without a
        `faden.yaml`. Core would never offer one (nothing matches it); a person's own skills stay listed as before."""
        return (
            self.extension.activation == Activation.AUTO
            and len(self.extension.keywords) == 0
            and len(self.extension.file_types) == 0
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class SkillRequest:
    """What a request says about itself (core's `RequestContext`, minus the server's users, assistants and projects)."""

    query: str | None = None
    requested: Sequence[str] = field(default_factory=tuple[str, ...])
    """Skills asked for by name (a picker); a `$slug` in `query` asks for one too."""
    file_types: Sequence[str] = field(default_factory=tuple[str, ...])
    """TypeScript: `fileTypes`."""
    tags: Sequence[str] = field(default_factory=tuple[str, ...])


@dataclass(frozen=True, slots=True)
class SkillMatch:
    """A skill a request gets, and why: `explicit`, `always` or `trigger` (core's `Match`)."""

    skill: SkillCandidate
    score: int
    matched_by: MatchedBy
    """TypeScript: `matchedBy`."""
    trigger_hits: int
    """How many keywords and file types of the skill the request matched (tags do not count: they are a weak sign).
    TypeScript: `triggerHits`."""


@dataclass(frozen=True, slots=True)
class SkillSelection:
    """What one turn offers: the skills listed for the model, and the ones whose instructions are loaded for it."""

    listed: Sequence[SkillCandidate]
    matches: Sequence[SkillMatch]
    preloaded: Sequence[SkillMatch]


def mentions(text: str | None) -> list[str]:
    """The skills a message asks for with `$slug`, in order, once each (core's `mentions`)."""
    found: list[str] = []
    if not text:
        return found
    for match in _MENTION.finditer(text):
        start, end = match.start(), match.end()
        if start > 0 and (is_word_character(text[start - 1]) or text[start - 1] == "$"):
            continue
        if end < len(text) and (is_word_character(text[end]) or text[end] == "-"):
            continue
        slug = match.group(1).lower()
        if re.search("[a-z]", slug) is not None and slug not in found:
            found.append(slug)
    return found


def choose(
    candidates: Iterable[SkillCandidate],
    request: SkillRequest,
    max_results: int | None = None,
    max_explicit: int | None = None,
) -> list[SkillMatch]:
    """The skills `request` gets: named ones first, then by score (core's `choose`)."""
    results = MAX_MATCHED if max_results is None else max_results
    explicit_limit = MAX_NAMED if max_explicit is None else max_explicit
    everything = list(candidates)
    asked = [js_trim(a).lower() for a in request.requested if len(js_trim(a)) > 0]
    asked.extend([m for m in mentions(request.query) if m not in asked])

    explicit_matches: list[SkillMatch] = []
    for name in asked:
        pick = next((c for c in everything if c.name == name), None)
        if pick is not None and all(m.skill is not pick for m in explicit_matches):
            explicit_matches.append(SkillMatch(pick, 1000 + pick.priority, MatchedBy.EXPLICIT, 0))
    del explicit_matches[max(explicit_limit, 0) :]

    scored: list[SkillMatch] = []
    for candidate in everything:
        if any(m.skill is candidate for m in explicit_matches):
            continue
        match = _implicit(candidate, request)
        if match is not None:
            scored.append(match)
    scored.sort(key=lambda m: (-m.score, -m.skill.priority, m.skill.name))
    return [*explicit_matches, *scored[: max(results, 0)]]


def _implicit(candidate: SkillCandidate, request: SkillRequest) -> SkillMatch | None:
    if candidate.extension.activation == Activation.MANUAL:
        return None
    matched = _score(candidate, request)
    if candidate.extension.activation == Activation.ALWAYS:
        return SkillMatch(
            candidate,
            matched[0] if matched is not None else candidate.priority,
            MatchedBy.ALWAYS,
            matched[1] if matched is not None else 0,
        )
    return SkillMatch(candidate, matched[0], MatchedBy.TRIGGER, matched[1]) if matched is not None else None


def _score(candidate: SkillCandidate, request: SkillRequest) -> tuple[int, int] | None:
    """The score and the trigger hits of a candidate for a request; None when nothing matches."""
    total = candidate.priority
    hits = 0
    matched = False
    query = request.query or ""
    extension = candidate.extension
    for keyword in extension.keyword_matchers:
        if len(query) > 0 and keyword.test(query):
            matched = True
            hits += 1
            total += _TRIGGER_BOOST
    wanted = {_strip_dots(f.lower()) for f in request.file_types}
    for file_type in extension.file_types:
        if _strip_dots(file_type.lower()) in wanted:
            matched = True
            hits += 1
            total += _TRIGGER_BOOST
    for tag in request.tags:
        if tag in extension.tags:
            matched = True
            total += _TAG_BOOST
    return (total, hits) if matched else None


def _strip_dots(text: str) -> str:
    return text.lstrip(".")


def select(
    candidates: Sequence[SkillCandidate],
    request: SkillRequest,
    max_results: int | None = None,
    max_explicit: int | None = None,
    max_preloaded: int | None = None,
) -> SkillSelection:
    """What one turn offers: the matches (`choose`), then the skills that are not filtered, listed for the model; and the
    matches whose instructions are loaded (see below), at most `max_preloaded`.

    Which skills a turn gets (the model picks; `faden.yaml` filters, ranks and may pre-load), ported from core's
    `skills/faden_skills/services/resolve.py` with its numbers: named skills first (up to 5, whatever their activation), then the
    `always` and the matched `auto` skills by score, cut at 3; `manual` skills only by name. A keyword counts as a whole word or
    phrase (+30 each), a file type +30, a tag +20, on top of the skill's priority; ties go to the higher priority, then the
    name. Core has no assignments, owners or visibility here: every skill is the person's own.

    Core gives every skill it resolves to the model, with its instructions. This module lists them and loads the instructions of
    the first `max_preloaded` (default 1) that were asked for by name, are `always` on, or matched a keyword or file type: the
    "strong" match. A local model has a short context; the others are listed, and `load_skill` loads any of them. .NET:
    `SkillResolver.Select`."""
    preload_limit = MAX_PRELOADED if max_preloaded is None else max_preloaded
    matches = choose(candidates, request, max_results, max_explicit)
    listed = [m.skill for m in matches]
    rest = sorted(
        (c for c in candidates if c.unfiltered and all(c is not s for s in listed)), key=lambda c: (-c.priority, c.name)
    )
    listed.extend(rest)
    # A skill the person named ($slug) is loaded, faden.yaml or not: they asked for it. Otherwise only a strong match of a skill
    # with faden.yaml (always, or a keyword or file type hit).
    strong = [
        m
        for m in matches
        if m.matched_by == MatchedBy.EXPLICIT or (m.skill.has_file and (m.matched_by != MatchedBy.TRIGGER or m.trigger_hits > 0))
    ]
    return SkillSelection(listed, matches, strong[: max(preload_limit, 0)])
