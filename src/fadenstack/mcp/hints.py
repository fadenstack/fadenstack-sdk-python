"""What a server says about one of its tools, and the rule for the class a tool gets. TypeScript: `@fadenstack/mcp` `hints.ts`.
.NET: `McpToolHints`.
"""

from __future__ import annotations

from dataclasses import dataclass

from fadenstack.client import ToolClass
from fadenstack.mcp.servers import RaisedClass

__all__ = ["McpToolHints", "tool_class_for"]


@dataclass(frozen=True, slots=True, kw_only=True)
class McpToolHints:
    """What a server says about one of its tools (annotations). A server's word about itself: shown to the person, and used for
    the tool's class only as the hint rule allows (`tool_class_for`). .NET: `McpToolHints`."""

    title: str | None = None
    read_only_hint: bool | None = None
    """TypeScript: `readOnlyHint`."""
    destructive_hint: bool | None = None
    """TypeScript: `destructiveHint`."""
    idempotent_hint: bool | None = None
    """TypeScript: `idempotentHint`."""
    open_world_hint: bool | None = None
    """TypeScript: `openWorldHint`."""


def tool_class_for(hints: McpToolHints | None, *, trusted: bool, raised: RaisedClass | None = None) -> ToolClass:
    """The hint rule (the MCP spec says a client must treat annotations as untrusted unless the server is trusted):

    - a tool arrives unclassified (`unknown`), so it asks;
    - `destructive_hint: True` from any server makes it `destructive`, which always asks: a hint may only make a tool stricter,
      and destructive stays a floor that nothing below it (a raise, a trusted read hint) can lower;
    - a `read_only_hint` counts only from a server `trusted` by the person (standalone) or the administrator (governed): it
      makes the tool `read`; from another server it is ignored;
    - only the person or the administrator raises a tool to `read` or `write` (`raised`).

    TypeScript: `toolClassFor`."""
    if hints is not None and hints.destructive_hint is True:
        return ToolClass.DESTRUCTIVE
    if raised == RaisedClass.READ:
        return ToolClass.READ
    if raised == RaisedClass.WRITE:
        return ToolClass.WRITE
    if trusted and hints is not None and hints.read_only_hint is True:
        return ToolClass.READ
    return ToolClass.UNKNOWN
