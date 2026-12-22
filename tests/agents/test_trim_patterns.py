"""The trims that replaced patterns give the results the patterns gave, and read long texts in one pass."""

from __future__ import annotations

import random
import re
import time
from typing import Final

from fadenstack.agents.text_calls import text_call
from fadenstack.agents.transcript import title_of
from fadenstack.client.endpoints.endpoint_url import _without_trailing_slashes  # pyright: ignore[reportPrivateUsage]
from fadenstack.skills.skill_rules import _strip_quotes  # pyright: ignore[reportPrivateUsage]

_SPACE: Final = r"\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_OLD_EDGES: Final = re.compile(rf"^[{_SPACE}]+|[{_SPACE}]+\Z")
_OLD_QUOTES: Final = re.compile(r"^[\"']+|[\"']+$")
_OLD_SLASHES: Final = re.compile(r"/+$")

_CHARS: Final = ["a", " ", "\t", "\n", '"', "'", "/", "\u00a0", "\ufeff", "\u2003", "\u0085", "\x1c", "{", "}"]


def _samples(seed: int, count: int) -> list[str]:
    generator = random.Random(seed)  # noqa: S311 -- a fixed seed, not a secret
    return ["", *("".join(generator.choice(_CHARS) for _ in range(generator.randint(0, 60))) for _ in range(count))]


_SAMPLES: Final = _samples(20261222, 20000)


def test_javascript_white_space_is_trimmed_as_the_pattern_did() -> None:
    chars = (
        "\t\n\u000b\u000c\r \u00a0\u1680"
        + "".join(chr(c) for c in range(0x2000, 0x200B))
        + "\u2028\u2029\u202f\u205f\u3000\ufeff"
    )
    for text in _SAMPLES:
        assert text.strip(chars) == _OLD_EDGES.sub("", text), repr(text)


def test_quotes_are_trimmed_as_the_pattern_did() -> None:
    for text in _SAMPLES:
        assert _strip_quotes(text) == _OLD_QUOTES.sub("", text), repr(text)


def test_trailing_slashes_go_as_the_pattern_removed_them() -> None:
    for text in _SAMPLES:
        assert _without_trailing_slashes(text) == _OLD_SLASHES.sub("", text), repr(text)


def test_one_megabyte_of_repeated_marks_is_trimmed_in_one_pass() -> None:
    started = time.perf_counter()
    assert _strip_quotes('"' * 1_000_000 + "x" + "'" * 1_000_000) == "x"
    assert text_call(" " * 1_000_000 + "x" + " " * 1_000_000, None) is None
    assert title_of(" " * 1_000_000 + "x") == "x"
    assert _without_trailing_slashes("/a" + "/" * 1_000_000) == "/a"
    assert time.perf_counter() - started < 2
