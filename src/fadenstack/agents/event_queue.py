"""An unbounded queue read as an async iterator: one writer pushes, one reader takes, in order. TypeScript: `@fadenstack/agents`
`eventQueue.ts`."""

from __future__ import annotations

import asyncio
from collections import deque
from typing import Generic, TypeVar

__all__ = ["EventQueue"]

T = TypeVar("T")


class _Reader(Generic[T]):
    def __init__(self, queue: EventQueue[T]) -> None:
        self._queue = queue

    def __aiter__(self) -> _Reader[T]:
        return self

    async def __anext__(self) -> T:
        return await self._queue.take()


class EventQueue(Generic[T]):
    """An unbounded queue read as an async iterator (`async for item in queue`): one writer pushes, one reader takes, in
    order."""

    def __init__(self) -> None:
        self._items: deque[T] = deque()
        self._waiting: asyncio.Future[None] | None = None
        self._ended = False
        self._error: BaseException | None = None

    def push(self, item: T) -> None:
        """Adds an item for the reader. After `end` it is dropped."""
        if self._ended:
            return
        self._items.append(item)
        self._wake()

    def end(self, error: BaseException | None = None) -> None:
        """No more items; with an error, the reader gets it after the items already queued."""
        if self._ended:
            return
        self._ended = True
        if error is not None:
            self._error = error
        self._wake()

    def __aiter__(self) -> _Reader[T]:
        return _Reader(self)

    async def take(self) -> T:
        """The next item; waits for one. Raises `StopAsyncIteration` once the queue ended and is empty, or the error `end` was
        given. TypeScript: the iterator's `next`."""
        while True:
            if self._items:
                return self._items.popleft()
            if self._ended:
                if self._error is not None:
                    raise self._error
                raise StopAsyncIteration
            self._waiting = asyncio.get_running_loop().create_future()
            await self._waiting

    def _wake(self) -> None:
        waiting, self._waiting = self._waiting, None
        if waiting is not None and not waiting.done():
            waiting.set_result(None)
