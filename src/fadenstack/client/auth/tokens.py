"""Where a client's access tokens come from: a fixed token, or an agent sign-in kept on this device and renewed. TypeScript:
`@fadenstack/client` `auth/tokens.ts`. .NET: `Fadenstack.Client` `AgentTokenProvider`, `ITokenStore`.

TypeScript's `fetch` option is `transport` (PORTING.md section 5); times are aware UTC `datetime`s (TypeScript: ms since the
epoch) and durations `timedelta`s; `signal` parameters are gone (Python cancels the task).
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Final, Protocol, cast
from weakref import WeakKeyDictionary

import httpx2

from fadenstack.client.errors import (
    FadenstackApiError,
    FadenstackBadCredentialsError,
    FadenstackError,
    FadenstackSignInRequiredError,
    FadenstackUnreachableError,
    host_transport_error,
    is_network_failure,
)
from fadenstack.client.http.error_reader import to_api_error
from fadenstack.client.http.transport import (
    BodyTooLargeError,
    absolute_url,
    form_body,
    open_http_client,
    redirect_error,
    require_secure_url,
    send_capped,
)
from fadenstack.client.logging import ClientLog, FadenstackLogger, write_log

__all__ = [
    "AgentTokenProvider",
    "InProcessLocks",
    "LockManagerLike",
    "MemoryTokenStore",
    "SignedInUser",
    "StaticTokenProvider",
    "TokenProvider",
    "TokenSet",
    "TokenStore",
    "forget_sign_in",
    "login_with_password",
    "read_token_set",
]

_EARLY: Final = timedelta(seconds=30)
"""Renew this long before the access token expires."""

_REFRESH_TIMEOUT: Final = timedelta(seconds=30)
"""How long a refresh may take."""

_LOCK_WAIT: Final = timedelta(seconds=60)
"""How long a renewal waits for another context's renewal of the same sign-in."""

_REVOKE_TIMEOUT: Final = timedelta(seconds=15)
_LIMIT: Final = 3.0e9
"""Seconds a token's lifetime is cut to when the server writes an absurd one (about 95 years)."""


@dataclass(frozen=True, slots=True)
class SignedInUser:
    """Who signed in to an agent on this device: the server's word in its token answers (core 0.7.1)."""

    id: str
    email: str
    display_name: str | None = None
    """TypeScript: `displayName`."""


@dataclass(frozen=True, slots=True)
class TokenSet:
    """An agent sign-in on one device: a short access token and the refresh token that renews it. Times are aware UTC
    (TypeScript: ms since the epoch)."""

    access_token: str
    access_expires_at: datetime
    refresh_token: str
    refresh_expires_at: datetime
    device_id: str
    """This device's sign-in; the server lists and revokes sign-ins by it."""
    agent_id: str
    agent: str
    user: SignedInUser | None = None
    """Who signed in, as the server's answer names them; None from a server that does not say."""


def _text(value: object) -> str:
    """JavaScript's `String(value ?? "")` for what a token answer holds."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e21:
        return str(int(value))
    if isinstance(value, Mapping):
        return "[object Object]"
    if isinstance(value, list):
        return ",".join(_text(v) for v in cast("list[object]", value))
    return str(value)


def _seconds(value: object) -> float:
    """JavaScript's `Number(value ?? 0)`, cut to a range a date can hold; what is no number counts as 0 (it expires at once)."""
    if value is None:
        return 0.0
    number = math.nan
    if isinstance(value, bool):
        number = 1.0 if value else 0.0
    elif isinstance(value, int | float):
        number = float(value)
    elif isinstance(value, str):
        stripped = value.strip()
        if stripped == "":
            number = 0.0
        else:
            try:
                number = float(stripped) if "_" not in stripped else math.nan
            except ValueError:
                number = math.nan
    if math.isnan(number):
        return 0.0
    return max(-_LIMIT, min(_LIMIT, number))


def read_token_set(issued: Mapping[str, object], now: datetime, fallback_agent: str) -> TokenSet:
    """The token set a server's token answer (sign-in, renewal, pairing) stands for. Never throws on what the server wrote in
    `user`: a user without an e-mail is none. TypeScript: `readTokenSet`."""
    user: SignedInUser | None = None
    found = issued.get("user")
    if isinstance(found, Mapping):
        u = cast("Mapping[str, object]", found)
        email = u.get("email")
        if isinstance(email, str) and email:
            display = u.get("display_name")
            user = SignedInUser(id=_text(u.get("id")), email=email, display_name=display if isinstance(display, str) else None)
    agent = issued.get("agent")
    return TokenSet(
        access_token=_text(issued.get("access_token")),
        access_expires_at=now + timedelta(seconds=_seconds(issued.get("expires_in"))),
        refresh_token=_text(issued.get("refresh_token")),
        refresh_expires_at=now + timedelta(seconds=_seconds(issued.get("refresh_expires_in"))),
        device_id=_text(issued.get("device_id")),
        agent_id=_text(issued.get("agent_id")),
        agent=fallback_agent if agent is None else _text(agent),
        user=user,
    )


class TokenProvider(Protocol):
    """Where a client's access tokens come from."""

    async def get_access_token(self) -> str:
        """A token valid now. Refreshes when it has to. TypeScript: `getAccessToken`."""
        ...

    async def invalidate(self, rejected_token: str) -> None:
        """The server refused the last token (401): the next call must not reuse it."""
        ...


class StaticTokenProvider:
    """A fixed token: an API token for the plain routes, or a user's login token for tests and tools."""

    def __init__(self, token: str) -> None:
        if not token or not token.strip():
            raise TypeError("A token is required.")
        self._token = token

    async def get_access_token(self) -> str:
        return self._token

    async def invalidate(self, rejected_token: str) -> None:
        return None


class TokenStore(Protocol):
    """Keeps an agent's sign-in between runs. A browser extension keeps it in `chrome.storage`, a desktop app in a file
    (the Python SDK's session store is the .NET SDK's)."""

    async def load(self, key: str) -> TokenSet | None: ...

    async def save(self, key: str, tokens: TokenSet) -> None: ...

    async def delete(self, key: str) -> None: ...


class MemoryTokenStore:
    """Only in memory: a sign-in lasts as long as the process."""

    def __init__(self) -> None:
        self._tokens: dict[str, TokenSet] = {}

    async def load(self, key: str) -> TokenSet | None:
        return self._tokens.get(key)

    async def save(self, key: str, tokens: TokenSet) -> None:
        self._tokens[key] = tokens  # a `TokenSet` cannot change, so the copy TypeScript makes is not needed

    async def delete(self, key: str) -> None:
        self._tokens.pop(key, None)


async def forget_sign_in(store: TokenStore, server: str | httpx2.URL, agent: str) -> None:
    """Forgets the sign-in kept on this device for `agent` at `server` in `store` (the key `AgentTokenProvider` keeps it under:
    the backend's address and the agent). Only the device's copy: the server ends the sign-in when it expires or at a
    sign-out. For a host whose person removed another identity's data (`HostDataRemoval`, 0.3.1); `server` is the address
    `MyDataIdentity.server` names. .NET: `AgentTokenProvider.ForgetAsync`. TypeScript: `forgetSignIn`."""
    if store is None:  # pyright: ignore[reportUnnecessaryComparison]
        raise TypeError("A token store is required.")
    try:
        address = absolute_url(server, "server")
    except TypeError:
        raise ValueError("An absolute address is needed.") from None
    if not isinstance(agent, str) or not agent.strip():  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError("An agent is needed.")
    await store.delete(AgentTokenProvider.store_key(address, agent))


class LockManagerLike(Protocol):
    """What a provider needs of the Web Locks API (`navigator.locks`): one holder at a time per name, across every context
    that shares a store. An object whose `lock(name)` returns an async context manager that is held for as long as the
    renewal runs. TypeScript: `LockManagerLike` (`request(name, { signal }, callback)`); the default is `InProcessLocks`."""

    def lock(self, name: str) -> AbstractAsyncContextManager[None]: ...


class InProcessLocks:
    """One asyncio lock per name and event loop: renewals of one sign-in inside this process wait for each other. The Python
    counterpart of the platform's `navigator.locks`, which is what a provider uses when the app gives none. Not in
    TypeScript, where the browser provides it."""

    def __init__(self) -> None:
        self._locks: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = WeakKeyDictionary()

    @asynccontextmanager
    async def lock(self, name: str) -> AsyncGenerator[None]:
        by_name = self._locks.setdefault(asyncio.get_running_loop(), {})
        async with by_name.setdefault(name, asyncio.Lock()):
            yield


_PROCESS_LOCKS: Final = InProcessLocks()


def _now() -> datetime:
    return datetime.now(UTC)


class AgentTokenProvider:
    """An agent sign-in on this device: a short access token for one agent, renewed with a refresh token the server replaces
    on every use. Kept in a `TokenStore` between runs. Concurrent callers share one refresh; contexts that share the store
    renew one at a time (`locks`), and whoever comes second takes the renewed sign-in from the store."""

    def __init__(
        self,
        *,
        api_url: str | httpx2.URL,
        agent: str,
        store: TokenStore | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        now: Callable[[], datetime] = _now,
        allow_insecure_http: bool = False,
        logger: FadenstackLogger | None = None,
        locks: LockManagerLike | None = _PROCESS_LOCKS,
    ) -> None:
        """
        `api_url`: the backend (usually the server URL). `agent`: the agent's slug or id. `store`: where the sign-in is kept;
        in memory by default. `transport`: TypeScript's `fetch`. `now`: the time, for tests. `allow_insecure_http`: allow
        `http://` to another machine; off: tokens go over https, or plain http only to this machine. `logger`: where
        renewals and sign-outs are logged (the agent only; never a token). `locks`: where renewals of one sign-in wait for
        each other across contexts that share the store (several processes or tasks): `InProcessLocks` by default (the
        platform's `navigator.locks` of TypeScript); None for none.
        """
        base = require_secure_url(api_url, "api_url", allow_insecure_http)
        self._api_url = base if base.path.endswith("/") else base.copy_with(path=f"{base.path}/")
        self.agent = agent
        self._store: TokenStore = store if store is not None else MemoryTokenStore()
        self._transport = transport
        self._now = now
        self._key = AgentTokenProvider.store_key(self._api_url, agent)
        self._logger = logger
        self._locks = locks
        self._tokens: TokenSet | None = None
        self._loaded = False
        self._refreshing: asyncio.Task[TokenSet] | None = None

    @staticmethod
    def store_key(api_url: str | httpx2.URL, agent: str) -> str:
        """The key a sign-in is kept under: the backend and the agent. TypeScript: `storeKey`."""
        text = str(absolute_url(api_url, "api_url"))
        base = text if text.endswith("/") else f"{text}/"
        return f"{base}|{agent}"

    @property
    def device_id(self) -> str | None:
        """The device's sign-in id, once signed in (or loaded). TypeScript: `deviceId`."""
        return self._tokens.device_id if self._tokens is not None else None

    @property
    def signed_in_user(self) -> SignedInUser | None:
        """Who signed in, once signed in (or loaded) and when the server said; for the app to show. TypeScript:
        `signedInUser`."""
        return self._tokens.user if self._tokens is not None else None

    async def get_signed_in_user(self) -> SignedInUser | None:
        """Who signed in, read from the store when it is not loaded yet. TypeScript: `getSignedInUser`."""
        current = await self._current()
        return current.user if current is not None else None

    async def sign_in(self, login_token: str, device_label: str | None = None) -> TokenSet:
        """Signs in to the agent with the user's login token (from `login_with_password`, or the organisation's single sign-on).
        Refused with 403 when the user has no grant. The login token itself is not kept. TypeScript: `signIn`."""
        body: dict[str, object] = {"agent": self.agent}
        if device_label:
            body["device_label"] = device_label[:200]
        tokens = await self._issue("api/agent-tokens", body, login_token)
        await self._remember(tokens)
        return tokens

    async def is_signed_in(self) -> bool:
        """Whether a sign-in is kept that can still be renewed. TypeScript: `isSignedIn`."""
        tokens = await self._current()
        return tokens is not None and tokens.refresh_expires_at > self._now()

    async def sign_out(self) -> None:
        """Signs out: asks the server to revoke the sign-in (`POST /api/agent-tokens/revoke` with the refresh token), then
        deletes the tokens on this device (OWASP ASVS 5.0 7.4.1: ending a session ends it at the server). The revoke is best
        effort: when the server cannot be reached or refuses (an older one has no such route), the tokens are deleted anyway
        and the sign-in ends at the server on its own, or in the console's list of sign-ins. The refresh token is never
        logged. Afterwards the provider reports that sign-in is required. .NET: `AgentTokenProvider.SignOutAsync`.
        TypeScript: `signOut`."""
        current = self._tokens
        if current is None and not self._loaded:
            current = await self._store.load(self._key)
        revoked = False
        try:
            if current is not None and current.refresh_token:
                revoked = await self._revoke(current.refresh_token)
        finally:
            self._tokens = None
            self._loaded = True
            await self._store.delete(self._key)
        write_log(self._logger, ClientLog.SIGNED_OUT, {"Agent": self.agent, "Revoked": revoked})

    async def _revoke(self, refresh_token: str) -> bool:
        """Whether the server confirmed (any 2xx); a failure of any kind is not an error here."""
        try:
            async with asyncio.timeout(_REVOKE_TIMEOUT.total_seconds()), open_http_client(self._transport) as client:
                response, _ = await send_capped(
                    client,
                    "POST",
                    self._api_url.join("api/agent-tokens/revoke"),
                    headers={"content-type": "application/json", "accept": "application/json"},
                    content=json.dumps({"refresh_token": refresh_token}, separators=(",", ":")),
                )
            return response.is_success
        except Exception as error:
            write_log(self._logger, ClientLog.SIGN_OUT_REVOKE_FAILED, {"Agent": self.agent, "Reason": type(error).__name__})
            return False  # best effort: the tokens go from this device either way

    async def get_access_token(self) -> str:
        current = await self._current()
        if current is not None and current.access_expires_at - _EARLY > self._now():
            return current.access_token
        # One refresh for every caller, under its own time limit: one caller giving up does not fail the others.
        if self._refreshing is None:
            task = asyncio.ensure_future(self._refresh(current))
            task.add_done_callback(self._refreshed)
            self._refreshing = task
        tokens = await asyncio.shield(self._refreshing)
        return tokens.access_token

    def _refreshed(self, task: asyncio.Task[TokenSet]) -> None:
        if self._refreshing is task:
            self._refreshing = None
        if not task.cancelled():
            task.exception()  # whoever waited has it; this keeps an unwaited failure from being reported twice

    async def invalidate(self, rejected_token: str) -> None:
        if self._tokens is not None and self._tokens.access_token == rejected_token:
            self._tokens = replace(self._tokens, access_expires_at=self._now() - timedelta(seconds=60))

    async def _refresh(self, current: TokenSet | None) -> TokenSet:
        """Renews under the lock on this sign-in, so that contexts sharing the store renew one at a time: the refresh token
        changes on every renewal, and the server ends the whole sign-in when an old one comes back. .NET: the store's
        `ITokenStoreLock`."""
        if self._locks is None:
            return await self._renew(current)
        waited = asyncio.timeout(_LOCK_WAIT.total_seconds())
        async with AsyncExitStack() as stack:
            try:
                async with waited:
                    await stack.enter_async_context(self._locks.lock(f"fadenstack.renewal:{self._key}"))
            except TimeoutError:
                if waited.expired():
                    raise FadenstackError(
                        f"Another tab or window has been renewing this sign-in for {round(_LOCK_WAIT.total_seconds())} s; "
                        "try again."
                    ) from None
                raise
            return await self._renew(current)

    async def _renew(self, current: TokenSet | None) -> TokenSet:
        # Another context may have renewed meanwhile (or signed in again): then the store holds a refresh token other than
        # the one this provider has, and that sign-in is taken instead of renewing with a refresh token already used.
        stored = await self._store.load(self._key)
        if stored is not None and stored.refresh_token != (current.refresh_token if current is not None else None):
            self._tokens = stored
            self._loaded = True
            if stored.access_expires_at - _EARLY > self._now():
                return stored
            current = stored
        if current is None or current.refresh_expires_at <= self._now():
            raise FadenstackSignInRequiredError(f"Sign in to the agent '{self.agent}' on this device.")
        try:
            renewed = await self._issue(
                "api/agent-tokens/refresh", {"refresh_token": current.refresh_token}, None, _REFRESH_TIMEOUT
            )
        except Exception as error:
            write_log(
                self._logger,
                ClientLog.TOKEN_REFRESH_FAILED,
                {
                    "Agent": self.agent,
                    "Reason": f"status {error.status}" if isinstance(error, FadenstackApiError) else type(error).__name__,
                },
            )
            if isinstance(error, FadenstackApiError) and error.status in (401, 403):
                # Revoked, reused elsewhere (the whole sign-in ended), or the user lost access.
                await self._forget()
                raise FadenstackSignInRequiredError(
                    f"The sign-in to '{self.agent}' ended: {error.message}", cause=error
                ) from error
            raise
        # A renewal may leave out who signed in: it is still the same person.
        if renewed.user is None and current.user is not None:
            renewed = replace(renewed, user=current.user)
        await self._remember(renewed)
        write_log(self._logger, ClientLog.TOKEN_REFRESHED, {"Agent": self.agent})
        return renewed

    async def _forget(self) -> None:
        """The sign-in is gone on this device (the server ended it): no call to the server."""
        self._tokens = None
        self._loaded = True
        await self._store.delete(self._key)

    async def _current(self) -> TokenSet | None:
        # Nothing kept: read the store again, a pairing (AgentPairing saves to the same store) or another task may have signed
        # in since. A kept sign-in stays cached; renewing it goes through this provider.
        if not self._loaded or self._tokens is None:
            self._tokens = await self._store.load(self._key)
            self._loaded = True
        return self._tokens

    async def _remember(self, tokens: TokenSet) -> None:
        self._tokens = tokens
        self._loaded = True
        await self._store.save(self._key, tokens)

    async def _issue(self, path: str, body: object, bearer: str | None, limit: timedelta | None = None) -> TokenSet:
        headers = {"content-type": "application/json", "accept": "application/json"}
        if bearer:
            headers["authorization"] = f"Bearer {bearer}"
        url = self._api_url.join(path)
        async with asyncio.timeout(limit.total_seconds() if limit is not None else None):
            try:
                async with open_http_client(self._transport) as client:
                    response, answer = await send_capped(
                        client, "POST", url, headers=headers, content=json.dumps(body, separators=(",", ":"))
                    )
            except BodyTooLargeError:
                raise
            except Exception as error:
                if not is_network_failure(error):
                    raise host_transport_error(error) from error
                raise FadenstackUnreachableError(f"Fadenstack could not be reached: {error}", cause=error) from error
        redirected = redirect_error(response, url)
        if redirected is not None:
            raise redirected
        text = answer.decode("utf-8", errors="replace")
        if not response.is_success:
            raise to_api_error(response, text)
        return read_token_set(cast("Mapping[str, object]", json.loads(text)), self._now(), self.agent)


async def login_with_password(
    *,
    api_url: str | httpx2.URL,
    email: str,
    password: str,
    transport: httpx2.AsyncBaseTransport | None = None,
    allow_insecure_http: bool = False,
) -> str:
    """The user's login token from their e-mail and password (`POST /api/auth/jwt/login`), to sign in to agents with. Keep it
    only as long as the sign-in takes. `allow_insecure_http`: allow `http://` to another machine (a development server); off:
    the password goes over https only. TypeScript: `loginWithPassword` (`PasswordLoginOptions`)."""
    base = require_secure_url(api_url, "api_url", allow_insecure_http)
    url = (base if base.path.endswith("/") else base.copy_with(path=f"{base.path}/")).join("api/auth/jwt/login")
    # PARITY: .NET's `PasswordLogin` gives the request a 30 s limit; TypeScript sets none (only the caller's signal), and so
    # does this port: cancel the task to give up sooner.
    try:
        async with open_http_client(transport) as client:
            response, answer = await send_capped(
                client,
                "POST",
                url,
                headers={"content-type": "application/x-www-form-urlencoded", "accept": "application/json"},
                content=form_body({"username": email, "password": password}),
            )
    except BodyTooLargeError:
        raise
    except Exception as error:
        if not is_network_failure(error):
            raise host_transport_error(error) from error
        raise FadenstackUnreachableError(f"Fadenstack could not be reached: {error}", cause=error) from error
    redirected = redirect_error(response, url)
    if redirected is not None:
        raise redirected
    text = answer.decode("utf-8", errors="replace")
    if not response.is_success:
        if response.status_code == 400 and "LOGIN_BAD_CREDENTIALS" in text:
            raise FadenstackBadCredentialsError
        raise to_api_error(response, text)
    token: object
    try:
        parsed: object = json.loads(text)
        if parsed is None:
            raise ValueError("null")  # `null["access_token"]` throws in TypeScript, too
        token = cast("Mapping[str, object]", parsed).get("access_token") if isinstance(parsed, Mapping) else None
    except ValueError:
        # A web page where the API should be: another server, or a path in front of Fadenstack's.
        raise FadenstackApiError(
            response.status_code, "This address does not answer like a Fadenstack server.", code="not_fadenstack"
        ) from None
    if not isinstance(token, str) or not token:
        raise FadenstackError("The server gave no login token.")
    return token
