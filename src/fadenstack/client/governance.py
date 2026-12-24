"""How a turn ended, and what the person is told about a refusal. TypeScript: `@fadenstack/client` `governance.ts`.
.NET: `Fadenstack.Client/Governance/Outcomes.cs`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Any, cast

__all__ = ["ChatOutcome", "GovernanceNotice", "is_refusal", "read_notice"]


class ChatOutcome(StrEnum):
    """How a turn ended. A refusal is part of the result, not an error: the person sees the notice on the turn and goes
    on in the same session. TypeScript: the string union `ChatOutcome` (same values)."""

    COMPLETED = "completed"
    PROMPT_BLOCKED = "prompt_blocked"
    """An input check refused the prompt; nothing of it reached a model."""
    RESPONSE_BLOCKED = "response_blocked"
    """An output check stopped the answer; tool calls in it are never run."""
    TOOL_DENIED = "tool_denied"
    """At least one tool call was refused (the answer may still be complete)."""
    RATE_LIMITED = "rate_limited"
    """A limit applied (429); the notice carries the server's message."""
    AGENT_DISABLED = "agent_disabled"
    """The organisation turned the agent off (`agent_disabled`): the turn ended at once, or was refused without a
    request."""


@dataclass(frozen=True, slots=True)
class GovernanceNotice:
    """What the person is told about a refusal, and what an auditor finds it by. TypeScript: `GovernanceNotice`."""

    outcome: str
    """`prompt_blocked`, `response_blocked`, `tool_denied`, `rate_limited`, `round_limit`, `empty_answer`, ..."""
    message: str
    """The admin's message for the policy: what the person is told."""
    stage: str | None = None
    """`input`, `output`, `tool`."""
    category: str | None = None
    decision_id: str | None = None
    request_id: str | None = None
    retry_after: timedelta | None = None
    """For a limit (429): when to try again. TypeScript: `retryAfterMs`."""
    code: str | None = None
    """For a limit (429): which limit applied, the server's or the endpoint's own code (`shared_ai_busy`, `rate_limit_exceeded`,
    ...), only when it is a plain token (`A-Za-z0-9_.:-`, at most 64 characters). An app can say it in the person's language;
    `message` stays the SDK's English line. Kept in the chat's history. TypeScript: `code`. .NET: `GovernanceNotice.Code`."""


def read_notice(value: Any, retry_after: timedelta | None = None) -> GovernanceNotice:
    """A notice from the gateway's `governance` object (snake_case on the wire). Fields that are not strings are left
    out. TypeScript: `readNotice`."""
    g = cast("dict[str, Any]", value) if isinstance(value, dict) else {}

    def s(key: str) -> str | None:
        item = g.get(key)
        return item if isinstance(item, str) else None

    return GovernanceNotice(
        outcome=s("outcome") or "",
        message=s("message") or "",
        stage=s("stage"),
        category=s("category"),
        decision_id=s("decision_id"),
        request_id=s("request_id"),
        retry_after=retry_after,
    )


def is_refusal(outcome: str | None) -> bool:
    """Only these two outcomes refuse a turn (the prompt, or the answer). Any other outcome the gateway may send later
    informs and the turn goes on; an outcome nobody knows is not a refusal. TypeScript: `isRefusal`."""
    return outcome in (ChatOutcome.PROMPT_BLOCKED, ChatOutcome.RESPONSE_BLOCKED)
