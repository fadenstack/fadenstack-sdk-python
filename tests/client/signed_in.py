"""A client signed in to the fake gateway, and a stream read to its end. Not in TypeScript, where the tests write them inline."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fadenstack.client.auth.tokens import login_with_password
from fadenstack.client.chat.types import ChatUpdate
from fadenstack.client.client import FadenstackClient
from fadenstack.testing import FakeGateway


async def login(gateway: FakeGateway, email: str = "user@example.com", password: str = "secret") -> str:  # noqa: S107
    """The user's login token (`POST /api/auth/jwt/login`)."""
    return await login_with_password(api_url=gateway.server_url, email=email, password=password, transport=gateway.transport)


async def signed_in(gateway: FakeGateway, agent: str = "test-agent") -> FadenstackClient:
    """A client for `agent` that signed in with the fake's user, with the device label `Test device`."""
    client, tokens = FadenstackClient.for_agent(server_url=gateway.server_url, agent=agent, transport=gateway.transport)
    await tokens.sign_in(await login(gateway), "Test device")
    return client


async def collect(updates: AsyncIterator[ChatUpdate]) -> list[ChatUpdate]:
    return [u async for u in updates]
