"""What a stop does to a turn. TypeScript hands one `AbortSignal` to the turn: it stays aborted once it is, and the calls
that were never given it (the transcript, the audit log, the reporting) run to their end. Python cancels a task, which
is neither: a tool, a hook or a stream can swallow the `CancelledError`, and a cancel can land inside a write. The
session keeps a sticky aborted state per turn and runs those calls protected (`session.py`, module docstring); these
cases are what that promises.

Added for the port (TypeScript's `stopEverything.test.ts` and `session.test.ts` go through the whole agent, not ported
yet): the cases build the session on `StubAgent` (`session_support.py`).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import cast

import pytest

from fadenstack.agents.events import AgentEvent
from fadenstack.agents.session import ChatSession, _protected, _Stop  # pyright: ignore[reportPrivateUsage]
from fadenstack.agents.tools import ToolCallContext
from fadenstack.agents.transcript import EntryTypes
from fadenstack.client import ToolCall, ToolMode
from fadenstack.client.chat.types import ChatUpdate, EventUpdate, FadenstackEvent, FinishUpdate, TextUpdate, ToolCallsUpdate

from .session_support import (
    FakeChat,
    StubAgent,
    WaitingApprovals,
    answer,
    calls,
    held_by_gateway,
    read_tool,
)

WAIT = 5.0


@dataclass
class Drained:
    events: list[AgentEvent] = field(default_factory=list[AgentEvent])
    error: BaseException | None = None


async def drain(session: ChatSession) -> Drained:
    """Reads a turn to its end (or its error), as an app does."""
    seen = Drained()
    try:
        async with contextlib.aclosing(session.stream("hello")) as events:
            async for event in events:
                seen.events.append(event)
    except (Exception, asyncio.CancelledError) as error:
        seen.error = error
    return seen


def wait(awaitable: asyncio.Future[Drained] | asyncio.Task[Drained]) -> asyncio.Future[Drained]:
    return asyncio.ensure_future(asyncio.wait_for(awaitable, WAIT))


def assert_transcript_whole(agent: StubAgent, session: ChatSession) -> None:
    """What is on disk is what is in memory, and every entry points at the one before it."""
    assert [e.id for e in agent.store.disk] == [e.id for e in session.transcript]
    parents = [e.parent_id for e in session.transcript]
    assert parents == [None, *[e.id for e in session.transcript][:-1]]


def last_status(agent: StubAgent) -> str | None:
    ends = [e for e in agent.store.disk if e.type == EntryTypes.TURN_END]
    return ends[-1].status if ends else None


@pytest.mark.parametrize("held", [EntryTypes.USER_MESSAGE, EntryTypes.TURN_START])
async def test_a_stop_absorbed_while_the_start_is_written_still_ends_the_turn_cancelled(held: str) -> None:
    chat = FakeChat(answer("never asked"))
    agent = StubAgent(chat)
    agent.store.hold = {held}
    session = agent.session()
    reader = asyncio.ensure_future(drain(session))

    await asyncio.wait_for(agent.store.reached.wait(), WAIT)
    assert session.stop() is True
    agent.store.release.set()
    seen = await asyncio.wait_for(reader, WAIT)

    assert isinstance(seen.error, asyncio.CancelledError)
    assert agent.store.types == [EntryTypes.USER_MESSAGE, EntryTypes.TURN_START, EntryTypes.TURN_END]
    assert last_status(agent) == "cancelled"
    assert chat.requests == 0
    assert_transcript_whole(agent, session)
    assert not session.is_running
    assert agent.reporter.flushes == 1


async def test_a_stop_before_the_turns_first_await_ends_it_with_no_entries() -> None:
    chat = FakeChat(answer("never asked"))
    agent = StubAgent(chat)
    session = agent.session()
    reader = asyncio.ensure_future(drain(session))
    await asyncio.sleep(0)  # the reader started the stream; the turn's task is made but has not run

    assert session.stop() is True
    seen = await asyncio.wait_for(reader, WAIT)

    assert isinstance(seen.error, asyncio.CancelledError)
    assert agent.store.disk == []
    assert chat.requests == 0
    assert not session.is_running
    assert agent.reporter.flushes == 1
    assert session.stop() is False


async def test_a_stop_before_a_command_ran_ends_its_stream_too() -> None:
    agent = StubAgent(FakeChat(answer("x")))
    session = agent.session()

    async def read() -> BaseException | None:
        try:
            async with contextlib.aclosing(session.stream_tool("do_it", {})) as events:
                async for _ in events:
                    pass
        except (Exception, asyncio.CancelledError) as error:
            return error
        return None

    reader = asyncio.ensure_future(read())
    await asyncio.sleep(0)

    assert session.stop() is True
    error = await asyncio.wait_for(reader, WAIT)

    assert isinstance(error, asyncio.CancelledError)
    assert agent.store.disk == []
    assert not session.is_running
    assert agent.reporter.flushes == 1


async def test_a_tool_that_swallows_the_cancel_does_not_carry_the_turn_on() -> None:
    started = asyncio.Event()
    ran: list[str] = []

    async def slow(args: dict[str, object], context: ToolCallContext) -> str:
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            return "swallowed"  # the cancel is gone; the task is not cancelled any more
        return "slept"

    async def other(args: dict[str, object], context: ToolCallContext) -> str:
        ran.append("other")
        return "ran"

    chat = FakeChat(calls("slow", "other"), answer("a second round"))
    agent = StubAgent(chat, [read_tool("slow", slow), read_tool("other", other)])
    session = agent.session()
    reader = asyncio.ensure_future(drain(session))

    await asyncio.wait_for(started.wait(), WAIT)
    assert session.stop() is True
    seen = await asyncio.wait_for(reader, WAIT)

    assert isinstance(seen.error, asyncio.CancelledError)
    assert ran == []  # the second call of the round never ran
    # As in TypeScript, the second call starts (its tool.start is written) and ends at its first step that takes the signal: the
    # call is audited as stopped, and no tool.complete follows.
    started_calls = [e.data["name"] for e in agent.store.disk if e.type == EntryTypes.TOOL_START]
    completed = [e.data["call_id"] for e in agent.store.disk if e.type == EntryTypes.TOOL_COMPLETE]
    assert started_calls == ["slow", "other"]
    assert len(completed) == 1
    assert [(r.tool, r.outcome) for r in agent.audit.records] == [("slow", "ran"), ("other", "cancelled")]
    assert chat.requests == 1  # and no second round was asked
    assert last_status(agent) == "cancelled"
    assert_transcript_whole(agent, session)
    assert not session.is_running


async def test_a_model_stream_that_swallows_the_cancel_runs_no_tool() -> None:
    writing = asyncio.Event()
    ran: list[str] = []

    async def other(args: dict[str, object], context: ToolCallContext) -> str:
        ran.append("other")
        return "ran"

    async def stubborn(chat: FakeChat) -> AsyncGenerator[ChatUpdate, None]:
        yield TextUpdate(text="partial")
        writing.set()
        with contextlib.suppress(asyncio.CancelledError):  # carries on as if nothing happened
            await asyncio.sleep(30)
        yield ToolCallsUpdate(calls=[ToolCall(id="c", name="other", arguments_json="{}", arguments={})])
        yield FinishUpdate(reason="tool_calls")

    chat = FakeChat(stubborn, answer("a second round"))
    agent = StubAgent(chat, [read_tool("other", other)])
    session = agent.session()
    reader = asyncio.ensure_future(drain(session))

    await asyncio.wait_for(writing.wait(), WAIT)
    assert session.stop() is True
    seen = await asyncio.wait_for(reader, WAIT)

    assert isinstance(seen.error, asyncio.CancelledError)
    assert ran == []
    assert chat.requests == 1
    assert last_status(agent) == "cancelled"
    assert chat.closed == 1


async def test_the_reader_leaving_the_stream_aborts_the_turn_for_good() -> None:
    reached = asyncio.Event()

    async def waiting(chat: FakeChat) -> AsyncGenerator[ChatUpdate, None]:
        yield TextUpdate(text="partial")
        reached.set()
        await asyncio.Event().wait()

    chat = FakeChat(waiting)
    agent = StubAgent(chat)
    session = agent.session()
    events = session.stream("hello")
    async for event in events:
        if reached.is_set() or getattr(event, "text", None) == "partial":
            break
    await events.aclose()

    assert last_status(agent) == "cancelled"
    assert not session.is_running
    assert agent.reporter.flushes == 1
    assert chat.closed == 1


async def test_a_reader_cancelled_while_it_waits_for_the_turn_reports_once_and_stops_running() -> None:
    reached = asyncio.Event()

    async def waiting(chat: FakeChat) -> AsyncGenerator[ChatUpdate, None]:
        yield TextUpdate(text="partial")
        reached.set()
        await asyncio.Event().wait()

    agent = StubAgent(FakeChat(waiting))
    session = agent.session()

    async def read() -> None:
        async with contextlib.aclosing(session.stream("hello")) as events:
            async for _ in events:
                pass

    reader = asyncio.ensure_future(read())
    await asyncio.wait_for(reached.wait(), WAIT)
    reader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(reader, WAIT)

    assert not session.is_running
    assert agent.reporter.flushes == 1
    assert last_status(agent) == "cancelled"
    assert_transcript_whole(agent, session)


async def test_a_reader_cancelled_twice_leaves_the_turn_to_end_and_report_once() -> None:
    reached = asyncio.Event()

    async def waiting(chat: FakeChat) -> AsyncGenerator[ChatUpdate, None]:
        yield TextUpdate(text="partial")
        reached.set()
        await asyncio.Event().wait()

    agent = StubAgent(FakeChat(waiting))
    agent.store.hold = {EntryTypes.TURN_END}  # the turn is busy writing its end while the reader is cancelled again
    session = agent.session()

    async def read() -> None:
        async with contextlib.aclosing(session.stream("hello")) as events:
            async for _ in events:
                pass

    reader = asyncio.ensure_future(read())
    await asyncio.wait_for(reached.wait(), WAIT)
    reader.cancel()
    await asyncio.wait_for(agent.store.reached.wait(), WAIT)
    reader.cancel()  # the reader waits for the turn's task, so this cancel reaches the turn, which is writing: it is absorbed
    await asyncio.sleep(0)
    assert agent.store.disk[-1].type != EntryTypes.TURN_END
    agent.store.release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(reader, WAIT)

    assert not session.is_running
    assert agent.reporter.flushes == 1
    assert last_status(agent) == "cancelled"
    assert_transcript_whole(agent, session)


async def test_the_model_stream_is_closed_when_a_stop_ends_the_turn_in_the_middle_of_it() -> None:
    chat = FakeChat(held_by_gateway("approval-9"))
    agent = StubAgent(chat)
    approvals = WaitingApprovals()
    agent.settings.approvals = approvals
    session = agent.session()
    reader = asyncio.ensure_future(drain(session))

    await asyncio.wait_for(approvals.asked.wait(), WAIT)  # the turn waits for the person inside the stream's loop
    assert session.stop() is True
    seen = await asyncio.wait_for(reader, WAIT)

    assert isinstance(seen.error, asyncio.CancelledError)
    assert chat.closed == 1  # `aclose` ran: the generator was suspended, not finished
    assert agent.backend.answers == [("approval-9", False)]  # the gateway was told no, once
    decided = [e for e in agent.store.disk if e.type == EntryTypes.APPROVAL_DECISION]
    assert len(decided) == 1
    assert decided[0].data["approved"] is False
    assert last_status(agent) == "cancelled"
    assert_transcript_whole(agent, session)


async def test_the_audit_of_a_stopped_call_is_written() -> None:
    started = asyncio.Event()

    async def slow(args: dict[str, object], context: ToolCallContext) -> str:
        started.set()
        await asyncio.sleep(30)
        return "slept"

    agent = StubAgent(FakeChat(calls("slow")), [read_tool("slow", slow)])
    session = agent.session()
    reader = asyncio.ensure_future(drain(session))

    await asyncio.wait_for(started.wait(), WAIT)
    session.stop()
    await asyncio.wait_for(reader, WAIT)

    assert [r.outcome for r in agent.audit.records] == ["cancelled"]
    assert last_status(agent) == "cancelled"


async def test_a_protected_section_runs_to_its_end_and_the_cancel_is_absorbed() -> None:
    stop = _Stop()
    release = asyncio.Event()
    done: list[str] = []

    async def section() -> str:
        await release.wait()
        done.append("written")
        return "result"

    async def body() -> tuple[str, int]:
        async with asyncio.timeout(WAIT):  # keeps counting cancels, as a TaskGroup would
            value = await _protected(stop, section())
        task = asyncio.current_task()
        assert task is not None
        return value, task.cancelling()

    task = asyncio.ensure_future(body())
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()  # it waits for the section
    release.set()
    value, cancelling = await asyncio.wait_for(task, WAIT)

    assert value == "result"
    assert done == ["written"]
    assert stop.aborted is True
    assert cancelling == 0  # uncancelled, so `asyncio.timeout` and `TaskGroup` keep counting right


async def test_a_protected_section_outside_a_turn_raises_the_cancel_after_it_ended() -> None:
    release = asyncio.Event()
    done: list[str] = []

    async def section() -> None:
        await release.wait()
        done.append("written")

    task = asyncio.ensure_future(_protected(None, section()))
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, WAIT)

    assert done == ["written"]


async def test_a_stop_cancels_a_running_turn_once_and_says_so() -> None:
    reached = asyncio.Event()

    async def waiting(chat: FakeChat) -> AsyncGenerator[ChatUpdate, None]:
        reached.set()
        await asyncio.Event().wait()
        yield TextUpdate(text="never")

    agent = StubAgent(FakeChat(waiting))
    session = agent.session(ToolMode.ASK)
    assert session.stop() is False  # nothing runs
    reader = asyncio.ensure_future(drain(session))
    await asyncio.wait_for(reached.wait(), WAIT)

    assert session.stop() is True
    assert session.stop() is False  # already stopped
    assert session.stop_requested is True
    await asyncio.wait_for(reader, WAIT)


async def test_an_empty_tool_name_in_a_gateway_denial_stays_empty() -> None:
    async def denied(chat: FakeChat) -> AsyncGenerator[ChatUpdate, None]:
        value = {"toolCallName": ""}
        yield EventUpdate(event=FadenstackEvent(type="CUSTOM", raw={}, name="faden.tool_denied", value=value))
        yield TextUpdate(text="ok")
        yield FinishUpdate(reason="stop")

    agent = StubAgent(FakeChat(denied))
    session = agent.session()
    await asyncio.wait_for(session.send("hello"), WAIT)

    notices = [e for e in agent.store.disk if e.type == EntryTypes.GOVERNANCE_NOTICE]
    assert [n.data["message"] for n in notices] == ["'' is not allowed here."]


async def test_an_empty_arguments_text_of_a_gateway_round_stays_empty() -> None:
    async def kept(chat: FakeChat) -> AsyncGenerator[ChatUpdate, None]:
        value = {
            "messages": [
                {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "x", "arguments": ""}}]}
            ]
        }
        yield EventUpdate(event=FadenstackEvent(type="CUSTOM", raw={}, name="faden.gateway_round", value=value))
        yield TextUpdate(text="ok")
        yield FinishUpdate(reason="stop")

    agent = StubAgent(FakeChat(kept))
    session = agent.session()
    await asyncio.wait_for(session.send("hello"), WAIT)

    gateway = [e for e in agent.store.disk if e.type == EntryTypes.ASSISTANT_MESSAGE and e.data.get("origin") == "gateway"]
    assert [cast("list[dict[str, object]]", g.data["tool_calls"])[0]["arguments"] for g in gateway] == [""]
