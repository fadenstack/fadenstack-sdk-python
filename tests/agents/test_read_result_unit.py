"""Compaction part B, `read_result`: the model reads back an earlier tool result, or part of it, and searches the whole
conversation; it reaches only what the history itself may carry. TypeScript: `test/compaction.test.ts`, group "part B:
read_result" (the six cases that call `readFromTranscript` directly).

Adaptations: lengths and places count code points (PORTING.md section 4).

Not yet ported (the cases of the same file that need a whole agent, `setup()` of `test/helpers.ts`; they are listed in the
docstring of `test_compaction.py`):
- group "part B: in a session" (all seven cases: they need the agent, the fake gateway, `read_result` as a tool and the stages,
  among them the guard cases "when an app's stage drops read_result ..." and "when a stage takes read_result out later ...").
"""

from __future__ import annotations

import itertools

from fadenstack.agents.read_result import READ_RESULT_MAX_LENGTH, read_from_transcript
from fadenstack.agents.transcript import EntryTypes, TranscriptEntry, TurnStatus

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


BOOK = "".join(f"[Page {i + 1}] Text of page {i + 1}. {'x' * 500} " for i in range(40))
ENTRIES = [*turn("t1", "Read the plan.", BOOK), *turn("t2", "And the price list?", "Price list: X1 costs 40 EUR.")]


def run(args: dict[str, object], source: list[TranscriptEntry] | None = None) -> str:
    return read_from_transcript(ENTRIES if source is None else source, args)


def test_reads_a_part_with_an_offset_and_a_length_and_says_where_to_read_on() -> None:
    part = run({"id": "call-t1", "offset": 100, "length": 50})
    length = f"{len(BOOK):,}"
    assert part.startswith(f'[read_result call-t1: characters 100 to 150 of {length}, within "[Page 1]"]\n')
    assert "\n[More from offset 150.]" in part
    # An offset read says which pages its slice spans, so a guessed offset shows where it landed.
    assert run({"id": "call-t1", "offset": 2_000, "length": 2_000}).startswith(
        f'[read_result call-t1: characters 2,000 to 4,000 of {length}, from "[Page 4]" to "[Page 8]"]'
    )
    assert run({"id": "call-t2"}) == "[read_result call-t2: characters 0 to 28 of 28]\nPrice list: X1 costs 40 EUR."


def test_finds_passages_in_one_result() -> None:
    # A part's mark gets that part whole: from its mark to the next.
    page3 = run({"id": "call-t1", "find": "[page 3]"})
    assert page3.startswith('[read_result call-t1: the part "[page 3]", characters ')
    assert "[Page 3] Text of page 3." in page3
    assert "[Page 4]" not in page3
    assert "[More from offset" not in page3
    assert 'passage(s) for "Text of page 3"' in run({"id": "call-t1", "find": "Text of page 3"})  # words: passages, as before
    # The mark without its brackets, in any case, gets the part too (the Nextcloud kit: the model searched "page 10").
    for asked in ["page 10", "Page 10", "[ page 10 ]", "PAGE 10"]:
        page10 = run({"id": "call-t1", "find": asked})
        assert "[Page 10] Text of page 10." in page10
        assert "[Page 11]" not in page10
    assert "is not in its" in run({"id": "call-t1", "find": "page 99"})  # no such mark: a plain find
    assert "is not in its" in run({"id": "call-t1", "find": "section 3"})  # another word: a plain find
    assert run({"id": "call-t1", "find": "zebra"}) == f'[read_result call-t1: "zebra" is not in its {len(BOOK):,} characters.]'


def test_finds_across_the_whole_conversation_with_the_turn_and_the_results_id() -> None:
    assert 'turn 2, the result with id "call-t2"' in run({"find": "40 EUR"})
    assert run({"find": "40 EUR"}).startswith(
        '[read_result: 1 passage(s) for "40 EUR" in this conversation]\n\n'
        '[turn 2, the result with id "call-t2", characters 0 to 28]'
    )
    assert run({"find": "Question"}) == '[read_result: "Question" is nowhere in this conversation.]'
    assert "turn 2, the person" in run({"find": "price list"})
    assert "turn 1, the answer" in run({"find": "Done."})


def test_answers_an_unknown_id_a_call_with_nothing_to_go_on_and_echoes_only_a_clean_id() -> None:
    assert run({"id": "call-other"}) == 'No earlier result of this conversation has the id "call-other".'
    assert run({}) == "Give the id of an earlier tool call with an offset and a length, or find with a few words."
    messy = 'x"\ny' + "z" * 200
    assert run({"id": messy}) == f'No earlier result of this conversation has the id "xy{"z" * 98}".'


def test_returns_at_most_its_share_in_one_call() -> None:
    assert len(run({"id": "call-t1", "offset": 0, "length": 1_000_000})) <= READ_RESULT_MAX_LENGTH + 200


def test_never_reaches_what_the_history_never_carried() -> None:
    """A host command's result, a refused turn's result, an older turn without an end."""
    hidden = [
        entry(EntryTypes.USER_COMMAND, "cmd", {"name": "nc_read_file"}),
        entry(EntryTypes.TOOL_COMPLETE, "cmd", {"call_id": "c-cmd", "result": "a private file the model never saw"}),
        entry(EntryTypes.TURN_END, "cmd", {}, TurnStatus.OK),
        entry(EntryTypes.USER_MESSAGE, "t2", {"text": "Read it."}),
        entry(EntryTypes.TOOL_COMPLETE, "t2", {"call_id": "c-refused", "result": "refused content"}),
        entry(EntryTypes.TURN_END, "t2", {}, TurnStatus.RESPONSE_BLOCKED),
        entry(EntryTypes.USER_MESSAGE, "t3", {"text": "Cut off."}),
        entry(EntryTypes.TOOL_COMPLETE, "t3", {"call_id": "c-cut", "result": "cut off content"}),
        entry(EntryTypes.USER_MESSAGE, "t4", {"text": "Now."}),
    ]
    assert run({"id": "c-cmd"}, hidden).startswith("No earlier result")
    assert run({"id": "c-refused"}, hidden).startswith("No earlier result")
    assert run({"id": "c-cut"}, hidden).startswith("No earlier result")
    assert "is nowhere in this conversation" in run({"find": "private file"}, hidden)
    assert "is nowhere in this conversation" in run({"find": "refused content"}, hidden)
    assert "turn " in run({"find": "Read it."}, hidden)  # of a response-blocked turn only the question is carried
