"""The card of a call the gateway holds shows the call's arguments (core 0.7.1 rc22): the members of the JSON object when the
text is complete, else the text as one read-only value that the card says is shortened. An older gateway sends none: the card
stays as it was. Port of the .NET HeldCallArgumentsTests.
TypeScript: `test/heldCallArguments.test.ts` (the cases that go through the approval
card; the direct calls of `gateway_arguments` are in `test_session.py`).

Adaptation: a frozen `arguments` is an immutable mapping here (`MappingProxyType`), not `Object.isFrozen`.
"""

from __future__ import annotations

from typing import Any

import pytest

from fadenstack.agents.approvals import ApprovalRequest
from fadenstack.client import ToolMode
from fadenstack.testing import FakeModelRequest, FakeReply, last_tool_results

from .helpers import setup


async def asked(event: dict[str, Any]) -> ApprovalRequest:
    def model(request: FakeModelRequest) -> FakeReply:
        if last_tool_results(request):
            return FakeReply(text="Done.")
        return FakeReply(
            text="Commenting.",
            gateway_tool={
                "name": "mcp.github.comment",
                "arguments": {"title": "x"},
                "approval": {"rule": True, "tool_class": "write", "arguments_event": event},  # type: ignore[typeddict-item]
            },
        )

    s = await setup({"model": model})
    await (await s.agent.start_session(ToolMode.ASK)).send("Comment.")
    return next(r for r in s.asked if r.source == "gateway")


async def test_fills_the_arguments_from_a_complete_json_object_like_the_apps_own_calls() -> None:
    request = await asked({"arguments": '{"title":"x","page":2,"labels":["a","b"]}'})

    assert request.arguments_shortened is None
    assert dict(request.arguments) == {"title": "x", "page": 2, "labels": ("a", "b")}
    with pytest.raises(TypeError):
        request.arguments["title"] = "y"  # type: ignore[index]


async def test_shows_a_cut_text_as_one_read_only_value_and_says_it_is_shortened() -> None:
    request = await asked({"arguments": '{"title":"x', "arguments_truncated": True, "arguments_sha256": "a" * 64})

    assert request.arguments_shortened is True
    assert dict(request.arguments) == {"arguments": '{"title":"x'}


async def test_shows_a_cut_text_that_would_parse_as_text_too() -> None:
    request = await asked({"arguments": '{"title":"x"}', "arguments_truncated": True})

    assert request.arguments_shortened is True
    assert dict(request.arguments) == {"arguments": '{"title":"x"}'}


@pytest.mark.parametrize("text", ["not json at all", "[1,2]", '"text"', "42"])
async def test_shows_text_that_is_not_a_json_object_as_one_value(text: str) -> None:
    request = await asked({"arguments": text})

    assert request.arguments_shortened is True
    assert dict(request.arguments) == {"arguments": text}


@pytest.mark.parametrize("event", [{}, {"arguments": ""}])
async def test_an_older_gateway_sends_none_and_the_card_stays_as_it_was(event: dict[str, Any]) -> None:
    request = await asked(event)

    assert request.arguments_shortened is None
    assert dict(request.arguments) == {}
