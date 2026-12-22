"""What the user is asked about a tool call, and what they decide. TypeScript: `@fadenstack/agents` `approvals.ts`. .NET:
`Fadenstack.Agents.Approvals`.

Lengths count code points here (TypeScript counts UTF-16 units; PORTING.md section 4): a limit keeps its number, and a cut never
splits a character.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Protocol

from fadenstack.agents.untrusted_content import remove_hidden
from fadenstack.client.tools.tool_modes import ToolClass

__all__ = [
    "DENY_ALL_APPROVALS",
    "MAX_REASON_CHARS",
    "ApprovalDecision",
    "ApprovalHandler",
    "ApprovalRequest",
    "ApprovalScope",
    "PermissionMode",
    "approvals_from",
    "clean_reason",
]

_JS_WHITESPACE: Final = (
    "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
"""What JavaScript's `String.prototype.trim` removes (Python's `str.strip` removes a slightly different set)."""


def js_trim(text: str) -> str:
    """JavaScript's `text.trim()`. Not in TypeScript's exports, where it is a builtin."""
    return text.strip(_JS_WHITESPACE)


_EMPTY: Final[Mapping[str, object]] = MappingProxyType({})


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalRequest:
    """A tool call that waits for the user. TypeScript: `ApprovalRequest`. .NET: `ApprovalRequest`."""

    call_id: str
    tool_name: str
    tool_class: ToolClass
    source: str
    """`host`, `mcp`, or `gateway` (a gateway tool the gateway holds for the user)."""
    reason: str
    """Why it asks: the tool mode, or the admin's message for a tool rule."""
    session_id: str | None = None
    """The session (`ChatSession.id`) the call belongs to. The SDK always sets it; it is absent only on a request a caller
    made by hand. A screen that shows several chats at once hands the request to the chat that owns it."""
    turn_id: str | None = None
    """The turn within that session the call belongs to."""
    server: str | None = None
    """The MCP server's label, for a tool from a local MCP server (`AgentTool.server`): the card names it."""
    read_only_hint: bool | None = None
    """The server's own hint that the tool only reads (`AgentTool.read_only_hint`); None when it gave none."""
    destructive_hint: bool | None = None
    """The server's own hint that the tool may delete or overwrite (`AgentTool.destructive_hint`); None when it gave none."""
    arguments: Mapping[str, object] = field(default_factory=lambda: _EMPTY)
    """The call's arguments, for the prompt. For a gateway tool: what the gateway's event carried (core 0.7.1 rc22), the JSON
    object's members, or, when the text was cut or is not a JSON object, one member `arguments` holding the text (see
    `arguments_shortened`); empty from an older gateway. .NET: `ApprovalRequest.Arguments`."""
    arguments_shortened: bool | None = None
    """`arguments` holds the call's text as one read-only value because it was cut (at most 8000 characters from the gateway)
    or is not a JSON object: the card says "The arguments are shortened." .NET: `ApprovalRequest.ArgumentsShortened`."""
    arguments_sha256: str | None = None
    """Internal. SHA-256 of the arguments' JSON text for the audit log and the server's events; None where the SDK never had
    the text."""
    can_allow_for_session: bool | None = None
    """Whether "Allow for this chat" may be offered. Never for a destructive or unclassified tool, nor for a call an admin's
    "Ask first" rule covers: those ask every time."""
    can_allow_always: bool | None = None
    """Whether "Allow always" may be offered: where "Allow for this chat" may."""
    grant_durations: tuple[timedelta, ...] | None = None
    """Durations offered for a server-held grant; None for individual/floor/destructive actions. TypeScript:
    `grantDurations` (milliseconds)."""
    required_by_rule: bool | None = None
    """An admin's "Ask first" rule covers the call: `reason` is the admin's message. It asks every time."""
    open_world: bool | None = None
    """The tool reaches outside the organisation (a web search, opening a page): what it is given goes to another site. The
    card says so instead of what its class means."""
    target: str | None = None
    """What the call acts on, as the tool describes it (`button "Send" on mail.example.com`): the card shows it, so the user
    sees what they allow, not only the arguments. None for a tool that does not say."""
    leads_outside: str | None = None
    """A link, a junction or a mount point led the place this call acts on out of the places of a work grant the gateway said
    covers it: this is where it really leads (`outside_grant` in the record). The card says so; the person is asked."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalDecision:
    """What the user decided. TypeScript: `ApprovalDecision` (the interface and the object of the same name, whose functions
    are the static methods here)."""

    approved: bool
    for_session: bool | None = None
    """Approve this tool for the rest of this session (in memory: not when the session is opened again). Taken only where the
    request offers it (`can_allow_for_session`); otherwise it approves this call only. TypeScript: `forSession`."""
    always: bool | None = None
    """Approve this tool on this device for good, until the approvals are reset. Taken only where the request offers it
    (`can_allow_always`); otherwise it approves this call only."""
    for_time: timedelta | None = None
    """Matches .NET's `ForTime`; JSON grant requests use whole minutes. TypeScript: `forTime` (milliseconds)."""
    reason: str | None = None

    @staticmethod
    def approve() -> ApprovalDecision:
        """TypeScript: `ApprovalDecision.approve`."""
        return ApprovalDecision(approved=True)

    @staticmethod
    def approve_for_session() -> ApprovalDecision:
        """TypeScript: `ApprovalDecision.approveForSession`."""
        return ApprovalDecision(approved=True, for_session=True)

    @staticmethod
    def approve_always() -> ApprovalDecision:
        """TypeScript: `ApprovalDecision.approveAlways`."""
        return ApprovalDecision(approved=True, always=True)

    @staticmethod
    def approve_for(duration: timedelta) -> ApprovalDecision:
        """TypeScript: `ApprovalDecision.approveFor`."""
        return ApprovalDecision(approved=True, for_time=duration)

    @staticmethod
    def deny(reason: str | None = None) -> ApprovalDecision:
        """TypeScript: `ApprovalDecision.deny`."""
        return ApprovalDecision(approved=False) if reason is None else ApprovalDecision(approved=False, reason=reason)


MAX_REASON_CHARS: Final = 500
"""The longest reason for declining that reaches the model and the transcript, in characters. .NET:
`ApprovalDecision.MaxReasonChars`."""

# Control characters (line breaks kept); the invisible or direction marks a text can hide something in go with `remove_hidden`.
_CONTROL_IN_A_REASON: Final = re.compile("[\u0000-\u0009\u000b-\u001f\u007f-\u009f]")


def clean_reason(reason: str | None) -> str | None:
    """The person's reason for declining as the model and the transcript get it: control characters and invisible or direction
    marks out (line breaks kept), trimmed, cut to `MAX_REASON_CHARS` (code points: a cut never splits a character); None when
    nothing is left. .NET: `ApprovalDecision.CleanReason`. TypeScript: `cleanReason`."""
    if reason is None:
        return None
    text = js_trim(_CONTROL_IN_A_REASON.sub("", remove_hidden(reason)))
    if len(text) == 0:
        return None
    return text[:MAX_REASON_CHARS]


class ApprovalScope(StrEnum):
    """What let a call that needed approval through: the user for this call, this chat, always, or a grant the server holds
    (Bypass too). TypeScript: the string union `ApprovalScope` (same values)."""

    ONCE = "once"
    CHAT = "chat"
    ALWAYS = "always"
    BYPASS = "bypass"
    GRANT = "grant"


class PermissionMode(StrEnum):
    """Whether the SDK asks (`ask`, the default) or asks the server for its Bypass (`bypass`): approvals off in the
    conversation, destructive and unclassified calls too, for a while, held by the server after a second sign-in
    (`AgentBuilder.use_step_up_handler`). Set in the app's code for development and trusted automation, never by a user; an
    admin's "Ask first" rule and a tool that asks every time still ask. Where the server does not offer Bypass, or there is no
    second sign-in, a session that would ask runs in `auto`. TypeScript: the string union `PermissionMode` (same values)."""

    ASK = "ask"
    BYPASS = "bypass"


class ApprovalHandler(Protocol):
    """Shows the prompt (a dialog, a card in the chat) and returns what the user decided. TypeScript: `ApprovalHandler`
    (without the `signal`: the task is cancelled instead)."""

    async def request(self, request: ApprovalRequest) -> ApprovalDecision: ...


class _DenyAllApprovals:
    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision.deny("Nobody is here to approve it.")


DENY_ALL_APPROVALS: Final[ApprovalHandler] = _DenyAllApprovals()
"""Nobody to ask: every call that needs approval is declined. The default. TypeScript: `denyAllApprovals`."""


class _FunctionApprovals:
    def __init__(self, ask: Callable[[ApprovalRequest], Awaitable[ApprovalDecision]]) -> None:
        self._ask = ask

    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        return await self._ask(request)


def approvals_from(ask: Callable[[ApprovalRequest], Awaitable[ApprovalDecision]]) -> ApprovalHandler:
    """An approval handler from a function. TypeScript: `approvalsFrom`."""
    return _FunctionApprovals(ask)
