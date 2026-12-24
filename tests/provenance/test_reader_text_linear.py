"""The reader text reads in one pass and gives what the reader before it gave (`old_reader_text`), but for the three limits:
link text nested more than `MAX_LINK_DEPTH` deep is read as text, a text longer than `MAX_LABEL_LENGTH` names no definition,
and markup longer than `MAX_READER_TEXT_LENGTH` is not read (Compliance's blind review, 22 Dec: unclosed tags, quote markers,
brackets, links and emphasis runs took time growing with the square of their number). The .NET SDK's ReaderTextLinearTests
and the TypeScript SDK's readerTextLinear.test.ts hold the same cases."""

from __future__ import annotations

import importlib
import random
import time

import pytest

from fadenstack.provenance.reader_text import (
    MAX_LABEL_LENGTH,
    MAX_LINK_DEPTH,
    MAX_READER_TEXT_LENGTH,
    html_text,
    markdown_text,
    reader_text,
    reader_text_sha256,
)

from . import old_reader_text as old

module = importlib.import_module("fadenstack.provenance.reader_text")  # the package's `reader_text` is the function

_PIECES = (
    "<a ", "<p>", "</p>", "<b", ">", "<", "=", '"', "'", "<!--", "-->", "<script>", "</script>", "&amp;", " ", "  ", "\n", "\t",
    "a", "Wort", "[", "]", "(", ")", "![", "](", "\\", "`", "``", "```", "*", "**", "_", "__", "~", "> ", ">", "#", "# ", "- ",
    "1. ", "|", "---", "<http://a", "<x@y.z>", "[a]: /u", "[x]", "[]", "\r\n", ":",
)  # fmt: skip


def _samples(seed: int, count: int) -> list[str]:
    rng = random.Random(seed)  # noqa: S311 -- a fixed seed, not a secret
    out = [""]
    for _ in range(count):
        length = rng.randrange(80)
        text = ""
        while len(text) < length:
            text += rng.choice(_PIECES)
        out.append(text)
    return out


_STRINGS = _samples(20261222, 40_000)


def test_html_reads_as_the_reader_before_it_read() -> None:
    for text in _STRINGS:
        assert html_text(text) == old.html_text(text), text


def test_markdown_reads_as_the_reader_before_it_read() -> None:
    for text in _STRINGS:
        assert markdown_text(text) == old.markdown_text(text), text


def test_the_table_of_tag_ends_gives_each_start_what_one_search_gives() -> None:
    for text in _STRINGS[:5000]:
        ends = module._tag_ends(text)  # pyright: ignore[reportPrivateUsage]
        assert ends == [old._tag_end(text, k) for k in range(len(text) + 1)], text


def test_a_reading_finds_each_closer_and_backtick_run_as_one_search_finds_it() -> None:
    for text in _STRINGS[:5000]:
        reading = module._Reading(text)  # pyright: ignore[reportPrivateUsage]
        for k, c in enumerate(text):
            if c == "[":
                assert reading.matching(k, "[", "]") == old._matching(text, k, "[", "]"), (text, k)
            elif c == "(":
                assert reading.matching(k, "(", ")") == old._matching(text, k, "(", ")"), (text, k)
            if c == "`" and (k == 0 or text[k - 1] != "`"):
                run = old._run_of(text, k, "`")
                assert reading.backticks(k + run, run, len(text)) == old._backticks(text, k + run, run), (text, k)


def _repeat(piece: str) -> str:
    return piece * (400_000 // len(piece))


_SLOW = [
    ("text/html", _repeat("<a ")),
    ("text/markdown", _repeat("<a ")),
    ("text/markdown", _repeat(">")),
    ("text/markdown", _repeat("[")),
    ("text/markdown", _repeat("<http://a")),
    ("text/markdown", _repeat("[a](b")),
    ("text/markdown", _repeat("*a ") + _repeat("a_ ")),
    ("text/markdown", "[" * 200_000 + "]" * 200_000),
    ("text/markdown", _repeat("`a``b")),
    ("text/html", _repeat('<a x="')),
    ("text/html", _repeat("<a")),
    ("text/html", _repeat("<!")),
    ("text/markdown", _repeat("<a")),
    ("text/markdown", "[x]: /u\n" + "[" * 200_000 + "x" + "]" * 200_000),
    ("text/markdown", "[" + "x" * 1_000 + "]: /u\n" + "[" * 200_000 + "x" * 1_000 + "]" * 200_000),
    ("text/markdown", "[" + "x" * 200_000 + "]: /u\n" + "[" * 100_000 + "]" * 100_000),
    ("text/markdown", " ".join("`" * k for k in range(1, 894))),
    ("text/markdown", "[" + "x" * 999 + "]: /u\n" + ("[" * 499 + "]" * 499 + " ") * 399),
]


@pytest.mark.parametrize(("media_type", "text"), _SLOW, ids=[f"{t}:{s[:12]!r}" for t, s in _SLOW])
def test_four_hundred_thousand_characters_of_a_slow_pattern_read_in_a_moment(media_type: str, text: str) -> None:
    # Before: 40,000 characters took up to 73 seconds, and ten times as many a hundred times as long. The process's own CPU time,
    # not the wall clock: other programs on a busy machine do not count (11.3 s wall clock was seen for a 3 s case, blind test
    # 24 Dec 2026). 30 s is room for a slow machine, never for a square (hours at this length).
    started = time.process_time()
    reader_text(text, media_type)
    assert time.process_time() - started < 30


async def test_markup_longer_than_the_limit_is_not_read_and_has_no_text_hash() -> None:
    at = "<p>" + "x" * (MAX_READER_TEXT_LENGTH - 7) + "</p>"
    assert len(at) == MAX_READER_TEXT_LENGTH
    assert reader_text(at, "text/html") == html_text(at)
    assert await reader_text_sha256(at, "text/html") is not None

    over = at + " "
    assert reader_text(over, "text/html") is over
    assert reader_text(over, "text/markdown") is over
    assert await reader_text_sha256(over, "text/html") is None
    assert await reader_text_sha256(over, "text/markdown") is None

    # The limit counts UTF-16 code units, as the other SDKs do: a character outside the Basic Multilingual Plane counts two.
    wide = "<p>" + "\U0001f600" * (MAX_READER_TEXT_LENGTH // 2) + "</p>"
    assert len(wide) < MAX_READER_TEXT_LENGTH
    assert reader_text(wide, "text/html") is wide
    assert await reader_text_sha256(wide, "text/html") is None


def test_link_text_nested_deeper_than_the_limit_is_read_as_text_and_never_runs_out_of_stack() -> None:
    def nested(depth: int) -> str:
        return "[" * depth + "Wort" + "](u)" * depth

    within = nested(MAX_LINK_DEPTH + 1)  # the outer link and 32 inside it
    assert markdown_text(within) == old.markdown_text(within) == "Wort\n"
    assert markdown_text(nested(MAX_LINK_DEPTH + 2)) == "[Wort](u)\n"
    deep = nested(100_000)  # the reader before this one ran out of stack here
    assert markdown_text(deep).startswith("[" * (100_000 - MAX_LINK_DEPTH - 1) + "Wort](u)")


def test_a_label_of_999_characters_at_most_names_its_definition_and_a_text_with_more_characters_than_any_label_names_none() -> (
    None
):
    label = "x" * MAX_LABEL_LENGTH
    shorter = label[2:]
    named = f"[{label}]: /u\nWort [{label}] [ {shorter} ] [{label}x]"
    assert markdown_text(named) == old.markdown_text(named) == f"Wort {label} [ {shorter} ] [{label}x]\n"
    spaced = f"[{shorter}]: /u\nWort [{shorter}] [ {shorter} ]"
    assert markdown_text(spaced) == old.markdown_text(spaced) == f"Wort {shorter}  {shorter} \n"
    longer = label + "x"
    assert markdown_text(f"[{longer}]: /u\nWort [{longer}]") == f"Wort [{longer}]\n"
    # In UTF-16 code units, as the other SDKs count: 500 characters outside the Basic Multilingual Plane are 1,000.
    wide = "\U0001f600" * 500
    assert markdown_text(f"[{wide}]: /u\nWort [{wide}]") == f"Wort [{wide}]\n"
    narrow = "\U0001f600" * 499
    assert markdown_text(f"[{narrow}]: /u\nWort [{narrow}]") == f"Wort {narrow}\n"
