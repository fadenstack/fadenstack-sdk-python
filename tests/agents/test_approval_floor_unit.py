"""The approval floor's list: the seven items nothing skips, the two not marked yet, and destructive calls apart. Added for the
port. The first case is TypeScript's `test/approvalFloor.test.ts`, group "the approval floor: the list", without its check of
the Approvals help page (that page is not part of this repository) and its `Object.isFrozen` checks (see the last case). The
cases that run a whole agent at each level (ask, auto, bypass) are in `test_approval_floor.py`.
"""

from __future__ import annotations

import pytest

from fadenstack.agents.approval_floor import ApprovalFloor


def test_holds_exactly_the_seven_items_in_the_order_of_the_rule_with_the_two_not_yet_marked_and_destructive_apart() -> None:
    assert ApprovalFloor.NEVER_SKIPPED == (
        "refused",
        "ask_first_rule",
        "author_always",
        "physical",
        "open_world_tainted",
        "mcp_server_question",
        "gateway_held",
    )
    assert ApprovalFloor.NEVER_SKIPPED == (
        ApprovalFloor.REFUSED,
        ApprovalFloor.ASK_FIRST_RULE,
        ApprovalFloor.AUTHOR_ALWAYS,
        ApprovalFloor.PHYSICAL,
        ApprovalFloor.OPEN_WORLD_TAINTED,
        ApprovalFloor.MCP_SERVER_QUESTION,
        ApprovalFloor.GATEWAY_HELD,
    )
    assert ApprovalFloor.NOT_MARKED_YET == (ApprovalFloor.PHYSICAL, ApprovalFloor.OPEN_WORLD_TAINTED)
    assert ApprovalFloor.DESTRUCTIVE_OR_UNCLASSIFIED == "destructive_or_unclassified"
    assert ApprovalFloor.DESTRUCTIVE_OR_UNCLASSIFIED not in ApprovalFloor.NEVER_SKIPPED


def test_the_ids_are_all_different_and_the_not_yet_marked_ones_are_in_the_list() -> None:
    ids = [*ApprovalFloor.NEVER_SKIPPED, ApprovalFloor.DESTRUCTIVE_OR_UNCLASSIFIED]
    assert len(set(ids)) == len(ids) == 8
    assert set(ApprovalFloor.NOT_MARKED_YET) <= set(ApprovalFloor.NEVER_SKIPPED)


def test_each_item_has_the_id_every_sdk_uses() -> None:
    assert ApprovalFloor.REFUSED == "refused"
    assert ApprovalFloor.ASK_FIRST_RULE == "ask_first_rule"
    assert ApprovalFloor.AUTHOR_ALWAYS == "author_always"
    assert ApprovalFloor.PHYSICAL == "physical"
    assert ApprovalFloor.OPEN_WORLD_TAINTED == "open_world_tainted"
    assert ApprovalFloor.MCP_SERVER_QUESTION == "mcp_server_question"
    assert ApprovalFloor.GATEWAY_HELD == "gateway_held"


def test_the_two_lists_are_tuples_so_nothing_can_be_added_to_them() -> None:
    # TypeScript freezes both lists (`Object.freeze`); a tuple has no way to change.
    assert isinstance(ApprovalFloor.NEVER_SKIPPED, tuple)
    assert isinstance(ApprovalFloor.NOT_MARKED_YET, tuple)
    with pytest.raises(AttributeError):
        ApprovalFloor.NEVER_SKIPPED.append("x")  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]
