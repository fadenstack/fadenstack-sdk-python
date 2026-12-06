"""The bounded server-sent events reader. TypeScript: `test/sse.test.ts`.

TypeScript's last case aborts a `signal`; Python has none and cancels the task, so that case is ported as the task being
cancelled (`test_stops_when_the_task_is_cancelled`, and the body is closed).

Added for the port (TypeScript tests them through `streamTimeout.test.ts` and `endpointClient.test.ts`, which need the client
and `OpenAiFake`): the idle timeout and the three limits, on `read_sse` alone.

Not yet ported: `streamTimeout.test.ts` (the client's `stream_idle_timeout`: needs `FadenstackClient` and its chat client), and
the limit cases of `endpointClient.test.ts` (need `DirectChatClient` and `OpenAiFake`).
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest

from fadenstack.client.chat.sse import SSE_GATEWAY_LIMITS, SseEvent, SseLimits, read_sse
from fadenstack.client.errors import FadenstackError, FadenstackStreamError


async def body(*pieces: str | bytes) -> AsyncIterator[bytes]:
    """A body that arrives in the given pieces, as a network delivers it."""
    for p in pieces:
        yield p.encode("utf-8") if isinstance(p, str) else p


async def all_events(
    stream: AsyncIterator[bytes], idle: timedelta | None = None, limits: SseLimits = SSE_GATEWAY_LIMITS
) -> list[SseEvent]:
    return [e async for e in read_sse(stream, idle, limits)]


async def test_reads_named_events_data_lines_and_the_openai_chunks() -> None:
    events = await all_events(body('event: faden\ndata: {"type":"CUSTOM"}\n\ndata: {"a":1}\n\ndata: [DONE]\n\n'))
    assert events == [
        SseEvent("faden", '{"type":"CUSTOM"}'),
        SseEvent(None, '{"a":1}'),
        SseEvent(None, "[DONE]"),
    ]


async def test_joins_multi_line_data_skips_comments_and_takes_any_line_ending() -> None:
    events = await all_events(body(": keep-alive\r\ndata: one\r\ndata: two\r\n\r\ndata: three\r\rdata:four\n\n"))
    assert [e.data for e in events] == ["one\ntwo", "three", "four"]


async def test_puts_lines_and_characters_split_across_reads_back_together() -> None:
    encoded = 'data: {"t":"Grüße"}\n\n'.encode()
    split = encoded.index(0xC3) + 1  # inside the two bytes of the u with the dots
    events = await all_events(body("da", "ta: x\n", "\n", encoded[:split], encoded[split:]))
    assert events == [SseEvent(None, "x"), SseEvent(None, '{"t":"Grüße"}')]


async def test_keeps_an_event_the_server_cut_off_without_its_blank_line() -> None:
    assert await all_events(body("data: last")) == [SseEvent(None, "last")]


async def test_stops_when_the_task_is_cancelled() -> None:
    closed = asyncio.Event()

    async def stream() -> AsyncIterator[bytes]:
        try:
            yield b"data: first\n\n"
            await asyncio.Event().wait()  # then nothing, and never closed
        finally:
            closed.set()

    seen: list[str] = []
    first = asyncio.Event()

    async def read() -> None:
        async for e in read_sse(stream()):
            seen.append(e.data)
            first.set()

    task = asyncio.create_task(read())
    await asyncio.wait_for(first.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert seen == ["first"]
    assert closed.is_set()


async def test_gives_up_a_stream_that_goes_silent_and_closes_it() -> None:
    closed = asyncio.Event()

    async def stream() -> AsyncIterator[bytes]:
        try:
            yield b"data: first\n\n"
            await asyncio.Event().wait()  # a dead connection
        finally:
            closed.set()

    seen: list[str] = []

    async def read() -> None:
        async for e in read_sse(stream(), idle=timedelta(milliseconds=200)):
            seen.append(e.data)

    with pytest.raises(FadenstackError, match="sent nothing for"):
        await read()
    assert seen == ["first"]
    assert closed.is_set()


async def test_keeps_a_slow_stream_alive_while_keep_alive_comments_arrive() -> None:
    async def stream() -> AsyncIterator[bytes]:
        for _ in range(6):
            await asyncio.sleep(0.05)
            yield b": keep-alive\n\n"
        yield b"data: done\n\n"

    events = await all_events(stream(), idle=timedelta(milliseconds=200))
    assert events == [SseEvent(None, "done")]


@pytest.mark.parametrize(
    ("limits", "text", "what"),
    [
        (SseLimits(max_line_chars=10, max_event_chars=100), "data: " + "x" * 20 + "\n\n", "a line"),
        (SseLimits(max_line_chars=10, max_event_chars=100), "data: " + "x" * 20, "a line"),
        (SseLimits(max_line_chars=100, max_event_chars=10), "data: 12345\ndata: 12345\n\n", "an event"),
        (
            SseLimits(max_line_chars=100, max_event_chars=100, max_total_chars=20),
            "data: a\n\ndata: b\n\ndata: c\n\n",
            "the whole answer",
        ),
    ],
)
async def test_a_stream_past_a_limit_ends_with_a_stream_error(limits: SseLimits, text: str, what: str) -> None:
    with pytest.raises(FadenstackStreamError) as raised:
        await all_events(body(text), limits=limits)
    assert raised.value.code == "stream_too_large"
    assert str(raised.value) == f"The answer broke off: {what} was larger than the SDK accepts."
