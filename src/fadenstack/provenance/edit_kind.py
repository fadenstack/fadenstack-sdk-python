"""The edit kind of a revision, from how many of the words stayed. TypeScript: @fadenstack/provenance editKind.ts. .NET:
SimilarityEditClassifier.

PARITY: `EditSimilarityOptions` is two keyword-only parameters here (`min_similarity`, `media_type`), as PORTING.md section 3
has options objects. A word's `start` and the sentence ends index the normalised text by code point; TypeScript indexes UTF-16
units, consistently, so the words, sentences and slices agree. `_word_distance` takes the length test and the denominator
from the UTF-16 length, as TypeScript's `.length` does, and the edit distance from the code points (`codePoints`), so a word
with characters outside the Basic Multilingual Plane costs what it costs there; so does the bound on character pairs
(`_character_cells`). The reason's percentage rounds half up, as `Math.round` does (Python's `round` rounds half to even).
"""

from __future__ import annotations

import math
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from fadenstack.client import EditKind, normalize_text
from fadenstack.provenance.content import is_cjk
from fadenstack.provenance.reader_text import reader_text
from fadenstack.provenance.types import EditClassification, EditClassifier, EditDecision

__all__ = ["edit_similarity", "similarity_classifier", "suggest_edit_kind"]

_MAX_CELLS: Final = 4_000_000
"""Above this many word pairs (or sentence pairs) the texts are not compared: `rewritten`."""
_MAX_CHARACTER_CELLS: Final = 256_000_000
"""Above this many character pairs in the words that are compared character by character (words of lengths at most three
apart), the texts are not compared either: `rewritten`. Word pairs alone do not bound the work, since one long word compares
every character with every character of another. Prose within `_MAX_CELLS` stays well below it. TypeScript:
`MAX_CHARACTER_CELLS`."""
_DEFAULT_MIN: Final = 0.85
_SENTENCE_MARK: Final = ".!?\u3002\uff01\uff1f"
_JOINER: Final = "'\u2019-"


def _is_letter(c: str) -> bool:
    return c != "" and unicodedata.category(c)[0] in ("L", "N")


@dataclass(frozen=True, slots=True)
class _Word:
    """A word of a text: in lower case, where it starts in the text, and which of its sentences it is in (from 0)."""

    text: str
    start: int
    sentence: int


@dataclass(frozen=True, slots=True)
class _Prose:
    """A text as the classifier reads it: normalised as it is hashed and in lower case, and its words."""

    normal: str
    words: tuple[_Word, ...]


def _prose(text: str) -> _Prose:
    """A text's words, as both SDKs split them: after the normalisation of hashing and in lower case, runs of letters and
    digits (an apostrophe or hyphen between two of them stays in the word), each CJK character a word of its own; punctuation
    and white space separate. Each word knows its sentence (see `_sentence_ends`)."""
    normal = normalize_text(text).lower()
    ends = _sentence_ends(normal)
    words: list[_Word] = []
    word = ""
    start = 0
    sentence = 0

    def flush() -> None:
        nonlocal word, sentence
        if not word:
            return
        while sentence < len(ends) and ends[sentence] < start:
            sentence += 1
        words.append(_Word(word, start, sentence))
        word = ""

    for at, c in enumerate(normal):
        if is_cjk(ord(c)):
            flush()
            word = c
            start = at
            flush()
        elif _is_letter(c) or (c in _JOINER and word and _is_letter(normal[at + 1] if at + 1 < len(normal) else "")):
            if not word:
                start = at
            word += c
        else:
            flush()
    flush()
    return _Prose(normal, tuple(words))


def _sentence_ends(normal: str) -> list[int]:
    """Where sentences end in a normalised text: the last mark of each run of `. ! ? U+3002 U+FF01 U+FF1F` followed by a
    space, the end or a CJK character."""
    ends: list[int] = []
    for i, c in enumerate(normal):
        if c not in _SENTENCE_MARK:
            continue
        following = normal[i + 1] if i + 1 < len(normal) else None
        if following is not None and following in _SENTENCE_MARK:
            continue  # the run ends later
        if following is None or following == " " or is_cjk(ord(following)):
            ends.append(i)
    return ends


def _sentence_count(normal: str) -> int:
    """How many sentences a normalised text has: its sentence ends, and one more when it does not end with a mark; none when
    empty."""
    text = normal.removeprefix(" ").removesuffix(" ")
    if not text:
        return 0
    return len(_sentence_ends(text)) + (0 if text[-1] in _SENTENCE_MARK else 1)


def _utf16_len(text: str) -> int:
    return sum(2 if ord(c) > 0xFFFF else 1 for c in text)


def _word_distance(a: Sequence[str], b: Sequence[str]) -> float:
    """The word-level edit distance. Replacing one word by another costs how far apart they are in characters, so a typo fixed
    costs a fraction: 0 for the same word, 1 for words more than three characters apart in length, else their edit distance by
    code point over the longer word's length (the lengths in UTF-16 units, as TypeScript's `.length`). Each word of `b` is read
    into its bit masks once (`_Characters`). TypeScript: `wordDistance`."""
    la = [_utf16_len(w) for w in a]
    lb = [_utf16_len(w) for w in b]
    characters: dict[str, _Characters] = {}
    previous = [float(j) for j in range(len(b) + 1)]
    for i, x in enumerate(a, 1):
        lx = la[i - 1]
        current = [float(i)]
        for j, y in enumerate(b, 1):
            ly = lb[j - 1]
            if x == y:
                cost = 0.0
            elif abs(lx - ly) > 3:
                cost = 1.0
            else:
                of_y = characters.get(y)
                if of_y is None:
                    of_y = characters[y] = _Characters(y)
                cost = min(1.0, of_y.distance(x) / max(lx, ly))
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost))
        previous = current
    return previous[len(b)]


class _Characters:
    """A word's code points as bit masks, to give its edit distance to another word by code point (insert, delete and replace
    each cost 1) in one pass over the other word: the bit-parallel method of G. Myers (1999), in H. Hyyrö's form for the whole of
    both words (2003). The same distances as the table of every character with every other, in a fraction of the time for long
    words."""

    __slots__ = ("_full", "_length", "_masks", "_top")

    def __init__(self, word: str) -> None:
        masks: dict[str, int] = {}
        for k, c in enumerate(word):
            masks[c] = masks.get(c, 0) | 1 << k
        self._masks = masks
        self._length = len(word)
        self._full = (1 << self._length) - 1
        self._top = 1 << (self._length - 1) if self._length else 0

    def distance(self, other: str) -> int:
        """The edit distance from `other` to this word, by code point."""
        if self._length == 0:
            return len(other)
        masks, full, top = self._masks, self._full, self._top
        positive = full  # the vertical differences of the column that are +1, as bits
        negative = 0  # those that are -1
        score = self._length
        for c in other:
            equal = masks.get(c, 0)
            vertical = equal | negative
            horizontal = (((equal & positive) + positive) ^ positive) | equal
            up = negative | (~(horizontal | positive) & full)
            down = positive & horizontal
            if up & top:
                score += 1
            elif down & top:
                score -= 1
            up = ((up << 1) | 1) & full  # the top row grows by one with each character
            down = (down << 1) & full
            positive = down | (~(vertical | up) & full)
            negative = up & vertical
        return score


def _character_cells(a: Sequence[str], b: Sequence[str]) -> int:
    """At most how many character pairs `_word_distance` compares for every word of `a` against every word of `b`: the products
    of the lengths of the words at most three characters apart in length. TypeScript: `characterCells`."""
    by_length: dict[int, int] = {}  # length: the sum of the lengths of b's words of that length
    for w in b:
        n = _utf16_len(w)
        by_length[n] = by_length.get(n, 0) + n
    cells = 0
    for w in a:
        n = _utf16_len(w)
        for d in range(-3, 4):
            cells += n * by_length.get(n + d, 0)
        if cells > _MAX_CHARACTER_CELLS:
            break
    return cells


def _measure(a: Sequence[str], b: Sequence[str]) -> tuple[float, int] | None:
    """The word-level edit distance and the longer side's word count; None for texts too long to compare."""
    longest = max(len(a), len(b))
    if longest == 0:
        return (0.0, longest)
    if len(a) * len(b) > _MAX_CELLS or _character_cells(a, b) > _MAX_CHARACTER_CELLS:
        return None
    return (_word_distance(a, b), longest)


def _similarity(a: Sequence[str], b: Sequence[str]) -> float | None:
    m = _measure(a, b)
    if m is None:
        return None
    return 1.0 if m[1] == 0 else 1 - m[0] / m[1]


def edit_similarity(original: str, revised: str) -> float:
    """How alike two texts are, from 0 to 1: one less the word-level edit distance over the longer text's word count. A
    substituted word costs its character distance over its length (a typo fixed costs less than a word changed; words more than
    three characters apart in length cost 1). 1 for the same words; 0 for texts too long to compare. The .NET SDK's
    `SimilarityEditClassifier.WordSimilarity` is the same."""
    found = _similarity([w.text for w in _prose(original).words], [w.text for w in _prose(revised).words])
    return 0.0 if found is None else found


@dataclass(frozen=True, slots=True)
class _Judgement:
    kind: EditKind
    reason: str


@dataclass(slots=True)
class _Span:
    """Words [a0, a1) of the original and [b0, b1) of the revision."""

    a0: int
    a1: int
    b0: int
    b1: int


@dataclass(slots=True)
class _Comparison:
    """A comparison of two runs of words: how many were kept, the sentences on each side, and whether that is a small change."""

    distance: float
    longest: int
    kept: float
    sentences: tuple[int, int]
    small: bool


def _compare(a: Sequence[str], b: Sequence[str], text_a: str, text_b: str, minimum: float) -> _Comparison | None:
    m = _measure(a, b)
    if m is None:
        return None
    distance, longest = m
    kept = 1.0 if longest == 0 else 1 - distance / longest
    sentences = (_sentence_count(text_a), _sentence_count(text_b))
    ratio = (1.0 if len(b) == 0 else math.inf) if len(a) == 0 else len(b) / len(a)
    small = kept >= minimum and sentences[0] == sentences[1] and 0.8 <= ratio <= 1.25
    return _Comparison(distance, longest, kept, sentences, small)


def _js_round(value: float) -> int:
    """`Math.round`: halves go up."""
    floor = math.floor(value)
    return floor + 1 if value - floor >= 0.5 else floor


def _verdict(c: _Comparison, scope: str = "", places: int = 1) -> _Judgement:
    """The reason as both SDKs record it; `scope` says what was compared when it was not the whole text."""
    kept = f"{_js_round(c.kept * 100)} %"
    if c.small:
        where = f" in {places} places" if places > 1 else ""
        return _Judgement(
            EditKind.CORRECTED, f"small change{where}: {kept} of words kept{scope}, the same {c.sentences[0]} sentence(s)"
        )
    return _Judgement(EditKind.REWRITTEN, f"{kept} of words kept{scope}, {c.sentences[0]} to {c.sentences[1]} sentence(s)")


def _judge_whole(a: _Prose, b: _Prose, minimum: float) -> _Judgement:
    """The whole of both texts, as the classifier has always compared them."""
    c = _compare([w.text for w in a.words], [w.text for w in b.words], a.normal, b.normal, minimum)
    return _Judgement(EditKind.REWRITTEN, "too long to compare") if c is None else _verdict(c)


def _boundary(x: _Prose, i: int) -> bool:
    """Whether a sentence starts (or ends) before word `i`: at either end, or between two words of different sentences."""
    return i == 0 or i == len(x.words) or x.words[i - 1].sentence != x.words[i].sentence


def _changed_region(a: _Prose, b: _Prose) -> _Span | None:
    """What changed, in whole sentences: the words between the common leading and trailing words of both texts, widened on both
    sides to where a sentence starts and ends in both (so a word added or fixed is judged with its sentence, not alone). None
    when the words are the same."""
    na = len(a.words)
    nb = len(b.words)
    lead = 0
    while lead < na and lead < nb and a.words[lead].text == b.words[lead].text:
        lead += 1
    if lead == na and lead == nb:
        return None
    trail = 0
    while trail < na - lead and trail < nb - lead and a.words[na - 1 - trail].text == b.words[nb - 1 - trail].text:
        trail += 1
    # The words before the change are the same in both texts, and so are those after: one index for the start, one count of
    # shared words after the change for the end. Each text's sentences may end elsewhere (a full stop added), so the region
    # grows until it starts and ends at a sentence's edge in both.
    start = lead
    after = trail
    grown = True
    while grown:
        grown = False
        for x in (a, b):
            if not _boundary(x, start):
                while not _boundary(x, start):
                    start -= 1
                grown = True
            end = len(x.words) - after
            if not _boundary(x, end):
                while not _boundary(x, end):
                    end += 1
                after = len(x.words) - end
                grown = True
    return _Span(start, na - after, start, nb - after)


@dataclass(frozen=True, slots=True)
class _Sentence:
    start: int
    stop: int
    key: str


def _sentences_in(x: _Prose, start: int, stop: int) -> list[_Sentence]:
    """The sentences among words [start, stop) of a text, which start and end at sentence edges: their words, and their words
    as one key."""
    out: list[_Sentence] = []
    i = start
    while i < stop:
        j = i + 1
        while j < stop and not _boundary(x, j):
            j += 1
        out.append(_Sentence(i, j, " ".join(w.text for w in x.words[i:j])))
        i = j
    return out


def _places_in(a: _Prose, b: _Prose, region: _Span) -> list[_Span] | None:
    """The places that changed within the region: runs of sentences between sentences both texts have word for word (their
    longest common run of sentences). None when there are too many sentences to line up."""
    sa = _sentences_in(a, region.a0, region.a1)
    sb = _sentences_in(b, region.b0, region.b1)
    if len(sa) * len(sb) > _MAX_CELLS:
        return None
    width = len(sb) + 1
    # common[i * width + j]: the most sentences sa[i..] and sb[j..] have in common, in order.
    common = [0] * ((len(sa) + 1) * width)
    for i in range(len(sa) - 1, -1, -1):
        for j in range(len(sb) - 1, -1, -1):
            common[i * width + j] = (
                common[(i + 1) * width + j + 1] + 1
                if sa[i].key == sb[j].key
                else max(common[(i + 1) * width + j], common[i * width + j + 1])
            )
    places: list[_Span] = []

    def at(s: list[_Sentence], k: int, end: int) -> int:
        return s[k].start if k < len(s) else end

    gi = 0
    gj = 0

    def close(i: int, j: int) -> None:
        if i > gi or j > gj:
            places.append(_Span(at(sa, gi, region.a1), at(sa, i, region.a1), at(sb, gj, region.b1), at(sb, j, region.b1)))

    i = 0
    j = 0
    while i < len(sa) and j < len(sb):
        if sa[i].key == sb[j].key:
            close(i, j)
            i += 1
            j += 1
            gi = i
            gj = j
        elif common[(i + 1) * width + j] >= common[i * width + j + 1]:
            i += 1
        else:
            j += 1
    close(len(sa), len(sb))
    return places


def _text_of(x: _Prose, start: int, stop: int) -> str:
    """The text of words [start, stop): from the first word's start to the next word's (or the end); "" for none."""
    if start >= stop:
        return ""
    return x.normal[x.words[start].start : (x.words[stop].start if stop < len(x.words) else len(x.normal))]


def _judge(before: str, after: str, minimum: float) -> _Judgement:
    """The kind and why, as both SDKs judge it and record the reason. Only what changed is judged, in whole sentences: a
    rewritten paragraph inside an unchanged document is a rewrite, however much of the document stayed. Edits in several
    places, apart from each other by sentences that stayed word for word, are each judged on their own, and the revision is
    `corrected` only when every one is a small change: judged together, the unchanged sentences between them would count as
    kept words and let a rewrite at one end pass as a correction. The same words throughout (or one change that spans both
    texts) are judged as a whole, as before."""
    a = _prose(before)
    b = _prose(after)
    region = _changed_region(a, b)
    if region is None:
        return _judge_whole(a, b, minimum)
    places = _places_in(a, b, region)
    total = len(a.words)
    if places is None:
        return _Judgement(
            EditKind.REWRITTEN, f"too long to compare in the changed sentences ({region.a1 - region.a0} of {total} words)"
        )
    if len(places) == 1:
        only = places[0]
        if only.a0 == 0 and only.b0 == 0 and only.a1 == total and only.b1 == len(b.words):
            return _judge_whole(a, b, minimum)

    def scope(words: int, place: int | None = None) -> str:
        which = "" if place is None else f"place {place} of {len(places or [])}: "
        return f" in the changed sentences ({which}{words} of {total} words)"

    distance = 0.0
    longest = 0
    sentences = (0, 0)
    words = 0
    for k, p in enumerate(places):
        c = _compare(
            [w.text for w in a.words[p.a0 : p.a1]],
            [w.text for w in b.words[p.b0 : p.b1]],
            _text_of(a, p.a0, p.a1),
            _text_of(b, p.b0, p.b1),
            minimum,
        )
        place = k + 1 if len(places) > 1 else None
        if c is None:
            return _Judgement(EditKind.REWRITTEN, f"too long to compare{scope(p.a1 - p.a0, place)}")
        if not c.small:
            return _verdict(c, scope(p.a1 - p.a0, place))
        distance += c.distance
        longest += c.longest
        sentences = (sentences[0] + c.sentences[0], sentences[1] + c.sentences[1])
        words += p.a1 - p.a0
    kept = 1.0 if longest == 0 else 1 - distance / longest
    return _verdict(_Comparison(distance, longest, kept, sentences, small=True), scope(words), len(places))


def suggest_edit_kind(
    original: str, revised: str, *, min_similarity: float | None = None, media_type: str | None = None
) -> EditKind:
    """The edit kind for a revision of `original`: `corrected` (exempt: spelling, grammar, a light polish) only for a small
    change -- in the sentences that changed, word similarity at least `min_similarity`, the same number of sentences, and a word
    count within 0.8 to 1.25 times; edits in several places each on their own -- and `rewritten` (marked) otherwise. When in
    doubt, it marks. HTML and Markdown (`media_type`) are compared by the text a reader sees.

    `min_similarity`: similarity from which an edit counts as small (default 0.85: about one word in seven changed).
    `media_type`: the texts' media type; `text/plain` by default. TypeScript: `suggestEditKind` with
    `EditSimilarityOptions`."""
    kind = media_type if media_type is not None else "text/plain"
    return _judge(
        reader_text(original, kind), reader_text(revised, kind), min_similarity if min_similarity is not None else _DEFAULT_MIN
    ).kind


class _SimilarityClassifier:
    def __init__(self, minimum: float) -> None:
        self._minimum = minimum

    def classify(self, input: EditClassification) -> EditDecision | None:
        if (
            input.declared not in (EditKind.REWRITTEN, EditKind.CORRECTED)
            or input.original is None
            or not isinstance(input.content, str)
        ):
            return None
        judged = _judge(
            reader_text(input.original, input.media_type), reader_text(input.content, input.media_type), self._minimum
        )
        return EditDecision(kind=judged.kind, reason=judged.reason)


def similarity_classifier(*, min_similarity: float | None = None) -> EditClassifier:
    """An edit classifier from `suggest_edit_kind`: for a placement declared `rewritten` or `corrected` that names the text it
    replaces (`PlaceRequest.original`), `corrected` for a small change and `rewritten` otherwise, with the reason recorded on the
    device -- what was kept, and where, when only part of the text changed. HTML and Markdown are compared by the text a reader
    sees of both, in the placement's media type. Anything else keeps its kind. TypeScript: `similarityClassifier` with
    `EditSimilarityOptions` (its `mediaType` applies to `suggest_edit_kind` only)."""
    return _SimilarityClassifier(min_similarity if min_similarity is not None else _DEFAULT_MIN)
