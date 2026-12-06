"""The gateway's notice and which outcomes refuse a turn. TypeScript: `governance.ts` (`readNotice`, `isRefusal`)."""

from datetime import timedelta

from fadenstack.client import ChatOutcome, GovernanceNotice, is_refusal, read_notice


def test_a_notice_reads_the_wire_fields_and_ignores_what_is_not_a_string() -> None:
    notice = read_notice(
        {
            "outcome": "prompt_blocked",
            "stage": "input",
            "category": "pii",
            "message": "No IBANs.",
            "decision_id": "d-1",
            "request_id": 7,
        },
        timedelta(seconds=5),
    )
    assert notice == GovernanceNotice(
        outcome="prompt_blocked",
        message="No IBANs.",
        stage="input",
        category="pii",
        decision_id="d-1",
        request_id=None,
        retry_after=timedelta(seconds=5),
    )


def test_a_notice_from_something_that_is_not_an_object_is_empty() -> None:
    assert read_notice("blocked") == GovernanceNotice(outcome="", message="")


def test_only_the_prompt_and_the_answer_refuse_a_turn() -> None:
    assert is_refusal("prompt_blocked")
    assert is_refusal(ChatOutcome.RESPONSE_BLOCKED)
    assert not is_refusal("tool_denied")
    assert not is_refusal("something_new")
    assert not is_refusal(None)
