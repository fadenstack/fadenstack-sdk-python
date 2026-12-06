"""How long the model thinks: the levels an agent offers, the person's pick, and the file the pick is kept in. TypeScript:
`test/reasoning.test.ts` ("the levels a profile offers"; the IndexedDB cases do not apply). .NET: `ReasoningTests.cs` (the
levels, the server's maximum and the store's file cases).

Not yet ported: every case that runs an agent (`The_agent_reads_the_maximum_from_its_profile_ui`, the precedence cases from
`With_nothing_set_the_level_is_auto` to `Forgetting_the_choice_goes_back_to_the_apps_setting`, what a request carries from
`Auto_sends_no_field` to `The_turn_start_entry_records_the_effort_and_no_client_event_carries_it`, and the ones of "kept per
person and per agent" that start an agent: `The_choice_survives_a_new_agent_instance`,
`Another_person_on_the_device_does_not_get_it`,
`Each_agent_keeps_its_own_choice`, `Without_a_principal_it_is_kept_in_the_shared_folder`, `A_damaged_file_means_no_choice`,
`Deleting_the_persons_data_takes_the_choice_along`) need the agent and its session; the store's side of each is tested here.

Added for the port: the file's bytes as .NET writes them and reads them, `reasoning_level_of`, `reasoning_record`, `cap`,
`offers`, `MemoryReasoningStore`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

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
from fadenstack.agents.store_support import lists_agents
from fadenstack.agents.user_data import PrincipalIds, user_data_folder
from fadenstack.client.chat.types import ReasoningEffort
from fadenstack.client.storage import paths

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
