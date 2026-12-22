"""The linear scanners give the results of the patterns they replaced, and read long texts in one pass."""

from __future__ import annotations

import random
import re
import time
from collections.abc import Callable
from typing import Final

import pytest

from fadenstack.provenance.content import JS_SPACE
from fadenstack.provenance.linear_scan import attributes_and_comments, is_delimiter_row, replace_tags, strip_heading_close

# The patterns the scanners replaced, kept here to compare the two on generated strings.
_OLD_TAG: Final = re.compile("<[^>]*>")
_OLD_DELIMITER_ROW: Final = re.compile(r"[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*")
_OLD_HEADING_CLOSE: Final = re.compile(r"(?:^|[ \t]+)#+[ \t]*\Z")
_OLD_ROW_TRIM: Final = re.compile(r"^[ \t]+|[ \t]+\Z")
_OLD_VALUES: Final = re.compile(rf"=[{JS_SPACE}]*(\"[^\"]*\"|'[^']*')|<!--(.*?)-->", re.DOTALL)

_CHARS: Final = ["<", ">", "a", " ", "\t", "\n", '"', "'", "=", "/", "|", "-", ":", "#", "`", "p", "!", "\u00a0", "\ufeff"]
_PIECES: Final = [
    "<a",
    "<p",
    " ",
    "  ",
    "x",
    "=",
    "=v",
    '"q"',
    "'q'",
    '"',
    "'",
    ">",
    "/>",
    "<",
    "<!--",
    "-->",
    "|",
    "---",
    ":-:",
    "#",
    " #",
]


def _samples(seed: int, count: int) -> list[str]:
    generator = random.Random(seed)  # noqa: S311 -- a fixed seed, not a secret
    found = [""]
    for i in range(count):
        length = generator.randint(0, 60)
        if i % 2 == 0:
            text = "".join(generator.choice(_CHARS) for _ in range(length))
        else:
            parts: list[str] = []
            while sum(len(p) for p in parts) < length:
                parts.append(generator.choice(_PIECES))
            text = "".join(parts)[:length]
        found.append(text)
    return found


_SAMPLES: Final = _samples(20261222, 30000)


def test_tags_are_replaced_as_the_pattern_did() -> None:
    for text in _SAMPLES:
        assert replace_tags(text, " ") == _OLD_TAG.sub(" ", text), repr(text)


def test_delimiter_rows_are_found_as_the_pattern_did() -> None:
    rows = 0
    for text in _SAMPLES:
        expected = _OLD_DELIMITER_ROW.fullmatch(text) is not None
        rows += expected
        assert is_delimiter_row(text) == expected, repr(text)
    assert rows > 20


def test_closing_heading_marks_go_as_the_pattern_removed_them() -> None:
    for text in _SAMPLES:
        assert strip_heading_close(text) == _OLD_HEADING_CLOSE.sub("", text, count=1), repr(text)


def test_a_table_row_is_trimmed_of_blanks_as_the_pattern_did() -> None:
    for text in _SAMPLES:
        assert text.strip(" \t") == _OLD_ROW_TRIM.sub("", text), repr(text)


def test_quoted_values_and_comments_are_found_as_the_pattern_did() -> None:
    for text in _SAMPLES:
        expected = [m.group(1) or m.group(2) or "" for m in _OLD_VALUES.finditer(text)]
        assert attributes_and_comments(text) == expected, repr(text)


def _within(seconds: float, run: Callable[[], object]) -> None:
    started = time.perf_counter()
    run()
    assert time.perf_counter() - started < seconds


@pytest.mark.timing
def test_one_megabyte_of_unclosed_tags_is_read_in_one_pass() -> None:
    _within(2, lambda: replace_tags("<" * 1_000_000, " "))
    _within(2, lambda: replace_tags("<a " * 333_333, " "))


@pytest.mark.timing
def test_one_megabyte_of_blanks_and_marks_is_read_in_one_pass() -> None:
    blanks = " " * 1_000_000
    _within(2, lambda: is_delimiter_row(blanks + "x"))
    _within(2, lambda: is_delimiter_row("-" + blanks + "|" + blanks + "x"))
    _within(2, lambda: is_delimiter_row("|-" * 500_000 + "x"))
    _within(2, lambda: strip_heading_close(blanks + "x"))
    _within(2, lambda: strip_heading_close("a" + blanks + "#" * 1_000_000 + blanks))
    assert strip_heading_close("a" + blanks + "#" * 1000 + blanks) == "a"


@pytest.mark.timing
def test_one_megabyte_of_comment_openers_and_equal_signs_is_read_in_one_pass() -> None:
    _within(2, lambda: attributes_and_comments("<!--" * 250_000))
    _within(2, lambda: attributes_and_comments("= " * 500_000 + '"'))
    _within(2, lambda: attributes_and_comments('="' * 500_000))
