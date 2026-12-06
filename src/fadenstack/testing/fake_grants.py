"""The gateway's grants (`/v1/agents/{agent}/grants`) and the backend's second sign-in (`/api/agent-tokens/step-ups`), as far as
the SDK sees them: made, listed, ended, paused, resumed, extended within the longest grant from their start, reported. Ids are
`g-1`, `g-2`...; times are `server_now`'s, which tests set apart from the device's clock. Port of the .NET SDK's `FakeGrants`
(tests/Fadenstack.Agents.Tests), on the same wire.

TypeScript: `@fadenstack/testing` `fakeGrants.ts`. Times are aware UTC `datetime`s (TypeScript: ms since the epoch).
"""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any, Final, Literal, cast

__all__ = [
    "DEFAULT_APPROVALS",
    "FakeGrantReply",
    "FakeGrantRequest",
    "FakeGrants",
    "FakeGrantsOptions",
    "FakeReport",
    "FakeStepUp",
]

Wire = dict[str, Any]

DEFAULT_APPROVALS: Final[Mapping[str, object]] = MappingProxyType(
    {"standing": None, "longest_grant_minutes": 120, "grant_classes": ["read", "write"]}
)
"""The `approvals` the profile shows unless a test says otherwise."""

_REST: Final = re.compile(r"^(?:/([^/]+)(?:/(pause|resume|extend|report))?)?$")


@dataclass(frozen=True, slots=True)
class FakeGrantsOptions:
    """What a `FakeGrants` is made with."""

    approvals: Mapping[str, object] | None = None
    """The agent's `approvals` in the profile, as the wire has it. `bypass` in it is what the server would offer to a client
    that announced the flow; it is left out of the profile for a client that did not."""


@dataclass(frozen=True, slots=True)
class FakeGrantRequest:
    """A request the fake got, for assertions."""

    json: Wire
    headers: dict[str, str]


@dataclass(frozen=True, slots=True)
class FakeGrantReply:
    status: int
    body: object
    headers: dict[str, str] | None = None


@dataclass(frozen=True, slots=True)
class FakeStepUp:
    """A second sign-in the device started, and what it asked the page to show as the longest time."""

    longest: int | float | None


@dataclass(frozen=True, slots=True)
class FakeReport:
    """A report of a turn in Bypass (L-61): the grant, and the calls the device said it ran."""

    grant: str
    calls: list[str]


def _iso(moment: datetime) -> str:
    """`Date.toISOString()`: UTC, milliseconds, a `Z`."""
    utc = moment.astimezone(UTC)
    return f"{utc.year:04d}-{utc:%m-%dT%H:%M:%S}.{utc.microsecond // 1000:03d}Z"


def _parse(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


def _reply(status: int, body: object, headers: dict[str, str] | None = None) -> FakeGrantReply:
    return FakeGrantReply(status, body, headers)


def _error(status: int, code: str, message: str, type_: str = "invalid_request_error") -> FakeGrantReply:
    return _reply(status, {"error": {"message": message, "type": type_, "param": None, "code": code}})


def _number(value: object) -> float:
    """JavaScript's `Number(value)` for what a test sends (a number, or text of one); NaN otherwise."""
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value) if value.strip() else 0.0
        except ValueError:
            return math.nan
    return math.nan


class FakeGrants:
    """The server's side of the grants and the second sign-in. `FakeGateway(grants=...)` makes one; `gateway.grants` is it."""

    def __init__(  # noqa: PLR0915 -- the fake's settings
        self, agent_id: str, agent_version: int, options: FakeGrantsOptions | None = None
    ) -> None:
        """`agent_id`: the agent the grants belong to; `agent_version` its version."""
        approvals = options.approvals if options is not None else None
        self.agent_id = agent_id
        self.agent_version = agent_version
        self.approvals: dict[str, object] = copy.deepcopy(dict(approvals if approvals is not None else DEFAULT_APPROVALS))
        """The `approvals` the profile shows."""
        self.server_now: datetime = datetime.now(UTC) + timedelta(seconds=60)
        """The server's clock: a minute ahead of the device's unless a test says otherwise."""
        self.refuse: str | None = None
        """The server's refusal of the next grants, as its error code (e.g. `grant_not_offered`); None: it grants."""
        self.refuse_status = 403
        """The status of that refusal."""
        self.longest_minutes: float = 120
        self.evidence_level: str | None = None
        """What new grants record of their calls; None: `decisions` for a time grant, else `calls`."""
        self.step_up_outcome: Literal["approved", "denied", "expired"] = "approved"
        """How the person answers in the browser: `approved`, `denied` or `expired` (nobody in time)."""
        self.pending_polls = 0
        """How many polls answer `authorization_pending` before the outcome."""
        self.slow_down: int | float | None = None
        """When set, the first poll after the pending ones answers `slow_down` with this interval."""
        self.step_up_origin: str | None = None
        """The address the second sign-in's pages are given at; None: the server's own origin."""
        self.refuse_resume: int | None = None
        """The resume of a paused Bypass, as the gateway may refuse it: 403 (ends), 404 (the kill switch), 503."""
        self.can_say_why = True
        """False: `GET .../grants/{id}` answers 404, as an older server that cannot say why a grant ended."""
        self.pause_offline = False
        """True: pauses and revokes answer 503, as when the server cannot be reached (the device cannot tell it)."""
        self.resume_ends_by: str | None = None
        """Who the server names as ending a Bypass whose resume it refuses (403, 404); None: `limit`, `kill_switch`."""
        self.revoke_offline = False
        self.tamper: Callable[[Wire], None] | None = None
        """Changes the grant the server is about to store, as a faulty or hostile server might."""
        self.tamper_shown: Callable[[Wire], None] | None = None
        """Changes every grant the server shows (made, read or listed)."""
        self.step_ups: list[FakeStepUp] = []
        """The step-ups the device started, and what each asked the page to show as the longest time."""
        self.polls = 0
        """The polls the device sent."""
        self.made: list[FakeGrantRequest] = []
        """The requests that made grants."""
        self.extensions: list[FakeGrantRequest] = []
        self.reports: list[FakeReport] = []
        """The reports of turns in Bypass (L-61): the grant, and the calls the device said it ran."""
        self.poll_requests: list[Wire] = []
        """The requests that polled, as sent."""
        self._grants: list[Wire] = []
        self._proofs: set[str] = set()
        self._pending = 0
        self._device = "device-1"

    def note_device(self, device_id: str) -> None:
        """The device the grants are shown for (the signed-in device that last asked the profile or the grants)."""
        self._device = device_id

    @property
    def step_ups_started(self) -> int:
        return len(self.step_ups)

    def proofs_go_stale(self) -> None:
        """The server takes no proof it gave out before (they are older than 5 minutes by its clock)."""
        self._proofs.clear()

    def status(self, grant_id: str) -> str:
        return str(self._find(grant_id)["status"])

    def hold(self, kind: str, scope: Wire, minutes: float = 30, status: str = "active") -> str:
        """A grant held on the server without the device having made it (another app on the device, the console)."""
        grant = self._new(kind, scope, minutes)
        grant["status"] = status
        grant["calls_used"] = 1  # the gateway counted the call it says the grant covers
        return str(grant["id"])

    def end(self, grant_id: str, by: str) -> None:
        """The server ends a grant on its own: `admin`, `kill_switch`, `limit`, `person`. The device learns it from the next
        list."""
        grant = self._find(grant_id)
        grant["status"] = "revoked"
        grant["revoked_by"] = by
        grant["revoked_at"] = _iso(self.server_now)

    def end_all(self, by: str) -> None:
        """The server ends every running grant (the off-switch: `agent_turned_off`)."""
        for grant in self._grants:
            if grant["status"] in ("active", "paused"):
                self.end(str(grant["id"]), by)

    def snapshot(self) -> Wire:
        """The value of a stream's `faden.grants`: the live grants, as the gateway sends them."""
        return {"serverNow": _iso(self.server_now), "grants": [self._shown(g) for g in self._live()]}

    def profile_approvals(self, supports: str | None) -> Wire:
        """The profile's `approvals`: the Bypass block only for a client that announced the whole flow."""
        names = [s.strip() for s in (supports or "").split(",")]
        announced = "tool_mode.bypass" in names and "bypass.step_up" in names
        rest = {k: v for k, v in self.approvals.items() if k != "bypass"}
        if announced and "bypass" in self.approvals:
            rest["bypass"] = self.approvals["bypass"]
        return rest

    def _live(self) -> list[Wire]:
        return [g for g in self._grants if g["status"] in ("active", "paused")]

    def _find(self, grant_id: str) -> Wire:
        for grant in self._grants:
            if grant["id"] == grant_id:
                return grant
        raise LookupError(f"No grant {grant_id}.")

    def _new(self, kind: str, scope: Wire, minutes: float) -> Wire:
        issued = self.server_now
        grant: Wire = {
            "object": "agent.grant",
            "id": f"g-{len(self._grants) + 1}",
            "kind": kind,
            "status": "active",
            "scope": scope,
            "issued_at": _iso(issued),
            "expires_at": _iso(self.server_now + timedelta(minutes=minutes)),
            "max_calls": None,
            "calls_used": 0,
            "agent_id": self.agent_id,
            "agent_version": self.agent_version,
            "device_id": None,
            "narrowed": [],
            "evidence_level": self.evidence_level or ("decisions" if kind == "time" else "calls"),
            "conversation_id": None,
            "paused_at": None,
            "revoked_at": None,
            "revoked_by": None,
            "step_up": {"method": "password", "provider": None, "at": _iso(issued)} if kind == "bypass" else None,
        }
        self._grants.append(grant)
        return grant

    def _shown(self, grant: Wire) -> Wire:
        remaining = (_parse(str(grant["expires_at"])) - self.server_now).total_seconds()
        shown: Wire = {
            **grant,
            "device_id": grant["device_id"] if grant["device_id"] is not None else self._device,
            "server_now": _iso(self.server_now),
            "remaining_s": max(0, math.floor(remaining)),
        }
        if self.tamper_shown is not None:
            self.tamper_shown(shown)
        return shown

    def _change(self, grant_id: str, change: Callable[[Wire], None]) -> FakeGrantReply:
        grant = next((g for g in self._grants if g["id"] == grant_id), None)
        if grant is None:
            return _error(404, "grant_not_found", "You have no such grant.")
        change(grant)
        return _reply(200, self._shown(grant))

    # -- the second sign-in for Bypass -------------------------------------------------------------

    def start_step_up(self, body: Wire, origin: str) -> FakeGrantReply:
        self._pending = 0
        longest = body.get("longest_minutes")
        self.step_ups.append(FakeStepUp(longest if isinstance(longest, int | float) and not isinstance(longest, bool) else None))
        at = self.step_up_origin if self.step_up_origin is not None else origin
        return _reply(
            201,
            {
                "step_up_code": f"device-code-{len(self.step_ups)}",
                "user_code": "BCDF-GHJK",
                "verification_uri": f"{at}/step-up",
                "verification_uri_complete": f"{at}/step-up#code=BCDF-GHJK",
                "expires_in": 600,
                "interval": 1,
            },
        )

    def poll_step_up(self, body: Wire) -> FakeGrantReply:
        self.polls += 1
        self.poll_requests.append(body)
        pending = self._pending
        self._pending += 1
        if pending < self.pending_polls:
            return _reply(400, {"error": "authorization_pending", "error_description": "Waiting."})
        if self.slow_down is not None:
            interval = self.slow_down
            self.slow_down = None
            self._pending -= 1
            return _reply(400, {"error": "slow_down", "error_description": "Slower.", "interval": interval})
        if self.step_up_outcome != "approved":
            return _reply(
                400,
                {
                    "error": "access_denied" if self.step_up_outcome == "denied" else "expired_token",
                    "error_description": "No.",
                },
            )
        proof = f"proof-{len(self._proofs) + 1}-{body.get('step_up_code')}"
        self._proofs.add(proof)
        return _reply(200, {"proof": proof, "expires_in": 290, "signed_in_at": _iso(self.server_now), "method": "password"})

    def _challenge(self, headers: Mapping[str, str]) -> FakeGrantReply | None:
        """A Bypass grant needs a proof this server gave out (RFC 9470's challenge otherwise), as the gateway checks."""
        proof = headers.get("x-faden-step-up")
        if proof and proof in self._proofs:
            return None
        return _reply(
            401,
            {
                "error": {
                    "message": "Switching Bypass on needs a fresh sign-in.",
                    "type": "authentication_error",
                    "code": "bypass_step_up_required",
                },
                "step_up": {"max_age": 300, "reason": "missing", "start": "/api/agent-tokens/step-ups"},
            },
            {"www-authenticate": 'Bearer error="insufficient_user_authentication", max_age="300"'},
        )

    # -- the grants -------------------------------------------------------------------------------------

    def handle(self, method: str, rest: str, body: Wire, headers: Mapping[str, str], device_id: str) -> FakeGrantReply:
        """`rest` is what follows `grants`: "", "/g-1", "/g-1/pause"..."""
        self._device = device_id
        match = _REST.fullmatch(rest)
        if match is None:
            return _reply(404, {"detail": "Not Found"})
        grant_id, action = match.group(1), match.group(2)
        if grant_id is None:
            if method == "GET":
                return _reply(
                    200,
                    {
                        "object": "list",
                        "data": [self._shown(g) for g in self._live()],
                        "server_now": _iso(self.server_now),
                    },
                )
            if method == "POST":
                return self._create(body, headers)
            return _reply(405, {"detail": "Method Not Allowed"})
        if action is None:
            if method == "GET":
                return self._change(grant_id, lambda _g: None) if self.can_say_why else _reply(404, {"detail": "Not Found"})
            if method == "DELETE":
                if self.revoke_offline:
                    return _error(503, "unavailable", "Out of reach.")

                def revoke(g: Wire) -> None:
                    g["status"] = "revoked"
                    g["revoked_at"] = _iso(self.server_now)
                    g["revoked_by"] = g["revoked_by"] if g["revoked_by"] is not None else "person"

                return self._change(grant_id, revoke)
        if method != "POST":
            return _reply(405, {"detail": "Method Not Allowed"})
        if action == "pause" and self.pause_offline:
            return _error(503, "unavailable", "Out of reach.")
        if action == "pause":

            def pause(g: Wire) -> None:
                g["status"] = "paused"
                g["paused_at"] = _iso(self.server_now)

            return self._change(grant_id, pause)
        if action == "resume":
            return self._resume(grant_id)
        if action == "extend":
            return self._extend(grant_id, body)
        if action == "report":
            listed = body.get("calls")
            calls = [str(c) for c in cast("list[object]", listed)] if isinstance(listed, list) else []
            self.reports.append(FakeReport(grant_id, calls))
            return _reply(200, {"object": "agent.grant_report", "matched": len(calls), "device_only": 0, "gateway_only": 0})
        return _reply(404, {"detail": "Not Found"})

    def _resume(self, grant_id: str) -> FakeGrantReply:
        found = next((g for g in self._grants if g["id"] == grant_id), None)
        if self.refuse_resume is not None and found is not None and found["kind"] == "bypass":
            if self.refuse_resume in (403, 404):
                found["status"] = "revoked"
                found["revoked_by"] = self.resume_ends_by or ("limit" if self.refuse_resume == 403 else "kill_switch")
            code = (
                "bypass_not_allowed"
                if self.refuse_resume == 403
                else "grant_not_found"
                if self.refuse_resume == 404
                else "grant_limits_unavailable"
            )
            return _error(self.refuse_resume, code, "Not now.")

        def resume(g: Wire) -> None:
            g["status"] = "active"
            g["paused_at"] = None

        return self._change(grant_id, resume)

    def _extend(self, grant_id: str, body: Wire) -> FakeGrantReply:
        """More time within the longest grant from its start; a Bypass grant is refused, as the gateway does."""
        found = next((g for g in self._grants if g["id"] == grant_id), None)
        if found is not None and found["kind"] == "bypass":
            return _error(409, "bypass_not_extendable", "A Bypass grant is not extended.")
        self.extensions.append(FakeGrantRequest(body, {}))

        def extend(grant: Wire) -> None:
            minutes_value = body.get("minutes")
            minutes = minutes_value if isinstance(minutes_value, int | float) and not isinstance(minutes_value, bool) else 0
            issued = _parse(str(grant["issued_at"]))
            wanted = _parse(str(grant["expires_at"])) + timedelta(minutes=minutes)
            cap = issued + timedelta(minutes=self.longest_minutes)
            grant["expires_at"] = _iso(min(wanted, cap))
            grant["narrowed"] = ["minutes"] if wanted > cap else []
            targets = body.get("targets")
            if isinstance(targets, list) and targets and grant["kind"] == "work":
                scope: Wire = grant["scope"]
                scope["targets"] = [*scope["targets"], *targets]

        return self._change(grant_id, extend)

    def _create(self, body: Wire, headers: Mapping[str, str]) -> FakeGrantReply:
        if self.refuse is not None:
            return _error(self.refuse_status, self.refuse, "Not offered.", "permission_error")
        kind = str(body.get("kind"))
        if kind == "bypass":
            challenge = self._challenge(headers)
            if challenge is not None:
                return challenge
        self.made.append(FakeGrantRequest(body, dict(headers.items())))
        minutes = _number(body.get("minutes"))
        scope: Wire = (
            {"tools": body.get("tools")}
            if kind == "time"
            else {"classes": ["read", "write", "destructive", "unknown"]}
            if kind == "bypass"
            else {"classes": body.get("classes"), "targets": body.get("targets")}
        )
        grant = self._new(kind, scope, min(minutes, self.longest_minutes))
        grant["conversation_id"] = (
            headers.get("x-faden-conversation-id") if kind in ("work", "bypass") or body.get("conversation") is True else None
        )
        grant["narrowed"] = ["minutes"] if minutes > self.longest_minutes else []
        if self.tamper is not None:
            self.tamper(grant)
        return _reply(201, self._shown(grant))
