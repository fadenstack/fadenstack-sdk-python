"""Two contexts keep the same agent sign-in (a browser extension's side panel and its service worker share chrome.storage): the
refresh token changes on every renewal, and the server ends the whole sign-in when an old one comes back. So one context renews
at a time (Web Locks), and the other takes the renewed sign-in from the store. TypeScript:
`test/renewal.test.ts`.

Adaptations: a Python app has no `navigator.locks`; the provider's default is `InProcessLocks` (one lock per name and event
loop), which the third case plays in its place, and the platform-fit check at the end of the TypeScript file is a type
assertion here (`pyright` checks it).
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import httpx2

from fadenstack.client.auth.tokens import AgentTokenProvider, InProcessLocks, LockManagerLike, MemoryTokenStore, TokenSet

from .clock import body_of, json_response

API = "https://faden.test/"
AGENT = "docs-assistant"
KEY = AgentTokenProvider.store_key(API, AGENT)

_FITS: LockManagerLike = InProcessLocks()  # the default fits the protocol, as the platform's LockManager fits TypeScript's


def expired() -> TokenSet:
    """A sign-in whose access token has expired and whose refresh token is still good."""
    now = datetime.now(UTC)
    return TokenSet(
        access_token="access-1",
        access_expires_at=now - timedelta(seconds=60),
        refresh_token="refresh-1",
        refresh_expires_at=now + timedelta(seconds=86_400),
        device_id="device-1",
        agent_id="agent-1",
        agent=AGENT,
    )


class RotatingServer:
    """The backend's refresh route: each refresh token works once; one that comes back ends the sign-in."""

    def __init__(self, takes_ms: int) -> None:
        self.takes_ms = takes_ms
        self.valid: str | None = "refresh-1"
        self.issued = 1
        self.renewals = 0
        self.reused = 0
        self.transport = httpx2.MockTransport(self.handle)

    @property
    def counts(self) -> dict[str, int]:
        return {"renewals": self.renewals, "reused": self.reused}

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        presented = body_of(request)["refresh_token"]
        await asyncio.sleep(self.takes_ms / 1000)  # long enough for the other context to try meanwhile
        if presented != self.valid:
            self.reused += 1
            self.valid = None  # reuse detection: the whole sign-in ends
            return json_response(401, {"detail": {"code": "refresh_reused", "message": "Signed out."}})
        self.renewals += 1
        self.issued += 1
        self.valid = f"refresh-{self.issued}"
        return json_response(
            200,
            {
                "access_token": f"access-{self.issued}",
                "expires_in": 600,
                "refresh_token": self.valid,
                "refresh_expires_in": 86_400,
                "device_id": "device-1",
                "agent_id": "agent-1",
                "agent": AGENT,
            },
        )


class Locks:
    """The Web Locks API's promise, as navigator.locks keeps it: one holder per name, in the order asked."""

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self.names: list[str] = []

    @asynccontextmanager
    async def lock(self, name: str) -> AsyncGenerator[None]:
        self.names.append(name)
        async with self._locks.setdefault(name, asyncio.Lock()):
            yield


async def test_renews_once_when_both_renew_at_the_same_moment_and_both_keep_the_sign_in() -> None:
    store = MemoryTokenStore()  # chrome.storage, shared by both
    await store.save(KEY, expired())
    server = RotatingServer(150)
    locks = Locks()
    panel = AgentTokenProvider(api_url=API, agent=AGENT, store=store, transport=server.transport, locks=locks)
    worker = AgentTokenProvider(api_url=API, agent=AGENT, store=store, transport=server.transport, locks=locks)

    tokens = await asyncio.gather(panel.get_access_token(), worker.get_access_token())

    assert server.counts == {"renewals": 1, "reused": 0}
    assert tokens == ["access-2", "access-2"]
    stored = await store.load(KEY)
    assert stored is not None
    assert stored.refresh_token == "refresh-2"
    assert locks.names == [f"fadenstack.renewal:{KEY}", f"fadenstack.renewal:{KEY}"]


async def test_takes_the_sign_in_another_context_renewed_instead_of_renewing_with_the_old_refresh_token() -> None:
    store = MemoryTokenStore()
    await store.save(KEY, expired())
    server = RotatingServer(0)
    panel = AgentTokenProvider(api_url=API, agent=AGENT, store=store, transport=server.transport, locks=None)
    worker = AgentTokenProvider(api_url=API, agent=AGENT, store=store, transport=server.transport, locks=None)
    assert await worker.is_signed_in() is True  # the worker has read the old sign-in

    assert await panel.get_access_token() == "access-2"
    assert await worker.get_access_token() == "access-2"

    assert server.counts == {"renewals": 1, "reused": 0}


async def test_uses_the_in_process_locks_when_the_app_gives_none() -> None:
    store = MemoryTokenStore()
    await store.save(KEY, expired())
    server = RotatingServer(50)
    panel = AgentTokenProvider(api_url=API, agent=AGENT, store=store, transport=server.transport)
    worker = AgentTokenProvider(api_url=API, agent=AGENT, store=store, transport=server.transport)

    tokens = await asyncio.gather(panel.get_access_token(), worker.get_access_token())

    assert tokens == ["access-2", "access-2"]
    assert server.counts == {"renewals": 1, "reused": 0}
