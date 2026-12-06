"""Added for the port: the approvals module's request, decision, reason cleaning, scopes and handlers, directly.

TypeScript tests these through a whole agent (`test/approvals.test.ts`, which needs `setup()` from `test/helpers.ts`, not
ported yet); the expected values are those assertions' (500 characters, line breaks kept, nothing left is undefined) and the
limit at, below and above its edge.
"""

import dataclasses
from datetime import timedelta

import pytest

from fadenstack.agents.approvals import (
    DENY_ALL_APPROVALS,
    MAX_REASON_CHARS,
    ApprovalDecision,
    ApprovalRequest,
    ApprovalScope,
    PermissionMode,
    approvals_from,
    clean_reason,
    js_trim,
)
from fadenstack.client import ToolClass


def request(**more: object) -> ApprovalRequest:
    base: dict[str, object] = {"call_id": "c", "tool_name": "t", "tool_class": ToolClass.WRITE, "source": "host", "reason": "r"}
    return ApprovalRequest(**{**base, **more})  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]


def test_a_request_has_what_is_required_and_nothing_else_set() -> None:
    r = request()
    assert (r.call_id, r.tool_name, r.tool_class, r.source, r.reason) == ("c", "t", ToolClass.WRITE, "host", "r")
    assert dict(r.arguments) == {}
    for name in (
        "session_id",
        "turn_id",
        "server",
        "read_only_hint",
        "destructive_hint",
        "arguments_shortened",
        "arguments_sha256",
        "can_allow_for_session",
        "can_allow_always",
        "grant_durations",
        "required_by_rule",
        "open_world",
        "target",
        "leads_outside",
    ):
        assert getattr(r, name) is None, name


def test_a_request_is_frozen_keyword_only_and_keeps_every_field() -> None:
    r = request(
        session_id="s",
        turn_id="u",
        server="srv",
        read_only_hint=True,
        destructive_hint=False,
        arguments={"a": 1},
        arguments_shortened=True,
        arguments_sha256="ab",
        can_allow_for_session=False,
        can_allow_always=False,
        grant_durations=(timedelta(minutes=5),),
        required_by_rule=True,
        open_world=True,
        target='button "Send"',
        leads_outside="/elsewhere",
    )
    assert (r.session_id, r.turn_id, r.server, r.target, r.leads_outside) == ("s", "u", "srv", 'button "Send"', "/elsewhere")
    assert r.grant_durations == (timedelta(minutes=5),)
    assert dict(r.arguments) == {"a": 1}
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.reason = "other"  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(TypeError):
        ApprovalRequest("c", "t", ToolClass.READ, "host", "r")  # type: ignore[misc]  # pyright: ignore[reportCallIssue]


def test_the_default_arguments_are_shared_and_cannot_be_changed() -> None:
    a, b = request(), request()
    assert a.arguments is b.arguments
    with pytest.raises(TypeError):
        a.arguments["x"] = 1  # type: ignore[index]  # pyright: ignore[reportIndexIssue]


def test_the_decisions_the_object_makes() -> None:
    assert ApprovalDecision.approve() == ApprovalDecision(approved=True)
    assert ApprovalDecision.approve_for_session() == ApprovalDecision(approved=True, for_session=True)
    assert ApprovalDecision.approve_always() == ApprovalDecision(approved=True, always=True)
    assert ApprovalDecision.approve_for(timedelta(hours=1)) == ApprovalDecision(approved=True, for_time=timedelta(hours=1))
    assert ApprovalDecision.deny() == ApprovalDecision(approved=False)
    assert ApprovalDecision.deny("no").reason == "no"
    assert ApprovalDecision.deny("no").approved is False
    assert ApprovalDecision.deny().reason is None
    assert ApprovalDecision.approve().for_session is None


def test_a_decision_is_frozen() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        ApprovalDecision.approve().approved = False  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]


def test_the_limit_of_a_reason_is_500() -> None:
    assert MAX_REASON_CHARS == 500


@pytest.mark.parametrize(("length", "kept"), [(0, None), (1, 1), (499, 499), (500, 500), (501, 500), (5000, 500)])
def test_a_reason_is_cut_to_the_limit_and_nothing_left_is_none(length: int, kept: int | None) -> None:
    cleaned = clean_reason("x" * length)
    assert cleaned is None if kept is None else cleaned == "x" * kept


def test_a_missing_or_blank_reason_leaves_nothing() -> None:
    assert clean_reason(None) is None
    assert clean_reason("") is None
    assert clean_reason("  \t\r\n \u00a0\u3000") is None
    assert clean_reason("\u0000\u200b\u202e\u2066") is None


def test_a_reason_keeps_its_line_breaks_and_loses_control_and_invisible_characters() -> None:
    assert clean_reason(
        "  line one\nline two\u0000\u0007\u200b\u2060\ufeff\u200e\u200f\u202a\u202e\u2066\u2069\x7f\x85\x9f  "
    ) == ("line one\nline two")
    assert clean_reason("a\r\nb\tc\x0b") == "a\nbc"  # only the line feed is kept: the carriage return and the tab go


def test_a_cut_never_splits_a_character_outside_the_basic_multilingual_plane() -> None:
    emoji = "\U0001f600"
    assert clean_reason("x" * 499 + emoji) == "x" * 499 + emoji
    assert clean_reason("x" * 500 + emoji) == "x" * 500
    assert len(clean_reason(emoji * 600) or "") == 500


def test_the_trim_is_javascript_s() -> None:
    assert js_trim("\ufeff\u00a0 a \u2028\u3000") == "a"
    assert js_trim("\x1c\x85a") == "\x1c\x85a"  # Python's strip would remove these, JavaScript's trim does not


def test_the_scopes_and_modes_have_the_wire_values() -> None:
    assert [s.value for s in ApprovalScope] == ["once", "chat", "always", "bypass", "grant"]
    assert [m.value for m in PermissionMode] == ["ask", "bypass"]


async def test_nobody_to_ask_declines_with_the_default_reason() -> None:
    decision = await DENY_ALL_APPROVALS.request(request())
    assert decision == ApprovalDecision(approved=False, reason="Nobody is here to approve it.")


async def test_a_handler_from_a_function_asks_that_function() -> None:
    seen: list[ApprovalRequest] = []

    async def ask(r: ApprovalRequest) -> ApprovalDecision:
        seen.append(r)
        return ApprovalDecision.approve_always()

    handler = approvals_from(ask)
    r = request()
    assert await handler.request(r) == ApprovalDecision(approved=True, always=True)
    assert seen == [r]
