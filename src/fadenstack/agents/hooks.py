"""The hook API of the agent: the app's code watching each model call and tool call, and able to make a tool call stricter.
TypeScript: `@fadenstack/agents` `hooks.ts`. .NET: `Fadenstack.Agents/Hooks.cs`, `HookRunner.cs`.

Lengths count code points here (TypeScript counts UTF-16 units; PORTING.md section 4): a limit keeps its number, and a cut never
splits a character.
"""

from __future__ import annotations

import copy
import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Literal, Protocol, TypeAlias, cast

from fadenstack.agents.approvals import ApprovalScope, js_trim
from fadenstack.agents.log import AgentLog
from fadenstack.client.logging import FadenstackLogger, write_log
from fadenstack.client.tools.tool_modes import ToolClass

__all__ = [
    "GO_ON",
    "MAX_HOOK_NOTES",
    "MAX_HOOK_NOTE_KEY",
    "MAX_HOOK_NOTE_VALUE",
    "MAX_HOOK_REASON",
    "AgentHooks",
    "ApprovalOutcome",
    "AskVerdict",
    "ContinueVerdict",
    "DenyVerdict",
    "HookOutcome",
    "HookRunner",
    "ModelCallHookContext",
    "ModelCallHookResult",
    "ToolApprovalHookContext",
    "ToolApprovalHookResult",
    "ToolCallHookContext",
    "ToolCallHookResult",
    "ToolHook",
    "ToolHookAnswer",
    "ToolHookVerdict",
    "ToolPolicyDecision",
    "frozen_copy",
]


class HookOutcome(StrEnum):
    """How a hooked call ended. TypeScript: the string union `HookOutcome` (same values)."""

    OK = "ok"
    ERROR = "error"
    DENIED = "denied"
    CANCELLED = "cancelled"


class ToolPolicyDecision(StrEnum):
    """What the agent's policy decided about a tool call, before a hook is asked: the hook can only make it stricter.
    TypeScript: the string union `ToolPolicyDecision` (same values)."""

    RUNS = "runs"
    ASKS = "asks"
    REFUSED = "refused"


MAX_HOOK_REASON: Final = 500
"""The most characters of a deny or ask reason."""
MAX_HOOK_NOTES: Final = 8
"""The most notes a call keeps (all hooks together)."""
MAX_HOOK_NOTE_KEY: Final = 64
"""The most characters of a note's key."""
MAX_HOOK_NOTE_VALUE: Final = 200
"""The most characters of a note's value."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelCallHookContext:
    """What a hook sees before a model call. No prompt text unless the app offered it (`AgentBuilder.use_hook_content`) and
    content logging is on (`FadenstackAgent.content_logging`)."""

    agent_name: str
    session_id: str
    turn_id: str
    round: int
    """Which model call of the turn this is, from 1."""
    message_count: int
    tool_count: int
    model: str | None = None
    """The model's name as the agent's profile gives it; None when it does not say."""
    messages: tuple[object, ...] | None = None
    """The messages; only when the app asked for content, otherwise None."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelCallHookResult:
    """What a hook sees after a model call. No answer text unless the app asked for it."""

    agent_name: str
    session_id: str
    turn_id: str
    round: int
    outcome: HookOutcome
    duration: timedelta
    """TypeScript: `durationMs`."""
    tool_call_count: int
    """How many tool calls the model asked for."""
    model: str | None = None
    input_tokens: int | None = None
    """Tokens sent, when the model said; otherwise None."""
    output_tokens: int | None = None
    """Tokens received, when the model said; otherwise None."""
    text: str | None = None
    """The answer text; only when the app asked for content, otherwise None."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCallHookContext:
    """What a hook sees before a tool call, after the policy decided. Everything is read-only and frozen: a hook cannot change
    the tool, its class or the policy's decision (OWASP ASVS 5.0 V8)."""

    agent_name: str
    session_id: str
    turn_id: str
    tool_name: str
    source: str
    """Where the tool comes from: `host` (the app's own), `mcp`, `gateway`, `skills` and so on."""
    tool_class: ToolClass
    """The tool's class as the policy sees it (the stricter of the tool's own and the gateway's): a copy, it cannot be set."""
    call_id: str
    arguments: Mapping[str, object]
    """The arguments the model gave (a frozen copy)."""
    arguments_sha256: str
    """The SHA-256 (lower-case hex) of the call's arguments as the model sent them: the same value as the approval card's
    `ApprovalRequest.arguments_sha256` and the record of tool calls on the device, in the approval card's points
    (`ToolApprovalHookContext.arguments_sha256`), so a hook can tie what it looked at to the card and to the record. A hash,
    not the arguments. Since 0.3.1."""
    decision: ToolPolicyDecision
    """What the policy decided: runs, asks, or refused."""
    server: str | None = None
    """The server the tool belongs to (a local MCP server's name), or None."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCallHookResult:
    """What a hook sees after a tool call."""

    agent_name: str
    session_id: str
    turn_id: str
    tool_name: str
    source: str
    tool_class: ToolClass
    call_id: str
    decision: ToolPolicyDecision
    """What the policy decided before the call."""
    outcome: HookOutcome
    duration: timedelta
    """How long the tool ran, not counting the time the user took to answer an approval card. TypeScript: `durationMs`."""
    server: str | None = None
    result_text: str | None = None
    """The result text, only for the app's own (`host`) tools; None for every other source. TypeScript: `resultText`."""


class ApprovalOutcome(StrEnum):
    """How the approval card of a call the hooks saw ended (`AgentHooks.approval_decided`): `allowed` (the person allowed it),
    `denied` (the person, or the SDK's own handler when the app set none, declined it), `timed_out` (no answer in time),
    `cancelled` (the turn was stopped while the card was open, or the app's approval handler failed). Only `allowed` lets the
    call go on. TypeScript: the string union `ApprovalOutcome` (same values)."""

    ALLOWED = "allowed"
    DENIED = "denied"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolApprovalHookContext:
    """What a hook sees when the SDK asks the person about a call the hooks saw (`AgentHooks.approval_requested`): the call's
    ids, so a hook knows which call the card is for, and its arguments' hash, but nothing of the call's content (no arguments,
    no target, no reason). Frozen."""

    agent_name: str
    session_id: str
    """The session (conversation) the call belongs to. A call's id is unique only within its session: use both."""
    turn_id: str
    tool_name: str
    source: str
    """Where the tool comes from: `host`, `mcp`, `gateway`, `skills` and so on."""
    tool_class: ToolClass
    call_id: str
    """The call's id: the one the hooks saw in `before_tool_call`."""
    arguments_sha256: str
    """The SHA-256 (lower-case hex) of the call's arguments as the model sent them: the same value as the approval card's
    `ApprovalRequest.arguments_sha256` and the record of tool calls on the device, in `before_tool_call`
    (`ToolCallHookContext.arguments_sha256`), so a hook can tie what it looked at to the card and to the record. A hash, not
    the arguments. Since 0.3.1."""
    asked_by_hook: bool
    """A hook asked for this card (`ToolHook.ask`): it offers allow once and deny only, and carries the hook's reason."""
    server: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolApprovalHookResult(ToolApprovalHookContext):
    """What a hook sees when the card of a call the hooks saw was decided (`AgentHooks.approval_decided`). Frozen."""

    outcome: ApprovalOutcome
    scope: ApprovalScope | None = None
    """For an allowed call, what the person allowed: `once`, `chat`, `always` or `grant` (for a time); None otherwise."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ContinueVerdict:
    """Go on as the policy decided. TypeScript: the `continue` member of `ToolHookVerdict`."""

    notes: Mapping[str, str] | None = None
    action: Literal["continue"] = "continue"


@dataclass(frozen=True, slots=True, kw_only=True)
class AskVerdict:
    """Ask the person about this very call. TypeScript: the `ask` member of `ToolHookVerdict`."""

    reason: str | None = None
    notes: Mapping[str, str] | None = None
    action: Literal["ask"] = "ask"


@dataclass(frozen=True, slots=True, kw_only=True)
class DenyVerdict:
    """Refuse the call. TypeScript: the `deny` member of `ToolHookVerdict`."""

    reason: str
    notes: Mapping[str, str] | None = None
    action: Literal["deny"] = "deny"


ToolHookVerdict: TypeAlias = ContinueVerdict | AskVerdict | DenyVerdict
"""A hook's answer before a tool call: go on, ask, or deny. There is no answer that approves (OWASP ASVS 5.0 V8: a hook may make
a call stricter, never looser), and any other value a hook returns counts as "go on". `notes` are short key/value notes kept in
the transcript's entry of this call and never sent to the server (at most 8 notes of 64 and 200 characters)."""


def _frozen_notes(notes: Mapping[str, str] | None) -> Mapping[str, str] | None:
    return None if notes is None else MappingProxyType(dict(notes))


class ToolHook:
    """The ways to answer before a tool call. TypeScript: `toolHook` (`continue` is `continue_`)."""

    @staticmethod
    def continue_(notes: Mapping[str, str] | None = None) -> ToolHookVerdict:
        """Go on as the policy decided."""
        return ContinueVerdict(notes=_frozen_notes(notes))

    @staticmethod
    def ask(reason: str | None = None, notes: Mapping[str, str] | None = None) -> ToolHookVerdict:
        """Ask the person about this very call, in every tool mode: the approval card shows with `reason` (cut to 500
        characters) and offers allow once and deny only. Nothing standing answers it: no "allow for this chat", no "always", no
        grant for a time, for a stretch of work or Bypass. Without an approval handler (headless) the call is declined. Since
        0.3.1: before, a call the policy already asked about was asked as before, so a standing approval or a grant could
        answer it without a card."""
        return AskVerdict(reason=reason, notes=_frozen_notes(notes))

    @staticmethod
    def deny(reason: str, notes: Mapping[str, str] | None = None) -> ToolHookVerdict:
        """Refuse the call; `reason` (cut to 500 characters) reaches the model as a declined call."""
        return DenyVerdict(reason=reason, notes=_frozen_notes(notes))


class AgentHooks(Protocol):
    """The hook API of the agent: the app's code watching each model call and tool call, and able to make a tool call
    stricter. Every method is optional: subclass this and override the ones you want, or give any object the methods it needs.
    Add hooks with `AgentBuilder.add_hooks`. A method may be a plain function or a coroutine function. .NET: `IAgentHooks`.

    The rule that keeps the floor (OWASP ASVS 5.0 V8): `before_tool_call` runs after the policy decided, and its answer can only
    go on, ask or deny. Order: before-hooks in ascending `order`, then in the order added; after-hooks in the reverse order. A
    hook that raises never breaks the run: it is logged (event 2060: its name and the error's type, never its message) and counts
    as "go on".

    The approval card (0.3.1): for a call the hooks saw, `approval_requested` runs just before the person is asked and
    `approval_decided` once it is decided, with the call's `session_id` and `call_id`, so a hook knows which call a card is for.
    A call's order is: `before_tool_call`, the tool's `describe`, `approval_requested`, the approval handler, `approval_decided`,
    the tool (only when allowed), `after_tool_call`. Each `approval_requested` is followed by exactly one `approval_decided`, and
    a hook hears how a card ended only if the card reached it: a turn stopped while the hooks are being told of a card leaves the
    hooks after that point without either. A call that runs unasked, or that a standing approval or a grant answers, shows no
    card and gets neither. They only watch: what they return is ignored, and one that raises is logged (2060) and changes
    nothing: the person's answer stands, a call they did not allow does not run, and the run goes on.
    """

    name: str | None = None
    """A name for the log when a hook raises; the class's name when None."""

    def before_model_call(self, context: ModelCallHookContext) -> Awaitable[None] | None:
        """A model call is about to be made."""
        return None

    def after_model_call(self, result: ModelCallHookResult) -> Awaitable[None] | None:
        """A model call ended."""
        return None

    def before_tool_call(self, context: ToolCallHookContext) -> ToolHookVerdict | Awaitable[ToolHookVerdict | None] | None:
        """A tool call is about to be made; the answer can only go on, ask or deny."""
        return None

    def after_tool_call(self, result: ToolCallHookResult) -> Awaitable[None] | None:
        """A tool call ended."""
        return None

    def approval_requested(self, context: ToolApprovalHookContext) -> Awaitable[None] | None:
        """The person is about to be asked about a call the hooks saw (in the before-hooks' order). Since 0.3.1."""
        return None

    def approval_decided(self, result: ToolApprovalHookResult) -> Awaitable[None] | None:
        """The card of a call the hooks saw was decided, before the tool runs (in the after-hooks' order). Since 0.3.1."""
        return None


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolHookAnswer:
    """What the before-tool hooks said together: the strictest answer, and the notes."""

    ask: bool
    deny: bool
    reason: str | None
    notes: tuple[tuple[str, str], ...]


GO_ON: Final = ToolHookAnswer(ask=False, deny=False, reason=None, notes=())
"""No hook said anything: go on as the policy decided."""


def _cut(text: str, limit: int) -> str:
    """Cuts text to `limit` characters (code points, so never in the middle of a character)."""
    return text[:limit]


def _deep_freeze(value: object) -> object:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _deep_freeze(item) for key, item in cast("Mapping[object, object]", value).items()})
    if isinstance(value, (list, tuple)):
        return tuple(_deep_freeze(item) for item in cast("Sequence[object]", value))
    return value


def frozen_copy(args: Mapping[str, object]) -> Mapping[str, object]:
    """A frozen copy of the arguments (read-only mappings, tuples for lists), so a hook can neither change what the tool gets nor
    what is shown on the card. A value that cannot be copied is shared instead (TypeScript: `structuredClone`, then a shallow
    copy). TypeScript: `frozenCopy`."""
    try:
        source = copy.deepcopy(dict(args))
    except Exception:
        source = dict(args)
    return cast("Mapping[str, object]", _deep_freeze(source))


def _read(verdict: object, name: str) -> object:
    """A field of a hook's answer, whether it is one of the verdict classes, another object or a mapping."""
    if isinstance(verdict, Mapping):
        return cast("Mapping[str, object]", verdict).get(name)
    return getattr(verdict, name, None)


def _js_text(value: object) -> str:
    """JavaScript's `typeof value === "string" ? value : String(value ?? "")`."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


class HookRunner:
    """Runs the agent's hooks in order and keeps them from breaking the run. The one place that turns a hook's answer into a
    `ToolHookAnswer`, and it can only produce "go on", "ask" or "deny" (ASVS 5.0 V8): the caller never reads an answer as an
    approval."""

    def __init__(self, hooks: Sequence[AgentHooks], content: Callable[[], bool], logger: FadenstackLogger | None) -> None:
        """`content` is asked at each call: content logging is on, so the hooks see message and answer text."""
        self._hooks = tuple(hooks)
        self._content = content
        self._logger = logger

    @property
    def content(self) -> bool:
        """The app offered message and answer text in the model-call hooks and content logging is on now."""
        return self._content()

    @property
    def any(self) -> bool:
        """Whether there is a hook at all."""
        return len(self._hooks) > 0

    async def before_model(self, context: ModelCallHookContext) -> None:
        """Tells each hook, in order, that a model call is about to be made. A hook that raises is logged and skipped."""
        for hook in self._hooks:
            method = getattr(hook, "before_model_call", None)
            if method is None:
                continue
            try:
                await _call(method, context)
            except Exception as error:
                self._failed(hook, error)

    async def after_model(self, result: ModelCallHookResult) -> None:
        """Tells each hook, in the reverse order, that a model call ended."""
        for hook in reversed(self._hooks):
            method = getattr(hook, "after_model_call", None)
            if method is None:
                continue
            try:
                await _call(method, result)
            except Exception as error:
                self._failed(hook, error)

    async def before_tool(self, context: ToolCallHookContext, may_change: bool) -> ToolHookAnswer:
        """Asks each hook in order. A deny stops the line: later hooks are not asked. A throwing hook counts as "go on". When
        `may_change` is false (the policy already refused the call) the hooks are told and their answers are dropped."""
        ask = False
        ask_reason: str | None = None
        notes: list[tuple[str, str]] = []
        for hook in self._hooks:
            method = getattr(hook, "before_tool_call", None)
            if method is None:
                continue
            verdict: object = None
            try:
                verdict = await _call(method, context)
            except Exception as error:
                self._failed(hook, error)
            if verdict is None:
                continue  # nothing said: go on
            said_notes = _read(verdict, "notes")
            if isinstance(said_notes, Mapping):
                for key, value in cast("Mapping[object, object]", said_notes).items():
                    if len(notes) >= MAX_HOOK_NOTES:
                        break
                    trimmed = js_trim(str(key))
                    if not trimmed:
                        continue
                    notes.append((_cut(trimmed, MAX_HOOK_NOTE_KEY), _cut(_js_text(value), MAX_HOOK_NOTE_VALUE)))
            if not may_change:
                continue
            said_reason = _read(verdict, "reason")
            reason = _cut(said_reason, MAX_HOOK_REASON) if isinstance(said_reason, str) else None
            action = _read(verdict, "action")
            # Only these two words change anything; every other value, "approve" included, is "go on".
            if action == "deny":
                return ToolHookAnswer(
                    ask=False,
                    deny=True,
                    reason=reason if reason is not None and js_trim(reason) else "declined by the app",
                    notes=tuple(notes),
                )
            if action == "ask" and not ask:
                ask, ask_reason = True, reason
        return ToolHookAnswer(ask=ask, deny=False, reason=ask_reason, notes=tuple(notes))

    async def approval_requested(self, context: ToolApprovalHookContext, told: list[AgentHooks]) -> None:
        """Tells each hook, in order, that the person is about to be asked about a call it saw, and adds each hook it reaches to
        `told`. A hook that raises is logged; a task cancelled here stops here, and the hooks after it are not reached (nor,
        then, told how the card ended)."""
        for hook in self._hooks:
            told.append(hook)
            method = getattr(hook, "approval_requested", None)
            if method is None:
                continue
            try:
                await _call(method, context)
            except Exception as error:
                self._failed(hook, error)

    async def approval_decided(self, result: ToolApprovalHookResult, told: Sequence[AgentHooks]) -> None:
        """Tells the hooks `approval_requested` reached (`told`), in the reverse order, how the card was decided: a hook hears
        of a decision only for a card that reached it. Never raises for a hook's failure: the decision stands whatever a hook
        does."""
        for hook in reversed(told):
            method = getattr(hook, "approval_decided", None)
            if method is None:
                continue
            try:
                await _call(method, result)
            except Exception as error:
                self._failed(hook, error)

    async def after_tool(self, result: ToolCallHookResult) -> None:
        """Tells each hook, in the reverse order, that a tool call ended."""
        for hook in reversed(self._hooks):
            method = getattr(hook, "after_tool_call", None)
            if method is None:
                continue
            try:
                await _call(method, result)
            except Exception as error:
                self._failed(hook, error)

    def _failed(self, hook: AgentHooks, error: BaseException) -> None:
        """The hook's name and the error's type: never the message, which may hold content (ASVS 5.0 V16)."""
        name = getattr(hook, "name", None)
        write_log(
            self._logger,
            AgentLog.HOOK_FAILED,
            {"HookType": name if name is not None else type(hook).__name__, "ErrorType": type(error).__name__},
        )


async def _call(method: object, argument: object) -> object:
    """Calls a hook's method; waits for the answer when it is a coroutine."""
    answer = cast("Callable[[object], object]", method)(argument)
    if inspect.isawaitable(answer):
        return await answer
    return answer
