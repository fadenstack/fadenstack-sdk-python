"""Tool classes and tool modes: the same names and the same table as the gateway's, so a session and the gateway decide
alike. TypeScript: `@fadenstack/client` `tools/toolModes.ts`."""

from __future__ import annotations

from enum import StrEnum
from typing import Final

__all__ = [
    "OPEN_WORLD_ENFORCED",
    "TOOL_MODES",
    "TOOL_MODE_HEADER",
    "ToolClass",
    "ToolMode",
    "ToolModeDecision",
    "conversation_only",
    "decide_tool",
    "effective_tool_class",
    "narrowest_mode",
    "parse_tool_class",
    "parse_tool_mode",
]


class ToolClass(StrEnum):
    """What a tool does. `unknown`: nobody vouched for it -- it always asks, and read-only hides it. TypeScript: the
    string union `ToolClass` (same values)."""

    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"
    UNKNOWN = "unknown"


class ToolMode(StrEnum):
    """What the user lets tools do in a session. Every session starts in `ask`. `bypass` is the server's Bypass: `auto`,
    plus what the conversation's Bypass grant covers (destructive and unclassified calls). It holds only while the server
    holds that grant; nobody picks it from a menu (`TOOL_MODES` does not list it). TypeScript: the string union
    `ToolMode` (same values)."""

    OFF = "off"
    READ_ONLY = "read_only"
    ASK = "ask"
    AUTO = "auto"
    BYPASS = "bypass"


class ToolModeDecision(StrEnum):
    """What a mode does with a tool: runs it, asks first, or hides it (not offered; refused if called anyway).
    TypeScript: the string union `ToolModeDecision` (same values)."""

    RUN = "run"
    ASK = "ask"
    HIDDEN = "hidden"


TOOL_MODES: Final[tuple[ToolMode, ...]] = (ToolMode.OFF, ToolMode.READ_ONLY, ToolMode.ASK, ToolMode.AUTO)
"""The modes a person picks from a menu, from narrowest to widest. Bypass is switched on with its own confirmation."""

_MODE_ORDER: Final[tuple[ToolMode, ...]] = (*TOOL_MODES, ToolMode.BYPASS)
"""All modes from narrowest to widest."""

TOOL_MODE_HEADER: Final = "X-Faden-Tool-Mode"
"""The header a request carries its session's mode in."""

OPEN_WORLD_ENFORCED: Final = True
"""`open_world` (reaches outside the organisation) is acted on: below `auto` a call to an open-world tool asks
(`decide_tool`), like the gateway's `OPEN_WORLD_ENFORCED` from 0.7.1."""


def decide_tool(
    mode: ToolMode,
    tool_class: ToolClass,
    approval: str | None = None,
    open_world: bool | None = None,
) -> ToolModeDecision:
    """
    ```
        mode        read  write   destructive  unknown
        off         -     -       -            -
        read_only   run   -       -            -
        ask         run   ask     ask          ask
        auto        run   run     ask          ask
        bypass      run   run     ask*         ask*      * run under the conversation's Bypass grant (the caller checks it)
    ```

    An open-world tool (`open_world`: the stricter of the tool's own mark and the gateway's) asks below `auto` where the
    table says run: what it is given leaves the organisation, and injected text can put private data into it (sdk/51 F08
    §4; OWASP Top 10 for LLM Applications 2025, LLM02, LLM06). `auto` and `bypass` run it. The contract's `approval`
    goes on top, as before: `never` still runs a read or write tool. TypeScript: `decideTool`.
    """
    # Contract hints never unhide a tool or relax a destructive/unknown class.
    if mode != ToolMode.OFF and (mode != ToolMode.READ_ONLY or tool_class == ToolClass.READ):
        if approval in ("always", "ask"):
            return ToolModeDecision.ASK
        if approval == "never" and tool_class in (ToolClass.READ, ToolClass.WRITE):
            return ToolModeDecision.RUN
    decision = _by_table(mode, tool_class)
    return ToolModeDecision.ASK if decision == ToolModeDecision.RUN and conversation_only(mode, open_world) else decision


def conversation_only(mode: ToolMode, open_world: bool | None) -> bool:
    """Whether an approval of an open-world call may stand only for the conversation: below `auto` it asks because what it
    is given leaves the organisation, so neither "always" nor a time grant answers it (sdk/51 F08 §4). TypeScript:
    `conversationOnly`."""
    return open_world is True and _MODE_ORDER.index(mode) < _MODE_ORDER.index(ToolMode.AUTO)


def _by_table(mode: ToolMode, tool_class: ToolClass) -> ToolModeDecision:
    if mode == ToolMode.OFF:
        return ToolModeDecision.HIDDEN
    if mode == ToolMode.READ_ONLY:
        return ToolModeDecision.RUN if tool_class == ToolClass.READ else ToolModeDecision.HIDDEN
    if mode == ToolMode.ASK:
        return ToolModeDecision.RUN if tool_class == ToolClass.READ else ToolModeDecision.ASK
    if mode in (ToolMode.AUTO, ToolMode.BYPASS):
        return ToolModeDecision.RUN if tool_class in (ToolClass.READ, ToolClass.WRITE) else ToolModeDecision.ASK
    return ToolModeDecision.HIDDEN


def narrowest_mode(mode: ToolMode, ceiling: ToolMode | None) -> ToolMode:
    """The narrower of a mode and a ceiling (a ceiling never widens). TypeScript: `narrowestMode`."""
    if not ceiling:
        return mode
    return ceiling if _MODE_ORDER.index(ceiling) < _MODE_ORDER.index(mode) else mode


def parse_tool_mode(value: str | None) -> ToolMode | None:
    """The mode a text names (trimmed, any case), or None. TypeScript: `parseToolMode` (`undefined`)."""
    v = value.strip().lower() if value is not None else None
    return ToolMode(v) if v is not None and v in _MODE_ORDER else None


def parse_tool_class(value: str | None) -> ToolClass:
    """A contract's `risk`, or a class name; anything else is `unknown`. TypeScript: `parseToolClass`."""
    v = value.strip().lower() if value is not None else None
    if v == ToolClass.READ:
        return ToolClass.READ
    if v == ToolClass.WRITE:
        return ToolClass.WRITE
    if v == ToolClass.DESTRUCTIVE:
        return ToolClass.DESTRUCTIVE
    return ToolClass.UNKNOWN


_RANK: Final[dict[ToolClass, int]] = {
    ToolClass.READ: 0,
    ToolClass.WRITE: 1,
    ToolClass.DESTRUCTIVE: 2,
    ToolClass.UNKNOWN: 2,
}


def effective_tool_class(declared: ToolClass, contract: ToolClass | None) -> ToolClass:
    """The class a tool runs under: the stricter of the integrator's and the agent contract's `risk`. The client may be
    stricter than the server, never looser. TypeScript: `effectiveToolClass`."""
    if not contract or contract == ToolClass.UNKNOWN:
        return declared
    if declared == ToolClass.UNKNOWN:
        return contract
    return declared if _RANK[declared] >= _RANK[contract] else contract
