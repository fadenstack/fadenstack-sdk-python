"""The client's half of the lost-decline release gate (14 Nov): an answer to a gateway's approval that gets no word back is sent
once more with the same body, which a gateway with `approvals.idempotent` (core 0.7.1 rc17) takes once. Port of the .NET
`ApprovalAnswerRetryTests` (e5c00bb); the fake gateway here really waits for the answer, so a test that loses or refuses an
answer lets the repeat reach it where .NET's canned script needs no answer. TypeScript: `test/approvalAnswerRetry.test.ts`.

Adaptations: the transport is an `httpx2.MockTransport` around the fake's own; a first answer that never gets a word back waits
until the SDK's short wait cancels it (TypeScript: it listens to the `signal` the SDK passed to `fetch`); a lost connection is
`httpx2.ConnectError` (TypeScript: a `TypeError` from `fetch`); stopping the turn is `session.stop()`.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx2
import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approvals import ApprovalDecision
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.client import FadenstackApiError, FadenstackUnreachableError, LogEvent
from fadenstack.client.client import FadenstackClient
from fadenstack.testing import FakeAgent, FakeGateway, FakeReply

from ..client.signed_in import login
from .approval_support import isolated_storage as isolated_storage  # noqa: PLC0414 -- an autouse fixture
from .helpers import until

IDEMPOTENT = ["approvals.idempotent"]

Handled = Callable[[httpx2.Request], Awaitable[httpx2.Response] | None]


@dataclass(slots=True)
class Run:
    gateway: FakeGateway
    agent: FadenstackAgent
    answers: list[str]
    """The body of each approval answer the agent sent, in order."""
    events: list[LogEvent]


def nothing(_request: httpx2.Request) -> None:
    return None


async def build(features: list[str], first: Handled, second: Handled = nothing) -> Run:
    """The agent over a transport that does what `first` says to the first answer and what `second` says to the second (a function
    that returns None lets the fake have it), and passes everything else on."""
    gateway = FakeGateway(
        agents=[FakeAgent(slug="docs")],
        features=features,
        model=lambda _r: FakeReply(
            gateway_tool={
                "name": "mcp.github.comment",
                "approval": {
                    "message": "The tool mode asks.",
                    "rule": True,
                    "tool_class": "write",
                    "timeout": timedelta(seconds=3),
                },
            },
            text="No comment then.",
        ),
    )
    answers: list[str] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST" and re.search(r"/approvals/[^/]+$", request.url.path):
            body = await request.aread()
            answers.append(body.decode("utf-8"))
            which = first if len(answers) == 1 else second if len(answers) == 2 else nothing
            handled = which(request)
            if handled is not None:
                return await handled
        return await gateway.handle(request)

    client, tokens = FadenstackClient.for_agent(
        server_url=gateway.server_url, agent="docs", transport=httpx2.MockTransport(handler)
    )
    await tokens.sign_in(await login(gateway), "Test device")
    events: list[LogEvent] = []

    class Logger:
        def log(self, event: LogEvent) -> None:
            events.append(event)

    async def decline(_request: Any) -> ApprovalDecision:
        return ApprovalDecision(approved=False)

    agent = (
        FadenstackAgent.create_builder()
        .use_client(client)
        .use_session_store(MemorySessionStore())
        .use_logging(Logger())
        .use_approvals(decline)
        .build()
    )
    agent.approval_answer_timeout = timedelta(milliseconds=300)
    return Run(gateway=gateway, agent=agent, answers=answers, events=events)


async def _hang(_request: httpx2.Request) -> httpx2.Response:
    """A first answer that never gets a word back (the lost decline): ended only by the SDK's short wait."""
    await asyncio.Event().wait()
    raise AssertionError("unreachable")


def hang(_request: httpx2.Request) -> Awaitable[httpx2.Response]:
    return _hang(_request)


async def _status(code: int, body: object) -> httpx2.Response:
    return httpx2.Response(code, json=body)


def status(code: int, body: object | None = None) -> Awaitable[httpx2.Response]:
    return _status(code, {} if body is None else body)


async def _lost(message: str) -> httpx2.Response:
    raise httpx2.ConnectError(message)


async def send(run: Run) -> Any:
    return await (await run.agent.start_session()).send("Comment.")


async def failed(work: Callable[[], Awaitable[object]]) -> BaseException | None:
    try:
        await work()
    except Exception as error:
        return error
    return None


async def test_a_lost_answer_is_sent_once_more_with_the_same_body() -> None:
    run = await build(IDEMPOTENT, hang)

    result = await send(run)

    assert result.text == "No comment then."
    assert len(run.answers) == 2  # the hung first try never reached the fake; the retry did
    assert run.answers[1] == run.answers[0]
    assert json.loads(run.answers[0])["approved"] is False
    assert len(run.gateway.approvals) == 1
    retried = [e for e in run.events if e.event_id == 2053]
    assert len(retried) == 1
    assert retried[0].category == "Fadenstack.Agents"
    assert retried[0].event_name == "ApprovalAnswerRetried"
    assert retried[0].level == "warning"
    assert re.fullmatch(r"An approval answer got no word back \(\w+\); it is sent once more", retried[0].message)
    assert "approved" not in repr(retried)  # the kind of failure, never the answer


@pytest.mark.parametrize("code", [0, 502, 503, 504])
async def test_no_word_back_is_retried_and_the_body_is_the_same(code: int) -> None:
    run = await build(IDEMPOTENT, lambda _r: _lost("connection reset") if code == 0 else status(code))

    result = await send(run)

    assert result.text == "No comment then."
    assert len(run.answers) == 2
    assert run.answers[1] == run.answers[0]
    assert len(run.gateway.approvals) == 1


def pass_then_404(run_of: list[Run]) -> Handled:
    async def through(request: httpx2.Request) -> httpx2.Response:
        await run_of[0].gateway.handle(request)
        return await _status(404, {"error": {"message": "No such approval", "code": "approval_not_found"}})

    return through


async def test_an_older_gateway_answers_the_repeat_of_a_taken_answer_404_which_counts_as_taken() -> None:
    # No approvals.idempotent. The fake takes the repeat (so the stream goes on) and the answer says 404, as the old one does.
    holder: list[Run] = []
    run = await build([], hang, pass_then_404(holder))
    holder.append(run)

    result = await send(run)

    assert result.text == "No comment then."


async def test_with_idempotent_answers_a_404_on_the_repeat_is_an_error() -> None:
    holder: list[Run] = []
    run = await build(IDEMPOTENT, hang, pass_then_404(holder))
    holder.append(run)

    error = await failed(lambda: send(run))

    assert isinstance(error, FadenstackApiError)
    assert error.status == 404


async def test_a_409_is_never_sent_again() -> None:
    run = await build(
        IDEMPOTENT, lambda _r: status(409, {"error": {"message": "Already answered", "code": "approval_already_answered"}})
    )

    error = await failed(lambda: send(run))

    assert isinstance(error, FadenstackApiError)
    assert error.code == "approval_already_answered"
    assert len(run.answers) == 1


async def test_any_other_refusal_is_not_sent_again_either() -> None:
    run = await build(IDEMPOTENT, lambda _r: status(422, {"error": {"message": "No", "code": "invalid"}}))
    assert isinstance(await failed(lambda: send(run)), FadenstackApiError)
    assert len(run.answers) == 1


async def test_an_answer_that_is_taken_is_sent_once() -> None:
    run = await build([], nothing)

    await send(run)

    assert len(run.answers) == 1
    assert [e for e in run.events if e.event_id == 2053] == []


async def test_two_tries_without_a_word_end_the_turn_with_the_error() -> None:
    run = await build(IDEMPOTENT, lambda _r: _lost("down"), lambda _r: _lost("still down"))

    error = await failed(lambda: send(run))

    assert isinstance(error, FadenstackUnreachableError)
    assert len(run.answers) == 2


async def test_two_hung_tries_end_the_turn_too_after_two_short_waits() -> None:
    run = await build(IDEMPOTENT, hang, hang)

    error = await failed(lambda: send(run))

    assert error is not None
    assert len(run.answers) == 2


async def test_a_stopped_turn_is_not_retried() -> None:
    run = await build(IDEMPOTENT, hang)
    session = await run.agent.start_session()
    waiting = asyncio.ensure_future(session.send("Comment."))
    await until(lambda: len(run.answers) > 0)
    assert len(run.answers) == 1

    assert session.stop() is True
    await asyncio.wait([waiting])

    assert len(run.answers) == 1
