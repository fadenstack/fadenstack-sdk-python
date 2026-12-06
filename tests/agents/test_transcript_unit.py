"""The transcript's entry types, status words, ids and the session's list entry. Added for the port: TypeScript has no test of
its own for `transcript.ts` (the entries are used by every session test); the expected values are the TypeScript source's.
"""

from __future__ import annotations

import re

import pytest

from fadenstack.agents.transcript import EntryTypes, SessionInfo, TranscriptEntry, TurnStatus, new_id, session_info, title_of


def entry(type: str, data: dict[str, object], timestamp: str = "2026-12-01T10:00:00.000Z") -> TranscriptEntry:
    return TranscriptEntry(id=new_id(), parent_id=None, timestamp=timestamp, type=type, turn_id="t1", status=None, data=data)


def test_the_entry_types_have_the_words_every_sdk_uses() -> None:
    assert EntryTypes.SESSION_START == "session.start"
    assert EntryTypes.USER_MESSAGE == "user.message"
    assert EntryTypes.USER_COMMAND == "user.command"
    assert EntryTypes.TURN_START == "assistant.turn_start"
    assert EntryTypes.ASSISTANT_MESSAGE == "assistant.message"
    assert EntryTypes.TOOL_START == "tool.execution_start"
    assert EntryTypes.TOOL_COMPLETE == "tool.execution_complete"
    assert EntryTypes.APPROVAL_DECISION == "approval.decision"
    assert EntryTypes.GOVERNANCE_NOTICE == "governance.notice"
    assert EntryTypes.COMPACTION == "compaction"
    assert EntryTypes.TURN_END == "assistant.turn_end"


def test_the_turn_statuses_have_the_words_every_sdk_uses() -> None:
    assert TurnStatus.OK == "ok"
    assert TurnStatus.PROMPT_BLOCKED == "prompt_blocked"
    assert TurnStatus.RESPONSE_BLOCKED == "response_blocked"
    assert TurnStatus.ERROR == "error"
    assert TurnStatus.CANCELLED == "cancelled"


def test_a_new_id_is_32_lower_case_hex_characters_and_never_repeats() -> None:
    ids = {new_id() for _ in range(200)}
    assert len(ids) == 200
    assert all(re.fullmatch(r"[0-9a-f]{32}", i) for i in ids)


def test_an_entry_is_a_frozen_value() -> None:
    a = entry(EntryTypes.USER_MESSAGE, {"text": "hi"})
    with pytest.raises(AttributeError):
        a.id = "x"  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]


def test_the_session_title_is_the_first_user_message_and_the_times_are_the_first_and_last_entry() -> None:
    entries = [
        entry(EntryTypes.SESSION_START, {}, "2026-12-01T10:00:00.000Z"),
        entry(EntryTypes.USER_MESSAGE, {"text": "What is on page 3?"}, "2026-12-01T10:00:05.000Z"),
        entry(EntryTypes.USER_MESSAGE, {"text": "And page 4?"}, "2026-12-01T10:05:00.000Z"),
    ]
    assert session_info("docs", "s-1", entries) == SessionInfo(
        id="s-1",
        agent="docs",
        started="2026-12-01T10:00:00.000Z",
        last_activity="2026-12-01T10:05:00.000Z",
        title="What is on page 3?",
    )


def test_the_title_falls_back_to_a_commands_name_and_then_to_none() -> None:
    command = entry(EntryTypes.USER_COMMAND, {"name": "nc_read_file"})
    assert session_info("a", "s", [command]).title == "nc_read_file"
    # A user message whose text is no string does not count; the command's name does.
    assert session_info("a", "s", [entry(EntryTypes.USER_MESSAGE, {"text": 7}), command]).title == "nc_read_file"
    assert session_info("a", "s", [entry(EntryTypes.SESSION_START, {})]).title is None
    assert session_info("a", "s", [entry(EntryTypes.USER_COMMAND, {"name": 3})]).title is None
    assert session_info("a", "s", [entry(EntryTypes.USER_MESSAGE, {"text": "  "})]).title is None


def test_a_session_without_entries_is_a_value_error() -> None:
    with pytest.raises(ValueError, match="at least one entry"):
        session_info("a", "s", [])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (None, None),
        ("", None),
        ("   ", None),
        ("\n\t ", None),
        ("Hello", "Hello"),
        ("  Hello   world \n again ", "Hello world again"),
        (chr(0xA0) + "Hello" + chr(0xFEFF), "Hello"),  # the white space JavaScript trims
        ("a" * 59, "a" * 59),
        ("a" * 60, "a" * 60),
        ("a" * 61, "a" * 57 + "..."),
        ("a" * 200, "a" * 57 + "..."),
        ("a" * 56 + " " + "b" * 20, "a" * 56 + "..."),  # the cut ends with a space, which goes
        ("😀" * 60, "😀" * 60),  # sixty characters: counted as code points, not as UTF-16 units
        ("😀" * 61, "😀" * 57 + "..."),
    ],
)
def test_title_of(text: str | None, expected: str | None) -> None:
    assert title_of(text) == expected
