"""What `stop_all()` reports: the counts, their sum, and whether anything ran. TypeScript: none of the TypeScript tests call
these on their own (the agent's stop tests reach them through `agent.stopAll()`), so every case here is added for the port.
"""

from __future__ import annotations

import dataclasses

import pytest

from fadenstack.agents.stop_all import StopAllResult, StopPlan, add_stop_results, empty_stop_result, nothing_ran


def test_the_empty_result_is_all_zeros() -> None:
    assert empty_stop_result() == StopAllResult(0, 0, 0, 0)
    assert empty_stop_result() == StopAllResult()


def test_each_call_gives_an_equal_but_separate_result() -> None:
    assert empty_stop_result() is not empty_stop_result()


def test_the_fields_are_the_four_counts() -> None:
    result = StopAllResult(turns_stopped=1, grants_ended=2, chat_approvals_ended=3, grants_not_told=4)
    assert (result.turns_stopped, result.grants_ended, result.chat_approvals_ended, result.grants_not_told) == (1, 2, 3, 4)


def test_a_result_cannot_be_changed() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        empty_stop_result().turns_stopped = 1  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]


def test_adding_sums_every_count() -> None:
    a = StopAllResult(1, 2, 3, 4)
    b = StopAllResult(10, 20, 30, 40)
    assert add_stop_results(a, b) == StopAllResult(11, 22, 33, 44)


def test_adding_the_empty_result_changes_nothing_and_adding_is_commutative() -> None:
    a = StopAllResult(1, 2, 3, 4)
    b = StopAllResult(5, 0, 7, 1)
    assert add_stop_results(a, empty_stop_result()) == a
    assert add_stop_results(empty_stop_result(), a) == a
    assert add_stop_results(a, b) == add_stop_results(b, a)


def test_adding_leaves_its_arguments_alone() -> None:
    a = StopAllResult(1, 1, 1, 1)
    add_stop_results(a, a)
    assert a == StopAllResult(1, 1, 1, 1)


def test_nothing_ran_when_no_turn_stopped_and_no_grant_ended() -> None:
    assert nothing_ran(empty_stop_result()) is True


def test_a_stopped_turn_or_an_ended_grant_means_something_ran() -> None:
    assert nothing_ran(StopAllResult(turns_stopped=1)) is False
    assert nothing_ran(StopAllResult(grants_ended=1)) is False


def test_the_other_counts_alone_do_not_mean_anything_ran() -> None:
    # They are parts of `grants_ended`, so a result that has them has `grants_ended` too; alone they say nothing.
    assert nothing_ran(StopAllResult(chat_approvals_ended=2, grants_not_told=3)) is True


def test_a_stop_plan_holds_what_is_left_for_the_server() -> None:
    plan = StopPlan(turns=2, chat_approvals=1, grants=[])
    assert (plan.turns, plan.chat_approvals, plan.grants) == (2, 1, [])
