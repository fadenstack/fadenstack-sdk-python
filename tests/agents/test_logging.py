"""Content-free log events with the .NET SDK's ids, names and fields (`LoggingTests`): a logger the host plugs in. TypeScript:
`test/logging.test.ts`.

"every agent event has its id, name and level from the .NET SDK" is the first case of `test_log_unit.py`, which lists more
events than TypeScript has (the data rights' 2004 to 2008 among them). "refuses a logger without a log method" is
`test_refuses_a_logger_without_a_log_method` in `test_builder_unit.py`.

Adaptation: a failed revoke is logged with the error's class name, which is a `ConnectError` of the transport where TypeScript's
`fetch` fails with a `TypeError`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approvals import ApprovalDecision
from fadenstack.agents.attachments import MessageAttachment
from fadenstack.client import LogEvent, LogLevel
from fadenstack.client.auth.tokens import AgentTokenProvider, MemoryTokenStore, TokenSet, login_with_password
from fadenstack.client.client import FadenstackClient
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeModelRequest, FakeReply, last_tool_results

from .agent_level_support import approve
from .helpers import setup

PROMPT, ATTACHMENT, ANSWER, REASONING = "SENTINEL-PROMPT", "SENTINEL-ATTACHMENT", "SENTINEL-ANSWER", "SENTINEL-REASONING"
ARGUMENTS, RESULT, NOTICE = "SENTINEL-ARGUMENTS", "SENTINEL-RESULT", "SENTINEL-NOTICE"


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


class Capture:
    def __init__(self) -> None:
        self.events: list[LogEvent] = []

    def log(self, event: LogEvent) -> None:
        self.events.append(event)

    def of_id(self, event_id: int) -> list[LogEvent]:
        return [e for e in self.events if e.event_id == event_id]

    def messages(self, event_id: int) -> list[str]:
        return [e.message for e in self.of_id(event_id)]

    @property
    def text(self) -> str:
        return json.dumps(
            [
                {
                    "category": e.category,
                    "id": e.event_id,
                    "name": e.event_name,
                    "message": e.message,
                    "fields": dict(e.fields),
                    "scope": None if e.scope is None else [e.scope.conversation_id, e.scope.turn_id],
                }
                for e in self.events
            ],
            default=str,
        )


def model(request: FakeModelRequest) -> FakeReply:
    if last_tool_results(request):
        return FakeReply(text=ANSWER, reasoning=REASONING)
    return FakeReply(
        reasoning=REASONING,
        events=[
            {
                "type": "CUSTOM",
                "name": "faden.governance",
                "value": {"outcome": "observe", "stage": "output", "category": "pii", "message": NOTICE, "decision_id": "d-1"},
            }
        ],
        tool_calls=[
            {"id": "call-1", "name": "read_page", "arguments": {"page": 7}},
            {"id": "call-2", "name": "write_page", "arguments": {"page": 8, "text": ARGUMENTS}},
        ],
    )


def in_n_ms(messages: list[str]) -> list[str]:
    return [re.sub(r"in \d+ ms", "in N ms", m) for m in messages]


async def test_a_full_turn_logs_names_ids_counts_and_outcomes_and_no_content() -> None:
    log = Capture()
    s = await setup({"model": model}, lambda _r: ApprovalDecision.approve(), lambda b: b.use_logging(log))
    try:
        s.pages.pages[7] = RESULT
        session = await s.agent.start_session()
        result = await session.send(PROMPT, attachments=[MessageAttachment(title="Selection", content=ATTACHMENT)])
        await s.agent.flush()

        assert log.messages(2000) == ["Agent docs loaded: version 1, edition community, 1 features, user partition false"]
        assert log.messages(2001) == ["Agent docs tools settled: 3 host, 0 from sources, 0 dropped by the contract"]
        assert log.messages(2010) == [
            f"Turn {result.turn_id} of conversation {session.id} started in tool mode ask with 1 attachments"
        ]
        started_text = f"^Turn {result.turn_id} of conversation {session.id} ended ok "
        ended_rest = "\\(completed\\) after 2 rounds in \\d+ ms, tool mode ask$"
        assert re.match(started_text + ended_rest, log.messages(2011)[0])
        assert in_n_ms(log.messages(2020)) == [
            "Tool read_page (read, host) ended ok in N ms, approval none",
            "Tool write_page (write, host) ended ok in N ms, approval once",
        ]
        assert re.match(r"^Approval for write_page \(write\): once, asked true, waited \d+ ms$", log.messages(2021)[0])
        assert log.messages(2030) == ["Governance notice observe at stage output, category pii, code (null), decision d-1"]
        assert len(log.messages(2012)) == 2
        # the client logs its requests, under its own category and ids
        assert len([m for m in log.messages(1000) if m.startswith("POST /v1/agents/docs/chat/completions answered 200")]) == 2
        assert all(e.category == "Fadenstack.Client" and e.event_name == "Request" for e in log.of_id(1000))
        ended = log.of_id(2011)[0]
        assert (ended.category, ended.event_name, ended.level) == ("Fadenstack.Agents", "TurnEnded", LogLevel.INFORMATION)
        assert ended.scope is not None
        assert (ended.scope.conversation_id, ended.scope.turn_id) == (session.id, result.turn_id)
        expected = {
            "ConversationId": session.id,
            "TurnId": result.turn_id,
            "ToolMode": "ask",
            "Rounds": 2,
            "Status": "ok",
            "Outcome": "completed",
        }
        assert {k: ended.fields[k] for k in expected} == expected
        # and not a word of what was said, done or read
        for sentinel in [PROMPT, ATTACHMENT, ANSWER, REASONING, ARGUMENTS, RESULT, NOTICE, "Bearer", "access.", "refresh."]:
            assert sentinel not in log.text
        # the content did reach the gateway: the log is the only thing that leaves it out
        assert PROMPT in json.dumps(s.gateway.model_calls[0].messages)
    finally:
        await s.agent.dispose()


async def test_a_declined_tool_is_an_outcome_in_the_log_too_and_a_made_up_tool_is_logged_as_unknown() -> None:
    log = Capture()

    def scripted(request: FakeModelRequest) -> FakeReply:
        if last_tool_results(request):
            return FakeReply(text="No.")
        return FakeReply(
            tool_calls=[
                {"id": "c1", "name": "write_page", "arguments": {"page": 1, "text": "x"}},
                {"id": "c2", "name": "SENTINEL-MADE-UP"},
            ]
        )

    s = await setup({"model": scripted}, lambda _r: ApprovalDecision.deny(f"no {NOTICE}"), lambda b: b.use_logging(log))
    try:
        await (await s.agent.start_session()).send("go")
        assert in_n_ms(log.messages(2020)) == [
            "Tool write_page (write, host) ended denied in N ms, approval none",  # the decline is the approval line's word
            "Tool (unknown) (unknown, host) ended error in N ms, approval none",
        ]
        assert re.match(r"^Approval for write_page \(write\): declined, asked true", log.messages(2021)[0])
        assert "(tool_denied)" in log.messages(2011)[0]
        assert "SENTINEL" not in log.text
    finally:
        await s.agent.dispose()


async def test_logs_the_tools_the_contract_dropped_by_name_and_the_profiles_settled_tools() -> None:
    log = Capture()
    options = {"agents": [FakeAgent(slug="docs", contract=[{"name": "read_page", "risk": "read"}])]}
    s = await setup(options, approve, lambda b: b.use_logging(log))
    try:
        await s.agent.start()
        assert sorted(log.messages(2002)) == [
            "Host tool delete_page is not in the agent's contract and was dropped",
            "Host tool write_page is not in the agent's contract and was dropped",
        ]
        assert log.messages(2001) == ["Agent docs tools settled: 1 host, 0 from sources, 2 dropped by the contract"]
        assert log.of_id(2002)[0].level == LogLevel.WARNING
    finally:
        await s.agent.dispose()


class Broken:
    def log(self, event: LogEvent) -> None:
        raise RuntimeError("broken sink")


def fine(_request: FakeModelRequest) -> FakeReply:
    return FakeReply(text="Fine.")


async def test_a_logger_that_throws_never_fails_a_turn_and_no_logger_logs_nowhere() -> None:
    s = await setup({"model": fine}, approve, lambda b: b.use_logging(Broken()))
    try:
        assert (await (await s.agent.start_session()).send("hi")).text == "Fine."
    finally:
        await s.agent.dispose()
    quiet = await setup({"model": fine})
    try:
        assert (await (await quiet.agent.start_session()).send("hi")).text == "Fine."
    finally:
        await quiet.agent.dispose()


async def test_uses_a_logger_the_client_already_has_and_gives_its_own_to_a_client_without_one() -> None:
    mine, clients = Capture(), Capture()
    gateway = FakeGateway(agents=[FakeAgent(slug="docs")], model=lambda _r: FakeReply(text="Hi."))
    client, tokens = FadenstackClient.for_agent(
        server_url=gateway.server_url, agent="docs", transport=gateway.transport, logger=clients
    )
    await tokens.sign_in(
        await login_with_password(
            api_url=gateway.server_url, email="user@example.com", password="secret", transport=gateway.transport
        )
    )
    agent = FadenstackAgent.create_builder().use_client(client).use_logging(mine).build()
    await (await agent.start_session()).send("hi")
    assert len(clients.of_id(1000)) > 0
    assert len(mine.of_id(1000)) == 0
    assert len(mine.of_id(2011)) == 1
    await agent.dispose()


async def test_signing_in_again_signing_out_and_a_failed_revoke_are_logged_by_name_without_a_token_or_the_person() -> None:
    log = Capture()
    now = datetime(2026, 12, 1, tzinfo=UTC)
    gateway = FakeGateway(agents=[FakeAgent(slug="docs")], now=lambda: now)
    store = MemoryTokenStore()
    provider = AgentTokenProvider(
        api_url=gateway.server_url,
        agent="docs",
        store=store,
        transport=gateway.transport,
        now=lambda: now,
        logger=log,
    )
    await provider.sign_in(
        await login_with_password(
            api_url=gateway.server_url, email="user@example.com", password="secret", transport=gateway.transport
        )
    )
    now += timedelta(milliseconds=700_000)
    await provider.get_access_token()  # renewed
    await provider.sign_out()

    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused to 10.0.0.1", request=request)

    down = AgentTokenProvider(
        api_url=gateway.server_url, agent="docs", store=store, transport=httpx2.MockTransport(refuse), logger=log
    )
    forever = now + timedelta(milliseconds=int(1e9))
    saved: dict[str, Any] = {
        "access_token": "a",
        "access_expires_at": datetime.fromtimestamp(0, UTC),
        "refresh_token": "refresh-SECRET",
        "refresh_expires_at": forever,
        "device_id": "d",
        "agent_id": "i",
        "agent": "docs",
    }
    await store.save(AgentTokenProvider.store_key(gateway.server_url, "docs"), TokenSet(**saved))
    await down.sign_out()
    assert log.messages(1010) == ["The sign-in to agent docs was renewed"]
    assert log.messages(1012) == [
        "Signed out of agent docs on this device (revoked at the server: true)",
        "Signed out of agent docs on this device (revoked at the server: false)",
    ]
    # The kind is the error's class name: TypeScript's `fetch` fails with a `TypeError`, the transport with a `ConnectError`.
    assert log.messages(1013) == [
        "The sign-in to agent docs could not be revoked at the server (ConnectError); it is deleted here"
    ]
    assert not re.search(r"SECRET|access\.|refresh\.|user@example|10\.0\.0\.1", log.text)
