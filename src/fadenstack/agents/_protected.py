"""Work that runs to its end whatever the calling task meets: a section TypeScript never hands an `AbortSignal` to. Not in
TypeScript or .NET (the same protection `session.py` gives a turn's writes, records and reports, for an agent's own: the stores'
writes, the record of the app, the pruning, the stop's telling of the server).

Private to this package: `agent.py` uses it. `session.py` keeps its own, which also marks the turn's stop.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Final, TypeVar

__all__ = ["protected"]

T = TypeVar("T")

_CANCELLED_LATE: Final = "The task was cancelled while a section that is never cancelled ran."


async def protected(awaitable: Awaitable[T]) -> T:
    """Runs `awaitable` to its end even if the calling task is cancelled meanwhile. The cancel is not lost: it is raised once the
    section ended (a section that failed raises its own error first), so the caller still ends as cancelled, never half way
    through a write."""
    inner = asyncio.ensure_future(awaitable)
    late = False
    while True:
        try:
            result = await asyncio.shield(inner)
        except asyncio.CancelledError:
            if inner.cancelled():
                raise
            late = True
            if not inner.done():
                continue
            result = inner.result()
        if late:
            raise asyncio.CancelledError(_CANCELLED_LATE)
        return result
