"""A clock a test moves, and the transports a test plays a server with. Not in TypeScript, where the tests write them inline."""

from __future__ import annotations

import json
import socket
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class Clock:
    """The time a test sets: `now` is what a provider, a pairing or the fake gateway is given as its clock."""

    def __init__(self, ms: int = 1_000_000) -> None:
        self.at = EPOCH + timedelta(milliseconds=ms)

    def now(self) -> datetime:
        return self.at

    def tick(self, ms: int) -> None:
        self.at += timedelta(milliseconds=ms)


def ms(duration: timedelta) -> int:
    """A duration in whole milliseconds, as TypeScript's tests compare them."""
    return round(duration.total_seconds() * 1000)


def json_response(status: int, body: object, headers: dict[str, str] | None = None) -> httpx2.Response:
    return httpx2.Response(
        status,
        content=json.dumps(body, separators=(",", ":")).encode("utf-8"),
        headers={"content-type": "application/json", **(headers or {})},
    )


def text_response(status: int, text: str, content_type: str = "text/html") -> httpx2.Response:
    return httpx2.Response(status, content=text.encode("utf-8"), headers={"content-type": content_type})


def failing(error: Exception) -> httpx2.MockTransport:
    """A transport whose every request fails with `error`."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        raise error

    return httpx2.MockTransport(handler)


def answering(answer: Callable[[], httpx2.Response]) -> tuple[httpx2.MockTransport, list[httpx2.Request]]:
    """A transport that answers every request with `answer()` and keeps what it was asked."""
    sent: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return answer()

    return httpx2.MockTransport(handler), sent


def body_of(request: httpx2.Request) -> dict[str, Any]:
    return json.loads(request.content)


AsyncAnswer = Callable[[httpx2.Request], Awaitable[httpx2.Response]]


def resolving(table: Mapping[str, Sequence[str]]) -> Callable[[str], Awaitable[Sequence[str]]]:
    """A resolver for a test (.NET: `ModelEndpoint.Resolve`): the addresses of the names in `table`, and a failed lookup for any
    other name. No test reaches real DNS."""

    async def resolve(host: str) -> Sequence[str]:
        if host not in table:
            raise socket.gaierror(socket.EAI_NONAME, f"{host} does not resolve")
        return table[host]

    return resolve


async def never_resolves(host: str) -> Sequence[str]:
    """A resolver that fails the test when asked: a literal address, `localhost` and a key's host are never resolved."""
    raise AssertionError(f"{host} was resolved")
