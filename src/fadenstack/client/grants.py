"""Server-held grants and the second sign-in (step-up) that Bypass needs: their values, and how a server's answer is read.
TypeScript: `@fadenstack/client` `grants.ts`. .NET: `Fadenstack.Client` (`AgentGrant`).

Points in time are aware `datetime` values in UTC (PORTING.md §4; TypeScript keeps the server's text) and durations are
`timedelta` (TypeScript: `remainingS`, `expiresIn` and `interval` in seconds).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Any, Final, TypeVar, cast

from pydantic import BaseModel, ConfigDict

from fadenstack.client.errors import FadenstackError
from fadenstack.client.tools.tool_modes import ToolClass

__all__ = [
    "AgentGrant",
    "EvidenceLevel",
    "GrantClass",
    "GrantExtension",
    "GrantKind",
    "GrantList",
    "GrantReport",
    "GrantRequest",
    "GrantScope",
    "GrantStatus",
    "GrantStepUp",
    "GrantTarget",
    "GrantTargetType",
    "StepUpPoll",
    "StepUpPollError",
    "StepUpProof",
    "StepUpStarted",
    "grant_number",
    "grant_object",
    "grant_string",
    "to_agent_grant",
    "to_agent_grants",
    "to_wire_grant",
]


class GrantTargetType(StrEnum):
    """What a grant's target is. TypeScript: the union of `GrantTarget.type` (same values)."""

    DOCUMENT = "document"
    FOLDER = "folder"
    SITE = "site"
    APP = "app"
    DESK = "desk"


class GrantClass(StrEnum):
    """The classes of tool a grant may cover, and the actions on a target: reads and writes. TypeScript: the union
    `"read" | "write"` (same values)."""

    READ = "read"
    WRITE = "write"


class GrantKind(StrEnum):
    """What a grant is for. TypeScript: the union of `AgentGrant.kind` (same values)."""

    TIME = "time"
    WORK = "work"
    BYPASS = "bypass"


class GrantStatus(StrEnum):
    """Where a grant stands. TypeScript: the union of `AgentGrant.status` (same values)."""

    ACTIVE = "active"
    PAUSED = "paused"
    REVOKED = "revoked"
    EXPIRED = "expired"
    SPENT = "spent"


class EvidenceLevel(StrEnum):
    """What the server keeps of the calls a grant covers. TypeScript: the union of `AgentGrant.evidenceLevel` (same
    values)."""

    DECISIONS = "decisions"
    CALLS = "calls"
    RESULTS = "results"


class StepUpPollError(StrEnum):
    """What a step-up poll answers while there is no proof yet (RFC 8628). TypeScript: the union of `StepUpPoll.error` (same
    values)."""

    AUTHORIZATION_PENDING = "authorization_pending"
    SLOW_DOWN = "slow_down"
    ACCESS_DENIED = "access_denied"
    EXPIRED_TOKEN = "expired_token"  # noqa: S105  # an RFC 8628 error name
    INVALID_GRANT = "invalid_grant"


class GrantTarget(BaseModel):
    """What a work grant covers: a kind of target and the identifiers of the ones allowed. A wire model: `actions` not set
    is left out of the request, `None` is sent as null (as TypeScript's absent and `null`)."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    type: GrantTargetType
    identifiers: list[str]
    actions: list[GrantClass] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class GrantRequest:
    """What to ask the server for (`AgentResource.create_grant`)."""

    kind: GrantKind
    minutes: int
    tools: list[str] | None = None
    classes: list[GrantClass] | None = None
    targets: list[GrantTarget] | None = None
    max_calls: int | None = None
    """TypeScript: `maxCalls`."""
    conversation: bool | None = None
    shown_text_sha256: str | None = None
    """TypeScript: `shownTextSha256`."""
    reason: str | None = None
    client_version: str | None = None
    """TypeScript: `clientVersion`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GrantExtension:
    """What to extend a grant by (`AgentResource.extend_grant`)."""

    minutes: int | None = None
    targets: list[GrantTarget] | None = None
    shown_text_sha256: str | None = None
    """TypeScript: `shownTextSha256`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GrantScope:
    """What a grant covers, as the server returned it."""

    tools: list[str] | None = None
    classes: list[ToolClass] | None = None
    targets: list[GrantTarget] | None = None


@dataclass(frozen=True, slots=True)
class GrantStepUp:
    """The second sign-in a grant rests on."""

    method: str
    provider: str | None
    at: datetime | None


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentGrant:
    """A grant the server holds for this agent, device and user."""

    id: str
    kind: GrantKind
    status: GrantStatus
    agent_id: str
    agent_version: int
    device_id: str
    conversation_id: str | None
    scope: GrantScope
    issued_at: datetime | None
    expires_at: datetime
    remaining: timedelta
    """Display only: freshness/permission must always be checked with the server. TypeScript: `remainingS`."""
    max_calls: int | None
    calls_used: int
    paused_at: datetime | None
    revoked_at: datetime | None
    revoked_by: str | None
    evidence_level: EvidenceLevel
    step_up: GrantStepUp | None
    server_now: datetime
    narrowed: list[str]


@dataclass(frozen=True, slots=True)
class GrantList:
    """The grants the server holds, and the server's clock."""

    data: list[AgentGrant]
    server_now: datetime


@dataclass(frozen=True, slots=True)
class GrantReport:
    """What the server found when a device reported the calls a grant covered."""

    matched: int
    device_only: int
    gateway_only: int


@dataclass(frozen=True, slots=True)
class StepUpStarted:
    """A second sign-in the server started (RFC 8628)."""

    step_up_code: str
    """In-memory only. Never log or persist."""
    user_code: str
    verification_uri: str
    verification_uri_complete: str
    expires_in: timedelta
    interval: timedelta


@dataclass(frozen=True, slots=True)
class StepUpProof:
    """The proof of a second sign-in."""

    proof: str
    expires_in: timedelta
    signed_in_at: datetime
    method: str


@dataclass(frozen=True, slots=True)
class StepUpPoll:
    """The named equivalent of .NET's (Proof, Error, Interval) polling result."""

    proof: StepUpProof | None
    error: StepUpPollError | None
    interval: timedelta | None


_E = TypeVar("_E", bound=StrEnum)

_MISSING: Final = object()
"""A key the server did not send (TypeScript's `undefined`, which is not a `null` the server did send)."""

_MAX_SAFE_INTEGER: Final = 2**53 - 1
_INVALID_RESPONSE: Final = "Invalid grant response."


def grant_object(v: object) -> dict[str, Any]:
    """The JSON object, or a `FadenstackError`. TypeScript: `grantObject`."""
    if not isinstance(v, dict):
        raise FadenstackError(_INVALID_RESPONSE)
    return cast("dict[str, Any]", v)


def grant_string(v: object) -> str:
    """The non-empty text, or a `FadenstackError`. TypeScript: `grantString`."""
    if not isinstance(v, str) or not v:
        raise FadenstackError(_INVALID_RESPONSE)
    return v


def _safe_integer(v: object) -> int | None:
    """JavaScript's `Number.isSafeInteger` for a JSON number (`5.0` is the integer 5 there)."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v if abs(v) <= _MAX_SAFE_INTEGER else None
    if isinstance(v, float) and math.isfinite(v) and v.is_integer() and abs(v) <= _MAX_SAFE_INTEGER:
        return int(v)
    return None


def grant_number(v: object) -> int:
    """The whole number from zero up, or a `FadenstackError`. TypeScript: `grantNumber`."""
    n = _safe_integer(v)
    if n is None or n < 0:
        raise FadenstackError(_INVALID_RESPONSE)
    return n


def _nullable(v: object) -> str | None:
    return None if v is None else grant_string(v)


def _date(v: object) -> datetime:
    s = grant_string(v)
    parsed = _parse_date(s)
    if parsed is None:
        raise FadenstackError("Invalid grant response timestamp.")
    return parsed


def _parse_date(text: str) -> datetime | None:
    """A time as the server writes it (ISO 8601), as an aware UTC `datetime`; None when it is no time."""
    parsed: datetime | None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def grant_date(v: object) -> datetime:
    """The server's time text as an aware UTC `datetime`, or a `FadenstackError`. Not in TypeScript, which keeps the server's
    text (`signedInAt`); the Python value is a `datetime` (PORTING.md section 4)."""
    return _date(v)


def _nullable_date(v: object) -> datetime | None:
    return None if v is None else _date(v)


def _member(v: object, allowed: type[_E]) -> _E:
    if not isinstance(v, str) or v not in {m.value for m in allowed}:
        raise FadenstackError("Invalid grant response enum.")
    return allowed(v)


def _list(v: object) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(x, str) and len(x) > 0 for x in cast("list[object]", v)):
        raise FadenstackError("Invalid grant response list.")
    return list(cast("list[str]", v))


def _targets(v: object) -> list[GrantTarget]:
    if not isinstance(v, list):
        raise FadenstackError("Invalid grant targets.")
    parsed: list[GrantTarget] = []
    for raw in cast("list[object]", v):
        t = grant_object(raw)
        identifiers = _list(t.get("identifiers"))
        if not identifiers:
            raise FadenstackError("Invalid grant targets.")
        target_type = _member(t.get("type"), GrantTargetType)
        if "actions" not in t:
            parsed.append(GrantTarget(type=target_type, identifiers=identifiers))
        elif t["actions"] is None:
            parsed.append(GrantTarget(type=target_type, identifiers=identifiers, actions=None))
        else:
            actions = [_member(x, GrantClass) for x in _list(t["actions"])]
            parsed.append(GrantTarget(type=target_type, identifiers=identifiers, actions=actions))
    return parsed


def to_agent_grant(value: object, server_now: str | None = None) -> AgentGrant:
    """A response is data, not a native-access permit. Reject malformed authority, never default to active. TypeScript:
    `toAgentGrant`."""
    g = grant_object(value)
    scope = grant_object(g.get("scope", _MISSING))
    step = None if g.get("step_up") is None else grant_object(g["step_up"])
    kind = _member(g.get("kind"), GrantKind)
    parsed_scope = GrantScope(
        tools=None if "tools" not in scope else _list(scope["tools"]),
        classes=None if "classes" not in scope else [_member(x, ToolClass) for x in _list(scope["classes"])],
        targets=None if "targets" not in scope else _targets(scope["targets"]),
    )
    if (
        (kind == GrantKind.TIME and not parsed_scope.tools)
        or (kind == GrantKind.WORK and (not parsed_scope.targets or not parsed_scope.classes))
        or (kind == GrantKind.BYPASS and not parsed_scope.classes)
    ):
        raise FadenstackError("Invalid grant scope.")
    max_calls = g.get("max_calls", _MISSING)
    return AgentGrant(
        id=grant_string(g.get("id")),
        kind=kind,
        status=_member(g.get("status"), GrantStatus),
        agent_id=grant_string(g.get("agent_id")),
        agent_version=grant_number(g.get("agent_version")),
        device_id=grant_string(g.get("device_id")),
        conversation_id=_nullable(g.get("conversation_id", _MISSING)),
        scope=parsed_scope,
        issued_at=_nullable_date(g.get("issued_at", _MISSING)),
        expires_at=_date(g.get("expires_at")),
        remaining=timedelta(seconds=grant_number(g.get("remaining_s"))),
        max_calls=None if max_calls is None else grant_number(max_calls),
        calls_used=grant_number(g.get("calls_used")),
        paused_at=_nullable_date(g.get("paused_at", _MISSING)),
        revoked_at=_nullable_date(g.get("revoked_at", _MISSING)),
        revoked_by=_nullable(g.get("revoked_by", _MISSING)),
        evidence_level=_member(g.get("evidence_level"), EvidenceLevel),
        step_up=None
        if step is None
        else GrantStepUp(
            method=grant_string(step.get("method")),
            provider=_nullable(step.get("provider", _MISSING)),
            at=_nullable_date(step.get("at", _MISSING)),
        ),
        server_now=_date(server_now if server_now is not None else g.get("server_now")),
        narrowed=[] if "narrowed" not in g else _list(g["narrowed"]),
    )


def to_agent_grants(values: list[object], server_now: str) -> list[AgentGrant]:
    """A list from the server. A grant this SDK cannot read -- a later kind, status or evidence level, or a malformed one --
    is left out: it covers nothing here. The others stand, so one new value does not take every grant away. TypeScript:
    `toAgentGrants`."""
    grants: list[AgentGrant] = []
    for value in values:
        try:
            grants.append(to_agent_grant(value, server_now))
        except FadenstackError:
            continue  # left out, as above
    return grants


def to_wire_grant(request: GrantRequest) -> dict[str, Any]:
    """A grant request in the server's snake_case shape, without the fields that are not set. TypeScript: `toWireGrant`."""
    wire: dict[str, Any] = {"kind": request.kind.value, "minutes": request.minutes}
    if request.tools is not None:
        wire["tools"] = request.tools
    if request.classes is not None:
        wire["classes"] = [c.value for c in request.classes]
    if request.targets is not None:
        wire["targets"] = [t.model_dump(mode="json", exclude_unset=True) for t in request.targets]
    if request.max_calls is not None:
        wire["max_calls"] = request.max_calls
    if request.conversation is not None:
        wire["conversation"] = request.conversation
    if request.shown_text_sha256 is not None:
        wire["shown_text_sha256"] = request.shown_text_sha256
    if request.reason is not None:
        wire["reason"] = request.reason
    if request.client_version is not None:
        wire["client_version"] = request.client_version
    return wire
