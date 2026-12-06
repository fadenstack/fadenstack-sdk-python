"""Hand-built tool calls for tests: a `ToolCallContext` and its services, to run a tool outside an agent's session. TypeScript:
`@fadenstack/testing` `tools.ts`.

No signal: a call is stopped by cancelling its task, so `tool_context` has no `signal` (TypeScript: `ToolContextOptions.signal`).
"""

from __future__ import annotations

from typing import Any, TypeVar, cast

from fadenstack.agents.tools import ToolCallContext, ToolServiceKey, ToolServices

__all__ = ["ToolServiceEntry", "tool_context", "tool_services"]

T = TypeVar("T")

ToolServiceEntry = tuple[ToolServiceKey[Any], object]
"""A service for a hand-built call: its key and the service (`(PROVENANCE, PassThroughProvenance())`)."""


class _Services:
    __slots__ = ("_by_key",)

    def __init__(self, entries: tuple[ToolServiceEntry, ...]) -> None:
        self._by_key: dict[ToolServiceKey[Any], object] = dict(entries)  # keys compare by identity, as the SDK's do

    def get(self, key: ToolServiceKey[T]) -> T | None:
        return cast("T | None", self._by_key.get(key))


def tool_services(*entries: ToolServiceEntry) -> ToolServices:
    """The services of a hand-built call: these, by key (keys compare by identity, as the SDK's do), and nothing else."""
    return _Services(entries)


def tool_context(
    *,
    services: ToolServices | None = None,
    call_id: str = "call-1",
    session_id: str = "session-1",
    turn_id: str = "turn-1",
) -> ToolCallContext:
    """A `ToolCallContext` for running a tool's `invoke` (or a `define_tool` `run`) by hand in a test, outside an agent's
    session: `tool.invoke(args, tool_context())`. No services unless given (`tool_services(...)`)."""
    return ToolCallContext(
        call_id=call_id,
        session_id=session_id,
        turn_id=turn_id,
        services=services if services is not None else tool_services(),
    )
