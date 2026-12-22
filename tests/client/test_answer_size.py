"""Server answers read whole have a size limit, as endpoint answers do: 32 MiB, in bytes as they arrive. TypeScript:
`test/answerSize.test.ts`. .NET: `AnswerSizeTests`.

Small limits go through `read_capped`'s `max_bytes`; the 32 MiB cases go through the transport and the sign-in with chunks that
are made as they are read, so nothing large is held by the test."""

from collections.abc import AsyncIterator

import httpx2
import pytest

from fadenstack.client import SERVER_MAX_BODY_BYTES, FadenstackError
from fadenstack.client.auth.server_check import check_server
from fadenstack.client.auth.tokens import login_with_password
from fadenstack.client.http.transport import FadenstackTransport, read_capped

TOO_LARGE = "The server's answer was larger than the SDK accepts."
MIB = 1024 * 1024


class Pieces:
    """`count` pieces of `size` bytes, made as they are read; `pulled` says how many were read."""

    def __init__(self, count: int, size: int, tail: bytes = b"", fill: bytes = b"a") -> None:
        self.count, self.size, self.tail, self.fill, self.pulled = count, size, tail, fill, 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for _ in range(self.count):
            self.pulled += 1
            yield self.fill * self.size
        if self.tail:
            yield self.tail


def streamed(pieces: Pieces, declared: int | None = None) -> httpx2.Response:
    headers = {"content-type": "text/plain"}
    if declared is not None:
        headers["content-length"] = str(declared)
    return httpx2.Response(200, headers=headers, content=pieces)


def served(answer: httpx2.Response) -> httpx2.MockTransport:
    return httpx2.MockTransport(lambda _request: answer)


async def reading(response: httpx2.Response, limit: int) -> bytes:
    async with httpx2.AsyncClient(transport=served(response)) as client:
        sent = await client.send(client.build_request("GET", "https://faden.test/x"), stream=True)
        try:
            return await read_capped(sent, limit)
        finally:
            await sent.aclose()


def test_the_limit_is_32_mib() -> None:
    assert SERVER_MAX_BODY_BYTES == 32 * MIB


async def test_a_declared_length_over_the_limit_fails_before_a_byte_is_read() -> None:
    pieces = Pieces(100, 10)
    with pytest.raises(FadenstackError, match=TOO_LARGE):
        await reading(streamed(pieces, declared=1000), 999)
    assert pieces.pulled == 0


async def test_an_undeclared_body_over_the_limit_stops_the_reading() -> None:
    pieces = Pieces(1000, 10)
    with pytest.raises(FadenstackError, match=TOO_LARGE):
        await reading(streamed(pieces), 95)
    assert pieces.pulled < 15


async def test_a_body_just_under_the_limit_is_read_and_one_exactly_at_it() -> None:
    assert len(await reading(streamed(Pieces(9, 10)), 100)) == 90
    assert len(await reading(streamed(Pieces(10, 10), declared=100), 100)) == 100


async def test_the_transport_fails_a_whole_answer_over_32_mib_declared_or_not() -> None:
    for declared in (None, 33 * MIB):
        transport = FadenstackTransport(
            server_url="https://faden.test", transport=served(streamed(Pieces(33 * 1024, 1024), declared))
        )
        with pytest.raises(FadenstackError, match=TOO_LARGE):
            await transport.get(transport.gateway("v1/models"))
        await transport.aclose()


async def test_the_transport_reads_an_answer_just_under_32_mib() -> None:
    answer = streamed(Pieces(31 * 1024, 1024, tail=b'"ok"', fill=b" "))
    transport = FadenstackTransport(server_url="https://faden.test", transport=served(answer))
    assert await transport.get(transport.gateway("v1/models")) == "ok"
    await transport.aclose()


async def test_a_sign_in_answer_over_32_mib_fails_with_the_same_error() -> None:
    with pytest.raises(FadenstackError, match=TOO_LARGE):
        await login_with_password(
            api_url="https://faden.test", email="a@example.com", password="x", transport=served(streamed(Pieces(33 * 1024, 1024)))
        )


async def test_the_server_check_fails_an_answer_over_32_mib() -> None:
    with pytest.raises(FadenstackError, match=TOO_LARGE):
        await check_server(server="https://faden.test", transport=served(streamed(Pieces(33 * 1024, 1024))))
