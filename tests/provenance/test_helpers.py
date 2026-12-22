"""The edit-kind helper, the policy that only tightens, and the personal-data finder. TypeScript:
`@fadenstack/provenance` `helpers.test.ts`.

Not yet ported: none.
Not portable: none.
"""

from __future__ import annotations

import json
import random
import re
import time
from typing import cast

from fadenstack.client import DEFAULT_PROVENANCE_POLICY, EditKind, ProvenancePolicy
from fadenstack.client.provenance import OnMissing
from fadenstack.provenance.edit_kind import _Characters, edit_similarity, similarity_classifier, suggest_edit_kind
from fadenstack.provenance.personal_data import PersonalDataKind, _emails, _phones, find_personal_data
from fadenstack.provenance.policy import tighten_policy
from fadenstack.provenance.types import EditClassification, EditDecision

POLICY = DEFAULT_PROVENANCE_POLICY

ORIGINAL = "Thank you for your message. The delivery for order 4711 arrives on Friday, and the missing part comes with it."


def _classify(declared: str, media_type: str, content: str, original: str, *, tool: str = "t") -> EditDecision | None:
    decided = similarity_classifier().classify(
        EditClassification(tool=tool, declared=EditKind(declared), media_type=media_type, content=content, original=original)
    )
    return cast("EditDecision | None", decided)  # this classifier answers at once


def test_suggests_corrected_for_spelling_and_light_polish() -> None:
    assert (
        suggest_edit_kind(
            "Thank you for you message. The delivery arive on Friday.",
            "Thank you for your message. The delivery arrives on Friday.",
        )
        == "corrected"
    )
    assert suggest_edit_kind(ORIGINAL, ORIGINAL.replace("arrives on Friday", "arrives on Friday morning")) == "corrected"


def test_stays_at_rewritten_for_anything_more() -> None:
    assert suggest_edit_kind(ORIGINAL, "Your order 4711 ships Friday. The missing part is included.") == "rewritten"
    assert suggest_edit_kind(ORIGINAL, f"{ORIGINAL} We are sorry for the delay.") == "rewritten"  # a sentence more
    assert suggest_edit_kind(ORIGINAL, "") == "rewritten"


def test_measures_word_similarity_ignoring_case_punctuation_and_white_space() -> None:
    assert edit_similarity("Hello,  World!", "hello world") == 1
    assert edit_similarity("a b c d", "a x c d") == 0.75
    assert edit_similarity("", "") == 1
    assert edit_similarity("\u4f1a\u8bae\u5728\u5468\u4e94", "\u4f1a\u8bae\u5728\u5468\u4e00") == 0.8  # each CJK character a word


def test_does_not_compare_words_character_by_character_beyond_a_bound_two_long_words_are_too_long_to_compare() -> None:
    started = time.perf_counter()
    assert edit_similarity("a" * 20_000, "b" * 20_000) == 0
    assert suggest_edit_kind("a" * 20_000, "a" * 19_999 + "b") == "rewritten"
    assert time.perf_counter() - started < 1  # quadratic in the word's length before: over ten minutes
    assert suggest_edit_kind(f"{'x' * 300} end", f"{'x' * 299}y end") == "corrected"


def test_compares_long_words_within_the_bound_in_one_pass_over_each() -> None:
    started = time.perf_counter()
    assert edit_similarity("a" * 15_000, "a" * 14_999 + "b") == 1 - 1 / 15_000  # 225 million character pairs
    assert time.perf_counter() - started < 3  # the table of every character with every other: about three minutes


def _table(x: str, y: str) -> int:
    """The edit distance by code point, from the table of every character with every other."""
    previous = list(range(len(y) + 1))
    for i, p in enumerate(x, 1):
        current = [i]
        for j, q in enumerate(y, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (p != q)))
        previous = current
    return previous[len(y)]


def test_the_word_distance_is_the_tables_for_words_of_every_length() -> None:
    rng = random.Random(2026)  # noqa: S311 -- a fixed seed, not a secret
    letters = ["a", "b", "\u00e4", "\u4f1a", "\U0001f600"]  # one outside the Basic Multilingual Plane counts once
    for _ in range(3000):
        longest = rng.choice([0, 1, 2, 5, 31, 32, 33, 64, 65, 70])
        alphabet = letters[: rng.randint(1, len(letters))]
        x = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, longest)))
        y = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, longest + 3)))
        assert _Characters(y).distance(x) == _table(x, y), (x, y)


def test_gives_the_reason_the_dotnet_sdk_gives() -> None:
    corrected = "Thank you for your message. The delivery arrives on Friday."
    assert _classify(
        "rewritten", "text/plain", corrected, "Thank you for you message. The delivery arive on Friday."
    ) == EditDecision(kind=EditKind.CORRECTED, reason="small change: 95 % of words kept, the same 2 sentence(s)")
    decided = _classify("corrected", "text/plain", "Ships Friday.", corrected)
    assert decided is not None
    assert decided.kind == "rewritten"
    assert decided.reason is not None
    assert re.fullmatch(r"\d+ % of words kept, 2 to 1 sentence\(s\)", decided.reason)


def test_compares_html_and_markdown_by_the_text_a_reader_sees() -> None:
    """An editor's markup is no rewrite (the .NET SDK says the same)."""
    before = "<p>Teh report is due on friday.</p>"
    after = '<p class="MsoNormal" style="margin:0"><span lang="de">The report is due on Friday.</span></p>'
    assert suggest_edit_kind(before, after, media_type="text/html") == "corrected"
    assert suggest_edit_kind(before, after) == "rewritten"  # as plain text, the tags are words
    assert _classify("rewritten", "text/html; charset=utf-8", after, before) == EditDecision(
        kind=EditKind.CORRECTED, reason="small change: 89 % of words kept, the same 1 sentence(s)"
    )
    assert _classify(
        "rewritten", "text/markdown", "The report is due on **Friday**.", "**Teh** report is due on *friday*."
    ) == EditDecision(kind=EditKind.CORRECTED, reason="small change: 89 % of words kept, the same 1 sentence(s)")


def test_other_declared_kinds_and_missing_originals_keep_their_kind() -> None:
    """Not in the TypeScript file; what `classify` returns for what it does not judge (its `undefined`)."""
    classifier = similarity_classifier()
    assert (
        classifier.classify(
            EditClassification(tool="t", declared=EditKind.GENERATED, media_type="text/plain", content="a", original="b")
        )
        is None
    )
    assert (
        classifier.classify(EditClassification(tool="t", declared=EditKind.REWRITTEN, media_type="text/plain", content="a"))
        is None
    )
    assert (
        classifier.classify(
            EditClassification(tool="t", declared=EditKind.REWRITTEN, media_type="image/png", content=b"a", original="b")
        )
        is None
    )


KEPT = [
    "Pump P-200 on line 3 was inspected on Monday after the operators reported water under the housing.",
    "The technician will replace the seal MS-40 on Thursday morning, and line 3 runs on the standby pump in that time.",
    "The worn seal goes to the manufacturer for analysis, so that the next inspection can look for the same wear.",
    "If the leak gets worse before the visit, switch the pump off and call the service desk on the number in the contract.",
]
LAST = "Please let us know if Thursday does not suit you. We can arrange another visit within the week."


def _note(*paragraphs: str) -> str:
    return "\n\n".join(paragraphs)


def test_a_paragraph_rewritten_in_an_unchanged_text_is_rewritten() -> None:
    """Though the whole kept most of its words and sentences (`edit-kind-vectors.json` has more, for both SDKs)."""
    original = _note(*KEPT, LAST)
    revised = _note(*KEPT, "If Thursday does not suit you, just tell us. We are glad to arrange another visit this week.")
    assert edit_similarity(original, revised) > 0.85  # as a whole, a small change
    assert _classify("rewritten", "text/plain", revised, original) == EditDecision(
        kind=EditKind.REWRITTEN, reason="38 % of words kept in the changed sentences (18 of 99 words), 2 to 2 sentence(s)"
    )


def test_a_typo_fixed_or_a_word_swapped_is_corrected_a_paragraph_added_or_a_sentence_split_is_rewritten() -> None:
    original = _note(*KEPT, LAST)
    assert suggest_edit_kind(original.replace("inspected", "inspectd"), original) == "corrected"
    assert suggest_edit_kind(original, original.replace("call the service desk", "phone the service desk")) == "corrected"
    assert suggest_edit_kind(_note(*KEPT), original) == "rewritten"
    assert suggest_edit_kind(original, original.replace("morning, and line 3", "morning. Line 3")) == "rewritten"


def test_edits_in_several_places_are_each_judged_on_their_own() -> None:
    """Unchanged sentences between them do not hide a rewrite."""
    original = _note(*KEPT, LAST.replace("within", "whithin"))
    typos = _note(*KEPT, LAST)
    assert _classify("rewritten", "text/plain", typos, original.replace("inspected", "inspectd")) == EditDecision(
        kind=EditKind.CORRECTED,
        reason="small change in 2 places: 99 % of words kept in the changed sentences (25 of 99 words), the same 2 sentence(s)",
    )
    rewrite = typos.replace(KEPT[0], "On Monday our team looked at pump P-200, because water had collected under it.")
    assert edit_similarity(original, rewrite) > 0.85  # as a whole, a small change
    assert _classify("rewritten", "text/plain", rewrite, original) == EditDecision(
        kind=EditKind.REWRITTEN,
        reason="16 % of words kept in the changed sentences (place 1 of 2: 17 of 99 words), 1 to 1 sentence(s)",
    )


def test_the_same_words_throughout_are_compared_as_a_whole() -> None:
    text = _note(*KEPT)
    assert _classify("rewritten", "text/html", f"<p>{text.replace('MS-40', '<b>MS-40</b>')}</p>", text) == EditDecision(
        kind=EditKind.CORRECTED, reason="small change: 100 % of words kept, the same 4 sentence(s)"
    )
    assert (
        suggest_edit_kind(text, text.replace("Monday after", "Monday. After")) == "rewritten"
    )  # the same words, a sentence more


def test_tighten_policy_takes_what_is_stricter_and_ignores_what_is_looser_saying_so() -> None:
    told: list[str] = []
    tightened = tighten_policy(
        POLICY,
        ProvenancePolicy(
            on_missing=OnMissing.REFUSE, short_text_tokens=50, exempt_edit_kinds=(EditKind.TRANSLATED,), visible_label=True
        ),
        told.append,
    )
    assert tightened.on_missing == "refuse"
    assert tightened.short_text_tokens == 50
    assert tightened.exempt_edit_kinds == (EditKind.TRANSLATED,)
    assert tightened.visible_label is True
    assert told == []
    strict = POLICY.model_copy(
        update={
            "on_missing": OnMissing.REFUSE,
            "short_text_tokens": 100,
            "exempt_edit_kinds": (EditKind.TRANSLATED,),
            "output_log": True,
        }
    )
    looser = ProvenancePolicy(
        on_missing=OnMissing.RECORD,
        short_text_tokens=300,
        exempt_edit_kinds=(EditKind.TRANSLATED, EditKind.CORRECTED),
        internal_technical=True,
        output_log=False,
    )
    kept = tighten_policy(strict, looser, told.append)
    assert kept == strict
    assert len(told) == 5


def test_find_personal_data_finds_addresses_numbers_and_known_values_never_ids_or_times() -> None:
    found = find_personal_data(
        "Mail erika@example.com, call +49 30 1234567, pay DE89 3704 0044 0532 0130 00 from 10.0.0.12.", ["Erika"]
    )
    assert sorted(f.kind for f in found) == sorted(
        [
            PersonalDataKind.EMAIL,
            PersonalDataKind.IBAN,
            PersonalDataKind.IP_ADDRESS,
            PersonalDataKind.KNOWN,
            PersonalDataKind.PHONE,
        ]
    )
    record = json.dumps({"id": "3f2c8a8e-1234-4567-8901-234567890123", "created_at": "2026-10-18T09:30:00.123Z", "v": 1})
    assert find_personal_data(record) == []


def test_find_personal_data_reads_long_runs_without_a_match_in_linear_time() -> None:
    # The patterns read such a run again from each of its characters before: over ten seconds for 50 KB.
    half = 500_000
    for text in ["a" * half, "1." * (half // 2), "x@" + "a-" * (half // 2), "x@" + "a." * (half // 2), " 1-" * (half // 3)]:
        started = time.perf_counter()
        find_personal_data(text)
        assert time.perf_counter() - started < 3, text[:6]


def test_find_personal_data_finds_what_the_patterns_found() -> None:
    # The run before an @, the domain up to its last part of two letters or more, whole numbers.
    def found(text: str) -> list[str]:
        return [f"{f.kind}:{f.value}" for f in find_personal_data(text)]

    assert found("a@b@c.de x.y@mail.example.co1 z@q.r") == ["email:b@c.de", "email:x.y@mail.example.co"]
    assert found("+49 (30) 123-4567-x and 1-2-3-4-5-6-7") == ["phone:1-2-3-4-5-6-7"]  # no number ends before a "-"
    assert found("tel 030 1234567. or 030/123 45") == ["phone:030 1234567", "phone:030/123 45"]


# The patterns the one-pass finders replaced, kept here to compare the two on generated texts.
_OLD_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}", re.ASCII)
_OLD_PHONE = re.compile(r"(?<![A-Za-z0-9_.:-])\+?[0-9][0-9 ()/.-]{5,}[0-9](?![A-Za-z0-9_-])", re.ASCII)


def test_the_one_pass_finders_give_the_matches_of_the_patterns() -> None:
    rng = random.Random(600)  # noqa: S311 -- a fixed seed, not a secret
    pieces = [*"aZ09_.:-@+%()/ \t", "de", "co", "123", "4567", "(30)", "+49", "\u00e4", "\U0001f600"]

    def part(characters: str, longest: int) -> str:
        return "".join(rng.choice(characters) for _ in range(rng.randint(0, longest)))

    def address() -> str:
        labels = ".".join(part("ab1-Z", 4) for _ in range(rng.randint(0, 4)))
        return part("ab1._%+-", 5) + "@" + labels + rng.choice(["", ".", "-"])

    for _ in range(4000):
        text = "".join(address() if rng.random() < 0.3 else rng.choice(pieces) for _ in range(rng.randint(0, 12)))
        assert _emails(text) == [(m.start(), m.end()) for m in _OLD_EMAIL.finditer(text)], text
        assert _phones(text) == [(m.start(), m.end()) for m in _OLD_PHONE.finditer(text)], text
