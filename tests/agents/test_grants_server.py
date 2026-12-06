"""Grants held by the server, the checks around them and where a stretch of work's places lead (ASVS 5.0 5.3.2). Port of the .NET
`GrantTests`, `GrantHardeningTests` and `GrantPathTests`. TypeScript: `test/grantsServer.test.ts`. Every case runs on the whole
agent over the fake server that holds grants (`fixture()` of `grant_helpers.py`).

Not here: the last three cases of "where a stretch of work's places lead" (`placeLies`, `placeNamed` and `isLocalPath` as plain
functions) run without an agent and are in `test_grant_paths_unit.py`
(`test_holds_what_lies_under_a_folder_not_a_folder_whose_name_starts_the_same`,
`test_matches_a_place_that_names_no_path_here_by_its_text_as_the_gateway_does`, `test_tells_a_path_on_a_device_from_a_name`).

Adaptations: the Windows path of the cases is built with `chr(92)` (a backslash). The time of a grant the server tampers with
is an
ISO text of the wire (`iso`). `AgentEvent`s are read with `contextlib.aclosing`.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, cast

import pytest

from fadenstack.agents.approvals import ApprovalDecision
from fadenstack.agents.events import ApprovalDecided, NoticeRaised
from fadenstack.agents.grant_paths import is_local_path, names_path
from fadenstack.agents.grants import GrantAnswer, GrantPlace, GrantPlaceResolver
from fadenstack.agents.step_up import BypassSignInError
from fadenstack.client import ApprovalSettings, FadenstackError, ToolMode
from fadenstack.client.grants import GrantClass
from fadenstack.client.models import AgentPrincipal
from fadenstack.testing import FakeReply
from fadenstack.testing.fake_gateway import FakeToolCall

from .grant_helpers import (
    Card,
    Fixture,
    decisions,
    fixture,
    grant_used,
    isolated_root,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from .helpers import setup

MIN = timedelta(minutes=1)
BS = chr(92)
REPORT_PATH = "C:" + BS + "Docs" + BS + "report.docx"


async def resolve(place: GrantPlace) -> GrantPlace | None:
    return place


async def approve_for_30(_request: Any) -> ApprovalDecision:
    return ApprovalDecision.approve_for(30 * MIN)


def iso(moment: datetime) -> str:
    """`Date.toISOString()`: UTC, milliseconds, a `Z`."""
    utc = moment.astimezone(UTC)
    return f"{utc:%Y-%m-%dT%H:%M:%S}.{utc.microsecond // 1000:03d}Z"


def reported_decisions(s: Fixture) -> list[dict[str, Any]]:
    return [e for e in s.gateway.reported if e["type"] == "approval.decided"]


async def stream_events(session: Any, text: str) -> list[Any]:
    async with contextlib.aclosing(session.stream(text)) as events:
        return [e async for e in events]


def page_call(id: str = "call-1") -> dict[str, Any]:
    return {"id": id, "name": "write_page", "arguments": {"page": 8, "text": "Fine."}}


def malformed(change: Callable[[Any], object], name: str) -> Any:
    return pytest.param(change, id=name)


class TestGrantsTheServerHolds:
    async def test_offers_a_time_within_the_agents_longest_grant_for_reads_and_writes_only(self) -> None:
        card = Card(True, True)
        s = await fixture(
            card=card, approvals={"standing": ["time"], "longest_grant_minutes": 60, "grant_classes": ["read", "write"]}
        )
        session = await s.agent.start_session(ToolMode.ASK)
        s.script.calls(page_call()).says("Done.").calls({"id": "call-2", "name": "delete_page", "arguments": {"page": 7}}).says(
            "Done."
        )

        await session.send("Comment.")
        await session.send("Delete.")

        assert card.asked[0].grant_durations is not None
        assert list(card.asked[0].grant_durations) == [minutes * MIN for minutes in (15, 30, 60)]
        # the agent offers only "time"
        assert [card.asked[0].can_allow_for_session, card.asked[0].can_allow_always] == [False, False]
        assert card.asked[1].grant_durations is None  # never for a destructive tool

    async def test_is_as_before_for_a_server_without_grants(self) -> None:
        s = await setup({"model": lambda _r: FakeReply(text="x")}, lambda _r: ApprovalDecision.approve())  # pyright: ignore[reportUnknownLambdaType]
        await s.agent.start()
        grants = s.agent.grants
        assert [grants.available, grants.settings, list(grants.choices), list(grants.bypass_choices)] == [False, None, [], []]

    async def test_offers_nothing_from_an_approvals_block_the_server_does_not_mark_with_approval_scopes_grant(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        s = await setup({}, lambda _r: ApprovalDecision.approve())
        api = s.client.agent
        assert api is not None
        original = api.get_profile

        async def get_profile() -> Any:
            return replace(
                await original(),
                principal=AgentPrincipal(tenant_id="t", user_id="u", agent_id="a", device_id="d"),
                approvals=ApprovalSettings(
                    standing=None, longest_grant_minutes=120, grant_classes=[GrantClass.READ, GrantClass.WRITE]
                ),
            )

        monkeypatch.setattr(api, "get_profile", get_profile)
        await s.agent.start()
        grants = s.agent.grants
        assert [grants.settings, list(grants.choices), grants.offers("time"), list(grants.bypass_choices)] == [
            None,
            [],
            False,
            [],
        ]

    async def test_makes_a_grant_on_the_server_for_allow_for_a_time_and_says_so_in_the_record(self) -> None:
        s = await fixture(configure=lambda b: b.use_approvals(approve_for_30))
        session = await s.agent.start_session(ToolMode.ASK)
        s.script.calls(page_call()).says("Done.")

        events = await stream_events(session, "Comment.")
        decided = [e for e in events if isinstance(e, ApprovalDecided)]
        await s.agent.flush()

        made = s.grants.made[0].json
        assert (made["kind"], made["tools"], made["minutes"]) == ("time", ["write_page"], 30)
        assert s.pages.pages[8] == "Fine."
        record = decisions(session)
        assert [(d["scope"], d["grant_id"], d["grant_minutes"]) for d in record] == [("grant", "g-1", 30)]
        assert decided[0].decision.for_time == 30 * MIN
        assert [(d["scope"], d["grant_id"]) for d in reported_decisions(s)] == [("grant", "g-1")]
        assert [g.id for g in s.agent.grants.live] == ["g-1"]

    async def test_takes_a_grant_the_server_refuses_for_no_grant_the_call_is_allowed_once_and_the_chat_says_so(self) -> None:
        s = await fixture(configure=lambda b: b.use_approvals(approve_for_30))
        s.grants.refuse = "grant_not_offered"
        session = await s.agent.start_session(ToolMode.ASK)
        s.script.calls(page_call()).says("Done.")

        events = await stream_events(session, "Comment.")
        notices = [e.notice.outcome for e in events if isinstance(e, NoticeRaised)]

        assert [d["scope"] for d in decisions(session)] == ["once"]
        assert "grant_failed" in notices
        assert s.agent.grants.live == []

    async def test_runs_a_call_the_gateway_says_a_grant_covers_without_asking_when_the_grant_holds(self) -> None:
        s = await fixture()
        id = s.grants.hold("time", {"tools": ["write_page"]})
        s.script.covered("call-1", "write_page", {"page": 8, "text": "Fine."}, id).says("Done.")
        session = await s.agent.start_session(ToolMode.ASK)

        await session.send("Comment.")
        await s.agent.flush()

        assert s.card.asked == []
        assert [(d["scope"], d["grant_id"], d["asked"]) for d in decisions(session)] == [("grant", id, False)]
        assert [(d["scope"], d["grant_id"]) for d in reported_decisions(s)] == [("grant", id)]

    async def test_keeps_the_gateways_word_on_a_call_for_its_round_only_a_reused_id_later_asks(self) -> None:
        s = await fixture()
        id = s.grants.hold("time", {"tools": ["write_page"]})
        s.script.covered("call-1", "write_page", {"page": 8, "text": "Fine."}, id).calls(page_call()).says("Done.")
        session = await s.agent.start_session(ToolMode.ASK)

        await session.send("Comment twice.")

        assert len(s.card.asked) == 1
        assert [d.get("scope") for d in decisions(session)] == ["grant", None]

    @pytest.mark.parametrize(
        ("status", "granted_tool"), [("revoked", "write_page"), ("paused", "write_page"), ("active", "read_page")]
    )
    async def test_asks_when_the_grant_does_not_hold_for_this_call(self, status: str, granted_tool: str) -> None:
        s = await fixture(card=Card(True, True))
        id = s.grants.hold("time", {"tools": [granted_tool]}, 30, status)
        s.script.covered("call-1", "write_page", {"page": 8, "text": "Fine."}, id).says("Done.")
        session = await s.agent.start_session(ToolMode.ASK)

        await session.send("Comment.")

        assert len(s.card.asked) == 1
        assert [d["scope"] for d in decisions(session)] == ["once"]

    async def test_replaces_the_copy_with_a_streams_list_so_a_grant_ended_elsewhere_covers_nothing(self) -> None:
        s = await fixture()
        id = s.grants.hold("time", {"tools": ["write_page"]})
        await s.agent.start()
        await s.agent.grants.refresh()
        assert [g.id for g in s.agent.grants.live] == [id]
        s.script.reply(
            FakeReply(
                events=[
                    {"type": "CUSTOM", "name": "faden.grants", "value": {"serverNow": iso(s.grants.server_now), "grants": []}}
                ],
                text="Hi.",
            )
        )
        session = await s.agent.start_session(ToolMode.ASK)

        await session.send("Hello.")

        assert s.agent.grants.live == []

    async def test_covers_a_stretch_of_work_only_for_calls_that_name_their_place(self) -> None:
        contract: list[Any] = [
            {"name": "write_page", "risk": "write", "target_type": "document", "target_argument": "/text"},
            {"name": "read_page", "risk": "read"},
        ]
        s = await fixture(contract=contract, card=Card(True, True), configure=lambda b: b.use_grant_place_resolver(resolve))
        id = s.grants.hold("work", {"classes": ["write"], "targets": [{"type": "document", "identifiers": ["Fine."]}]})
        s.script.covered("call-1", "write_page", {"page": 8, "text": "Fine."}, id).says("Done.").covered(
            "call-2", "write_page", {"page": 8, "text": ""}, id
        ).says("Done.")
        session = await s.agent.start_session(ToolMode.ASK)

        await session.send("Comment.")
        await session.send("Comment without text.")

        assert len(s.card.asked) == 1
        assert [d.get("scope") for d in decisions(session)] == ["grant", "once"]

    async def test_makes_the_grant_for_a_gateway_wait_answered_for_a_time_and_answers_the_wait_once(self) -> None:
        async def for_an_hour(_request: Any) -> ApprovalDecision:
            return ApprovalDecision.approve_for(timedelta(milliseconds=3_600_000))

        s = await fixture(configure=lambda b: b.use_approvals(for_an_hour))
        session = await s.agent.start_session(ToolMode.ASK)
        s.script.reply(
            FakeReply(
                gateway_tool={
                    "name": "mcp.github.comment",
                    "approval": {
                        "message": "The tool mode asks.",
                        "timeout": timedelta(seconds=300),
                        "tool_class": "write",
                        "rule": False,
                    },
                },
                text="Commented.",
            )
        )

        await session.send("Comment on the issue.")

        assert s.grants.made[0].json["tools"] == ["mcp.github.comment"]
        answer = next(r for r in s.gateway.requests if "/approvals/approval-" in r.path)
        body = cast("dict[str, Any]", answer.body)
        assert (body["approved"], body["scope"]) == (True, "once")

    async def test_offers_a_stretch_of_work_with_places_the_person_may_remove_belonging_to_the_chat(self) -> None:
        report = GrantPlace.document(REPORT_PATH)
        site = GrantPlace.site("https://purchase.example.de")
        card = Card(
            True,
            False,
            lambda offer: GrantAnswer(
                allowed=True, places=[report], duration=offer.preselected, shown_text="Work alongside you for 30 min?"
            ),
        )
        s = await fixture(card=card, configure=lambda b: b.use_grant_place_resolver(resolve))
        session = await s.agent.start_session(ToolMode.ASK)

        grant = await session.offer_work([report, site], "To fill in the order.")

        offer = card.offers[0]
        assert [offer.preselected, len(offer.durations), offer.reason] == [30 * MIN, 4, "To fill in the order."]
        assert list(offer.classes) == ["read", "write"]
        made = s.grants.made[0]
        assert made.headers["x-faden-conversation-id"] == session.id
        assert made.json["targets"] == [{"type": "document", "identifiers": [REPORT_PATH]}]
        assert len(str(made.json["shown_text_sha256"])) == 64
        assert grant is not None
        assert [grant.id, grant.conversation_id] == ["g-1", session.id]

    async def test_offers_no_stretch_of_work_where_the_agent_does_not_offer_it_or_the_person_says_not_now(self) -> None:
        card = Card(False)
        s = await fixture(
            card=card,
            approvals={"standing": ["chat", "time"], "longest_grant_minutes": 120, "grant_classes": ["read", "write"]},
            configure=lambda b: b.use_grant_place_resolver(resolve),
        )
        session = await s.agent.start_session(ToolMode.ASK)

        assert await session.offer_work([GrantPlace.folder("/srv/share")]) is None
        assert card.offers == []

        s.grants.approvals = {"standing": None, "longest_grant_minutes": 120, "grant_classes": ["read", "write"]}
        await s.agent.restart()
        again = await s.agent.start_session(ToolMode.ASK)
        assert await again.offer_work([GrantPlace.folder("/srv/share")]) is None
        assert len(card.offers) == 1
        assert s.grants.made == []

    async def test_extends_a_running_grant_in_place_the_cap_being_the_servers(self) -> None:
        card = Card(True, False, lambda offer: GrantAnswer(allowed=True, places=offer.places, duration=offer.preselected))
        s = await fixture(card=card, configure=lambda b: b.use_grant_place_resolver(resolve))
        s.grants.longest_minutes = 60
        session = await s.agent.start_session(ToolMode.ASK)
        grant = await session.offer_work([GrantPlace.document("/plan.docx")])
        assert grant is not None
        more = GrantPlace.document("/budget.xlsx")

        extended = await session.offer_extension(grant, 45 * MIN, [more])

        offer = card.offers[-1]
        assert offer.extending is not None
        assert [offer.extending.id, list(offer.places)] == [grant.id, [more]]
        extension = s.grants.extensions[0].json
        assert extension["minutes"] == 45
        assert extension["targets"] == [{"type": "document", "identifiers": ["/budget.xlsx"]}]
        assert extended is not None
        assert extended.narrowed == ["minutes"]
        assert grant.issued_at is not None
        assert extended.expires_at == grant.issued_at + 60 * MIN

    async def test_counts_the_marker_down_by_the_servers_clock_and_stop_ends_every_grant(self) -> None:
        card = Card(True, False, lambda offer: GrantAnswer(allowed=True, places=offer.places, duration=30 * MIN))
        s = await fixture(card=card, configure=lambda b: b.use_grant_place_resolver(resolve))
        s.grants.server_now = datetime.now(UTC) + timedelta(hours=3)  # the device's clock is three hours behind
        session = await s.agent.start_session(ToolMode.ASK)
        await session.offer_work([GrantPlace.document("/plan.docx")])
        await s.agent.grants.grant_for_time("write_page", 15 * MIN)

        left = s.agent.grants.remaining(s.agent.grants.live[0])
        assert left >= 14 * MIN
        assert left <= 15 * MIN
        changes: list[int] = []
        s.agent.grants.on_changed(lambda: changes.append(1))

        await s.agent.grants.revoke_all()

        assert s.agent.grants.live == []
        assert [s.grants.status("g-1"), s.grants.status("g-2")] == ["revoked", "revoked"]
        assert len(changes) == 2


def _later(minutes: int) -> Callable[[dict[str, Any], datetime], None]:
    def change(g: dict[str, Any], now: datetime) -> None:
        g["expires_at"] = iso(now + minutes * MIN)

    return change


def _set(key: str, value: object) -> Callable[[dict[str, Any], datetime], None]:
    def change(g: dict[str, Any], now: datetime) -> None:
        g[key] = value

    return change


class TestTheChecksAroundGrants:
    async def test_keeps_a_grant_that_is_what_was_asked(self) -> None:
        s = await fixture()
        await s.agent.start()
        grant = await s.agent.grants.grant_for_time("write_page", 30 * MIN, "chat-1")
        assert [g.id for g in s.agent.grants.live] == [grant.id]

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param(_later(90), id="longer"),
            pytest.param(_set("scope", {"tools": ["delete_page"]}), id="another tool"),
            pytest.param(_set("scope", {"tools": ["write_page", "delete_page"]}), id="two tools"),
            pytest.param(_set("kind", "bypass"), id="another kind"),
            pytest.param(_set("status", "paused"), id="not active"),
            pytest.param(_later(0), id="no time left"),
            pytest.param(_set("conversation_id", "chat-2"), id="another conversation"),
            pytest.param(_set("agent_id", "a-2"), id="another agent"),
            pytest.param(_set("agent_version", 2), id="another agent version"),
            pytest.param(_set("device_id", "device-8"), id="another device"),
        ],
    )
    async def test_refuses_and_never_keeps_a_grant_that_exceeds_or_differs_from_the_request(
        self, change: Callable[[dict[str, Any], datetime], None]
    ) -> None:
        s = await fixture()
        await s.agent.start()
        s.grants.tamper = lambda g: change(g, s.grants.server_now)

        with pytest.raises((RuntimeError, FadenstackError)):  # TypeScript: any `Error`
            await s.agent.grants.grant_for_time("write_page", 30 * MIN, "chat-1")

        assert s.agent.grants.live == []
        assert s.agent.grants.find("g-1") is None

    async def test_takes_a_refused_grant_in_a_chat_for_no_grant_allowed_once_and_the_chat_says_so(self) -> None:
        s = await fixture(configure=lambda b: b.use_approvals(approve_for_30))
        s.grants.tamper = lambda g: _later(90)(g, s.grants.server_now)
        session = await s.agent.start_session(ToolMode.ASK)
        s.script.calls(page_call()).says("Done.")

        events = await stream_events(session, "Comment.")
        notices = [e.notice.outcome for e in events if isinstance(e, NoticeRaised)]

        record = decisions(session)[0]
        assert record["scope"] == "once"
        assert record.get("grant_confirmed_minutes") is None
        assert "grant_failed" in notices
        assert s.agent.grants.live == []

    async def test_does_not_keep_an_answer_about_a_grant_of_another_agent_version_the_copy_stays_as_it_was(self) -> None:
        s = await fixture()
        await s.agent.start()
        made = await s.agent.grants.grant_for_time("write_page", 30 * MIN)
        s.grants.tamper_shown = lambda g: g.__setitem__("agent_version", 9)

        with pytest.raises(RuntimeError, match="another agent version"):
            await s.agent.grants.pause(made.id)
        with pytest.raises(RuntimeError, match="another agent version"):
            await s.agent.grants.extend(made.id, 15 * MIN)

        kept = s.agent.grants.find(made.id)
        assert kept is not None
        assert [kept.status, kept.agent_version] == ["active", 1]

    async def test_refuses_a_work_grant_with_a_place_or_class_that_was_not_asked(self) -> None:
        s = await fixture(configure=lambda b: b.use_grant_place_resolver(resolve))
        await s.agent.start()
        report = GrantPlace.document(REPORT_PATH)
        s.grants.tamper = lambda g: g.__setitem__(
            "scope",
            {
                "classes": ["read", "write"],
                "targets": [{"type": "document", "identifiers": [REPORT_PATH, "C:" + BS + "Docs" + BS + "secret.docx"]}],
            },
        )
        with pytest.raises(RuntimeError, match="exceeds"):
            await s.agent.grants.grant_work([report], 30 * MIN, "chat-1")
        s.grants.tamper = lambda g: g.__setitem__(
            "scope",
            {"classes": ["read", "write", "destructive"], "targets": [{"type": "document", "identifiers": [REPORT_PATH]}]},
        )
        with pytest.raises(RuntimeError, match="exceeds"):
            await s.agent.grants.grant_work([report], 30 * MIN, "chat-1")
        assert s.agent.grants.live == []

        s.grants.tamper = None
        kept = await s.agent.grants.grant_work([report], 30 * MIN, "chat-1")
        assert [g.id for g in s.agent.grants.live] == [kept.id]

    async def test_refuses_a_bypass_grant_longer_than_the_confirmed_time(self) -> None:
        s = await fixture()
        s.grants.tamper = lambda g: _later(120)(g, s.grants.server_now)
        session = await s.agent.start_session(ToolMode.ASK)

        with pytest.raises(RuntimeError, match="exceeds"):
            await session.start_bypass()

        assert session.bypass is None
        assert session.effective_tool_mode == "ask"
        assert session.tool_mode == "ask"

    async def test_keeps_the_minutes_the_server_confirmed_beside_the_minutes_the_person_picked(self) -> None:
        s = await fixture(configure=lambda b: b.use_approvals(approve_for_30))
        s.grants.longest_minutes = 15  # the server cuts the 30 minutes to 15
        session = await s.agent.start_session(ToolMode.ASK)
        s.script.calls(page_call()).says("Done.")

        events = await stream_events(session, "Comment.")
        decided = [e for e in events if isinstance(e, ApprovalDecided)]

        record = decisions(session)[0]
        assert (record["grant_minutes"], record["grant_confirmed_minutes"]) == (30, 15)
        assert decided[0].decision.for_time == 15 * MIN

    async def test_covers_one_call_once_with_a_gateway_mark_the_same_wait_asked_again_is_not_covered_again(self) -> None:
        s = await fixture()
        id = s.grants.hold("time", {"tools": ["mcp.github.comment"]})
        s.gateway.accept_approvals("ap-1", "ap-2")

        def wait(approval_id: str) -> dict[str, Any]:
            return {
                "type": "CUSTOM",
                "name": "faden.approval_required",
                "value": {
                    "approvalId": approval_id,
                    "toolCallId": "gw-1",
                    "toolCallName": "mcp.github.comment",
                    "message": "The tool mode asks.",
                    "timeoutS": 300,
                    "toolClass": "write",
                    "rule": False,
                },
            }

        s.script.reply(FakeReply(events=[grant_used("gw-1", "mcp.github.comment", id), wait("ap-1"), wait("ap-2")], text="Done."))
        session = await s.agent.start_session(ToolMode.ASK)

        await session.send("Comment.")

        assert len(s.card.asked) == 1
        assert [d.get("scope") for d in decisions(session)] == ["grant", None]

    async def test_does_not_let_a_mark_for_one_tool_cover_a_call_of_another_with_the_same_id(self) -> None:
        s = await fixture()
        id = s.grants.hold("time", {"tools": ["write_page"]})
        s.script.reply(
            FakeReply(events=[grant_used("call-1", "read_page", id)], tool_calls=[cast("FakeToolCall", page_call())])
        ).says("Done.")
        session = await s.agent.start_session(ToolMode.ASK)

        await session.send("Comment.")

        assert len(s.card.asked) == 1
        assert s.pages.pages[8] == "Figure F2"

    @pytest.mark.parametrize(
        "malform",
        [
            malformed(lambda v: {**v, "grants": "nope"}, "grants is not a list"),
            malformed(lambda v: {"serverNow": v["serverNow"]}, "no list"),
            malformed(lambda v: {"grants": v["grants"]}, "no server time"),
            malformed(lambda v: "nope", "not an object"),
            malformed(lambda v: {**v, "grants": [{**v["grants"][0], "agent_id": "a-2"}]}, "a grant of another agent"),
            malformed(lambda v: {**v, "grants": [{**v["grants"][0], "device_id": "device-8"}]}, "a grant of another device"),
        ],
    )
    async def test_a_malformed_snapshot_clears_the_cached_grants_not_just_the_bad_entry(
        self, malform: Callable[[Any], object]
    ) -> None:
        s = await fixture()
        s.grants.hold("time", {"tools": ["write_page"]})
        await s.agent.start()
        await s.agent.grants.refresh()
        assert len(s.agent.grants.live) == 1
        s.script.reply(
            FakeReply(events=[{"type": "CUSTOM", "name": "faden.grants", "value": malform(s.grants.snapshot())}], text="Hi.")
        )
        session = await s.agent.start_session(ToolMode.ASK)

        await session.send("Hello.")

        assert s.agent.grants.live == []
        assert s.agent.grants.find("g-1") is None

    async def test_leaves_a_grant_this_sdk_cannot_read_out_of_a_snapshot_and_the_others_stand(self) -> None:
        s = await fixture()
        s.grants.hold("time", {"tools": ["write_page"]})
        await s.agent.start()
        snapshot = s.grants.snapshot()
        snapshot["grants"].extend(
            [
                {"id": 5, "kind": "time"},
                {**snapshot["grants"][0], "id": "g-6", "kind": "later"},
                {**snapshot["grants"][0], "id": "g-7", "status": "later"},
            ]
        )
        s.script.reply(FakeReply(events=[{"type": "CUSTOM", "name": "faden.grants", "value": snapshot}], text="Hi."))
        session = await s.agent.start_session(ToolMode.ASK)

        await session.send("Hello.")

        assert [g.id for g in s.agent.grants.live] == ["g-1"]

    async def test_clears_the_copy_and_refuses_a_list_with_a_grant_of_another_agent_version(self) -> None:
        s = await fixture()
        s.grants.hold("time", {"tools": ["write_page"]})
        await s.agent.start()
        await s.agent.grants.refresh()
        assert len(s.agent.grants.live) == 1
        s.grants.tamper_shown = lambda g: g.__setitem__("agent_version", 9)

        with pytest.raises(RuntimeError, match="another agent version"):
            await s.agent.grants.refresh()

        assert s.agent.grants.live == []

    @pytest.mark.parametrize(
        "origin",
        [
            "https://evil.test",
            "https://faden.test:8443",
            "http://faden.test",
            "https://faden.test.evil.test",
            "https://faden.test@evil.test",
        ],
    )
    async def test_never_opens_a_second_sign_in_page_on_another_origin(self, origin: str) -> None:
        s = await fixture()
        s.grants.step_up_origin = origin
        session = await s.agent.start_session(ToolMode.ASK)

        with pytest.raises(BypassSignInError) as refused:
            await session.start_bypass()

        assert refused.value.stage == "failed"
        assert s.card.opened == []
        assert s.grants.made == []
        assert s.agent.step_ups.fresh is None


class TestWhereAStretchOfWorksPlacesLead:
    CONTRACT: ClassVar[list[Any]] = [{"name": "write_page", "risk": "write", "target_type": "folder", "target_argument": "/text"}]

    # A file system in a few lines: the links, by path, to where they lead (None: to nothing). A path is resolved link by link
    # as the operating system does; a name that is not there is kept below the real path of the part that is.
    LINKS: ClassVar[dict[str, str | None]] = {
        "/srv/granted/link": "/srv/outside",
        "/srv/granted/project": "/srv/outside",
        "/srv/granted/dead": None,
    }

    @staticmethod
    def resolver() -> GrantPlaceResolver:
        links = TestWhereAStretchOfWorksPlacesLead.LINKS

        async def resolve_links(place: GrantPlace) -> GrantPlace | None:
            if not names_path(place.type) or not is_local_path(place.identifier):
                return place
            real = ""
            for part in [p for p in place.identifier.split("/") if p]:
                real += f"/{part}"
                if real in links:
                    target = links[real]
                    if target is None:
                        return None  # where it leads cannot be told
                    real = target
            return replace(place, identifier=real)

        return resolve_links

    async def run(self, folder: str, *paths: str) -> tuple[Fixture, Any]:
        resolver = self.resolver()
        s = await fixture(contract=self.CONTRACT, configure=lambda b: b.use_grant_place_resolver(resolver))
        id = s.grants.hold("work", {"classes": ["write"], "targets": [{"type": "folder", "identifiers": [folder]}]})
        for i, path in enumerate(paths):
            s.script.covered(f"call-{i}", "write_page", {"page": i, "text": path}, id).says("Done.")
        session = await s.agent.start_session(ToolMode.ASK)
        for path in paths:
            await session.send(f"Comment on {path}")
        return s, session

    async def test_asks_and_says_where_it_leads_for_a_junction_inside_a_granted_folder_that_leads_outside(self) -> None:
        s, session = await self.run(
            "/srv/granted",
            "/srv/granted/plain.txt",
            "/srv/granted/link/secret.txt",
            "/srv/granted/link/new.txt",
            "/srv/granted/link",
        )

        assert [k for k in s.pages.pages if k < 4] == [0]  # the others were declined
        assert s.pages.pages[0] == "/srv/granted/plain.txt"
        assert [r.leads_outside for r in s.card.asked] == ["/srv/outside/secret.txt", "/srv/outside/new.txt", "/srv/outside"]
        records = decisions(session)
        assert [d.get("scope") for d in records] == ["grant", None, None, None]
        assert [d.get("outside_grant") for d in records] == [False, True, True, True]

    async def test_covers_what_lies_in_a_granted_folder_reached_through_a_junction(self) -> None:
        # The person granted the folder by a path that is itself a link: the place and the target lead to the same folder.
        s, _session = await self.run("/srv/granted/project", "/srv/granted/project/secret.txt")

        assert s.card.asked == []
        assert s.pages.pages[0] == "/srv/granted/project/secret.txt"

    async def test_asks_when_a_links_target_is_missing_as_where_it_leads_cannot_be_told(self) -> None:
        s, _session = await self.run("/srv/granted", "/srv/granted/dead/new.txt")

        assert len(s.card.asked) == 1
        assert s.card.asked[0].leads_outside is None  # asked, with the class's own reason
        assert s.pages.pages.get(0) is None

    async def test_does_not_cover_a_stretch_of_work_without_a_resolver(self) -> None:
        s = await fixture(contract=self.CONTRACT)
        id = s.grants.hold("work", {"classes": ["write"], "targets": [{"type": "folder", "identifiers": ["/srv/granted"]}]})
        s.script.covered("call-0", "write_page", {"page": 0, "text": "/srv/granted/plain.txt"}, id).says("Done.")
        session = await s.agent.start_session(ToolMode.ASK)

        await session.send("Comment.")

        assert len(s.card.asked) == 1
