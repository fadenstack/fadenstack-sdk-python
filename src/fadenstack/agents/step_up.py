"""The second sign-in before Bypass is switched on (OWASP ASVS 5.0 7.5.3): the person signs in again in the browser -- the
account's password, or the organisation's sign-in forced fresh -- and approves there, as when the app was paired. The app never
sees a password. Only the Bypass card's Allow (or an app set to `bypass` permission mode) starts one; never the model.
TypeScript: `@fadenstack/agents` `stepUp.ts`. .NET: `Fadenstack.Agents/Approvals/StepUp.cs` (`StepUpRequest`, `StepUpStage`,
`IStepUpHandler`, `BypassSignInException`, `SystemBrowser`, `StepUpProofs`).

The `signal` parameters of TypeScript have no counterpart: Python cancels the task (`asyncio.CancelledError`), and a handler is
told `cancelled` before the cancellation goes on.

PARITY: TypeScript's `openInBrowser` opens a window with `window.open` and cuts the new page off from the app's (no `opener`). A
desktop has neither, so this follows .NET's `SystemBrowser.Open`: the system's browser, through `webbrowser`, for http and https
only. `browser_step_up` runs it in a thread, so a slow desktop shell never holds the event loop.
"""

from __future__ import annotations

import asyncio
import webbrowser
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol, TypeGuard

import httpx2

from fadenstack.client import FadenstackError
from fadenstack.client.grants import StepUpPollError

if TYPE_CHECKING:
    from fadenstack.agents.agent import FadenstackAgent

__all__ = [
    "BypassSignInError",
    "StepUpHandler",
    "StepUpProofs",
    "StepUpRequest",
    "StepUpStage",
    "browser_step_up",
    "is_step_up_handler",
    "open_in_browser",
]


@dataclass(frozen=True, slots=True, kw_only=True)
class StepUpRequest:
    """The second sign-in before Bypass is switched on (OWASP ASVS 5.0 7.5.3): the person signs in again in the browser -- the
    account's password, or the organisation's sign-in forced fresh -- and approves there, as when the app was paired. The app
    never sees a password. Only the Bypass card's Allow (or an app set to `bypass` permission mode) starts one; never the model.
    .NET: `Fadenstack.Agents.StepUpRequest`."""

    link: httpx2.URL
    """The page to open, with its code in the fragment (no server sees it). Always on the API's own origin."""
    user_code: str
    """The code the page shows (`XXXX-XXXX`), for the person to compare. TypeScript: `userCode`."""
    expires_at: datetime
    """When the step-up stops working, by this device's clock (an aware UTC `datetime`). TypeScript: `expiresAt`."""
    conversation_id: str | None = None
    """The conversation whose Bypass it is for; None for one started before its conversation exists. TypeScript:
    `conversationId`."""


class StepUpStage(StrEnum):
    """How a second sign-in stands: `browser` (the page is open; the app waits), `approved` (the app has the proof and asks the
    server for the grant), `denied`, `timed_out` (nobody approved it in time), `failed` (the page could not be opened, or the
    server could not be reached), `cancelled` (the app stopped waiting). TypeScript: the string union `StepUpStage` (same
    values)."""

    BROWSER = "browser"
    APPROVED = "approved"
    DENIED = "denied"
    TIMED_OUT = "timed_out"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StepUpHandler(Protocol):
    """The app's side of the second sign-in: it opens the link in a window of its own -- the system browser or a new tab, never
    an iframe of the app's page -- and shows that it waits. A UI's approval handler that also implements this is used for it; an
    app without one gets no Bypass (and announces none). .NET: `IStepUpHandler`."""

    async def open(self, request: StepUpRequest) -> bool:
        """Opens the request's link in the person's browser; False when it could not (then no Bypass)."""
        ...

    def report(self, request: StepUpRequest, stage: StepUpStage) -> None:
        """How the second sign-in stands now, for the app to show."""
        ...


def is_step_up_handler(value: object) -> TypeGuard[StepUpHandler]:
    """Whether `value` has the shape of a step-up handler (an approval handler may be one too). TypeScript:
    `isStepUpHandler`."""
    return value is not None and callable(getattr(value, "open", None)) and callable(getattr(value, "report", None))


class BypassSignInError(Exception):
    """A Bypass that was not switched on because the second sign-in did not happen (`stage` says why). .NET:
    `BypassSignInException`."""

    def __init__(self, stage: StepUpStage, message: str) -> None:
        super().__init__(message)
        self.stage = stage


def open_in_browser(link: httpx2.URL | str) -> bool:
    """Opens `link` (http or https only) in the person's browser. False when it is no such address or the system could not.
    For an app on a desktop; an extension or a shell of its own gives its own handler. TypeScript: `openInBrowser`. .NET:
    `SystemBrowser.Open`."""
    try:
        url = link if isinstance(link, httpx2.URL) else httpx2.URL(link)
        if url.scheme not in ("https", "http"):
            return False
        return bool(webbrowser.open(str(url), new=2))
    except Exception:
        return False


class _BrowserStepUp:
    def __init__(self, report: Callable[[StepUpRequest, StepUpStage], None] | None) -> None:
        self._report = report

    async def open(self, request: StepUpRequest) -> bool:
        return await asyncio.to_thread(open_in_browser, request.link)

    def report(self, request: StepUpRequest, stage: StepUpStage) -> None:
        if self._report is not None:
            self._report(request, stage)


def browser_step_up(report: Callable[[StepUpRequest, StepUpStage], None] | None = None) -> StepUpHandler:
    """A step-up handler that opens the page with `open_in_browser`; `report` shows the stages, if the app wants them.
    TypeScript: `browserStepUp`."""
    return _BrowserStepUp(report)


_MARGIN: Final = timedelta(seconds=15)
"""A proof this close to its end is not used: the request could arrive after it."""


async def _wait(interval: timedelta) -> None:
    """Waits `interval`; a cancellation ends it."""
    await asyncio.sleep(interval.total_seconds())


class StepUpProofs:
    """The device's proof of a fresh sign-in for Bypass, in memory only: never logged, never written to a store, never in a
    transcript. One proof covers every Bypass the person switches on with this agent on this device while it is fresh (5 minutes
    by the server's clock): parallel chats need one sign-in. Internal. .NET: `StepUpProofs`."""

    def __init__(self, agent: FadenstackAgent) -> None:
        self._agent = agent
        self._proof: str | None = None
        self._until: datetime | None = None
        self._lock = asyncio.Lock()
        self.delay: Callable[[timedelta], Awaitable[None]] = _wait
        """Waits between polls; a test makes it instant."""

    @property
    def fresh(self) -> str | None:
        """The proof while it is fresh; None otherwise."""
        if self._proof is not None and self._until is not None and self._agent.clock() < self._until:
            return self._proof
        return None

    def forget(self) -> None:
        """Forgets the proof (the server refused it)."""
        self._proof = None
        self._until = None

    async def obtain(self, handler: StepUpHandler, conversation_id: str | None, longest_minutes: int | None) -> str:
        """A fresh proof: the one held while it lasts, else a new second sign-in through `handler`. Parallel chats asking at once
        share one sign-in. Raises `BypassSignInError` when none came of it."""
        async with self._lock:
            held = self.fresh
            if held is not None:
                return held
            return await self._sign_in_again(handler, conversation_id, longest_minutes)

    async def _sign_in_again(self, handler: StepUpHandler, conversation_id: str | None, longest_minutes: int | None) -> str:
        api = self._agent.backend
        try:
            started = await api.start_step_up(longest_minutes, self._agent.grants.client_version)
        except FadenstackError as error:
            raise BypassSignInError(StepUpStage.FAILED, f"The second sign-in could not be started: {error.message}") from error
        request = StepUpRequest(
            conversation_id=conversation_id,
            link=httpx2.URL(started.verification_uri_complete),
            user_code=started.user_code,
            expires_at=self._agent.clock() + started.expires_in,
        )
        try:
            opened = await handler.open(request)
        except asyncio.CancelledError:
            handler.report(request, StepUpStage.CANCELLED)
            raise
        except Exception:
            opened = False
        if not opened:
            handler.report(request, StepUpStage.FAILED)
            raise BypassSignInError(StepUpStage.FAILED, "The browser could not be opened for the second sign-in.")
        handler.report(request, StepUpStage.BROWSER)
        interval = max(timedelta(seconds=1), started.interval)
        try:
            while self._agent.clock() < request.expires_at:
                await self.delay(interval)
                polled = await api.poll_step_up(started.step_up_code)
                if polled.proof is not None and len(polled.proof.proof) > 0:
                    self._proof = polled.proof.proof
                    self._until = self._agent.clock() + polled.proof.expires_in - _MARGIN
                    handler.report(request, StepUpStage.APPROVED)
                    return polled.proof.proof
                if polled.error == StepUpPollError.AUTHORIZATION_PENDING:
                    continue
                if polled.error == StepUpPollError.SLOW_DOWN:
                    interval = max(interval + timedelta(seconds=5), polled.interval or timedelta(0))
                    continue
                if polled.error == StepUpPollError.EXPIRED_TOKEN:
                    handler.report(request, StepUpStage.TIMED_OUT)
                    raise BypassSignInError(StepUpStage.TIMED_OUT, "The second sign-in took too long.")
                handler.report(request, StepUpStage.DENIED)
                raise BypassSignInError(StepUpStage.DENIED, "The second sign-in was denied.")
        except BypassSignInError:
            raise
        except asyncio.CancelledError:
            handler.report(request, StepUpStage.CANCELLED)
            raise
        except FadenstackError as error:
            handler.report(request, StepUpStage.FAILED)
            raise BypassSignInError(StepUpStage.FAILED, f"The second sign-in could not be checked: {error.message}") from error
        handler.report(request, StepUpStage.TIMED_OUT)
        raise BypassSignInError(StepUpStage.TIMED_OUT, "The second sign-in took too long.")
