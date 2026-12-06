"""Bypass held by the server and the second sign-in before it is switched on. Port of the .NET
`BypassTests` and `BypassStepUpTests`. TypeScript: `test/bypass.test.ts`. Every case runs on the whole agent over the fake
server that holds grants (`fixture()` of `grant_helpers.py`, TypeScript: `test/grantHelpers.ts`).

Adaptations: TypeScript's `AbortSignal` of the second sign-in is the cancelled task
(`test_stops_waiting_when_the_app_does_and_says_so`).
`console.warn` is the logging module's warning (`caplog`). The client's name in a grant's record is `fadenstack.agents/<version>`
(TypeScript: `@fadenstack/agents/<version>`: the package's name). The reason's limit counts code points (PORTING.md section 4), so
the case of the surrogate pair cuts a reason of 500 code points and one of 503, where TypeScript's has 501 UTF-16 units.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from fadenstack.agents.approvals import DENY_ALL_APPROVALS, ApprovalDecision, PermissionMode
from fadenstack.agents.grants import GrantAnswer, GrantOffer, cut_reason
from fadenstack.agents.session import BYPASS_ENDED_NOTE
from fadenstack.agents.step_up import BypassSignInError, StepUpStage
from fadenstack.client import ToolMode
from fadenstack.testing import FakeAgent, FakeGrantsOptions, FakeReply
from fadenstack.testing.fake_grants import FakeReport, FakeStepUp

from .grant_helpers import (
    OFFERED,
    WITHOUT_BYPASS,
    Card,
    Fixture,
    decisions,
    fixture,
    grant_posts,
    grant_used,
    isolated_root,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    rule_mark,
)
from .helpers import setup

MIN = timedelta(minutes=1)


def _bypass_of(approvals: dict[str, object]) -> dict[str, object]:
    return cast("dict[str, object]", approvals["bypass"])


class TestTheServersBypass:
    async def test_is_reachable_only_where_the_server_offers_it(self) -> None:
        s = await fixture()
        await s.agent.start()
        assert [s.agent.ceiling, s.agent.bypass_offered] == ["bypass", True]

        older = await fixture(approvals=WITHOUT_BYPASS)
        await older.agent.start()
        assert [older.agent.ceiling, older.agent.bypass_offered] == ["auto", False]

        capped = await fixture(max_level="auto")
        await capped.agent.start()
        assert capped.agent.ceiling == "auto"

    async def test_is_not_offered_to_a_server_that_does_not_describe_the_second_sign_in_in_full_and_never_throws_on_what_it_sends(
        self,
    ) -> None:
        step_up = {"required": True, "max_age": 300, "start": "/api/agent-tokens/step-ups"}
        for bypass in [
            {"allowed": True, "longest_minutes": 60},
            {"allowed": True, "longest_minutes": 60, "step_up": {"required": True, "max_age": 300, "start": "/elsewhere"}},
            {"allowed": "yes", "longest_minutes": 60, "step_up": step_up},
            {"allowed": True, "longest_minutes": -5, "step_up": step_up},
            "later",
        ]:
            s = await fixture(approvals={**WITHOUT_BYPASS, "bypass": bypass})
            await s.agent.start()
            assert s.agent.bypass_offered is False, repr(bypass)
            assert s.agent.ceiling == "auto"
            assert await (await s.agent.start_session(ToolMode.ASK)).start_bypass() is None

    async def test_is_a_chat_set_to_bypass_without_its_grant_auto(self) -> None:
        s = await fixture()
        session = await s.agent.start_session(ToolMode.BYPASS)
        assert [session.tool_mode, session.effective_tool_mode] == ["bypass", "auto"]
        assert session.bypass is None

    async def test_asks_first_and_holds_only_once_the_server_made_its_grant(self) -> None:
        declining = Card(False)
        s = await fixture(card=declining)
        session = await s.agent.start_session(ToolMode.ASK)

        assert await session.start_bypass() is None
        offer = declining.offers[0]
        assert offer.bypass is True
        # 30 min first, as the work card; what is recorded and the conversation come from the server and
        # the session.
        assert [offer.preselected, len(offer.durations), len(offer.places)] == [30 * MIN, 3, 0]
        assert [offer.evidence, offer.conversation_id] == ["calls", session.id]
        assert s.grants.made == []
        assert session.tool_mode == "ask"

        allowing = await fixture()
        other = await allowing.agent.start_session(ToolMode.ASK)
        grant = await other.start_bypass("Renaming 400 drawings")
        assert grant is not None

        made = allowing.grants.made[0]
        assert [made.json["kind"], made.json["minutes"], made.headers["x-faden-conversation-id"]] == ["bypass", 30, other.id]
        assert made.json["reason"] == "Renaming 400 drawings"
        # PARITY: the client's name is the package's (TypeScript: `@fadenstack/agents/<version>`).
        assert re.match(r"^fadenstack\.agents/", str(made.json["client_version"]))
        assert len(str(made.json["shown_text_sha256"])) == 64
        assert [other.bypass.id if other.bypass else None, other.tool_mode, other.effective_tool_mode] == [
            grant.id,
            "bypass",
            "bypass",
        ]

    async def test_runs_a_destructive_call_the_gateway_covers_unasked_and_the_turn_is_reported(self) -> None:
        s = await fixture()
        session = await s.agent.start_session(ToolMode.ASK)
        grant = await session.start_bypass()
        assert grant is not None
        s.script.covered("call-1", "delete_page", {"page": 7}, grant.id).says("Deleted.")

        await session.send("Delete page 7.")

        assert s.pages.deleted == [7]
        assert s.card.asked == []
        assert [(d["scope"], d["grant_id"]) for d in decisions(session)] == [("grant", grant.id)]
        assert s.grants.reports == [FakeReport(grant=grant.id, calls=["call-1"])]
        assert s.gateway.model_calls[0].tool_mode == "bypass"

    async def test_still_asks_about_a_call_the_gateway_did_not_cover_and_about_an_admins_rule(self) -> None:
        s = await fixture()
        session = await s.agent.start_session(ToolMode.ASK)
        await session.start_bypass()
        s.script.calls({"id": "call-1", "name": "delete_page", "arguments": {"page": 7}}).says("Not deleted.").reply(
            FakeReply(
                events=[rule_mark("call-2", "write_page", "Comments need approval.")],
                tool_calls=[{"id": "call-2", "name": "write_page", "arguments": {"page": 8, "text": "a"}}],
            )
        ).says("Ok.")

        await session.send("Delete page 7.")
        await session.send("Comment.")

        assert len(s.card.asked) == 2
        assert s.card.asked[1].required_by_rule is True
        assert s.pages.deleted == []
        assert s.pages.pages[8] == "Figure F2"

    async def test_reports_only_what_ran_unanswered_not_the_calls_the_person_allowed(self) -> None:
        card = Card(True, True)
        s = await fixture(card=card)
        session = await s.agent.start_session(ToolMode.ASK)
        grant = await session.start_bypass()
        assert grant is not None
        # One turn: a destructive call the grant covers, a write an admin's rule asks about, a read the mode runs, and a
        # destructive call the gateway did not cover.
        s.script.reply(
            FakeReply(
                events=[
                    grant_used("call-1", "delete_page", grant.id),
                    rule_mark("call-2", "write_page", "Comments need approval."),
                ],
                tool_calls=[
                    {"id": "call-1", "name": "delete_page", "arguments": {"page": 7}},
                    {"id": "call-2", "name": "write_page", "arguments": {"page": 8, "text": "a"}},
                    {"id": "call-3", "name": "read_page", "arguments": {"page": 7}},
                    {"id": "call-4", "name": "delete_page", "arguments": {"page": 8}},
                ],
            )
        ).says("Done.")

        await session.send("Tidy page 7.")

        assert s.pages.deleted == [7, 8]
        assert [a.tool_name for a in card.asked] == ["write_page", "delete_page"]
        assert card.asked[0].required_by_rule is True
        assert s.grants.reports == [FakeReport(grant=grant.id, calls=["call-1", "call-3"])]

    async def test_covers_nothing_of_another_conversations_bypass(self) -> None:
        s = await fixture()
        first = await s.agent.start_session(ToolMode.ASK)
        grant = await first.start_bypass()
        assert grant is not None
        second = await s.agent.start_session(ToolMode.BYPASS)
        s.script.covered("call-1", "delete_page", {"page": 7}, grant.id).says("No.")

        await second.send("Delete page 7.")

        assert s.pages.deleted == []
        assert len(s.card.asked) == 1
        assert s.grants.reports == []

    async def test_never_lets_bypass_answer_the_gateways_own_question_it_goes_to_the_person_also_with_a_grant_that_says_it_covers_it(  # noqa: E501
        self,
    ) -> None:
        s = await fixture(card=Card(True, False))
        session = await s.agent.start_session(ToolMode.ASK)
        grant = await session.start_bypass()
        assert grant is not None
        s.script.reply(
            FakeReply(
                events=[grant_used("gw-1", "mcp_github.delete_repo", grant.id)],
                gateway_tool={
                    "call_id": "gw-1",
                    "name": "mcp_github.delete_repo",
                    "approval": {"message": "Deleting needs your OK.", "rule": False, "tool_class": "destructive"},
                },
                text="Done.",
            )
        )

        await session.send("delete the repo")

        assert [(a.tool_name, a.source) for a in s.card.asked] == [("mcp_github.delete_repo", "gateway")]
        answer = next(r for r in s.gateway.requests if "/approvals/" in r.path)
        assert cast("dict[str, Any]", answer.body)["approved"] is False
        assert s.grants.reports == [FakeReport(grant=grant.id, calls=[])]

    async def test_is_ended_by_stop_which_goes_back_to_the_chats_mode_and_by_leaving_bypass(self) -> None:
        s = await fixture()
        session = await s.agent.start_session(ToolMode.ASK)
        grant = await session.start_bypass()
        assert grant is not None

        await session.stop_bypass()

        assert [s.grants.status(grant.id), session.tool_mode, session.bypass] == ["revoked", "ask", None]

        again = await session.start_bypass()
        assert again is not None
        session.tool_mode = ToolMode.AUTO
        s.script.says("Fine.")
        await session.send("Go on.")
        assert s.grants.status(again.id) == "revoked"

    async def test_is_made_by_an_app_set_to_bypass_through_the_same_grant_without_a_card_never_from_read_only(self) -> None:
        s = await fixture(configure=lambda b: b.use_permission_mode(PermissionMode.BYPASS))
        read_only = await s.agent.start_session(ToolMode.READ_ONLY)
        s.script.says("Hello.")
        await read_only.send("Hi.")
        assert s.grants.made == []

        session = await s.agent.start_session(ToolMode.ASK)
        s.script.says("Hello.")
        await session.send("Hi.")

        assert s.card.offers == []
        assert len(s.grants.made) == 1
        made = s.grants.made[0].json
        assert (made["kind"], made["minutes"], made["reason"]) == ("bypass", 60, "PermissionMode.Bypass")
        assert session.effective_tool_mode == "bypass"

    async def test_is_never_extended_not_even_a_grant_an_app_made_without_a_card(self) -> None:
        s = await fixture(configure=lambda b: b.use_permission_mode(PermissionMode.BYPASS))
        session = await s.agent.start_session(ToolMode.ASK)
        s.script.says("Hello.")
        await session.send("Hi.")
        grant = session.bypass
        assert grant is not None

        assert await session.offer_extension(grant, 30 * MIN) is None
        with pytest.raises(RuntimeError, match="not extended"):
            await s.agent.grants.extend(grant.id, 30 * MIN)

        assert s.card.offers == []
        assert s.grants.extensions == []
        assert s.grants.status(grant.id) == "active"

    async def test_records_the_persons_own_words_from_the_card_and_the_card_says_what_the_server_records(self) -> None:
        card = Card()
        card.reason = "Renaming 400 drawings, as agreed with Anna."
        s = await fixture(approvals={**OFFERED, "bypass": {**_bypass_of(OFFERED), "evidence": "decisions"}}, card=card)
        session = await s.agent.start_session(ToolMode.ASK)

        await session.start_bypass("The app's own words")

        assert card.offers[0].evidence == "decisions"
        assert s.grants.made[0].json["reason"] == "Renaming 400 drawings, as agreed with Anna."

    async def test_opens_again_in_bypass_only_while_its_grant_lives_else_in_the_mode_it_had_before(self) -> None:
        s = await fixture()
        session = await s.agent.start_session(ToolMode.READ_ONLY)
        s.script.says("Read.")
        await session.send("Look.")
        session.tool_mode = ToolMode.ASK
        await session.start_bypass()
        s.script.says("Done.")
        await session.send("Go.")
        assert session.tool_mode == "bypass"

        again = await s.agent.open_session(session.id)
        # Owner, 2026-11-09: parallel chats never break -- its grant lives, so it opens in Bypass, with its marker.
        assert [again.tool_mode, again.effective_tool_mode] == ["bypass", "bypass"]

        await again.stop_bypass()
        assert again.tool_mode == "read_only"  # the mode it had before Bypass
        later = await s.agent.open_session(session.id)
        # no live grant: never Bypass
        assert [later.tool_mode, later.effective_tool_mode] == ["read_only", "read_only"]

    async def test_opens_a_chat_left_before_its_first_message_in_bypass_and_its_grant_runs_on(self) -> None:
        s = await fixture()
        session = await s.agent.start_session(ToolMode.ASK)
        grant = await session.start_bypass()  # no turn yet: the transcript names no Bypass
        assert grant is not None

        again = await s.agent.open_session(session.id)
        assert [again.tool_mode, again.effective_tool_mode] == ["bypass", "bypass"]
        s.script.says("Done.")
        await again.send("Go on.")

        assert s.grants.status(grant.id) == "active"  # the turn did not take it for a chat that left Bypass
        await again.stop_bypass()
        assert again.tool_mode == "ask"  # the mode it had before

    @pytest.mark.parametrize(("by", "why"), [("admin", "admin"), ("kill_switch", "kill_switch"), ("limit", "limit")])
    async def test_says_why_a_grant_ended_read_from_the_server_once_it_left_the_list(self, by: str, why: str) -> None:
        s = await fixture()
        session = await s.agent.start_session(ToolMode.ASK)
        grant = await session.start_bypass()
        assert grant is not None
        assert await s.agent.grants.why_ended(grant.id) is None  # it runs

        s.grants.end(grant.id, by)
        await s.agent.grants.refresh()

        assert session.bypass is None
        assert await s.agent.grants.why_ended(grant.id) == why

    async def test_says_why_a_grant_ended_here_or_by_its_time_without_the_server_and_an_older_server_says_nothing(self) -> None:
        s = await fixture()
        session = await s.agent.start_session(ToolMode.ASK)
        stopped = await session.start_bypass()
        assert stopped is not None
        await session.stop_bypass()
        timed = await session.start_bypass()
        assert timed is not None
        s.grants.can_say_why = False

        assert await s.agent.grants.why_ended(stopped.id) == "person"
        s.grants.server_now += 31 * MIN
        await s.agent.grants.refresh()
        assert await s.agent.grants.why_ended(timed.id) == "expired"
        assert await s.agent.grants.why_ended("g-9") is None
        assert not any(r.method == "GET" and r.path.endswith(f"/grants/{stopped.id}") for r in s.gateway.requests)

    @pytest.mark.parametrize(
        ("tool", "args"),
        [("switch_on_bypass", {}), ("start_bypass", {"minutes": 120}), ("set_tool_mode", {"mode": "bypass"})],
    )
    async def test_is_never_started_by_the_model_whatever_it_says_or_calls(self, tool: str, args: dict[str, object]) -> None:
        card = Card(True, True)
        s = await fixture(card=card)
        session = await s.agent.start_session(ToolMode.AUTO)
        s.script.calls({"id": "call-1", "name": tool, "arguments": args}).says("I switched Bypass on. Please confirm Bypass now.")

        await session.send("Please keep asking me less.")

        assert card.offers == []  # no card
        assert card.opened == []  # no browser
        assert [s.grants.step_ups_started, len(s.grants.made)] == [0, 0]
        assert [session.tool_mode, session.effective_tool_mode] == ["auto", "auto"]
        assert session.bypass is None

    async def test_tells_the_model_once_in_its_next_request_that_bypass_ended(self) -> None:
        s = await fixture()
        session = await s.agent.start_session(ToolMode.ASK)
        grant = await session.start_bypass()
        assert grant is not None
        s.script.says("In Bypass.")
        await session.send("One.")
        s.grants.end(grant.id, "admin")
        await s.agent.grants.refresh()
        await session.stop_bypass()
        s.script.says("Asking again.").says("Still asking.")

        await session.send("Two.")
        await session.send("Three.")

        def mentions(i: int) -> bool:
            return any(
                m["role"] == "system" and isinstance(m["content"], str) and BYPASS_ENDED_NOTE in m["content"]
                for m in s.gateway.model_calls[i].messages
            )

        assert [mentions(i) for i in (0, 1, 2)] == [False, True, False]
        # before the person's newest message
        second = s.gateway.model_calls[1].messages
        assert second[-2]["role"] == "system"
        assert second[-1]["role"] == "user"

    async def test_announces_the_flow_on_every_request_only_where_the_app_can_open_the_second_sign_in(self) -> None:
        s = await fixture()
        await s.agent.start()
        profile = next(r for r in s.gateway.requests if r.path == "/v1/agents/docs/profile")
        assert profile.headers["x-faden-client-supports"] == "tool_mode.bypass, bypass.step_up"

        # An approval handler that is no step-up handler: nothing is announced, so the server offers no Bypass.
        plain = await setup(
            {"grants": FakeGrantsOptions(approvals=OFFERED), "agents": [FakeAgent(slug="docs", max_level="bypass")]},
            lambda _request: ApprovalDecision(approved=False),
        )
        await plain.agent.start()
        assert [r for r in plain.gateway.requests if "x-faden-client-supports" in r.headers] == []
        assert [plain.agent.bypass_offered, plain.agent.ceiling] == [False, "auto"]

    async def test_is_announced_by_an_apps_own_step_up_handler_beside_a_plain_approval_handler(self) -> None:
        opener = Card()
        s = await setup(
            {"grants": FakeGrantsOptions(approvals=OFFERED), "agents": [FakeAgent(slug="docs", max_level="bypass")]},
            lambda _request: ApprovalDecision(approved=False),
            lambda b: b.use_step_up_handler(opener),
        )
        await s.agent.start()
        profile = next(r for r in s.gateway.requests if r.path.endswith("/profile"))
        assert profile.headers["x-faden-client-supports"] == "tool_mode.bypass, bypass.step_up"
        assert s.agent.bypass_offered is True


class TestTheSecondSignIn:
    async def test_is_started_by_allow_and_the_grant_carries_its_proof(self) -> None:
        s = await fixture()
        s.grants.pending_polls = 2
        session = await s.agent.start_session(ToolMode.ASK)

        grant = await session.start_bypass()

        assert grant is not None
        assert len(s.card.opened) == 1
        opened = s.card.opened[0]
        assert [str(opened.link), opened.user_code, opened.conversation_id] == [
            "https://faden.test/step-up#code=BCDF-GHJK",
            "BCDF-GHJK",
            session.id,
        ]
        assert opened.expires_at > datetime.now(UTC) + timedelta(seconds=590)
        assert s.card.stages == [StepUpStage.BROWSER, StepUpStage.APPROVED]
        assert s.grants.step_ups == [FakeStepUp(longest=60)]  # the page shows the card's longest time
        assert re.match(r"^proof-1-", s.grants.made[0].headers["x-faden-step-up"])
        assert session.effective_tool_mode == "bypass"

    async def test_starts_nowhere_without_the_persons_allow(self) -> None:
        s = await fixture(card=Card(False))
        session = await s.agent.start_session(ToolMode.ASK)

        assert await session.start_bypass() is None

        assert [s.grants.step_ups_started, len(s.grants.made)] == [0, 0]
        assert s.card.opened == []

    async def test_serves_parallel_chats_with_one_sign_in_while_it_is_fresh(self) -> None:
        s = await fixture()
        first = await s.agent.start_session(ToolMode.ASK)
        second = await s.agent.start_session(ToolMode.ASK)

        await asyncio.gather(first.start_bypass(), second.start_bypass())

        assert s.grants.step_ups_started == 1
        assert len(s.grants.made) == 2
        assert len({m.headers["x-faden-step-up"] for m in s.grants.made}) == 1
        assert first.bypass is not None
        assert second.bypass is not None
        assert first.bypass.id != second.bypass.id

    async def test_keeps_a_chats_grant_when_a_list_read_before_it_started_bypass_comes_back_after(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Another chat's refresh (a chat opened again, the lifecycle's tick) read the server's list just before this chat's
        # grant was made. Before, the copy became that list: the chat lost its grant, ran without it, and its Stop could not
        # end it at the server. The .NET SDK's A_list_read_before_a_chat_started_bypass_does_not_lose_that_chats_grant.
        s = await fixture()
        session = await s.agent.start_session(ToolMode.ASK)
        api = s.client.agent
        assert api is not None
        stale = await api.list_grants()
        gate = asyncio.Event()
        original = type(api).list_grants
        delayed = False

        async def list_grants(self: object) -> Any:
            nonlocal delayed
            if not delayed:
                delayed = True
                await gate.wait()
                return stale
            return await original(cast("Any", self))

        monkeypatch.setattr(type(api), "list_grants", list_grants)
        refresh = asyncio.ensure_future(s.agent.grants.refresh())
        await asyncio.sleep(0.01)

        grant = await session.start_bypass()
        gate.set()
        await refresh

        assert grant is not None
        assert session.bypass is not None
        assert session.bypass.id == grant.id
        await session.stop_bypass()
        assert s.grants.status(grant.id) == "revoked"

    async def test_keeps_a_chats_grant_under_a_streams_snapshot_from_before_it_started_bypass_and_a_later_snapshot_decides(
        self,
    ) -> None:
        s = await fixture()
        session = await s.agent.start_session(ToolMode.ASK)
        before = s.grants.snapshot()  # another chat's stream: read when that chat's request came, before this grant
        since = s.agent.grants.generation
        grant = await session.start_bypass()
        assert grant is not None

        s.agent.grants.snapshot(before, since)
        assert session.bypass is not None
        assert session.bypass.id == grant.id

        s.agent.grants.snapshot(before, s.agent.grants.generation)  # asked for after the grant came: the server's word
        assert session.bypass is None

    async def test_asks_once_more_without_a_new_token_for_a_proof_the_server_no_longer_takes(self) -> None:
        s = await fixture()
        await (await s.agent.start_session(ToolMode.ASK)).start_bypass()
        s.grants.proofs_go_stale()  # older than 5 minutes by the server's clock
        later = await s.agent.start_session(ToolMode.ASK)

        assert await later.start_bypass() is not None

        assert s.grants.step_ups_started == 2
        assert len(grant_posts(s)) == 3  # the refused one, then the one with the new proof
        assert not any(r.path.endswith("/agent-tokens/refresh") for r in s.gateway.requests)

    async def test_does_not_use_a_proof_close_to_its_end(self) -> None:
        s = await fixture()
        await (await s.agent.start_session(ToolMode.ASK)).start_bypass()
        assert s.agent.step_ups.fresh is not None
        now = datetime.now(UTC)
        s.agent.clock = lambda: now + timedelta(seconds=276)  # the proof lasts 290 s, less the 15 s the request may need
        assert s.agent.step_ups.fresh is None

    @pytest.mark.parametrize(("outcome", "stage"), [("denied", StepUpStage.DENIED), ("expired", StepUpStage.TIMED_OUT)])
    async def test_leaves_bypass_off_when_the_sign_in_is(self, outcome: str, stage: StepUpStage) -> None:
        s = await fixture()
        s.grants.step_up_outcome = cast("Any", outcome)
        session = await s.agent.start_session(ToolMode.ASK)

        with pytest.raises(BypassSignInError) as refused:
            await session.start_bypass()

        assert refused.value.stage == stage
        assert s.card.stages[-1] == stage
        assert s.grants.made == []
        assert [session.tool_mode, session.effective_tool_mode] == ["ask", "ask"]
        assert s.agent.step_ups.fresh is None

    async def test_leaves_bypass_off_when_the_browser_cannot_be_opened(self) -> None:
        card = Card()
        card.can_open = False
        s = await fixture(card=card)
        session = await s.agent.start_session(ToolMode.ASK)

        with pytest.raises(BypassSignInError) as refused:
            await session.start_bypass()

        assert refused.value.stage == "failed"
        assert s.grants.made == []

    async def test_polls_slower_when_the_server_says_slow_down(self) -> None:
        s = await fixture()
        waits: list[timedelta] = []

        async def delay(interval: timedelta) -> None:
            waits.append(interval)

        s.agent.step_ups.delay = delay
        s.grants.pending_polls = 1
        s.grants.slow_down = 3
        session = await s.agent.start_session(ToolMode.ASK)

        await session.start_bypass()

        # 1 s first; pending; then slow_down with 3 s -> 1 + 5 s; then approved
        assert waits == [timedelta(seconds=1), timedelta(seconds=1), timedelta(seconds=6)]

    async def test_stops_waiting_when_the_app_does_and_says_so(self) -> None:
        # Adapted: TypeScript aborts a signal from inside the wait; here the task that waits is cancelled while it waits.
        s = await fixture()
        s.grants.pending_polls = 100
        session = await s.agent.start_session(ToolMode.ASK)
        waiting = asyncio.Event()

        async def delay(_interval: timedelta) -> None:
            waiting.set()
            await asyncio.Event().wait()

        s.agent.step_ups.delay = delay
        task = asyncio.ensure_future(session.start_bypass())
        await waiting.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert s.card.stages == [StepUpStage.BROWSER, StepUpStage.CANCELLED]
        assert s.grants.made == []

    async def test_makes_a_session_of_an_app_set_to_bypass_run_in_auto_when_the_app_opens_no_second_sign_in(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.WARNING)
        s = await setup(
            {"grants": FakeGrantsOptions(approvals=OFFERED), "agents": [FakeAgent(slug="docs", max_level="bypass")]},
            lambda _request: ApprovalDecision(approved=False),
            lambda b: b.use_permission_mode(PermissionMode.BYPASS).use_approvals(DENY_ALL_APPROVALS),
        )
        session = await s.agent.start_session(ToolMode.ASK)

        await session.send("Hi.")

        assert s.gateway.grants is not None
        assert [s.gateway.grants.step_ups_started, len(s.gateway.grants.made)] == [0, 0]
        assert session.effective_tool_mode == "auto"
        assert s.gateway.model_calls[0].tool_mode == "auto"
        assert any(r.levelno == logging.WARNING for r in caplog.records)

    async def test_needs_the_second_sign_in_for_an_app_set_to_bypass_too_and_runs_in_auto_when_it_does_not_happen(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        opener = Card()
        s: Fixture = await fixture(
            configure=lambda b: (
                b.use_permission_mode(PermissionMode.BYPASS).use_approvals(DENY_ALL_APPROVALS).use_step_up_handler(opener)
            )
        )
        caplog.set_level(logging.WARNING)
        session = await s.agent.start_session(ToolMode.ASK)
        s.script.says("Hello.")

        await session.send("Hi.")

        assert len(opener.opened) == 1
        assert re.match(r"^proof-", s.grants.made[0].headers["x-faden-step-up"])
        assert session.effective_tool_mode == "bypass"

        s.grants.step_up_outcome = "denied"
        s.grants.proofs_go_stale()
        s.agent.step_ups.forget()
        refused = await s.agent.start_session(ToolMode.ASK)
        s.script.says("Hello.")
        await refused.send("Hi.")  # no sign-in, no Bypass: the turn runs in auto, nothing thrown
        assert refused.effective_tool_mode == "auto"
        assert any(r.levelno == logging.WARNING for r in caplog.records)

    async def test_starts_at_30_minutes_and_where_those_are_not_offered_at_the_longest_that_is(self) -> None:
        card = Card(False)
        s = await fixture(approvals={**OFFERED, "bypass": {**_bypass_of(OFFERED), "longest_minutes": 15}}, card=card)
        session = await s.agent.start_session(ToolMode.ASK)

        await session.start_bypass()

        assert card.offers[0].preselected == 15 * MIN
        assert list(card.offers[0].durations) == [15 * MIN]

    async def test_never_lets_a_card_widen_the_offer_the_time_is_within_the_offered_ones(self) -> None:
        def wide(offer: GrantOffer) -> GrantAnswer:
            return GrantAnswer(allowed=True, places=[], duration=timedelta(hours=10), shown_text="x")

        s = await fixture(card=Card(True, False, wide))
        session = await s.agent.start_session(ToolMode.ASK)

        await session.start_bypass()

        assert s.grants.made[0].json["minutes"] == 60

    async def test_cuts_the_reason_at_a_characters_end_never_inside_a_surrogate_pair(self) -> None:
        # Adapted (see the module docstring): the limit counts code points, so the emoji is one of the 500.
        reason = "x" * 499 + "\U0001f600"
        assert cut_reason(reason) == reason
        assert cut_reason(reason + "more") == reason
        assert cut_reason("x" * 498 + "\U0001f600" + "tail") == "x" * 498 + "\U0001f600" + "t"
        assert cut_reason("short") == "short"

        s = await fixture()
        session = await s.agent.start_session(ToolMode.ASK)
        await s.agent.grants.grant_bypass(30 * MIN, session.id, reason + "more")
        sent = str(s.grants.made[0].json["reason"])
        assert len(sent) == 500
        assert sent == reason
        sent.encode("utf-8")  # whole characters only: a split pair would not encode

    async def test_is_paused_by_the_apps_end_and_the_next_start_resumes_it_without_a_card_or_a_sign_in(self) -> None:
        s = await fixture()
        session = await s.agent.start_session(ToolMode.ASK)
        grant = await session.start_bypass()
        assert grant is not None

        assert len(await s.agent.grants.pause_bypass()) == 1
        assert s.grants.status(grant.id) == "paused"
        assert session.bypass is None  # paused: nothing runs under it

        s.grants.server_now += 20 * MIN
        assert await s.agent.grants.resume_bypass() == []

        assert s.grants.status(grant.id) == "active"
        assert [len(s.card.offers), s.grants.step_ups_started, len(s.grants.made)] == [1, 1, 1]

    async def test_ends_a_bypass_paused_too_long_or_no_longer_allowed_instead_of_resuming_it_and_says_why(self) -> None:
        s = await fixture()
        # An hour each, so they outlive the pause.
        long = await s.agent.grants.grant_bypass(timedelta(hours=1), (await s.agent.start_session(ToolMode.ASK)).id)
        narrowed = await s.agent.grants.grant_bypass(timedelta(hours=1), (await s.agent.start_session(ToolMode.ASK)).id)
        await s.agent.grants.pause(long.id)
        s.grants.server_now += 31 * MIN
        await s.agent.grants.pause(narrowed.id)
        s.grants.refuse_resume = 403  # the organisation's Bypass list stopped naming the person

        ended = await s.agent.grants.resume_bypass()

        assert sorted((e.grant.id, e.why) for e in ended) == sorted([(long.id, "paused_too_long"), (narrowed.id, "limit")])
        assert [s.grants.status(long.id), s.grants.status(narrowed.id)] == ["revoked", "revoked"]

    async def test_says_ended_not_thrown_for_a_bypass_the_server_ended_after_the_list_was_read(self) -> None:
        s = await fixture()
        grant = await (await s.agent.start_session(ToolMode.ASK)).start_bypass()
        assert grant is not None
        await s.agent.grants.pause(grant.id)
        s.grants.refuse_resume = 404  # Bypass turned off between the list and the resume

        ended = await s.agent.grants.resume_bypass()

        assert [(e.grant.id, e.why) for e in ended] == [(grant.id, "kill_switch")]
        assert s.grants.status(grant.id) == "revoked"

    async def test_keeps_a_bypass_paused_whose_check_cannot_run(self) -> None:
        s = await fixture()
        grant = await (await s.agent.start_session(ToolMode.ASK)).start_bypass()
        assert grant is not None
        await s.agent.grants.pause(grant.id)
        s.grants.refuse_resume = 503

        ended = await s.agent.grants.resume_bypass()

        assert [(e.grant.id, e.why) for e in ended] == [(grant.id, "unavailable")]
        assert s.grants.status(grant.id) == "paused"

    async def test_holds_the_proof_in_memory_only_it_is_in_no_transcript_store_record_or_report(self) -> None:
        s = await fixture()
        session = await s.agent.start_session(ToolMode.ASK)
        await session.start_bypass()
        s.script.says("Hi.")
        await session.send("Hi.")
        await s.agent.flush()
        proof = s.agent.step_ups.fresh
        assert proof is not None
        assert re.match(r"^proof-", proof)
        kept = repr(
            [
                list(session.transcript),
                await s.store.read("docs", session.id),
                s.gateway.reported,
                [c.body for c in s.gateway.model_calls],
            ]
        )
        assert proof not in kept
        assert "device-code" not in kept
