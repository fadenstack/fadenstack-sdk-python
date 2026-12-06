"""Added for the port: the unbounded queue read as an async iterator, directly. TypeScript has no test of `eventQueue.ts` of its
own (the session tests read it); the cases are its contract: items in order, a waiting reader woken by `push` or `end`, an
error after the items already queued, nothing after `end`."""

import asyncio

import pytest

from fadenstack.agents.event_queue import EventQueue


async def read_all(queue: EventQueue[int]) -> list[int]:
    return [item async for item in queue]


async def test_items_come_out_in_the_order_they_went_in() -> None:
    queue = EventQueue[int]()
    for n in (1, 2, 3):
        queue.push(n)
    queue.end()
    assert await read_all(queue) == [1, 2, 3]


async def test_a_waiting_reader_is_woken_by_a_push_and_by_the_end() -> None:
    queue = EventQueue[int]()
    reader = asyncio.create_task(read_all(queue))
    await asyncio.sleep(0)
    queue.push(1)
    await asyncio.sleep(0)
    queue.push(2)
    await asyncio.sleep(0)
    assert not reader.done()
    queue.end()
    assert await reader == [1, 2]


async def test_an_empty_queue_that_ended_ends_the_reader_at_once_and_stays_ended() -> None:
    queue = EventQueue[int]()
    queue.end()
    assert await read_all(queue) == []
    assert await read_all(queue) == []
    with pytest.raises(StopAsyncIteration):
        await queue.take()


async def test_an_error_comes_after_the_items_already_queued_and_each_read_after_it_gets_it_again() -> None:
    queue = EventQueue[int]()
    queue.push(1)
    queue.push(2)
    boom = RuntimeError("boom")
    queue.end(boom)
    taken: list[int] = []

    async def read() -> None:
        async for item in queue:
            taken.append(item)

    with pytest.raises(RuntimeError, match="boom"):
        await read()
    assert taken == [1, 2]
    with pytest.raises(RuntimeError, match="boom"):
        await queue.take()


async def test_an_error_given_to_a_waiting_reader_reaches_it() -> None:
    queue = EventQueue[int]()
    reader = asyncio.create_task(read_all(queue))
    await asyncio.sleep(0)
    queue.end(ValueError("late"))
    with pytest.raises(ValueError, match="late"):
        await reader


async def test_nothing_is_taken_after_the_end_and_a_second_end_changes_nothing() -> None:
    queue = EventQueue[int]()
    queue.push(1)
    queue.end()
    queue.push(2)
    queue.end(RuntimeError("ignored"))
    assert await read_all(queue) == [1]


async def test_a_reader_that_was_cancelled_while_waiting_does_not_lose_the_next_item() -> None:
    queue = EventQueue[int]()
    first = asyncio.create_task(queue.take())
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    queue.push(7)
    assert await queue.take() == 7


async def test_each_iteration_reads_the_same_queue() -> None:
    queue = EventQueue[int]()
    queue.push(1)
    queue.push(2)
    queue.end()
    first = aiter(queue)
    assert await anext(first) == 1
    assert [item async for item in queue] == [2]
