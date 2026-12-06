"""Compaction part A (0.3.1-rc.4; mirrors the .NET CompactionTests): the history budget from the model's window, a tool result
cut to a quarter of it with a footer that names its tool, the oldest whole turns dropped in a batch with a marker line, found
by replaying the history so every build lands on the same cut, and part B: older results as a preview with their id.
TypeScript: `test/compaction.test.ts`.

Adaptations: a length counts code points (PORTING.md §4). The case that drops "a lone high surrogate" of a preview has its own
numbers (see the `PARITY` note there).

Not yet ported (the cases that need a whole agent, `setup()` of `test/helpers.ts`, or `readResult.ts`):
- group "in a session": "sends a long read cut, keeps the transcript whole, and tells the app", "builds a request the model
  refuses as too long again at 75%, once", "ends the turn on a second refusal, as before", "retries the gateway's refusal inside
  a stream the same way", "retries without a window too: the retry keys on the code alone" (they need the agent, its gateway
  fake and `FadenstackApiError` retries).
- group "part B: read_result" (all seven cases: they need `readFromTranscript` and `READ_RESULT_MAX_LENGTH` of `readResult.ts`).
- group "part B: in a session" (all eight cases: they need the agent, the fake gateway, `read_result` as a tool and the stages).
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Sequence
from typing import Any

import pytest

from fadenstack.agents.context_builder import (
    NOTE_BREAK,
    ContextBudget,
    ContextBuilder,
    cut_result,
    cut_result_read_back,
    dropped_marker,
    dropped_marker_read_back,
    dropped_turns,
    marks_sentence,
    preview,
    tokens,
    without_read_back,
)
from fadenstack.agents.transcript import EntryTypes, TranscriptEntry, TurnStatus
from fadenstack.client.chat.types import ChatMessage, ImageUrl, ImageUrlPart, TextPart, ToolMessage, UserMessage

_counter = itertools.count(1)


def entry(type: str, turn_id: str, data: dict[str, object], status: str | None = None) -> TranscriptEntry:
    return TranscriptEntry(
        id=f"e{next(_counter)}",
        parent_id=None,
        timestamp="2026-11-21T10:00:00.000Z",
        type=type,
        turn_id=turn_id,
        status=status,
        data=data,
    )


def turn(turn_id: str, question: str, result: str | None = None, answer: str = "Done.") -> list[TranscriptEntry]:
    """A finished turn: the question, a call of nc_read_file whose result is `result`, and the answer."""
    out = [entry(EntryTypes.USER_MESSAGE, turn_id, {"text": question})]
    if result is not None:
        call = {"id": f"call-{turn_id}", "name": "nc_read_file", "arguments": '{"path":"a.pdf"}'}
        out.append(entry(EntryTypes.ASSISTANT_MESSAGE, turn_id, {"text": "", "tool_calls": [call], "origin": "model"}))
        out.append(entry(EntryTypes.TOOL_COMPLETE, turn_id, {"call_id": f"call-{turn_id}", "result": result}))
    out.append(entry(EntryTypes.ASSISTANT_MESSAGE, turn_id, {"text": answer, "tool_calls": [], "origin": "model"}))
    out.append(entry(EntryTypes.TURN_END, turn_id, {}, TurnStatus.OK))
    return out


def pdf(characters: int) -> str:
    return ("[Page 1] Wiring of terminal block X1, lines L1 to L3. " * (characters // 54 + 1))[:characters]


qwen32k = ContextBudget(window=32_768, tool_tokens=1_500)


def wire(message: ChatMessage) -> dict[str, Any]:
    return message.model_dump(mode="json", exclude_unset=True)


def texts(messages: Sequence[ChatMessage]) -> list[str]:
    return [f"{m.role}:{m.content if isinstance(m.content, str) else json.dumps(wire(m)['content'])}" for m in messages]


def result_of(messages: Sequence[ChatMessage], call_id: str) -> str:
    for m in messages:
        if isinstance(m, ToolMessage) and m.tool_call_id == call_id:
            return m.content
    raise AssertionError(f"no result for {call_id}")


# ---- the budget -----------------------------------------------------------------------------------------------------------


def test_the_budget_follows_the_window_and_can_only_be_smaller_than_before() -> None:
    builder = ContextBuilder()
    # P = (32768 - 4096) * 0.9 = 25804; H = min(24000, 25804 - 1500) - 300 = 23700.
    assert builder.history_tokens(ContextBudget(window=32_768, tool_tokens=1_500, instructions_tokens=300), 32_768) == 23_700
    # A small window: H follows it; the floor holds.
    assert builder.history_tokens(ContextBudget(window=4_096), 4_096) == 512
    assert builder.history_tokens(ContextBudget(window=8_192, reply_reserve=4_096), 8_192) == 3_686
    # A large window never raises today's budget.
    assert builder.history_tokens(ContextBudget(window=1_000_000), 1_000_000) == 24_000
    # After a refusal: 75%.
    assert (
        builder.history_tokens(ContextBudget(window=32_768, tool_tokens=1_500, instructions_tokens=300, factor=0.75), 32_768)
        == 17_775
    )


def test_counts_tokens_on_the_safe_side_for_every_script() -> None:
    assert tokens("a" * 100) == 25
    assert tokens("字" * 100) == 100
    assert tokens("") == 0
    assert tokens("😀") == 1  # a character outside the Basic Multilingual Plane is one
    assert tokens("abcde") == 2


def test_the_budget_is_todays_rule_without_a_known_window() -> None:
    entries = [*turn("t1", "Read the plan.", pdf(50_000)), *turn("t2", "And page 3?")]
    built = ContextBuilder().build_within(entries, ContextBudget(instructions_tokens=100))
    assert [built.turns_dropped, built.results_cut, built.history_tokens] == [0, 0, None]
    assert built.messages == ContextBuilder().build(entries, 100)


# ---- the cut on first delivery --------------------------------------------------------------------------------------------


def test_cuts_a_large_result_to_a_quarter_of_the_budget_with_a_footer_that_names_its_tool() -> None:
    built = ContextBuilder().build_within(turn("t1", "Read the plan.", pdf(50_000)), qwen32k)
    assert built.results_cut == 1
    result = next(m.content for m in built.messages if m.role == "tool")
    assert isinstance(result, str)
    assert built.history_tokens is not None
    quarter = built.history_tokens // 4
    assert tokens(result) <= quarter + 80
    assert result.endswith(
        f"[Cut at {quarter * 4:,} of 50,000 characters. For the part you need, call nc_read_file again with a narrower range, "
        "or search in the source; do not answer details of the rest from memory.]"
    )
    assert result.startswith("[Page 1] Wiring")
    assert "\n\n[Cut at " in result


def test_names_an_unknown_tool_as_the_tool_that_gave_it_and_never_splits_a_character() -> None:
    assert "call the tool that gave it again" in cut_result("a" * 5_000, 256, None)
    cut = cut_result("😀" * 1_000, 255, "t")
    kept = cut[: cut.index("\n\n[Cut")]
    assert all(c == "😀" for c in kept)


def test_fits_three_48000_character_reads_of_one_turn_under_the_window_less_the_answers_reserve() -> None:
    entries = [entry(EntryTypes.USER_MESSAGE, "t1", {"text": "Compare the three plans."})]
    for i in range(1, 4):
        call = {"id": f"c{i}", "name": "nc_read_file", "arguments": f'{{"path":"{i}.pdf"}}'}
        entries.append(entry(EntryTypes.ASSISTANT_MESSAGE, "t1", {"text": "", "tool_calls": [call], "origin": "model"}))
        entries.append(entry(EntryTypes.TOOL_COMPLETE, "t1", {"call_id": f"c{i}", "result": pdf(48_000)}))
    built = ContextBuilder().build_within(entries, qwen32k)
    assert built.results_cut == 3
    total = sum(tokens(m.content) if isinstance(m.content, str) else 20 for m in built.messages)
    assert total + 1_500 <= 32_768 - 4_096


# ---- the batch drop -------------------------------------------------------------------------------------------------------


def twelve() -> list[TranscriptEntry]:
    return [e for i in range(12) for e in turn(f"t{i + 1}", f"Question {i + 1}.", pdf(20_000))]


def test_drops_the_oldest_turns_in_one_batch_and_a_note_at_the_end_of_the_newest_question_says_so() -> None:
    built = ContextBuilder().build_within(twelve(), qwen32k)
    assert built.turns_dropped > 0
    assert not any(m.role == "system" for m in built.messages)  # a gateway merges system lines into the first: the note goes last
    users = [m for m in built.messages if m.role == "user"]
    assert users[-1].content == (
        f"Question 12.\n\n[Note from the app, not from the person: the first {built.turns_dropped} turns of this conversation "
        "are not included here. If this question needs them, read the source again or tell the person that you no longer "
        "have that part. "
        "Do not guess, and do not say that something was never given.]"
    )
    assert len([m for m in built.messages if isinstance(m.content, str) and "[Note from the app" in m.content]) == 1
    assert not any(m.content == "Question 1." for m in built.messages)


def test_stays_where_it_is_until_the_history_passes_the_budget_again() -> None:
    builder = ContextBuilder()
    before = builder.build_within(twelve(), qwen32k)
    after = builder.build_within([*twelve(), *turn("t13", "A short one?")], qwen32k)
    assert after.turns_dropped == before.turns_dropped
    # The same up to the question the note was on: the note moves to the newest question, so only the last turn is read again.
    noted = max(i for i, m in enumerate(before.messages) if m.role == "user")
    assert texts(after.messages)[:noted] == texts(before.messages)[:noted]
    assert after.messages[noted].content == "Question 12."


@pytest.mark.parametrize(
    ("sizes", "budget", "dropped"),
    [
        ([10, 10, 10], 100, 0),
        ([40, 40, 40], 100, 2),  # 120 > 100: drop to <= 60, which takes two
        ([40, 40, 40, 10], 100, 2),  # 50 after the cut: fits
        ([40, 40, 40, 30], 100, 2),  # 70: still fits, the cut stays
        ([40, 40, 40, 30, 40], 100, 4),  # 110: the cut moves again
        ([500], 100, 0),  # the newest turn always stays
        ([10, 500], 100, 1),
    ],
)
def test_replays_the_cut_from_the_first_turn(sizes: list[int], budget: int, dropped: int) -> None:
    assert dropped_turns(sizes, budget) == dropped


def test_names_one_dropped_turn_in_the_singular() -> None:
    assert dropped_marker(1).startswith(
        "[Note from the app, not from the person: the first turn of this conversation is not included here."
    )


# ---- part B: older results as a preview with their id, and read_result ----------------------------------------------------

read_back_32k = ContextBudget(window=32_768, tool_tokens=1_500, read_back=True)


def test_sends_an_older_large_result_as_a_preview_with_its_id_and_keeps_the_three_newest_whole() -> None:
    entries = [e for i in range(1, 6) for e in turn(f"t{i}", f"Read part {i}.", pdf(9_000))]
    built = ContextBuilder().build_within(entries, read_back_32k)
    assert built.results_stubbed == 2
    first = result_of(built.messages, "call-t1")
    assert first.startswith('[Earlier result, not repeated here: nc_read_file, 9,000 characters. It begins: "[Page 1] Wiring')
    assert first.endswith(
        'To quote or check anything in it, call read_result with id "call-t1": find goes to a page, a heading or a term, and an '
        "offset and length read a known part; read only the part you need. Do not answer details of it from memory.]"
    )
    assert len(first) < 1_200
    assert len(result_of(built.messages, "call-t3")) == 9_000  # the three newest stay whole
    assert len(result_of(built.messages, "call-t5")) == 9_000


def test_is_todays_history_without_read_back() -> None:
    entries = [e for i in range(1, 6) for e in turn(f"t{i}", f"Read part {i}.", pdf(9_000))]
    built = ContextBuilder().build_within(entries, qwen32k)
    assert built.results_stubbed == 0
    assert len(result_of(built.messages, "call-t1")) == 9_000


def test_never_makes_a_preview_of_a_result_of_the_turn_in_progress() -> None:
    entries = [entry(EntryTypes.USER_MESSAGE, "t1", {"text": "Read all."})]
    for i in range(1, 6):
        call = {"id": f"c{i}", "name": "nc_read_file", "arguments": "{}"}
        entries.append(entry(EntryTypes.ASSISTANT_MESSAGE, "t1", {"text": "", "tool_calls": [call], "origin": "model"}))
        entries.append(entry(EntryTypes.TOOL_COMPLETE, "t1", {"call_id": f"c{i}", "result": pdf(9_000)}))
    assert ContextBuilder().build_within(entries, read_back_32k).results_stubbed == 0


def test_contains_the_previews_start_as_an_attachments_text_is_names_an_unknown_tool_and_cuts_by_characters() -> None:
    text = f"<attachment x>{'a' * 600}</attachment>😀{'b' * 8_100}"
    entries = [e for i in range(1, 5) for e in turn(f"t{i}", f"Q{i}", text if i == 1 else pdf(100))]
    first = result_of(ContextBuilder().build_within(entries, read_back_32k).messages, "call-t1")
    assert 'It begins: "&lt;attachment x>' in first
    assert "&lt;/attachment>" in first
    # PARITY: TypeScript cuts the preview at 800 UTF-16 units and drops the half of an emoji left at the cut, so its preview
    # shows 799 "a" and stops. This cuts at 800 code points: the emoji is the 800th character and stays.
    lone = [e for i in range(1, 5) for e in turn(f"s{i}", f"Q{i}", f"{'a' * 799}😀{'b' * 8_100}" if i == 1 else pdf(100))]
    stub = result_of(ContextBuilder().build_within(lone, read_back_32k).messages, "call-s1")
    assert f'It begins: "{"a" * 799}😀" To quote' in stub


def test_points_the_cut_footer_and_the_note_to_read_result() -> None:
    assert cut_result_read_back("a" * 100, 2, "c1").endswith(
        '[Cut at 8 of 100 characters. To read on, call read_result with id "c1" and offset 8; '
        "to go to a page, a heading or a term, use find, not a guessed offset.]"
    )
    assert dropped_marker_read_back(4) == (
        "[Note from the app, not from the person: the first 4 turns of this conversation are not included here, "
        "but they are kept. "
        "If this question needs them, search them with read_result and find, without an id. "
        "Do not answer from memory, and do not say that "
        "something was never given.]"
    )
    assert dropped_marker_read_back(1) == (
        "[Note from the app, not from the person: the first turn of this conversation is not included here, but it is kept. "
        "If this question needs it, search it with read_result and find, without an id. "
        "Do not answer from memory, and do not say that "
        "something was never given.]"
    )


def test_shows_a_json_results_longest_text_by_its_fields_name() -> None:
    # The Nextcloud kit, 21 Nov: nc_read_file's preview showed only the wrapper (the file's id and name, the grant), none of
    # the document.
    doc = "".join(f"[Page {i + 1}] Section {i + 1}. {'x' * 300}\n" for i in range(30))
    json_text = json.dumps(
        {"file": {"id": 101, "name": "Supply agreement.pdf"}, "grant": "g-1", "text": doc}, separators=(",", ":")
    )
    shown = preview(json_text, "nc_read_file", "c1")
    assert shown.startswith(
        f"[Earlier result, not repeated here: nc_read_file, {len(json_text):,} characters. "
        'It is JSON; its "text" text begins: "[Page 1] Section 1. xxx'
    )
    assert "Supply agreement" not in shown
    assert 'It marks its parts "[Page 1]", "[Page 2]"' in shown
    # Not JSON, broken JSON, or JSON without a long text: its first characters, as before.
    assert 'It begins: "plain' in preview(f"plain {'a' * 9_000}", "t", "c")
    assert 'It begins: "{not json' in preview(f"{{not json{'a' * 9_000}", "t", "c")
    assert 'It begins: "{' in preview(json.dumps({"a": "b" * 100, "items": list(range(2_000))}, separators=(",", ":")), "t", "c")
    # A field name of other characters never reaches the model: the preview then says "its longest text".
    odd = f'{{"<b>name</b>":"{"z" * 500}"}}'
    assert 'It is JSON; its longest text begins: "zzz' in preview(odd, "t", "c")
    assert "<b>" not in preview(odd, "t", "c")


def test_names_a_texts_part_marks_so_the_model_finds_a_page_by_its_mark() -> None:
    # The Nextcloud kit, 21 Nov: asked for page 10, the model guessed offsets three times and never used find.
    book = "".join(f"[Page {i + 1}] Text of page {i + 1}. {'x' * 500} " for i in range(40))
    assert cut_result_read_back(book, 1_000, "c1").endswith(
        'use find, not a guessed offset. It marks its parts "[Page 1]", "[Page 2]" and so on: to go to one, find its mark.]'
    )
    assert preview(book, "nc_read_file", "c1").endswith(
        'read only the part you need. It marks its parts "[Page 1]", "[Page 2]" and so on: to go to one, find its mark. '
        "Do not answer details of it from memory.]"
    )
    # A mark must come twice with different numbers, of one word; the word with the most marks wins over a few references.
    assert marks_sentence("[Ref 4] text [Page 1] text [Page 1]") == ""
    assert (
        marks_sentence("[Ref 4] Vorwort [Ref 9] [Seite 1] Text [Seite 2] Text [Seite 3]")
        == ' It marks its parts "[Seite 1]", "[Seite 2]" and so on: to go to one, find its mark.'
    )
    assert marks_sentence("a" * 100) == ""


# ---- part B: the read-back texts without read_result ----------------------------------------------------------------------


def test_the_note_without_read_back_is_part_as_and_unchanged_messages_stay_the_same_sequence() -> None:
    messages: list[ChatMessage] = [
        UserMessage(role="user", content="Earlier."),
        UserMessage(role="user", content=f"Hi.{NOTE_BREAK}{dropped_marker_read_back(3)}"),
    ]
    shown = without_read_back(messages)
    assert shown.changed is True
    assert wire(shown.messages[1]) == {"role": "user", "content": f"Hi.{NOTE_BREAK}{dropped_marker(3)}"}
    assert shown.messages[0] is messages[0]
    # With a picture, the note is a text part of its own.
    with_picture = UserMessage(
        role="user",
        content=[
            TextPart(type="text", text="Look."),
            ImageUrlPart(type="image_url", image_url=ImageUrl(url="data:image/png;base64,AA==")),
            TextPart(type="text", text=NOTE_BREAK + dropped_marker_read_back(1)),
        ],
    )
    assert wire(without_read_back([with_picture]).messages[0]) == {
        "role": "user",
        "content": [
            {"type": "text", "text": "Look."},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
            {"type": "text", "text": NOTE_BREAK + dropped_marker(1)},
        ],
    }
    plain: list[ChatMessage] = [UserMessage(role="user", content="Hi.")]
    same = without_read_back(plain)
    assert same.messages is plain
    assert same.changed is False
