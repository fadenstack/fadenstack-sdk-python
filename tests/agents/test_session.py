"""The functions `session.py` exports that run without an agent. TypeScript: `heldCallArguments.test.ts` (the arguments a call the
gateway holds shows: the direct cases, and the card's cases as direct calls of `gateway_arguments`, which is what the card's
arguments come from) and `honestEnd.test.ts` (the notes), `session.ts`'s `resultText`.

Not yet ported (they need a whole agent: `setup()` in `helpers.ts`, ported with the agent in a later round): `session.test.ts`,
`approvalSession.test.ts`, `approval070.test.ts`, `approvalAnswerRetry.test.ts`, `bypass.test.ts`, `compaction.test.ts`,
`honestEnd.test.ts` (its three turn cases), `heldCallArguments.test.ts` (its `asked()` cases through the approval card, the card's
`argumentsShortened` and `arguments` as the handler sees them), `hookAsk.test.ts`, `hooks.test.ts`, `grants.test.ts`,
`grantsServer.test.ts`, `grantLifecycle.test.ts`, `stopEverything.test.ts`, `imagesDisabled.test.ts`, `openWorld.test.ts`,
`seams.test.ts`, `standalone.test.ts`, `pictures.test.ts`, `auditWiring.test.ts`, `f08.test.ts` and `refusalHygiene.test.ts`.
"""

from __future__ import annotations

import pytest

from fadenstack.agents.session import (
    BYPASS_ENDED_NOTE,
    NUDGE_NOTE,
    gateway_arguments,
    repeated_failure_note,
    result_text,
    round_limit_note,
)


def test_cuts_text_longer_than_the_gateways_cap_here_too() -> None:
    shown = gateway_arguments({"arguments": "x" * 9000})

    assert shown.shortened is True
    assert len(str(shown.arguments["arguments"])) == 8000


def test_fills_the_arguments_from_a_complete_json_object() -> None:
    shown = gateway_arguments({"arguments": '{"title":"x","page":2,"labels":["a","b"]}'})

    assert shown.shortened is False
    assert dict(shown.arguments) == {"title": "x", "page": 2, "labels": ("a", "b")}
    with pytest.raises(TypeError):
        shown.arguments["title"] = "y"  # type: ignore[index]


def test_shows_a_cut_text_as_one_value_and_says_it_is_shortened() -> None:
    shown = gateway_arguments({"arguments": '{"title":"x', "argumentsTruncated": True, "argumentsSha256": "a" * 64})

    assert shown.shortened is True
    assert dict(shown.arguments) == {"arguments": '{"title":"x'}


def test_shows_a_cut_text_that_would_parse_as_text_too() -> None:
    shown = gateway_arguments({"arguments": '{"title":"x"}', "argumentsTruncated": True})

    assert shown.shortened is True
    assert dict(shown.arguments) == {"arguments": '{"title":"x"}'}


@pytest.mark.parametrize("text", ["not json at all", "[1,2]", '"text"', "42"])
def test_shows_text_that_is_not_a_json_object_as_one_value(text: str) -> None:
    shown = gateway_arguments({"arguments": text})

    assert shown.shortened is True
    assert dict(shown.arguments) == {"arguments": text}


@pytest.mark.parametrize("event", [{}, {"arguments": ""}, None, "text"])
def test_an_older_gateway_sends_none_and_the_card_stays_as_it_was(event: object) -> None:
    shown = gateway_arguments(event)

    assert shown.shortened is False
    assert dict(shown.arguments) == {}


def test_the_round_limit_note_names_the_limit() -> None:
    assert "limit of 2 rounds" in round_limit_note(2)
    assert round_limit_note(2).startswith("[Note from the app, not from the person: this turn has reached its limit of 2 rounds")
    assert round_limit_note(2).endswith("where a tool result above shows it.]")


def test_the_repeated_failure_note_counts_the_failures() -> None:
    assert repeated_failure_note(2) == (
        "[Note from the app: this call has now failed 2 times with the same arguments. Change the arguments or the approach; "
        "do not send it again unchanged.]"
    )
    assert "failed 3 times" in repeated_failure_note(3)


def test_the_notes_to_the_model_are_the_typescript_texts() -> None:
    assert NUDGE_NOTE == "[Note from the app, not from the person: write your answer to the person now, from the results above.]"
    assert BYPASS_ENDED_NOTE.startswith("Bypass has ended in this conversation: tools ask for the person's approval again")
    assert BYPASS_ENDED_NOTE.endswith("only the person can, in the app.")


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (None, ""),
        ("as it is", "as it is"),
        ({"a": 1, "b": [True, None]}, '{"a":1,"b":[true,null]}'),
        (1.0, "1"),
        (2.5, "2.5"),
        (["x", {"y": "z"}], '["x",{"y":"z"}]'),
    ],
)
def test_result_text_is_a_string_as_it_is_and_anything_else_as_json(value: object, text: str) -> None:
    assert result_text(value) == text


def test_result_text_of_a_value_that_is_no_json_is_its_text() -> None:
    assert result_text({1, 2}) == str({1, 2})
