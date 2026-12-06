"""Personal data found in text a mark carries. TypeScript: `@fadenstack/provenance` `personalData.ts`."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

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


_PATTERNS: Final[tuple[tuple[PersonalDataKind, re.Pattern[str], Callable[[str], bool] | None], ...]] = (
    (
        PersonalDataKind.EMAIL,
        re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}", re.ASCII),
        None,
    ),
    (PersonalDataKind.IBAN, re.compile(r"\b[A-Z]{2}[0-9]{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b", re.ASCII), None),
    (
        PersonalDataKind.IP_ADDRESS,
        re.compile(r"\b(?:(?:25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])\.){3}(?:25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])\b", re.ASCII),
        None,
    ),
    # Seven digits or more, with the separators phone numbers are written with; not inside an id or a date.
    (
        PersonalDataKind.PHONE,
        re.compile(r"(?<![A-Za-z0-9_.:-])\+?[0-9][0-9 ()/.-]{5,}[0-9](?![A-Za-z0-9_-])", re.ASCII),
        _phone_valid,
    ),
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
    for kind, pattern, valid in _PATTERNS:
        for match in pattern.finditer(cleaned):
            if valid is None or valid(match.group(0)):
                found.append(PersonalDataFinding(kind, match.group(0)))
        # What one pattern found is not found again by the next (an IBAN's digits are no phone number).
        cleaned = pattern.sub(" ", cleaned)
    return found
