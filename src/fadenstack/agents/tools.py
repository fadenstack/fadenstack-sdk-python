"""The tools an agent can run: what a tool is, how an app defines one, the names the SDK keeps for its own tools, the services
modules give a tool per call, and the check of a call's arguments against the tool's parameters. TypeScript:
`@fadenstack/agents` `tools.ts`. .NET: `Fadenstack.Agents` (`AgentTool`, `IToolScope`).

PARITY: TypeScript's `signal` (an `AbortSignal`) is not a parameter here: Python cancels the task (PORTING.md section 5), so
`ToolCallContext.signal` and the `signal` parameter of `AgentTool.describe` are left out. A tool's `run` and `describe` may be
plain functions or coroutine functions (as the hooks may be): the caller awaits what is awaitable.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final, Generic, Protocol, TypeVar

from fadenstack.agents.approvals import js_trim
from fadenstack.client import (
    AgentProfile,
    EditKind,
    JsonSchema,
    ToolClass,
    ToolDefinition,
    effective_tool_class,
    parse_tool_class,
)

if TYPE_CHECKING:
    from fadenstack.agents.session import ChatSession

__all__ = [
    "CORE_TOOL_SOURCE",
    "FIND_TOOL_NAME",
    "NO_TOOL_SERVICES",
    "RESERVED_TOOL_NAMES",
    "AgentTool",
    "ToolCallContext",
    "ToolOutput",
    "ToolRun",
    "ToolScope",
    "ToolServiceKey",
    "ToolServices",
    "check_arguments",
    "define_tool",
    "is_core_tool_source",
    "is_reserved_tool_name",
    "output_edit_kind",
    "refuse_reserved_tool_names",
    "settle_host_tools",
    "to_definition",
    "tool_service_key",
    "with_tool_class",
]

T = TypeVar("T")

FIND_TOOL_NAME: Final = "find_tool"
"""The name of the SDK's tool search (`OnRequestTools`; .NET: the local MCP module's), kept for the SDK: an app's tool cannot
take it. It only switches tools on for the conversation, so a Fadenstack gateway takes it as read, and the tools it finds ask on
their own calls."""

RESERVED_TOOL_NAMES: Final[tuple[str, ...]] = (
    FIND_TOOL_NAME,
    "load_skill",
    "read_skill_resource",
    "run_skill_script",
    "web_search",
    "read_result",
)
"""The names the SDK keeps for its own tools: `find_tool` (the tool search), `load_skill`, `read_skill_resource` and
`run_skill_script` (skills on the device; scripts are never offered), and `web_search`, and `read_result` (an earlier result
read back, SDK 0.3.1-rc.4). A Fadenstack gateway gives these names the class of the SDK's own tool, so no app's tool may carry
one: `add_tools` and `OnRequestTools` refuse it, and an app's tool source that brings one has it left out. Only the SDK's own
sources bring them. The .NET SDK's `AgentTool.ReservedNames`."""


def is_reserved_tool_name(name: str) -> bool:
    """Whether `name` is one the SDK keeps for its own tools (`RESERVED_TOOL_NAMES`)."""
    return name in RESERVED_TOOL_NAMES


def refuse_reserved_tool_names(tools: Iterable[AgentTool]) -> None:
    """Raises for an app's tool under a name the SDK keeps for itself: the builder's and `OnRequestTools`' check.

    PARITY: TypeScript throws `TypeError`; a name that is not allowed is a bad value, so `ValueError` here (PORTING.md
    section 5)."""
    for tool in tools:
        if is_reserved_tool_name(tool.name):
            raise ValueError(
                f"'{tool.name}' is a name the SDK keeps for its own tools ({', '.join(RESERVED_TOOL_NAMES)}), "
                "so an app's tool cannot take it: name it differently."
            )


CORE_TOOL_SOURCE: Final = "fadenstack_core_tool_source"
"""Marks one of the SDK's own tool sources, the only kind that may bring a name the SDK keeps (`RESERVED_TOOL_NAMES`):
`OnRequestTools` and the SDK's own packages (`fadenstack.skills`). An app's tool source must not carry it. PARITY: TypeScript
marks a source with a symbol-keyed property; Python has no such key, so the mark is an attribute of this name that is `True`
(`fadenstack_core_tool_source = True` in the source's class)."""


def is_core_tool_source(source: object) -> bool:
    """Whether `source` is one of the SDK's own tool sources."""
    return getattr(source, CORE_TOOL_SOURCE, None) is True


@dataclass(frozen=True, slots=True, eq=False)
class ToolServiceKey(Generic[T]):
    """A typed key for a service modules give tools per call: `PROVENANCE: ToolServiceKey[Provenance] =
    tool_service_key("provenance")`. Keys are compared by identity, so two modules cannot take each other's service by its
    name. TypeScript: `ToolServiceKey`."""

    name: str
    """For messages only."""


def tool_service_key(name: str) -> ToolServiceKey[T]:  # pyright: ignore[reportInvalidTypeVarUse]
    """A new key under `name`. TypeScript: `toolServiceKey`.

    PARITY: a blank name is a bad value: `ValueError` (TypeScript: `TypeError`)."""
    if not isinstance(name, str):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError("A tool service key needs a name.")
    if not js_trim(name):
        raise ValueError("A tool service key needs a name.")
    return ToolServiceKey(name)


class ToolServices(Protocol):
    """The services a call can use, by key."""

    def get(self, key: ToolServiceKey[T]) -> T | None:
        """The service for this call, made on first use, once per call; None when no module gives it."""
        ...


@dataclass(frozen=True, slots=True)
class _NoToolServices:
    def get(self, key: ToolServiceKey[T]) -> T | None:
        return None


NO_TOOL_SERVICES: Final[ToolServices] = _NoToolServices()
"""No services: for a tool run outside an agent's session."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCallContext:
    """What a running tool knows about its call."""

    call_id: str
    """TypeScript: `callId`."""
    session_id: str
    """TypeScript: `sessionId`."""
    turn_id: str
    """TypeScript: `turnId`."""
    services: ToolServices
    """What modules give tools for this call (`AgentBuilder.add_tool_service`): `context.services.get(PROVENANCE)`."""
    session: ChatSession | None = None
    """Internal. The session the call belongs to, set by the session itself for each call it runs (never from anything the model
    sent): `read_result` reads only its transcript. None for a tool run outside an agent's session. .NET:
    `ToolInvocation.Session`."""


ToolRun = Callable[[dict[str, object], ToolCallContext], object]
"""A tool's body: its arguments and the call's context; a plain function or a coroutine function. A string goes to the model as
it is; anything else as JSON."""


@dataclass(frozen=True, slots=True)
class ToolOutput:
    """What a tool writes for people to read: the argument that carries it, its media type, and what kind of edit it is (or a
    function of the call's arguments, for a tool that decides per call). Metadata only: the provenance module reads it to check
    that the content went through its `place()`, and the app manifest reports it. TypeScript: `ToolOutput`."""

    argument: str
    """The argument with the content (`text`)."""
    media_type: str
    """Its media type: `text/markdown`, `text/html`, `text/plain`, `image/png`. TypeScript: `mediaType`."""
    edit: EditKind | Callable[[dict[str, object]], EditKind | None]
    """`generated`, `rewritten`, `summarised` (marked); `translated`, `corrected`, `formatted`, `extracted` (exempt). A function
    decides per call; it returns None for a call whose argument is not content for people to read (an option picked in a
    drop-down, a check box ticked): that call's `place()` puts the value in unmarked and reports nothing, and a call that does
    not place it is not recorded as unmarked."""


def output_edit_kind(output: ToolOutput, args: dict[str, object]) -> EditKind | None:
    """The edit kind a declared output stands for in a call: the declared one, or what its function says; None when the
    function says this call writes nothing for people to read. TypeScript: `outputEditKind`."""
    edit = output.edit
    return edit(args) if callable(edit) else edit


class ToolScope(Protocol):
    """Lets a tool source choose, per conversation, which of its tools the model is offered: tools that come in only when the
    model asks for them (`OnRequestTools`). .NET: `IToolScope`."""

    def offers(self, tool: AgentTool, session: ChatSession) -> bool:
        """Whether the model is offered `tool` in `session` now."""
        ...

    def before_call(self, tool: AgentTool, session: ChatSession) -> str | None:
        """Called before a call of `tool` is approved or run. Returns the text that answers the call instead (the tool was not in
        scope and is now), or None to run it. TypeScript: `beforeCall`."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentTool:
    """A tool the agent can run: what it is, what it does, where it runs, and its body."""

    name: str
    """The name the model calls it by: letters, digits, `_` and `-`, up to 64."""
    parameters: JsonSchema
    """Its parameters, as JSON Schema (an object)."""
    tool_class: ToolClass
    """What the integrator says it does; the agent's contract may make it stricter. Without one it always asks. TypeScript:
    `toolClass`."""
    source: str
    """`host` (the host application) or `mcp` (an MCP server)."""
    invoke: ToolRun
    """Runs the tool. A string goes to the model as it is; anything else as JSON."""
    description: str | None = None
    server: str | None = None
    """The MCP server's label, for an MCP tool."""
    open_world: bool | None = None
    """Reaches outside the organisation (recorded and shown; no mode acts on it yet). TypeScript: `openWorld`."""
    makes_pictures: bool | None = None
    """The tool asks the server's image model for a picture (an app's `insert_image`, `add_image`). The agent offers it to the
    model only while `agent.images_available` is true, and refuses a call to it by name otherwise, as it refuses an unknown tool.
    The tool stays registered: `agent.tools` does not change. .NET: `MakesPictures`. TypeScript: `makesPictures`."""
    read_only_hint: bool | None = None
    """What the MCP server's annotations say: the tool only reads. None when the server did not say; the card shows it, no mode
    acts on it. TypeScript: `readOnlyHint`."""
    destructive_hint: bool | None = None
    """What the MCP server's annotations say: the tool may delete or overwrite. None when the server did not say. TypeScript:
    `destructiveHint`."""
    output: ToolOutput | None = None
    """What it writes for people to read, if it writes such content (see `ToolOutput`)."""
    describe: Callable[[dict[str, object]], Awaitable[str | None] | str | None] | None = None
    """What a call acts on, in the user's words, for the approval card (`button "Send" on mail.example.com`): read when the SDK
    asks, so the user sees what the call will touch, not only its arguments. None or a failure shows the arguments alone."""
    scope: ToolScope | None = None
    """Decides per conversation whether the model is offered this tool; None: always offered. A tool it does not offer can still
    be called by name: `ToolScope.before_call` answers."""


def settle_host_tools(tools: Iterable[AgentTool], profile: AgentProfile) -> list[AgentTool]:
    """The host tools `profile`'s contract allows, with the stricter of their own class and the contract's. A tool the contract
    leaves out is dropped (the gateway refuses it anyway; not offering it keeps the model from trying). Without a contract
    entry -- or an entry without a risk -- nobody on the server vouched for a tool: it is unclassified and always asks.
    TypeScript: `settleHostTools`."""
    contract = {t.name: t for t in profile.host_tool_contract}
    settled: list[AgentTool] = []
    for tool in tools:
        entry = contract.get(tool.name)
        if len(contract) > 0 and entry is None:
            continue
        risk = parse_tool_class(entry.risk) if entry is not None else ToolClass.UNKNOWN
        tool_class = ToolClass.UNKNOWN if risk == ToolClass.UNKNOWN else effective_tool_class(tool.tool_class, risk)
        settled.append(tool if tool_class == tool.tool_class else with_tool_class(tool, tool_class))
    return settled


_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_MEDIA_TYPE = re.compile(r"[\w.+-]+/[\w.+-]+", re.ASCII)


def define_tool(
    *,
    name: str,
    run: ToolRun,
    description: str | None = None,
    parameters: JsonSchema | None = None,
    tool_class: ToolClass | None = None,
    open_world: bool | None = None,
    makes_pictures: bool | None = None,
    output: ToolOutput | None = None,
    describe: Callable[[dict[str, object]], Awaitable[str | None] | str | None] | None = None,
) -> AgentTool:
    """A host tool: `define_tool(name="read_page", tool_class=ToolClass.READ, parameters=schema, run=run)`. Without a class it
    is `unknown` and always asks. The arguments are checked against `parameters` before `run`. TypeScript: `defineTool` and
    `ToolSpec` (`toolClass`, `openWorld`, `makesPictures`). `makes_pictures`: the tool asks the server's image model for a
    picture (the app's `insert_image`, `add_image`): hidden from the model while `agent.images_available` is false (see
    `AgentTool.makes_pictures`). `output`: what it writes for people to read (see `ToolOutput`); a tool that writes such
    content declares it. `describe`: what a call acts on, for the approval card (see `AgentTool.describe`).

    PARITY: a name that is not letters, digits, `_` and `-` up to 64, and an output with no argument or no media type, are bad
    values: `ValueError` (TypeScript: `TypeError`)."""
    if _NAME.fullmatch(name) is None:
        raise ValueError(f"A tool name is letters, digits, _ and -, up to 64: '{name}'.")
    return AgentTool(
        name=name,
        parameters=parameters if parameters is not None else JsonSchema(type="object", properties={}),
        tool_class=tool_class if tool_class is not None else ToolClass.UNKNOWN,
        source="host",
        invoke=run,
        description=description,
        open_world=open_world,
        makes_pictures=makes_pictures,
        output=_tool_output(name, output) if output is not None else None,
        describe=describe,
    )


def _tool_output(tool: str, output: ToolOutput) -> ToolOutput:
    """A declared output, checked."""
    if not js_trim(output.argument or ""):
        raise ValueError(f"The output of '{tool}' names no argument.")
    if _MEDIA_TYPE.fullmatch(output.media_type or "") is None:
        raise ValueError(f"The output of '{tool}' has no media type.")
    if output.edit is None:  # pyright: ignore[reportUnnecessaryComparison]
        raise TypeError(f"The output of '{tool}' has no edit kind.")
    return output


def to_definition(tool: AgentTool) -> ToolDefinition:
    """The tool as the model is offered it. TypeScript: `toDefinition`."""
    return ToolDefinition(name=tool.name, parameters=tool.parameters, description=tool.description if tool.description else None)


def with_tool_class(tool: AgentTool, tool_class: ToolClass) -> AgentTool:
    """A tool with another class or source, the rest the same (e.g. the contract's stricter class). TypeScript:
    `withToolClass`."""
    return replace(tool, tool_class=tool_class)


def check_arguments(schema: JsonSchema, args: Mapping[str, object]) -> str | None:
    """What is wrong with `args` for `schema`, or None: required properties, and the types and enums of the properties given.
    Enough to tell a model what to fix; the tool still checks what it relies on. TypeScript: `checkArguments`."""
    problems: list[str] = []
    for name in schema.required or []:
        if args.get(name) is None:
            problems.append(f"'{name}' is required")
    for name, value in args.items():
        prop = schema.properties.get(name) if schema.properties is not None else None
        if prop is None:
            if schema.additional_properties is False:
                problems.append(f"'{name}' is not a parameter")
            continue
        if value is None:
            continue
        types = [] if prop.type is None else [prop.type] if isinstance(prop.type, str) else prop.type
        if types and not any(_is_type(value, t) for t in types):
            problems.append(f"'{name}' must be {' or '.join(types)}")
        if prop.enum is not None and not any(_same_value(e, value) for e in prop.enum):
            problems.append(f"'{name}' must be one of {', '.join(_json_text(e) for e in prop.enum)}")
    return f"Invalid arguments: {'; '.join(problems)}." if problems else None


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _as_double(value: object) -> float | None:
    """A JSON number as JavaScript reads it: a double, so an integer beyond its range is an infinity (PARITY: Python's integers
    have no bound; `float()` of one that large raises). None for what is no number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value)
    except OverflowError:
        return math.inf if value > 0 else -math.inf


def _is_type(value: object, type_: str) -> bool:
    if type_ == "string":
        return isinstance(value, str)
    if type_ == "integer":
        number = _as_double(value)
        return number is not None and number.is_integer()
    if type_ == "number":
        number = _as_double(value)
        return number is not None and math.isfinite(number)
    if type_ == "boolean":
        return isinstance(value, bool)
    if type_ == "array":
        return isinstance(value, (list, tuple))
    if type_ == "object":
        return isinstance(value, dict)
    if type_ == "null":
        return value is None
    return True


def _same_value(a: object, b: object) -> bool:
    """JavaScript's `includes` for a JSON value: a number is not a boolean, and a structure is never the same one."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if _is_number(a) and _is_number(b):
        return a == b
    return isinstance(a, str) and isinstance(b, str) and a == b


def _json_text(value: object) -> str:
    """`JSON.stringify` of a JSON value: no spaces, a whole number without a fraction."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
