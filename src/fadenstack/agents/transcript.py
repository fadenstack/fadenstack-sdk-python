"""One line of a local session's transcript, and the session's list entry. TypeScript: `@fadenstack/agents`
`transcript.ts`. .NET: `Fadenstack.Agents/Sessions/Transcript.cs`.

The entry types and the `data` keys are the same in every SDK. The transcript is the truth about a session: requests are
built from it, and nothing of it is kept on the server.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

__all__ = ["EntryTypes", "SessionInfo", "TranscriptEntry", "TurnStatus", "new_id", "session_info", "title_of"]

# What JavaScript's `\s` and `trim()` take for white space (not Python's: U+FEFF is in, U+0085 and U+001C to U+001F are out).
_SPACE = r"\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_SPACES = re.compile(rf"[{_SPACE}]+")
_JS_WHITESPACE = (
    "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)


@dataclass(frozen=True, slots=True)
class TranscriptEntry:
    """One line of a local session's transcript. The entry types and the `data` keys are the same in every SDK. The
    transcript is the truth about a session: requests are built from it, and nothing of it is kept on the server.

    TypeScript: `TranscriptEntry`. The time stays text, as the transcript keeps it on disk."""

    id: str
    parent_id: str | None
    """TypeScript: `parentId`."""
    timestamp: str
    """ISO 8601."""
    type: str
    """One of `EntryTypes`."""
    turn_id: str | None
    """TypeScript: `turnId`."""
    status: str | None
    """For a turn's end: one of `TurnStatus`."""
    data: Mapping[str, object]
    """The entry's content: text, tool calls, results, notices (snake_case keys, as in every SDK)."""


class EntryTypes:
    """The entry types of the SDK's own entries. TypeScript: `EntryTypes`. .NET: `EntryTypes`."""

    SESSION_START: Final = "session.start"
    USER_MESSAGE: Final = "user.message"
    USER_COMMAND: Final = "user.command"
    TURN_START: Final = "assistant.turn_start"
    ASSISTANT_MESSAGE: Final = "assistant.message"
    TOOL_START: Final = "tool.execution_start"
    TOOL_COMPLETE: Final = "tool.execution_complete"
    APPROVAL_DECISION: Final = "approval.decision"
    GOVERNANCE_NOTICE: Final = "governance.notice"
    COMPACTION: Final = "compaction"
    TURN_END: Final = "assistant.turn_end"


class TurnStatus:
    """How a turn ended; a blocked prompt is not sent to the model again; a failed or cancelled turn goes without its tool
    calls and results. TypeScript: `TurnStatus`. .NET: `TurnStatus`."""

    OK: Final = "ok"
    PROMPT_BLOCKED: Final = "prompt_blocked"
    RESPONSE_BLOCKED: Final = "response_blocked"
    ERROR: Final = "error"
    CANCELLED: Final = "cancelled"


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """A local session, as listed. Times in ISO 8601. TypeScript: `SessionInfo`."""

    id: str
    agent: str
    started: str
    last_activity: str
    """TypeScript: `lastActivity`."""
    title: str | None


def new_id() -> str:
    """A new id: 32 hex characters (fits the gateway's id rules). TypeScript: `newId`."""
    return uuid.uuid4().hex


def session_info(agent: str, id: str, entries: Sequence[TranscriptEntry]) -> SessionInfo:
    """A session's list entry from its entries: the first user message is its title. TypeScript: `sessionInfo`.

    Raises `ValueError` for no entries (a session has at least its start)."""
    if not entries:
        raise ValueError("A session has at least one entry.")
    user = next((e for e in entries if e.type == EntryTypes.USER_MESSAGE), None)
    command = next((e for e in entries if e.type == EntryTypes.USER_COMMAND), None)
    user_text = user.data.get("text") if user is not None else None
    command_name = command.data.get("name") if command is not None else None
    text = user_text if isinstance(user_text, str) else command_name if isinstance(command_name, str) else None
    return SessionInfo(
        id=id, agent=agent, started=entries[0].timestamp, last_activity=entries[-1].timestamp, title=title_of(text)
    )


def title_of(text: str | None) -> str | None:
    """A session title from its first message: one line, up to 60 characters (code points: a cut never splits a
    character). TypeScript: `titleOf`."""
    if not text:
        return None
    line = _SPACES.sub(" ", text).strip(_JS_WHITESPACE)
    if not line:
        return None
    # PARITY: TypeScript counts UTF-16 units, so a title of characters outside the Basic Multilingual Plane (most emoji) is
    # cut after fewer characters there than here.
    if len(line) <= 60:
        return line
    return f"{line[:57].strip(_JS_WHITESPACE)}..."
