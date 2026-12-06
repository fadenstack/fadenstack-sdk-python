"""Server-held grants: the grant card (the offer the app shows and the person's answer), the device's copy of what the server
holds, and the check that a call is covered by one (ASVS 5.0 5.3.2 for the places a call names; 7.5.3 for the second sign-in
Bypass needs). TypeScript: `@fadenstack/agents` `grants.ts`. .NET: `Fadenstack.Agents/Approvals/Grants.cs` (`AgentGrants`,
`GrantOffer`, `GrantAnswer`, `IGrantHandler`).

Durations are `timedelta` (TypeScript: milliseconds, the equivalent of .NET's `TimeSpan`); wire values remain minutes. Points in
time are aware UTC `datetime` values. The `signal` parameters of TypeScript have no counterpart: Python cancels the task.

PARITY: TypeScript's `Error` for a refusal on this device (a grant not offered, a Bypass that is not extended, a returned grant
that exceeds the request) is a `RuntimeError` here, as .NET's `InvalidOperationException` is: it is the state that refuses, not
a bad value (PORTING.md section 5).

PARITY: `REASON_LENGTH` counts code points, not UTF-16 units (PORTING.md section 4), so a reason is cut to 500 characters and
never inside one.

PARITY: `client_version` names this SDK as `fadenstack.agents/<version>` (TypeScript: `@fadenstack/agents/<version>`, .NET:
`Fadenstack.Agents/<version>`): the name of the package that sends it.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, ClassVar, Final, Literal, NamedTuple, Protocol, TypeGuard

from fadenstack.agents.grant_paths import is_local_path, lies, named, names_path
from fadenstack.agents.step_up import BypassSignInError, StepUpStage
from fadenstack.client import (
    SDK_VERSION,
    AgentGrant,
    ApprovalSettings,
    FadenstackApiError,
    FadenstackAuthenticationError,
    FadenstackError,
    GrantExtension,
    GrantReport,
    GrantRequest,
    ToolClass,
    bytes_sha256,
    to_agent_grants,
)
from fadenstack.client.grants import GrantKind, GrantStatus, GrantTarget, GrantTargetType, grant_date

if TYPE_CHECKING:
    from fadenstack.agents.agent import FadenstackAgent

__all__ = [
    "REASON_LENGTH",
    "STEP_UP_REQUIRED",
    "AgentGrants",
    "GrantAnswer",
    "GrantCall",
    "GrantHandler",
    "GrantOffer",
    "GrantPlace",
    "GrantPlaceResolver",
    "GrantVerdict",
    "NotResumed",
    "cut_reason",
    "is_grant_handler",
]

_BACKSLASH: Final = chr(92)
_PATH_SEPARATORS: Final = re.compile("[/" + _BACKSLASH + _BACKSLASH + "]")


@dataclass(frozen=True, slots=True)
class GrantPlace:
    """A place a grant covers, as a card shows it: its kind, its identifier and the label the person reads. Make one with
    `document`, `folder`, `site`, `app` or `desk`."""

    type: GrantTargetType
    identifier: str
    label: str

    @staticmethod
    def document(identifier: str, label: str | None = None) -> GrantPlace:
        """A document; the label is the last part of its path unless given."""
        shown = label if label is not None else (_PATH_SEPARATORS.split(identifier)[-1] or identifier)
        return GrantPlace(GrantTargetType.DOCUMENT, identifier, shown)

    @staticmethod
    def folder(identifier: str, label: str | None = None) -> GrantPlace:
        """A folder."""
        return GrantPlace(GrantTargetType.FOLDER, identifier, label if label is not None else identifier)

    @staticmethod
    def site(identifier: str, label: str | None = None) -> GrantPlace:
        """A site."""
        return GrantPlace(GrantTargetType.SITE, identifier, label if label is not None else identifier)

    @staticmethod
    def app(identifier: str, label: str) -> GrantPlace:
        """An app."""
        return GrantPlace(GrantTargetType.APP, identifier, label)

    @staticmethod
    def desk(identifier: str, label: str) -> GrantPlace:
        """A desk."""
        return GrantPlace(GrantTargetType.DESK, identifier, label)


def _targets_of(places: Sequence[GrantPlace]) -> list[GrantTarget]:
    """One target per kind of place, each place once, as .NET sends them."""
    by_type: dict[GrantTargetType, list[str]] = {}
    for place in places:
        identifiers = by_type.setdefault(place.type, [])
        if place.identifier not in identifiers:
            identifiers.append(place.identifier)
    return [GrantTarget(type=kind, identifiers=identifiers) for kind, identifiers in by_type.items()]


def _minutes_of(duration: timedelta) -> int:
    """The minutes the server is asked for: at least one, a part of a minute counted as a whole one."""
    return max(1, -(-duration // timedelta(minutes=1)))


GrantPlaceResolver = Callable[[GrantPlace], Awaitable[GrantPlace | None]]
"""Resolve using native authority; None means no certified work-grant coverage. Never follow arbitrary URLs here. For a place
that names a path on the device (a document, a folder, an app) the resolver must give the canonical path as the operating system
reports it, every link, junction and mount point on the way resolved, a file that does not exist yet below the real path of the
part that does; the SDK then asks whether the real place lies in a real target (`outside_grant` when it does not)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GrantCall:
    """A tool call to be checked against a grant."""

    call_id: str
    """TypeScript: `callId`."""
    conversation_id: str
    """TypeScript: `conversationId`."""
    turn_id: str
    """TypeScript: `turnId`."""
    tool_name: str
    """TypeScript: `toolName`."""
    tool_class: ToolClass
    """TypeScript: `toolClass`."""
    arguments: Mapping[str, object]
    required_by_rule: bool
    """TypeScript: `requiredByRule`."""
    in_bypass: bool | None = None
    """The turn runs in Bypass: only then may the conversation's Bypass grant cover the call. TypeScript: `inBypass`."""
    gateway: bool | None = None
    """The call is a tool the gateway holds for the user (`faden.approval_required` with an approval id): no Bypass covers it."""


@dataclass(frozen=True, slots=True)
class GrantVerdict:
    """How a call stands against a grant: whether it holds, and where a link led the place out of the grant, if one did."""

    covered: bool
    leads_outside: str | None = None
    """TypeScript: `leadsOutside`."""


def _pointer(value: object, path: str) -> object:
    """The part of `value` a JSON pointer (RFC 6901) names; None where there is none. TypeScript: `pointer`."""
    current = value
    for part in path.split("/")[1:]:
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, Mapping):
            members: Mapping[object, object] = current  # pyright: ignore[reportUnknownVariableType]
            if key not in members:
                return None
            current = members[key]
        elif isinstance(current, list):
            items: list[object] = current  # pyright: ignore[reportUnknownVariableType]
            if not (key.isascii() and key.isdigit() and str(int(key)) == key and int(key) < len(items)):
                return None
            current = items[int(key)]
        else:
            return None
    return current


REASON_LENGTH: Final = 500
"""The longest reason the server keeps."""


def cut_reason(text: str | None) -> str | None:
    """`text` cut to `REASON_LENGTH` characters (code points): never inside a character. TypeScript: `cutReason`."""
    if text is None or len(text) <= REASON_LENGTH:
        return text
    return text[:REASON_LENGTH]


STEP_UP_REQUIRED: Final = "bypass_step_up_required"
"""The server's word that the grant needs a fresh sign-in (RFC 9470's challenge)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GrantOffer:
    """The grant card: the app asks the person to let the agent work alongside them --
    read and write in these places, for a while -- or to extend a running grant, showing only the difference; or, with `bypass`,
    to switch approvals off in this conversation for a while. The card is drawn by the app from the places and the classes,
    never from the model's wording."""

    places: Sequence[GrantPlace]
    """Where the agent would work; the person may remove places before allowing."""
    classes: Sequence[str]
    """What it may do there without asking: `read`, `write` (the agent's grant classes)."""
    durations: Sequence[timedelta]
    """The durations to pick from, within the agent's longest grant."""
    preselected: timedelta
    """What the card starts at (30 min, or less when the agent's longest is shorter)."""
    reason: str | None = None
    """The app's reason, if it gives one (its own text, never the model's)."""
    extending: AgentGrant | None = None
    """The running grant this card extends; None for a new grant."""
    bypass: bool | None = None
    """A Bypass card (L-58): it says what will no longer be asked -- destructive and unclassified tools, in this conversation --
    what still asks (an admin's rules, tools that ask every time), what the server records of every call (`evidence`), and for
    how long, with no extension. No places, no classes. A card that cannot say this answers `GrantAnswer.NOT_NOW`."""
    conversation_id: str | None = None
    """The conversation the card is for, when it has one. TypeScript: `conversationId`."""
    evidence: str | None = None
    """For a Bypass card: what the server records of each call under it (`decisions`, `calls` or `results`)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GrantAnswer:
    """What the person answered on the grant card."""

    allowed: bool
    places: Sequence[GrantPlace]
    """The places the person kept (all of the offer's, unless they removed some)."""
    duration: timedelta
    """The time picked: the grant's length, or for an extension how much longer."""
    shown_text: str | None = None
    """The card's text as the person saw it; its SHA-256 goes to the server as evidence. TypeScript: `shownText`."""
    reason: str | None = None
    """For a Bypass card: the person's own words on why, if they gave any (at most `REASON_LENGTH` characters)."""

    NOT_NOW: ClassVar[GrantAnswer]
    """The answer of a card that was declined, or that cannot say what it must. TypeScript: `notNow`."""


GrantAnswer.NOT_NOW = GrantAnswer(allowed=False, places=(), duration=timedelta(0))


class GrantHandler(Protocol):
    """Draws the grant card and returns the person's answer. A UI's approval handler that also has `request_grant` is used for
    it; without one, no grant is offered. .NET: `IGrantHandler`."""

    async def request_grant(self, offer: GrantOffer) -> GrantAnswer: ...


def is_grant_handler(value: object) -> TypeGuard[GrantHandler]:
    """Whether `value` has the shape of a grant handler (an approval handler may be one too). TypeScript: `isGrantHandler`."""
    return value is not None and callable(getattr(value, "request_grant", None))


class NotResumed(NamedTuple):
    """A Bypass grant `AgentGrants.resume_bypass` did not resume, and why. TypeScript: the object `{ grant, why }`."""

    grant: AgentGrant
    why: str


def _same_place(a: GrantPlace, b: GrantPlace) -> bool:
    return a.type == b.type and a.identifier == b.identifier and a.label == b.label


class AgentGrants:
    """Server-held grants. Cached timers are for display; coverage always requires a matching server event and fresh read."""

    DURATIONS: Final = tuple(timedelta(minutes=minutes) for minutes in (15, 30, 60, 120))
    """Durations a card may offer. TypeScript: `durations` (milliseconds, the equivalent of .NET `TimeSpan`); wire values remain
    minutes."""
    PRESELECTED: Final = timedelta(minutes=30)
    """TypeScript: `preselected`."""
    RESUME_WITHIN: Final = timedelta(minutes=30)
    """How long a Bypass paused at the app's end may wait for the next start to resume it (D5, as a work grant). TypeScript:
    `resumeWithin`."""

    def __init__(self, agent: FadenstackAgent, resolver: GrantPlaceResolver | None = None) -> None:
        self._agent = agent
        self._resolve = resolver
        self._known: dict[str, AgentGrant] = {}
        # Every grant the copy saw, as it last saw it, kept when a new list replaces the copy: why one ended (`why_ended`).
        self._seen: dict[str, AgentGrant] = {}
        self._used: dict[tuple[str, str, str], str] = {}
        self._listeners: set[Callable[[], None]] = set()
        # The grants "Stop everything" or the off-switch ended on this device. Whatever the server says later, none of them covers
        # a call again (a stop the server could not be told about must still hold). .NET: `AgentGrants._endedHere`.
        self._ended_here: set[str] = set()
        self._offset = timedelta(0)
        # Each answer of the server this copy took in (`_keep`), counted: a list or a stream's snapshot asked for before an
        # answer came cannot know that grant yet, so replacing the copy with it keeps what came later (`_replace`).
        self._generation = 0
        self._kept_at: dict[str, int] = {}

    @property
    def generation(self) -> int:
        """Where the copy stands, taken before a request whose answer replaces it (a list, a stream's snapshot): the server's
        answers the copy took in meanwhile stand (another chat's new Bypass). Internal: the session passes it to `snapshot`."""
        return self._generation

    @property
    def client_version(self) -> str:
        """The client this SDK names itself as in a grant's record (L-59). TypeScript: `clientVersion`."""
        return f"fadenstack.agents/{SDK_VERSION}"

    @property
    def available(self) -> bool:
        if self.settings is None:
            return False
        principal = self._agent.profile.principal
        return principal is not None and bool(principal.device_id)

    @property
    def settings(self) -> ApprovalSettings | None:
        """What the agent allows (the profile's `approvals`); None unless the server holds grants (`approval_scopes.grant`) and
        says what the agent allows. The profile's `approvals` alone is not read as grants."""
        if not self._agent.is_started:
            return None
        profile = self._agent.profile
        return profile.approvals if "approval_scopes.grant" in profile.features else None

    def offers(self, kind: Literal["time", "grant"]) -> bool:
        """Whether the agent offers the standing approval `kind`: `time` or `grant`."""
        settings = self.settings
        return (
            self.available
            and settings is not None
            and settings.longest_grant_minutes > 0
            and (settings.standing is None or any(standing.value == kind for standing in settings.standing))
        )

    @property
    def choices(self) -> tuple[timedelta, ...]:
        """The durations a card may offer for this agent: those within its longest grant."""
        settings = self.settings
        longest = timedelta(minutes=settings.longest_grant_minutes if settings is not None else 0)
        return tuple(duration for duration in self.DURATIONS if duration <= longest)

    @property
    def bypass_choices(self) -> tuple[timedelta, ...]:
        """The durations a Bypass card may offer: those within its longest; none where the server does not offer Bypass here.
        TypeScript: `bypassChoices`."""
        settings = self.settings if self.available else None
        bypass = settings.bypass if settings is not None else None
        if bypass is None or not bypass.allowed:
            return ()
        longest = timedelta(minutes=bypass.longest_minutes)
        return tuple(duration for duration in self.DURATIONS if duration <= longest)

    @property
    def bypass_offered(self) -> bool:
        """Whether the server offers Bypass for this agent now (the profile says so, and this device can hold a grant).
        TypeScript: `bypassOffered`."""
        settings = self.settings if self.available else None
        return settings is not None and settings.bypass is not None and settings.bypass.allowed

    @property
    def server_now(self) -> datetime:
        """The server's clock now, from the offset its last answer showed. TypeScript: `serverNow`."""
        return self._agent.clock() + self._offset

    def remaining(self, grant: AgentGrant) -> timedelta:
        """How long `grant` has left by the server's clock; never negative."""
        return max(timedelta(0), grant.expires_at - self.server_now)

    @property
    def live(self) -> list[AgentGrant]:
        """The grants that may still cover a call, the one ending first first."""
        now = self.server_now
        grants = [
            grant
            for grant in self._known.values()
            if grant.status in (GrantStatus.ACTIVE, GrantStatus.PAUSED)
            and grant.expires_at > now
            and (grant.max_calls is None or grant.calls_used < grant.max_calls)
            and grant.id not in self._ended_here
        ]
        grants.sort(key=lambda grant: grant.expires_at)
        return [copy.deepcopy(grant) for grant in grants]

    def find(self, id: str) -> AgentGrant | None:
        """The copy's grant `id`, live or not; None when it does not know it."""
        grant = self._known.get(id)
        return copy.deepcopy(grant) if grant is not None else None

    def ended_here(self, id: str) -> bool:
        """Whether this device ended the grant itself ("Stop everything", the off-switch), whatever the server says.
        TypeScript: `endedHere`."""
        return id in self._ended_here

    def end_all_here(self) -> list[AgentGrant]:
        """Internal. Ends every grant of the copy on this device, without the server: from now on none of them covers a call,
        and `live` is empty of them. Returns those that were live. The server is told apart (`revoke`); offline, or with the
        agent turned off, this is all that can be done and it holds. .NET: `EndAllHere`. TypeScript: `endAllHere`."""
        ended = list(self.live)
        if ended:
            for grant in ended:
                self._ended_here.add(grant.id)
            self._notify()
        return ended

    def knows(self, id: str) -> bool:
        """Whether the copy knows `id` at all."""
        return id in self._known

    def bypass_for(self, conversation_id: str) -> AgentGrant | None:
        """The live, active Bypass grant of the conversation `conversation_id`; None when it has none. TypeScript:
        `bypassFor`."""
        for grant in self.live:
            if grant.kind == GrantKind.BYPASS and grant.status == GrantStatus.ACTIVE and grant.conversation_id == conversation_id:
                return grant
        return None

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Calls `listener` when the copy changes. Returns the way to stop listening. TypeScript: `onChanged`."""
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    def _is_owned(self, grant: AgentGrant) -> bool:
        """Whether the grant is this agent version's on this device."""
        profile = self._agent.profile
        principal = profile.principal
        return (
            grant.agent_id == profile.id
            and principal is not None
            and grant.device_id == principal.device_id
            and profile.version is not None
            and grant.agent_version == profile.version
        )

    def _owned(self, grant: AgentGrant) -> None:
        if not self._is_owned(grant):
            raise RuntimeError("The grant belongs to another agent version or device.")

    def _answers(self, grant: AgentGrant, kind: GrantKind, minutes: int, conversation_id: str | None) -> bool:
        """Whether the server's grant is the one asked for: of this kind, running, with time left but no more than asked, for the
        conversation asked, and the agent's own. The caller checks the scope."""
        return (
            grant.kind == kind
            and grant.status == GrantStatus.ACTIVE
            and timedelta(0) < grant.remaining <= timedelta(minutes=minutes)
            and (conversation_id is None or grant.conversation_id == conversation_id)
            and self._is_owned(grant)
        )

    def _keep(self, grant: AgentGrant) -> AgentGrant:
        self._owned(grant)
        self._offset = grant.server_now - self._agent.clock()
        self._known[grant.id] = copy.deepcopy(grant)
        self._seen[grant.id] = copy.deepcopy(grant)
        self._generation += 1
        self._kept_at[grant.id] = self._generation
        self._notify()
        return copy.deepcopy(grant)

    def _replace(self, grants: Sequence[AgentGrant], server_now: datetime | None, kept_since: int | None = None) -> None:
        """The copy becomes `grants`, the server's list as it was when it was asked for. With `kept_since` (the `generation` at
        that moment), each grant the copy took in later -- made, extended, paused or ended by the server's answer to this device
        -- stays as that answer said: the list was read before it. Without it (fail closed) the copy is exactly `grants`.
        Before, a chat whose Bypass grant came while another chat's list was on its way lost it, and could not end it."""
        later: list[AgentGrant] = []
        if kept_since is not None:
            for id, at in self._kept_at.items():
                seen = self._seen.get(id)
                if at > kept_since and seen is not None:
                    later.append(seen)
        self._known.clear()
        for grant in grants:
            self._known[grant.id] = copy.deepcopy(grant)
            self._seen[grant.id] = copy.deepcopy(grant)
        for grant in later:
            self._known[grant.id] = copy.deepcopy(grant)
        if server_now is not None:
            self._offset = server_now - self._agent.clock()
        self._notify()

    def snapshot(self, value: object, since: int | None = None) -> None:
        """Replace, never union an old authority snapshot with a new one. A malformed snapshot, or a grant of another agent
        version or device, clears cached authority; a single grant this SDK cannot read is left out (`to_agent_grants`).
        `value` is the stream's `faden.grants` value (`serverNow`, `grants`)."""
        try:
            if not isinstance(value, Mapping):
                raise RuntimeError("Invalid grant snapshot.")
            event: Mapping[str, object] = value  # pyright: ignore[reportUnknownVariableType]
            stamp = event.get("serverNow")
            listed = event.get("grants")
            if not isinstance(stamp, str) or not isinstance(listed, list):
                raise RuntimeError("Invalid grant snapshot.")
            # PARITY: an unreadable `serverNow` clears the copy here; TypeScript reads it as NaN, which no time passes.
            moment = grant_date(stamp)
            grants = to_agent_grants(list(listed), stamp)  # pyright: ignore[reportUnknownArgumentType]
            for grant in grants:
                self._owned(grant)
            self._replace(grants, moment, since)
        except Exception:
            self._replace([], None)

    async def refresh(self) -> None:
        """Reads the device's grants from the server again; without grants on the server, clears the copy."""
        if not self.available:
            self._replace([], None)
            return
        try:
            since = self._generation
            listing = await self._agent.backend.list_grants()
            for grant in listing.data:
                self._owned(grant)
            self._replace(listing.data, listing.server_now, since)
        except BaseException:
            self._replace([], None)
            raise

    async def grant_for_time(
        self, tool: str, duration: timedelta, conversation_id: str | None = None, shown_text: str | None = None
    ) -> AgentGrant:
        """Call only after a human confirms the actual grant card. A refusal never creates a local replacement grant.
        TypeScript: `grantForTime`."""
        minutes = _minutes_of(duration)
        refused = "A time grant is not offered for this call."
        if not self.offers("time"):
            raise RuntimeError(refused)
        declared = self._agent.find(tool)
        entry = next((t for t in self._agent.profile.host_tool_contract if t.name == tool), None)
        if (declared is not None and declared.tool_class not in (ToolClass.READ, ToolClass.WRITE)) or (
            entry is not None and entry.approval == "always"
        ):
            raise RuntimeError(refused)
        request = GrantRequest(
            kind=GrantKind.TIME,
            tools=[tool],
            minutes=minutes,
            conversation=True if conversation_id else None,
            shown_text_sha256=await _hash(shown_text),
        )
        grant = await self._agent.backend.create_grant(request, conversation_id=conversation_id)
        tools = grant.scope.tools
        if (
            not self._answers(grant, GrantKind.TIME, minutes, conversation_id)
            or tools is None
            or len(tools) != 1
            or tools[0] != tool
        ):
            raise RuntimeError("The returned grant exceeds or differs from the confirmed request. Inspect active grants.")
        return self._keep(grant)

    async def grant_work(
        self, places: Sequence[GrantPlace], duration: timedelta, conversation_id: str, shown_text: str | None = None
    ) -> AgentGrant:
        """A stretch of work in `places` for `duration`, after the person confirmed the card. TypeScript: `grantWork`."""
        minutes = _minutes_of(duration)
        targets = _targets_of(places)
        refused = "A certified work grant is not offered."
        if not self.offers("grant"):
            raise RuntimeError(refused)
        approvals = self._agent.profile.approvals
        resolve = self._resolve
        if (
            resolve is None
            or not targets
            or approvals is None
            or not approvals.grant_classes
            or not all(place.identifier for place in places)
        ):
            raise RuntimeError(refused)
        for target in targets:
            if not target.identifiers or (target.actions is not None and len(target.actions) == 0):
                raise RuntimeError("A grant place must have permitted actions.")
            for identifier in target.identifiers:
                resolved = await resolve(GrantPlace(target.type, identifier, identifier))
                if resolved is None or resolved.type != target.type or resolved.identifier != identifier:
                    raise RuntimeError("The proposed grant place is not its authorized canonical identity.")
        classes = list(approvals.grant_classes)
        request = GrantRequest(
            kind=GrantKind.WORK,
            targets=copy.deepcopy(targets),
            minutes=minutes,
            classes=classes,
            shown_text_sha256=await _hash(shown_text),
        )
        grant = await self._agent.backend.create_grant(request, conversation_id=conversation_id)
        asked_classes = {str(c) for c in classes}
        granted_classes = grant.scope.classes
        granted_targets = grant.scope.targets
        if (
            not self._answers(grant, GrantKind.WORK, minutes, conversation_id)
            or not granted_classes
            or not granted_targets
            or any(str(c) not in asked_classes for c in granted_classes)
            or any(
                not self._asked(targets, target.type, str(action), identifier)
                for target in granted_targets
                for identifier in target.identifiers
                for action in (target.actions if target.actions is not None else granted_classes)
            )
        ):
            raise RuntimeError("The returned work grant exceeds the confirmed places or actions. Inspect active grants.")
        return self._keep(grant)

    @staticmethod
    def _asked(proposed: Sequence[GrantTarget], kind: GrantTargetType, action: str, identifier: str) -> bool:
        """Whether one of the proposed targets covers `identifier` of `kind` for `action`."""
        return any(
            target.type == kind
            and (target.actions is None or any(str(allowed) == action for allowed in target.actions))
            and any(named(kind, asked, identifier) for asked in target.identifiers)
            for target in proposed
        )

    async def grant_bypass(
        self, duration: timedelta, conversation_id: str, reason: str | None = None, shown_text: str | None = None
    ) -> AgentGrant:
        """Switches approvals off in the conversation `conversation_id` for `duration`: what its mode would
        ask about runs, destructive and unclassified calls too -- never an admin's rule or a tool that asks every time. The
        server's answer is the record (L-59): Bypass holds only once it answered, and a refusal is raised (403
        `bypass_not_allowed`). `reason` is the person's own words, if any.

        The server makes the grant only with the proof of a fresh sign-in (ASVS 5.0 7.5.3): the one this device holds while it
        lasts, else a second sign-in in the browser through the app's step-up handler, which the person approves there. Without
        a handler, or when the sign-in does not happen, no grant: `BypassSignInError`. A held proof the server no longer takes is
        dropped and the sign-in asked once more. TypeScript: `grantBypass`."""
        handler = self._agent.step_up_handler
        if handler is None:
            raise BypassSignInError(StepUpStage.FAILED, "The app opens no second sign-in, which Bypass needs.")
        minutes = _minutes_of(duration)
        request = GrantRequest(
            kind=GrantKind.BYPASS,
            minutes=minutes,
            client_version=self.client_version,
            shown_text_sha256=await _hash(shown_text),
            reason=cut_reason(reason),
        )
        settings = self.settings
        longest = settings.bypass.longest_minutes if settings is not None and settings.bypass is not None else None
        attempt = 0
        while True:
            proof = await self._agent.step_ups.obtain(handler, conversation_id, longest)
            try:
                grant = await self._agent.backend.create_grant(request, conversation_id=conversation_id, step_up_proof=proof)
            except FadenstackAuthenticationError as error:
                # Too old by the server's clock, or not this device's: sign in again, once.
                if error.code == STEP_UP_REQUIRED and attempt == 0:
                    self._agent.step_ups.forget()
                    attempt += 1
                    continue
                raise
            if not self._answers(grant, GrantKind.BYPASS, minutes, conversation_id):
                raise RuntimeError(
                    "The returned Bypass grant exceeds or differs from the confirmed request. Inspect active grants."
                )
            return self._keep(grant)

    async def report(self, grant_id: str, calls: Sequence[str]) -> GrantReport:
        """The calls the device ran under a Bypass grant in the turn that just ended, for the gateway to compare (L-61)."""
        return await self._agent.backend.report_grant(grant_id, calls)

    async def why_ended(self, grant_id: str) -> str | None:
        """Why a grant this copy held has ended, for the app to say (L-59, L-63): `person` (ended here, in Settings or on another
        sign-in of theirs), `admin`, `kill_switch` (Bypass turned off for the organisation), `limit` (a narrower limit or list of
        the organisation's), `agent`, `expired` or `spent`; None while it runs, or when not even the server can say (an older
        server, offline). What the copy recorded comes first -- a Stop here answers at once -- then its time by the server's
        clock, then the server. TypeScript: `whyEnded`."""
        known = self._ended(self._seen.get(grant_id))
        if known:
            return known
        # Ended on this device: by the person ("Stop everything", at once) or with the off-switch, which needs no server to say
        # so.
        if grant_id in self._ended_here:
            return "agent_turned_off" if self._agent.turned_off else "person"
        try:
            found = await self._agent.backend.get_grant(grant_id)
        except FadenstackError:
            return None  # the server cannot say: the app says the server ended it
        self._seen[found.id] = copy.deepcopy(found)
        return self._ended(found)

    def _ended(self, grant: AgentGrant | None) -> str | None:
        """Why a grant as last seen has ended; None while it runs."""
        if grant is None:
            return None
        if grant.revoked_by:
            return grant.revoked_by
        if grant.status == GrantStatus.EXPIRED:
            return "expired"
        if grant.status == GrantStatus.SPENT or (grant.max_calls is not None and grant.calls_used >= grant.max_calls):
            return "spent"
        if grant.expires_at <= self.server_now:
            return "expired"
        return None

    async def pause(self, id: str) -> AgentGrant:
        return self._keep(await self._agent.backend.pause_grant(id))

    async def resume(self, id: str) -> AgentGrant:
        return self._keep(await self._agent.backend.resume_grant(id))

    async def revoke(self, id: str) -> AgentGrant:
        return self._keep(await self._agent.backend.revoke_grant(id))

    async def revoke_all(self) -> None:
        """Ends every grant this device holds for the agent: the marker's Stop. TypeScript: `revokeAll`."""
        for grant in self.live:
            await self.revoke(grant.id)

    async def pause_bypass(self) -> list[AgentGrant]:
        """The app's end (owner, 2026-11-09): pauses this device's running Bypass grants for the agent, as a work grant pauses.
        The clock runs on; the next start resumes them (`resume_bypass`). Offline, they run on at the server until their time.
        Returns those paused. TypeScript: `pauseBypass`."""
        paused: list[AgentGrant] = []
        for grant in [g for g in self.live if g.kind == GrantKind.BYPASS and g.status == GrantStatus.ACTIVE]:
            await self.pause(grant.id)
            paused.append(grant)
        return paused

    async def resume_bypass(self) -> list[NotResumed]:
        """The next start: resumes each Bypass grant of this device paused less than `RESUME_WITHIN` ago by the server's clock --
        no card, no second sign-in; the server checks that Bypass is still allowed -- and ends each paused longer. Returns those
        that did not resume, with why (`why_ended`'s words, or `paused_too_long`, `ended` when the server ended one after the list
        was read and cannot say why, or `unavailable` when the server could not check: it stays paused). TypeScript:
        `resumeBypass`."""
        await self.refresh()
        ended: list[NotResumed] = []
        for grant in [g for g in self.live if g.kind == GrantKind.BYPASS and g.status == GrantStatus.PAUSED]:
            if grant.paused_at is not None and self.server_now - grant.paused_at >= self.RESUME_WITHIN:
                await self.revoke(grant.id)
                ended.append(NotResumed(grant, "paused_too_long"))
                continue
            try:
                await self.resume(grant.id)
            except FadenstackApiError as error:
                if error.status in (403, 404):
                    # No longer allowed (403: the server ended it now), or ended since the list was read (404: the kill switch,
                    # an administrator): the server says why.
                    why = await self.why_ended(grant.id)
                    ended.append(NotResumed(grant, why if why is not None else ("limit" if error.status == 403 else "ended")))
                elif error.status == 503:
                    ended.append(NotResumed(grant, "unavailable"))
                else:
                    raise
        return ended

    async def extend(
        self, id: str, more: timedelta, places: Sequence[GrantPlace] = (), shown_text: str | None = None
    ) -> AgentGrant:
        """The caller must show and confirm the added time/places; the server may narrow or refuse it. A Bypass grant is not
        extended (L-58): the copy's own is refused here, unsent, and the server refuses one the copy does not know
        (`bypass_not_extendable`)."""
        known = self._known.get(id)
        if known is not None and known.kind == GrantKind.BYPASS:
            raise RuntimeError("A Bypass grant is not extended: more time is a new Bypass, confirmed again.")
        extension = GrantExtension(
            minutes=_minutes_of(more) if more > timedelta(0) else 0,
            targets=_targets_of(places),
            shown_text_sha256=await _hash(shown_text),
        )
        before = await self._agent.backend.get_grant(id)
        self._owned(before)
        if before.kind == GrantKind.BYPASS or not self.offers("grant" if before.kind == GrantKind.WORK else "time"):
            raise RuntimeError("This grant cannot be extended.")
        if extension.targets:
            resolve = self._resolve
            if before.kind != GrantKind.WORK or resolve is None:
                raise RuntimeError("This grant cannot gain places.")
            for target in extension.targets:
                for identifier in target.identifiers:
                    canonical = await resolve(GrantPlace(target.type, identifier, identifier))
                    if canonical is None or canonical.type != target.type or canonical.identifier != identifier:
                        raise RuntimeError("The added place is not canonical.")
        return self._keep(await self._agent.backend.extend_grant(id, extension))

    async def covers(self, id: str, call: GrantCall, dispatch: bool = False) -> bool:
        """Internal: a grant_used event is mandatory. Every check rereads server state; no timer or cache authorizes."""
        return (await self.check(id, call, dispatch)).covered

    async def check(self, id: str, call: GrantCall, dispatch: bool = False) -> GrantVerdict:
        """The second line: whether the server's current grant `id` is active and unexpired for this call -- a
        grant for a time for this very tool, a stretch of work for its class and the place its tool names, which must lie in one
        of the grant's places where it really leads (`GrantPlaceResolver`; `leads_outside` is the real place when a link took it
        out of the grant). Never a destructive or unclassified call -- but for a Bypass grant, which covers every class, and only
        the conversation's own, while the turn runs in Bypass, never a tool the gateway holds for the user."""
        no = GrantVerdict(covered=False)
        if not self.available or call.required_by_rule or id in self._ended_here:
            return no  # ended here: nothing the server says brings it back
        entry = next((t for t in self._agent.profile.host_tool_contract if t.name == call.tool_name), None)
        if entry is not None and entry.approval == "always":
            return no
        key = (call.conversation_id, call.turn_id, call.call_id)
        if (self._used.get(key) != id) if dispatch else (key in self._used):
            return no
        read_or_write = call.tool_class in (ToolClass.READ, ToolClass.WRITE)
        try:
            grant = self._keep(await self._agent.backend.get_grant(id))
            bypass = grant.kind == GrantKind.BYPASS
            approvals = self._agent.profile.approvals
            if not bypass and (
                not read_or_write
                or not self.offers("time" if grant.kind == GrantKind.TIME else "grant")
                or approvals is None
                or str(call.tool_class) not in {str(c) for c in approvals.grant_classes}
            ):
                return no
            # Spent may be the very call already charged by the server's grant_used event.
            allowed_status = (GrantStatus.ACTIVE,) if bypass else (GrantStatus.ACTIVE, GrantStatus.SPENT)
            if (
                grant.status not in allowed_status
                or grant.expires_at <= grant.server_now
                or grant.remaining <= timedelta(0)
                or (grant.max_calls is not None and grant.calls_used > grant.max_calls)
            ):
                return no
            holds = False
            leads_outside: str | None = None
            if bypass:
                holds = call.in_bypass is True and call.gateway is not True and grant.conversation_id == call.conversation_id
            else:
                if grant.calls_used < 1 or (grant.conversation_id is not None and grant.conversation_id != call.conversation_id):
                    return no
                tools = grant.scope.tools
                holds = grant.kind == GrantKind.TIME and tools is not None and len(tools) == 1 and tools[0] == call.tool_name
                classes = grant.scope.classes
                if (
                    grant.kind == GrantKind.WORK
                    and self._resolve is not None
                    and entry is not None
                    and entry.target_type is not None
                    and entry.target_argument
                    and classes is not None
                    and call.tool_class in classes
                ):
                    identifier = _pointer(call.arguments, entry.target_argument)
                    if isinstance(identifier, str) and identifier:
                        place = await self._resolve(GrantPlace(entry.target_type, identifier, identifier))
                        if place is not None:
                            holds, leads_outside = await self._in_places(grant, place, call.tool_class)
            if holds and not dispatch:
                if len(self._used) >= 1000:
                    return no  # bounded session guard; never evict replay protection to permit a call
                self._used[key] = id
            return GrantVerdict(covered=True) if holds else GrantVerdict(covered=False, leads_outside=leads_outside)
        except Exception:
            return no

    async def _in_places(self, grant: AgentGrant, place: GrantPlace, tool_class: ToolClass) -> tuple[bool, str | None]:
        """In one of the grant's places of its type whose actions hold the class, as the gateway checks it; a path on a device by
        where it really leads, the place's and the targets' (ASVS 5.0 5.3.2: the gateway sees only the text)."""
        identifiers = [
            identifier
            for target in (grant.scope.targets or [])
            if target.type == place.type and (target.actions is None or any(str(a) == tool_class for a in target.actions))
            for identifier in target.identifiers
        ]
        if not names_path(place.type) or not is_local_path(place.identifier):
            return any(named(place.type, target, place.identifier) for target in identifiers), None
        resolve = self._resolve
        if resolve is None:
            return False, place.identifier
        for target in identifiers:
            if not is_local_path(target):
                continue
            real = await resolve(GrantPlace(place.type, target, target))
            if real is not None and real.type == place.type and lies(place.type, real.identifier, place.identifier):
                return True, None
        return False, place.identifier

    @staticmethod
    def same_place(a: GrantPlace, b: GrantPlace) -> bool:
        """Whether `a` and `b` are the same place as a card showed it. TypeScript: `samePlace`."""
        return _same_place(a, b)


async def _hash(text: str | None) -> str | None:
    """The SHA-256 of the card's text as UTF-8, hex; None for no text."""
    return None if text is None else await bytes_sha256(text.encode("utf-8"))
