"""A streamed answer that goes silent is given up after the idle timeout; a keep-alive comment counts as life. The wait for the
headers already has the request timeout (`FadenstackTransport`). TypeScript: `test/streamTimeout.test.ts`.

Adaptations: the idle timeout is a `timedelta`; the body is an `httpx2.AsyncByteStream` whose `aclose` the test watches, where
TypeScript watches the `ReadableStream`'s `cancel`; the test's own limit is `asyncio.timeout`, where TypeScript passes an
`AbortSignal.timeout` as the request's signal.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import timedelta

import httpx2
import pytest

from fadenstack.client.auth.tokens import StaticTokenProvider
from fadenstack.client.chat.types import ChatUpdate, TextUpdate, UserMessage
from fadenstack.client.client import FadenstackClient
from fadenstack.client.errors import FadenstackError


def chunk(content: str, finish: str | None = None) -> str:
    wire = {"id": "c1", "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": finish}]}
    return f"data: {json.dumps(wire, separators=(',', ':'))}\n\n"


class Body(httpx2.AsyncByteStream):
    """What the server sends, as the test plays it; `closed` says whether the connection was closed."""

    def __init__(self, pieces: list[str], then: str = "silence") -> None:
        self.pieces = pieces
        self.then = then
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for piece in self.pieces:
            if piece == "<pause>":
                await asyncio.sleep(0.1)
            else:
                yield piece.encode("utf-8")
        if self.then == "silence":
            await asyncio.Event().wait()  # never closed: a dead connection

    async def aclose(self) -> None:
        self.closed = True


def client(body: Body, stream_idle_timeout: timedelta) -> FadenstackClient:
    return FadenstackClient(
        server_url="https://faden.test",
        agent="docs-assistant",
        credentials=StaticTokenProvider("agent-token"),
        transport=httpx2.MockTransport(
            lambda _request: httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=body)
        ),
        stream_idle_timeout=stream_idle_timeout,
    )


async def text(updates: AsyncIterator[ChatUpdate]) -> str:
    return "".join([u.text async for u in updates if isinstance(u, TextUpdate)])


def hi() -> list[UserMessage]:
    return [UserMessage(role="user", content="hi")]


async def test_gives_up_a_stream_that_goes_silent_and_closes_it() -> None:
    body = Body([chunk("Hel")])  # then nothing, and never closed: a dead connection
    async with asyncio.timeout(10) as guard:  # the test's own limit, not the SDK's
        with pytest.raises(FadenstackError, match="sent nothing for"):
            await text(client(body, timedelta(milliseconds=300)).chat.stream(hi()))
    assert body.closed is True
    assert guard.expired() is False


async def test_keeps_a_slow_stream_alive_while_keep_alive_comments_arrive() -> None:
    # 8 keep-alives 100 ms apart: longer than the idle timeout in all, never silent for that long.
    body = Body(["<pause>", ": keep-alive\n\n"] * 8 + [chunk("Done.") + chunk("", "stop") + "data: [DONE]\n\n"], then="end")
    assert await text(client(body, timedelta(milliseconds=300)).chat.stream(hi())) == "Done."


def test_refuses_a_timeout_that_is_not_positive() -> None:
    with pytest.raises(ValueError, match="positive"):
        client(Body([]), timedelta(0))
