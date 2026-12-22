"""How long the model thinks: the levels an agent offers, the person's pick, and the file the pick is kept in. TypeScript:
`test/reasoning.test.ts` ("the levels a profile offers"; the IndexedDB cases do not apply). .NET: `ReasoningTests.cs` (the
levels, the server's maximum and the store's file cases).

Added for the port: the file's bytes as .NET writes them and reads them, `reasoning_level_of`, `reasoning_record`, `cap`,
`offers`, `MemoryReasoningStore`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approval_store import MemoryApprovalStore
from fadenstack.agents.reasoning import (
    REASONING_LEVELS,
    FileReasoningStore,
    MemoryReasoningStore,
    ReasoningChoices,
    ReasoningLevel,
    ReasoningStore,
    parse_reasoning_level,
    reasoning_effort,
    reasoning_level_of,
    reasoning_record,
    reasoning_wire,
)
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.agents.store_support import lists_agents
from fadenstack.agents.transcript import EntryTypes
from fadenstack.agents.user_data import PrincipalIds, user_data_folder
from fadenstack.client.chat.types import ReasoningEffort
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeReply

from .agent_level_support import USERS, agent_for, efforts, gateway_with, kept_id, signed_in_as

AUTO, OFF, LOW, MEDIUM, HIGH = (
    ReasoningLevel.AUTO,
    ReasoningLevel.OFF,
    ReasoningLevel.LOW,
    ReasoningLevel.MEDIUM,
    ReasoningLevel.HIGH,
)
LADDER = (AUTO, OFF, LOW, MEDIUM, HIGH)


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def ui(reasoning: object) -> dict[str, object]:
    return {"reasoning": reasoning}


# -- the levels a profile offers (TypeScript, .NET: the levels and the server's maximum) -------------------------------------


def test_offers_all_five_and_no_maximum_without_a_setting() -> None:
    choices = ReasoningChoices.from_ui({})
    assert choices.levels == LADDER
    assert choices.max is None
    assert ReasoningChoices.EVERYTHING.levels == REASONING_LEVELS
    assert ReasoningChoices.from_ui(None).levels == LADDER


@pytest.mark.parametrize(
    ("maximum", "expected", "cap"),
    [
        ("none", (AUTO, OFF), ReasoningEffort.NONE),
        ("minimal", (AUTO, OFF), ReasoningEffort.NONE),  # the gateway's step between none and low caps at none
        ("low", (AUTO, OFF, LOW), ReasoningEffort.LOW),
        ("medium", (AUTO, OFF, LOW, MEDIUM), ReasoningEffort.MEDIUM),
        ("high", LADDER, ReasoningEffort.HIGH),
        ("xhigh", LADDER, ReasoningEffort.XHIGH),
        ("LOW", (AUTO, OFF, LOW), ReasoningEffort.LOW),
        (" Low ", (AUTO, OFF, LOW), ReasoningEffort.LOW),
    ],
)
def test_a_maximum_hides_the_levels_above_it_and_off_stays(
    maximum: str, expected: tuple[ReasoningLevel, ...], cap: ReasoningEffort
) -> None:
    choices = ReasoningChoices.from_ui(ui({"max": maximum}))
    assert choices.levels == expected
    assert choices.max == cap


def test_the_top_of_the_gateways_scale_sets_no_cap() -> None:
    choices = ReasoningChoices.from_ui(ui({"max": "max"}))
    assert (choices.levels, choices.max) == (LADDER, None)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "low",
        7,
        [],
        {"reasoning": 3},
        {"reasoning": {}},
        {"reasoning": {"max": 3}},
        {"reasoning": {"max": ""}},
        {"reasoning": {"max": "bogus"}},
        {"reasoning": {"max": "extreme"}},
        {"reasoning": {"max": None}},
        {"reasoning": []},
        {"reasoning": "high"},
        {"reasoning": [1, 2]},
        {"ui": None},
        {"reasoning": {"levels": ["none"], "default": "high"}},
    ],
)
def test_anything_unreadable_is_ignored_and_the_old_levels_and_default_do_nothing(value: object) -> None:
    choices = ReasoningChoices.from_ui(value)
    assert (choices.levels, choices.max) == (LADDER, None)


def test_a_dialect_with_no_thinking_switch_offers_no_level() -> None:
    choices = ReasoningChoices.from_ui(ui({"offered": False, "max": "low"}))
    assert choices is ReasoningChoices.NONE
    assert choices.levels == ()
    assert ReasoningChoices.from_ui(ui({"offered": True})).levels == LADDER


@pytest.mark.parametrize("when", ["lowest", "always"])
def test_a_model_that_thinks_when_off_changes_what_off_says_not_the_levels(when: str) -> None:
    plain = ReasoningChoices.from_ui(ui({"thinks_when_off": when}))
    assert (plain.levels, plain.max, plain.thinks_when_off) == (LADDER, None, when)
    capped = ReasoningChoices.from_ui(ui({"thinks_when_off": when, "max": "low"}))
    assert (capped.levels, capped.max, capped.thinks_when_off) == ((AUTO, OFF, LOW), ReasoningEffort.LOW, when)
    assert ReasoningChoices.from_ui(ui({"thinks_when_off": "never"})) is ReasoningChoices.EVERYTHING


def test_effort_levels_false_a_model_with_no_levels_offers_only_auto_and_off_and_keeps_the_note_on_off() -> None:
    choices = ReasoningChoices.from_ui(ui({"effort_levels": False, "thinks_when_off": "always"}))
    assert choices.levels == (AUTO, OFF)
    assert choices.max is None
    assert choices.thinks_when_off == "always"
    assert ReasoningChoices.from_ui(ui({"effort_levels": False, "max": "none"})).max == ReasoningEffort.NONE
    assert ReasoningChoices.from_ui(ui({"effort_levels": False, "max": "minimal"})).max == ReasoningEffort.NONE
    assert ReasoningChoices.from_ui(ui({"effort_levels": False, "max": "high"})).max is None
    assert len(ReasoningChoices.from_ui(ui({"effort_levels": True})).levels) == 5
    assert len(ReasoningChoices.from_ui(ui({"effort_levels": "no"})).levels) == 5


def test_the_levels_are_named_on_the_wire_and_parsed_back_off_as_none() -> None:
    assert [reasoning_wire(level) for level in REASONING_LEVELS] == ["auto", "none", "low", "medium", "high"]
    parsed = [parse_reasoning_level(name) for name in ["auto", "none", "off", "OFF", " High ", "bogus", 3, None]]
    assert parsed == [AUTO, OFF, OFF, OFF, HIGH, None, None, None]
    assert [reasoning_effort(level) for level in REASONING_LEVELS] == [
        None,
        ReasoningEffort.NONE,
        ReasoningEffort.LOW,
        ReasoningEffort.MEDIUM,
        ReasoningEffort.HIGH,
    ]


@pytest.mark.parametrize(
    ("effort", "level", "record"),
    [
        (None, AUTO, "auto"),
        (ReasoningEffort.NONE, OFF, "none"),
        (ReasoningEffort.MINIMAL, LOW, "minimal"),
        (ReasoningEffort.LOW, LOW, "low"),
        (ReasoningEffort.MEDIUM, MEDIUM, "medium"),
        (ReasoningEffort.HIGH, HIGH, "high"),
        (ReasoningEffort.XHIGH, HIGH, "xhigh"),
    ],
)
def test_an_apps_effort_comes_closest_to_a_level_and_a_turn_records_its_wire_value(
    effort: ReasoningEffort | None, level: ReasoningLevel, record: str
) -> None:
    assert reasoning_level_of(effort) is level
    assert reasoning_record(effort) == record


def test_a_request_is_lowered_to_the_maximum_and_a_level_is_offered_or_not() -> None:
    low = ReasoningChoices.from_ui(ui({"max": "low"}))
    assert low.cap(ReasoningEffort.HIGH) == ReasoningEffort.LOW
    assert low.cap(ReasoningEffort.XHIGH) == ReasoningEffort.LOW
    assert low.cap(ReasoningEffort.NONE) == ReasoningEffort.NONE
    assert low.cap(None) is None
    assert ReasoningChoices.EVERYTHING.cap(ReasoningEffort.XHIGH) == ReasoningEffort.XHIGH
    assert low.offers(LOW)
    assert not low.offers(HIGH)


# -- where the pick is kept ----------------------------------------------------------------------------------------------


def person_folder(tmp_path: Path, *user: str) -> Path:
    return Path(tmp_path, "root", "data", "users", *user, "preferences")


async def test_a_pick_is_kept_in_the_persons_file_and_survives_a_new_store(tmp_path: Path) -> None:
    folder = user_data_folder("preferences", PrincipalIds("t-1", "u-1"))
    await FileReasoningStore(folder).set("docs-assistant", HIGH)
    assert (person_folder(tmp_path, "u-1") / "reasoning.json").is_file()
    again = FileReasoningStore(folder)
    assert await again.get("docs-assistant") is HIGH
    assert await again.get("other") is None


async def test_another_person_on_the_device_does_not_get_it(tmp_path: Path) -> None:
    await FileReasoningStore(user_data_folder("preferences", PrincipalIds("t-1", "u-1"))).set("docs-assistant", HIGH)
    other = FileReasoningStore(user_data_folder("preferences", PrincipalIds("t-1", "u-2")))
    assert await other.get("docs-assistant") is None
    assert (person_folder(tmp_path, "u-1") / "reasoning.json").is_file()


async def test_without_a_principal_it_is_kept_in_the_shared_folder(tmp_path: Path) -> None:
    store = FileReasoningStore()
    await store.set("docs-assistant", LOW)
    assert Path(tmp_path, "root", "data", "preferences", "reasoning.json").is_file()  # noqa: ASYNC240
    assert await FileReasoningStore(user_data_folder("preferences", None)).get("docs-assistant") is LOW


async def test_each_agent_keeps_its_own_pick_and_another_agents_entry_is_not_touched(tmp_path: Path) -> None:
    folder = person_folder(tmp_path, "u-1")
    store = FileReasoningStore(folder)
    await store.set("docs-assistant", HIGH)
    file = folder / "reasoning.json"
    # Another agent's entry in the same file is not touched, nor read for this one.
    file.write_text(file.read_text().rstrip("}") + ',"other-agent":"none"}')
    again = FileReasoningStore(folder)
    assert await again.get("docs-assistant") is HIGH
    await again.set("docs-assistant", LOW)
    assert json.loads(file.read_text()) == {"docs-assistant": "low", "other-agent": "none"}
    assert await again.get("other-agent") is OFF
    assert sorted(await again.agents()) == ["docs-assistant", "other-agent"]


async def test_the_file_is_one_compact_object_of_the_agents_slug_and_the_wire_name(tmp_path: Path) -> None:
    store = FileReasoningStore(tmp_path / "preferences")
    await store.set("docs-assistant", HIGH)
    await store.set("mail", OFF)
    await store.set("zoë", AUTO)
    raw = (tmp_path / "preferences" / "reasoning.json").read_bytes()
    assert (
        raw == b'{"docs-assistant":"high","mail":"none","zo\\u00EB":"auto"}'
    )  # System.Text.Json's escaping; no BOM, no new line


async def test_forgetting_a_pick_removes_its_entry(tmp_path: Path) -> None:
    store = FileReasoningStore(tmp_path)
    await store.set("a", HIGH)
    await store.set("b", LOW)
    await store.set("a", None)
    assert (tmp_path / "reasoning.json").read_bytes() == b'{"b":"low"}'
    assert await store.get("a") is None
    await store.set("b", None)
    assert (tmp_path / "reasoning.json").read_bytes() == b"{}"
    assert await store.agents() == []


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        "",
        "null",
        "[]",
        '"high"',
        '{"docs-assistant":5}',
        '{"docs-assistant":"high","other":3}',  # one value that is not text spoils the file, as .NET reads it
        b"\xff\xfe".decode("latin-1"),
    ],
)
async def test_a_damaged_file_means_no_pick(tmp_path: Path, text: str) -> None:
    (tmp_path / "reasoning.json").write_text(text)
    store = FileReasoningStore(tmp_path)
    assert await store.get("docs-assistant") is None
    assert await store.agents() == []


async def test_a_pick_with_a_name_that_is_no_level_means_no_pick(tmp_path: Path) -> None:
    (tmp_path / "reasoning.json").write_text('{"docs-assistant":"loud","b":null,"c":"OFF","d":" high"}')
    store = FileReasoningStore(tmp_path)
    assert await store.get("docs-assistant") is None
    assert await store.get("b") is None
    assert await store.get("c") is OFF  # read as .NET's `Parse` reads: any case
    assert await store.get("d") is HIGH


async def test_a_file_dotnet_wrote_is_read_and_one_with_a_byte_order_mark_too(tmp_path: Path) -> None:
    (tmp_path / "reasoning.json").write_bytes(b'\xef\xbb\xbf{"docs-assistant":"medium"}')
    assert await FileReasoningStore(tmp_path).get("docs-assistant") is MEDIUM


async def test_a_pick_is_written_again_after_the_persons_data_was_deleted(tmp_path: Path) -> None:
    folder = person_folder(tmp_path, "u-1")
    store = FileReasoningStore(folder)
    await store.set("docs-assistant", HIGH)
    paths.delete_under_data(Path(tmp_path, "root", "data", "users", "u-1"))
    assert await store.get("docs-assistant") is None
    await store.set("docs-assistant", LOW)
    assert (folder / "reasoning.json").read_bytes() == b'{"docs-assistant":"low"}'


async def test_a_pick_that_cannot_be_written_holds_for_nothing_and_raises_nothing(tmp_path: Path) -> None:
    blocker = tmp_path / "blocked"
    blocker.write_text("a file where the folder should be")
    store = FileReasoningStore(blocker / "preferences")
    await store.set("docs-assistant", HIGH)  # the pick still holds for this run in .NET; it is just not remembered
    assert await store.get("docs-assistant") is None


async def test_the_memory_store_keeps_picks_for_the_run() -> None:
    store: ReasoningStore = MemoryReasoningStore()
    assert await store.get("docs") is None
    await store.set("docs", MEDIUM)
    await store.set("mail", OFF)
    assert await store.get("docs") is MEDIUM
    assert lists_agents(store) is True
    assert await store.agents() == ["docs", "mail"]
    await store.set("docs", None)
    assert await store.get("docs") is None
    assert await store.agents() == ["mail"]


# -- the agent's level (TypeScript: "the agent's level"; its IndexedDB is the person's preferences file) ------------------------


def ui_of(reasoning: object) -> dict[str, object]:
    return {"ui": {"reasoning": reasoning}}


def preferences_of(_tmp_path: Path, user: str = "user-1") -> Path:
    """The agent's person: their folder of the fake gateway's server (`users/s.<key>.<id>`)."""
    return Path(paths.user_folder(kept_id(user)), "preferences")


async def test_is_auto_with_nothing_set_and_the_apps_setting_beats_auto() -> None:
    plain = await agent_for(gateway_with())
    await plain.start()
    assert (plain.reasoning, plain.reasoning_choice) == (AUTO, None)
    app = await agent_for(gateway_with(), "anna@example.com", lambda b: b.use_reasoning(ReasoningEffort.MEDIUM))
    await app.start()
    assert app.reasoning is MEDIUM


async def test_the_persons_pick_beats_the_apps_setting_and_forgetting_it_goes_back() -> None:
    agent = await agent_for(gateway_with(), "anna@example.com", lambda b: b.use_reasoning(ReasoningEffort.HIGH))
    assert await agent.set_reasoning(LOW) is LOW
    assert agent.reasoning_choice is LOW
    assert await agent.set_reasoning(AUTO) is AUTO
    assert await agent.set_reasoning(None) is HIGH
    await agent.dispose()


async def test_does_not_take_a_pick_above_the_maximum() -> None:
    agent = await agent_for(gateway_with(ui_of({"max": "low"})))
    assert await agent.set_reasoning(HIGH) is AUTO
    assert agent.reasoning_choice is None
    await agent.dispose()


async def test_lowers_the_apps_setting_to_the_maximum_and_auto_means_the_maximum() -> None:
    gateway = gateway_with(ui_of({"max": "medium"}))
    app = await agent_for(gateway, "anna@example.com", lambda b: b.use_reasoning(ReasoningEffort.HIGH))
    await app.start()
    assert app.reasoning is MEDIUM
    auto = await agent_for(gateway)
    session = await auto.start_session()
    assert session.reasoning is AUTO
    await session.send("Hi")
    assert efforts(gateway) == ["medium"]


async def test_a_session_set_to_auto_itself_sends_the_maximum_and_a_level_above_it_the_maximum_too() -> None:
    gateway = gateway_with(ui_of({"max": "medium"}))
    agent = await agent_for(gateway)
    session = await agent.start_session()
    session.reasoning = AUTO
    await session.send("One")
    session.reasoning = HIGH
    assert session.reasoning is MEDIUM  # above the maximum: shows it
    await session.send("Two")
    assert efforts(gateway) == ["medium", "medium"]


async def test_shows_and_sends_the_maximum_for_a_stored_pick_above_a_lowered_maximum_which_is_kept_as_it_was_picked() -> None:
    first = await agent_for(gateway_with())
    await first.set_reasoning(HIGH)
    await first.dispose()
    gateway = gateway_with(ui_of({"max": "low"}))
    later = await agent_for(gateway)
    await later.start()
    assert (later.reasoning_choice, later.reasoning) == (HIGH, LOW)
    session = await later.start_session()
    assert session.reasoning is LOW
    await session.send("Hi")
    assert efforts(gateway) == ["low"]


async def test_off_always_goes_out_as_none_even_with_a_maximum() -> None:
    gateway = gateway_with(ui_of({"max": "low"}))
    agent = await agent_for(gateway)
    await agent.set_reasoning(OFF)
    await (await agent.start_session()).send("Hi")
    assert efforts(gateway) == ["none"]


async def test_auto_sends_no_field() -> None:
    gateway = gateway_with()
    agent = await agent_for(gateway)
    await (await agent.start_session()).send("Hi")
    assert "reasoning_effort" not in gateway.model_calls[0].body


@pytest.mark.parametrize(("level", "wire"), [(OFF, "none"), (LOW, "low"), (MEDIUM, "medium"), (HIGH, "high")])
async def test_a_level_goes_out_as_its_wire_name(level: ReasoningLevel, wire: str) -> None:
    gateway = gateway_with()
    agent = await agent_for(gateway)
    session = await agent.start_session()
    session.reasoning = level
    await session.send("Hi")
    assert efforts(gateway) == [wire]


async def test_the_apps_extra_high_goes_out_as_it_was_set() -> None:
    gateway = gateway_with()
    agent = await agent_for(gateway, "anna@example.com", lambda b: b.use_reasoning(ReasoningEffort.XHIGH))
    await (await agent.start_session()).send("Hi")
    assert efforts(gateway) == ["xhigh"]


async def test_a_new_session_starts_from_the_pick_and_a_change_applies_from_the_next_message() -> None:
    gateway = gateway_with()
    agent = await agent_for(gateway)
    await agent.set_reasoning(HIGH)
    session = await agent.start_session()
    assert session.reasoning is HIGH
    await session.send("First")
    await agent.set_reasoning(OFF)
    session.reasoning = OFF
    await session.send("Second")
    assert efforts(gateway) == ["high", "none"]


async def test_a_session_that_follows_the_agent_picks_up_a_change_at_its_next_message() -> None:
    gateway = gateway_with()
    agent = await agent_for(gateway)
    session = await agent.start_session()
    await session.send("First")
    await agent.set_reasoning(LOW)
    await session.send("Second")
    assert efforts(gateway) == [None, "low"]


async def test_the_turn_start_entry_records_the_effort_and_no_client_event_carries_it() -> None:
    gateway = gateway_with()
    agent = await agent_for(gateway)
    session = await agent.start_session()
    session.reasoning = MEDIUM
    await session.send("Hi")
    await agent.flush()
    start = next(e for e in session.transcript if e.type == EntryTypes.TURN_START)
    assert start.data["reasoning_effort"] == "medium"
    assert "reasoning" not in json.dumps(gateway.reported)


async def test_the_pick_survives_a_new_agent_instance_in_the_persons_own_folder(tmp_path: Path) -> None:
    gateway = gateway_with()
    first = await agent_for(gateway)
    await first.set_reasoning(HIGH)
    await first.dispose()
    assert (preferences_of(tmp_path) / "reasoning.json").is_file()
    second = await agent_for(gateway)
    await second.start()
    assert second.reasoning_choice is HIGH
    assert (await second.start_session()).reasoning is HIGH


async def test_another_person_on_the_device_does_not_get_the_pick() -> None:
    gateway = gateway_with()
    anna = await agent_for(gateway, "anna@example.com")
    await anna.set_reasoning(HIGH)
    await anna.dispose()
    ben = await agent_for(gateway, "ben@example.com")
    await ben.start()
    assert ben.reasoning_choice is None


async def test_each_agent_keeps_its_own_pick_of_the_person() -> None:
    two = FakeGateway(
        users=USERS,
        principal=True,
        agents=[FakeAgent(slug="docs"), FakeAgent(slug="mail")],
        model=lambda _r: FakeReply(text="Hello."),
    )
    docs = await agent_for(two)
    await docs.set_reasoning(LOW)
    client = await signed_in_as(two, "anna@example.com", "mail")
    mail = FadenstackAgent.create_builder().use_client(client).use_session_store(MemorySessionStore()).build()
    await mail.start()
    assert mail.reasoning_choice is None
    await mail.set_reasoning(HIGH)
    await docs.dispose()
    again = await agent_for(two)
    await again.start()
    assert again.reasoning_choice is LOW


async def test_a_damaged_file_means_no_pick_for_the_agent(tmp_path: Path) -> None:
    gateway = gateway_with()
    first = await agent_for(gateway)
    await first.set_reasoning(HIGH)
    await first.dispose()
    (preferences_of(tmp_path) / "reasoning.json").write_text('{"docs":"loud"}', encoding="utf-8")
    second = await agent_for(gateway)
    await second.start()
    assert second.reasoning_choice is None


async def test_a_host_that_keeps_both_stores_itself_keeps_the_pick_for_the_run_only_its_own_reasoning_store_is_used(
    tmp_path: Path,
) -> None:
    gateway = gateway_with()
    store = MemoryReasoningStore()
    agent = await agent_for(gateway, "anna@example.com", lambda b: b.use_reasoning_store(store))
    await agent.set_reasoning(MEDIUM)
    assert await store.get("docs") is MEDIUM
    other = await agent_for(gateway, "anna@example.com", lambda b: b.use_approval_store(MemoryApprovalStore()))
    await other.set_reasoning(LOW)
    assert not (preferences_of(tmp_path) / "reasoning.json").exists()
