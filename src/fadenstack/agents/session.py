"""One conversation with the agent, kept on this device: the agent loop (turns, model rounds, tool calls, approvals, grants,
step-up, read-back, events, transcript). TypeScript: `@fadenstack/agents` `session.ts`. .NET: `Fadenstack.Agents`
(`ChatSession.cs` and friends).

A turn sends the history the session rule allows, streams the answer, runs the agent's tools under the session's tool mode --
asking the user where the mode says so -- and ends with a typed outcome. Refusals are outcomes; the session goes on.

PARITY: where TypeScript passes an `AbortSignal`, Python cancels the task (PORTING.md section 5):

- `ChatSession.stop()` (and `stop_for_off()`) cancel the task that runs the turn. The turn records itself as cancelled, answers a
  card the person is looking at with no, and ends; the stream the app reads then raises `asyncio.CancelledError` (TypeScript: an
  `AbortError`; `is_cancelled_error` recognises both). An app that leaves the stream early cancels the turn the same way, but
  an async generator is only closed when its owner closes it: use `contextlib.aclosing(session.stream(...))` (or `send`, which
  reads the stream to its end).
- TypeScript's signal stays aborted once it is; a cancelled task does not (a tool or a hook can swallow the `CancelledError`). So
  every turn keeps a sticky "aborted" state (`_Stop`): set by `stop()`, by the reader leaving the stream before its end, and by a
  protected section that absorbed a cancel; read wherever TypeScript reads `signal.aborted`, and at the places where TypeScript
  hands the signal to a call that throws at once on an aborted one (`_throw_if_aborted`). A turn whose state says aborted ends as
  cancelled whatever the code under it did with the `CancelledError`, and never makes another model request or runs another tool.
- What TypeScript never hands the signal to runs to its end here too (`_protected`): every transcript write (so the entries on
  disk and in memory never part), the audit writes, the reads and writes of "Allow always", the answer a stop sends to the
  gateway, and the reporting after the turn. A cancel that arrives meanwhile is absorbed (`Task.uncancel()`, so `asyncio.timeout`
  and `TaskGroup` keep counting) and shows as the turn's aborted state. What TypeScript hands the signal to (hooks, the model's
  stream, the approval handler, the tool, the policy checks, the grants) stays cancellable.
- `stop()` before the turn's task has run only sets the aborted state; the turn raises at its first check point (TypeScript:
  `refreshTools(signal)` throws first) and writes nothing. The stream always ends, and the session is never left running.
- A turn's work that TypeScript races against a signal and a timer (the approval handler's wait, `describe`, the answer sent to
  the gateway) is run under `asyncio.timeout`; the handler that ignores cancellation cannot be raced, a coroutine can.
- The model's stream is closed (`aclose`) when the turn leaves it, however it leaves.
- TypeScript's options objects (`SendOptions`, `HostCommandOptions`) are the keyword-only parameters of `send`, `stream`,
  `invoke_tool` and `stream_tool` (PORTING.md section 3); `signal` is left out of them.
- `console.warn` is a warning of the standard `logging` module (logger `fadenstack.agents.session`).
- Texts that name a TypeScript API name the Python one (`useStepUpHandler` is `use_step_up_handler`).
- Lengths count code points (PORTING.md section 4): the label of a command (200) and the arguments' text of a call the gateway
  holds (8000) are cut to that many characters, never in the middle of one.
- A value TypeScript calls a bad argument (`TypeError`) is `ValueError` here when the value is wrong and `TypeError` when its
  kind is; a refusal TypeScript throws as `Error` is `RuntimeError`.
- TypeScript's `Math.round` rounds a half up; here too (`_js_round`), not to the even number.
- `send()` raises `RuntimeError` for a turn that ended with no result; TypeScript returns `undefined` (`result!`) there. Python
  has no value to give for an `AgentResult` that is missing, and a caller that goes on with None would fail further from the
  cause.
- A rate-limited notice's `retry_after_ms` is written from the `timedelta` the client keeps
  (`FadenstackRateLimitedError.retry_after`), rounded to whole milliseconds; TypeScript writes `notice.retryAfterMs` as it was
  read. The two differ only for a fraction of a millisecond, which the Python client no longer has.
- The approval timeout of a call the gateway holds (`timeoutS`) is a `timedelta` here: a negative value counts as 0 and a value
  beyond a year as a year (TypeScript's `setTimeout` takes any number). A wait of a year is "for as long as it takes".
"""

# ruff: noqa: PLR0915, PLR0917, ASYNC109
# (a port keeps the TypeScript functions whole, and `timeout` is the approval request's own wait)
from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import math
import re
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import TYPE_CHECKING, Final, TypeVar, cast

from fadenstack.agents import chat_removals
from fadenstack.agents.approval_store import StoredApproval, approval_covers
from fadenstack.agents.approvals import (
    DENY_ALL_APPROVALS,
    ApprovalDecision,
    ApprovalHandler,
    ApprovalRequest,
    ApprovalScope,
    PermissionMode,
    clean_reason,
    js_trim,
)
from fadenstack.agents.attachments import MessageAttachment, attachment_data
from fadenstack.agents.audit import (
    AuditDecisions,
    AuditOutcomes,
    AuditRecord,
    AuditScopes,
    arguments_sha256,
)
from fadenstack.agents.backend import TURNED_OFF_TEXT
from fadenstack.agents.commands import command_json, command_schema_hash
from fadenstack.agents.context_builder import (
    ContextBudget,
    ContextBuild,
    ContextBuilder,
    instructions_tokens,
    is_blank,
    tokens,
)
from fadenstack.agents.event_queue import EventQueue
from fadenstack.agents.events import (
    AgentEvent,
    AgentResult,
    ApprovalDecided,
    ApprovalRequested,
    ContextTrimmed,
    GatewayEvent,
    NoticeRaised,
    ReasoningDelta,
    TextDelta,
    ToolCallCompleted,
    ToolCallStarted,
    ToolOutcome,
    TurnCompleted,
    TurnStarted,
)
from fadenstack.agents.grants import (
    AgentGrants,
    GrantCall,
    GrantOffer,
    GrantPlace,
    GrantVerdict,
    cut_reason,
)
from fadenstack.agents.hooks import (
    GO_ON,
    AgentHooks,
    ApprovalOutcome,
    HookOutcome,
    ModelCallHookContext,
    ModelCallHookResult,
    ToolApprovalHookContext,
    ToolApprovalHookResult,
    ToolCallHookContext,
    ToolCallHookResult,
    ToolHookAnswer,
    ToolPolicyDecision,
    frozen_copy,
)
from fadenstack.agents.log import AgentLog
from fadenstack.agents.read_back_guard import watch_read_back
from fadenstack.agents.read_result import READ_RESULT_NAME
from fadenstack.agents.reasoning import ReasoningLevel, reasoning_level_of, reasoning_record
from fadenstack.agents.stages import ToolInvocation, ToolInvoker, ToolServiceCall, ToolStage
from fadenstack.agents.step_up import BypassSignInError
from fadenstack.agents.text_calls import text_call, text_call_note
from fadenstack.agents.tools import (
    FIND_TOOL_NAME,
    AgentTool,
    ToolCallContext,
    ToolServiceKey,
    check_arguments,
)
from fadenstack.agents.transcript import EntryTypes, TranscriptEntry, TurnStatus, new_id
from fadenstack.client import (
    AgentGrant,
    AnswerScope,
    ChatMessage,
    ChatOptions,
    ChatOutcome,
    EndpointContextLengthError,
    EndpointMarking,
    ErrorCodes,
    FadenstackApiError,
    FadenstackError,
    FadenstackEvent,
    FadenstackRateLimitedError,
    FadenstackSignInRequiredError,
    FadenstackStreamError,
    GovernanceNotice,
    HostToolCheck,
    HostToolDecision,
    ReasoningEffort,
    ReceiptNote,
    ToolCall,
    ToolClass,
    ToolDefinition,
    ToolMode,
    Usage,
    conversation_only,
    decide_tool,
    event_kind,
    is_agent_disabled,
    is_images_disabled,
    is_refusal,
    narrowest_mode,
    parse_tool_class,
    parse_tool_mode,
    read_notice,
    receipt_id_of,
    write_log,
)
from fadenstack.client.chat.types import (
    AssistantMessage,
    EndpointMarkingUpdate,
    EventUpdate,
    ReasoningUpdate,
    ReceiptUpdate,
    RefusedUpdate,
    SystemMessage,
    TextUpdate,
    ToolCallsUpdate,
    UsageUpdate,
    UserMessage,
)
from fadenstack.client.logging import LogScope
from fadenstack.client.models import (
    ApprovalDecidedEvent,
    SessionStatsEvent,
    ToolExecutedEvent,
)
from fadenstack.client.models import ApprovalDecision as ReportedApprovalDecision
from fadenstack.client.models import ApprovalScope as ReportedApprovalScope
from fadenstack.client.models import ToolOutcome as ReportedToolOutcome
from fadenstack.client.models import ToolSource as ReportedToolSource
from fadenstack.client.resources.agent import (
    HostToolDecisionKind,
    HostToolOrigin,
    HostToolPhase,
)
from fadenstack.client.tools.tool_modes import ToolModeDecision

if TYPE_CHECKING:
    from fadenstack.agents.agent import FadenstackAgent
    from fadenstack.agents.builder import AgentSettings

__all__ = [
    "BYPASS_ENDED_NOTE",
    "NUDGE_NOTE",
    "ChatSession",
    "GatewayArguments",
    "HostCommandResult",
    "PickedSkill",
    "gateway_arguments",
    "repeated_failure_note",
    "result_text",
    "round_limit_note",
]

T = TypeVar("T")

_LOG: Final = logging.getLogger("fadenstack.agents.session")

_BACKSLASH: Final = chr(92)

_IMAGES_DISABLED_RESULT: Final = "Image generation is turned off in this version (EU AI Act, Article 5). Do not try again."
"""What the model reads when a tool's picture was refused with `images_disabled` (core 0.7.1, EU AI Act Article 5)."""

_IMAGES_DISABLED_NOTE: Final = (
    "Image generation is turned off in this version. From 2 December 2026 the EU AI Act (Article 5) requires safeguards against "
    "generating harmful images, and this version does not have them yet. Image generation will return in a later version, with "
    "those safeguards."
)
"""The owner's note, in English: for a host that shows the notice's `message` as it is (the panel words it in the person's
language)."""

# What JavaScript's `\s` takes for white space (not Python's: U+FEFF is in, U+0085 and U+001C to U+001F are out).
_JS_SPACE: Final = "\t\n\v\f\r " + "".join(
    chr(c) for c in (0xA0, 0x1680, *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000, 0xFEFF)
)
_JS_SPACES: Final = re.compile("[" + re.escape(_JS_SPACE) + "]+")

_COMMAND_NAME: Final = re.compile("[A-Za-z0-9_-]{1,64}", re.ASCII)
_CONTROL_CHARACTERS: Final = re.compile("[" + _BACKSLASH + "x00-" + _BACKSLASH + "x1f" + _BACKSLASH + "x7f]")
_SHA256_TEXT: Final = re.compile("[0-9a-f]{64}")

Data = dict[str, object]


@dataclass(frozen=True, slots=True)
class PickedSkill:
    """A skill the user picked for a message: its slug for the server, its name for the transcript."""

    slug: str
    name: str | None = None


@dataclass(frozen=True, slots=True)
class HostCommandResult:
    """What an explicit user command (`ChatSession.invoke_tool`) ended with."""

    turn_id: str
    """TypeScript: `turnId`."""
    call_id: str
    """TypeScript: `callId`."""
    outcome: ToolOutcome
    result: str | None


def _str(data: object, key: str) -> str | None:
    """`data[key]` when `data` is an object and the member is text; else None."""
    if isinstance(data, Mapping):
        value = cast("Mapping[str, object]", data).get(key)
        return value if isinstance(value, str) else None
    return None


def _member(data: object, key: str) -> object:
    """`data[key]` when `data` is an object; else None."""
    if isinstance(data, Mapping):
        return cast("Mapping[str, object]", data).get(key)
    return None


def _now_ms() -> float:
    """TypeScript: `performance.now()`."""
    return time.perf_counter() * 1000.0


_NOTICE_CODE: Final = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


def _notice_code(code: str | None) -> str | None:
    """A limit's code for its notice, only when it is a plain token. TypeScript: `noticeCode`. .NET:
    `EndpointTransport.SafeCode`."""
    return code if code is not None and _NOTICE_CODE.fullmatch(code) else None


def _js_round(value: float) -> int:
    """TypeScript's `Math.round`: a half goes up."""
    return math.floor(value + 0.5)


def _iso_now() -> str:
    """TypeScript: `new Date().toISOString()`."""
    now = datetime.now(UTC)
    return f"{now.year:04d}-{now:%m-%dT%H:%M:%S}.{now.microsecond // 1000:03d}Z"


def _milliseconds(value: float) -> timedelta:
    return timedelta(milliseconds=value)


@dataclass(frozen=True, slots=True)
class _SessionAccess:
    """What a turn may do to its session that nobody else may: write the transcript, keep what this chat allowed."""

    append: Callable[[str, str | None, Data, str | None], Awaitable[None]]
    approved: set[str]


@dataclass(frozen=True, slots=True)
class _GatewayMark:
    """A call of the agent's own tool the gateway marked (`faden.approval_required` without an approvalId): an admin's "Ask
    first" rule, or the class the gateway holds for the tool, which the session never takes looser than its own; and whether the
    gateway holds it open-world (taken with the tool's own mark: either makes it open-world)."""

    rule: bool
    tool_class: ToolClass | None
    message: str
    open_world: bool = False


def _says_open_world(value: object) -> bool:
    """Whether the gateway's word says it holds the tool open-world (`openWorld: true`; from 0.7.1)."""
    return _member(value, "openWorld") is True


@dataclass(frozen=True, slots=True)
class _Aim:
    """Which call of a round a word of the gateway (`faden.tool_denied`, `faden.approval_required`) is about: the call's index in
    the stream when the gateway gives one, else its id, else (no id) the tool's name."""

    call_id: str
    tool_name: str
    index: int | None


def _aim_of(value: object) -> _Aim:
    index = _member(value, "toolCallIndex")
    whole: int | None = None
    if isinstance(index, int) and not isinstance(index, bool):
        whole = index
    elif isinstance(index, float) and math.isfinite(index) and index.is_integer():
        whole = int(index)
    return _Aim(call_id=_str(value, "toolCallId") or "", tool_name=_str(value, "toolCallName") or "", index=whole)


@dataclass(slots=True)
class _HookState:
    """What the hooks saw of one tool call, so the after-hooks match the before-hooks."""

    called: bool
    decision: ToolPolicyDecision
    tool_class: ToolClass
    notes: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])


@dataclass(frozen=True, slots=True)
class _PlannedCall:
    """A call of a round ready to run: under an id of its own, with what the gateway said of it."""

    call: ToolCall
    denied: bool
    hidden: bool
    mark: _GatewayMark | None


def _merge_marks(a: _GatewayMark, b: _GatewayMark) -> _GatewayMark:
    """Two marks on one call: a rule wins, the stricter class wins, open-world wins."""
    return _GatewayMark(
        rule=a.rule or b.rule,
        tool_class=b.tool_class if a.tool_class is None else _stricter_class(a.tool_class, b.tool_class),
        message=b.message if b.rule and not a.rule else a.message,
        open_world=a.open_world or b.open_world,
    )


_CLASS_RANK: Final[Mapping[ToolClass, int]] = {
    ToolClass.READ: 0,
    ToolClass.WRITE: 1,
    ToolClass.DESTRUCTIVE: 2,
    ToolClass.UNKNOWN: 3,
}


def _stricter_class(own: ToolClass, other: ToolClass | None) -> ToolClass:
    """The stricter of two classes; unclassified when either is."""
    if other is None or other == own:
        return own
    if ToolClass.UNKNOWN in (own, other):
        return ToolClass.UNKNOWN
    return other if _CLASS_RANK[other] > _CLASS_RANK[own] else own


def _asks_every_time(tool_class: ToolClass) -> bool:
    """Destructive and unclassified tools ask every time: never for the chat, never always."""
    return tool_class in (ToolClass.DESTRUCTIVE, ToolClass.UNKNOWN)


class _CommandDenied(Exception):  # noqa: N818
    """A user command that policy or the person refused."""


_CONTEXT_RETRY_SHARE: Final = 0.75
"""The share of the history budget after the model refused a request as too long: once, then for the session (Roo Code's 25%
cut)."""


def _plain_json(value: object) -> object:
    """A JSON value as JavaScript's `JSON.stringify` writes it: a whole number without a fraction, a tuple as a list; raises
    `TypeError` for anything that is not JSON."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return int(value) if value.is_integer() else value
    if isinstance(value, Mapping):
        members = cast("Mapping[object, object]", value)
        out: dict[str, object] = {}
        for key, item in members.items():
            if not isinstance(key, str):
                raise TypeError("Not a JSON value.")
            out[key] = _plain_json(item)
        return out
    if isinstance(value, (list, tuple)):
        return [_plain_json(item) for item in cast("Sequence[object]", value)]
    raise TypeError("Not a JSON value.")


def _json_text(value: object) -> str:
    """`JSON.stringify`: no spaces, characters outside ASCII as they are."""
    return json.dumps(_plain_json(value), ensure_ascii=False, separators=(",", ":"))


def _tool_tokens(tools: Sequence[ToolDefinition] | None) -> int:
    """About how many tokens the tool definitions take: each one's name, description and parameters' schema. .NET:
    `ToolTokens`."""
    total = 0
    for tool in tools or ():
        parameters = tool.parameters.to_wire() if tool.parameters is not None else {}
        total += 8 + tokens(tool.name) + tokens(tool.description) + tokens(_json_text(parameters))
    return total


def _causes(error: BaseException | None) -> list[BaseException]:
    """`error` and the errors it was caused by, at most eight deep."""
    chain: list[BaseException] = []
    current = error
    while current is not None and len(chain) < 8:
        chain.append(current)
        current = current.__cause__
    return chain


def _is_context_overflow(error: BaseException | None) -> bool:
    """The model refused the request as longer than its window: the endpoint's own error, or a server's or a stream's
    `context_length_exceeded` (core 0.7.2), by its code, never its text. The error or its cause chain (depth 8)."""
    for e in _causes(error):
        if isinstance(e, EndpointContextLengthError):
            return True
        if isinstance(e, (FadenstackApiError, FadenstackStreamError)) and e.code == ErrorCodes.CONTEXT_LENGTH_EXCEEDED:
            return True
    return False


def _declined_text(tool: str) -> str:
    """What the model is told when the person said no to one call (sdk 0.3.1-rc.4); the person's reason follows it.
    Model-facing, English, byte-stable."""
    return f"The person declined this call of '{tool}' and it was not run. Do not retry this call unless the person asks for it."


_MAX_GATEWAY_ARGUMENTS_TEXT: Final = 8000
"""The most of a held call's arguments text the card keeps: the gateway's own cap."""


@dataclass(frozen=True, slots=True)
class GatewayArguments:
    """The arguments a held call's card shows (`gateway_arguments`)."""

    arguments: Mapping[str, object]
    shortened: bool


def _no_constant(name: str) -> object:
    raise ValueError(f"Not JSON: {name}")


def _empty_arguments() -> Mapping[str, object]:
    return frozen_copy({})


def gateway_arguments(value: object) -> GatewayArguments:
    """The arguments a held call's card shows, from the event's `arguments` text (core 0.7.1 rc22; capped at 8000 characters
    there and here): the members of the JSON object when the text is complete, else the text as one read-only value, with the
    flag that the card says it is shortened. Nothing from an older gateway or an empty text. .NET:
    `ChatSession.GatewayArguments`. TypeScript: `gatewayArguments`.

    PARITY: the cap counts code points here (TypeScript: UTF-16 units)."""
    none = GatewayArguments(arguments=_empty_arguments(), shortened=False)
    text = _str(value, "arguments")
    if text is None or len(text) == 0:
        return none
    cut = _member(value, "argumentsTruncated") is True
    if len(text) > _MAX_GATEWAY_ARGUMENTS_TEXT:
        text = text[:_MAX_GATEWAY_ARGUMENTS_TEXT]
        cut = True
    if not cut:
        try:
            parsed = json.loads(text, parse_constant=_no_constant)
        except (ValueError, RecursionError):
            parsed = None  # not JSON: shown as the text it is
        if isinstance(parsed, dict):
            return GatewayArguments(arguments=frozen_copy(cast("dict[str, object]", parsed)), shortened=False)
    return GatewayArguments(arguments=frozen_copy({"arguments": text}), shortened=True)


class ChatSession:
    """One conversation with the agent, kept on this device. A turn sends the history the session rule allows, streams the
    answer, runs the agent's tools under the session's tool mode -- asking the user where the mode says so -- and ends with a
    typed outcome. Refusals are outcomes; the session goes on."""

    id: str
    tool_mode: ToolMode
    """The mode the user picked for this session. New sessions start in `ask`. TypeScript: `toolMode`."""
    agent: FadenstackAgent
    approvals: ApprovalHandler | None
    """The handler asked for this session's approvals; the agent's own when not set. A host that gives each chat its own handler
    sets it; one that shares a handler tells the chats apart by `ApprovalRequest.session_id`."""
    read_back_denied: bool
    """Internal. The server's governance took read_result out of a request of this session (faden.tool_denied): no read-back texts
    from then on (rc.4). TypeScript: `readBackDenied`."""
    read_back_reached: bool
    """Internal. The last request of this session that reached the transport carried read_result past every stage (rc.4, the
    Nextcloud kit's finding): only then does the history shorten earlier results to previews and point to it. False until one
    did. TypeScript: `readBackReached`."""

    def __init__(self, agent: FadenstackAgent, id: str, entries: list[TranscriptEntry], tool_mode: ToolMode) -> None:
        self.agent = agent
        self.id = id
        self._entries = entries
        self.tool_mode = tool_mode
        self.approvals = None
        self._reasoning: ReasoningLevel | None = None
        # "Allow for this chat": this object's only, in memory. A session opened again starts asking again.
        self._approved_for_session: set[str] = set()
        self._context = ContextBuilder(agent.settings.history_tokens)
        # The share of the history budget this session uses: 1, or 0.75 once the model refused a request as too long (rc.4).
        self._context_factor = 1.0
        # What the history last left out (said once per change), and whether the fixed parts' size was warned about.
        self._trimmed = (0, 0, 0, False)
        self._fixed_parts_warned = False
        self._running = False
        # The running turn's stop (its aborted state and the task that runs it), while one runs.
        self._stopper: _Stop | None = None
        self._stop_requested = False
        self._stopped_for_off = False
        # The mode before Bypass, to go back to when it ends.
        self._before_bypass: ToolMode | None = None
        self.read_back_denied = False
        self.read_back_reached = False
        # How often the person's chats had been removed when this chat was opened, when it last started over, and when each
        # turn since then began (`chat_removals`).
        self._removals_at_open = self._removals()
        self._removals_seen = self._removals_at_open
        self._removals_at_turn: dict[str, int] = {}

    def _removals(self) -> int:
        return chat_removals.count(self.agent.chats_folder, self.agent.slug)

    def _start_over_after_removal(self) -> None:
        """After "Remove my data" took the chat, its next turn starts it over: what was removed does not go to the model again,
        "for this chat" is forgotten, and what is kept from here on is a chat of its own (GDPR Art. 17). .NET:
        `StartOverAfterRemoval`."""
        removals = self._removals()
        if removals == self._removals_seen:
            return
        self._removals_seen = removals
        self._entries.clear()
        self._approved_for_session.clear()

    @property
    def effective_tool_mode(self) -> ToolMode:
        """The mode turns run in: the user's pick, narrowed by the ceiling the server sets, if any. Bypass only while the server
        holds the conversation's Bypass grant (`start_bypass`): no grant, no Bypass -- it is `auto` (L-59)."""
        mode = narrowest_mode(self.tool_mode, self.agent.ceiling)
        return ToolMode.AUTO if mode == ToolMode.BYPASS and self.bypass is None else mode

    @property
    def bypass(self) -> AgentGrant | None:
        """The conversation's live Bypass grant (the marker shows its time left); None when it is not in Bypass."""
        return self.agent.grants.bypass_for(self.id)

    @property
    def reasoning(self) -> ReasoningLevel:
        """How long the model thinks on the next message. Until it is set, the agent's level (`FadenstackAgent.reasoning`: the
        person's pick, the app's) -- so a new conversation starts from the person's pick. A turn that already started keeps the
        level it started with. A level above the server's maximum shows and sends the maximum."""
        level = self._reasoning
        if level is not None and level != ReasoningLevel.AUTO:
            return reasoning_level_of(self.agent.effort_for(level))
        return level if level is not None else self.agent.reasoning

    @reasoning.setter
    def reasoning(self, level: ReasoningLevel) -> None:
        self._reasoning = level

    @property
    def request_effort(self) -> ReasoningEffort | None:
        """Internal. What a turn started now would send: the session's level, or -- while it follows the agent -- the agent's
        own effort. TypeScript: `requestEffort`."""
        return self.agent.effort_for(self._reasoning) if self._reasoning is not None else self.agent.request_effort

    @property
    def transcript(self) -> Sequence[TranscriptEntry]:
        """The transcript, as kept on this device."""
        return self._entries

    @property
    def history(self) -> list[ChatMessage]:
        """What the next request would carry as history."""
        return self._context.build(self._entries, instructions_tokens(self.agent.settings.instructions))

    @property
    def context_factor(self) -> float:
        """Internal. The share of the history budget this session uses: 1, or 0.75 once the model refused a request as too long
        (rc.4). TypeScript: `contextFactor`."""
        return self._context_factor

    @context_factor.setter
    def context_factor(self, factor: float) -> None:
        self._context_factor = factor

    def build_history(self, budget: ContextBudget) -> ContextBuild:
        """Internal. The history for one request within `budget` (rc.4, compaction part A): see `ContextBuilder.build_within`.
        TypeScript: `buildHistory`."""
        return self._context.build_within(self._entries, budget)

    def trimmed(self, built: ContextBuild, budget: ContextBudget, turn_id: str, emit: Callable[[AgentEvent], None]) -> None:
        """Internal. Tells the app what a request's history left out, when that changed (`context_trimmed`: counts only), and
        logs once when the instructions and tool definitions take more than 30% of the window: then little is left for the
        chat. .NET: `Trimmed`."""
        window = budget.window
        fixed = (budget.instructions_tokens or 0) + (budget.tool_tokens or 0)
        if window is not None and window > 0 and not self._fixed_parts_warned and fixed > window * 0.3:
            self._fixed_parts_warned = True
            write_log(
                self.agent.settings.logger,
                AgentLog.FIXED_PARTS_LARGE,
                {"Tokens": fixed, "Window": window},
                LogScope(conversation_id=self.id, turn_id=turn_id),
            )
        factor = budget.factor if budget.factor is not None else 1
        now = (built.turns_dropped, built.results_cut, built.results_stubbed, factor < 1)
        if now == self._trimmed:
            return
        self._trimmed = now
        emit(ContextTrimmed(turn_id=turn_id, turns_dropped=now[0], results_cut=now[1], results_stubbed=now[2], retried=now[3]))

    @property
    def approved_for_session(self) -> frozenset[str]:
        """Tools the user approved for the rest of this session ("Allow for this chat"), while this object lives."""
        return frozenset(_tool_of_chat_key(key) for key in self._approved_for_session)

    def reset_approvals(self, tool: str | None = None) -> None:
        """Forgets what the user allowed for this chat: every tool, or `tool` only."""
        if tool is None:
            self._approved_for_session.clear()
        else:
            for key in list(self._approved_for_session):
                if _tool_of_chat_key(key) == tool:
                    self._approved_for_session.discard(key)

    @property
    def is_running(self) -> bool:
        return self._running

    def stop(self) -> bool:
        """Stops the running turn the way the chat's own Stop button does: the turn ends as stopped (its task is cancelled, so
        its stream raises `asyncio.CancelledError`, and the transcript says `cancelled`), a tool call waiting for the person's
        answer is answered no, and no further tool call of the turn runs. Returns whether a turn was running. .NET:
        `ChatSession.Stop()`."""
        stopper = self._stopper
        if stopper is None or stopper.aborted:  # TypeScript: `!stopper || stopper.signal.aborted`
            return False
        self._stop_requested = True
        stopper.abort()
        return True

    @property
    def stop_requested(self) -> bool:
        """Internal. Whether the running turn was stopped by `stop()`: its pending approval is answered no. TypeScript:
        `stopRequested`."""
        return self._stop_requested

    @property
    def stopped_for_off(self) -> bool:
        """Internal. Whether the running turn was stopped because the organisation turned the agent off: it ends with that
        sentence, not as stopped. TypeScript: `stoppedForOff`."""
        return self._stopped_for_off

    def stop_for_off(self) -> bool:
        """Internal. The off-switch stops the running turn: `stop()`, and the turn ends with outcome `agent_disabled`. .NET:
        `StopForOff`. TypeScript: `stopForOff`."""
        self._stopped_for_off = True
        return self.stop()

    def end_chat_approvals(self) -> int:
        """Internal. How many tools the person allowed for this chat (what `reset_approvals` forgets), and forgets them: for
        "Stop everything". What the person allowed always stays. .NET: `EndChatApprovals`. TypeScript: `endChatApprovals`."""
        number = len(self._approved_for_session)
        self._approved_for_session.clear()
        return number

    async def offer_work(self, places: Sequence[GrantPlace], reason: str | None = None) -> AgentGrant | None:
        """Asks the person to let the agent work alongside them in this chat: read and write in
        `places`, for a while, without asking -- never for anything destructive, unclassified, or an admin's "Ask first" rule.
        The card is drawn by the app's grant handler (`use_grant_handler`); the person may remove places and picks the time.
        Returns the grant the server confirmed, or None: declined, not offered (no grants on the server, the agent does not
        offer them, no handler), or no place left. A refusal by the server is raised: no answer, no grant (L-59)."""
        grants = self.agent.grants
        handler = self.agent.grant_handler
        settings = grants.settings
        if handler is None or not grants.offers("grant") or len(places) == 0 or len(grants.choices) == 0 or settings is None:
            return None
        choices = grants.choices
        answer = await handler.request_grant(
            GrantOffer(
                places=places,
                classes=settings.grant_classes,
                durations=choices,
                preselected=AgentGrants.PRESELECTED if AgentGrants.PRESELECTED in choices else choices[-1],
                reason=reason,
                conversation_id=self.id,
            )
        )
        kept = [p for p in answer.places if any(AgentGrants.same_place(p, q) for q in places)]
        if not answer.allowed or len(kept) == 0:
            return None
        return await grants.grant_work(kept, _within(answer.duration, choices), self.id, answer.shown_text)

    async def offer_extension(
        self, grant: AgentGrant, more: timedelta, places: Sequence[GrantPlace] = (), reason: str | None = None
    ) -> AgentGrant | None:
        """Asks the person to extend a running grant -- `more` time, and for a stretch of work the new `places` -- on the same
        card, showing only the difference. The server keeps the grant within the agent's longest grant
        from when it was made; past that it refuses, and a new grant needs the full card. A Bypass grant is never extended: it
        runs for the time its confirmation said, and more time is a new Bypass with the confirmation again (L-58). Returns the
        extended grant, or None when the person said no or nothing is offered."""
        grants = self.agent.grants
        handler = self.agent.grant_handler
        if handler is None or not grants.available or grant.kind == "bypass":
            return None
        answer = await handler.request_grant(
            GrantOffer(
                places=places,
                classes=grant.scope.classes or [],
                durations=[more],
                preselected=more,
                reason=reason,
                extending=grant,
            )
        )
        if not answer.allowed:
            return None
        kept = [p for p in answer.places if any(AgentGrants.same_place(p, q) for q in places)]
        time_ = min(answer.duration, more) if answer.duration > timedelta(0) else timedelta(0)
        if time_ == timedelta(0) and len(kept) == 0:
            return None
        return await grants.extend(grant.id, time_, kept, answer.shown_text)

    async def start_bypass(self, reason: str | None = None) -> AgentGrant | None:
        """Asks the person to switch approvals off in this conversation for a while (L-58): the app's grant handler draws the
        confirmation (`GrantOffer.bypass`), which says what will no longer be asked, what still asks and what the server
        records, and the person picks the time -- 30 minutes are preselected, else the longest offered -- and may say why. Only
        once the server confirmed the grant does the conversation run in Bypass (L-59); a refusal is raised. An app set to the
        `bypass` permission mode chose it in its own code: no card, the longest time, recorded the same way. `reason` is
        recorded when the person gave none on the card. Returns the grant, or None: not offered (the organisation or the agent
        does not allow it), no handler, or declined. The second sign-in comes after the card's Allow, never before and never on
        the model's word: no tool and no other agent can call this (L-58).

        Raises `BypassSignInError` when the second sign-in did not happen."""
        grants = self.agent.grants
        choices = grants.bypass_choices
        if not self.agent.bypass_offered or len(choices) == 0:
            return None
        duration = choices[-1]
        shown: str | None = None
        if self.agent.permission_mode != PermissionMode.BYPASS:
            handler = self.agent.grant_handler
            if handler is None:
                return None
            bypass_settings = grants.settings.bypass if grants.settings is not None else None
            answer = await handler.request_grant(
                GrantOffer(
                    # 30 min first, as the work card (owner, 2026-11-09); where it is not offered, the longest that is.
                    bypass=True,
                    places=[],
                    classes=[],
                    durations=choices,
                    reason=reason,
                    preselected=AgentGrants.PRESELECTED if AgentGrants.PRESELECTED in choices else choices[-1],
                    evidence=bypass_settings.evidence if bypass_settings is not None else None,
                    conversation_id=self.id,
                )
            )
            if not answer.allowed:
                return None
            duration = _within(answer.duration, choices)
            shown = answer.shown_text
            own = js_trim(answer.reason) if answer.reason is not None else None
            if own:
                reason = cut_reason(own)
        elif self.agent.step_up_handler is None:
            # Set in the app's code, but nobody can sign in again for it: no Bypass, the session runs in Auto.
            _LOG.warning("Bypass was not switched on: the app opens no second sign-in (use_step_up_handler).")
            self._run_in_auto_instead()
            return None
        # The second sign-in comes after the card's Allow, never before and never on the model's word.
        grant = await grants.grant_bypass(duration, self.id, reason, shown)
        if self.tool_mode != ToolMode.BYPASS:
            self._before_bypass = self.tool_mode
            self.tool_mode = ToolMode.BYPASS
        return grant

    async def stop_bypass(self) -> None:
        """Ends Bypass in this conversation: its grant ends from the next call on (a call already running finishes), and the
        conversation goes back to the mode it had before. The marker's Stop."""
        await self._end_bypass_grants()
        if self.tool_mode == ToolMode.BYPASS:
            self.tool_mode = self._before_bypass if self._before_bypass is not None else ToolMode.AUTO
        self._before_bypass = None

    async def _end_bypass_grants(self) -> None:
        for grant in [g for g in self.agent.grants.live if g.kind == "bypass" and g.conversation_id == self.id]:
            await self.agent.grants.revoke(grant.id)

    async def settle_bypass(self) -> None:
        """Internal. Before a turn: a conversation that left Bypass ends its grant (leaving Bypass ends it, L-63); an app set
        to the `bypass` permission mode starts it where the server offers it, never from Read only or Off -- Bypass skips
        questions, it does not show what the mode hides. TypeScript: `settleBypass`."""
        if self.tool_mode != ToolMode.BYPASS and self.bypass is not None:
            await self._end_bypass_grants()
        if (
            self.agent.permission_mode == PermissionMode.BYPASS
            and narrowest_mode(ToolMode.ASK, self.tool_mode) == ToolMode.ASK
            and self.bypass is None
        ):
            # Where Bypass cannot be had -- the server does not offer it, or the app opens no second sign-in -- the session runs
            # in Auto instead (owner, 2026-11-09), as it did before the flow: never above the app's own default.
            if not self.agent.bypass_offered or self.agent.step_up_handler is None:
                self._run_in_auto_instead()
                return
            try:
                await self.start_bypass("PermissionMode.Bypass")
            except BypassSignInError as error:
                # No second sign-in, no Bypass: the turn runs in Auto.
                _LOG.warning("Bypass was not switched on, the turn runs in auto: %s", error)
                self._run_in_auto_instead()

    def _run_in_auto_instead(self) -> None:
        """An app set to the `bypass` permission mode that gets no Bypass (no second sign-in): its session runs in Auto instead
        (owner, 2026-11-09), never above the ceiling and never more than the app's own mode allows."""
        if self.tool_mode == ToolMode.ASK:
            self.tool_mode = narrowest_mode(ToolMode.AUTO, self.agent.settings.default_mode)

    async def report_bypass(self, grant_id: str | None, calls: Sequence[str]) -> None:
        """Internal. After a turn in Bypass: the calls the device ran under its grant go to the gateway, which compares them with
        its own records (L-61). A report that does not arrive is logged; the gateway's record stands on its own. TypeScript:
        `reportBypass`."""
        if grant_id is None:
            return
        try:
            await self.agent.grants.report(grant_id, calls)
        except Exception:
            _LOG.warning("The calls of a turn in Bypass could not be reported to the server.")

    def reopened(self, before: ToolMode | None) -> None:
        """Internal. A session opened again in Bypass (its grant lives): the mode to go back to when it ends."""
        if self.tool_mode == ToolMode.BYPASS:
            self._before_bypass = before

    def last_turn_ran_in_bypass(self) -> bool:
        """Internal. Whether the last turn of the transcript ran in Bypass (its `effective_tool_mode`). TypeScript:
        `lastTurnRanInBypass`."""
        for entry in reversed(self._entries):
            if entry.type == EntryTypes.TURN_START:
                return parse_tool_mode(_str(entry.data, "effective_tool_mode")) == ToolMode.BYPASS
        return False

    async def send(
        self, message: str, *, attachments: Sequence[MessageAttachment] = (), skills: Sequence[PickedSkill] = ()
    ) -> AgentResult:
        """Sends a message and waits for the turn to end. `attachments`: context the user attached (a selection, the page, a
        picture). `skills`: the skills the user picked for this message: every model call of the turn gets them.

        A turn that ended with no result (it raised) raises; one that was stopped raises `asyncio.CancelledError`."""
        result: AgentResult | None = None
        async with contextlib.aclosing(self.stream(message, attachments=attachments, skills=skills)) as events:
            async for event in events:
                if isinstance(event, TurnCompleted):
                    result = event.result
        if result is None:
            raise RuntimeError("The turn did not finish.")
        return result

    async def invoke_tool(
        self, name: str, args: Mapping[str, object], *, origin: str = "user_command", label: str | None = None
    ) -> HostCommandResult:
        """One explicit user command through current central policy, stages and approval; no model request. `origin` is
        `user_command` or `user_history`; `label` is a single-line local display text, never an argument, grant or model
        message."""
        result: HostCommandResult | None = None
        async with contextlib.aclosing(self.stream_tool(name, args, origin=origin, label=label)) as events:
            async for event in events:
                if isinstance(event, ToolCallCompleted):
                    result = HostCommandResult(
                        turn_id=event.turn_id, call_id=event.call_id, outcome=event.outcome, result=event.result
                    )
        if result is None:
            raise RuntimeError("The host command did not finish.")
        return result

    async def stream_tool(
        self, name: str, args: Mapping[str, object], *, origin: str = "user_command", label: str | None = None
    ) -> AsyncGenerator[AgentEvent, None]:
        """Streams an explicit user action using normal SDK events; cancellation also cancels pending approval."""
        if self._running:
            raise RuntimeError("A turn is already running in this session.")
        if _COMMAND_NAME.fullmatch(name) is None:
            raise ValueError("A valid host tool name is required.")
        copied = cast("dict[str, object]", json.loads(command_json(args)))
        if origin not in ("user_command", "user_history"):
            raise ValueError("Invalid command origin.")
        # PARITY: the label's length counts code points (TypeScript: UTF-16 units).
        if label is not None and (not js_trim(label) or len(label) > 200 or _CONTROL_CHARACTERS.search(label) is not None):
            raise ValueError("A command label must be a single line of at most 200 characters.")
        self._running = True
        self._stop_requested = False
        self._stopped_for_off = False
        stop = _Stop()  # TypeScript: the new `AbortController`
        self._stopper = stop
        queue: EventQueue[AgentEvent] = EventQueue()
        access = self._access_of(stop)
        turn = Turn(self, new_id(), queue.push, access, stop)
        shown = js_trim(label) if label is not None else None

        async def job() -> None:
            stop.started = True
            try:
                try:
                    await turn.run_command(name, copied, origin, shown)
                except (Exception, asyncio.CancelledError) as error:
                    queue.end(error)
                else:
                    queue.end()
            finally:
                # TypeScript: `.finally(() => flush())`, whatever the reader did meanwhile.
                await _protected(stop, self.agent.reporter.flush())

        task = asyncio.ensure_future(job())
        stop.task = task
        task.add_done_callback(lambda _: queue.end())  # a task that never ran still ends the stream
        finished = False
        try:
            async for event in queue:
                yield event
            finished = True
        finally:
            if not finished:
                stop.abort()
            try:
                await task
            finally:
                self._stopper = None
                self._running = False

    async def stream(
        self, message: str, *, attachments: Sequence[MessageAttachment] = (), skills: Sequence[PickedSkill] = ()
    ) -> AsyncGenerator[AgentEvent, None]:
        """Sends a message and streams what happens. Leaving the stream early (or cancelling the reader) stops the turn; it is
        recorded as cancelled. Close the generator when you leave it early (`contextlib.aclosing`).

        The turn runs in a task of its own (TypeScript: a promise that starts at once); the events reach the reader through an
        `EventQueue`, in order, and a turn that raised ends the stream with the error after the events before it."""
        if self._running:
            raise RuntimeError("A turn is already running in this session.")
        self._running = True
        self._stop_requested = False
        self._stopped_for_off = False
        stop = _Stop()  # TypeScript: the new `AbortController`
        self._stopper = stop
        queue: EventQueue[AgentEvent] = EventQueue()
        access = self._access_of(stop)
        turn = Turn(self, new_id(), queue.push, access, stop)

        async def report() -> None:
            await self.report_bypass(turn.bypass_grant, turn.bypass_ran)
            await self.agent.reporter.flush()

        async def job() -> None:
            stop.started = True
            try:
                try:
                    await turn.run(message, attachments, skills)
                except (Exception, asyncio.CancelledError) as error:
                    queue.end(error)
                else:
                    queue.end()
            finally:
                # TypeScript reports in the promise's `finally`, after the stream's end was queued, exactly once, whatever the
                # reader did meanwhile: here the turn's own task does it, protected from a cancel.
                await _protected(stop, report())

        task = asyncio.ensure_future(job())
        stop.task = task
        task.add_done_callback(lambda _: queue.end())  # a task that never ran still ends the stream
        finished = False
        try:
            async for event in queue:
                yield event
            finished = True
        finally:
            if not finished:
                stop.abort()
            try:
                await task
            finally:
                self._stopper = None
                self._running = False

    def _access_of(self, stop: _Stop) -> _SessionAccess:
        """What one turn may do to this session: its transcript writes run to their end whatever the turn's task meets. Called
        as the turn begins: a chat that was removed since starts over, and the turn's lines are kept only while no removal
        follows."""
        self._start_over_after_removal()
        began = self._removals()

        async def append(type: str, turn_id: str | None, data: Data, status: str | None) -> None:
            if turn_id is not None:
                self._removals_at_turn.setdefault(turn_id, began)
            await self._append(type, turn_id, data, status, stop)

        return _SessionAccess(append=append, approved=self._approved_for_session)

    async def close(self) -> None:
        """Reports the session's counts (never content) and sends what is left to report."""
        self.agent.reporter.add(
            SessionStatsEvent(
                conversation_id=self.id,
                turns=len([e for e in self._entries if e.type == EntryTypes.TURN_END]),
                compactions=len([e for e in self._entries if e.type == EntryTypes.COMPACTION]),
            )
        )
        await self.agent.flush()

    async def write_start(self) -> None:
        """Internal. TypeScript: `writeStart`."""
        await self._append(
            EntryTypes.SESSION_START,
            None,
            {"agent": self.agent.slug, "agent_version": self.agent.profile.version, "tool_mode": self.tool_mode},
            None,
        )

    @staticmethod
    def last_mode(entries: Sequence[TranscriptEntry]) -> ToolMode | None:
        """The mode a session was last in."""
        for e in reversed(entries):
            if e.type in (EntryTypes.TURN_START, EntryTypes.SESSION_START):
                # Never Bypass: a switch-on never comes back from the transcript (L-58).
                mode = parse_tool_mode(_str(e.data, "tool_mode"))
                if mode is not None and mode != ToolMode.BYPASS:
                    return mode
        return None

    async def record_module_entry(self, type: str, turn_id: str | None, data: Mapping[str, object]) -> None:
        """Internal. An entry a module writes outside a turn's own flow (the mark on a copy): its own type, such as
        `provenance.placed`, into the transcript under the turn it names. TypeScript: `recordModuleEntry`."""
        if type in _CORE_ENTRY_TYPES or _MODULE_ENTRY_TYPE.fullmatch(type) is None:
            raise ValueError(f"A module's transcript entry is its own type, such as 'provenance.placed': not '{type}'.")
        await self._append(type, turn_id, dict(data), None)

    async def _append(
        self, type: str, turn_id: str | None, data: Data, status: str | None = None, stop: _Stop | None = None
    ) -> None:
        """Adds an entry to the transcript and the store. A stopped turn is still recorded: TypeScript never hands the signal to
        the store, so the write runs to its end here whatever the turn's task meets, and the entries on disk and in memory are
        updated together (`_write`)."""
        entry = TranscriptEntry(
            id=new_id(),
            parent_id=self._entries[-1].id if self._entries else None,
            timestamp=_iso_now(),
            type=type,
            turn_id=turn_id,
            status=status,
            data=cast("Data", json.loads(json.dumps(data))),
        )
        await _protected(stop, self._write(entry))

    async def _write(self, entry: TranscriptEntry) -> None:
        # A turn that began before "Remove my data" took the chats is not recorded any more: its question and answer belong to
        # what the person removed. Nor is an entry without a turn until the chat has started over, or one for a turn from
        # before it was opened (OWASP ASVS 5.0 V14.2.7).
        turn = entry.turn_id
        began = self._removals_seen if turn is None else self._removals_at_turn.get(turn, self._removals_at_open)
        await chat_removals.write(
            self.agent.chats_folder,
            self.agent.slug,
            began,
            lambda: self.agent.session_store.append(self.agent.slug, self.id, entry),
        )
        self._entries.append(entry)


_STOP_MESSAGE: Final = "The turn was stopped."


class _Stop:
    """One turn's stop: TypeScript's `AbortController`. `aborted` is sticky, as `signal.aborted` is; the cancelled task is not (a
    tool or a hook can swallow the `CancelledError`), so the turn reads this."""

    __slots__ = ("aborted", "started", "task")

    def __init__(self) -> None:
        self.aborted = False
        self.started = False
        """Whether the turn's task has begun to run: one that has not is never cancelled (it would never end its stream)."""
        self.task: asyncio.Task[None] | None = None

    def abort(self) -> None:
        """`stop.abort()`: the turn is aborted, and its task cancelled once, if it is running. Nothing more the second time."""
        if self.aborted:
            return
        self.aborted = True
        task = self.task
        if self.started and task is not None and not task.done():
            task.cancel(_STOP_MESSAGE)

    def throw_if_aborted(self) -> None:
        """TypeScript: `signal.throwIfAborted()`."""
        if self.aborted:
            raise asyncio.CancelledError(_STOP_MESSAGE)


async def _protected(stop: _Stop | None, awaitable: Awaitable[T]) -> T:
    """Runs `awaitable` to its end even if the task is cancelled meanwhile: a section TypeScript never hands the signal to. A
    cancel that arrives is absorbed (`Task.uncancel()`, so `asyncio.timeout` and `TaskGroup` keep counting) and marks the turn
    aborted: its next check point raises. Without a turn (`stop` is None) the cancel is raised after the section ended."""
    inner = asyncio.ensure_future(awaitable)
    late = False
    while True:
        try:
            result = await asyncio.shield(inner)
        except asyncio.CancelledError:
            if inner.cancelled():
                raise
            if stop is not None:
                stop.aborted = True
                task = asyncio.current_task()
                if task is not None:
                    task.uncancel()
            else:
                late = True
            if not inner.done():
                continue
            result = inner.result()
        if late:
            raise asyncio.CancelledError(_STOP_MESSAGE)
        return result


def _chat_key(tool: str, source: str, server: str | None) -> str:
    """What the person allowed for this chat is kept by the tool's name, source and server (F08 section 4)."""
    return json.dumps([source, server, tool], ensure_ascii=False, separators=(",", ":"))


def _tool_of_chat_key(key: str) -> str:
    return cast("str", json.loads(key)[2])


def _within(picked: timedelta, choices: Sequence[timedelta]) -> timedelta:
    """The longest of `choices` not above `picked`: a card cannot widen the offer."""
    fits = [c for c in choices if c <= picked]
    return max(fits) if fits else choices[0]


_CORE_ENTRY_TYPES: Final = frozenset(
    value for name, value in vars(EntryTypes).items() if not name.startswith("_") and isinstance(value, str)
)
"""The SDK's own entry types, which a module cannot write."""

_MODULE_ENTRY_TYPE: Final = re.compile(r"[a-z][a-z0-9_-]*(\.[a-z0-9_-]+)+")
"""A module's entry type: its name, a dot, what happened (`provenance.placed`)."""


@dataclass(slots=True)
class _AuditNote:
    """What the audit log will say about the call being run: the decision, its scope, and whether the call never got as far as
    running."""

    decision: str
    scope: str | None
    not_run: bool


@dataclass(frozen=True, slots=True)
class _Settled:
    """How a call that needed approval was settled."""

    approved: bool
    timed_out: bool
    """Nobody answered in time."""
    waited_ms: float | None
    """How long the user took; None when nobody was asked."""
    reason: str | None
    """The user's reason for declining."""
    scope: ApprovalScope | None = None
    grant_id: str | None = None
    covered_grant_id: str | None = None


@dataclass(frozen=True, slots=True)
class _PreparedHostPolicy:
    decision: HostToolDecision
    input_json: str
    controls_json: str


@dataclass(frozen=True, slots=True)
class _Coverage:
    id: str
    call: GrantCall


@dataclass(slots=True)
class _Failure:
    failures: int
    round: int


@dataclass(frozen=True, slots=True)
class _Slot:
    call: ToolCall
    model_id: str
    index: int


@dataclass(frozen=True, slots=True)
class _Outcome:
    result: str
    outcome: ToolOutcome
    waited: float


def _principal_json(principal: object) -> str:
    return command_json(asdict(principal)) if principal is not None else "null"  # pyright: ignore[reportArgumentType]


class AgentTurnedOffError(Exception):
    """The turn ends because the agent is off: raised by the turn itself, before a request or a tool call."""

    def __init__(self) -> None:
        super().__init__(TURNED_OFF_TEXT)


def _is_agent_off(error: BaseException | None) -> bool:
    """Whether `error`, or what it was caused by, is the server's `agent_disabled` (or ours, once the agent is off)."""
    return any(isinstance(e, AgentTurnedOffError) for e in _causes(error)) or is_agent_disabled(error)


def _ends_turn(error: BaseException | None) -> bool:
    """Whether `error` must end the turn instead of becoming a tool's error result: the agent is off, or the sign-in is gone (a
    refresh the server refused: signed out, device signed out, grant gone). Nothing of the turn runs after either (ASVS 5.0 V7,
    session ending)."""
    return any(isinstance(e, FadenstackSignInRequiredError) for e in _causes(error)) or _is_agent_off(error)


_IDEMPOTENT_APPROVALS: Final = "approvals.idempotent"
"""The server's feature: a repeated approval answer is taken once (core 0.7.1 rc17)."""


def _unanswered(error: BaseException) -> bool:
    """No word came back: the answer may or may not have been taken. A proxy's 502, 503 or 504, or an error that is not the
    server's word."""
    if isinstance(error, FadenstackApiError):
        return error.status in (502, 503, 504)
    return isinstance(error, FadenstackError)  # unreachable, or no answer within the transport's time


_STOPPED_REASON: Final = "Stopped."
"""What the record and the transcript say of a card a stop answered."""

_DESCRIBE_TIMEOUT: Final = 3.0
"""How long a tool may take (seconds) to say what a call acts on before the card is shown without it."""
_MAX_TARGET_CHARS: Final = 300
"""What the card shows of a target at most (code points)."""


@contextlib.asynccontextmanager
async def _closing(stream: AsyncIterator[T]) -> AsyncGenerator[AsyncIterator[T], None]:
    """`contextlib.aclosing` for a stream that may be any async iterator: the model's stream is closed (`aclose`) when the turn
    leaves it, however it leaves (TypeScript: the `for await` closes the iterator). One without `aclose` is left as it is."""
    if hasattr(stream, "aclose"):
        async with contextlib.aclosing(cast("AsyncGenerator[T, None]", stream)) as closing:
            yield closing
    else:
        yield stream


async def _maybe_await(value: object) -> object:
    if inspect.isawaitable(value):
        return await value
    return value


async def _describe_target(tool: AgentTool, args: Mapping[str, object], stop: _Stop) -> str | None:
    """What the call acts on, as the tool says (one line, clipped), or None: a tool that fails or takes too long only leaves the
    card with the arguments. A stopped turn stops here too."""
    describe = tool.describe
    if describe is None:
        return None
    text: object = None
    try:
        async with asyncio.timeout(_DESCRIBE_TIMEOUT):
            text = await _maybe_await(describe(dict(args)))
    except asyncio.CancelledError:
        raise
    except Exception as error:
        if stop.aborted:
            raise asyncio.CancelledError(_STOP_MESSAGE) from error
        return None
    line = js_trim(_JS_SPACES.sub(" ", text)) if isinstance(text, str) else ""
    if not line:
        return None
    return f"{line[: _MAX_TARGET_CHARS - 1]}{chr(0x2026)}" if len(line) > _MAX_TARGET_CHARS else line


BYPASS_ENDED_NOTE: Final = (
    "Bypass has ended in this conversation: tools ask for the person's approval again, as the conversation's mode says. "
    "You cannot switch Bypass on, and no tool does; only the person can, in the app."
)
"""What the model is told in the first request after a Bypass of its conversation ended (owner, 2026-11-09): it may say so; it can
never switch Bypass on -- only the person can, in the app (L-58)."""

NUDGE_NOTE: Final = "[Note from the app, not from the person: write your answer to the person now, from the results above.]"
"""The note a round is asked again with when it ended with nothing after tool results (rc.4; Cline's and Roo's nudge). .NET:
`NudgeNote`."""


def round_limit_note(rounds: int) -> str:
    """The note the round after the last is asked with (sdk 0.3.1, S-A): no tools, a short account. .NET:
    `ChatSession.RoundLimitNote`. TypeScript: `roundLimitNote`."""
    return (
        f"[Note from the app, not from the person: this turn has reached its limit of {rounds} rounds of tool calls, and no more "
        "tools can be called. "
        "Tell the person briefly what you did, what worked, what failed and what is left to do. Say that something was done only "
        "where a tool result above shows it.]"
    )


def repeated_failure_note(failures: int) -> str:
    """The line a failed call's result gets once the same tool has failed with the same arguments twice or more in the turn (sdk
    0.3.1, S-B). .NET: `ChatSession.RepeatedFailureNote`. TypeScript: `repeatedFailureNote`."""
    return (
        f"[Note from the app: this call has now failed {failures} times with the same arguments. Change the arguments or the "
        "approach; do not send it again unchanged.]"
    )


def _nudges(round_: int, text: str, calls: int, receipts: int, finish: str | None, blocked: bool) -> bool:
    """Whether to ask a round again (planning, 21 Nov): after tool results only (not the turn's first round), and only when it
    ended with a normal stop and nothing of an answer came (no text, no tool call, no receipt, no refusal). A round that used up
    its length or was stopped is not. .NET: `ChatSession.Nudges`."""
    return (
        round_ > 0
        and calls == 0
        and receipts == 0
        and not blocked
        and is_blank(text)
        and finish not in ("length", "content_filter")
    )


def _empty_answer(finish: str | None) -> GovernanceNotice:
    """The notice for a model call that ended with no text and no tool call (`empty_answer`); `length` when the model ran out of
    tokens first, often while thinking. The UI says it in the user's language and offers to try again."""
    if finish == "length":
        return GovernanceNotice(
            outcome="empty_answer",
            stage="output",
            category="length",
            message="The model used up its length before it wrote an answer.",
        )
    return GovernanceNotice(outcome="empty_answer", stage="output", message="The model ended without an answer.")


def _receipt_data(note: ReceiptNote) -> Data:
    """A receipt as the transcript keeps it: its id and whether it was signed, never the receipt."""
    data: Data = {"receipt_id": receipt_id_of(note), "status": note.status}
    if note.status == "unsigned":
        data["reason"] = note.reason
    return data


class _LiveServiceCall:
    """What a service factory gets: the call's fields, and `arguments` as they stand when read (TypeScript: a getter), so a
    service
    made before the tool runs sees the arguments the tool gets."""

    __slots__ = ("_owner", "agent", "call_id", "notice", "record", "session_id", "tool", "tool_class", "turn_id")

    def __init__(self, owner: _CallServices, call: ToolServiceCall) -> None:
        self._owner = owner
        self.tool = call.tool
        self.tool_class = call.tool_class
        self.call_id = call.call_id
        self.session_id = call.session_id
        self.turn_id = call.turn_id
        self.agent = call.agent
        self.record = call.record
        self.notice = call.notice

    @property
    def arguments(self) -> Mapping[str, object]:
        return self._owner.arguments


class _CallServices:
    """One call's services: each made by its module's factory on first use, then the same for the rest of the call. Implements
    `ToolServices`."""

    def __init__(
        self, factories: Mapping[ToolServiceKey[object], Callable[[ToolServiceCall], object]], call: ToolServiceCall
    ) -> None:
        self._factories = factories
        self._made: dict[int, object] = {}
        self.arguments: Mapping[str, object] = call.arguments
        self._call = cast("ToolServiceCall", _LiveServiceCall(self, call))

    def get(self, key: ToolServiceKey[T]) -> T | None:
        if id(key) in self._made:
            return cast("T", self._made[id(key)])
        factory = self._factories.get(cast("ToolServiceKey[object]", key))
        if factory is None:
            return None
        service = factory(self._call)
        self._made[id(key)] = service
        return cast("T", service)

    def ran(self, args: Mapping[str, object]) -> None:
        """The tool is about to run with these arguments."""
        self.arguments = frozen_copy(dict(args))


def result_text(value: object) -> str:
    """A tool's result as the transcript and the tool card keep it: a string as it is, anything else as JSON, nothing as "". The
    model gets `NO_TOOL_RESULT` for nothing (`to_message`). TypeScript: `resultText`."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return _json_text(value)
    except (TypeError, ValueError, RecursionError):
        return str(value)


def _aimed(aim: _Aim, round_: Sequence[_Slot]) -> tuple[list[int], bool]:
    """The places in the round a word of the gateway covers; `by_name` when it could only go by the tool's name."""

    def where(match: Callable[[_Slot], bool]) -> list[int]:
        return [i for i, c in enumerate(round_) if match(c)]

    if aim.index is not None:
        return where(lambda c: c.index == aim.index), False
    if aim.call_id != "":
        same = where(lambda c: c.model_id == aim.call_id)
        if len(same) <= 1:
            return same, False
    return where(lambda c: aim.tool_name in ("", c.call.name)), True


def _wrap(stage: ToolStage, inner: ToolInvoker) -> ToolInvoker:
    async def invoke(invocation: ToolInvocation) -> object:
        return await stage.invoke(invocation, inner)

    return invoke


class Turn:
    """One turn: the loop of model calls and tool runs, and its record."""

    def __init__(
        self, session: ChatSession, id: str, emit: Callable[[AgentEvent], None], access: _SessionAccess, stop: _Stop | None = None
    ) -> None:
        self._session = session
        # TypeScript: the turn's `signal`.
        self._stop = stop if stop is not None else _Stop()
        self._id = id
        self._emit = emit
        self._access = access
        self._notices: list[GovernanceNotice] = []
        # The gateway's words on the round's calls, kept until the round's calls are planned (the call ids may be empty or
        # shared).
        self._denials: list[_Aim] = []
        # The turn's failed calls by tool and arguments hash, for the repeated-failure line (S-B): how many rounds failed, and the
        # last.
        self._failures: dict[str, _Failure] = {}
        self._marks: list[tuple[_Aim, _GatewayMark]] = []
        # Tools the gateway hides in this turn's tool mode (`faden.tool_mode`): refused here too.
        self._hidden: set[str] = set()
        self._grant_used: dict[str, tuple[str, str]] = {}
        # Where the device's copy of grants stood when this round's request went out: its faden.grants keeps what came later.
        self._grants_since = 0
        self._receipts: list[ReceiptNote] = []
        self._text = ""
        self._usage: Usage | None = None
        self._blocked: GovernanceNotice | None = None
        self._tool_denied = False
        self._images_noticed = False
        self._mode = ToolMode.ASK
        self._skills: list[str] = []
        self._command_origin: str | None = None
        self._command_input_json: str | None = None
        # The conversation's Bypass grant as the turn began, the calls of the app's tools it ran without the person's answer
        # (L-61), and whether the conversation's Bypass ended since its last turn (the model is told).
        self._bypass_grant: str | None = None
        self._bypass_ran: list[str] = []
        self._bypass_ended = False
        # What this turn asks the model to think, fixed when it starts: a change of the level applies from the next message.
        self._effort: ReasoningEffort | None = None
        # For the log: when the turn began, how many model calls it made, and what let the tool call in hand through.
        self._began = _now_ms()
        self._rounds = 0
        self._approval_kind: str | None = None
        # What the audit log will say about the call that is running now (calls run one after the other): who or what let it run,
        # or stopped it. Set where the decision is made (_approve, _decide_and_run), written once at the end of the call (_audit).
        self._audit_note = _AuditNote(decision=AuditDecisions.NONE, scope=None, not_run=False)

    @property
    def _scope(self) -> LogScope:
        """The log's scope: the conversation and the turn (.NET `Log.TurnScope`)."""
        return LogScope(conversation_id=self._session.id, turn_id=self._id)

    @property
    def _aborted(self) -> bool:
        """TypeScript: `signal.aborted`. Sticky: it stays true once `stop()` was called, the reader left the stream early, or a
        protected section absorbed a cancel."""
        return self._stop.aborted

    def _throw_if_aborted(self) -> None:
        """TypeScript: `signal.throwIfAborted()`: a cancelled task that carried on (a tool, hook or stream that swallowed the
        `CancelledError`) is stopped here."""
        self._stop.throw_if_aborted()

    def _cancelled(self, error: BaseException) -> bool:
        """Whether `error` ends a turn that was stopped: the turn is aborted (TypeScript: `signal.aborted`, whatever the error
        was), or the error is the cancel itself, which then also marks the turn aborted."""
        if isinstance(error, asyncio.CancelledError):
            self._stop.aborted = True
        return self._stop.aborted

    @staticmethod
    def _stopped(error: BaseException) -> asyncio.CancelledError:
        """What a stopped turn raises (TypeScript: `signal.reason ?? error`): the cancel itself, or a new one for any error."""
        if isinstance(error, asyncio.CancelledError):
            return error
        return asyncio.CancelledError(_STOP_MESSAGE)

    def _protect(self, awaitable: Awaitable[T]) -> Awaitable[T]:
        """A section TypeScript never hands the signal to: it runs to its end whatever the task meets (`_protected`)."""
        return _protected(self._stop, awaitable)

    @property
    def bypass_grant(self) -> str | None:
        """The Bypass grant the turn ran under; None when it did not run in Bypass."""
        return self._bypass_grant

    @property
    def bypass_ran(self) -> Sequence[str]:
        """The calls of the app's own tools the turn ran in Bypass without the person's answer."""
        return self._bypass_ran

    @property
    def _agent(self) -> FadenstackAgent:
        return self._session.agent

    @property
    def _settings(self) -> AgentSettings:
        return self._session.agent.settings

    async def run_command(self, name: str, args: Mapping[str, object], origin: str, label: str | None = None) -> None:
        self._throw_if_aborted()  # TypeScript: `refreshTools(signal)` throws first on an aborted signal: nothing is written
        await self._agent.refresh_tools()
        self._mode = self._session.effective_tool_mode
        self._command_origin = origin
        self._command_input_json = command_json(args)
        user_command: Data = {"name": name, "origin": origin}
        if label:
            user_command["label"] = label
        await self._access.append(EntryTypes.USER_COMMAND, self._id, user_command, None)
        await self._access.append(
            EntryTypes.TURN_START,
            self._id,
            {"tool_mode": self._session.tool_mode, "effective_tool_mode": self._mode, "origin": origin},
            None,
        )
        self._emit(TurnStarted(turn_id=self._id, tool_mode=self._mode))
        try:
            self._throw_if_aborted()  # TypeScript: `signal.throwIfAborted()` (runCommand)
            tool = self._agent.find(name)
            if tool is not None and tool.source != "host":
                raise RuntimeError("Explicit commands are available for host tools only.")
            await self._run_tool(
                _PlannedCall(
                    call=ToolCall(id=new_id(), name=name, arguments_json=command_json(args), arguments=dict(args)),
                    denied=False,
                    hidden=False,
                    mark=None,
                )
            )
            await self._end(TurnStatus.OK, ChatOutcome.TOOL_DENIED if self._tool_denied else ChatOutcome.COMPLETED)
        except (Exception, asyncio.CancelledError) as error:
            if self._cancelled(error):
                await self._end(TurnStatus.CANCELLED, None)
                if isinstance(error, asyncio.CancelledError):
                    raise
                raise self._stopped(error) from error
            await self._end(TurnStatus.ERROR, None)
            raise

    async def run(self, message: str, attachments: Sequence[MessageAttachment], skills: Sequence[PickedSkill]) -> None:
        await asyncio.sleep(0)  # the caller gets the stream before the first request goes out
        self._throw_if_aborted()  # TypeScript: `refreshTools(signal)` throws first on an aborted signal: nothing is written
        await self._agent.refresh_tools()  # tools that changed since the last turn, never inside one
        await self._session.settle_bypass()
        self._mode = self._session.effective_tool_mode
        self._effort = self._session.request_effort
        bypass = self._session.bypass
        self._bypass_grant = bypass.id if self._mode == ToolMode.BYPASS and bypass is not None else None
        # The last turn ran in Bypass and this one does not: the model hears it ended (from the transcript, so an app started
        # again
        # tells it too).
        self._bypass_ended = self._mode != ToolMode.BYPASS and self._session.last_turn_ran_in_bypass()
        self._skills = list(dict.fromkeys(s.slug for s in skills if s.slug))
        user: Data = {"text": message}
        if attachments:
            user["attachments"] = [attachment_data(a) for a in attachments]
        if skills:
            user["skills"] = [{"slug": s.slug, "name": s.name if s.name is not None else s.slug} for s in skills]
        await self._access.append(EntryTypes.USER_MESSAGE, self._id, user, None)
        await self._access.append(
            EntryTypes.TURN_START,
            self._id,
            {
                "tool_mode": self._session.tool_mode,
                "effective_tool_mode": self._mode,
                "reasoning_effort": reasoning_record(self._effort),
            },
            None,
        )
        self._emit(TurnStarted(turn_id=self._id, tool_mode=self._mode))
        write_log(
            self._settings.logger,
            AgentLog.TURN_STARTED,
            {
                "ConversationId": self._session.id,
                "TurnId": self._id,
                "ToolMode": self._mode.value,
                "Attachments": len(attachments),
            },
            self._scope,
        )
        try:
            self._throw_if_off()  # an agent the organisation turned off: no request at all
            for round_ in count():
                self._throw_if_off()
                if round_ == self._settings.max_rounds:
                    if round_ > 0 and self._blocked is None:
                        # An honest end (sdk 0.3.1, S-A): asked once more, without tools, for a short account of what it
                        # did, so the person gets an answer instead of silence.
                        write_log(
                            self._settings.logger,
                            AgentLog.ROUND_LIMIT_ACCOUNT,
                            {"TurnId": self._id, "Rounds": round_},
                            self._scope,
                        )
                        self._throw_if_aborted()  # TypeScript: the closing request's signal throws at once when aborted
                        await self._request(round_, round_limit_note(round_))
                    await self._notice(
                        GovernanceNotice(
                            outcome="round_limit", stage="tool", message=f"Stopped after {round_} rounds of tool calls."
                        )
                    )
                    break
                self._throw_if_aborted()  # TypeScript: `signal.throwIfAborted()` before every model request
                calls = await self._request(round_)
                if self._blocked is not None or len(calls) == 0:
                    break
                for planned in calls:
                    self._throw_if_off()  # one call refused as off or signed out ends the turn: the calls after it never run
                    await self._run_tool(planned)
        except (Exception, asyncio.CancelledError) as error:
            aborted = self._cancelled(error)
            if _is_agent_off(error) or (aborted and self._session.stopped_for_off):
                await self._turned_off()
                return
            if aborted:
                await self._end(TurnStatus.CANCELLED, None)
                if isinstance(error, asyncio.CancelledError):
                    raise
                raise self._stopped(error) from error
            if isinstance(error, FadenstackRateLimitedError):
                await self._notice(
                    GovernanceNotice(
                        outcome="rate_limited",
                        message=str(error),
                        retry_after=error.retry_after,
                        code=_notice_code(error.code),
                    )
                )
                await self._end(TurnStatus.ERROR, ChatOutcome.RATE_LIMITED)
                return
            await self._end(TurnStatus.ERROR, None)
            raise
        if self._blocked is None:
            status = TurnStatus.OK
        elif self._blocked.outcome == "prompt_blocked":
            status = TurnStatus.PROMPT_BLOCKED
        else:
            status = TurnStatus.RESPONSE_BLOCKED
        if status == TurnStatus.PROMPT_BLOCKED:
            outcome = ChatOutcome.PROMPT_BLOCKED
        elif status == TurnStatus.RESPONSE_BLOCKED:
            outcome = ChatOutcome.RESPONSE_BLOCKED
        elif self._tool_denied:
            outcome = ChatOutcome.TOOL_DENIED
        else:
            outcome = ChatOutcome.COMPLETED
        await self._end(status, outcome)

    async def _turned_off(self) -> None:
        # The organisation turned the agent off (agent_disabled, in force at the next request): the turn ends at once, with the
        # fixed sentence and no more requests. A grant the person had is already ended (`mark_turned_off`).
        self._agent.mark_turned_off()
        await self._notice(GovernanceNotice(outcome="agent_disabled", stage="agent", message=TURNED_OFF_TEXT))
        await self._end(TurnStatus.ERROR, ChatOutcome.AGENT_DISABLED)

    def _throw_if_off(self) -> None:
        """The turn ends because the agent is off (`FadenstackAgent.turned_off`): raised before a request or a tool call."""
        if self._agent.turned_off:
            raise AgentTurnedOffError

    def _build_history(self, options: ChatOptions) -> list[ChatMessage]:
        """This request's history within its budget (rc.4, compaction part A): the model's window from the profile, the answer's
        reserve, the instructions and the tool definitions, and the session's share after a refusal. Says what it left out
        (`context_trimmed`) when that changed, and warns once when the fixed parts take more than 30% of the window. .NET:
        `BuildHistory`."""
        # A reasoning effort set, or a model that reasons even when told not to (the endpoint check's thinks_when_off, gpt-oss).
        thinks = (
            self._effort is not None and self._effort != ReasoningEffort.NONE
        ) or self._agent.profile.thinks_when_off is True
        window = self._agent.profile.context_length
        budget = ContextBudget(
            window=window if window is not None and window > 0 else None,
            reply_reserve=options.max_tokens if options.max_tokens is not None else (8_192 if thinks else 4_096),
            instructions_tokens=instructions_tokens(self._settings.instructions),
            tool_tokens=_tool_tokens(options.tools),
            factor=self._session.context_factor,
            # Offered in this request (not denied, not hidden by the tool mode) and carried past the stages before.
            read_back=self._session.read_back_reached and any(t.name == READ_RESULT_NAME for t in (options.tools or ())),
        )
        built = self._session.build_history(budget)
        self._session.trimmed(built, budget, self._id, self._emit)
        history = built.messages
        if self._bypass_ended:
            # Before the person's newest message, every round of this turn: what the model may and may not do now.
            newest = max((i for i, m in enumerate(history) if m.role == "user"), default=-1)
            history.insert(max(0, newest), SystemMessage(role="system", content=BYPASS_ENDED_NOTE))
        return history

    async def _request(self, round_: int, closing: str | None = None) -> list[_PlannedCall]:
        """One model call of the turn and what it answered. With `closing` (the round after the last, S-A) it is asked with that
        note, without tools and in the Off mode, so the gateway offers none either; a call it makes anyway is never run. .NET:
        `RequestAsync`."""
        # The gateway's word on a call holds for its round only: a later call with the same id is judged anew.
        self._grant_used.clear()
        self._marks = []
        self._denials = []
        self._rounds += 1
        requested = _now_ms()
        tools = self._agent.offer(self._mode, self._session) if closing is None else []
        # On every call of the turn, not the first only: the gateway gives a request the skills it names. A standalone agent's
        # instructions (its definition's, then the person's own, D7): set here, above the chat stages, so the stages see them and
        # the history budget counts them (review R2). With a server the gateway adds the agent's.
        options = ChatOptions(
            conversation_id=self._session.id,
            turn_id=self._id,
            tool_mode=self._mode if closing is None else ToolMode.OFF,
            tools=tools if tools else None,
            skills=list(self._skills) if self._skills else None,
            reasoning_effort=self._effort,
            instructions=self._settings.instructions or None,
        )
        text = ""
        finish: str | None = None
        calls: list[ToolCall] = []
        receipts: list[ReceiptNote] = []
        marking: EndpointMarking | None = None
        self._grants_since = self._agent.grants.generation
        hooks = self._agent.hooks
        model_name = self._agent.profile.model
        model_started = _now_ms()
        call_tokens: tuple[int, int] | None = None

        def model_result(outcome: HookOutcome, answer: str | None) -> ModelCallHookResult:
            return ModelCallHookResult(
                agent_name=self._agent.slug,
                session_id=self._session.id,
                turn_id=self._id,
                round=round_ + 1,
                model=model_name,
                outcome=outcome,
                duration=timedelta(milliseconds=_js_round(_now_ms() - model_started)),
                input_tokens=call_tokens[0] if call_tokens is not None else None,
                output_tokens=call_tokens[1] if call_tokens is not None else None,
                tool_call_count=len(calls),
                text=answer,
            )

        # At most two tries: when the model refuses the request as longer than its window before it said anything, the history is
        # built again at 75% of its budget, once, and the session keeps that share (rc.4; Cline's and Roo's cut and retry). And
        # once, when a round after tool results ends with a normal stop and nothing written, it is asked again with a note
        # (`nudged`). A reply that is a tool's arguments written as text is no answer either: it is held back while it streams,
        # and asked again once with what it wrote and a note of its own (`text_call`; the desktop lanes demo, gpt-oss). The
        # closing request goes out with its note as a nudge would, and is never asked again.
        nudged = closing is not None
        holding: bool | None = None  # the round's text: held back (it begins with "{"), streamed, or not decided yet
        called_as_text: str | None = None  # the tool whose arguments the round wrote as text, "" when unsure
        nudge_text: str | None = None
        nudge_note: str | None = closing
        for attempt in count():
            history = self._build_history(options)
            if nudged:
                if nudge_text is not None:
                    # what it wrote, so the note speaks of it
                    history.append(AssistantMessage(role="assistant", content=nudge_text))
                history.append(UserMessage(role="user", content=nudge_note if nudge_note is not None else NUDGE_NOTE))
            holding = None
            called_as_text = None
            model_started = _now_ms()
            await hooks.before_model(
                ModelCallHookContext(
                    agent_name=self._agent.slug,
                    session_id=self._session.id,
                    turn_id=self._id,
                    round=round_ + 1,
                    model=model_name,
                    message_count=len(history),
                    tool_count=len(tools),
                    messages=tuple(history) if hooks.content else None,
                )
            )
            probe = watch_read_back(any(t.name == READ_RESULT_NAME for t in tools))
            try:
                async with _closing(self._settings.chat.stream(history, options)) as updates:
                    async for update in updates:
                        if isinstance(update, TextUpdate):
                            text += update.text
                            # A reply that begins with "{" is held back until it ends: it may be a tool's arguments written as
                            # text.
                            if holding is None and not is_blank(text):
                                holding = js_trim(text).startswith("{")
                                if not holding:
                                    self._emit(TextDelta(turn_id=self._id, text=text))
                            elif holding is False:
                                self._emit(TextDelta(turn_id=self._id, text=update.text))
                        elif isinstance(update, ReasoningUpdate):
                            self._emit(ReasoningDelta(turn_id=self._id, text=update.text))
                        elif isinstance(update, ToolCallsUpdate):
                            calls.extend(update.calls)
                        elif isinstance(update, UsageUpdate):
                            self._add_usage(update.usage)
                            call_tokens = (
                                (call_tokens[0] if call_tokens is not None else 0) + update.usage.prompt_tokens,
                                (call_tokens[1] if call_tokens is not None else 0) + update.usage.completion_tokens,
                            )
                        elif isinstance(update, RefusedUpdate):
                            self._blocked = update.notice
                        elif isinstance(update, EventUpdate):
                            await self._on_gateway_event(update.event)
                        elif isinstance(update, ReceiptUpdate):
                            receipts.append(update.receipt)
                        elif isinstance(update, EndpointMarkingUpdate):
                            marking = update.marking  # a person's own endpoint says what it did about its watermark (F10)
                        else:  # FinishUpdate
                            finish = update.reason
                            if update.reason == "content_filter" and self._blocked is None:
                                self._blocked = GovernanceNotice(
                                    outcome="response_blocked", stage="output", message="The answer was stopped."
                                )
                if holding is True:
                    # A held reply: a tool's arguments written as text (no real call came), or an answer that begins with JSON,
                    # shown now.
                    called_as_text = text_call(text, options.tools) if not calls and self._blocked is None else None
                    if called_as_text is None:
                        self._emit(TextDelta(turn_id=self._id, text=text))
                if (
                    not nudged
                    and self._blocked is None
                    and not self._aborted
                    and (
                        called_as_text is not None
                        or _nudges(round_, text, len(calls), len(receipts), finish, self._blocked is not None)
                    )
                ):
                    # The demo of 21 Nov (gpt-oss in Ollama): after a tool result the model stopped with nothing, though it had
                    # room; or it wrote its next call's arguments as its answer.
                    await hooks.after_model(model_result(HookOutcome.OK, "" if hooks.content else None))
                    nudged = True
                    finish = None
                    if called_as_text is not None:
                        nudge_text = js_trim(text)
                        nudge_note = text_call_note(called_as_text)
                        write_log(self._settings.logger, AgentLog.TEXT_CALL, {"TurnId": self._id, "Round": round_}, self._scope)
                    else:
                        write_log(self._settings.logger, AgentLog.NUDGED, {"TurnId": self._id, "Round": round_}, self._scope)
                    text = ""
                    receipts.clear()  # what marked the discarded reply
                    continue
                break
            except (Exception, asyncio.CancelledError) as error:
                cancelled = self._cancelled(error)
                await hooks.after_model(model_result(HookOutcome.CANCELLED if cancelled else HookOutcome.ERROR, None))
                if attempt == 0 and text == "" and not calls and not receipts and not cancelled and _is_context_overflow(error):
                    self._session.context_factor = _CONTEXT_RETRY_SHARE
                    write_log(self._settings.logger, AgentLog.CONTEXT_RETRIED, {"TurnId": self._id, "Round": round_}, self._scope)
                    continue
                raise
            finally:
                if probe.reached is not None:
                    self._session.read_back_reached = probe.reached  # what the next request may point to
        await hooks.after_model(
            model_result(HookOutcome.DENIED if self._blocked is not None else HookOutcome.OK, text if hooks.content else None)
        )
        if self._blocked is not None or closing is not None:
            calls.clear()  # a refused answer's tool calls never run, nor those of the closing request
        if called_as_text is not None:
            text = ""  # asked again and a call written as text again: no answer, never kept as one
            receipts.clear()
        planned = self._plan(calls, round_)
        write_log(
            self._settings.logger,
            AgentLog.MODEL_REQUEST,
            {
                "TurnId": self._id,
                "Round": round_,
                "ToolCalls": len(planned),
                "DurationMs": _js_round(_now_ms() - requested),
            },
            self._scope,
        )
        self._text += text
        self._receipts.extend(receipts)
        if text or calls:
            data: Data = {
                "text": text,
                "tool_calls": [
                    {"id": p.call.id, "name": p.call.name, "arguments": p.call.arguments_json or "{}"} for p in planned
                ],
                "origin": "model",
            }
            # What made the answer, by the receipts' ids: never more of them than that.
            if receipts:
                data["receipts"] = [_receipt_data(r) for r in receipts]
            # Without a server: the endpoint's text watermark for this answer, as far as anyone can tell (F10): the connection's
            # status, whether the request asked for it, the server's word (when it gave one), and deterministic sampling.
            if marking is not None:
                shown: Data = {}
                watermark = self._agent.endpoint_watermark
                if watermark is not None:
                    shown["status"] = watermark.status.value
                shown["requested"] = marking.requested
                if marking.confirmed is not None:
                    shown["confirmed"] = marking.confirmed
                shown["deterministic"] = marking.deterministic
                data["endpoint_marking"] = shown
            await self._access.append(EntryTypes.ASSISTANT_MESSAGE, self._id, data, None)
        if self._blocked is not None:
            await self._notice(self._blocked)
        # A model that thought and then wrote nothing would leave the user with nothing at all on screen. Counts only in the log.
        elif not calls and is_blank(text) and not self._aborted:
            write_log(
                self._settings.logger,
                AgentLog.EMPTY_ANSWER,
                {
                    "TurnId": self._id,
                    "Round": round_,
                    "Finish": "text_call" if called_as_text is not None else (finish if finish is not None else "none"),
                    "PromptTokens": call_tokens[0] if call_tokens is not None else 0,
                    "CompletionTokens": call_tokens[1] if call_tokens is not None else 0,
                    "Nudged": nudged,
                },
                self._scope,
            )
            # The closing request (S-A) gets no notice of its own: the round_limit notice after it says how the turn ended.
            if closing is None:
                await self._notice(
                    GovernanceNotice(
                        outcome="empty_answer",
                        stage="output",
                        category="text_call",
                        message="The model wrote a tool's arguments as text instead of an answer.",
                    )
                    if called_as_text is not None
                    else _empty_answer(finish)
                )
        return planned

    def _plan(self, calls: Sequence[ToolCall], round_: int) -> list[_PlannedCall]:
        """The round's calls, each under an id of its own and with the gateway's word on it. A call with no id, or an id another
        call of the round has, gets `fs-{turn}-{round}-{index}`. A word that cannot tell calls apart (no id, or one id on several
        calls) covers every call of its tool: a refusal is never lost, and a mark asks (.NET `ChatSession.Plan`)."""
        model = [_Slot(call=c, model_id=c.id, index=c.index if c.index is not None else i) for i, c in enumerate(calls)]
        denied = [False] * len(model)
        marks: list[_GatewayMark | None] = [None] * len(model)
        for aim in self._denials:
            for i in _aimed(aim, model)[0]:
                denied[i] = True
        for aim, mark in self._marks:
            places, by_name = _aimed(aim, model)
            for i in places:
                word = replace(mark, rule=True) if by_name else mark
                earlier = marks[i]
                marks[i] = _merge_marks(earlier, word) if earlier is not None else word
        planned: list[_PlannedCall] = []
        for i, c in enumerate(model):
            shared = c.model_id == "" or len([o for o in model if o.model_id == c.model_id]) > 1
            call = replace(c.call, id=f"fs-{self._id}-{round_}-{c.index}") if shared else c.call
            hidden = c.call.name in self._hidden
            planned.append(_PlannedCall(call=call, denied=denied[i] or hidden, hidden=hidden, mark=marks[i]))
        return planned

    async def _on_gateway_event(self, event: FadenstackEvent) -> None:
        value = event.value
        kind = event_kind(event)
        if kind == "faden.grants":
            self._agent.grants.snapshot(value, self._grants_since)
        elif kind == "faden.grant_used":
            call_id, tool_name, grant_id = _str(value, "toolCallId"), _str(value, "toolCallName"), _str(value, "grantId")
            if call_id and tool_name and grant_id:
                self._grant_used[call_id] = (grant_id, tool_name)
        elif kind == "faden.gateway_round":
            await self._keep_round(value)
        elif kind == "faden.approval_required":
            # With an approvalId the gateway runs the tool and waits for the answer; without, the call is one of the agent's own
            # tools, which the session asks about as the gateway says.
            if _str(value, "approvalId"):
                await self._answer_gateway_approval(value)
            else:
                self._mark(value)
        elif kind == "faden.tool_denied":
            # The server's governance took read_result out of the request (core 0.7.2: an admin's rule, a class rule): from the
            # next request on, the session neither offers nor names it (rc.4). .NET: the same.
            if _str(value, "toolCallName") == READ_RESULT_NAME:
                self._session.read_back_denied = True
            self._tool_denied = True
            self._denials.append(_aim_of(value))
            message = _str(value, "message")
            denied_name = _str(value, "toolCallName")  # TypeScript `??`: an empty name stays empty
            notice = GovernanceNotice(
                outcome="tool_denied",
                stage="tool",
                message=message
                if message is not None
                else f"'{'A tool' if denied_name is None else denied_name}' is not allowed here.",
                decision_id=_str(value, "decisionId") or None,
            )
            await self._notice(notice)
        elif kind == "faden.governance":
            # A refusal arrives as a `refused` update; any other outcome only informs, and the turn goes on.
            if isinstance(value, Mapping):
                fields = cast("dict[str, object]", value)
                if not is_refusal(_str(fields, "outcome")):
                    await self._notice(read_notice(fields))
        elif kind == "faden.tool_mode":
            self._follow_tool_mode(value)
        elif kind == "TOOL_CALL_START":
            self._emit(
                ToolCallStarted(
                    turn_id=self._id,
                    call_id=_str(event.raw, "toolCallId") or "",
                    name=_str(event.raw, "toolCallName") or "",
                    tool_class=ToolClass.READ,
                    source="gateway",
                    arguments={},
                )
            )
        elif kind == "TOOL_CALL_END":
            took = event.raw.get("durationMs")
            self._emit(
                ToolCallCompleted(
                    turn_id=self._id,
                    call_id=_str(event.raw, "toolCallId") or "",
                    name=_str(event.raw, "toolCallName") or "",
                    source="gateway",
                    outcome=ToolOutcome.ERROR if event.raw.get("error") is True else ToolOutcome.OK,
                    result=None,
                    duration=_milliseconds(took if isinstance(took, (int, float)) and not isinstance(took, bool) else 0),
                )
            )
        self._emit(GatewayEvent(turn_id=self._id, event=event))

    async def _keep_round(self, value: object) -> None:
        """The gateway's own tool round, kept so the model still knows what it searched."""
        messages = _member(value, "messages")
        if not isinstance(messages, list):
            return
        names: dict[str, str] = {}
        for m in cast("list[object]", messages):
            role = _str(m, "role")
            if role == "assistant":
                raw_calls = _member(m, "tool_calls")
                kept: list[Data] = []
                for c in cast("list[object]", raw_calls) if isinstance(raw_calls, list) else []:
                    call_id = _str(c, "id") or ""
                    name = _str(_member(c, "function"), "name") or ""
                    names[call_id] = name
                    given = _str(_member(c, "function"), "arguments")  # TypeScript `??`: an empty text stays empty
                    kept.append({"id": call_id, "name": name, "arguments": "{}" if given is None else given})
                await self._access.append(
                    EntryTypes.ASSISTANT_MESSAGE,
                    self._id,
                    {"text": _str(m, "content") or "", "tool_calls": kept, "origin": "gateway"},
                    None,
                )
            elif role == "tool":
                call_id = _str(m, "tool_call_id") or ""
                await self._access.append(
                    EntryTypes.TOOL_COMPLETE,
                    self._id,
                    {
                        "call_id": call_id,
                        "name": names.get(call_id),
                        "source": "gateway",
                        "result": _str(m, "content") or "",
                        "origin": "gateway",
                    },
                    None,
                )

    async def _answer_gateway_approval(self, value: object) -> None:
        """A gateway tool held for the user: ask, and answer the gateway while it waits. Bypass never answers here: the gateway
        runs the tool, and only the server may skip its question.

        PARITY: the wait for the person is a `timedelta` here: the gateway's `timeoutS` below 0 counts as 0 and one beyond a year
        as a year (TypeScript's timer takes any number); a year is "for as long as it takes"."""
        approval_id = _str(value, "approvalId")
        if not approval_id:
            return
        # From core 0.7.1 rc22 the event of a call the gateway holds carries `arguments` (the text, cut at 8000 characters),
        # `argumentsTruncated` (only when it was cut) and `argumentsSha256` (of the whole text). The entry takes the gateway's
        # hash; else the hash of the text when it was not cut; else none (a cut text without a hash, or an older gateway). The
        # answer carries no hash: the server records its own.
        given = _str(value, "argumentsSha256")
        text = _str(value, "arguments")
        cut = _member(value, "argumentsTruncated") is True
        if given is not None and _SHA256_TEXT.fullmatch(given) is not None:
            digest: str | None = given
        elif text is not None and not cut:
            digest = arguments_sha256(text)
        else:
            digest = None
        shown = gateway_arguments(value)
        request = ApprovalRequest(
            call_id=_str(value, "toolCallId") or "",
            tool_name=_str(value, "toolCallName") or "",
            tool_class=parse_tool_class(_str(value, "toolClass")),
            source="gateway",
            reason=_str(value, "message") or "",
            arguments=shown.arguments,
            arguments_shortened=True if shown.shortened else None,
            arguments_sha256=digest,
            open_world=True if _says_open_world(value) else None,
        )
        note = _AuditNote(decision=AuditDecisions.NONE, scope=None, not_run=False)
        self._audit_note = note
        timeout_s = _member(value, "timeoutS")
        # A gateway that does not say whether a rule asks is taken as one: it asks every time.
        rule = _member(value, "rule") is not False
        if isinstance(timeout_s, (int, float)) and not isinstance(timeout_s, bool):
            timeout = timedelta(seconds=max(0.0, min(float(timeout_s), 365 * 86400.0)))
        else:
            timeout = timedelta(minutes=5)
        try:
            settled = await self._approve(request, rule, timeout, None, False, True)
        except (Exception, asyncio.CancelledError) as error:
            if self._cancelled(error) and self._session.stop_requested:
                await self._decline_stopped(approval_id)
            raise
        # The gateway runs the tool: an approved call is recorded as released to it, a refused or unanswered one as it stands.
        note.not_run = settled.timed_out
        await self._audit(request.tool_name, request.tool_class, "gateway", None, digest, "ok" if settled.approved else "denied")
        if settled.timed_out:
            return  # the gateway expires it on its own
        if settled.scope == ApprovalScope.CHAT:
            scope = AnswerScope.CHAT
        elif settled.scope == ApprovalScope.ALWAYS:
            scope = AnswerScope.ALWAYS
        else:
            scope = AnswerScope.ONCE
        await self._answer_gateway(approval_id, settled.approved, scope, None)
        if not settled.approved:
            self._tool_denied = True

    async def _decline_stopped(self, approval_id: str) -> None:
        """A stop while the gateway holds a call for the person: it is told no, once, best effort (it expires the call on its own
        otherwise)."""
        if self._agent.turned_off:
            return  # the server ended it with the switch

        async def answer() -> None:
            async with asyncio.timeout(self._agent.approval_answer_timeout.total_seconds()):
                await self._agent.backend.answer_approval(approval_id, False, AnswerScope.ONCE, None)

        # TypeScript hands this its own timer, not the turn's signal: it runs to its end. A failure: the gateway expires the call
        # on its own.
        with contextlib.suppress(Exception):
            await self._protect(answer())

    async def _answer_gateway(self, approval_id: str, approved: bool, scope: AnswerScope, digest: str | None) -> None:
        """Sends the person's answer to a call the gateway holds: a short wait for it, then once more with the same body when
        nothing came back (no answer in time, the server unreachable, a proxy's 502, 503 or 504), since an answer lost on the way
        leaves the call waiting until the gateway's own timeout (the lost decline, release gate of 14 Nov). A gateway with
        `approvals.idempotent` takes a repeated answer once (core 0.7.1 rc17); an older one answers the repeat of a taken answer
        404, which counts as taken: the stream says which. Any other refusal (409 and the rest) is not retried. .NET:
        `ChatSession.AnswerGatewayAsync`."""
        for attempt in count():
            waiting = asyncio.timeout(self._agent.approval_answer_timeout.total_seconds())
            try:
                async with waiting:
                    await self._agent.backend.answer_approval(approval_id, approved, scope, digest)
                return
            except asyncio.CancelledError:
                raise
            except Exception as error:
                if attempt == 0 and not self._aborted and (waiting.expired() or _unanswered(error)):
                    write_log(
                        self._settings.logger, AgentLog.APPROVAL_ANSWER_RETRIED, {"Kind": type(error).__name__}, self._scope
                    )
                    continue
                # An older gateway: the first try was most likely taken.
                if (
                    attempt == 1
                    and isinstance(error, FadenstackApiError)
                    and error.status == 404
                    and _IDEMPOTENT_APPROVALS not in self._agent.profile.features
                ):
                    return
                raise

    def _mark(self, value: object) -> None:
        """The gateway's word on a call of the agent's own tool, kept until the round's calls are planned."""
        tool_class = _str(value, "toolClass")
        self._marks.append(
            (
                _aim_of(value),
                _GatewayMark(
                    rule=_member(value, "rule") is not False,
                    tool_class=None if tool_class is None else parse_tool_class(tool_class),
                    message=_str(value, "message") or "",
                    open_world=_says_open_world(value),
                ),
            )
        )

    def _follow_tool_mode(self, value: object) -> None:
        """The gateway's tool mode for this turn: the turn's mode is never widened by it, an unknown mode is ignored, and the
        tools it hides are refused here too."""
        effective = parse_tool_mode(_str(value, "effective_tool_mode"))
        if effective is not None:
            self._mode = narrowest_mode(self._mode, effective)
        hidden = _member(value, "hidden")
        if isinstance(hidden, list):
            for name in cast("list[object]", hidden):
                if isinstance(name, str):
                    self._hidden.add(name)

    async def _audit(
        self,
        tool: str,
        tool_class: ToolClass,
        source: str,
        server: str | None,
        digest: str | None,
        outcome: str,
        cancelled: bool = False,
    ) -> None:
        """Writes the call's entry in the person's audit log (8.10): the decision, the scope, the outcome, and the hash of the
        arguments' text -- never the arguments, the result or any text. Never breaks the turn: a log that cannot be written is
        logged by its kind, the call goes on, and the next verify reports the gap (ASVS 5.0 V16). .NET:
        `ChatSession.AuditAsync`."""
        note = self._audit_note
        try:
            # TypeScript hands the audit log no signal: both writes run to their end, also for a stopped turn.
            await self._protect(self._agent.prune_audit_if_due())
            if cancelled:
                audited = AuditOutcomes.CANCELLED
            elif note.not_run or (outcome == "error" and note.decision == AuditDecisions.NONE):
                audited = AuditOutcomes.NOT_RUN
            elif outcome == "ok":
                audited = AuditOutcomes.RAN
            elif outcome == "denied":
                audited = AuditOutcomes.REFUSED
            else:
                audited = AuditOutcomes.FAILED
            await self._protect(
                self._agent.audit.append(
                    AuditRecord(
                        app=self._agent.app_name,
                        agent=self._agent.slug,
                        chat=self._session.id,
                        turn=self._id,
                        tool=tool,
                        class_=tool_class.value,
                        source=source,
                        server=server,
                        decision=note.decision,
                        scope=note.scope,
                        arguments_sha256=digest,
                        outcome=audited,
                    )
                )
            )
        except Exception as error:
            write_log(self._settings.logger, AgentLog.AUDIT_NOT_WRITTEN, {"Kind": type(error).__name__}, self._scope)

    def _audit_scope(self, scope: ApprovalScope | None, grant_id: str | None) -> str | None:
        """The audit scope of an approval's scope: `grant` is a grant for a time (a work or Bypass grant has none)."""
        if scope == ApprovalScope.ONCE:
            return AuditScopes.ONCE
        if scope == ApprovalScope.CHAT:
            return AuditScopes.CHAT
        if scope == ApprovalScope.ALWAYS:
            return AuditScopes.ALWAYS
        if scope == ApprovalScope.GRANT and grant_id is not None:
            found = self._agent.grants.find(grant_id)
            if found is not None and found.kind == "time":
                return AuditScopes.TIME
        return None

    async def _run_tool(self, planned: _PlannedCall) -> None:
        call, mark = planned.call, planned.mark
        self._approval_kind = None
        note = _AuditNote(decision=AuditDecisions.NONE, scope=None, not_run=False)
        self._audit_note = note
        # The model's `function.arguments` text as the stream carried it (a blank one is written back as `{}`); for a person's own
        # command, the canonical command JSON.
        arguments_hash = arguments_sha256(call.arguments_json or "{}")
        tool = self._agent.find(call.name)
        source = tool.source if tool is not None else "host"
        tool_class = (
            _stricter_class(tool.tool_class, mark.tool_class if mark is not None else None)
            if tool is not None
            else ToolClass.UNKNOWN
        )
        args: dict[str, object] = call.arguments if call.arguments is not None else {}
        await self._access.append(
            EntryTypes.TOOL_START,
            self._id,
            {"call_id": call.id, "name": call.name, "source": source, "tool_class": tool_class.value},
            None,
        )
        self._emit(
            ToolCallStarted(
                turn_id=self._id, call_id=call.id, name=call.name, tool_class=tool_class, source=source, arguments=args
            )
        )
        started = _now_ms()
        result: str
        outcome: ToolOutcome
        waited = 0.0
        hook_state = _HookState(called=False, decision=ToolPolicyDecision.RUNS, tool_class=tool_class)
        # Asked once, and only for a call that would run: a tool the scope has not switched on answers instead of running.
        answered = (
            tool.scope.before_call(tool, self._session)
            if tool is not None
            and tool.scope is not None
            and not planned.denied
            and call.arguments_error is None
            and self._command_origin is None
            else None
        )
        if tool is None:
            note.not_run = True
            if self._agent.is_refused_picture_tool(call.name):
                result = _IMAGES_DISABLED_RESULT
            elif self._agent.is_gone(call.name):
                result = f"{call.name} is no longer available."
            else:
                result = f"Tool '{call.name}' does not exist here."
            outcome = ToolOutcome.ERROR
        elif planned.denied:
            # The gateway refused the call: the hooks are told, and cannot change it. The mode hides it (the gateway says so, or
            # the mode does): hidden; any other refusal of the gateway is a rule's.
            hides = (
                planned.hidden or decide_tool(self._mode, tool_class, None, tool.open_world is True) == ToolModeDecision.HIDDEN
            )
            note.decision = AuditDecisions.HIDDEN if hides else AuditDecisions.RULE_DENIED
            await self._before_tool_hooks(hook_state, tool, tool_class, call, args, ToolPolicyDecision.REFUSED)
            if planned.hidden:
                self._tool_denied = True
                await self._notice(
                    GovernanceNotice(
                        outcome="tool_denied",
                        stage="tool",
                        category="mode",
                        message=f"'{call.name}' is not allowed: the gateway hides it in this tool mode.",
                    )
                )
            result, outcome = f"Tool '{call.name}' is not allowed here.", ToolOutcome.DENIED
        elif call.arguments_error is not None:
            note.not_run = True
            result, outcome = f"Error: the arguments are not valid JSON ({call.arguments_error}).", ToolOutcome.ERROR
        elif answered is not None:
            note.not_run = True
            result, outcome = answered, ToolOutcome.OK  # a tool outside the conversation's scope, now switched on
        else:
            try:
                done = await self._decide_and_run(tool, tool_class, mark, call, args, hook_state)
                result, outcome, waited = done.result, done.outcome, done.waited
            except (Exception, asyncio.CancelledError) as error:
                if self._cancelled(error):
                    await self._audit(tool.name, tool_class, source, tool.server, arguments_hash, "error", True)
                    await self._after_tool_hooks(hook_state, tool, call, HookOutcome.CANCELLED, _now_ms() - started, None)
                raise
        # The tool's own time: the user's time on the approval card is reported apart (approval.decided).
        ran = max(0.0, _now_ms() - started - waited)
        if tool is not None:
            if outcome == ToolOutcome.OK:
                hooked = HookOutcome.OK
            elif outcome == ToolOutcome.DENIED:
                hooked = HookOutcome.DENIED
            else:
                hooked = HookOutcome.ERROR
            await self._after_tool_hooks(hook_state, tool, call, hooked, ran, result)
        if outcome == ToolOutcome.ERROR:
            # The same call failing again (S-B): from the second failure on, its result says to change the arguments or the
            # approach. The same call twice in one round counts once: the model had not seen the first failure when it made the
            # second.
            key = f"{call.name}\n{arguments_hash}"
            before = self._failures.get(key) or _Failure(failures=0, round=-1)
            if before.round != self._rounds:
                failures = before.failures + 1
                self._failures[key] = _Failure(failures=failures, round=self._rounds)
                if failures >= 2:
                    result += ("\n" if len(result) > 0 else "") + repeated_failure_note(failures)
                    write_log(
                        self._settings.logger,
                        AgentLog.REPEATED_FAILURE,
                        {"TurnId": self._id, "Tool": tool.name if tool is not None else "(unknown)", "Failures": failures},
                        self._scope,
                    )
        complete: Data = {
            "call_id": call.id,
            "name": call.name,
            "source": source,
            "result": result,
            "outcome": outcome.value,
            "duration_ms": _js_round(ran),
            "origin": "client",
        }
        # A hook's notes (short, bounded), kept here in the device's own transcript and never sent to the server.
        if hook_state.notes:
            complete["notes"] = dict(hook_state.notes)
        await self._access.append(EntryTypes.TOOL_COMPLETE, self._id, complete, None)
        self._emit(
            ToolCallCompleted(
                turn_id=self._id,
                call_id=call.id,
                name=call.name,
                source=source,
                outcome=outcome,
                result=result,
                duration=_milliseconds(ran),
            )
        )
        # A name the model made up is its words, not ours: only the agent's own tools are named in logs.
        write_log(
            self._settings.logger,
            AgentLog.TOOL_CALL,
            {
                "Tool": tool.name if tool is not None else "(unknown)",
                "ToolClass": tool_class.value,
                "Source": source,
                "Outcome": outcome.value,
                "Approval": self._approval_kind if self._approval_kind is not None else "none",
                "DurationMs": _js_round(ran),
            },
            self._scope,
        )
        await self._audit(
            tool.name if tool is not None else "(unknown)",
            tool_class,
            source,
            tool.server if tool is not None else None,
            arguments_hash,
            outcome.value,
        )
        if tool is not None:
            self._agent.reporter.add(
                ToolExecutedEvent(
                    conversation_id=self._session.id,
                    tool=call.name,
                    source=ReportedToolSource.MCP if source == "mcp" else ReportedToolSource.HOST,
                    duration=_milliseconds(ran),
                    outcome=ReportedToolOutcome(outcome.value),
                    server=tool.server,
                    arguments_sha256=arguments_hash if self._agent.sends_arguments_hash else None,
                )
            )

    async def _decide_and_run(
        self,
        tool: AgentTool,
        tool_class: ToolClass,
        mark: _GatewayMark | None,
        call: ToolCall,
        args: dict[str, object],
        hook_state: _HookState,
    ) -> _Outcome:
        """Asks if the mode or an admin's rule says so, then runs the tool; also returns how long the asking took. `tool_class` is
        the stricter of the tool's own and the gateway's."""
        policy: _PreparedHostPolicy | None = None
        # find_tool is the SDK's own search and read_result its own read of this chat's transcript (no app's tool has either
        # name):
        # they run nothing outside, so no server check per call.
        if (
            self._command_origin is None
            and tool.source == "host"
            and tool.name not in (FIND_TOOL_NAME, READ_RESULT_NAME)
            and self._agent.host_tool_policy_checks
        ):
            try:
                self._throw_if_aborted()  # TypeScript: `refreshPolicy(signal)` throws at once on an aborted signal
                await self._agent.refresh_policy()
                input_json = command_json(args)
                decision = await self._agent.backend.check_host_tool(
                    HostToolCheck(
                        name=tool.name,
                        arguments=cast("dict[str, object]", json.loads(input_json)),
                        origin=HostToolOrigin.MODEL_TOOL,
                        call_id=call.id,
                        phase=HostToolPhase.PREPARE,
                        tool_mode=narrowest_mode(self._mode, self._session.effective_tool_mode),
                        schema_sha256=await command_schema_hash(tool.parameters.to_wire()),
                        conversation_id=self._session.id,
                        turn_id=self._id,
                    )
                )
                principal = self._agent.profile.principal
                if principal is None or _principal_json(decision.principal) != _principal_json(principal):
                    raise RuntimeError("The host call's authenticated identity changed.")
                if decision.decision == HostToolDecisionKind.DENY:
                    self._tool_denied = True
                    self._audit_note.decision = AuditDecisions.RULE_DENIED
                    await self._before_tool_hooks(hook_state, tool, tool_class, call, args, ToolPolicyDecision.REFUSED)
                    await self._notice(GovernanceNotice(outcome="tool_denied", stage="tool", message=decision.message))
                    return _Outcome(result=decision.message, outcome=ToolOutcome.DENIED, waited=0)
                policy = _PreparedHostPolicy(
                    decision=decision, input_json=input_json, controls_json=self._approval_controls_json()
                )
                tool_class = _stricter_class(tool_class, decision.tool_class)
                self._mode = narrowest_mode(
                    narrowest_mode(self._mode, self._session.effective_tool_mode), decision.effective_tool_mode
                )
            except asyncio.CancelledError:
                raise
            except Exception as error:
                if self._aborted:
                    raise self._stopped(error) from error
                self._audit_note.not_run = True  # the server's word could not be had: the call did not go on
                if _ends_turn(error):
                    raise  # the sign-in ended or the agent is off: not "an error result" the loop goes on after
                return _Outcome(result=f"Error: {error}", outcome=ToolOutcome.ERROR, waited=0)
        contract = next((e for e in self._agent.profile.host_tool_contract if e.name == tool.name), None)
        contract_approval = contract.approval if contract is not None else None
        # The stricter mark: the tool's own or the gateway's makes the call open-world, which asks below auto (F08 section 4).
        open_world = tool.open_world is True or (mark is not None and mark.open_world)
        decision_kind = decide_tool(self._mode, tool_class, contract_approval, open_world)
        if decision_kind == ToolModeDecision.HIDDEN:
            self._tool_denied = True
            self._audit_note.decision = AuditDecisions.HIDDEN
            await self._before_tool_hooks(hook_state, tool, tool_class, call, args, ToolPolicyDecision.REFUSED)
            why = f"the tool mode is {self._mode.value}"
            await self._notice(
                GovernanceNotice(
                    outcome="tool_denied", stage="tool", category="mode", message=f"'{tool.name}' is not allowed: {why}."
                )
            )
            return _Outcome(result=f"Tool '{tool.name}' is not allowed here: {why}.", outcome=ToolOutcome.DENIED, waited=0)
        invalid = check_arguments(tool.parameters, args)
        if invalid:
            return _Outcome(result=f"Error: {invalid}", outcome=ToolOutcome.ERROR, waited=0)
        waited = 0.0
        rule = (
            (mark is not None and mark.rule)
            or contract_approval == "always"
            or (policy is not None and policy.decision.required_by_rule)
        )
        coverage: _Coverage | None = None
        # In Bypass the device reports what ran without the person's answer, as the gateway records it (L-61): what the mode ran,
        # and what the turn's own Bypass grant settled. A call the person answered is recorded as an answer (L-60); one a time or
        # work grant settled belongs to that grant.
        unanswered = True
        # The hooks speak last, after the policy: a hook can make the call stricter (ask, deny) and nothing else. Its answer is
        # never read as an approval: `rule` only ever goes from false to true here, and a deny returns before the call can run
        # (ASVS 5.0 V8). A hook's ask is a rule of its own whatever the policy said (0.3.1): the person is asked about this very
        # call, and nothing standing answers it (no "for this chat", no "always", no grant).
        hook_asks: tuple[str | None] | None = None
        asks = (
            rule
            or decision_kind == ToolModeDecision.ASK
            or (policy is not None and policy.decision.decision == HostToolDecisionKind.ASK)
        )
        policy_says = ToolPolicyDecision.ASKS if asks else ToolPolicyDecision.RUNS
        if self._command_origin is None:
            hooked = await self._before_tool_hooks(hook_state, tool, tool_class, call, args, policy_says)
            if hooked.deny:
                self._tool_denied = True
                self._audit_note.decision = AuditDecisions.RULE_DENIED
                reason = hooked.reason if hooked.reason is not None else "declined by the app"
                return _Outcome(result=f"'{tool.name}' was declined by the app ({reason}).", outcome=ToolOutcome.DENIED, waited=0)
            if hooked.ask:
                rule = True
                hook_asks = (hooked.reason,)
        if self._command_origin is None and (
            rule
            or decision_kind == ToolModeDecision.ASK
            or (policy is not None and policy.decision.decision == HostToolDecisionKind.ASK)
        ):
            if hook_asks is not None:
                why_asked = hook_asks[0] if hook_asks[0] is not None else f"The app asks before it uses '{tool.name}'."
            elif rule:
                why_asked = mark.message if mark is not None else "This tool requires individual approval."
            elif tool_class == ToolClass.UNKNOWN:
                why_asked = "Nobody has said what this tool does."
            elif open_world and decide_tool(self._mode, tool_class) == ToolModeDecision.RUN:
                why_asked = f"What '{tool.name}' is given leaves the organisation; the tool mode is {self._mode.value}."
            else:
                why_asked = f"'{tool.name}' is {tool_class.value}; the tool mode is {self._mode.value}."
            settled = await self._approve(
                ApprovalRequest(
                    call_id=call.id,
                    tool_name=tool.name,
                    tool_class=tool_class,
                    source=tool.source,
                    reason=why_asked,
                    arguments=args,
                    arguments_sha256=arguments_sha256(call.arguments_json or "{}"),
                    open_world=True if open_world else None,
                    server=tool.server if tool.server else None,
                    read_only_hint=tool.read_only_hint,
                    destructive_hint=tool.destructive_hint,
                ),
                rule,
                None,
                (lambda: _describe_target(tool, args, self._stop)) if tool.describe is not None else None,
                False,
                False,
                (hook_state, hook_asks is not None),
            )
            waited = settled.waited_ms if settled.waited_ms is not None else 0.0
            unanswered = (
                settled.scope == ApprovalScope.GRANT and settled.grant_id is not None and settled.grant_id == self._bypass_grant
            )
            if settled.covered_grant_id:
                coverage = _Coverage(
                    id=settled.covered_grant_id,
                    call=self._grant_call(call.id, tool.name, tool_class, args, rule),
                )
            if not settled.approved:
                self._tool_denied = True
                # The reason is the person's own text (F08 section 3): not fenced as untrusted data, but cut and cleaned.
                declined = clean_reason(settled.reason)
                return _Outcome(
                    result=f"{_declined_text(tool.name)}{f' Their reason: {declined}' if declined else ''}",
                    outcome=ToolOutcome.DENIED,
                    waited=waited,
                )
        # Nothing asked and nothing stood in the way: the server's rule said run, or the tool mode did.
        if self._audit_note.decision == AuditDecisions.NONE:
            self._audit_note.decision = (
                AuditDecisions.RULE_ALLOWED
                if policy is not None and policy.decision.decision == HostToolDecisionKind.RUN
                else AuditDecisions.MODE
            )
        try:
            services = self._services(tool, tool_class, call.id, args)
            invocation = ToolInvocation(
                tool=tool,
                arguments=dict(args),
                tool_class=tool_class,
                context=ToolCallContext(
                    call_id=call.id,
                    session_id=self._session.id,
                    turn_id=self._id,
                    services=services,
                    session=self._session,
                ),
                # as the hooks and the card get it, before a stage changes the arguments
                arguments_sha256=arguments_sha256(call.arguments_json or "{}"),
            )
            if self._bypass_grant is not None and unanswered:
                self._bypass_ran.append(call.id)  # it runs: the device reports it, whatever it returns
            value = await self._invoker(services, policy, coverage)(invocation)
            return _Outcome(result=result_text(value), outcome=ToolOutcome.OK, waited=waited)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if self._aborted:
                raise self._stopped(error) from error
            if _ends_turn(error):
                raise  # as at the check above
            if isinstance(error, _CommandDenied):
                return _Outcome(result=str(error), outcome=ToolOutcome.DENIED, waited=waited)
            if is_images_disabled(error):
                # The server turned image generation off (core 0.7.1): the model is told in English and not to retry, the person
                # gets the owner's note once per turn (the panel words it in their language), and the picture tools go from the
                # next round.
                self._agent.mark_images_refused()
                if not self._images_noticed:
                    self._images_noticed = True
                    await self._notice(
                        GovernanceNotice(
                            outcome="images_disabled", stage="tool", category="images", message=_IMAGES_DISABLED_NOTE
                        )
                    )
                return _Outcome(result=_IMAGES_DISABLED_RESULT, outcome=ToolOutcome.ERROR, waited=waited)
            return _Outcome(result=f"Error: {error}", outcome=ToolOutcome.ERROR, waited=waited)

    async def _before_tool_hooks(
        self,
        state: _HookState,
        tool: AgentTool,
        tool_class: ToolClass,
        call: ToolCall,
        args: Mapping[str, object],
        decision: ToolPolicyDecision,
    ) -> ToolHookAnswer:
        """Tells the before-tool hooks about a call, after the policy decided. For a call the policy refused the hooks only watch:
        their answers are dropped (`HookRunner.before_tool`). A person's own command is not hooked."""
        hooks = self._agent.hooks
        if not hooks.any or self._command_origin is not None:
            return GO_ON
        state.called = True
        state.decision = decision
        state.tool_class = tool_class
        answer = await hooks.before_tool(
            ToolCallHookContext(
                agent_name=self._agent.slug,
                session_id=self._session.id,
                turn_id=self._id,
                tool_name=tool.name,
                source=tool.source,
                server=tool.server,
                tool_class=tool_class,
                call_id=call.id,
                arguments=frozen_copy(args),
                arguments_sha256=arguments_sha256(call.arguments_json or "{}"),
                decision=decision,
            ),
            decision != ToolPolicyDecision.REFUSED,
        )
        state.notes.extend(answer.notes)
        return answer

    async def _after_tool_hooks(
        self,
        state: _HookState,
        tool: AgentTool,
        call: ToolCall,
        outcome: HookOutcome,
        duration_ms: float,
        result: str | None,
    ) -> None:
        if not state.called:
            return
        await self._agent.hooks.after_tool(
            ToolCallHookResult(
                agent_name=self._agent.slug,
                session_id=self._session.id,
                turn_id=self._id,
                tool_name=tool.name,
                source=tool.source,
                server=tool.server,
                tool_class=state.tool_class,
                call_id=call.id,
                decision=state.decision,
                outcome=outcome,
                duration=timedelta(milliseconds=_js_round(duration_ms)),
                result_text=result if tool.source == "host" else None,
            )
        )

    def _services(self, tool: AgentTool, tool_class: ToolClass, call_id: str, args: Mapping[str, object]) -> _CallServices:
        """The services modules give this call, each made on first use."""
        append = self._access.append
        turn_id = self._id

        async def record(type: str, data: Mapping[str, object]) -> None:
            if type in _CORE_ENTRY_TYPES or _MODULE_ENTRY_TYPE.fullmatch(type) is None:
                raise ValueError(f"A module's transcript entry is its own type, such as 'provenance.placed': not '{type}'.")
            await append(type, turn_id, dict(data), None)

        return _CallServices(
            self._settings.tool_services,
            ToolServiceCall(
                tool=tool,
                tool_class=tool_class,
                arguments=frozen_copy(dict(args)),
                call_id=call_id,
                session_id=self._session.id,
                turn_id=turn_id,
                agent=self._agent.context,
                record=record,
                notice=self._notice,
            ),
        )

    def _invoker(
        self, services: _CallServices, policy: _PreparedHostPolicy | None = None, coverage: _Coverage | None = None
    ) -> ToolInvoker:
        async def base(i: ToolInvocation) -> object:
            if self._command_origin is not None:
                return await self._invoke_command(i, lambda: services.ran(i.arguments))
            # PARITY: TypeScript hands `grants.covers`, the dispatch check and the tool the turn's signal, and one that honours an
            # aborted signal throws at once. A Python tool has no signal, so a stopped turn does not call it at all.
            self._throw_if_aborted()
            if coverage is not None and not await self._agent.grants.covers(
                coverage.id, replace(coverage.call, arguments=i.arguments), True
            ):
                raise RuntimeError("The server-held grant changed or no longer covers this call. Review a new call.")
            if policy is not None:
                await self._check_host_dispatch(i, policy)
            services.ran(i.arguments)  # the arguments the tool gets, after the stages that change them
            return await _maybe_await(i.tool.invoke(i.arguments, i.context))

        invoker: ToolInvoker = base
        stages = self._settings.tool_stages
        for s in range(len(stages) - 1, -1, -1):
            invoker = _wrap(stages[s], invoker)
        return invoker

    def _approval_controls_json(self) -> str:
        profile = self._agent.profile
        return command_json(
            {
                "modes": asdict(profile.tool_modes),
                "approvals": asdict(profile.approvals) if profile.approvals is not None else None,
            }
        )

    async def _check_host_dispatch(self, invocation: ToolInvocation, policy: _PreparedHostPolicy) -> None:
        """No transformed local values are sent to a new cloud endpoint; native proposals retain their own final binding."""
        self._throw_if_aborted()  # TypeScript: `signal.throwIfAborted()` (checkHostDispatch, first line)
        if command_json(invocation.arguments) != policy.input_json:
            raise RuntimeError(
                "Host arguments changed after policy review. Transformed host arguments require a reviewed disclosure contract."
            )
        await self._agent.refresh_policy()
        if self._approval_controls_json() != policy.controls_json:
            raise RuntimeError("Approval limits changed. Review a new host call.")
        checked = await self._agent.backend.check_host_tool(
            HostToolCheck(
                name=invocation.tool.name,
                arguments=cast("dict[str, object]", json.loads(policy.input_json)),
                origin=HostToolOrigin.MODEL_TOOL,
                call_id=invocation.context.call_id,
                phase=HostToolPhase.DISPATCH,
                prepared=policy.decision,
                tool_mode=narrowest_mode(self._mode, self._session.effective_tool_mode),
                schema_sha256=await command_schema_hash(invocation.tool.parameters.to_wire()),
                conversation_id=self._session.id,
                turn_id=self._id,
            )
        )
        before = policy.decision
        if (
            checked.decision == HostToolDecisionKind.DENY
            or checked.profile_stamp != before.profile_stamp
            or checked.arguments_stamp != before.arguments_stamp
            or checked.decision_stamp != before.decision_stamp
            or _principal_json(checked.principal) != _principal_json(before.principal)
            or _principal_json(checked.principal) != _principal_json(self._agent.profile.principal)
        ):
            raise RuntimeError("The host call's identity or central policy changed. Review it again.")
        self._throw_if_aborted()  # TypeScript: `signal.throwIfAborted()` (checkHostDispatch, after the dispatch check)
        if command_json(invocation.arguments) != policy.input_json:
            raise RuntimeError("Host arguments changed after approval.")

    async def _invoke_command(self, invocation: ToolInvocation, dispatching: Callable[[], None]) -> object:
        """The final stage arguments are reviewed, then checked again immediately before the native tool runs."""
        self._throw_if_aborted()  # TypeScript: `signal.throwIfAborted()` (invokeCommand, first line)
        serialized = command_json(invocation.arguments)
        # A transformation such as local PII unmasking must not disclose raw values through a new policy endpoint. Such
        # command/module combinations need their own verified disclosure contract; ordinary chat keeps its existing path.
        if serialized != self._command_input_json:
            raise RuntimeError("Transformed direct-command arguments are not supported. Use the normal governed conversation.")
        args = cast("dict[str, object]", json.loads(serialized))
        invalid = check_arguments(invocation.tool.parameters, args)
        if invalid:
            raise RuntimeError(invalid)
        origin = HostToolOrigin(cast("str", self._command_origin))
        schema_hash = await command_schema_hash(invocation.tool.parameters.to_wire())

        def check(phase: HostToolPhase, prepared: HostToolDecision | None = None) -> HostToolCheck:
            return HostToolCheck(
                name=invocation.tool.name,
                arguments=args,
                tool_mode=self._mode,
                schema_sha256=schema_hash,
                origin=origin,
                conversation_id=self._session.id,
                turn_id=self._id,
                phase=phase,
                prepared=prepared,
            )

        resource = self._agent.backend
        prepared = await resource.check_host_tool(check(HostToolPhase.PREPARE))
        principal = self._agent.profile.principal
        if principal is None or _principal_json(prepared.principal) != _principal_json(principal):
            raise RuntimeError("The command's authenticated identity does not match the active agent profile.")
        tool_class = _stricter_class(invocation.tool_class, prepared.tool_class)
        mode = narrowest_mode(self._mode, prepared.effective_tool_mode)
        decision = decide_tool(mode, tool_class, None, invocation.tool.open_world)
        if prepared.decision == HostToolDecisionKind.DENY or decision == ToolModeDecision.HIDDEN:
            self._tool_denied = True
            self._audit_note.decision = (
                AuditDecisions.HIDDEN
                if decision == ToolModeDecision.HIDDEN and prepared.decision != HostToolDecisionKind.DENY
                else AuditDecisions.RULE_DENIED
            )
            await self._notice(GovernanceNotice(outcome="tool_denied", stage="tool", message=prepared.message))
            raise _CommandDenied(prepared.message)
        if prepared.decision == HostToolDecisionKind.ASK or decision == ToolModeDecision.ASK:
            tool = invocation.tool
            settled = await self._approve(
                ApprovalRequest(
                    call_id=invocation.context.call_id,
                    tool_name=tool.name,
                    tool_class=tool_class,
                    source="host",
                    reason=prepared.message,
                    arguments=frozen_copy(cast("dict[str, object]", json.loads(serialized))),
                    arguments_sha256=arguments_sha256(serialized),
                ),
                prepared.required_by_rule,
                None,
                (lambda: _describe_target(tool, args, self._stop)) if tool.describe is not None else None,
                True,
            )
            if not settled.approved:
                self._tool_denied = True
                raise _CommandDenied(f"The user declined to run '{tool.name}'.")
        if command_json(invocation.arguments) != serialized:
            raise RuntimeError("The command changed after review.")
        if self._audit_note.decision == AuditDecisions.NONE:
            self._audit_note.decision = (
                AuditDecisions.RULE_ALLOWED if prepared.decision == HostToolDecisionKind.RUN else AuditDecisions.MODE
            )
        checked = await resource.check_host_tool(check(HostToolPhase.DISPATCH, prepared))
        if (
            checked.decision == HostToolDecisionKind.DENY
            or checked.profile_stamp != prepared.profile_stamp
            or checked.arguments_stamp != prepared.arguments_stamp
            or checked.decision_stamp != prepared.decision_stamp
            or _principal_json(checked.principal) != _principal_json(prepared.principal)
        ):
            raise RuntimeError("The command's identity or policy changed. Review it again.")
        self._throw_if_aborted()  # TypeScript: `signal.throwIfAborted()` (invokeCommand, before the tool runs)
        if command_json(invocation.arguments) != serialized:
            raise RuntimeError("The command changed after review.")
        dispatching()
        return await _maybe_await(invocation.tool.invoke(cast("dict[str, object]", json.loads(serialized)), invocation.context))

    async def _approve(
        self,
        base: ApprovalRequest,
        rule: bool,
        timeout: timedelta | None,
        target: Callable[[], Awaitable[str | None]] | None = None,
        individual: bool = False,
        gateway_wait: bool = False,
        hooked: tuple[_HookState, bool] | None = None,
    ) -> _Settled:
        """Settles a call that needs approval, first that applies: an admin's rule asks (once only, even in bypass); bypass mode
        approves; a destructive or unclassified tool asks (once only); what the user allowed always, then what they allowed for
        this chat, approves; else the user is asked, and may allow once, for this chat or always. Every outcome goes in the
        transcript and the server's record, with what let the call through. `target` is read only when the user is asked: what
        the call acts on, for the card. `hooked`: the hooks saw the call (their state, and whether a hook asked for this card), so
        they are told when the user is asked (`approval_requested`) and how it was decided (`approval_decided`, exactly once,
        before the call runs)."""
        # Every request names its session and turn: a screen with several chats hands it to the one that owns it.
        base = replace(base, session_id=self._session.id, turn_id=self._id)
        name, tool_class = base.tool_name, base.tool_class
        open_ = not individual and not rule and not _asks_every_time(tool_class)
        approvals = self._agent.profile.approvals

        def allowed(kind: str) -> bool:
            return approvals is None or approvals.standing is None or kind in [str(s) for s in approvals.standing]

        # An open-world call below auto is approved for this conversation at most: "always" and a time grant do not answer it and
        # are not offered (F08 section 4). A grant the server says covers it still does: the grant is the server's.
        chat_only = conversation_only(self._mode, base.open_world)
        chat_allowed = open_ and allowed("chat")
        always_allowed = open_ and not chat_only and allowed("always")
        # A grant the gateway said covers the call (the first line) and the server's current grant holds for it (the second). A
        # destructive or unclassified call only under the conversation's Bypass grant while the turn runs in Bypass; a person's
        # own command, an admin's rule and a tool that asks every time never.
        marked = self._grant_used.get(base.call_id)
        verdict = GrantVerdict(covered=False)
        if (
            not rule
            and not individual
            and marked is not None
            and marked[1] == name
            and (not _asks_every_time(tool_class) or self._mode == ToolMode.BYPASS)
        ):
            verdict = await self._agent.grants.check(
                marked[0], self._grant_call(base.call_id, name, tool_class, base.arguments, rule, gateway_wait)
            )
        if verdict.covered and marked is not None:
            self._audit_note.decision = AuditDecisions.SERVER_GRANT
            self._audit_note.scope = self._audit_scope(ApprovalScope.GRANT, marked[0])
            await self._record(
                base,
                approved=True,
                scope=ApprovalScope.GRANT,
                asked=False,
                rule=rule,
                timed_out=False,
                waited_ms=None,
                grant_id=marked[0],
            )
            return _Settled(
                approved=True,
                scope=ApprovalScope.GRANT,
                grant_id=marked[0],
                covered_grant_id=marked[0],
                timed_out=False,
                waited_ms=None,
                reason=None,
            )
        leads_outside = verdict.leads_outside
        # No standing approval in bypass mode: the app's Bypass is the server's (a second sign-in), never a local yes.
        standing: ApprovalScope | None
        if rule or individual or not open_:
            standing = None
        elif always_allowed and await self._approved_always(name, tool_class, base.source, base.server):
            standing = ApprovalScope.ALWAYS
        elif chat_allowed and _chat_key(name, base.source, base.server) in self._access.approved:
            standing = ApprovalScope.CHAT
        else:
            standing = None
        if standing is not None:
            self._audit_note.decision = AuditDecisions.SAVED_APPROVAL
            self._audit_note.scope = self._audit_scope(standing, None)
            await self._record(base, approved=True, scope=standing, asked=False, rule=rule, timed_out=False, waited_ms=None)
            return _Settled(approved=True, scope=standing, timed_out=False, waited_ms=None, reason=None)
        described = await target() if target is not None else None
        grant_durations: tuple[timedelta, ...] = ()
        if (
            open_
            and not chat_only
            and self._agent.grants.offers("time")
            and tool_class in (ToolClass.READ, ToolClass.WRITE)
            and approvals is not None
            and tool_class.value in [str(c) for c in approvals.grant_classes]
        ):
            grant_durations = tuple(self._agent.grants.choices)
        request = replace(
            base,
            can_allow_for_session=chat_allowed,
            can_allow_always=always_allowed,
            grant_durations=grant_durations if grant_durations else base.grant_durations,
            required_by_rule=True if rule else base.required_by_rule,
            target=described if described else base.target,
            leads_outside=leads_outside if leads_outside is not None else base.leads_outside,
        )
        self._emit(ApprovalRequested(turn_id=self._id, request=request))
        # The hooks that saw the call learn which call the card is for, and how it was decided: exactly once, before the call
        # runs, and "cancelled" when the asking ends without an answer (a stop, a handler that failed). They only watch: nothing
        # they do changes it.
        told: ToolApprovalHookContext | None = None
        if hooked is not None and hooked[0].called:
            told = ToolApprovalHookContext(
                agent_name=self._agent.slug,
                session_id=self._session.id,
                turn_id=self._id,
                tool_name=name,
                source=base.source,
                server=base.server,
                tool_class=tool_class,
                call_id=base.call_id,
                arguments_sha256=base.arguments_sha256 if base.arguments_sha256 is not None else "",
                asked_by_hook=hooked[1],
            )
        outcome = ApprovalOutcome.CANCELLED
        allowed_scope: ApprovalScope | None = None
        reached: list[AgentHooks] = []  # the hooks the card reached: only they are told how it ended
        try:
            if told is not None:
                await self._agent.hooks.approval_requested(told, reached)
            settled = await self._ask(base, request, rule, timeout, grant_durations, chat_allowed, always_allowed, leads_outside)
            outcome = (
                ApprovalOutcome.ALLOWED
                if settled.approved
                else ApprovalOutcome.TIMED_OUT
                if settled.timed_out
                else ApprovalOutcome.DENIED
            )
            allowed_scope = settled.scope
            return settled
        finally:
            if told is not None:
                await self._agent.hooks.approval_decided(
                    ToolApprovalHookResult(
                        agent_name=told.agent_name,
                        session_id=told.session_id,
                        turn_id=told.turn_id,
                        tool_name=told.tool_name,
                        source=told.source,
                        server=told.server,
                        tool_class=told.tool_class,
                        call_id=told.call_id,
                        arguments_sha256=told.arguments_sha256,
                        asked_by_hook=told.asked_by_hook,
                        outcome=outcome,
                        scope=allowed_scope,
                    ),
                    reached,
                )

    async def _ask(
        self,
        base: ApprovalRequest,
        request: ApprovalRequest,
        rule: bool,
        timeout: timedelta | None,
        grant_durations: Sequence[timedelta],
        chat_allowed: bool,
        always_allowed: bool,
        leads_outside: str | None,
    ) -> _Settled:
        """Asks the user (the approval handler) about `request` and settles the answer: what `_approve` does once nothing standing
        answered."""
        name, tool_class = base.tool_name, base.tool_class
        started = _now_ms()
        decision: ApprovalDecision | None = None
        limit = asyncio.timeout(timeout.total_seconds() if timeout is not None else None)
        try:
            # TypeScript races the handler against the signal (`untilAborted`): here the task's cancellation and the timeout end
            # the wait, and a turn stopped before or while the person was asked takes no answer.
            async with limit:
                self._throw_if_aborted()
                decision = await (self._session.approvals or self._settings.approvals).request(request)
                self._throw_if_aborted()
        except (Exception, asyncio.CancelledError) as error:
            if self._cancelled(error):
                if self._session.stop_requested:
                    # "Stop" (the chat's, or Stop everything) while the person was asked: the answer is no, in the transcript and
                    # the record.
                    await self._record(
                        base,
                        approved=False,
                        scope=None,
                        asked=True,
                        rule=rule,
                        timed_out=False,
                        waited_ms=_now_ms() - started,
                        reason=_STOPPED_REASON,
                    )
                    self._emit(
                        ApprovalDecided(turn_id=self._id, request=request, decision=ApprovalDecision.deny(_STOPPED_REASON))
                    )
                if isinstance(error, asyncio.CancelledError):
                    raise
                raise self._stopped(error) from error
            if not limit.expired():
                raise
            decision = None  # the time ran out
        waited_ms = _now_ms() - started
        # What the request offered, and nothing more: a handler cannot widen it.
        scope: ApprovalScope | None
        if decision is None or not decision.approved:
            scope = None
        elif decision.for_time is not None and decision.for_time in grant_durations:
            scope = ApprovalScope.GRANT
        elif decision.always and always_allowed:
            scope = ApprovalScope.ALWAYS
        elif decision.for_session and chat_allowed:
            scope = ApprovalScope.CHAT
        else:
            scope = ApprovalScope.ONCE
        grant_id: str | None = None
        confirmed_minutes: int | None = None
        if scope == ApprovalScope.GRANT and decision is not None and decision.for_time is not None:
            try:
                grant = await self._agent.grants.grant_for_time(name, decision.for_time, None, None)
                grant_id = grant.id
                confirmed_minutes = math.ceil(grant.remaining.total_seconds() / 60)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                if self._aborted:
                    raise self._stopped(error) from error
                if _ends_turn(error):
                    raise
                scope = ApprovalScope.ONCE
                await self._notice(
                    GovernanceNotice(
                        outcome="grant_failed",
                        stage="tool",
                        message=(
                            "A time grant could not be confirmed. This call alone was allowed; inspect active grants before "
                            "requesting another."
                        ),
                    )
                )
        if scope == ApprovalScope.ALWAYS and not await self._keep_always(name, tool_class, base.source, base.server):
            scope = ApprovalScope.ONCE
        if scope == ApprovalScope.CHAT:
            self._access.approved.add(_chat_key(name, base.source, base.server))
        declined = clean_reason(decision.reason) if scope is None and decision is not None else None
        if decision is None:
            self._audit_note.decision = AuditDecisions.ASKED_TIMEOUT
        elif scope is None:
            floor = (self._session.approvals or self._settings.approvals) is DENY_ALL_APPROVALS
            self._audit_note.decision = AuditDecisions.FLOOR if floor else AuditDecisions.ASKED_DENIED
        else:
            self._audit_note.decision = AuditDecisions.ASKED_APPROVED
        self._audit_note.scope = self._audit_scope(scope, grant_id)
        await self._record(
            base,
            approved=scope is not None,
            scope=scope,
            asked=True,
            rule=rule,
            timed_out=decision is None,
            waited_ms=waited_ms,
            reason=declined,
            outside_grant=True if leads_outside is not None else None,
            grant_id=grant_id if grant_id else None,
            grant_minutes=_js_round(decision.for_time.total_seconds() / 60)
            if scope == ApprovalScope.GRANT and decision is not None and decision.for_time is not None
            else None,
            confirmed_minutes=confirmed_minutes,
        )
        if decision is None:
            decided = ApprovalDecision.deny("No answer in time.")
        elif scope == ApprovalScope.ALWAYS:
            decided = ApprovalDecision.approve_always()
        elif scope == ApprovalScope.CHAT:
            decided = ApprovalDecision.approve_for_session()
        elif scope == ApprovalScope.GRANT and confirmed_minutes is not None:
            decided = ApprovalDecision.approve_for(timedelta(minutes=confirmed_minutes))
        elif scope == ApprovalScope.ONCE:
            decided = ApprovalDecision.approve()
        else:
            decided = decision
        self._emit(ApprovalDecided(turn_id=self._id, request=request, decision=decided))
        return _Settled(
            approved=scope is not None,
            scope=scope,
            grant_id=grant_id if grant_id else None,
            timed_out=decision is None,
            waited_ms=waited_ms,
            reason=decision.reason if decision is not None else None,
        )

    def _grant_call(
        self,
        call_id: str,
        tool_name: str,
        tool_class: ToolClass,
        arguments: Mapping[str, object],
        required_by_rule: bool,
        gateway: bool = False,
    ) -> GrantCall:
        return GrantCall(
            call_id=call_id,
            tool_name=tool_name,
            tool_class=tool_class,
            arguments=arguments,
            required_by_rule=required_by_rule,
            conversation_id=self._session.id,
            turn_id=self._id,
            in_bypass=self._mode == ToolMode.BYPASS,
            gateway=gateway,
        )

    async def _record(
        self,
        request: ApprovalRequest,
        *,
        approved: bool,
        scope: ApprovalScope | None,
        asked: bool,
        rule: bool,
        timed_out: bool,
        waited_ms: float | None,
        grant_id: str | None = None,
        grant_minutes: int | None = None,
        confirmed_minutes: int | None = None,
        outside_grant: bool | None = None,
        reason: str | None = None,
    ) -> None:
        """The approval's transcript entry, and the server's record of it (names only)."""
        data: Data = {
            "call_id": request.call_id,
            "name": request.tool_name,
            "source": request.source,
            "tool_class": request.tool_class.value,  # so a reopened chat's card says what the tool does
        }
        if request.server:
            data["server"] = request.server  # a local MCP server's name, for the card's source line
        data["approved"] = approved
        data["for_session"] = asked and scope == ApprovalScope.CHAT
        data["scope"] = scope.value if scope is not None else None
        data["asked"] = asked
        data["rule"] = rule
        # A link or junction led the call's place out of the grant's places: the person was asked.
        data["outside_grant"] = outside_grant is True
        data["timed_out"] = timed_out
        data["wait_ms"] = _js_round(waited_ms if waited_ms is not None else 0)
        # The person's reason for declining, cut (F08 section 3; the same key as .NET); on the device only.
        if reason is not None:
            data["reason"] = reason
        # The same keys as every SDK's: the time the person picked, and what the server confirmed.
        if grant_id:
            data["grant_id"] = grant_id
        if grant_minutes is not None:
            data["grant_minutes"] = grant_minutes
        if confirmed_minutes is not None:
            data["grant_confirmed_minutes"] = confirmed_minutes
        await self._access.append(EntryTypes.APPROVAL_DECISION, self._id, data, None)
        kind = None if scope is None else "rule" if rule else scope.value
        self._approval_kind = kind
        write_log(
            self._settings.logger,
            AgentLog.APPROVAL,
            {
                "Tool": request.tool_name,
                "ToolClass": request.tool_class.value,
                "Approval": kind if kind is not None else ("timeout" if timed_out else "declined"),
                "Asked": asked,
                "WaitMs": _js_round(waited_ms if waited_ms is not None else 0),
            },
            self._scope,
        )
        if timed_out:
            decision = ReportedApprovalDecision.TIMEOUT
        elif approved:
            decision = ReportedApprovalDecision.APPROVED
        else:
            decision = ReportedApprovalDecision.DENIED
        self._agent.reporter.add(
            ApprovalDecidedEvent(
                conversation_id=self._session.id,
                tool=request.tool_name,
                decision=decision,
                wait=_milliseconds(waited_ms) if waited_ms is not None else None,
                scope=ReportedApprovalScope(scope.value) if scope is not None else None,
                grant_id=grant_id if grant_id else None,
                arguments_sha256=request.arguments_sha256
                if self._agent.sends_arguments_hash and request.arguments_sha256 is not None
                else None,
            )
        )

    async def _approved_always(self, name: str, tool_class: ToolClass, source: str, server: str | None) -> bool:
        try:
            # TypeScript hands the store of "Allow always" no signal: both calls run to their end.
            kept = await self._protect(self._agent.approval_store.list(self._agent.slug))
            return any(approval_covers(a, name, tool_class, source, server) for a in kept)
        except Exception:
            return False  # a store that cannot be read approves nothing

    async def _keep_always(self, name: str, tool_class: ToolClass, source: str, server: str | None) -> bool:
        try:
            await self._protect(
                self._agent.approval_store.add(
                    self._agent.slug,
                    StoredApproval(tool=name, tool_class=tool_class, approved_at=datetime.now(UTC), source=source, server=server),
                )
            )
            return True
        except Exception:
            return False  # not kept: this call runs, the next one asks

    async def _notice(self, notice: GovernanceNotice) -> None:
        self._notices.append(notice)
        data: Data = {"outcome": notice.outcome, "message": notice.message}
        if notice.stage:
            data["stage"] = notice.stage
        if notice.category:
            data["category"] = notice.category
        if notice.decision_id:
            data["decision_id"] = notice.decision_id
        if notice.retry_after is not None:
            data["retry_after_ms"] = _js_round(notice.retry_after.total_seconds() * 1000)
        if notice.code is not None:
            data["code"] = notice.code
        await self._access.append(EntryTypes.GOVERNANCE_NOTICE, self._id, data, None)
        write_log(
            self._settings.logger,
            AgentLog.NOTICE,
            {
                "Outcome": notice.outcome,
                "Stage": notice.stage,
                "Category": notice.category,
                "Code": notice.code,
                "DecisionId": notice.decision_id,
            },
            self._scope,
        )
        self._emit(NoticeRaised(turn_id=self._id, notice=notice))

    async def _end(self, status: str, outcome: ChatOutcome | None) -> None:
        usage: Data | None = None
        if self._usage is not None:
            usage = {
                "input_tokens": self._usage.prompt_tokens,
                "output_tokens": self._usage.completion_tokens,
                "total_tokens": self._usage.total_tokens,
            }
        await self._access.append(
            EntryTypes.TURN_END,
            self._id,
            {"status": status, "outcome": outcome.value if outcome is not None else None, "usage": usage},
            status,
        )
        write_log(
            self._settings.logger,
            AgentLog.TURN_ENDED,
            {
                "ConversationId": self._session.id,
                "TurnId": self._id,
                "ToolMode": self._mode.value,
                "Rounds": self._rounds,
                "Status": status,
                "Outcome": outcome.value if outcome is not None else None,
                "DurationMs": _js_round(_now_ms() - self._began),
            },
            self._scope,
        )
        if outcome is not None:
            self._emit(
                TurnCompleted(
                    turn_id=self._id,
                    result=AgentResult(
                        turn_id=self._id,
                        outcome=outcome,
                        text=self._text,
                        notices=tuple(self._notices),
                        usage=self._usage,
                        receipts=tuple(self._receipts),
                    ),
                )
            )

    def _add_usage(self, usage: Usage) -> None:
        if self._usage is None:
            self._usage = usage
        else:
            self._usage = Usage(
                prompt_tokens=self._usage.prompt_tokens + usage.prompt_tokens,
                completion_tokens=self._usage.completion_tokens + usage.completion_tokens,
                total_tokens=self._usage.total_tokens + usage.total_tokens,
            )
