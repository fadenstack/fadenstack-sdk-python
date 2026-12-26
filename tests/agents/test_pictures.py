"""Pictures in the history: they go as image parts before the text, with the newest messages only. TypeScript:
`test/pictures.test.ts`.
"""

from __future__ import annotations

import itertools
from typing import Any, cast

from fadenstack.agents.context_builder import MAX_HISTORY_PICTURES, ContextBuilder
from fadenstack.agents.transcript import EntryTypes, TranscriptEntry, TurnStatus
from fadenstack.client.chat.types import ChatMessage, ImageUrlPart

_ids = itertools.count(1)
NOT_SENT = "[A picture the user attached earlier; it is not sent again.]"


def picture(n: int) -> str:
    return f"data:image/jpeg;base64,PIC{n}"


def entry(type: str, turn_id: str, data: dict[str, object], status: str | None = None) -> TranscriptEntry:
    return TranscriptEntry(
        id=f"e{next(_ids)}",
        parent_id=None,
        timestamp="1970-01-01T00:00:00.000Z",
        type=type,
        turn_id=turn_id,
        status=status,
        data=data,
    )


def wire(message: ChatMessage) -> dict[str, Any]:
    return message.model_dump(mode="json", exclude_unset=True)


def turn(turn_id: str, text: str, pictures: list[int] | None = None) -> list[TranscriptEntry]:
    """A finished turn: the user's message (with these pictures) and an answer."""
    attachments = [
        {"title": f"Picture {n}", "content": picture(n), "kind": "picture", "media_type": "image/jpeg"} for n in pictures or []
    ]
    return [
        entry(EntryTypes.USER_MESSAGE, turn_id, {"text": text, "attachments": attachments} if attachments else {"text": text}),
        entry(EntryTypes.ASSISTANT_MESSAGE, turn_id, {"text": f"About {text}", "tool_calls": [], "origin": "model"}),
        entry(EntryTypes.TURN_END, turn_id, {}, TurnStatus.OK),
    ]


def test_go_as_image_parts_before_the_text_the_other_attachments_in_the_text() -> None:
    entries = [
        entry(
            EntryTypes.USER_MESSAGE,
            "t1",
            {
                "text": "Which is cheaper?",
                "attachments": [
                    {"title": "Offer A", "content": picture(1), "kind": "screenshot", "media_type": "image/jpeg"},
                    {"title": "Selection", "content": "Offer B: 40 EUR", "kind": "selection", "media_type": "text/markdown"},
                ],
            },
        )
    ]
    [user] = ContextBuilder().build(entries)
    assert wire(user) == {
        "role": "user",
        "content": [
            {"type": "image_url", "image_url": {"url": picture(1)}},
            {
                "type": "text",
                "text": '<attachment title="Selection" kind="selection">\nOffer B: 40 EUR\n</attachment>\n\nWhich is cheaper?',
            },
        ],
    }


def test_go_with_the_newest_messages_only_older_ones_are_named_in_their_place() -> None:
    entries = [*turn("t1", "first", [1, 2]), *turn("t2", "second", [3, 4, 5]), *turn("t3", "third", [6])]
    messages = ContextBuilder().build(entries)
    sent = [
        part.image_url.url
        for m in messages
        if m.role == "user" and not isinstance(m.content, str)
        for part in m.content
        if isinstance(part, ImageUrlPart)
    ]
    assert sent == [picture(3), picture(4), picture(5), picture(6)]
    assert len(sent) <= MAX_HISTORY_PICTURES
    assert wire(messages[0]) == {
        "role": "user",
        "content": (
            '<attachment title="Picture 1" kind="picture">\n' + NOT_SENT + "\n</attachment>\n\n"
            '<attachment title="Picture 2" kind="picture">\n' + NOT_SENT + "\n</attachment>\n\nfirst"
        ),
    }


def test_keep_the_newest_messages_pictures_even_when_it_has_more_than_the_history_may_carry() -> None:
    pictures = list(range(1, MAX_HISTORY_PICTURES + 3))
    messages = ContextBuilder().build([*turn("t1", "old", [99]), *turn("t2", "many", pictures)])
    parts = cast("list[Any]", messages[-2].content)
    assert len([p for p in parts if p.type == "image_url"]) == len(pictures)
    assert isinstance(messages[0].content, str)


def test_merge_with_a_message_before_them_that_has_none_a_turn_whose_answer_was_refused() -> None:
    entries = [
        entry(EntryTypes.USER_MESSAGE, "t1", {"text": "first"}),
        entry(EntryTypes.TURN_END, "t1", {}, TurnStatus.RESPONSE_BLOCKED),
        entry(
            EntryTypes.USER_MESSAGE,
            "t2",
            {"text": "look", "attachments": [{"title": "P", "content": picture(1), "media_type": "image/png"}]},
        ),
    ]
    [user] = ContextBuilder().build(entries)
    assert wire(user) == {
        "role": "user",
        "content": [
            {"type": "text", "text": "first"},
            {"type": "image_url", "image_url": {"url": picture(1)}},
            {"type": "text", "text": "look"},
        ],
    }


def test_go_with_a_turn_the_app_closed_on_as_with_a_stopped_one_and_stay_with_the_one_running() -> None:
    cut = [
        entry(
            EntryTypes.USER_MESSAGE,
            "t1",
            {"text": "compare", "attachments": [{"title": "P", "content": picture(1), "media_type": "image/png"}]},
        ),
        entry(
            EntryTypes.ASSISTANT_MESSAGE,
            "t1",
            {"text": "", "tool_calls": [{"id": "c1", "name": "read_context", "arguments": "{}"}], "origin": "model"},
        ),
    ]
    running = ContextBuilder().build(cut)
    assert [m.role for m in running] == ["user", "assistant"]
    later = ContextBuilder().build([*cut, entry(EntryTypes.USER_MESSAGE, "t2", {"text": "again"})])
    # The turn the app closed on is kept as a stopped one: the question (its picture still among the newest) with its note,
    # merged with the next question, and no tool call.
    assert [m.role for m in later] == ["user"]
    assert isinstance(later[0].content, list)
    assert later[0].content[-1].text.endswith("again")  # type: ignore[union-attr]
    assert "not kept" in later[0].content[-1].text  # type: ignore[union-attr]


def test_stay_with_the_question_of_a_turn_that_failed_with_its_note() -> None:
    entries = [
        entry(
            EntryTypes.USER_MESSAGE,
            "t1",
            {"text": "broken", "attachments": [{"title": "P", "content": picture(1), "media_type": "image/png"}]},
        ),
        entry(EntryTypes.TURN_END, "t1", {}, TurnStatus.ERROR),
        *turn("t2", "next"),
    ]
    history = ContextBuilder().build(entries)
    assert history[0].role == "user"
    assert isinstance(history[0].content, list)
    assert "failed before it finished" in history[0].content[-1].text  # type: ignore[union-attr]
