"""An honest end (sdk 0.3.1, doc 55 S-A and S-B): a turn the round limit stops asks the model once more, without tools, for a
short account; a call that fails again with the same arguments says so in its result. Port of the .NET `HonestEndTests`.
TypeScript: `test/honestEnd.test.ts` (the three turn cases of its "a call that fails again" group and the two of "at the round
limit"; the notes' texts are checked in `test_session.py`).
"""

from __future__ import annotations

import json

from fadenstack.agents.events import ToolCallCompleted, TurnCompleted
from fadenstack.agents.session import repeated_failure_note, round_limit_note
from fadenstack.testing import FakeReply

from .helpers import collect, setup
from .loop_support import read_page, script


def missing(after: str) -> FakeReply:
    return FakeReply(tool_calls=[{"name": "no_such_tool", "arguments": {"after": after}}])


# -- at the round limit ------------------------------------------------------------------------------------------------------


async def test_the_model_is_asked_once_more_without_tools_for_an_account() -> None:
    s = await setup(
        {"model": script(read_page(1), read_page(2), FakeReply(text="I read pages 1 and 2; page 3 is left."))},
        configure=lambda b: b.use_max_rounds(2),
    )
    session = await s.agent.start_session()

    result = await session.send("Read every page.")

    assert result.text == "I read pages 1 and 2; page 3 is left."
    assert [n.outcome for n in result.notices] == ["round_limit"]
    assert len(s.gateway.model_calls) == 3
    closing = s.gateway.model_calls[2]
    assert closing.tools == []  # no tools offered
    assert closing.tool_mode == "off"  # nor by the gateway
    assert closing.messages[-1] == {"role": "user", "content": round_limit_note(2)}
    assert "limit of 2 rounds" in round_limit_note(2)
    # The note is for that one request: the transcript keeps the account, not the note.
    kept = json.dumps([{"type": e.type, "data": e.data} for e in session.transcript])
    assert "[Note from the app" not in kept
    assert "page 3 is left" in kept


async def test_a_call_in_the_closing_answer_is_never_run() -> None:
    s = await setup(
        {"model": script(read_page(1), FakeReply(text="One more page.", tool_calls=read_page(2).tool_calls))},
        configure=lambda b: b.use_max_rounds(1),
    )

    events = await collect((await s.agent.start_session()).stream("Read every page."))

    assert len([e for e in events if isinstance(e, ToolCallCompleted)]) == 1
    done = events[-1]
    assert isinstance(done, TurnCompleted)
    assert done.result.text == "One more page."
    assert len(s.gateway.model_calls) == 2


# -- a call that fails again with the same arguments -------------------------------------------------------------------------


async def test_says_to_change_the_arguments_or_the_approach_from_the_second_failure_on() -> None:
    s = await setup(
        {
            "model": script(
                missing("Dear team"),
                missing("Dear team"),
                missing("Hello"),
                missing("Dear team"),
                FakeReply(text="I could not do it."),
            )
        }
    )
    session = await s.agent.start_session()

    events = await collect(session.stream("Insert a greeting."))

    results = [e for e in events if isinstance(e, ToolCallCompleted)]
    assert [r.outcome for r in results] == ["error", "error", "error", "error"]
    texts = [r.result or "" for r in results]
    assert "[Note from the app" not in texts[0]
    assert texts[1].endswith(repeated_failure_note(2))
    assert "[Note from the app" not in texts[2]  # other arguments: a call of its own
    assert texts[3].endswith(repeated_failure_note(3))
    # The model reads it in the tool result of the next request.
    assert "failed 2 times with the same arguments" in json.dumps(s.gateway.model_calls[2].messages)


async def test_counts_the_same_call_twice_in_one_round_once_the_model_had_not_seen_the_first_failure() -> None:
    twice = FakeReply(
        tool_calls=[
            {"name": "no_such_tool", "arguments": {"after": "Dear team"}},
            {"name": "no_such_tool", "arguments": {"after": "Dear team"}},
        ]
    )
    s = await setup({"model": script(twice, missing("Dear team"), FakeReply(text="No."))})

    events = await collect((await s.agent.start_session()).stream("Insert a greeting."))

    results = [(e.result or "") for e in events if isinstance(e, ToolCallCompleted)]
    assert "[Note from the app" not in results[1]
    assert results[2].endswith(repeated_failure_note(2))


async def test_is_counted_again_in_each_turn() -> None:
    s = await setup(
        {"model": script(missing("Dear team"), FakeReply(text="No."), missing("Dear team"), FakeReply(text="Still no."))}
    )
    session = await s.agent.start_session()

    await session.send("Insert a greeting.")
    await session.send("Try again.")

    assert "failed 2 times" not in json.dumps(s.gateway.model_calls[3].messages)
