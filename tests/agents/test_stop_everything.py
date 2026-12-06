"""`Stop everything` (release plan 8.11) and the agent off-switch (8.3): the emergency stop ends every running turn and every
grant
the agent holds, also offline; a refused sign-in ends a turn at once; and an agent the organisation turned off makes no request
but its events and manifest, whatever route finds it out. The .NET SDK's `StopEverythingTests`. TypeScript:
`test/stopEverything.test.ts`.

Adaptations: TypeScript's `AbortError` of a stopped turn is `asyncio.CancelledError`; the card that waits for an answer is
cancelled with the turn. `vi.spyOn(pages.read, "invoke")` is the counting document of `watch_pages`.
`FadenstackAgent.stopAll(agents)`
(static) is `FadenstackAgent.stop_all_agents`.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from fadenstack.agents import TURNED_OFF_TEXT, FadenstackAgent
from fadenstack.agents.approval_store import StoredApproval
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.grants import GrantCall
from fadenstack.agents.session import ChatSession
from fadenstack.agents.stop_all import StopAllResult
from fadenstack.agents.tools import ToolCallContext, define_tool
from fadenstack.agents.transcript import EntryTypes
from fadenstack.client import (
    HOST_TOOL_DISPATCH_FEATURE,
    AgentPrincipal,
    ErrorCodes,
    FadenstackApiError,
    FadenstackSignInRequiredError,
    JsonSchema,
    ToolClass,
    ToolMode,
    is_agent_disabled,
)
from fadenstack.client.resources.agent import HostToolDecision, HostToolDecisionKind
from fadenstack.testing import FakeAgent, FakeReply, last_tool_results
from fadenstack.testing.fake_gateway import FakeModelRequest

from .grant_helpers import (
    Fixture,
    Script,
    Spy,
    decisions,
    fixture,
    isolated_root,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    watch_pages,
)
from .helpers import PAGE_CONTRACT, Setup, setup, until

MIN = timedelta(minutes=1)


class Cards:
    """A card that waits for `delete_page`, and allows the rest for the chat."""

    def __init__(self) -> None:
        self.asked: list[ApprovalRequest] = []
        self.waiting = 0

    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        self.asked.append(request)
        if request.tool_name != "delete_page":
            return ApprovalDecision.approve_for_session()
        self.waiting += 1
        await asyncio.Event().wait()  # until the turn is cancelled
        raise AssertionError("unreachable")


async def run(session: ChatSession, text: str) -> bool:
    """Runs a turn; True when it ended as stopped."""
    try:
        async with contextlib.aclosing(session.stream(text)) as events:
            async for _ in events:
                pass  # the events are not the point
        return False
    except asyncio.CancelledError:
        return True
    except Exception:
        return False


@dataclass(slots=True)
class Busy(Fixture):
    cards: Cards
    a: ChatSession
    b: ChatSession
    turn_a: asyncio.Future[bool]
    turn_b: asyncio.Future[bool]


async def two_busy_chats() -> Busy:
    cards = Cards()
    s = await fixture(configure=lambda b: b.use_approvals(cards))
    s.script.calls({"id": "c1", "name": "write_page", "arguments": {"page": 1, "text": "a"}}).says("One.").calls(
        {"id": "c2", "name": "write_page", "arguments": {"page": 2, "text": "b"}}
    ).says("Two.").calls({"id": "d1", "name": "delete_page", "arguments": {"page": 1}}).calls(
        {"id": "d2", "name": "delete_page", "arguments": {"page": 2}}
    )
    await s.agent.start()
    await s.agent.approval_store.add(
        "docs", StoredApproval(tool="read_page", tool_class=ToolClass.READ, source="host", approved_at=datetime.now(UTC))
    )
    a = await s.agent.start_session(ToolMode.ASK)
    await a.send("one")
    b = await s.agent.start_session(ToolMode.ASK)
    await b.send("two")
    turn_a = asyncio.ensure_future(run(a, "three"))
    await until(lambda: cards.waiting == 1)
    turn_b = asyncio.ensure_future(run(b, "four"))
    await until(lambda: cards.waiting == 2)
    return Busy(
        gateway=s.gateway,
        client=s.client,
        pages=s.pages,
        store=s.store,
        asked=s.asked,
        agent=s.agent,
        script=s.script,
        card=s.card,
        grants=s.grants,
        cards=cards,
        a=a,
        b=b,
        turn_a=turn_a,
        turn_b=turn_b,
    )


def last_turn_end(chat: ChatSession) -> dict[str, Any]:
    return dict([e for e in chat.transcript if e.type == EntryTypes.TURN_END][-1].data)


class TestStopEverything:
    async def test_stops_both_turns_answers_their_cards_no_and_ends_every_grant_but_keeps_what_was_allowed_always(self) -> None:
        s = await two_busy_chats()
        await s.agent.grants.grant_for_time("read_page", 30 * MIN)
        await s.agent.grants.grant_for_time("write_page", 30 * MIN)
        s.grants.hold("time", {"tools": ["stamp"]})  # another app's, which this copy does not know yet
        assert sorted(s.a.approved_for_session) == ["write_page"]
        assert s.a.is_running
        assert s.b.is_running

        result = await s.agent.stop_all()

        assert result == StopAllResult(turns_stopped=2, grants_ended=5, chat_approvals_ended=2, grants_not_told=0)
        assert await s.turn_a
        assert await s.turn_b
        assert len(s.a.approved_for_session) + len(s.b.approved_for_session) == 0
        assert s.agent.grants.live == []
        for id in ("g-1", "g-2", "g-3"):
            assert s.grants.status(id) == "revoked"
        assert [a.tool for a in await s.agent.list_approvals()] == ["read_page"]  # "always" stays
        for chat in (s.a, s.b):
            assert last_turn_end(chat)["status"] == "cancelled"
            answer = decisions(chat)[-1]
            assert answer["approved"] is False  # the card was answered no
            assert answer["reason"] == "Stopped."
        assert not s.a.is_running
        assert not s.b.is_running

    async def test_ends_the_grants_here_and_counts_those_the_server_could_not_be_told_about_after_one_more_try(self) -> None:
        s = await fixture()
        await s.agent.start()
        await s.agent.grants.grant_for_time("read_page", 30 * MIN)
        await s.agent.grants.grant_for_time("write_page", 30 * MIN)
        s.grants.revoke_offline = True  # the server cannot be reached when a grant is ended

        result = await s.agent.stop_all()

        assert result == StopAllResult(turns_stopped=0, grants_ended=2, chat_approvals_ended=0, grants_not_told=2)
        assert len([r for r in s.gateway.requests if r.method == "DELETE"]) == 4  # each tried twice
        assert s.agent.grants.live == []  # ended here: none covers a call now
        assert s.agent.grants.ended_here("g-1")
        assert s.agent.grants.ended_here("g-2")
        assert s.grants.status("g-1") == "active"  # the server was not told, and a check does not bring it back
        verdict = await s.agent.grants.check(
            "g-1",
            GrantCall(
                call_id="x",
                tool_name="read_page",
                tool_class=ToolClass.READ,
                arguments={},
                required_by_rule=False,
                conversation_id="any",
                turn_id="t",
                in_bypass=False,
                gateway=False,
            ),
        )
        assert verdict.covered is False

    async def test_says_nothing_ran_when_nothing_did(self) -> None:
        s = await fixture()
        await s.agent.start()
        await s.agent.start_session()
        result = await s.agent.stop_all()
        assert result == StopAllResult(turns_stopped=0, grants_ended=0, chat_approvals_ended=0, grants_not_told=0)

    async def test_stops_several_agents_and_adds_the_counts(self) -> None:
        first = await two_busy_chats()
        second = await two_busy_chats()

        result = await FadenstackAgent.stop_all_agents([first.agent, second.agent])

        assert result.turns_stopped == 4
        assert result.chat_approvals_ended == 4
        assert all(await asyncio.gather(first.turn_a, first.turn_b, second.turn_a, second.turn_b))


PRINCIPAL = AgentPrincipal(tenant_id="tenant", user_id="user", agent_id="agent", device_id="device")
PREPARED = HostToolDecision(
    decision=HostToolDecisionKind.RUN,
    tool_class=ToolClass.READ,
    effective_tool_mode=ToolMode.AUTO,
    required_by_rule=False,
    message="ok",
    profile_stamp="a" * 64,
    arguments_stamp="b" * 64,
    decision_stamp="c" * 64,
    principal=PRINCIPAL,
)


def with_host_policy(s: Setup, monkeypatch: pytest.MonkeyPatch) -> Any:
    """What the cases do to the server's client: a profile that names the principal and the dispatch check."""
    resource = s.client.agent
    assert resource is not None
    original = resource.get_profile

    async def get_profile() -> Any:
        p = await original()
        return replace(p, principal=PRINCIPAL, features=[*p.features, HOST_TOOL_DISPATCH_FEATURE])

    monkeypatch.setattr(resource, "get_profile", get_profile)
    return resource


class TestARefreshTheServerRefusedInTheMiddleOfATurn:
    async def test_ends_the_turn_at_once_and_no_tool_of_the_turn_runs_after(self, monkeypatch: pytest.MonkeyPatch) -> None:
        made: list[Setup] = []

        def model(request: FakeModelRequest) -> FakeReply:
            if last_tool_results(request):
                return FakeReply(text="Never.")
            made[0].gateway.revoke()  # the sign-in ends right after the model answered: the next refresh is refused
            made[0].gateway.expire_access_tokens()
            return FakeReply(
                tool_calls=[
                    {"id": "a", "name": "read_page", "arguments": {"page": 1}},
                    {"id": "b", "name": "read_page", "arguments": {"page": 2}},
                ]
            )

        s = await setup({"model": model}, configure=lambda b: b.require_host_tool_policy_checks())
        made.append(s)
        resource = with_host_policy(s, monkeypatch)
        check = Spy(lambda *_a, **_k: PREPARED)
        monkeypatch.setattr(resource, "check_host_tool", check)
        session = await s.agent.start_session(ToolMode.AUTO)
        read = watch_pages(s)

        with pytest.raises(FadenstackSignInRequiredError):
            await session.send("Read.")

        assert read.reads == []
        assert check.call_count == 0
        assert len(s.gateway.model_calls) == 1  # no second model round
        assert last_turn_end(session)["status"] == "error"

    async def test_does_not_let_the_next_call_of_the_turn_run_after_a_tools_own_server_call_was_refused(self) -> None:
        ran: list[str] = []
        made: list[Setup] = []

        async def run_ask_server(_args: dict[str, object], _context: ToolCallContext) -> str:
            ran.append("ask_server")
            api = made[0].client.agent
            assert api is not None
            await api.list_tools()
            return "page"

        ask_server = define_tool(
            name="ask_server",
            tool_class=ToolClass.READ,
            parameters=JsonSchema(type="object", properties={"page": JsonSchema(type="integer")}, required=["page"]),
            run=run_ask_server,
        )

        def model(request: FakeModelRequest) -> FakeReply:
            if last_tool_results(request):
                return FakeReply(text="Never.")
            made[0].gateway.revoke()
            made[0].gateway.expire_access_tokens()
            return FakeReply(
                tool_calls=[
                    {"id": "a", "name": "ask_server", "arguments": {"page": 1}},
                    {"id": "b", "name": "write_page", "arguments": {"page": 1, "text": "x"}},
                ]
            )

        s = await setup(
            {
                "model": model,
                "agents": [FakeAgent(slug="docs", contract=[*PAGE_CONTRACT, {"name": "ask_server", "risk": "read"}])],
            },
            configure=lambda b: b.add_tools(ask_server),
        )
        made.append(s)
        write = watch_pages(s)
        session = await s.agent.start_session(ToolMode.AUTO)

        with pytest.raises(FadenstackSignInRequiredError):
            await session.send("Go.")

        assert ran == ["ask_server"]
        assert write.writes == []  # the second call did not run after the refusal
        assert len(s.gateway.model_calls) == 1


ONLY_THESE = ["/v1/agents/docs/profile", "/v1/agents/docs/events", "/v1/agents/docs/manifest"]


class TestTheOffSwitch:
    async def test_an_agent_that_starts_off_makes_no_request_but_its_profile_events_and_manifest_and_refuses_a_turn_with_the_sentence(  # noqa: E501
        self,
    ) -> None:
        s = await fixture()
        s.gateway.turn_off()
        changes: list[bool] = []
        s.agent.on_turned_off_change(lambda: changes.append(s.agent.turned_off))
        before = len(s.gateway.requests)

        await s.agent.start()
        session = await s.agent.start_session(ToolMode.AUTO)
        result = await session.send("Hello.")
        await session.close()

        assert s.agent.turned_off is True
        assert s.agent.profile.enabled is False
        assert changes == [True]
        assert result.outcome == "agent_disabled"
        assert result.notices[0].outcome == "agent_disabled"
        assert result.notices[0].message == "Your organisation turned this agent off."
        assert TURNED_OFF_TEXT == "Your organisation turned this agent off."
        assert len(s.gateway.model_calls) == 0
        assert s.gateway.refused_while_off() == []
        assert len(s.gateway.reported) > 0  # the events still go
        for r in s.gateway.requests[before:]:
            if r.path.startswith("/v1/agents/"):
                assert r.path in ONLY_THESE

    async def test_the_switch_in_the_middle_of_a_turn_ends_it_with_the_sentence_ends_the_grants_and_asks_nothing_more(
        self,
    ) -> None:
        s = await fixture()
        s.script.reply(FakeReply(tool_calls=[{"id": "a", "name": "read_page", "arguments": {"page": 1}}]))
        await s.agent.start()
        await s.agent.grants.grant_for_time("read_page", 30 * MIN)
        session = await s.agent.start_session(ToolMode.AUTO)
        # The administrator turns it off while the first answer streams: after the model has answered, before the second round.
        read = watch_pages(s)

        def switch_off(_page: int) -> None:
            s.gateway.turn_off()

        read.on_read = switch_off

        result = await session.send("Read.")

        assert len(read.reads) == 1
        assert result.outcome == "agent_disabled"
        assert result.notices[0].message == "Your organisation turned this agent off."
        assert s.agent.turned_off is True
        # the second round hit the refusal; nothing was asked after it
        assert len(s.gateway.refused_while_off(s.gateway.off_at)) == 1
        assert s.agent.grants.live == []
        assert s.grants.status("g-1") == "revoked"
        assert await s.agent.grants.why_ended("g-1") == "agent_turned_off"
        assert last_turn_end(session)["status"] == "error"
        model_calls = len(s.gateway.model_calls)
        again = await session.send("Again.")
        assert again.outcome == "agent_disabled"  # a new turn is refused without a request
        assert len(s.gateway.model_calls) == model_calls

    async def test_a_refusal_at_a_tool_calls_check_ends_the_turn_and_the_calls_after_it_never_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        script = (
            Script()
            .calls(
                {"id": "a", "name": "read_page", "arguments": {"page": 1}},
                {"id": "b", "name": "read_page", "arguments": {"page": 2}},
            )
            .says("Never.")
        )
        s = await setup({"model": script.model}, configure=lambda b: b.require_host_tool_policy_checks())
        resource = with_host_policy(s, monkeypatch)
        check = Spy(lambda *_a, **_k: PREPARED)
        check.error = FadenstackApiError(
            403, "Your organisation turned this agent off.", code=ErrorCodes.AGENT_DISABLED, type="permission_error"
        )
        monkeypatch.setattr(resource, "check_host_tool", check)
        ran = watch_pages(s)
        session = await s.agent.start_session(ToolMode.AUTO)

        result = await session.send("Read.")

        assert result.outcome == "agent_disabled"
        assert s.agent.turned_off is True
        assert ran.reads == []
        assert check.call_count == 1  # the second call was not checked
        assert len(s.gateway.model_calls) == 1

    async def test_a_grants_route_that_answers_agent_disabled_turns_the_agent_off_and_nothing_asks_the_server_again(self) -> None:
        s = await fixture()
        await s.agent.start()
        s.gateway.turn_off()
        before = len(s.gateway.requests)

        with pytest.raises(FadenstackApiError) as error:
            await s.agent.grants.refresh()

        assert is_agent_disabled(error.value)
        assert s.agent.turned_off is True
        asked = len(s.gateway.requests)
        with pytest.raises(FadenstackApiError) as grant_error:
            await s.agent.grants.grant_for_time("read_page", 15 * MIN)
        assert is_agent_disabled(grant_error.value)
        with pytest.raises(FadenstackApiError) as tools_error:
            await s.agent.list_server_tools()
        assert is_agent_disabled(tools_error.value)
        with pytest.raises(FadenstackApiError) as language_error:
            await s.agent.set_user_language("de")
        assert is_agent_disabled(language_error.value)
        assert len(s.gateway.requests) == asked  # no retry, no further request
        assert len(s.gateway.refused_while_off(before)) == 1

    async def test_the_switch_ends_the_running_turns_of_every_chat_with_the_sentence_not_as_stopped(self) -> None:
        s = await two_busy_chats()
        await s.agent.grants.grant_for_time("read_page", 30 * MIN)
        s.gateway.turn_off()

        with pytest.raises(FadenstackApiError) as error:
            await s.agent.grants.refresh()  # a route finds it out
        assert is_agent_disabled(error.value)

        # not stopped: the turns ended with the notice
        assert not await s.turn_a
        assert not await s.turn_b
        for chat in (s.a, s.b):
            end = last_turn_end(chat)
            assert (end["status"], end["outcome"]) == ("error", "agent_disabled")
            notice = [e for e in chat.transcript if e.type == EntryTypes.GOVERNANCE_NOTICE][-1]
            assert notice.data["outcome"] == "agent_disabled"
        assert s.grants.status("g-1") == "revoked"
        assert s.agent.grants.live == []

    async def test_check_again_reads_the_profile_only_and_turns_the_agent_back_on_when_it_says_enabled(self) -> None:
        s = await fixture()
        s.gateway.turn_off()
        s.script.says("Back.")
        await s.agent.start()
        changes: list[int] = []
        s.agent.on_turned_off_change(lambda: changes.append(1))

        def profile_reads() -> int:
            return len([r for r in s.gateway.requests if r.path == "/v1/agents/docs/profile"])

        reads = profile_reads()

        assert await s.agent.check_again() is True  # still off
        assert profile_reads() == reads + 1
        assert changes == []

        s.gateway.turn_on()
        assert await s.agent.check_again() is False

        assert s.agent.turned_off is False
        assert len(changes) == 1
        assert s.gateway.refused_while_off() == []
        assert (await (await s.agent.start_session()).send("Hello.")).outcome == "completed"

    async def test_an_older_server_with_no_enabled_key_is_on(self) -> None:
        s = await fixture()
        await s.agent.start()
        assert s.agent.profile.enabled is True
        assert s.agent.turned_off is False
