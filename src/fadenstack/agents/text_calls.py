"""A tool call a model wrote as text instead of making it (0.3.1-rc.4; the desktop lanes demo, 21 Nov: gpt-oss in Ollama
wrote find_files' arguments as its answer): how to tell, and the note the round is asked again with. TypeScript:
`@fadenstack/agents` `textCalls.ts`. .NET: `Sessions.TextCalls`.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from fadenstack.client.chat.types import ToolDefinition

__all__ = ["text_call", "text_call_note"]

_JS_WHITESPACE = (
    "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)


def text_call_note(tool: str) -> str:
    """The note a round is asked again with when its reply was a tool's arguments written as text. TypeScript:
    `textCallNote`. .NET: `TextCalls.Note`."""
    return (
        f"[Note from the app, not from the person: your last reply was the arguments for {'a tool' if tool == '' else tool} "
        "written as text, not a call. To use the tool, call it; to answer, write your answer for the person.]"
    )


def _no_constant(name: str) -> object:
    raise ValueError(f"Not JSON: {name}")


def text_call(text: str, tools: Sequence[ToolDefinition] | None) -> str | None:
    """Whether a reply is a tool call written as text: its whole text is one JSON object whose keys fit one offered tool's
    parameters (all its required ones, no others), or a call's envelope (`{"name": "<an offered tool>", "arguments":
    {...}}`). The tool's name, "" when two tools fit; None when it is no such call. TypeScript: `textCall`. .NET:
    `TextCalls.Find`."""
    trimmed = text.strip(_JS_WHITESPACE)
    if not tools or len(trimmed) < 2 or not trimmed.startswith("{") or not trimmed.endswith("}"):
        return None
    try:
        root: object = json.loads(trimmed, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return None
    if not isinstance(root, dict):
        return None
    obj: dict[str, object] = root  # pyright: ignore[reportUnknownVariableType]
    args = obj.get("arguments")
    if args is None:
        args = obj.get("parameters")
    name = obj.get("name")
    if isinstance(name, str) and args is not None and isinstance(args, (str, dict)):
        named = next((t for t in tools if t.name == name), None)
        if named is not None:
            return named.name
    keys = list(obj)
    if not keys:
        return None
    match: str | None = None
    for tool in tools:
        schema = tool.parameters
        if schema is None or schema.properties is None:
            continue
        parameters = set(schema.properties)
        required = schema.required or []
        if all(k in parameters for k in keys) and all(r in keys for r in required):
            if match is not None:
                return ""  # two tools fit: a call written as text, whose is unsure
            match = tool.name
    return match
