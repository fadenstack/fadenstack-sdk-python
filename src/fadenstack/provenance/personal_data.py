"""Personal data found in text a mark carries. TypeScript: `@fadenstack/provenance` `personalData.ts`."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, TypeAlias

from fadenstack.provenance.content import JS_SPACE, RECORD_ID_IN_TEXT

__all__ = ["PersonalDataFinding", "PersonalDataKind", "find_personal_data"]


class PersonalDataKind(StrEnum):
    """What a finding is. TypeScript: the union of `PersonalDataFinding.kind` (same values)."""

    EMAIL = "email"
    PHONE = "phone"
    IBAN = "iban"
    IP_ADDRESS = "ip-address"
    KNOWN = "known"


@dataclass(frozen=True, slots=True)
class PersonalDataFinding:
    """Personal data found in text a mark carries."""

    kind: PersonalDataKind
    value: str


def _phone_valid(value: str) -> bool:
    return len(re.sub("[^0-9]", "", value)) >= 7


_Finder: TypeAlias = Callable[[str], list[tuple[int, int]]]
"""Where each match of a kind is in a text, as start and end."""

_DIGITS: Final = frozenset("0123456789")
_LETTERS: Final = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_WORD: Final = _DIGITS | _LETTERS | {"_"}
_LABEL: Final = _DIGITS | _LETTERS | {"-"}
_LOCAL: Final = _LABEL | {".", "_", "%", "+"}
_PHONE_PART: Final = _DIGITS | {" ", "(", ")", "/", ".", "-"}
_NOT_BEFORE_A_PHONE: Final = _WORD | {".", ":", "-"}
_NOT_AFTER_A_PHONE: Final = _WORD | {"-"}


def _matches_of(pattern: re.Pattern[str]) -> _Finder:
    """A pattern's matches: for patterns with bounded repetition only."""
    return lambda text: [(m.start(), m.end()) for m in pattern.finditer(text)]


def _emails(text: str) -> list[tuple[int, int]]:
    """Mail addresses, as `[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\\.[A-Za-z0-9-]+)*\\.[A-Za-z]{2,}` finds them, in linear time (the
    pattern reads a long run without "@" again from each of its characters). A match starts where the run of local characters
    before an "@" starts (not before the last match's end). Its domain is a label, then as many ".label" as there are, given back
    from the last until a "." and two letters or more follow; the match ends after those letters. TypeScript: `emails`."""
    found: list[tuple[int, int]] = []
    last = 0
    at = text.find("@")
    while at >= 0:
        start = at
        while start > last and text[start - 1] in _LOCAL:
            start -= 1
        end = _domain_end(text, at) if start < at else -1
        if end >= 0:
            found.append((start, end))
            last = end
            at = end - 1
        at = text.find("@", at + 1)
    return found


def _domain_end(text: str, at: int) -> int:
    """Where the mail address whose "@" is at `at` ends; -1 when no domain follows it."""
    n = len(text)
    k = at + 1
    while k < n and text[k] in _LABEL:
        k += 1
    if k == at + 1:
        return -1
    # the labels after the first: where each starts; the last one that starts with two letters ends the match
    end = -1
    while k + 1 < n and text[k] == "." and text[k + 1] in _LABEL:
        label = k + 1
        letters = label
        while letters < n and text[letters] in _LETTERS:
            letters += 1
        k = label
        while k < n and text[k] in _LABEL:
            k += 1
        if letters - label >= 2:
            end = letters  # a later label that qualifies wins
    return end


def _phones(text: str) -> list[tuple[int, int]]:
    """Phone numbers, as `(?<![A-Za-z0-9_.:-])\\+?[0-9][0-9 ()/.-]{5,}[0-9](?![A-Za-z0-9_-])` finds them, in linear time (the
    pattern reads a long run of digits and separators again from each digit). A match starts at a digit (or a "+" and a digit)
    that no word character, ".", ":" or "-" comes before, and ends after the last digit of the run of digits and separators after
    it that no word character or "-" follows, with five characters or more between them. TypeScript: `phones`."""
    n = len(text)
    # For each place: the last digit in its run of digits and separators that may end a match; -1 when there is none.
    last_end = [-1] * (n + 1)
    for k in range(n - 1, -1, -1):
        c = text[k]
        if c in _PHONE_PART:
            if last_end[k + 1] >= 0:
                last_end[k] = last_end[k + 1]
            elif c in _DIGITS and (k + 1 == n or text[k + 1] not in _NOT_AFTER_A_PHONE):
                last_end[k] = k
    found: list[tuple[int, int]] = []
    s = 0
    while s < n:
        if s > 0 and text[s - 1] in _NOT_BEFORE_A_PHONE:
            s += 1
            continue
        if text[s] == "+" and s + 1 < n and text[s + 1] in _DIGITS:
            digit = s + 1
        elif text[s] in _DIGITS:
            digit = s
        else:
            s += 1
            continue
        end = last_end[digit + 1]
        if end < digit + 6:  # none (-1), or too short
            s += 1
            continue
        found.append((s, end + 1))
        s = end + 1
    return found


_PATTERNS: Final[tuple[tuple[PersonalDataKind, _Finder, Callable[[str], bool] | None], ...]] = (
    # The same matches as `[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}`, in one pass (`_emails`).
    (PersonalDataKind.EMAIL, _emails, None),
    (
        PersonalDataKind.IBAN,
        _matches_of(re.compile(r"\b[A-Z]{2}[0-9]{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b", re.ASCII)),
        None,
    ),
    (
        PersonalDataKind.IP_ADDRESS,
        _matches_of(
            re.compile(r"\b(?:(?:25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])\.){3}(?:25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])\b", re.ASCII)
        ),
        None,
    ),
    # Seven digits or more, with the separators phone numbers are written with; not inside an id or a date. The same matches as
    # `(?<![A-Za-z0-9_.:-])\+?[0-9][0-9 ()/.-]{5,}[0-9](?![A-Za-z0-9_-])`, in one pass (`_phones`).
    (PersonalDataKind.PHONE, _phones, _phone_valid),
)

_TIMES: Final = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?(?:Z|[+-][0-9]{2}:?[0-9]{2})?)?", re.ASCII
)
"""Times (2026-10-18T09:30:00.000Z) and record ids look like numbers; they are not personal."""


def find_personal_data(text: str, known: Sequence[str] = ()) -> list[PersonalDataFinding]:
    """Personal data in `text`: mail addresses, phone numbers, IBANs, IP addresses, and any of `known` (a user's name, a
    prompt), case-insensitively. Record ids and times are left out first. For checking what marks carry: a mark holds ids, kinds
    and times, never any of these. TypeScript: `findPersonalData`."""
    found: list[PersonalDataFinding] = []
    lower = text.lower()
    for value in known:
        trimmed = value.strip(JS_SPACE)
        if len(trimmed) >= 3 and trimmed.lower() in lower:
            found.append(PersonalDataFinding(PersonalDataKind.KNOWN, value))
    cleaned = _TIMES.sub(" ", RECORD_ID_IN_TEXT.sub(" ", text))
    for kind, find, valid in _PATTERNS:
        rest: list[str] = []
        taken = 0
        for start, end in find(cleaned):
            value = cleaned[start:end]
            if valid is None or valid(value):
                found.append(PersonalDataFinding(kind, value))
            # What one pattern found is not found again by the next (an IBAN's digits are no phone number).
            rest.append(cleaned[taken:start])
            taken = end
        rest.append(cleaned[taken:])
        cleaned = " ".join(rest)
    return found
