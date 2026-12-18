"""The SDK's `read_result` tool: the model reads back an earlier tool result of this conversation, or a part of it. TypeScript:
`@fadenstack/agents` `readResult.ts`. .NET: `ReadResult` (`ReadResult.Tool`).

Lengths and places count code points here (TypeScript counts UTF-16 units; PORTING.md section 4): the limits keep their numbers,
a passage or a read never splits a character, and the characters "to" and "of" in an answer are code points. `safe` cuts an echoed
id or words at 100 code points.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from fadenstack.agents.context_builder import fenced_slice, inclusion, is_blank, part_marks
from fadenstack.agents.tools import AgentTool, ToolCallContext, define_tool
from fadenstack.agents.transcript import EntryTypes, TranscriptEntry
from fadenstack.client import JsonSchema, ToolClass

__all__ = [
    "READ_RESULT_DEFAULT_LENGTH",
    "READ_RESULT_MAX_LENGTH",
    "READ_RESULT_MAX_PASSAGES",
    "READ_RESULT_NAME",
    "READ_RESULT_PASSAGE_LENGTH",
    "read_from_transcript",
    "read_result_tool",
    "run_read_result",
]

READ_RESULT_NAME: Final = "read_result"
"""The name of the SDK's tool that reads an earlier result back (a reserved name: an app's tool cannot take it)."""

READ_RESULT_MAX_LENGTH: Final = 16_000
"""What one call returns at most, in characters: about a quarter of a 24,000-token history."""
READ_RESULT_DEFAULT_LENGTH: Final = 6_000
READ_RESULT_MAX_PASSAGES: Final = 3
"""The most passages one `find` returns, and about how long each is (`READ_RESULT_PASSAGE_LENGTH`)."""
READ_RESULT_PASSAGE_LENGTH: Final = 1_000

_DESCRIPTION: Final = (
    "Reads again an earlier tool result of this conversation, or part of it: the ones the history shows only as a preview "
    "or cut. "
    "Give the earlier call's id with find: a few words get up to three passages around them, and a part's mark such as "
    '"[Page 10]" '
    "gets that part whole. Or give the id with an offset and a length in characters, to read on from where a cut or an "
    "earlier read ended; an offset is not a page number. Without an id, find searches the whole conversation, the turns "
    "left out of the history included. Read only the part you need."
)


def read_result_tool() -> AgentTool:
    """The SDK's `read_result` tool (SDK 0.3.1-rc.4, compaction part B): the model reads back an earlier tool result of this
    conversation, or a part of it, that the history now carries only as a preview or cut, and with `find` and no id it searches
    the whole conversation, the turns left out of the history included. It reads only the transcript of the session the call
    belongs to (`ToolCallContext.session`, which the session sets itself for each call; the model never names a session), and
    only what the history itself may carry (`inclusion`): never another conversation, a host command's result or a refused turn
    (OWASP ASVS 5.0 V8, authorization at the object level). A read on the device, with no approval. For an agent whose model's
    window is known. .NET: `ReadResult.Tool`. TypeScript: `readResultTool`."""
    return define_tool(
        name=READ_RESULT_NAME,
        description=_DESCRIPTION,
        tool_class=ToolClass.READ,
        open_world=False,
        parameters=JsonSchema(
            type="object",
            properties={
                "id": JsonSchema(type="string"),
                "offset": JsonSchema(type="integer"),
                "length": JsonSchema(type="integer"),
                "find": JsonSchema(type="string"),
            },
        ),
        run=lambda args, context: run_read_result(context, args),
    )


def run_read_result(context: ToolCallContext | None, args: Mapping[str, object]) -> str:
    """The answer to one call, from the session the call belongs to. .NET: `ReadResult.Run(invocation, ...)`. TypeScript:
    `runReadResult`."""
    session = context.session if context is not None else None
    # The session is the call's own; one whose id is not the call's is not trusted.
    if session is None or context is None or session.id != context.session_id:
        return "read_result reads only a conversation's own results, and this call has none."
    return read_from_transcript(session.transcript, args)


def read_from_transcript(transcript: Sequence[TranscriptEntry], args: Mapping[str, object]) -> str:
    """The answer for a transcript: `id` with `offset` and `length`, or with `find`; or `find` alone across the conversation.
    .NET: `ReadResult.Run(transcript, ...)`. TypeScript: `readFromTranscript`."""
    included = inclusion(transcript)
    entries = [e for e in transcript if included(e)]
    raw_id = args.get("id")
    raw_find = args.get("find")
    call_id = raw_id if isinstance(raw_id, str) else None
    words = _trim(raw_find) if isinstance(raw_find, str) and not is_blank(raw_find) else None
    if call_id is None or is_blank(call_id):
        if words is None:
            return "Give the id of an earlier tool call with an offset and a length, or find with a few words."
        return _search_conversation(entries, words)
    call = _trim(call_id)
    result: TranscriptEntry | None = None
    for e in reversed(entries):
        if e.type == EntryTypes.TOOL_COMPLETE and e.data.get("call_id") == call:
            result = e
            break
    text = result.data.get("result") if result is not None else None
    if not isinstance(text, str):
        return f'No earlier result of this conversation has the id "{_safe(call)}".'
    total = _n(len(text))
    marked = _part(text, words) if words is not None else None
    # Every slice of a result comes back inside the fences it stands in (`fenced_slice`): a part of a fenced result is
    # data, as the whole was.
    if marked is not None:
        slice_text, slice_start, slice_end = fenced_slice(text, marked.start, marked.end)
        return (
            f'[read_result {_safe(call)}: the part "{_safe(words or "")}", characters {_n(slice_start)} to {_n(slice_end)} '
            f"of {total}]\n"
            + slice_text
            + ("" if marked.whole and slice_end == marked.end else f"\n[More from offset {slice_end}.]")
        )
    if words is not None:
        found = _passages(text, words)
        if not found:
            return f'[read_result {_safe(call)}: "{_safe(words)}" is not in its {total} characters.]'
        return (
            f'[read_result {_safe(call)}: {len(found)} passage(s) for "{_safe(words)}" in {total} characters]\n\n'
            + "\n\n".join(f"[characters {_n(p.start)} to {_n(p.end)}]\n{p.text}" for p in found)
        )
    offset = _whole(args.get("offset"))
    length = _whole(args.get("length"))
    start = max(0, min(offset if offset is not None else 0, len(text)))
    take = max(1, min(length if length is not None else READ_RESULT_DEFAULT_LENGTH, READ_RESULT_MAX_LENGTH))
    slice_text, start, end = fenced_slice(text, start, min(len(text), start + take))
    head = f"[read_result {_safe(call)}: characters {_n(start)} to {_n(end)} of {total}{_spans(text, start, end)}]\n"
    return head + slice_text + (f"\n[More from offset {end}.]" if end < len(text) else "")


@dataclass(frozen=True, slots=True)
class _Part:
    start: int
    end: int
    whole: bool


def _part(text: str, words: str) -> _Part | None:
    """The part a mark such as "[Page 10]" starts, when `words` is one of the text's own part marks (`part_marks`): from the mark
    to the next one, at most `READ_RESULT_MAX_LENGTH` characters. Whole when the next mark, or the text's end, ends it. .NET:
    `ReadResult.Part`."""
    marks = part_marks(text)
    if marks is None:
        return None
    # "[Page 10]", but also "page 10" or "Page 10" without the brackets (the Nextcloud kit: the model searched "page 10").
    asked = _MARK_ASKED.fullmatch(words)
    word = asked.group("word") if asked is not None else ""
    wanted = _fold(f"[{word} {asked.group('n')}]" if asked is not None and _all_letters(word) else words)
    at = next((i for i, (_, mark) in enumerate(marks.all) if _fold(mark) == wanted), -1)
    if at < 0:
        return None
    start = marks.all[at][0]
    following = marks.all[at + 1][0] if at + 1 < len(marks.all) else len(text)
    end = min(following, start + READ_RESULT_MAX_LENGTH)
    return _Part(start, end, end == following)


# JavaScript's `\s`, which the pattern below used there (the class holds no other space).
_SPACE: Final = r"\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"

# A part's mark as a model may ask for it: a word and a number, with or without the brackets. .NET: `ReadResult.MarkAsked`.
# `[^\W\d_]` takes a letter or another number sign (as in `part_marks`); the word is then tested for letters only.
_MARK_ASKED: Final = re.compile(rf"\[?[{_SPACE}]*(?P<word>[^\W\d_]{{1,16}})[{_SPACE}]+(?P<n>[0-9]{{1,5}})[{_SPACE}]*\]?")


def _all_letters(word: str) -> bool:
    return all(unicodedata.category(c)[0] == "L" for c in word)


def _spans(text: str, start: int, end: int) -> str:
    """Which of the text's part marks a slice spans, such as `, from "[Page 6]" to "[Page 8]"`; empty when it has none. .NET:
    `ReadResult.Spans`."""
    marks = part_marks(text) if end > start else None
    if marks is None:
        return ""
    from_mark = next((m for at, m in reversed(marks.all) if at <= start), None)
    if from_mark is None:
        from_mark = next((m for at, m in marks.all if at < end), None)
    to_mark = next((m for at, m in reversed(marks.all) if at < end), None)
    if from_mark is None or to_mark is None:
        return ""
    return f', within "{from_mark}"' if from_mark == to_mark else f', from "{from_mark}" to "{to_mark}"'


def _search_conversation(entries: Sequence[TranscriptEntry], words: str) -> str:
    """Up to three passages of the whole conversation around `words`: the questions, the answers and the tool results."""
    found: list[str] = []
    turn = 0
    current: str | None = None
    first = True
    for entry in entries:
        if first or entry.turn_id != current:
            first = False
            current = entry.turn_id
            turn += 1
        if entry.type == EntryTypes.USER_MESSAGE:
            label = f"turn {turn}, the person"
            text = entry.data.get("text")
        elif entry.type == EntryTypes.ASSISTANT_MESSAGE:
            label = f"turn {turn}, the answer"
            text = entry.data.get("text")
        elif entry.type == EntryTypes.TOOL_COMPLETE:
            call_id = entry.data.get("call_id")
            label = f'turn {turn}, the result with id "{_safe(call_id if isinstance(call_id, str) else "")}"'
            text = entry.data.get("result")
        else:
            continue
        if not isinstance(text, str) or len(text) == 0:
            continue
        for passage in _passages(text, words, entry.type == EntryTypes.TOOL_COMPLETE):
            found.append(f"[{label}, characters {_n(passage.start)} to {_n(passage.end)}]\n{passage.text}")
            if len(found) == READ_RESULT_MAX_PASSAGES:
                break
        if len(found) == READ_RESULT_MAX_PASSAGES:
            break
    if not found:
        return f'[read_result: "{_safe(words)}" is nowhere in this conversation.]'
    return f'[read_result: {len(found)} passage(s) for "{_safe(words)}" in this conversation]\n\n' + "\n\n".join(found)


@dataclass(frozen=True, slots=True)
class _Passage:
    start: int
    end: int
    text: str


def _passages(text: str, words: str, fenced: bool = True) -> list[_Passage]:
    """Up to three passages around `words`; a tool result's (`fenced`) inside the fences they stand in (`fenced_slice`)."""
    found: list[_Passage] = []
    haystack = _fold(text)
    needle = _fold(words)
    at = 0
    while len(found) < READ_RESULT_MAX_PASSAGES and at < len(text):
        hit = haystack.find(needle, at)
        if hit < 0:
            break
        start = max(0, hit - READ_RESULT_PASSAGE_LENGTH // 2)
        end = min(len(text), start + READ_RESULT_PASSAGE_LENGTH)
        if fenced:
            sliced, from_, to = fenced_slice(text, start, end)
            found.append(_Passage(from_, to, sliced))
            at = max(end, to)
        else:
            found.append(_Passage(start, end, text[start:end]))
            at = end
    return found


def _fold(text: str) -> str:
    """Each code point in upper case when that is one code point (as .NET's `OrdinalIgnoreCase` compares), so positions stay
    those of the text."""
    out: list[str] = []
    for c in text:
        u = c.upper()
        out.append(u if len(u) == 1 else c)
    return "".join(out)


def _whole(value: object) -> int | None:
    """A whole number from the model's argument, or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return math.trunc(value)
    return None


def _trim(text: str) -> str:
    """White space off both ends, as .NET's `Trim()` counts it."""
    start = 0
    end = len(text)
    while start < end and is_blank(text[start]):
        start += 1
    while end > start and is_blank(text[end - 1]):
        end -= 1
    return text[start:end]


def _n(value: int) -> str:
    return f"{value:,}"


def _safe(text: str) -> str:
    """A model's id or words as they go back into the answer: at most 100 characters, no quotes, no control characters."""
    out: list[str] = []
    for c in text:
        if len(out) >= 100:
            break
        code = ord(c)
        if code <= 0x1F or 0x7F <= code <= 0x9F or code == 0x22:
            continue
        out.append(c)
    return "".join(out)
