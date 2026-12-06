"""Our own bounded server-sent events reader. TypeScript: `@fadenstack/client` `chat/sse.ts`. .NET: `SseLimits`.

It reads an async iterator of `bytes` chunks, as TypeScript reads a stream; there is no `signal` (Python cancels the task,
and a cancelled read closes the body). Sizes are counted in characters (code points here; TypeScript counts UTF-16 units,
which differ only for characters beyond the basic plane).
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import math
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Final

from fadenstack.client.errors import FadenstackError, FadenstackStreamError

__all__ = [
    "SSE_ENDPOINT_LIMITS",
    "SSE_GATEWAY_LIMITS",
    "SseEvent",
    "SseLimits",
    "read_sse",
    "stream_too_large",
]


@dataclass(frozen=True, slots=True)
class SseEvent:
    """One server-sent event: its name (`event:`, None for the OpenAI chunks) and its data."""

    name: str | None
    data: str


@dataclass(frozen=True, slots=True)
class SseLimits:
    """How much one stream may send (N9): a faulty or hostile server, or a proxy, must not make the client hold unbounded
    text. Past a limit the stream ends with a `FadenstackStreamError` (code `stream_too_large`). Sizes are in characters:
    code points, where TypeScript and .NET count UTF-16 units, so a character outside the Basic Multilingual Plane counts
    once here and twice there. .NET: `SseLimits`."""

    max_line_chars: int
    """The longest line. TypeScript: `maxLineChars`."""
    max_event_chars: int
    """The most one event's data may hold. TypeScript: `maxEventChars`."""
    max_total_chars: int | None = None
    """The most the whole stream may send; None: no limit (the gateway's own stream). TypeScript: `maxTotalChars`."""


SSE_GATEWAY_LIMITS: Final = SseLimits(max_line_chars=4 * 1024 * 1024, max_event_chars=8 * 1024 * 1024)
"""The gateway's limits: lines and events only."""

SSE_ENDPOINT_LIMITS: Final = replace(SSE_GATEWAY_LIMITS, max_total_chars=64 * 1024 * 1024)
"""A person's own endpoint, which may be anything: the whole answer is limited too."""


def stream_too_large(what: str) -> FadenstackStreamError:
    """The error for a stream past a limit: `what` is "a line", "an event", "the whole answer", "a tool call's arguments".
    TypeScript: `streamTooLarge`."""
    return FadenstackStreamError(f"The answer broke off: {what} was larger than the SDK accepts.", "stream_too_large")


_LINE_END: Final = re.compile("[\r\n]")


async def read_sse(  # noqa: PLR0915  # one function, as in TypeScript
    body: AsyncIterator[bytes],
    idle: timedelta | None = None,
    limits: SseLimits = SSE_GATEWAY_LIMITS,
) -> AsyncIterator[SseEvent]:
    """Reads `text/event-stream` event by event (the WHATWG rules: `event:` and `data:` fields, multi-line data, comments,
    any line ending). Reading stops when the caller stops iterating. With `idle`, a stream that sends nothing at all for
    that long is given up: it is closed and a `FadenstackError` says so (any byte counts, a keep-alive too). `limits` bound
    the stream (the gateway's by default): past one it ends with a `FadenstackStreamError` (`stream_too_large`).
    TypeScript: `readSse` (`idleMs`, and a `signal`, which Python replaces by cancelling the task)."""
    decoder = codecs.getincrementaldecoder("utf-8-sig")(errors="replace")
    buffer = ""
    name: str | None = None
    data: list[str] = []
    data_chars = 0
    total = 0
    scan_from = 0
    try:
        while True:
            received: bytes | None
            try:
                received = await _within(body, idle)
            except StopAsyncIteration:
                received = None
            done = received is None
            chunk = decoder.decode(b"", final=True) if received is None else decoder.decode(received, final=False)
            total += len(chunk)
            if limits.max_total_chars is not None and total > limits.max_total_chars:
                raise stream_too_large("the whole answer")
            buffer += chunk
            start = 0
            while True:
                end = _next_line_end(buffer, max(start, scan_from))
                if end < 0:
                    break
                if end - start > limits.max_line_chars:
                    raise stream_too_large("a line")
                line = buffer[start:end]
                start = end + (2 if buffer[end] == "\r" and buffer[end + 1 : end + 2] == "\n" else 1)
                if line == "":
                    if len(data) > 0:
                        yield SseEvent(name, "\n".join(data))
                    name = None
                    data = []
                    data_chars = 0
                    continue
                if line.startswith(":"):
                    continue  # a comment, e.g. a keep-alive
                colon = line.find(":")
                field = line if colon < 0 else line[:colon]
                text = "" if colon < 0 else line[colon + 1 :]
                if text.startswith(" "):
                    text = text[1:]
                if field == "event":
                    name = text
                elif field == "data":
                    if data_chars + len(text) + 1 > limits.max_event_chars:
                        raise stream_too_large("an event")
                    data_chars += len(text) + 1
                    data.append(text)
            if len(buffer) - start > limits.max_line_chars:
                raise stream_too_large("a line")  # a line still without its end
            buffer = buffer[start:]
            # Nothing before here holds a line end, so the next read looks only at what is new (a lone CR at the end waits).
            scan_from = len(buffer) - 1 if buffer.endswith("\r") else len(buffer)
            if done:
                if buffer != "" and buffer.startswith("data"):
                    colon = buffer.find(":")
                    rest = "" if colon < 0 else buffer[colon + 1 :]
                    data.append(rest[1:] if rest.startswith(" ") else rest)
                if len(data) > 0:
                    yield SseEvent(name, "\n".join(data))
                return
    finally:
        # Closes the connection when the caller stopped early; a no-op after the end.
        await _close(body)


async def _within(body: AsyncIterator[bytes], idle: timedelta | None) -> bytes:
    """A read that is given up when nothing arrives for `idle`: a dead connection (a laptop that slept, a dropped network)
    would otherwise keep the answer "thinking" for ever. The body is closed, which closes the connection. TypeScript:
    `within`."""
    if idle is None:
        return await anext(body)
    try:
        return await asyncio.wait_for(anext(body), idle.total_seconds())
    except TimeoutError:
        seconds = math.floor(idle.total_seconds() + 0.5)
        await _close(body)
        raise FadenstackError(f"The server sent nothing for {seconds} s; the answer was given up.") from None


async def _close(body: AsyncIterator[bytes]) -> None:
    closer = getattr(body, "aclose", None)
    if closer is not None:
        with contextlib.suppress(Exception):
            await closer()


def _next_line_end(text: str, start: int) -> int:
    """The index of the next line end (`\\n`, `\\r\\n` or `\\r`), or -1. A lone `\\r` at the very end waits for more."""
    found = _LINE_END.search(text, start)
    if found is None:
        return -1
    i = found.start()
    if text[i] == "\n":
        return i
    return i if i + 1 < len(text) else -1
