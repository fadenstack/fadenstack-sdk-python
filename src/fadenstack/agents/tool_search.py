"""Host tools that are not offered by default, and the search that switches them on. TypeScript: `@fadenstack/agents`
`toolSearch.ts`. .NET: `LocalMcpModule`'s `find_tool` and conversation scope (`McpText.Rank`).

PARITY: TypeScript counts a text's length in UTF-16 units, this counts code points (PORTING.md section 4): a query is cut at 500
and a description at 120 characters here, so a text with characters outside the Basic Multilingual Plane (most emoji) keeps a
different number of them. A word's length in `rank` (words of two or more letters, plurals of more than three) is counted in
UTF-16 units, as in TypeScript, so that the same words match.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, ClassVar, Final

from fadenstack.agents.approvals import js_trim
from fadenstack.agents.tools import (
    FIND_TOOL_NAME,
    AgentTool,
    ToolCallContext,
    define_tool,
    refuse_reserved_tool_names,
    settle_host_tools,
)
from fadenstack.client import JsonSchema, ToolClass

if TYPE_CHECKING:
    from fadenstack.agents.session import ChatSession
    from fadenstack.agents.stages import AgentContext

__all__ = [
    "FIND_TOOL_NAME",
    "MAX_FOUND",
    "MAX_TOOLS_IN_SCOPE",
    "OnRequestTools",
    "OnRequestToolsOptions",
    "RankDocument",
    "rank",
]

MAX_TOOLS_IN_SCOPE: Final = 10
"""The most on-request tools in scope in one conversation; a new pick pushes out the least recently used."""
MAX_FOUND: Final = 5
"""The most tools one search switches on."""

_SENTENCE: Final = (
    "Finds tools that are switched off in this conversation and switches the best matches on. "
    "Call it with a few words about what you need; the tools it names can then be called with their parameters."
)

_MAX_SCOPES: Final = 200
_MAX_QUERY: Final = 500
_JS_SPACES: Final = re.compile(
    r"[\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+"
)


@dataclass(frozen=True, slots=True, kw_only=True)
class OnRequestToolsOptions:
    """What `OnRequestTools` is given besides the tools."""

    index: Sequence[str] = ()
    """Lines for the description of `find_tool`: what the tools on request are about, one line per group."""


class OnRequestTools:
    """Host tools that are not offered by default. While any exist the model gets one tool, `find_tool`; a search switches the
    best matches on for the rest of that conversation (at most `MAX_TOOLS_IN_SCOPE` at a time), and a tool called by name is
    switched on as well (the call is answered, not run: "X is now switched on. Call it again"). A device has no browser to hold
    the model's tools back, so this is the same seam over the host's own tools. .NET: `LocalMcpModule`'s `find_tool` and
    conversation scope.

    The tools are host tools, `find_tool` too: the agent's contract vouches for their class and drops those it does not list,
    exactly as for the tools given to the builder (`add_tools`); the server learns of them from the app manifest. A tool that
    asks, asks.
    Add the source with `add_tool_source`; `set` changes the tools, and the agent settles the change at the next turn."""

    fadenstack_core_tool_source: ClassVar[bool] = True
    """The SDK's own source: the only kind that brings `find_tool` (`CORE_TOOL_SOURCE`)."""

    def __init__(self, tools: Sequence[AgentTool] = (), options: OnRequestToolsOptions | None = None) -> None:
        """`tools` are the app's: a name the SDK keeps for its own tools (`RESERVED_TOOL_NAMES`) is refused (`ValueError`)."""
        refuse_reserved_tool_names(tools)
        self._listeners: list[Callable[[], None]] = []
        self._scopes: dict[str, _ConversationScope] = {}
        self._index: tuple[str, ...] = tuple(options.index if options is not None else ())
        self._declared: tuple[AgentTool, ...] = tuple(tools)
        # The tools as the last `get_tools` settled them, by name: the scope compares the agent's tool with this, by identity.
        self._current: dict[str, AgentTool] = {}
        self._scope = _Scope(self._is_on, self._before_call)

    def set(self, tools: Sequence[AgentTool]) -> None:
        """Replaces the tools on request; the agent asks for them again at the start of its next turn. Reserved names are
        refused."""
        refuse_reserved_tool_names(tools)
        self._declared = tuple(tools)
        for listener in list(self._listeners):
            listener()

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        """TypeScript: `onChanged`."""
        if listener not in self._listeners:  # TypeScript keeps them in a Set
            self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def declared(self) -> Sequence[AgentTool]:
        """The host tools this source brings, `find_tool` first: for the app manifest, which is how the server learns of them."""
        tools = self._declared  # no reserved name: the constructor and set refuse them
        return [self._find_tool(), *tools] if tools else []

    async def get_tools(self, context: AgentContext) -> Sequence[AgentTool]:
        """TypeScript: `getTools`."""
        # The tools on request are host tools like any other: the contract vouches for their class and drops what it does not
        # list. find_tool is the SDK's: read, as the gateway takes it, unless the contract lists it (then its word); offered
        # while any tool on request is left to find.
        declared = self.declared()
        find = declared[0] if declared else None
        on_request: Sequence[AgentTool] = declared[1:]
        found = settle_host_tools(on_request, context.profile)
        if find is None or not found:
            self._current = {}
            return []
        listed = any(t.name == FIND_TOOL_NAME for t in context.profile.host_tool_contract)
        search = settle_host_tools([find], context.profile) if listed else [find]
        settled = [replace(t, scope=self._scope) for t in [*search, *found]]
        by_name: dict[str, AgentTool] = {}
        for t in settled:
            by_name.setdefault(t.name, t)  # TypeScript's `find`: the first of a name
        self._current = {t.name: by_name[t.name] for t in found}
        return settled

    def _find_tool(self) -> AgentTool:
        description = _SENTENCE
        if self._index:
            description = f"{_SENTENCE}\nTools on request:\n" + "\n".join(self._index)

        def run(args: dict[str, object], context: ToolCallContext) -> object:
            query = args.get("query")
            text = js_trim(query) if isinstance(query, str) else ""
            if not text:
                return "Error: give a few words about the tool you need as 'query'."
            return self._find(context.session_id, text[:_MAX_QUERY])

        find = define_tool(
            name=FIND_TOOL_NAME,
            description=description,
            tool_class=ToolClass.READ,
            parameters=JsonSchema(
                type="object",
                properties={"query": JsonSchema(type="string", description="A few words about what you need.")},
                required=["query"],
            ),
            run=run,
        )
        return replace(find, scope=self._scope)

    def _find(self, session_id: str, query: str) -> str:
        """Runs a search for `find_tool`: switches the best matches on in the conversation and lists them."""
        candidates = list(self._current.values())
        ranked = rank([RankDocument(name=t.name, description=t.description or "") for t in candidates], query, MAX_FOUND)
        if not ranked:
            return "No tool matched that search. Try other words."
        found = [candidates[i] for i in ranked]
        self._scope_of(session_id).switch_on(found)
        lines = "\n".join(f"{t.name}: {_one_line(t.description or '', 120)}" for t in found)
        return (
            f"Switched on {len(found)} tool{'' if len(found) == 1 else 's'} for this conversation. "
            f"Call them with their parameters.\n{lines}"
        )

    def _is_on(self, tool: AgentTool, session: ChatSession) -> bool:
        if self._current.get(tool.name) is not tool:
            return False  # gone, or changed since this list was made
        scope = self._scopes.get(session.id)
        return scope is not None and scope.is_on(tool)

    def _before_call(self, tool: AgentTool, session: ChatSession) -> str | None:
        if tool.name == FIND_TOOL_NAME:
            return None
        current = self._current.get(tool.name)
        if current is None:
            return f"{tool.name} is no longer available."
        scope = self._scope_of(session.id)
        if current is not tool:
            scope.switch_off(tool.name)
            return f"{tool.name} changed its definition while you worked. Search for it again with {FIND_TOOL_NAME}."
        if scope.is_on(current):
            scope.touch(current)
            return None
        scope.switch_on([current])
        return f"{tool.name} is now switched on. Call it again with its parameters."

    def _scope_of(self, session_id: str) -> _ConversationScope:
        scope = self._scopes.get(session_id)
        if scope is None:
            scope = _ConversationScope()
            self._scopes[session_id] = scope
            # A device keeps few conversations open; the oldest scopes are forgotten, the person's search would be repeated.
            if len(self._scopes) > _MAX_SCOPES:
                del self._scopes[next(iter(self._scopes))]
        return scope


class _Scope:
    """The `ToolScope` of `OnRequestTools`: what the model is offered, and what a call of a tool that is off answers."""

    def __init__(
        self,
        is_on: Callable[[AgentTool, ChatSession], bool],
        before_call: Callable[[AgentTool, ChatSession], str | None],
    ) -> None:
        self._is_on = is_on
        self._before_call = before_call

    def offers(self, tool: AgentTool, session: ChatSession) -> bool:
        return tool.name == FIND_TOOL_NAME or self._is_on(tool, session)

    def before_call(self, tool: AgentTool, session: ChatSession) -> str | None:
        return self._before_call(tool, session)


class _ConversationScope:
    """The on-request tools one conversation has switched on: at most `MAX_TOOLS_IN_SCOPE`, the least recently used out first."""

    def __init__(self) -> None:
        self._on: dict[str, tuple[AgentTool, int]] = {}
        self._clock = 0

    def is_on(self, tool: AgentTool) -> bool:
        entry = self._on.get(tool.name)
        return entry is not None and entry[0] is tool

    def touch(self, tool: AgentTool) -> None:
        self._clock += 1
        self._on[tool.name] = (tool, self._clock)

    def switch_off(self, name: str) -> None:
        self._on.pop(name, None)

    def switch_on(self, tools: Sequence[AgentTool]) -> None:
        """Switches the tools on, the first of them as the most recently used; the cap pushes the oldest out."""
        for tool in reversed(tools):
            self.touch(tool)
        while len(self._on) > MAX_TOOLS_IN_SCOPE:
            oldest: str | None = None
            for name, (_, used) in self._on.items():
                if oldest is None or used < self._on[oldest][1]:
                    oldest = name
            if oldest is None:
                break
            del self._on[oldest]


def _one_line(text: str, limit: int) -> str:
    clean = js_trim(_JS_SPACES.sub(" ", text))
    return f"{clean[: limit - 1].rstrip(' ')}…" if len(clean) > limit else clean


def _units(text: str) -> int:
    """`text.length` in JavaScript: UTF-16 units."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _stem(token: str) -> str:
    """A plural ending dropped: `issues` and `branches` match `issue` and `branch`."""
    length = _units(token)
    if length > 4 and token.endswith("ies"):
        return f"{token[:-3]}y"
    if length > 4 and token.endswith(("ches", "shes", "sses", "xes")):
        return token[:-2]
    return token[:-1] if length > 3 and token.endswith("s") and not token.endswith("ss") else token


def _tokens(text: str) -> list[str]:
    """Lower-case words: split at anything that is not a letter or digit and at camelCase; a plural `s` is dropped."""
    out: list[str] = []
    word = ""

    def flush() -> None:
        nonlocal word
        if not word:
            return
        token = _stem(word.lower())
        word = ""
        if _units(token) >= 2 or "0" <= token[0] <= "9":
            out.append(token)

    for c in text:
        category = unicodedata.category(c)
        letter = category[0] in ("L", "N")
        if not letter or (word and category == "Lu" and unicodedata.category(word[-1]) == "Ll"):
            flush()
        if letter:
            word += c
    flush()
    return out


@dataclass(frozen=True, slots=True, kw_only=True)
class RankDocument:
    """A text `rank` searches: a tool's name and description."""

    name: str
    description: str


def rank(documents: Sequence[RankDocument], query: str, take: int) -> list[int]:
    """BM25 over tools' names and descriptions: the indexes of the best matches for `query` first, those that share at least one
    word with it. A name counts double. (.NET `McpText.Rank`.)"""
    terms = list(dict.fromkeys(_tokens(query)))
    if not terms or not documents:
        return []
    docs = [[*_tokens(d.name), *_tokens(d.name), *_tokens(d.description)] for d in documents]
    average = sum(len(t) for t in docs) / len(docs)
    k1, b = 1.2, 0.75
    scores: list[tuple[int, float]] = []
    for index, doc in enumerate(docs):
        score = 0.0
        for term in terms:
            frequency = doc.count(term)
            if frequency == 0:
                continue
            containing = sum(1 for t in docs if term in t)
            idf = math.log(1 + (len(docs) - containing + 0.5) / (containing + 0.5))
            score += idf * frequency * (k1 + 1) / (frequency + k1 * (1 - b + b * len(doc) / max(average, 1)))
        if score > 0:
            scores.append((index, score))
    # Ties by name, in UTF-16 code unit order (JavaScript's `<`).
    scores.sort(key=lambda s: (-s[1], documents[s[0]].name.encode("utf-16-be", "surrogatepass")))
    return [index for index, _ in scores[:take]]  # JavaScript's `slice(0, take)`
