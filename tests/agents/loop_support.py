"""What the session-loop test files share: scripted fake models and a reader that keeps the events a stream gave before it
raised. Not in TypeScript, whose tests write these as local functions of each file (`callsOnce`, `script`, `readPage`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fadenstack.testing import FakeModel, FakeModelRequest, FakeReply, last_tool_results

__all__ = ["always", "calls_once", "picks", "read_page", "script"]


def calls_once(tool: str, args: dict[str, Any]) -> FakeModel:
    """A model that calls `tool` with `args` once, then answers with what the tool said."""

    def model(request: FakeModelRequest) -> FakeReply:
        results = last_tool_results(request)
        if not results:
            return FakeReply(text="Let me check.", tool_calls=[{"name": tool, "arguments": args}])
        return FakeReply(text=f"The tool said: {' | '.join(results.values())}")

    return model


def always(reply: FakeReply) -> FakeModel:
    """A model that answers every call with `reply` (TypeScript: `() => ({ ... })`)."""

    def model(_request: FakeModelRequest) -> FakeReply:
        return reply

    return model


def script(*replies: FakeReply, then: FakeReply | None = None) -> FakeModel:
    """The n-th model call gets `replies[n]`; after the last, `then` ("Not reached." unless given)."""
    remaining = list(replies)
    after = then if then is not None else FakeReply(text="Not reached.")

    def model(_request: FakeModelRequest) -> FakeReply:
        return remaining.pop(0) if remaining else after

    return model


def read_page(page: int) -> FakeReply:
    return FakeReply(tool_calls=[{"name": "read_page", "arguments": {"page": page}}])


def picks(data: Mapping[str, object], *keys: str) -> dict[str, object]:
    """The members of `data` named by `keys`: what a TypeScript `toMatchObject` compares."""
    return {k: data[k] for k in keys}
