"""A request's history, built from the local transcript, with the session rule applied on the device. TypeScript:
`@fadenstack/agents` `contextBuilder.ts`. .NET: `Fadenstack.Agents/Sessions/ContextBuilder.cs`.

Lengths count code points, not UTF-16 units (PORTING.md §4): a limit keeps its number, and a cut never splits a character.
Where the TypeScript text or its tests depend on UTF-16 units with characters outside the Basic Multilingual Plane (most
emoji), a `# PARITY:` note says what differs.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, TypeAlias, cast

from fadenstack.agents.transcript import EntryTypes, TranscriptEntry, TurnStatus
from fadenstack.agents.untrusted_content import clean_untrusted
from fadenstack.client.chat.types import (
    AssistantMessage,
    ChatMessage,
    ContentPart,
    ImageUrl,
    ImageUrlPart,
    SystemMessage,
    TextPart,
    ToolMessage,
    UserMessage,
    WireToolCall,
    WireToolFunction,
)

__all__ = [
    "LOW_WATER",
    "MAX_HISTORY_PICTURES",
    "NEWEST_RESULTS_KEPT",
    "NOTE_BREAK",
    "NO_TOOL_RESULT",
    "PREVIEW_END",
    "PREVIEW_LENGTH",
    "PREVIEW_THRESHOLD",
    "RESULT_SHARE",
    "WINDOW_SHARE",
    "ContextBudget",
    "ContextBuild",
    "ContextBuilder",
    "PartMarks",
    "WithoutReadBack",
    "cut_result",
    "cut_result_read_back",
    "dropped_marker",
    "dropped_marker_read_back",
    "dropped_turns",
    "fenced_slice",
    "inclusion",
    "instructions_tokens",
    "is_blank",
    "kept_for_cut",
    "marks_sentence",
    "part_marks",
    "preview",
    "preview_tail",
    "to_message",
    "tokens",
    "with_attachments",
    "without_read_back",
]

_Data: TypeAlias = Mapping[str, object]


def _str(data: _Data, key: str) -> str | None:
    value = data.get(key)
    return value if isinstance(value, str) else None


def _dicts(value: object) -> list[_Data]:
    """The items of a list as objects (what is not an object counts as an empty one)."""
    if not isinstance(value, list):
        return []
    return [cast("_Data", item) if isinstance(item, dict) else {} for item in cast("list[object]", value)]


MAX_HISTORY_PICTURES: Final = 4
"""Pictures the history carries at most, the newest: each costs the model about as much as a page of text, and the question
is mostly about the last one. Older ones are named in their place."""
_PICTURE_CHARACTERS: Final = 4_000
"""What a picture counts for in the history budget, in characters (about a thousand tokens)."""

NO_TOOL_RESULT: Final = "The tool returned no result."
"""What the model gets for a tool that returned nothing (`None`, an empty or a blank string): given an empty tool message,
some models stop, guess or end the turn without a word. For the model only, so in English; the transcript and the tool card
keep what the tool returned."""

# White space as .NET's `char.IsWhiteSpace` counts it, not as JavaScript's `\s` (which takes U+FEFF and leaves out U+0085),
# so all SDKs take the same text for blank. Python's `\s` differs again (U+001C to U+001F), so the set is spelled out.
_BLANK = re.compile(r"[\t-\r \u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]*")
# What JavaScript's `trimStart()` takes.
_JS_START = re.compile(r"[\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+")


def is_blank(text: str) -> bool:
    """Empty, or white space only."""
    return _BLANK.fullmatch(text) is not None


@dataclass(frozen=True, slots=True)
class ContextBudget:
    """What one request's history may take (0.3.1-rc.4, compaction part A): the model's window when it is known (the endpoint
    check in standalone mode, the profile's `context_length` with a server), what the answer needs, and the fixed parts that go
    with every request. Unknown window: today's rule. TypeScript: `ContextBudget`. .NET: `ContextBudget`."""

    window: int | None = None
    """The model's context window in tokens; None when nobody knows it."""
    reply_reserve: int | None = None
    """The tokens kept for the answer: the request's `max_tokens`, else 4,096 (8,192 when the model thinks). Default 4,096.
    TypeScript: `replyReserve`."""
    instructions_tokens: int | None = None
    """The instructions' tokens (a standalone agent's; with a server the gateway adds its own). TypeScript:
    `instructionsTokens`."""
    tool_tokens: int | None = None
    """The tool definitions' tokens. TypeScript: `toolTokens`."""
    factor: float | None = None
    """The share of the budget to use: 1 (default), or 0.75 once the model refused a request of this session as too long."""
    read_back: bool = False
    """The model can read earlier results back (`read_result` is offered, part B): an older large result goes as a preview with
    its id, and the cut footer and the marker point to `read_result`. TypeScript: `readBack`."""


@dataclass(frozen=True, slots=True)
class ContextBuild:
    """A request's history and what the budget did to it (`ContextBuilder.build_within`). TypeScript: `ContextBuild`. .NET:
    `ContextBuild`."""

    messages: list[ChatMessage]
    turns_dropped: int
    """How many of the oldest turns are left out (a marker line says so). TypeScript: `turnsDropped`."""
    results_cut: int
    """How many tool results are cut to the per-result share. TypeScript: `resultsCut`."""
    results_stubbed: int
    """How many earlier results go as a preview with their id (`ContextBudget.read_back`, part B). TypeScript:
    `resultsStubbed`."""
    history_tokens: int | None = None
    """The history budget H; None without a known window. TypeScript: `historyTokens`."""


WINDOW_SHARE: Final = 0.9
"""The share of the window a request may fill, the rest a margin for the estimate (Copilot's `* 0.9`)."""
RESULT_SHARE: Final = 0.25
"""The most of the history budget one tool result takes on its own (CrewAI's 25%)."""
LOW_WATER: Final = 0.6
"""When the history passes its budget, the oldest whole turns go until it is at or under this share (Open WebUI keeps 40%,
summarises 60%)."""
_MINIMUM_RESULT_TOKENS: Final = 256
"""The fewest tokens a cut result keeps, whatever the budget: enough to say what it is."""
NEWEST_RESULTS_KEPT: Final = 3
"""The newest tool results always go whole (Anthropic's context editing keeps three)."""
PREVIEW_THRESHOLD: Final = 8_000
"""An older result longer than this, in characters, goes as a preview with its id once its turn has ended (part B)."""
PREVIEW_LENGTH: Final = 800
"""How much of an older result its preview shows, in characters."""


class ContextBuilder:
    """Builds a request's history from the transcript, with the session rule applied on the device: a refused prompt is left
    out whole, as is a failed turn; of a cancelled turn only the question and the answer's text stay, with a note
    on the question for the model, and none of its tool calls or results; of a refused answer only the question stays;
    consecutive user messages are merged; and
    the oldest turns go when the history passes the budget. Pictures go with the newest messages only
    (`MAX_HISTORY_PICTURES`). TypeScript: `ContextBuilder`. .NET: `ContextBuilder`."""

    token_budget: int
    """About this many tokens of history (4 characters a token); the newest turns are kept. TypeScript: `tokenBudget`."""

    def __init__(self, token_budget: int = 24_000) -> None:
        self.token_budget = token_budget

    def build(self, entries: Sequence[TranscriptEntry], reserved_tokens: int = 0) -> list[ChatMessage]:
        """The history, within `token_budget` less `reserved_tokens`: what goes with it on every request and is not in the
        transcript, such as a standalone agent's instructions. TypeScript: `build`. .NET: `ContextBuilder.Build(entries,
        reservedTokens)`."""
        return _merge(self._trim(self._turns(entries)[0], max(0, reserved_tokens)))

    def build_within(self, entries: Sequence[TranscriptEntry], budget: ContextBudget) -> ContextBuild:
        """The history for one request within `budget` (0.3.1-rc.4, compaction part A; the design of 21 Nov from Copilot,
        CrewAI, Open WebUI and Claude Code). With a known window: the history budget H = min(`token_budget`, P - tool
        definitions) - instructions, where P = (window - reply reserve) x 0.9, times the factor (lower after the model refused a
        request as too long), so it can only be smaller than before; each tool result is cut to a quarter of H, with a footer
        that names its tool and how to read on; and when the history passes H, the oldest whole turns go until it is at or under
        60% of H, and a note at the end of the person's newest message says so (`dropped_marker`). The cut is found by
        replaying the history's growth from the first turn, so every build lands on the same one and the prompt's start stays
        the same between two cuts. The newest turn always stays. Without a known window, today's rule: the oldest turns go one
        by one. TypeScript: `buildWithin`. .NET: `ContextBuilder.Build(entries, budget)`."""
        window = budget.window
        if window is None or not window > 0:
            return ContextBuild(
                messages=self.build(entries, max(0, budget.instructions_tokens or 0)),
                turns_dropped=0,
                results_cut=0,
                results_stubbed=0,
            )
        read_back = budget.read_back
        history = self.history_tokens(budget, window)
        turns, tools, ended = self._turns(entries)
        results_stubbed = _previews(turns, ended, tools) if read_back else 0
        cap = max(_MINIMUM_RESULT_TOKENS, math.floor(history * RESULT_SHARE))
        results_cut = 0
        for turn in turns:
            for m, message in enumerate(turn):
                if isinstance(message, ToolMessage) and tokens(message.content) > cap:
                    content = (
                        cut_result_read_back(message.content, cap, message.tool_call_id)
                        if read_back
                        else cut_result(message.content, cap, tools.get(message.tool_call_id))
                    )
                    turn[m] = message.model_copy(update={"content": content})
                    results_cut += 1
        dropped = dropped_turns([sum(_message_tokens(m) for m in turn) for turn in turns], history)
        kept = _merge([m for turn in turns[dropped:] for m in turn])
        if dropped > 0:
            _with_note(kept, dropped_marker_read_back(dropped) if read_back else dropped_marker(dropped))
        return ContextBuild(
            messages=kept,
            turns_dropped=dropped,
            results_cut=results_cut,
            results_stubbed=results_stubbed,
            history_tokens=history,
        )

    def history_tokens(self, budget: ContextBudget, window: int) -> int:
        """The history budget H for a known window, in tokens (never below a small floor: the newest turn goes anyway).
        TypeScript: `historyTokens`."""
        reply_reserve = 4_096 if budget.reply_reserve is None else budget.reply_reserve
        prompt = math.floor((window - max(0, reply_reserve)) * WINDOW_SHARE)
        history = min(self.token_budget, prompt - max(0, budget.tool_tokens or 0)) - max(0, budget.instructions_tokens or 0)
        factor = budget.factor if budget.factor is not None and 0 < budget.factor <= 1 else 1
        return max(_MINIMUM_RESULT_TOKENS * 2, math.floor(history * factor))

    def _turns(self, entries: Sequence[TranscriptEntry]) -> tuple[list[list[ChatMessage]], dict[str, str], list[bool]]:
        """The included turns as messages, in order, whether each has ended, and each tool call's name by its id (for a cut
        result's footer)."""
        included = inclusion(entries)
        stopped = stopped_notes(entries)
        ended_ids = {e.turn_id for e in entries if e.type == EntryTypes.TURN_END and e.turn_id}
        with_pictures = _newest_pictures([e for e in entries if e.turn_id and included(e)])
        turns: list[list[ChatMessage]] = []
        ended: list[bool] = []
        tools: dict[str, str] = {}
        current: str | None = None
        for entry in entries:
            if not entry.turn_id or not included(entry):
                continue
            message = to_message(entry, pictures=id(entry) in with_pictures)
            if message is None:
                continue
            note = stopped.get(entry.turn_id)
            if note is not None:
                if isinstance(message, AssistantMessage):
                    # The text only: a call without its result (the turn was cut off) would be refused by a strict template.
                    if not message.content:
                        continue
                    message = AssistantMessage(role="assistant", content=message.content)
                elif isinstance(message, UserMessage):
                    message = _with_message_note(message, note)
            if isinstance(message, AssistantMessage):
                for call in message.tool_calls or []:
                    tools[call.id] = call.function.name
            if entry.turn_id != current:
                turns.append([])
                ended.append(entry.turn_id in ended_ids)
                current = entry.turn_id
            turns[-1].append(message)
        return turns, tools, ended

    def _trim(self, turns: list[list[ChatMessage]], reserved_tokens: int) -> list[ChatMessage]:
        kept: list[list[ChatMessage]] = []
        budget = max(0, self.token_budget - reserved_tokens) * 4
        for turn in reversed(turns):
            size = sum(_size_of(m) for m in turn)
            if kept and size > budget:  # the newest turn always goes, whatever its size
                break
            budget -= size
            kept.insert(0, turn)
        return [m for turn in kept for m in turn]


def inclusion(entries: Sequence[TranscriptEntry]) -> Callable[[TranscriptEntry], bool]:
    """The session rule as a test of one entry: what of the transcript may reach the model at all. A host command's turn is
    left out whole, as is a refused prompt and a failed turn; of a cancelled turn (an older turn without an end is cancelled)
    only the question and the answer's text stay (`stopped_notes` names the turns; the history drops the answer's tool calls),
    and no tool result, unless the turn has a governance notice that refused its prompt (left out whole) or its answer (only
    the question stays); of a refused answer only the question stays. A failed turn stays out because the gateway often refuses
    it for good (a picture or size rule of the organisation, ASVS 5.0 V16.5.2): sent again, it would fail every later request
    of the chat. The history and `read_result` both follow it, so a read-back never reaches what the history never carried.
    TypeScript: `inclusion`. .NET: `ContextBuilder.Inclusion`."""
    status = _turn_statuses(entries)
    # A refused prompt or answer never comes back through a turn that was then stopped: its notice decides.
    refusals: dict[str, str] = {}
    for e in entries:
        if e.type == EntryTypes.GOVERNANCE_NOTICE and e.turn_id:
            outcome = e.data.get("outcome")
            if outcome == TurnStatus.PROMPT_BLOCKED:
                refusals[e.turn_id] = TurnStatus.PROMPT_BLOCKED  # a refused prompt wins over a refused answer
            elif outcome == TurnStatus.RESPONSE_BLOCKED and refusals.get(e.turn_id) != TurnStatus.PROMPT_BLOCKED:
                refusals[e.turn_id] = TurnStatus.RESPONSE_BLOCKED
    for turn_id, refusal in refusals.items():
        if status.get(turn_id) in (TurnStatus.ERROR, TurnStatus.CANCELLED):
            status[turn_id] = refusal
    commands = {e.turn_id for e in entries if e.type == EntryTypes.USER_COMMAND and e.turn_id}

    def included(entry: TranscriptEntry) -> bool:
        # UI commands are local tool activity, not model turns. Replaying their results
        # would disclose content without a prompt and create orphan tool messages.
        if not entry.turn_id or entry.turn_id in commands:
            return False
        # The newest turn without an end is in progress: all of it. An older one was cut off (the app closed while
        # it ran): kept as a cancelled one is, without its tool calls and results.
        turn_status = status.get(entry.turn_id, TurnStatus.OK)
        if turn_status in (TurnStatus.PROMPT_BLOCKED, TurnStatus.ERROR):
            return False
        if turn_status == TurnStatus.CANCELLED:
            return entry.type in (EntryTypes.USER_MESSAGE, EntryTypes.ASSISTANT_MESSAGE)
        return turn_status != TurnStatus.RESPONSE_BLOCKED or entry.type == EntryTypes.USER_MESSAGE

    return included


def _turn_statuses(entries: Sequence[TranscriptEntry]) -> dict[str, str]:
    """How each turn ended. A turn without an end is in progress when it is the newest and cancelled otherwise."""
    status: dict[str, str] = {}
    for e in entries:
        if e.type == EntryTypes.TURN_END and e.turn_id:
            status[e.turn_id] = e.status if e.status is not None else TurnStatus.OK
    newest = next((e.turn_id for e in reversed(entries) if e.turn_id), None)
    for e in entries:
        if e.turn_id and e.turn_id not in status:
            status[e.turn_id] = TurnStatus.OK if e.turn_id == newest else TurnStatus.CANCELLED
    return status


CANCELLED_NOTE: Final = (
    "[Note from the app, not from the person: the person stopped your answer to this message before it finished. "
    "Its tool calls and results are not kept, and an action it started may or may not have run. "
    "Do not repeat or resume it unless the person asks again.]"
)
"""The note on the question of a stopped turn (a cancelled one, or an older one without an end), in the app's voice. The
answer's text stays while its calls and results go, so the note says an announced action may have run and must not be redone
unasked. TypeScript: `CANCELLED_TURN_NOTE`. .NET: `ContextBuilder.StoppedNote`."""


def stopped_notes(entries: Sequence[TranscriptEntry]) -> dict[str, str]:
    """The note for each cancelled turn that is in the history, by turn id. A failed turn is not among them: it stays out
    whole (`inclusion`). TypeScript: `stoppedTurns`. .NET: `ContextBuilder.Stopped`."""
    commands = {e.turn_id for e in entries if e.type == EntryTypes.USER_COMMAND and e.turn_id}
    notes: dict[str, str] = {}
    for turn_id, turn_status in _turn_statuses(entries).items():
        if turn_id in commands:
            continue
        if turn_status == TurnStatus.CANCELLED:
            notes[turn_id] = CANCELLED_NOTE
    return notes


def _previews(turns: list[list[ChatMessage]], ended: Sequence[bool], tools: Mapping[str, str]) -> int:
    """Replaces each older large result with its preview and id (part B): every result of an ended turn longer than
    `PREVIEW_THRESHOLD`, but never the `NEWEST_RESULTS_KEPT` newest. Fixed when the turn ends, so the start of the prompt
    stays the same. How many it replaced. .NET: `ContextBuilder.Previews`."""
    places = [(t, m) for t, turn in enumerate(turns) for m, message in enumerate(turn) if isinstance(message, ToolMessage)]
    newest = set(places[max(0, len(places) - NEWEST_RESULTS_KEPT) :])
    replaced = 0
    for t, m in places:
        message = turns[t][m]
        if not ended[t] or (t, m) in newest or not isinstance(message, ToolMessage):
            continue
        # PARITY: TypeScript measures the threshold in UTF-16 units; this counts code points, so a result with many characters
        # outside the Basic Multilingual Plane crosses it later here.
        if len(message.content) <= PREVIEW_THRESHOLD:
            continue
        content = preview(message.content, tools.get(message.tool_call_id), message.tool_call_id)
        turns[t][m] = message.model_copy(update={"content": content})
        replaced += 1
    return replaced


NOTE_BREAK: Final = "\n\n"
"""What sets the note about dropped turns apart from the person's own words. .NET: `NoteBreak`."""


def _with_message_note(message: UserMessage, note: str) -> UserMessage:
    """One user message with `note` at its end, for the model only (the transcript keeps the text as written)."""
    if isinstance(message.content, str):
        return message.model_copy(update={"content": message.content + NOTE_BREAK + note})
    return message.model_copy(update={"content": [*message.content, TextPart(type="text", text=NOTE_BREAK + note)]})


def _with_note(messages: list[ChatMessage], note: str) -> None:
    """The note about dropped turns at the end of the person's newest message (the Nextcloud kit, 21 Nov: a 14B model passed
    over it as a system line at the start, and a gateway merges every system message into the first for a template that takes
    only one). For the model only: the transcript keeps the message as the person wrote it. .NET: `ContextBuilder.WithNote`."""
    for i in range(len(messages) - 1, -1, -1):
        message = messages[i]
        if not isinstance(message, UserMessage):
            continue
        if isinstance(message.content, str):
            messages[i] = message.model_copy(update={"content": message.content + NOTE_BREAK + note})
        else:
            messages[i] = message.model_copy(
                update={"content": [*message.content, TextPart(type="text", text=NOTE_BREAK + note)]}
            )
        return
    messages.insert(
        0, UserMessage(role="user", content=note)
    )  # no message of the person kept: cannot happen, the newest turn stays


def preview(text: str, tool: str | None, call_id: str) -> str:
    """An older result's preview: its tool, its size, its first characters (contained as an attachment's), and how to read it
    back. For a JSON result, the first characters of its longest text, by its field's name (the Nextcloud kit, 21 Nov: a
    file's preview showed only the wrapper, the id, name and grant, and none of the document). .NET: `Preview`."""
    fence = _own_fence(text)
    shown, field = _fenced_source(fence) if fence is not None else _preview_source(text)
    if fence is None:
        # Unfenced too (a host's result): a JSON text is decoded here, and an escape such as \u200B spells a hidden character
        # the raw result did not hold (Compliance's blind review, 22 Dec).
        shown = clean_untrusted(shown)
    # PARITY: TypeScript cuts at 800 UTF-16 units and drops a half of a pair left at the cut; this cuts at 800 code points, so
    # an emoji at the edge stays here and goes there.
    first = shown[:PREVIEW_LENGTH]
    if first and 0xD800 <= ord(first[-1]) <= 0xDBFF:
        first = first[:-1]
    n = f"{len(text):,}"
    if field is None:
        begins = "It begins"
    elif field == "":
        begins = "It is JSON; its longest text begins"
    else:
        begins = f'It is JSON; its "{field}" text begins'
    name = "a tool" if tool is None or is_blank(tool) else tool
    quoted = (
        f"<<{fence.kind} {fence.tag}>> {fence.header}{first}{'' if first.endswith(chr(10)) else chr(10)}"
        f"<<end {fence.kind} {fence.tag}>>"
        if fence is not None
        else first
    )
    return (
        f'[Earlier result, not repeated here: {name}, {n} characters. {begins}: "{_contained(quoted)}"'
        + preview_tail(call_id)
        + marks_sentence(shown)
        + PREVIEW_END
    )


_FENCE_OPEN: Final = re.compile(r"<<([a-z0-9-]{1,64}) ([^\s<>]{1,64})>> ")
"""An SDK fence's opening line (`fence_text`): `<<kind TAG>> `, then its header. .NET: `ContextBuilder.FenceOpen`."""

_FENCE_LINE: Final = re.compile(r"<<(?:end )?[a-z0-9-]{1,64} [^\s<>]{1,64}>>")
"""An SDK fence's opening or closing line from its start, without the space after it. .NET: `ContextBuilder.FenceLine`."""


@dataclass(frozen=True, slots=True)
class _OwnFence:
    """The SDK fence a result starts with (`fence_text`: MCP results, web search, `fence_untrusted`)."""

    kind: str
    tag: str
    header: str
    """The header line after the tag, with its line break: the SDK's own words."""
    body: str
    """What the fence holds, already cleaned by `fence_text`; the tag is not in it."""


def _own_fence(text: str) -> _OwnFence | None:
    """The SDK fence that `text` starts with, or None: none, or no closing line with its kind and tag after the header. .NET:
    `ContextBuilder.OwnFence`."""
    opening = _FENCE_OPEN.match(text)
    if opening is None:
        return None
    kind, tag = opening.group(1), opening.group(2)
    start = opening.end()
    close = text.find(f"<<end {kind} {tag}>>", start)
    line = text.find("\n", start)
    if close < 0 or line < 0 or line >= close:
        return None
    body = text[line + 1 : close]
    if body.endswith("\n"):
        body = body[:-1]  # the line break fence_text puts before the closing line
    return _OwnFence(kind=kind, tag=tag, header=text[start : line + 1], body=body)


def _fenced_source(fence: _OwnFence) -> tuple[str, str | None]:
    """What a fenced result's preview shows: as `_preview_source`, of the body. A JSON text is decoded, so it is cleaned as
    `fence_text` cleans, and where it holds the tag (an escape can spell it) the body itself is shown. The Nextcloud kit, 13
    Dec: a fenced result's preview was the header and the start of the wrapper, and its fence stayed open. .NET:
    `ContextBuilder.FencedSource`."""
    shown, field = _preview_source(fence.body)
    if field is None:
        return shown, field
    cleaned = clean_untrusted(shown)
    return (fence.body, None) if fence.tag in cleaned else (cleaned, field)


def _fence_line_around(text: str, at: int) -> tuple[int, int] | None:
    """The SDK fence line that position `at` falls inside (after its first character, before its end), as its start and end, or
    None. .NET: `FenceLineAround`."""
    p = text.rfind("<<", 0, at + 1) if at > 0 else -1
    if p < 0:
        return None
    line = _FENCE_LINE.match(text[p : p + 140])
    return (p, p + line.end()) if line is not None and p + line.end() > at else None


def fenced_slice(text: str, start: int, end: int) -> tuple[str, int, int]:
    """Characters `start` to `end` of a tool result as `read_result` gives them back, inside the fences they come from: first the
    opening line and header of every SDK fence open at `start` (outermost first), then the slice, then the closing line of every
    fence open at `end` (innermost first). So a part of a fenced result reads as data again, as the whole did. A start or end
    inside a fence line, or a start inside a header, moves to the line's start (an end that would then be at or before `start`
    moves to the line's end). Returns the text and where it begins and ends in `text`. Text without fences comes back as its
    slice. TypeScript: `fencedSlice`. .NET: `ContextBuilder.FencedSlice`."""
    first = _fence_line_around(text, start)
    if first is not None:
        start = first[0]
    for m in _FENCE_OPEN.finditer(text):
        if m.start() >= start:
            break
        header = text.find("\n", m.end())
        if header < 0 or header >= start:
            start = m.start()
            break
    last = _fence_line_around(text, end)
    if last is not None:
        end = last[0] if last[0] > start else last[1]
    end = max(end, start)
    opened = ""
    open_lines: list[str] = []
    for m in _FENCE_OPEN.finditer(text):
        if m.start() >= end:
            break
        close = f"<<end {m.group(1)} {m.group(2)}>>"
        close_at = text.find(close, m.end())
        if close_at < 0:
            continue
        if m.start() < start <= close_at:
            opened += text[m.start() : text.find("\n", m.end()) + 1]
        if close_at >= end:
            open_lines.append(close)
    out = opened + text[start:end]
    if open_lines:
        out += ("" if out.endswith("\n") or not out else "\n") + "\n".join(reversed(open_lines))
    return out, start, end


def kept_for_cut(text: str, at: int) -> tuple[str, int]:
    """The first `at` characters of a tool result for a cut, with the closing line of every SDK fence the cut leaves open,
    innermost first, so the cut note after them stands outside every fence (the Nextcloud kit, 13 Dec: the cut dropped
    `<<end kind TAG>>`, and the note stood inside the fence). A cut inside a fence line goes back to the line's start. A fence
    counts as open when its closing line comes after the cut. `at` is where the text goes on. TypeScript: `keptForCut`. .NET:
    `ContextBuilder.KeptForCut`."""
    inside = _fence_line_around(text, at)
    if inside is not None:
        at = inside[0]
    open_lines: list[str] = []
    for m in _FENCE_OPEN.finditer(text):
        if m.start() >= at:
            break
        close = f"<<end {m.group(1)} {m.group(2)}>>"
        if text.find(close, m.end()) >= at:
            open_lines.append(close)
    kept = text[:at]
    if open_lines:
        kept += ("" if kept.endswith("\n") or not kept else "\n") + "\n".join(reversed(open_lines))
    return kept, at


_PREVIEW_JSON_TEXT: Final = 200
"""The shortest text a JSON result's longest text must have to stand for it in the preview, in characters. .NET:
`PreviewJsonText`."""


def _field_name_ok(name: str) -> bool:
    """A field name that may stand in the preview: the app's own words, so letters, digits, `_`, `-` and `.` only, 1 to 40.
    .NET: `PreviewFieldName`."""
    return 1 <= len(name) <= 40 and all(c in "_.-" or unicodedata.category(c)[0] in "LN" for c in name)


def _no_constant(name: str) -> object:
    raise ValueError(f"Not JSON: {name}")


def _preview_source(text: str) -> tuple[str, str | None]:
    """What a preview shows: for a JSON object or array, its longest string value when that is at least `_PREVIEW_JSON_TEXT`
    characters, with its field's name (empty when it has none the preview can show); else the text itself and no name. .NET:
    `ContextBuilder.PreviewSource`."""
    lead = _JS_START.match(text)
    start = text[lead.end() :] if lead else text
    if not start.startswith("{") and not start.startswith("["):
        return text, None
    try:
        root: object = json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return text, None
    longest: str | None = None
    name: str | None = None

    def walk(value: object, prop: str | None, depth: int) -> None:
        nonlocal longest, name
        if depth > 32:
            return
        if isinstance(value, str):
            if len(value) > (len(longest) if longest is not None else -1):
                longest, name = value, prop
        elif isinstance(value, list):
            for item in cast("list[object]", value):
                walk(item, prop, depth + 1)
        elif isinstance(value, dict):
            # PARITY: JavaScript lists the keys that are whole numbers first, in ascending order; this keeps the order of the
            # text, which only matters when two texts of one length compete.
            for key, item in cast("dict[str, object]", value).items():
                walk(item, key, depth + 1)

    walk(root, None, 0)
    if longest is not None and len(longest) >= _PREVIEW_JSON_TEXT:
        return longest, name if name is not None and _field_name_ok(name) else ""
    return text, None


def preview_tail(call_id: str) -> str:
    """The start of a preview's read-back sentence, for the call `call_id` (the guard finds it by this). .NET:
    `PreviewTail`."""
    return (
        f' To quote or check anything in it, call read_result with id "{call_id}": find goes to a page, a heading or a term, '
        "and an offset and length read a known part; read only the part you need."
    )


PREVIEW_END: Final = " Do not answer details of it from memory.]"
"""A preview's last sentence. .NET: `PreviewEnd`."""


def dropped_marker_read_back(turns: int) -> str:
    """The note when the dropped turns can be searched (part B). .NET: `DroppedMarkerReadBack`."""
    head = (
        "[Note from the app, not from the person: the first turn of this conversation is not included here, but it is kept. "
        "If this question needs it, search it with read_result and find, without an id."
        if turns == 1
        else f"[Note from the app, not from the person: the first {turns} turns of this conversation are not included here, "
        "but they are kept. If this question needs them, search them with read_result and find, without an id."
    )
    return head + " Do not answer from memory, and do not say that something was never given.]"


# A part mark in a text, such as "[Page 3]" or "[Seite 3]": a word of letters, a space, a number, in brackets. .NET: `PartMark`.
# `[^\W\d_]` takes a letter or another number sign; the word is then tested for letters only (a mark whose word holds one of
# those does not count). The matches are the same as a letters-only pattern finds, as a mark holds no other `[`.
_PART_MARK = re.compile(r"\[([^\W\d_]{1,16}) ([0-9]{1,5})\]")


@dataclass(frozen=True, slots=True)
class _Mark:
    at: int
    mark: str
    n: str


@dataclass(frozen=True, slots=True)
class PartMarks:
    """A text's own part marks: its first two marks of different numbers, and where each of its marks is. TypeScript:
    `PartMarks`. .NET: `ContextBuilder.PartMarks`."""

    first: str
    second: str
    all: tuple[tuple[int, str], ...]
    """Each mark with its place, `(at, mark)`: a place in code points. TypeScript: `all`."""


def part_marks(text: str) -> PartMarks | None:
    """The text's own part marks (the Nextcloud kit, 21 Nov: the model guessed offsets for "page 10" and never used find): of
    the words that mark at least two parts with different numbers, the one with the most marks (a page mark beats a few
    references; the earlier on a tie). None when there is none. TypeScript: `partMarks`. .NET: `ContextBuilder.PartMarks`."""
    words: dict[str, list[_Mark]] = {}
    for m in _PART_MARK.finditer(text):
        word = m.group(1)
        if not all(unicodedata.category(c)[0] == "L" for c in word):
            continue
        words.setdefault(word, []).append(_Mark(m.start(), m.group(0), m.group(2)))
    best: list[_Mark] | None = None
    for marks in words.values():  # in the order the words first came
        if len({x.n for x in marks}) > 1 and (best is None or len(marks) > len(best)):
            best = marks
    if best is None:
        return None
    first = best[0]
    second = next(x for x in best if x.n != first.n)
    return PartMarks(first=first.mark, second=second.mark, all=tuple((x.at, x.mark) for x in best))


def marks_sentence(text: str) -> str:
    """The sentence that names the text's part marks, so the model finds a part by its mark; empty when it has none. .NET:
    `MarksSentence`."""
    marks = part_marks(text)
    if marks is None:
        return ""
    return f' It marks its parts "{marks.first}", "{marks.second}" and so on: to go to one, find its mark.'


def cut_result_read_back(text: str, limit: int, call_id: str) -> str:
    """A tool result's text cut to `limit` tokens, with the footer that says where and how to read on with read_result (part
    B). The places in the footer are in code points. TypeScript: `cutResultReadBack`. .NET: `CutResultReadBack`."""
    kept, at = kept_for_cut(text, _cut_point(text, limit))
    return (
        f'{kept}\n\n[Cut at {at:,} of {len(text):,} characters. To read on, call read_result with id "{call_id}" '
        f"and offset {at}; to go to a page, a heading or a term, use find, not a guessed offset.{marks_sentence(text)}]"
    )


def instructions_tokens(text: str | None) -> int:
    """About how many tokens a text takes (4 characters a token, rounded up as .NET does): what the history budget leaves room
    for. TypeScript: `instructionsTokens`."""
    # PARITY: TypeScript and .NET count UTF-16 units here; this counts code points, so a character outside the Basic
    # Multilingual Plane counts one, not two.
    return 0 if text is None else (len(text) + 3) // 4


def dropped_turns(sizes: Sequence[int], budget: float) -> int:
    """How many of the oldest turns go: replayed from the first turn, the cut moves forward only when the kept span passes
    `budget`, and then until it is at or under `LOW_WATER` of it; the newest turn always stays. TypeScript: `droppedTurns`.
    .NET: `ContextBuilder.DroppedTurns`."""
    low = math.floor(budget * LOW_WATER)
    cut = 0
    span = 0
    for i, size in enumerate(sizes):
        span += size
        if span <= budget:
            continue
        while cut < i and span > low:
            span -= sizes[cut]
            cut += 1
    return cut


def dropped_marker(turns: int) -> str:
    """The note about dropped turns, at the end of the person's newest message: for the model only, in English, the same text
    until the cut moves again. TypeScript: `droppedMarker`. .NET: `DroppedMarker`."""
    head = (
        "[Note from the app, not from the person: the first turn of this conversation is not included here."
        if turns == 1
        else f"[Note from the app, not from the person: the first {turns} turns of this conversation are not included here."
    )
    return (
        head + " If this question needs them, read the source again or tell the person that you no longer have that part. "
        "Do not guess, and do not say that something was never given.]"
    )


def cut_result(text: str, limit: int, tool: str | None) -> str:
    """A tool result's text cut to `limit` tokens, with the footer that says where and how to read on. The places in the
    footer are in code points. TypeScript: `cutResult`. .NET: `CutResult`."""
    kept, at = kept_for_cut(text, _cut_point(text, limit))
    name = "the tool that gave it" if tool is None or is_blank(tool) else tool
    return (
        f"{kept}\n\n[Cut at {at:,} of {len(text):,} characters. For the part you need, call {name} again with a narrower "
        "range, or search in the source; do not answer details of the rest from memory.]"
    )


def _cut_point(text: str, limit: float) -> int:
    """The first characters of the text that come to about this many tokens, as an index; never inside a character."""
    # PARITY: TypeScript spends 1 for each UTF-16 unit that is not ASCII, so a character outside the Basic Multilingual Plane
    # costs 2 there; it costs 2 here too (the kept text is the same), but the index the footer reports counts code points.
    used = 0.0
    for i, ch in enumerate(text):
        code = ord(ch)
        used += 0.25 if code < 0x80 else 2 if code > 0xFFFF else 1
        if used > limit:
            return i
    return len(text)


def tokens(text: str | None) -> int:
    """About how many tokens a text is for a model's tokeniser, never fewer: a quarter for each ASCII character (English runs
    at four to five a token), one for any other (a CJK character is about one token; an umlaut costs less, so this errs on the
    safe side). A character outside the Basic Multilingual Plane is one, as in TypeScript, where the second half of a pair
    counts nothing. TypeScript: `tokens`. .NET: `ContextBuilder.Tokens`."""
    if not text:
        return 0
    ascii_count = 0
    other = 0
    for ch in text:
        code = ord(ch)
        if code < 0x80:
            ascii_count += 1
        elif not 0xDC00 <= code <= 0xDFFF:
            other += 1
    return (ascii_count + 3) // 4 + other


def _text_of(message: ChatMessage) -> str | None:
    """A message's content when it is text (None for the parts of a user message, and for an assistant message that only
    called tools)."""
    if isinstance(message, SystemMessage | ToolMessage):
        return message.content
    if isinstance(message, AssistantMessage):
        return message.content
    return message.content if isinstance(message.content, str) else None


def _message_tokens(message: ChatMessage) -> int:
    text = _text_of(message)
    content = tokens(text) if text is not None else 0
    if isinstance(message, UserMessage) and not isinstance(message.content, str):
        content = sum(tokens(p.text) if isinstance(p, TextPart) else _PICTURE_CHARACTERS // 4 for p in message.content)
    calls = 0
    if isinstance(message, AssistantMessage):
        calls = sum(8 + tokens(c.function.arguments) for c in message.tool_calls or [])
    return content + calls


def _newest_pictures(entries: Sequence[TranscriptEntry]) -> set[int]:
    """The user messages whose pictures still go (by `id()`): the newest, up to `MAX_HISTORY_PICTURES` pictures in all."""
    chosen: set[int] = set()
    left = MAX_HISTORY_PICTURES
    for entry in reversed(entries):
        if left <= 0:
            break
        if entry.type != EntryTypes.USER_MESSAGE:
            continue
        count = len(_pictures_of(entry.data))
        if count == 0:
            continue
        if count > left and chosen:
            break
        chosen.add(id(entry))
        left -= count
    return chosen


def _size_of(message: ChatMessage) -> int:
    # PARITY: TypeScript counts UTF-16 units here (the budget in characters, 4 a token); this counts code points.
    text = _text_of(message)
    content = len(text) if text is not None else 0
    if isinstance(message, UserMessage) and not isinstance(message.content, str):
        content = sum(len(p.text) if isinstance(p, TextPart) else _PICTURE_CHARACTERS for p in message.content)
    calls = 0
    if isinstance(message, AssistantMessage):
        calls = sum(32 + len(c.function.arguments) for c in message.tool_calls or [])
    return content + calls


def _merge(messages: Sequence[ChatMessage]) -> list[ChatMessage]:
    """Strict chat templates refuse roles that do not alternate: adjacent user messages become one. Adjacent answers with
    text only (a stopped turn's, once its tool calls are taken off) become one too. .NET: `ContextBuilder.Merge`."""
    merged: list[ChatMessage] = []
    for message in messages:
        previous = merged[-1] if merged else None
        if (
            isinstance(previous, AssistantMessage)
            and isinstance(message, AssistantMessage)
            and not previous.tool_calls
            and not message.tool_calls
            and isinstance(previous.content, str)
            and isinstance(message.content, str)
        ):
            merged[-1] = AssistantMessage(role="assistant", content=f"{previous.content}\n\n{message.content}")
            continue
        if isinstance(previous, UserMessage) and isinstance(message, UserMessage):
            if isinstance(previous.content, str) and isinstance(message.content, str):
                merged[-1] = UserMessage(role="user", content=f"{previous.content}\n\n{message.content}")
            else:
                merged[-1] = UserMessage(
                    role="user", content=_join_parts(_parts_of(previous.content), _parts_of(message.content))
                )
            continue
        merged.append(message)
    return merged


def _parts_of(content: str | list[ContentPart]) -> list[ContentPart]:
    return [TextPart(type="text", text=content)] if isinstance(content, str) else content


def _join_parts(first: list[ContentPart], second: list[ContentPart]) -> list[ContentPart]:
    """Two messages' parts as one, the text between them kept apart as it is between two messages."""
    last = first[-1] if first else None
    following = second[0] if second else None
    if isinstance(last, TextPart) and isinstance(following, TextPart):
        return [*first[:-1], TextPart(type="text", text=f"{last.text}\n\n{following.text}"), *second[1:]]
    return [*first, *second]


def to_message(entry: TranscriptEntry, *, pictures: bool = True) -> ChatMessage | None:
    """One transcript entry as a message for the model, or None. A user message's pictures go as image parts unless
    `pictures` is false (an older message: they are named instead). TypeScript: `toMessage`."""
    data = entry.data
    if entry.type == EntryTypes.USER_MESSAGE:
        urls = _pictures_of(data) if pictures else []
        text = with_attachments(data, pictures=pictures)
        if not urls:
            return UserMessage(role="user", content=text)
        # The pictures first, then what was said about them: the question comes last, as with the other attachments.
        parts: list[ContentPart] = [ImageUrlPart(type="image_url", image_url=ImageUrl(url=url)) for url in urls]
        parts.append(TextPart(type="text", text=text))
        return UserMessage(role="user", content=parts)
    if entry.type == EntryTypes.ASSISTANT_MESSAGE:
        text = _str(data, "text") or ""
        calls = [
            WireToolCall(
                id=_str(c, "id") or "",
                type="function",
                function=WireToolFunction(name=_str(c, "name") or "", arguments=_str(c, "arguments") or "{}"),
            )
            for c in _dicts(data.get("tool_calls"))
        ]
        if not text and not calls:
            return None
        if calls:
            return AssistantMessage(role="assistant", content=text or None, tool_calls=calls)
        return AssistantMessage(role="assistant", content=text)
    if entry.type == EntryTypes.TOOL_COMPLETE:
        result = _str(data, "result") or ""
        return ToolMessage(
            role="tool", tool_call_id=_str(data, "call_id") or "", content=NO_TOOL_RESULT if is_blank(result) else result
        )
    return None


def _is_picture_data(a: _Data) -> bool:
    return (_str(a, "media_type") or "").startswith("image/")


def _pictures_of(data: _Data) -> list[str]:
    """The `data:` URLs of a user message's pictures."""
    urls = [_str(a, "content") or "" for a in _dicts(data.get("attachments")) if _is_picture_data(a)]
    return [url for url in urls if url.startswith("data:image/")]


def with_attachments(data: _Data, *, pictures: bool = True) -> str:
    """The user's text after what they attached, each in an `<attachment>` block the model can tell apart from the question. A
    picture goes as an image part, not here; one that is no longer sent (`pictures` false) is named. TypeScript:
    `withAttachments`."""
    text = _str(data, "text") or ""
    attachments = _dicts(data.get("attachments"))
    if not attachments:
        return text
    out = ""
    for a in attachments:
        picture = _is_picture_data(a)
        if picture and pictures:
            continue
        out += f'<attachment title="{_attr(_str(a, "title"))}"'
        for name in ("kind", "source", "reference"):
            value = _str(a, name)
            if value:
                out += f' {name}="{_attr(value)}"'
        content = (
            "[A picture the user attached earlier; it is not sent again.]"
            if picture
            else clean_untrusted(_str(a, "content") or "")
        )
        out += f">\n{_contained(content)}\n</attachment>\n\n"
    return out + text


_ATTACHMENT_TAG = re.compile(r"<(/?attachment)", re.IGNORECASE)


def _contained(content: str) -> str:
    """An attachment's text cannot close its block, or open another: `<attachment` and `</attachment` (any case) lose their
    bracket, so a page or file the person attached cannot end its own block and speak outside it (OWASP ASVS 5.0 V1, injection
    into the prompt's structure). .NET: `ContextBuilder.Contained`."""
    return _ATTACHMENT_TAG.sub(r"&lt;\1", content)


_ATTR_BREAKS = re.compile("[\r\n\t\u2028\u2029]+")


def _attr(value: str | None) -> str:
    """A value on the attachment line (title, kind, source, reference). It stands outside every fence, and other people write it
    (a file name, a page title). So it is cleaned like fenced content (`clean_untrusted`), a line break becomes a space, and a
    quote or bracket cannot end it. TypeScript: `attr`. .NET: `ContextBuilder.Attr`."""
    cleaned = _ATTR_BREAKS.sub(" ", clean_untrusted(value or ""))
    return cleaned.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")


# ---- the read-back texts without read_result (ReadBackGuard; .NET `ContextBuilder.WithoutReadBack`) ------------------------

_READ_BACK_FOOTER = re.compile(
    r"\n\n\[Cut at (?P<kept>[0-9,]+) of (?P<total>[0-9,]+) characters\. To read on, call read_result with id \"[^\"]*\" "
    r"and offset [0-9]+; to go to a page, a heading or a term, use find, not a guessed offset\.(?: It marks its parts [^\n]*)?\]"
)
_READ_BACK_NOTE = re.compile(
    r"\n\n\[Note from the app, not from the person: the first (?:turn|(?P<n>[0-9]{1,9}) turns) [^\n]*\]\Z"
)


def _plain_note(text: str) -> str | None:
    """Part A's note in place of the read-back note that ends `text`, as the same text; None when it ends with none."""
    note = _READ_BACK_NOTE.search(text)
    if note is None:
        return None
    turns = int(note.group("n")) if note.group("n") is not None else 1
    if text[note.start() :] == NOTE_BREAK + dropped_marker_read_back(turns):
        return text[: note.start()] + NOTE_BREAK + dropped_marker(turns)
    return None


@dataclass(frozen=True, slots=True)
class WithoutReadBack:
    """What `without_read_back` gives: the messages, and whether any was changed. TypeScript: the object
    `{ messages, changed }`."""

    messages: Sequence[ChatMessage]
    changed: bool


def without_read_back(messages: Sequence[ChatMessage]) -> WithoutReadBack:
    """The messages with every read-back text turned into its form without `read_result`: a preview's last sentences name the
    tool that gave the result, a cut footer becomes part A's, the note part A's. The very same sequence when there was none
    (`changed` false). TypeScript: `withoutReadBack`. .NET: `ContextBuilder.WithoutReadBack`."""
    changed = False
    tools: dict[str, str] = {}
    for message in messages:
        if isinstance(message, AssistantMessage):
            for call in message.tool_calls or []:
                tools[call.id] = call.function.name
    shown: list[ChatMessage] = []
    for message in messages:
        if isinstance(message, UserMessage):
            # The note is the SDK's: a text that ends a string, or a text part of its own (the person's own words never count).
            content = message.content
            if isinstance(content, str):
                plain = _plain_note(content)
            else:
                last = content[-1] if content else None
                plain = _plain_note(last.text) if isinstance(last, TextPart) and last.text.startswith(NOTE_BREAK) else None
            if plain is not None and (not isinstance(content, str) or plain != content):
                changed = True
                if isinstance(content, str):
                    shown.append(message.model_copy(update={"content": plain}))
                else:
                    shown.append(message.model_copy(update={"content": [*content[:-1], TextPart(type="text", text=plain)]}))
                continue
        if isinstance(message, ToolMessage) and "read_result" in message.content:
            reworded = _without_read_back_text(
                message.content, message.tool_call_id, tools.get(message.tool_call_id, "the tool that gave it")
            )
            if reworded != message.content:
                changed = True
                shown.append(message.model_copy(update={"content": reworded}))
                continue
        shown.append(message)
    return WithoutReadBack(messages=shown if changed else messages, changed=changed)


def _without_read_back_text(text: str, call_id: str, tool: str) -> str:
    tail = text.rfind(preview_tail(call_id))
    if text.startswith("[Earlier result, not repeated here: ") and text.endswith(PREVIEW_END) and tail >= 0:
        return (
            f"{text[:tail]} To quote or check anything in it, call {tool} again and read only the part you need. "
            "Do not answer details of it from memory.]"
        )
    footer_at = text.rfind("\n\n[Cut at ")
    footer = _READ_BACK_FOOTER.fullmatch(text, footer_at) if footer_at >= 0 else None
    if footer is not None:
        return (
            f"{text[:footer_at]}\n\n[Cut at {footer.group('kept')} of {footer.group('total')} characters. For the part you need, "
            f"call {tool} again with a narrower range, or search in the source; do not answer details of the rest from memory.]"
        )
    return text
