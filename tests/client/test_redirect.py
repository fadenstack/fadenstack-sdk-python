"""The SDK follows no redirect: a 307 or 308 would send the body again (chat text, a refresh token, a password, a pairing code) to
wherever it points. A redirect is a typed error that names where it pointed, and nothing reaches the other address.
Real sockets and the platform's client: another port is another origin. TypeScript:
`test/redirect.test.ts`.

`redirectOpaque.test.ts` is not ported: a browser's `fetch` answers `redirect: "manual"` with an opaque redirect (type
`opaqueredirect`, status 0, no headers), and `httpx2` has no such answer, so `redirect_error` reads a 3xx only.
"""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urljoin, urlsplit

import pytest

from fadenstack.client.auth.pairing import AgentPairing, PairingClient
from fadenstack.client.auth.tokens import AgentTokenProvider, MemoryTokenStore, StaticTokenProvider, TokenSet, login_with_password
from fadenstack.client.chat.types import UserMessage
from fadenstack.client.client import FadenstackClient
from fadenstack.client.errors import FadenstackApiError
from fadenstack.client.resources.agent_setup import create_agent

Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


async def read_request(reader: asyncio.StreamReader) -> tuple[str, str, str]:
    head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
    method, target, _ = head[0].split(" ", 2)
    length = 0
    for line in head[1:]:
        name, _, value = line.partition(":")
        if name.lower() == "content-length":
            length = int(value.strip())
    body = (await reader.readexactly(length)).decode("utf-8") if length else ""
    return method, target, body


async def listen(handler: Handler) -> tuple[asyncio.Server, str]:
    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, f"http://127.0.0.1:{port}/"


@dataclass
class Servers:
    server_url: str
    elsewhere_url: str
    reached_elsewhere: list[str]


@pytest.fixture
async def servers() -> AsyncGenerator[Servers]:
    reached: list[str] = []

    async def elsewhere_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        method, target, body = await read_request(reader)
        reached.append(f"{method} {target} {body}")
        writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: 2\r\nconnection: close\r\n\r\n{}")
        await writer.drain()
        writer.close()

    elsewhere, elsewhere_url = await listen(elsewhere_handler)

    async def server_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        _, target, _ = await read_request(reader)
        location = urljoin(elsewhere_url, target[1:])
        writer.write(
            f"HTTP/1.1 307 Temporary Redirect\r\nlocation: {location}\r\ncontent-length: 0\r\nconnection: close\r\n\r\n".encode()
        )
        await writer.drain()
        writer.close()

    server, server_url = await listen(server_handler)
    try:
        yield Servers(server_url, elsewhere_url, reached)
    finally:
        for s in (server, elsewhere):
            s.close()
            await s.wait_closed()


async def refused(s: Servers, work: Callable[[], Awaitable[object]]) -> None:
    with pytest.raises(FadenstackApiError) as raised:
        await work()
    assert raised.value.status == 307
    assert raised.value.code == "redirect"
    assert urlsplit(s.elsewhere_url).netloc in str(raised.value)  # where it pointed
    assert s.reached_elsewhere == []  # nothing was sent there


def docs_client(s: Servers) -> FadenstackClient:
    return FadenstackClient(
        server_url=s.server_url, agent="docs-assistant", credentials=StaticTokenProvider("SECRET-TOKEN"), allow_insecure_http=True
    )


async def test_is_refused_for_an_api_call(servers: Servers) -> None:
    client = docs_client(servers)
    assert client.agent is not None
    await refused(servers, client.agent.get_profile)


async def test_is_refused_for_a_chat_whose_text_never_goes_elsewhere(servers: Servers) -> None:
    client = docs_client(servers)

    async def chat() -> None:
        async for _ in client.chat.stream([UserMessage(role="user", content="SECRET plan")]):
            pass  # reading

    await refused(servers, chat)


async def test_is_refused_for_a_renewal_whose_refresh_token_never_goes_elsewhere_and_the_sign_in_is_kept(
    servers: Servers,
) -> None:
    store = MemoryTokenStore()
    key = AgentTokenProvider.store_key(servers.server_url, "docs-assistant")
    now = datetime.now(UTC)
    await store.save(
        key,
        TokenSet(
            access_token="a",
            access_expires_at=now - timedelta(seconds=60),
            refresh_token="SECRET-REFRESH",
            refresh_expires_at=now + timedelta(seconds=86_400),
            device_id="d",
            agent_id="a-1",
            agent="docs-assistant",
        ),
    )
    tokens = AgentTokenProvider(api_url=servers.server_url, agent="docs-assistant", store=store)

    await refused(servers, tokens.get_access_token)

    kept = await store.load(key)
    assert kept is not None
    assert kept.refresh_token == "SECRET-REFRESH"


async def test_is_refused_for_a_password_login_whose_password_never_goes_elsewhere(servers: Servers) -> None:
    await refused(
        servers,
        lambda: login_with_password(api_url=servers.server_url, email="anna@example.com", password="SECRET-PASSWORD"),
    )


async def test_is_refused_for_creating_an_agent(servers: Servers) -> None:
    await refused(
        servers,
        lambda: create_agent(api_url=servers.server_url, login_token="SECRET-LOGIN", definition={"name": "Docs"}),
    )


async def test_is_refused_for_a_pairing(servers: Servers) -> None:
    pairing = AgentPairing(api_url=servers.server_url)
    await refused(
        servers,
        lambda: pairing.start("docs-assistant", "PC", PairingClient(name="Browser assistant", version="1.0", os="Chrome 140")),
    )
