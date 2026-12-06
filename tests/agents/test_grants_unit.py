"""The grants, the grant card's values and the second sign-in, directly. TypeScript tests them through a whole agent
(`test/grants.test.ts`, `test/grantsServer.test.ts`, `test/bypass.test.ts`, all of which build one with `setup()` of
`test/helpers.ts`); `FadenstackAgent` is a skeleton in this port, so the cases here run on the stand-in of `grant_support.py`
over the same fake server.

From TypeScript: "cuts the reason at a character's end" (`test/bypass.test.ts`): the cut itself. A limit counts code points here
(PORTING.md section 4), so the cut is 500 characters and the emoji of TypeScript's case, whole, is kept or cut as one.

Not yet ported (these need a whole agent: a session, `start_bypass`, `offer_work`, `FadenstackAgent.stop_all`, the stages):
- everything in `test/grants.test.ts` and `test/grantsServer.test.ts` that goes through a chat session (the cards, the
  covered calls of a turn, the "Allow always" interplay, `offer_work`, the stop of a turn)
- everything in `test/bypass.test.ts` that goes through a session (`start_bypass`, the marker, the turn in Bypass, the report of
  a turn), and its last case's second half (`grant_bypass` through `s.agent.grants` with a session's id), which is here
  (`test_cuts_a_long_reason_in_the_request`)

Added for the port: the card's values, `snapshot`, the check of a call against a time grant and a stretch of work, the way a
Bypass is made (the step-up handler, the retry of a stale proof, the refusals), `StepUpProofs` and `BypassSignInError`.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx2
import pytest

from fadenstack.agents.grants import (
    REASON_LENGTH,
    AgentGrants,
    GrantAnswer,
    GrantCall,
    GrantOffer,
    GrantPlace,
    cut_reason,
    is_grant_handler,
)
from fadenstack.agents.step_up import (
    BypassSignInError,
    StepUpRequest,
    StepUpStage,
    browser_step_up,
    is_step_up_handler,
    open_in_browser,
)
from fadenstack.client import FadenstackAuthenticationError, FadenstackError, ToolClass, ToolContractEntry
from fadenstack.client.grants import GrantTargetType

from .grant_support import WITHOUT_BYPASS, Rig

MIN = timedelta(minutes=1)
REPORT = GrantPlace.document("C:" + chr(92) + "Docs" + chr(92) + "report.docx")


class Card:
    """An approval handler that is the step-up handler too, as a UI's broker is (`Card` of `test/grantHelpers.ts`)."""

    def __init__(self, can_open: bool = True) -> None:
        self.opened: list[StepUpRequest] = []
        self.stages: list[StepUpStage] = []
        self.can_open = can_open

    async def open(self, request: StepUpRequest) -> bool:
        self.opened.append(request)
        return self.can_open

    def report(self, request: StepUpRequest, stage: StepUpStage) -> None:
        self.stages.append(stage)

    async def request_grant(self, offer: GrantOffer) -> GrantAnswer:
        return GrantAnswer.NOT_NOW


async def instantly(_: timedelta) -> None:
    return None


async def with_handler(card: Card | None = None) -> tuple[Rig, Card]:
    rig = await Rig.start()
    handler = card if card is not None else Card()
    rig.agent.step_up_handler = handler
    rig.agent.step_ups.delay = instantly
    return rig, handler


# -- the values ------------------------------------------------------------------------------------------------------------


def test_cuts_the_reason_at_500_characters() -> None:
    assert REASON_LENGTH == 500
    assert cut_reason("x" * 499 + "\N{GRINNING FACE}" + "more") == "x" * 499 + "\N{GRINNING FACE}"
    assert cut_reason("x" * 500) == "x" * 500
    assert cut_reason("short") == "short"
    assert cut_reason(None) is None


@pytest.mark.parametrize(
    ("place", "kind", "label"),
    [
        (GrantPlace.document("C:" + chr(92) + "Docs" + chr(92) + "report.docx"), GrantTargetType.DOCUMENT, "report.docx"),
        (GrantPlace.document("/srv/share/plan.docx"), GrantTargetType.DOCUMENT, "plan.docx"),
        (
            GrantPlace.document("nextcloud:files:2", "Selected native resource"),
            GrantTargetType.DOCUMENT,
            "Selected native resource",
        ),
        (GrantPlace.folder("/srv/share"), GrantTargetType.FOLDER, "/srv/share"),
        (GrantPlace.site("https://purchase.example.de"), GrantTargetType.SITE, "https://purchase.example.de"),
        (GrantPlace.app("word", "Word"), GrantTargetType.APP, "Word"),
        (GrantPlace.desk("d-1", "Desk 1"), GrantTargetType.DESK, "Desk 1"),
    ],
)
def test_makes_a_place_with_its_label(place: GrantPlace, kind: GrantTargetType, label: str) -> None:
    assert (place.type, place.label) == (kind, label)


def test_tells_the_same_place_by_all_three_parts() -> None:
    assert AgentGrants.same_place(GrantPlace.folder("/a"), GrantPlace.folder("/a"))
    assert not AgentGrants.same_place(GrantPlace.folder("/a"), GrantPlace.folder("/a", "A"))
    assert not AgentGrants.same_place(GrantPlace.folder("/a"), GrantPlace.site("/a"))


def test_a_declined_answer_allows_nothing() -> None:
    assert (GrantAnswer.NOT_NOW.allowed, list(GrantAnswer.NOT_NOW.places), GrantAnswer.NOT_NOW.duration) == (
        False,
        [],
        timedelta(0),
    )


def test_the_durations_are_15_30_60_and_120_minutes() -> None:
    assert [d // MIN for d in AgentGrants.DURATIONS] == [15, 30, 60, 120]
    assert AgentGrants.PRESELECTED == 30 * MIN
    assert AgentGrants.RESUME_WITHIN == 30 * MIN


def test_knows_the_shape_of_a_handler() -> None:
    assert is_grant_handler(Card())
    assert is_step_up_handler(Card())
    assert not is_grant_handler(object())
    assert not is_step_up_handler(None)
    assert is_step_up_handler(browser_step_up())


def recording(opened: list[str]) -> Callable[[str, int], bool]:
    def open_(url: str, new: int = 0) -> bool:
        opened.append(url)
        return True

    return open_


def test_opens_only_web_addresses_in_the_browser() -> None:
    assert open_in_browser("file:///etc/passwd") is False
    assert open_in_browser("javascript:alert(1)") is False


def test_opens_a_web_address_with_the_system_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", recording(opened))

    assert open_in_browser("https://faden.test/step-up#abcd") is True
    assert opened == ["https://faden.test/step-up#abcd"]


async def test_the_browser_step_up_opens_the_link_and_passes_the_stages_on(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", recording(opened))
    seen: list[StepUpStage] = []
    handler = browser_step_up(lambda _request, stage: seen.append(stage))
    request = StepUpRequest(
        link=httpx2.URL("https://faden.test/s"), user_code="ABCD-EFGH", expires_at=datetime(2026, 11, 12, tzinfo=UTC)
    )

    assert await handler.open(request) is True
    handler.report(request, StepUpStage.BROWSER)

    assert (opened, seen) == (["https://faden.test/s"], [StepUpStage.BROWSER])


def test_a_sign_in_error_names_its_stage() -> None:
    error = BypassSignInError(StepUpStage.DENIED, "The second sign-in was denied.")
    assert (error.stage, str(error)) == ("denied", "The second sign-in was denied.")


# -- what the copy holds ---------------------------------------------------------------------------------------------------


async def test_offers_what_the_server_offers() -> None:
    rig = await Rig.start()
    grants = rig.agent.grants
    assert (grants.available, grants.offers("grant"), grants.offers("time"), grants.bypass_offered) == (True, True, True, True)
    assert grants.choices == tuple(AgentGrants.DURATIONS)
    assert grants.bypass_choices == (15 * MIN, 30 * MIN, 60 * MIN)

    older = await Rig.start(WITHOUT_BYPASS)
    assert (older.agent.grants.bypass_offered, older.agent.grants.bypass_choices) == (False, ())


async def test_the_copy_replaces_never_unites_a_snapshot() -> None:
    rig = await Rig.start()
    grants = rig.agent.grants
    first = rig.grants.hold("time", {"tools": ["add_comment"]}, 30)
    await grants.refresh()
    assert [g.id for g in grants.live] == [first]
    second = rig.grants.hold("time", {"tools": ["add_note"]}, 15)

    grants.snapshot(rig.grants.snapshot())
    assert sorted(g.id for g in grants.live) == sorted([first, second])
    assert grants.find(first) is not None
    assert grants.knows(second)

    grants.snapshot({"serverNow": "not a time", "grants": []})  # malformed: the copy is cleared
    assert grants.live == []


async def test_keeps_what_the_copy_took_in_after_a_list_was_asked_for() -> None:
    async def resolver(place: GrantPlace) -> GrantPlace | None:
        return place

    rig = await Rig.start(resolver=resolver)
    grants = rig.agent.grants
    asked = grants.generation
    stale = rig.grants.snapshot()  # the list as it was before the grant below
    made = await grants.grant_work([REPORT], 30 * MIN, "c-1")

    grants.snapshot(stale, asked)

    assert [g.id for g in grants.live] == [made.id]
    grants.snapshot(stale)  # without the generation the copy is the list
    assert grants.live == []


async def test_a_grant_of_another_device_clears_the_copy() -> None:
    rig = await Rig.start()
    grants = rig.agent.grants
    rig.grants.hold("time", {"tools": ["add_comment"]}, 30)
    await grants.refresh()
    foreign = rig.grants.snapshot()
    foreign["grants"][0]["device_id"] = "device-elsewhere"

    grants.snapshot(foreign)

    assert grants.live == []


async def test_ending_here_holds_whatever_the_server_says() -> None:
    rig = await Rig.start()
    grants = rig.agent.grants
    id = rig.grants.hold("time", {"tools": ["add_comment"]}, 30)
    await grants.refresh()
    changed: list[int] = []
    grants.on_changed(lambda: changed.append(1))

    ended = grants.end_all_here()
    await grants.refresh()

    assert [g.id for g in ended] == [id]
    assert grants.live == []
    assert grants.ended_here(id)
    assert changed
    assert await grants.why_ended(id) == "person"
    rig.agent.turned_off = True
    assert await grants.why_ended(id) == "agent_turned_off"


async def test_says_why_a_grant_ended_from_the_server() -> None:
    rig = await Rig.start()
    grants = rig.agent.grants
    id = rig.grants.hold("time", {"tools": ["add_comment"]}, 30)
    assert await grants.why_ended(id) is None
    rig.grants.end(id, "admin")
    assert await grants.why_ended(id) == "admin"
    assert await grants.why_ended("g-404") is None


# -- the grants the device makes -------------------------------------------------------------------------------------------


async def test_asks_for_a_stretch_of_work_with_a_target_per_kind_of_place() -> None:
    async def resolver(place: GrantPlace) -> GrantPlace | None:
        return place

    rig = await Rig.start(resolver=resolver)
    site = GrantPlace.site("https://purchase.example.de")

    grant = await rig.agent.grants.grant_work([REPORT, site, REPORT], 20 * MIN, "c-1", "The card.")

    sent = rig.grants.made[0].json
    assert sent["kind"] == "work"
    assert sent["minutes"] == 20
    assert sent["classes"] == ["read", "write"]
    assert sent["targets"] == [
        {"type": "document", "identifiers": [REPORT.identifier]},
        {"type": "site", "identifiers": ["https://purchase.example.de"]},
    ]
    assert len(sent["shown_text_sha256"]) == 64
    assert grant.conversation_id == "c-1"


async def test_refuses_a_place_its_resolver_does_not_vouch_for() -> None:
    async def resolver(place: GrantPlace) -> GrantPlace | None:
        return GrantPlace(place.type, place.identifier + "-elsewhere", place.label)

    rig = await Rig.start(resolver=resolver)

    with pytest.raises(RuntimeError, match="authorized canonical identity"):
        await rig.agent.grants.grant_work([REPORT], 30 * MIN, "c-1")
    assert rig.grants.made == []


async def test_refuses_a_work_grant_without_a_resolver_or_places() -> None:
    rig = await Rig.start()
    with pytest.raises(RuntimeError, match="not offered"):
        await rig.agent.grants.grant_work([REPORT], 30 * MIN, "c-1")

    async def resolver(place: GrantPlace) -> GrantPlace | None:
        return place

    with_resolver = await Rig.start(resolver=resolver)
    with pytest.raises(RuntimeError, match="not offered"):
        await with_resolver.agent.grants.grant_work([], 30 * MIN, "c-1")


async def test_refuses_a_time_grant_for_a_tool_that_asks_every_time() -> None:
    rig = await Rig.start()
    contract = [ToolContractEntry(name="send_mail", risk="write", approval="always")]
    rig.agent.profile = dataclasses.replace(rig.agent.profile, host_tool_contract=contract)

    with pytest.raises(RuntimeError, match="time grant is not offered"):
        await rig.agent.grants.grant_for_time("send_mail", 30 * MIN)

    made = await rig.agent.grants.grant_for_time("add_comment", 30 * MIN, "c-1")
    assert made.scope.tools == ["add_comment"]
    assert rig.grants.made[0].json["conversation"] is True


async def test_extends_a_work_grant_and_never_a_bypass() -> None:
    async def resolver(place: GrantPlace) -> GrantPlace | None:
        return place

    rig = await Rig.start(resolver=resolver)
    grants = rig.agent.grants
    work = await grants.grant_work([REPORT], 30 * MIN, "c-1")

    longer = await grants.extend(work.id, 15 * MIN)

    assert grants.remaining(longer) == 45 * MIN
    bypass = rig.grants.hold("bypass", {"classes": ["read", "write", "destructive", "unknown"]}, 30)
    await grants.refresh()
    with pytest.raises(RuntimeError, match="not extended"):
        await grants.extend(bypass, 15 * MIN)


async def test_takes_no_added_place_the_resolver_does_not_vouch_for() -> None:
    async def resolver(place: GrantPlace) -> GrantPlace | None:
        return None if place.identifier.endswith("budget.xlsx") else place

    rig = await Rig.start(resolver=resolver)
    grants = rig.agent.grants
    work = await grants.grant_work([REPORT], 30 * MIN, "c-1")

    with pytest.raises(RuntimeError, match="not canonical"):
        await grants.extend(work.id, MIN, [GrantPlace.document("/budget.xlsx")])


# -- the check of a call ---------------------------------------------------------------------------------------------------


def call(tool: str = "add_comment", arguments: dict[str, object] | None = None, **more: object) -> GrantCall:
    fields: dict[str, object] = {
        "call_id": "t1",
        "conversation_id": "c-1",
        "turn_id": "u1",
        "tool_name": tool,
        "tool_class": ToolClass.WRITE,
        "arguments": arguments if arguments is not None else {},
        "required_by_rule": False,
    }
    return GrantCall(**{**fields, **more})  # type: ignore[arg-type]


async def test_a_time_grant_covers_its_tool_once_per_call() -> None:
    rig = await Rig.start()
    grants = rig.agent.grants
    id = rig.grants.hold("time", {"tools": ["add_comment"]}, 30)

    assert (await grants.check(id, call("other_tool"))).covered is False
    assert (await grants.check(id, call())).covered is True
    assert (await grants.check(id, call())).covered is False  # the call was charged already
    assert await grants.covers(id, call(), dispatch=True) is True  # the dispatch check is of the same grant
    assert await grants.covers(id, call(call_id="t2", tool_class=ToolClass.DESTRUCTIVE)) is False


async def test_no_grant_covers_a_call_an_admin_rule_or_the_tool_itself_asks_about() -> None:
    rig = await Rig.start()
    id = rig.grants.hold("time", {"tools": ["add_comment"]}, 30)

    assert await rig.agent.grants.covers(id, call(required_by_rule=True)) is False
    rig.agent.profile = dataclasses.replace(
        rig.agent.profile, host_tool_contract=[ToolContractEntry(name="add_comment", risk="write", approval="always")]
    )
    assert await rig.agent.grants.covers(id, call()) is False


async def test_a_grant_ended_here_covers_nothing_again() -> None:
    rig = await Rig.start()
    grants = rig.agent.grants
    id = rig.grants.hold("time", {"tools": ["add_comment"]}, 30)
    await grants.refresh()
    grants.end_all_here()

    assert await grants.covers(id, call()) is False


async def test_a_stretch_of_work_covers_a_call_in_its_place_and_names_where_a_link_led_outside() -> None:
    target = "C:" + chr(92) + "Docs" + chr(92) + "report.docx"
    real: dict[str, str] = {}

    async def resolver(place: GrantPlace) -> GrantPlace | None:
        return GrantPlace(place.type, real.get(place.identifier, place.identifier), place.label)

    rig = await Rig.start(resolver=resolver)
    contract = [ToolContractEntry(name="open_file", risk="read", target_type=GrantTargetType.DOCUMENT, target_argument="/path")]
    rig.agent.profile = dataclasses.replace(rig.agent.profile, host_tool_contract=contract)
    id = rig.grants.hold("work", {"classes": ["read", "write"], "targets": [{"type": "document", "identifiers": [target]}]}, 30)

    inside = await rig.agent.grants.check(id, call("open_file", {"path": target}, tool_class=ToolClass.READ))
    assert (inside.covered, inside.leads_outside) == (True, None)

    real["C:" + chr(92) + "Elsewhere.docx"] = "C:" + chr(92) + "Secret" + chr(92) + "plans.docx"
    outside = await rig.agent.grants.check(
        id, call("open_file", {"path": "C:" + chr(92) + "Elsewhere.docx"}, call_id="t2", tool_class=ToolClass.READ)
    )
    assert (outside.covered, outside.leads_outside) == (False, "C:" + chr(92) + "Secret" + chr(92) + "plans.docx")

    nothing = await rig.agent.grants.check(id, call("open_file", {}, call_id="t3", tool_class=ToolClass.READ))
    assert nothing.covered is False


async def test_a_bypass_covers_every_class_but_only_in_its_conversation_and_never_a_gateway_tool() -> None:
    rig = await Rig.start()
    grants = rig.agent.grants
    id = rig.grants.hold("bypass", {"classes": ["read", "write", "destructive", "unknown"]}, 30)
    await grants.refresh()
    bypass = next(g for g in grants.live if g.id == id)
    assert bypass.conversation_id is None

    own = rig.grants.hold("bypass", {"classes": ["read", "write", "destructive", "unknown"]}, 30)
    rig.grants._grants[-1]["conversation_id"] = "c-1"  # pyright: ignore[reportPrivateUsage]
    destructive = ToolClass.DESTRUCTIVE
    assert await grants.covers(own, call(in_bypass=True, tool_class=destructive, call_id="a")) is True
    assert await grants.covers(own, call(in_bypass=False, tool_class=destructive, call_id="b")) is False
    assert await grants.covers(own, call(in_bypass=True, gateway=True, tool_class=destructive, call_id="c")) is False
    assert await grants.covers(own, call(in_bypass=True, conversation_id="c-2", call_id="d")) is False


# -- Bypass and the second sign-in -----------------------------------------------------------------------------------------


async def test_makes_a_bypass_after_one_second_sign_in_and_reports_the_stages() -> None:
    rig, card = await with_handler()
    rig.grants.pending_polls = 2

    grant = await rig.agent.grants.grant_bypass(30 * MIN, "c-1", "Because.", "The Bypass card.")

    assert (grant.kind, grant.conversation_id) == ("bypass", "c-1")
    assert card.stages == [StepUpStage.BROWSER, StepUpStage.APPROVED]
    assert card.opened[0].conversation_id == "c-1"
    assert card.opened[0].user_code
    assert rig.grants.polls == 3
    assert rig.grants.step_ups_started == 1
    sent = rig.grants.made[0].json
    assert sent["reason"] == "Because."
    assert sent["client_version"] == rig.agent.grants.client_version
    assert rig.agent.grants.client_version.startswith("fadenstack.agents/")
    assert rig.agent.grants.bypass_for("c-1") is not None


async def test_one_proof_serves_the_chats_that_follow() -> None:
    rig, _card = await with_handler()

    await rig.agent.grants.grant_bypass(30 * MIN, "c-1")
    await rig.agent.grants.grant_bypass(30 * MIN, "c-2")

    assert rig.grants.step_ups_started == 1
    assert rig.agent.step_ups.fresh is not None
    rig.agent.step_ups.forget()
    assert rig.agent.step_ups.fresh is None


async def test_chats_asking_at_once_share_one_sign_in() -> None:
    rig, _card = await with_handler()

    proofs = await asyncio.gather(*(rig.agent.step_ups.obtain(_card, f"c-{n}", 60) for n in range(3)))

    assert len(set(proofs)) == 1
    assert rig.grants.step_ups_started == 1


async def test_a_proof_the_server_no_longer_takes_is_dropped_and_asked_once_more() -> None:
    rig, _card = await with_handler()
    await rig.agent.grants.grant_bypass(30 * MIN, "c-1")
    rig.grants.proofs_go_stale()

    grant = await rig.agent.grants.grant_bypass(30 * MIN, "c-2")

    assert grant.conversation_id == "c-2"
    assert rig.grants.step_ups_started == 2


async def test_asks_the_sign_in_once_more_only_once() -> None:
    rig, _card = await with_handler()
    original = rig.agent.backend.create_grant

    async def always_stale(*args: object, **kwargs: object) -> object:
        raise FadenstackAuthenticationError(401, "Switching Bypass on needs a fresh sign-in.", code="bypass_step_up_required")

    rig.agent.backend.create_grant = always_stale  # type: ignore[method-assign, assignment]
    try:
        with pytest.raises(FadenstackAuthenticationError):
            await rig.agent.grants.grant_bypass(30 * MIN, "c-1")
    finally:
        rig.agent.backend.create_grant = original  # type: ignore[method-assign]
    assert rig.grants.step_ups_started == 2


async def test_makes_no_bypass_without_a_step_up_handler() -> None:
    rig = await Rig.start()

    with pytest.raises(BypassSignInError, match="opens no second sign-in") as refused:
        await rig.agent.grants.grant_bypass(30 * MIN, "c-1")

    assert refused.value.stage == "failed"
    assert rig.grants.step_ups_started == 0


@pytest.mark.parametrize(("outcome", "stage"), [("denied", "denied"), ("expired", "timed_out")])
async def test_makes_no_bypass_when_the_person_does_not_approve(outcome: str, stage: str) -> None:
    rig, card = await with_handler()
    rig.grants.step_up_outcome = outcome  # type: ignore[assignment]

    with pytest.raises(BypassSignInError) as refused:
        await rig.agent.grants.grant_bypass(30 * MIN, "c-1")

    assert refused.value.stage == stage
    assert [s.value for s in card.stages] == ["browser", stage]
    assert rig.grants.made == []


async def test_makes_no_bypass_when_the_browser_cannot_be_opened() -> None:
    rig, card = await with_handler(Card(can_open=False))

    with pytest.raises(BypassSignInError, match="could not be opened") as refused:
        await rig.agent.grants.grant_bypass(30 * MIN, "c-1")

    assert refused.value.stage == "failed"
    assert card.stages == [StepUpStage.FAILED]


async def test_slows_down_when_the_server_says_so() -> None:
    rig, card = await with_handler()
    rig.grants.slow_down = 9
    waits: list[timedelta] = []

    async def record(interval: timedelta) -> None:
        waits.append(interval)

    rig.agent.step_ups.delay = record

    await rig.agent.grants.grant_bypass(30 * MIN, "c-1")

    assert waits[:2] == [timedelta(seconds=1), timedelta(seconds=9)]
    assert card.stages[-1] == StepUpStage.APPROVED


async def test_a_cancelled_sign_in_tells_the_handler_and_goes_on() -> None:
    rig, card = await with_handler()
    waiting = asyncio.Event()

    async def hang(_: timedelta) -> None:
        waiting.set()
        await asyncio.sleep(3600)

    rig.agent.step_ups.delay = hang
    task = asyncio.ensure_future(rig.agent.grants.grant_bypass(30 * MIN, "c-1"))
    await waiting.wait()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert card.stages == [StepUpStage.BROWSER, StepUpStage.CANCELLED]


async def test_a_server_that_cannot_start_the_sign_in_is_a_failed_sign_in() -> None:
    rig, card = await with_handler()

    async def broken(longest_minutes: int | None = None, client_version: str | None = None) -> object:
        raise FadenstackError("Nobody home.")

    rig.agent.backend.start_step_up = broken  # type: ignore[method-assign, assignment]

    with pytest.raises(BypassSignInError, match=r"could not be started: Nobody home\.") as refused:
        await rig.agent.grants.grant_bypass(30 * MIN, "c-1")

    assert refused.value.stage == "failed"
    assert card.opened == []


async def test_cuts_a_long_reason_in_the_request() -> None:
    rig, _card = await with_handler()

    await rig.agent.grants.grant_bypass(30 * MIN, "c-1", "x" * 499 + "\N{GRINNING FACE}" + "more")

    sent = str(rig.grants.made[0].json["reason"])
    assert len(sent) == 500
    assert sent.endswith("\N{GRINNING FACE}")


async def test_reports_the_calls_of_a_turn_and_pauses_and_resumes_bypass() -> None:
    rig, _card = await with_handler()
    grants = rig.agent.grants
    bypass = await grants.grant_bypass(60 * MIN, "c-1")

    report = await grants.report(bypass.id, ["t1"])
    assert report is not None
    assert rig.grants.reports[0].calls == ["t1"]

    paused = await grants.pause_bypass()
    assert [g.id for g in paused] == [bypass.id]
    assert rig.grants.status(bypass.id) == "paused"
    assert await grants.resume_bypass() == []
    assert rig.grants.status(bypass.id) == "active"

    await grants.pause_bypass()
    rig.advance(AgentGrants.RESUME_WITHIN)
    ended = await grants.resume_bypass()
    assert [(n.grant.id, n.why) for n in ended] == [(bypass.id, "paused_too_long")]
    assert rig.grants.status(bypass.id) == "revoked"


async def test_says_why_a_bypass_did_not_resume() -> None:
    rig, _card = await with_handler()
    grants = rig.agent.grants
    bypass = await grants.grant_bypass(30 * MIN, "c-1")
    await grants.pause_bypass()
    rig.grants.refuse_resume = 403
    rig.grants.resume_ends_by = "admin"

    ended = await grants.resume_bypass()

    assert [(n.grant.id, n.why) for n in ended] == [(bypass.id, "admin")]
    await grants.revoke_all()  # nothing is left to end


async def test_the_offer_is_what_the_app_draws() -> None:
    rig = await Rig.start()
    offer = GrantOffer(
        places=[REPORT],
        classes=["read", "write"],
        durations=rig.agent.grants.choices,
        preselected=AgentGrants.PRESELECTED,
        conversation_id="c-1",
    )
    assert (offer.bypass, offer.extending, offer.reason, offer.evidence) == (None, None, None, None)
    assert offer.preselected in offer.durations
