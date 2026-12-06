"""`tools.py` and `read_back_guard.py`, called directly. TypeScript has no test file of its own for these: its cases reach them
through a whole agent, so these are Python-only checks of the same behaviour (`checkArguments`, `settleHostTools`,
`toolServiceKey`, `ReadBackGuardChatStreamer`)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence

import pytest

from fadenstack.agents.read_back_guard import ReadBackGuardChatStreamer, watch_read_back
from fadenstack.agents.tools import (
    NO_TOOL_SERVICES,
    ToolServiceKey,
    check_arguments,
    define_tool,
    refuse_reserved_tool_names,
    to_definition,
    tool_service_key,
)
from fadenstack.client import ChatMessage, ChatOptions, ChatUpdate, JsonSchema, ToolDefinition


def test_check_arguments_names_what_is_wrong() -> None:
    schema = JsonSchema(
        type="object",
        properties={
            "text": JsonSchema(type="string"),
            "count": JsonSchema(type="integer"),
            "mode": JsonSchema(type="string", enum=["a", "b"]),
        },
        required=["text"],
    )
    assert check_arguments(schema, {"text": "x", "count": 2, "mode": "a"}) is None
    assert check_arguments(schema, {}) == "Invalid arguments: 'text' is required."
    assert check_arguments(schema, {"text": 1, "count": 1.5, "mode": "c"}) == (
        "Invalid arguments: 'text' must be string; 'count' must be integer; 'mode' must be one of \"a\", \"b\"."
    )
    assert check_arguments(schema, {"text": "x", "count": True}) == "Invalid arguments: 'count' must be integer."


def test_check_arguments_reads_a_number_too_large_for_a_double_as_javascript_does() -> None:
    """Added for the port: JSON gives Python an integer of any size; JavaScript reads it as an infinity, which is neither a
    finite number nor an integer."""
    schema = JsonSchema(type="object", properties={"n": JsonSchema(type="number"), "i": JsonSchema(type="integer")})
    huge = 10**400

    assert check_arguments(schema, {"n": huge, "i": -huge}) == ("Invalid arguments: 'n' must be number; 'i' must be integer.")
    assert check_arguments(schema, {"n": 2**60, "i": 2**60}) is None
    assert check_arguments(schema, {"n": float("nan"), "i": float("inf")}) == (
        "Invalid arguments: 'n' must be number; 'i' must be integer."
    )


def test_a_service_key_needs_a_name_and_is_compared_by_identity() -> None:
    with pytest.raises(ValueError, match="needs a name"):
        tool_service_key(" ")
    a: ToolServiceKey[str] = tool_service_key("same")
    b: ToolServiceKey[str] = tool_service_key("same")
    assert a != b
    assert NO_TOOL_SERVICES.get(a) is None


def test_define_tool_checks_the_name_and_the_definition_leaves_out_an_empty_description() -> None:
    with pytest.raises(ValueError, match="letters, digits"):
        define_tool(name="bad name", run=lambda a, c: "")
    tool = define_tool(name="ok", description="", run=lambda a, c: "")
    assert to_definition(tool) == ToolDefinition(name="ok", parameters=tool.parameters, description=None)
    with pytest.raises(ValueError, match="'read_result' is a name the SDK keeps"):
        refuse_reserved_tool_names([define_tool(name="read_result", run=lambda a, c: "")])


class _Inner:
    def __init__(self) -> None:
        self.seen: list[Sequence[ChatMessage]] = []

    def stream(self, messages: Sequence[ChatMessage], options: ChatOptions | None = None) -> AsyncIterator[ChatUpdate]:
        self.seen.append(messages)
        raise NotImplementedError


def test_the_guard_tells_the_turn_whether_read_result_reached_the_transport() -> None:
    inner = _Inner()
    guard = ReadBackGuardChatStreamer(inner, None)
    probe = watch_read_back(True)
    assert probe.reached is None
    with pytest.raises(NotImplementedError):
        guard.stream([], ChatOptions(tools=[ToolDefinition(name="read_result")]))
    assert probe.reached is True
    probe = watch_read_back(True)
    with pytest.raises(NotImplementedError):
        guard.stream([], ChatOptions(tools=[ToolDefinition(name="other")]))
    assert probe.reached is False
