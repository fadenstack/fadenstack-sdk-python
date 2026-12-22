"""Signs a person in to one agent on this device by pairing (the OAuth 2.0 Device Authorization Grant, RFC 8628). TypeScript:
`@fadenstack/client` `auth/pairing.ts`. .NET: `Fadenstack.Auth.AgentPairing`.

TypeScript's `fetch` option is `transport` (PORTING.md section 5); times are aware UTC `datetime`s (TypeScript: ms since the
epoch) and durations `timedelta`s (`intervalMs` is `interval`, `timeLeftMs` is `time_left`); `signal` parameters are gone
(Python cancels the task). The wait between polls is `asyncio.sleep` unless the app gives a `delay`.
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Final, cast
from urllib.parse import quote
from weakref import WeakKeyDictionary

import httpx2

from fadenstack.client.auth.tokens import (
    AgentTokenProvider,
    MemoryTokenStore,
    SignedInUser,
    TokenStore,
    read_token_set,
)
from fadenstack.client.errors import (
    FadenstackError,
    FadenstackPairingPageElsewhereError,
    FadenstackUnreachableError,
    host_transport_error,
    is_network_failure,
)
from fadenstack.client.http.error_reader import retry_after, to_api_error
from fadenstack.client.http.transport import (
    BodyTooLargeError,
    open_http_client,
    redirect_error,
    require_secure_url,
    send_capped,
)
from fadenstack.client.logging import ClientLog, FadenstackLogger, write_log

__all__ = [
    "MAX_PAIRING_AGENTS",
    "AgentPairing",
    "FadenstackPairingAgentError",
    "FadenstackPairingDeniedError",
    "FadenstackPairingExpiredError",
    "FadenstackPairingUnsupportedError",
    "PairingAgentReason",
    "PairingClient",
    "PairingExport",
    "PairingProgress",
    "PairingResult",
    "PairingStart",
    "PairingState",
]

_BACKOFF: Final = (timedelta(seconds=5), timedelta(seconds=10), timedelta(seconds=20), timedelta(seconds=30))
_SLOW_DOWN: Final = timedelta(seconds=5)
_REQUEST_TIMEOUT: Final = timedelta(seconds=30)
_UNREADABLE: Final = "The saved pairing is not readable."

MAX_PAIRING_AGENTS: Final = 8
"""The most agents one pairing can name, the first included."""


@dataclass(frozen=True, slots=True)
class PairingClient:
    """What the app says about itself when it asks for a pairing. The approval page shows it as the app's own word."""

    name: str
    """The app's name, e.g. "Browser assistant"."""
    version: str
    os: str
    """The operating system or browser, e.g. "Windows 11" or "Chrome 140"."""


class PairingAgentReason(StrEnum):
    """Why an agent's tokens cannot be had from a pairing. TypeScript: the string union of
    `FadenstackPairingAgentError.reason` (same values)."""

    NOT_APPROVED_OR_REDEEMED = "not_approved_or_redeemed"
    PENDING = "pending"
    NOT_OFFERED = "not_offered"


class FadenstackPairingAgentError(FadenstackError):
    """An agent's tokens cannot be had from this pairing. `reason` says why: `not_approved_or_redeemed` (the server answered
    `invalid_grant`: the person did not approve this agent, or its tokens were collected already), `pending` (nobody has
    approved yet), or `not_offered` (the server ignored the further agents when the pairing started, so only the first is on
    offer; nothing was sent)."""

    def __init__(self, agent: str, reason: PairingAgentReason, message: str) -> None:
        super().__init__(message)
        self.agent = agent
        self.reason = reason


class FadenstackPairingDeniedError(FadenstackError):
    """The person denied the pairing in the console."""


class FadenstackPairingExpiredError(FadenstackError):
    """The code expired before it was approved, or the server no longer knows it. Start a new pairing."""


class FadenstackPairingUnsupportedError(FadenstackError):
    """The server has no pairing routes (404, or 405 from core 0.7.0): it is older than this feature."""


# The secret the app polls with lives here, apart from the object the app shows: never a field, never in text or JSON.
_CODES: WeakKeyDictionary[PairingStart, str] = WeakKeyDictionary()
# The agents whose tokens this device collected from a pairing.
_COLLECTED: WeakKeyDictionary[PairingStart, set[str]] = WeakKeyDictionary()


def _iso(moment: datetime) -> str:
    """`Date.toISOString()`: UTC, milliseconds, a `Z`."""
    utc = moment.astimezone(UTC)
    return f"{utc.year:04d}-{utc:%m-%dT%H:%M:%S}.{utc.microsecond // 1000:03d}Z"


@dataclass(frozen=True, slots=True, eq=False, repr=False, weakref_slot=True)
class PairingStart:
    """A pairing the server started: what to show the person. The pairing code the app polls with stays inside; it is not a
    field and not in `str()`, `repr()` or `to_json()`. Only `AgentPairing.start` makes one that can be waited on."""

    agent: str
    """The first agent: the one `wait` returns tokens for unless told otherwise."""
    agents: tuple[str, ...]
    """The agents the server stored for this pairing, in order (the first is `agent`). Empty when the server ignored the
    `agents` the app asked for or does not know them: then only `agent` can be redeemed, see `ignored_agents`."""
    ignored_agents: tuple[str, ...]
    """Agents the app asked for that the server did not store (an older server): their tokens cannot be had from this
    pairing. TypeScript: `ignoredAgents`."""
    user_code: str
    """The short code to show, e.g. `BDWP-HTQX`; the person compares it in the console. Show it, do not log it. TypeScript:
    `userCode`."""
    verification_uri: httpx2.URL
    """The console page where the person enters the code; always on the server's own origin. TypeScript:
    `verificationUri`."""
    verification_uri_complete: httpx2.URL
    """The same page with the code filled in (in the fragment, which no server sees): open this in the browser. Opening it
    approves nothing. TypeScript: `verificationUriComplete`."""
    expires_at: datetime
    """When the code expires (the server's lifetime, counted on this device's clock). TypeScript: `expiresAt` (ms since the
    epoch)."""
    interval: timedelta
    """How often the server wants to be asked. TypeScript: `intervalMs`."""

    def __str__(self) -> str:
        """No code: only that this is a pairing and when it ends."""
        return f"PairingStart(expires {_iso(self.expires_at)})"

    __repr__ = __str__

    def to_json(self) -> dict[str, object]:
        """What a JSON text of this pairing holds: when it ends, and nothing else. TypeScript: `toJSON`."""
        return {"expires_at": _iso(self.expires_at)}

    @property
    def agents_left(self) -> tuple[str, ...]:
        """The agents the app asked for whose tokens this device has not collected yet, the first included (also those an
        older server ignored). .NET: `PairingStart.AgentsLeft`. TypeScript: `agentsLeft`."""
        done = _COLLECTED.get(self, set())
        return tuple(a for a in dict.fromkeys((self.agent, *self.agents, *self.ignored_agents)) if a not in done)


def _new_start(
    *,
    agent: str,
    agents: tuple[str, ...],
    ignored: tuple[str, ...],
    pairing_code: str,
    user_code: str,
    uri: httpx2.URL,
    complete: httpx2.URL,
    expires_at: datetime,
    interval: timedelta,
) -> PairingStart:
    start = PairingStart(agent, agents, ignored, user_code, uri, complete, expires_at, interval)
    _CODES[start] = pairing_code
    return start


@dataclass(frozen=True, slots=True)
class PairingExport:
    """A pairing written out so a wait can go on later (a side panel that was closed and opens again): everything
    `AgentPairing.resume` needs, **the pairing code included, which is the secret.** For session storage only (memory that
    lives as long as the session): never a log, a file, or a message to anyone (OWASP ASVS 5.0 V13). .NET: none (a
    window that closes ends the process). `to_json` and `from_json` are the plain data for that storage."""

    agent: str
    agents: tuple[str, ...]
    ignored_agents: tuple[str, ...]
    user_code: str
    verification_uri: str
    verification_uri_complete: str
    expires_at: datetime
    interval: timedelta
    pairing_code: str = field(repr=False)
    """The secret the app polls with. TypeScript: `pairingCode`."""

    def to_json(self) -> dict[str, object]:
        """Plain data, fit for session storage: the time as an ISO 8601 text, the interval in seconds."""
        return {
            "agent": self.agent,
            "agents": list(self.agents),
            "ignored_agents": list(self.ignored_agents),
            "user_code": self.user_code,
            "verification_uri": self.verification_uri,
            "verification_uri_complete": self.verification_uri_complete,
            "expires_at": _iso(self.expires_at),
            "interval_s": self.interval.total_seconds(),
            "pairing_code": self.pairing_code,
        }

    @staticmethod
    def from_json(saved: object) -> PairingExport:
        """What `to_json` wrote, read as untrusted: the lists strings, the times valid. A `TypeError` when it is not."""
        if not isinstance(saved, Mapping):
            raise ValueError(_UNREADABLE)
        data = cast("Mapping[str, object]", saved)
        text = data.get("agent"), data.get("user_code"), data.get("pairing_code")
        expires, interval = data.get("expires_at"), data.get("interval_s")
        pages = data.get("verification_uri"), data.get("verification_uri_complete")
        if (
            not all(isinstance(t, str) and t for t in text)
            or not all(isinstance(p, str) for p in pages)
            or not isinstance(expires, str)
            or isinstance(interval, bool)
            or not isinstance(interval, int | float)
            or not math.isfinite(interval)
        ):
            raise ValueError(_UNREADABLE)
        try:
            at = datetime.fromisoformat(expires)
        except ValueError:
            raise ValueError(_UNREADABLE) from None
        if at.tzinfo is None:
            raise ValueError(_UNREADABLE)
        try:
            every = timedelta(seconds=float(interval))
        except OverflowError:
            raise ValueError(_UNREADABLE) from None
        return PairingExport(
            agent=cast("str", text[0]),
            agents=_names(data.get("agents")),
            ignored_agents=_names(data.get("ignored_agents")),
            user_code=cast("str", text[1]),
            verification_uri=cast("str", pages[0]),
            verification_uri_complete=cast("str", pages[1]),
            expires_at=at.astimezone(UTC),
            interval=every,
            pairing_code=cast("str", text[2]),
        )


def _names(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(a, str) and a for a in cast("list[object]", value)):
        raise ValueError(_UNREADABLE)
    return tuple(cast("list[str]", value))


class PairingState(StrEnum):
    """Where a wait for approval stands: `waiting` (not decided yet), `slowed_down` (the interval grew), `retrying` (the
    server could not be reached). TypeScript: the string union `PairingState` (same values)."""

    WAITING = "waiting"
    SLOWED_DOWN = "slowed_down"
    RETRYING = "retrying"


@dataclass(frozen=True, slots=True)
class PairingProgress:
    """Reported while waiting, after every poll."""

    state: PairingState
    """What the last poll found."""
    time_left: timedelta
    """How long the code is still valid (never negative). TypeScript: `timeLeftMs`."""
    interval: timedelta
    """The wait between polls now. TypeScript: `intervalMs`."""


@dataclass(frozen=True, slots=True)
class PairingResult:
    """A finished pairing: the sign-in is saved in the store."""

    agent_slug: str
    """The agent the person signed in to. TypeScript: `agentSlug`."""
    device_id: str
    """This device's sign-in; the server lists and revokes sign-ins by it. TypeScript: `deviceId`."""
    ignored_agents: tuple[str, ...] | None = None
    """Agents the app asked for that this pairing cannot give (an older server ignored them); None otherwise."""
    signed_in_user: SignedInUser | None = None
    """Who approved it; None if the server did not say. TypeScript: `signedInUser`."""


def _now() -> datetime:
    return datetime.now(UTC)


async def _sleep(wait: timedelta) -> None:
    await asyncio.sleep(wait.total_seconds())


def _js_round(value: float) -> int:
    """`Math.round`: halves go up."""
    return math.floor(value + 0.5)


def _number(value: object) -> float | None:
    """The value if it is a JSON number (not a boolean), else None."""
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


class AgentPairing:
    """Signs a person in to one agent on this device by pairing (the OAuth 2.0 Device Authorization Grant, RFC 8628): the app
    shows a short code, the person approves it in the web console in their browser -- where they sign in however the server
    lets them, including SSO and MFA -- and the app then receives the same agent tokens a sign-in issues. The app never sees a
    password. `start` asks for a pairing; show `user_code` and open `verification_uri_complete` (`open_in_browser`, from
    `fadenstack.agents`). `wait` polls until the person approves or denies it, or it expires, and saves the tokens to the
    store. An `AgentTokenProvider` for the same server, agent and store is signed in afterwards.

    The pairing code (the secret the app polls with) is held in memory, apart from `PairingStart`'s fields, and is never
    stored, logged, put in an error or printed. A server that names a page on another origin than its own is refused: nothing
    is shown and nothing opened (OWASP ASVS 5.0 V3.7). .NET: `Fadenstack.Auth.AgentPairing`.
    """

    def __init__(
        self,
        *,
        api_url: str | httpx2.URL,
        store: TokenStore | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        now: Callable[[], datetime] = _now,
        delay: Callable[[timedelta], Awaitable[None]] = _sleep,
        allow_insecure_http: bool = False,
        logger: FadenstackLogger | None = None,
    ) -> None:
        """
        `api_url`: the backend (usually the server URL); the same one the `AgentTokenProvider` gets. `store`: where the sign-in
        is kept: the one the `AgentTokenProvider` uses; in memory by default. `transport`: TypeScript's `fetch`. `now`: the
        time, for tests. `delay`: how to wait between polls, for tests; `asyncio.sleep` by default. `allow_insecure_http`:
        allow `http://` to another machine, for a development server; off: https, or plain http only to this machine.
        `logger`: where progress is logged (no code, no token, never who signed in).
        """
        base = require_secure_url(api_url, "api_url", allow_insecure_http)
        self._api = base if base.path.endswith("/") else base.copy_with(path=f"{base.path}/")
        self._store: TokenStore = store if store is not None else MemoryTokenStore()
        self._transport = transport
        self._now = now
        self._delay = delay
        self._logger = logger

    async def start(self, agent: str, device_label: str, client: PairingClient, *, agents: Sequence[str] = ()) -> PairingStart:
        """Asks the server for a pairing for `agent` on this device. Show the returned code and open its link.

        `device_label` names the sign-in in the person's list of sign-ins, e.g. "Browser assistant on Chrome". `agents` are
        the further agents, after the first: at most 7, no repeats, none equal to the first. One approval covers all.

        Raises `FadenstackPairingUnsupportedError` (the server is older than this feature: 404, or 405 from core 0.7.0),
        `FadenstackRateLimitedError` (too many pairings were started from this address: 429), `ValueError` (TypeScript: a
        `RangeError`: more than 8 agents) and `TypeError` (an agent without a name, or named twice).
        """
        further = list(agents)
        everyone = [agent, *further]
        if len(everyone) > MAX_PAIRING_AGENTS:
            raise ValueError(f"A pairing names at most {MAX_PAIRING_AGENTS} agents.")
        if any(not isinstance(a, str) or not a for a in everyone):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("Every agent of a pairing needs a name.")
        if len(set(everyone)) != len(everyone):
            raise ValueError("An agent can be named only once in a pairing.")
        # one agent: the body is what it always was
        body: dict[str, object] = {"agent": agent}
        if further:
            body["agents"] = everyone
        body["device_label"] = device_label
        body["client"] = {"name": client.name, "version": client.version, "os": client.os}
        response, text = await self._send("api/agent-tokens/pairings", body)
        if _too_old(response.status_code):
            write_log(self._logger, ClientLog.PAIRING_ENDED, {"Agent": agent, "Outcome": "unsupported"})
            raise _unsupported()
        if not response.is_success:
            raise to_api_error(response, text)
        started = _object(text)
        pairing_code, user_code = started.get("pairing_code"), started.get("user_code")
        if not isinstance(pairing_code, str) or not pairing_code or not isinstance(user_code, str) or not user_code:
            raise FadenstackError("The server's answer to the pairing request was not understood.")
        uri = self._page(started.get("verification_uri"))
        given = started.get("verification_uri_complete")
        complete = (
            self._page(given)
            if isinstance(given, str) and given
            else self._page(f"{str(uri).split('#')[0]}#code={quote(user_code, safe='-_.!~*()' + chr(39))}")
        )
        expires_value = _number(started.get("expires_in"))
        expires_in = expires_value if expires_value is not None and expires_value > 0 else 600
        interval_value = _number(started.get("interval"))
        interval = max(1.0, interval_value) if interval_value is not None else 5
        listed = started.get("agents")
        stored = tuple(a for a in cast("list[object]", listed) if isinstance(a, str)) if isinstance(listed, list) else ()
        offered = stored if stored else (agent,)
        ignored = tuple(a for a in further if a not in offered)
        write_log(self._logger, ClientLog.PAIRING_STARTED, {"Agent": agent, "ExpiresInS": expires_in})
        return _new_start(
            agent=agent,
            agents=stored,
            ignored=ignored,
            pairing_code=pairing_code,
            user_code=user_code,
            uri=uri,
            complete=complete,
            expires_at=self._now() + timedelta(seconds=expires_in),
            interval=timedelta(seconds=interval),
        )

    def export(self, start: PairingStart) -> PairingExport:
        """Writes a pairing out with its pairing code, so `resume` can make it again after the panel was closed. **The result
        is a secret: session storage only, never a log or a file** (see `PairingExport`). The `start` object itself stays
        secret-free. Raises `TypeError` when `start` is not one that `start()` returned."""
        pairing_code = _CODES.get(start)
        if pairing_code is None:
            raise TypeError("Export a pairing that start() returned.")
        return PairingExport(
            agent=start.agent,
            agents=tuple(start.agents),
            ignored_agents=tuple(start.ignored_agents),
            user_code=start.user_code,
            verification_uri=str(start.verification_uri),
            verification_uri_complete=str(start.verification_uri_complete),
            expires_at=start.expires_at,
            interval=start.interval,
            pairing_code=pairing_code,
        )

    def resume(self, saved: PairingExport) -> PairingStart:
        """Makes a `PairingStart` again from `export`'s result, to `wait` on it. Reads it as untrusted: the pages must be on
        this server's own origin (the same rule as `start`), the lists strings, the times valid. A pairing that has expired
        is still made (the wait then ends with `FadenstackPairingExpiredError`); the caller decides what to show. Raises
        `TypeError` (the saved pairing is not one `export` made) and `FadenstackPairingPageElsewhereError` (a page is not on
        this server's origin)."""
        if not isinstance(saved, PairingExport):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError(_UNREADABLE)
        if (
            not saved.agent
            or not saved.user_code
            or not saved.pairing_code
            or saved.interval < timedelta(milliseconds=1)
            or saved.expires_at.tzinfo is None
        ):
            raise ValueError(_UNREADABLE)
        for names in (saved.agents, saved.ignored_agents):
            if not all(isinstance(a, str) and a for a in names):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise ValueError(_UNREADABLE)
        return _new_start(
            agent=saved.agent,
            agents=tuple(saved.agents),
            ignored=tuple(saved.ignored_agents),
            pairing_code=saved.pairing_code,
            user_code=saved.user_code,
            uri=self._page(saved.verification_uri),
            complete=self._page(saved.verification_uri_complete),
            expires_at=saved.expires_at,
            interval=saved.interval,
        )

    async def wait(  # noqa: PLR0915 -- the port keeps the TypeScript structure
        self,
        start: PairingStart,
        *,
        agent: str | None = None,
        on_progress: Callable[[PairingProgress], None] | None = None,
    ) -> PairingResult:
        """Polls until the person approves or denies the pairing, or it expires, and saves the tokens and who signed in to the
        store. It waits the server's interval between polls, five seconds longer each time the server says `slow_down`, and
        when the server cannot be reached it tries again after 5, 10, 20 and then 30 seconds for as long as the pairing is
        valid.

        `agent`: which agent's tokens to return; the first agent by default. Must be one the server stored
        (`PairingStart.agents`). `on_progress`: told the state and the time left after every poll. Cancelling the task stops
        the wait; the pairing stays valid at the server until it expires.

        Raises `FadenstackPairingDeniedError` (the person denied the pairing in the console), `FadenstackPairingExpiredError`
        (the code expired, or the server no longer knows it), `FadenstackPairingAgentError` (the person did not approve this
        agent, `not_approved_or_redeemed`; for the first agent of a pairing for several, the first approved other agent was
        collected to tell this from an unknown code: it is signed in, and `start.agents_left` lists the rest) and
        `FadenstackPairingUnsupportedError` (the server does not have the pairing routes).
        """
        pairing_code = _CODES.get(start)
        if pairing_code is None:
            raise TypeError("Wait for a pairing that start() returned.")
        wanted = self._offered(start, agent)
        interval = start.interval
        wait = interval
        failures = 0

        def report(state: PairingState) -> None:
            if on_progress is not None:
                on_progress(PairingProgress(state, max(timedelta(0), start.expires_at - self._now()), interval))

        report(PairingState.WAITING)
        while True:
            await self._delay(wait)
            if self._now() >= start.expires_at:
                raise self._expired(start, "The code expired.")
            try:
                response, text = await self._send("api/agent-tokens/pairings/token", _token_body(start, pairing_code, wanted))
            except FadenstackUnreachableError:
                wait = _BACKOFF[min(failures, len(_BACKOFF) - 1)]
                failures += 1
                write_log(
                    self._logger,
                    ClientLog.PAIRING_RETRYING,
                    {"Agent": start.agent, "Reason": "network", "WaitS": wait.total_seconds()},
                )
                report(PairingState.RETRYING)
                continue
            if response.is_success:
                return await self._finish(start, wanted, text)
            if response.status_code >= 500:
                wait = _BACKOFF[min(failures, len(_BACKOFF) - 1)]
                failures += 1
                write_log(
                    self._logger,
                    ClientLog.PAIRING_RETRYING,
                    {"Agent": start.agent, "Reason": f"status {response.status_code}", "WaitS": wait.total_seconds()},
                )
                report(PairingState.RETRYING)
                continue
            failures = 0
            state = PairingState.WAITING
            code = "slow_down" if response.status_code == 429 else _error_code(text)
            if code == "authorization_pending":
                pass
            elif code == "slow_down":
                interval += _SLOW_DOWN
                longer = retry_after(response.headers, self._now())
                if longer is not None and longer > interval:
                    interval = longer
                state = PairingState.SLOWED_DOWN
                write_log(
                    self._logger,
                    ClientLog.PAIRING_SLOWED_DOWN,
                    {"Agent": start.agent, "IntervalS": _js_round(interval.total_seconds())},
                )
            elif code == "access_denied":
                write_log(self._logger, ClientLog.PAIRING_ENDED, {"Agent": start.agent, "Outcome": "denied"})
                raise FadenstackPairingDeniedError("The sign-in was denied in the browser.")
            elif code == "expired_token":
                raise self._expired(start, "The code expired.")
            elif code == "invalid_grant":
                if wanted != start.agent:
                    raise self._not_redeemable(wanted)
                # For the first agent this is either "not approved" or "a code the server does not know". When the person
                # approved another agent of the pairing, the code is good: the first was refused.
                if await self._collect_another(start):
                    raise self._not_redeemable(wanted)
                raise self._expired(start, "The server no longer knows this code. Get a new one.")
            else:
                if _too_old(response.status_code):
                    raise _unsupported()
                raise to_api_error(response, text)
            wait = interval
            report(state)

    async def redeem(self, start: PairingStart, agent: str) -> PairingResult:
        """Collects another listed agent's tokens after the approval: one request, no waiting, and the tokens are saved for that
        agent. Raises `FadenstackPairingAgentError` (not approved yet, `pending`; not approved for this agent or already
        collected, `not_approved_or_redeemed`, the server's `invalid_grant`; or never on offer, `not_offered`, nothing sent),
        `FadenstackPairingDeniedError` (the person denied the pairing) and `FadenstackPairingExpiredError` (the code
        expired)."""
        pairing_code = _CODES.get(start)
        if pairing_code is None:
            raise TypeError("Redeem a pairing that start() returned.")
        self._offered(start, agent)
        response, text = await self._send("api/agent-tokens/pairings/token", _token_body(start, pairing_code, agent))
        if response.is_success:
            return await self._finish(start, agent, text)
        code = "slow_down" if response.status_code == 429 else _error_code(text)
        if code == "invalid_grant":
            raise self._not_redeemable(agent)
        if code in ("authorization_pending", "slow_down"):
            raise FadenstackPairingAgentError(agent, PairingAgentReason.PENDING, "The person has not approved the pairing yet.")
        if code == "access_denied":
            raise FadenstackPairingDeniedError("The sign-in was denied in the browser.")
        if code == "expired_token":
            raise self._expired(start, "The code expired.")
        if _too_old(response.status_code):
            raise _unsupported()
        raise to_api_error(response, text)

    def _not_redeemable(self, agent: str) -> FadenstackPairingAgentError:
        write_log(self._logger, ClientLog.PAIRING_ENDED, {"Agent": agent, "Outcome": "not redeemable"})
        return FadenstackPairingAgentError(
            agent,
            PairingAgentReason.NOT_APPROVED_OR_REDEEMED,
            f"The sign-in for agent {agent} cannot be collected: the person did not approve it, or it was collected already.",
        )

    async def _collect_another(self, start: PairingStart) -> bool:
        """Collects the first other agent of the pairing that the person approved, and says whether there was one: that tells a
        refused first agent from a code the server does not know (both are `invalid_grant` for the first agent). Only for a
        server that stored several agents; the collected agent is signed in and leaves `start.agents_left`."""
        done = _COLLECTED.get(start, set())
        for other in start.agents:
            if other == start.agent or other in done:
                continue
            try:
                await self.redeem(start, other)
            except FadenstackPairingDeniedError:
                raise
            except FadenstackPairingAgentError as error:
                if error.reason == PairingAgentReason.NOT_APPROVED_OR_REDEEMED:
                    continue  # the next one
                return False  # not approved yet, not offered: it cannot tell
            except Exception:
                return False  # unreachable, expired: it cannot tell
            return True
        return False

    def _offered(self, start: PairingStart, agent: str | None) -> str:
        """The agent to get tokens for: the first by default; one the server did not store (an older server) is refused before
        any request."""
        if agent is None or agent == start.agent:
            return start.agent
        if agent not in start.agents:
            raise FadenstackPairingAgentError(
                agent,
                PairingAgentReason.NOT_OFFERED,
                f"The server did not take agent {agent} into this pairing (it is older than several agents per pairing). "
                "Pair for it separately."
                if agent in start.ignored_agents
                else f"Agent {agent} is not part of this pairing.",
            )
        return agent

    async def _finish(self, start: PairingStart, agent: str, text: str) -> PairingResult:
        not_understood = "The server's sign-in answer was not understood."
        try:
            issued: object = json.loads(text)
            if not isinstance(issued, Mapping):
                raise ValueError(not_understood)
            tokens = read_token_set(cast("Mapping[str, object]", issued), self._now(), agent)
        except Exception:
            raise FadenstackError(not_understood) from None
        if not tokens.access_token or not tokens.refresh_token:
            raise FadenstackError(not_understood)
        await self._store.save(AgentTokenProvider.store_key(self._api, agent), tokens)
        _COLLECTED.setdefault(start, set()).add(agent)
        write_log(self._logger, ClientLog.PAIRING_ENDED, {"Agent": agent, "Outcome": "signed in"})
        return PairingResult(
            agent_slug=tokens.agent or agent,
            device_id=tokens.device_id,
            ignored_agents=start.ignored_agents if start.ignored_agents else None,
            signed_in_user=tokens.user,
        )

    def _expired(self, start: PairingStart, message: str) -> FadenstackPairingExpiredError:
        write_log(self._logger, ClientLog.PAIRING_ENDED, {"Agent": start.agent, "Outcome": "expired"})
        return FadenstackPairingExpiredError(message)

    async def _send(self, path: str, body: object) -> tuple[httpx2.Response, str]:
        """One POST; a request that gets no answer is a `FadenstackUnreachableError` (whose cause names why)."""
        url = self._api.join(path)
        try:
            async with asyncio.timeout(_REQUEST_TIMEOUT.total_seconds()):
                try:
                    async with open_http_client(self._transport) as client:
                        response, answer = await send_capped(
                            client,
                            "POST",
                            url,
                            headers={"content-type": "application/json", "accept": "application/json"},
                            content=json.dumps(body, separators=(",", ":")),
                        )
                except BodyTooLargeError:
                    raise
                except Exception as error:
                    # The message of a network error can carry the address; the caller sees it, a log would not.
                    if not is_network_failure(error):
                        raise host_transport_error(error) from error
                    raise FadenstackUnreachableError(f"Fadenstack could not be reached: {error}", cause=error) from error
        except TimeoutError as error:
            # TypeScript: the fetch's own timeout is a network failure, too.
            raise FadenstackUnreachableError("Fadenstack could not be reached: The operation timed out.", cause=error) from error
        redirected = redirect_error(response, url)
        if redirected is not None:
            raise redirected  # the pairing code is not sent on
        return response, answer.decode("utf-8", errors="replace")

    def _page(self, address: object) -> httpx2.URL:
        """A page the server names, on the server's own origin and nowhere else (the address may be relative)."""
        # PARITY: TypeScript reads a missing address as the text "undefined", a page on the server's own origin. Here a
        # missing or non-text address is "not a web address" (nothing the server could mean is lost).
        try:
            if not isinstance(address, str):
                raise httpx2.InvalidURL("not text")
            url = self._api.join(address)
        except httpx2.InvalidURL:
            raise FadenstackError("The server's sign-in address is not a web address.") from None
        if url.scheme not in ("https", "http") or url.username or url.password or _origin(url) != _origin(self._api):
            raise FadenstackPairingPageElsewhereError(
                "The server named a sign-in page on another address than its own; it was not used. Use the address the console "
                "uses (https, its public name): a proxy in front of the server may pass on another one."
            )
        return url


def _origin(url: httpx2.URL) -> tuple[str, str, int | None]:
    return url.scheme, url.host.lower(), url.port or {"http": 80, "https": 443}.get(url.scheme)


def _object(text: str) -> dict[str, object]:
    try:
        parsed: object = json.loads(text)
    except ValueError:
        return {}
    return cast("dict[str, object]", parsed) if isinstance(parsed, dict) else {}


def _token_body(start: PairingStart, pairing_code: str, agent: str) -> dict[str, str]:
    """The token request: the code, and the agent only when it is not the first (the wire of one agent stays what it was)."""
    return {"pairing_code": pairing_code} if agent == start.agent else {"pairing_code": pairing_code, "agent": agent}


def _too_old(status: int) -> bool:
    """A server older than pairing: no route (404), or a route of the same path for another method (405, as core 0.7.0
    answers)."""
    return status in (404, 405)


def _unsupported() -> FadenstackPairingUnsupportedError:
    return FadenstackPairingUnsupportedError(
        "This server does not support signing in by pairing yet. Ask your IT to update Fadenstack."
    )


def _error_code(body: str) -> str | None:
    """The RFC 8628 error code of an error body: `{"error": ...}`, or `code` / `detail.code` / `error.code`."""
    try:
        root: object = json.loads("{}" if body.strip() == "" else body)
    except ValueError:
        return None  # not JSON: the status says it
    if not isinstance(root, dict):
        return None
    fields = cast("dict[str, object]", root)
    for name in ("code", "error", "detail"):
        found = fields.get(name)
        if isinstance(found, str):
            return found
        if isinstance(found, dict):
            inner = cast("dict[str, object]", found).get("code")
            if isinstance(inner, str):
                return inner
    return None
