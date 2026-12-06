"""Tool classes and modes. TypeScript: `tools/toolModes.ts`, which has no test file of its own (`bypassWire.test.ts` reaches part
of it); these cases are written for the port."""

import pytest

from fadenstack.client.tools.tool_modes import (
    ToolClass,
    ToolMode,
    ToolModeDecision,
    conversation_only,
    decide_tool,
    effective_tool_class,
    parse_tool_class,
    parse_tool_mode,
)

R, W, D, U = ToolClass.READ, ToolClass.WRITE, ToolClass.DESTRUCTIVE, ToolClass.UNKNOWN


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (ToolMode.OFF, ["hidden"] * 4),
        (ToolMode.READ_ONLY, ["run", "hidden", "hidden", "hidden"]),
        (ToolMode.ASK, ["run", "ask", "ask", "ask"]),
        (ToolMode.AUTO, ["run", "run", "ask", "ask"]),
    ],
)
def test_the_table(mode: ToolMode, expected: list[str]) -> None:
    assert [decide_tool(mode, c) for c in (R, W, D, U)] == expected


def test_a_contracts_approval_goes_on_top_but_never_unhides() -> None:
    assert decide_tool(ToolMode.AUTO, R, "always") == ToolModeDecision.ASK
    assert decide_tool(ToolMode.ASK, W, "never") == ToolModeDecision.RUN
    assert decide_tool(ToolMode.ASK, D, "never") == ToolModeDecision.ASK
    assert decide_tool(ToolMode.READ_ONLY, W, "never") == ToolModeDecision.HIDDEN
    assert decide_tool(ToolMode.OFF, R, "never") == ToolModeDecision.HIDDEN


def test_an_open_world_tool_asks_below_auto_where_the_table_says_run() -> None:
    assert decide_tool(ToolMode.ASK, R, None, True) == ToolModeDecision.ASK
    assert decide_tool(ToolMode.READ_ONLY, R, None, True) == ToolModeDecision.ASK
    assert decide_tool(ToolMode.ASK, R, "never", True) == ToolModeDecision.RUN  # as before: the approval goes on top
    assert decide_tool(ToolMode.AUTO, W, None, True) == ToolModeDecision.RUN
    assert conversation_only(ToolMode.ASK, True)
    assert not conversation_only(ToolMode.AUTO, True)
    assert not conversation_only(ToolMode.ASK, None)


def test_names_are_trimmed_and_any_case_and_anything_else_is_unknown() -> None:
    assert parse_tool_mode(" Read_Only ") == ToolMode.READ_ONLY
    assert parse_tool_mode(None) is None
    assert parse_tool_class(" WRITE") == W
    assert parse_tool_class("later") == U
    assert parse_tool_class(None) == U


def test_a_tool_runs_under_the_stricter_class() -> None:
    assert effective_tool_class(R, W) == W
    assert effective_tool_class(D, R) == D
    assert effective_tool_class(U, R) == R
    assert effective_tool_class(W, U) == W
    assert effective_tool_class(W, None) == W
    assert effective_tool_class(D, U) == D
