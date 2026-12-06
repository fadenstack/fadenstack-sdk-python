"""The MCP tests' fixtures: the fake servers a test makes are stopped when it ends."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from .fake_server import FakeMcpServer
from .rig import BUILT


@pytest.fixture
async def fakes() -> AsyncIterator[Callable[..., FakeMcpServer]]:
    """`fakes(tools=..., instructions=..., require_authorization=...)` makes a fake MCP server; it starts at its first request."""
    made: list[FakeMcpServer] = []

    def make(**options: Any) -> FakeMcpServer:
        fake = FakeMcpServer(**options)
        made.append(fake)
        return fake

    try:
        yield make
    finally:
        for fake in made:
            await fake.aclose()


@pytest.fixture(autouse=True)
async def _disposed() -> AsyncIterator[None]:
    """The agents a test built with `ask` are disposed when it ends (their servers detach, their connections close)."""
    try:
        yield
    finally:
        while BUILT:
            await BUILT.pop().dispose()
