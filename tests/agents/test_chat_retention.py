"""How long old chats are kept: the person's choice, who decides, and the file the choice is kept in. TypeScript:
`test/chatRetention.test.ts` (the limits' bounds; the IndexedDB cases do not apply). .NET: `ChatRetentionTests.cs` (the choice's
bounds, the stored choice and its file).

Not yet ported: the cases that run an agent (`Standalone_defaults_to_on_with_90_days_and_50_chats`,
`The_apps_limits_give_the_default`, `Pruning_runs_at_start_and_keeps_the_newest_fifty_not_older_than_ninety_days`,
`An_idle_profile_ages_out_at_start`, `Off_keeps_everything_at_start_and_when_a_chat_is_created`,
`A_change_persists_for_the_person_and_survives_a_new_agent`, `Turning_it_on_prunes_at_once`, `Lowering_a_limit_prunes_at_once`,
`The_chat_that_is_open_is_never_deleted`, `A_new_chat_counts_among_the_chats_kept`, the governed cases
`Governed_ignores_the_persons_choice_and_follows_the_stricter_server_limit`,
`Governed_takes_the_apps_limit_when_it_is_stricter_and_says_when_the_server_sets_none` and
`A_governed_agent_follows_its_server_not_the_policy`, `One_persons_choice_is_not_anothers` as an agent start,
`The_export_and_the_deletion_include_the_choice`) need the agent, its session store and the export; the store's and the
file store's side of each is tested here. The machine policy cases
(`The_machine_policy_fixes_it_and_the_persons_choice_cannot_change_it`, `The_machine_policy_can_turn_pruning_off`,
`The_policy_entry_reads_with_defaults_and_warns_about_what_it_does_not_understand`) need the machine policy, which is not ported.
The pruning itself is tested in `test_file_session_store.py`.

Added for the port: the file's bytes as .NET writes them and reads them, `chat_retention_choice`, `chat_retention_from_app`,
`chat_retention_choice_of`, `chat_retention_state`, `retention_limits`, `is_valid_retention_days`, `is_valid_retention_chats` and
`MemoryChatRetentionStore`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents.chat_retention import (
    CHAT_RETENTION_LIMITS,
    DEFAULT_CHAT_RETENTION,
    ChatRetentionChoice,
    ChatRetentionControl,
    ChatRetentionState,
    ChatRetentionStore,
    FileChatRetentionStore,
    MemoryChatRetentionStore,
    chat_retention_choice,
    chat_retention_choice_of,
    chat_retention_from_app,
    chat_retention_state,
    is_valid_retention_chats,
    is_valid_retention_days,
    retention_limits,
)
from fadenstack.agents.session_store import SessionRetention
from fadenstack.agents.user_data import PrincipalIds, user_data_folder
from fadenstack.client.storage import paths


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


# -- the choice and its bounds (TypeScript, .NET: Invalid_limits_are_refused) ----------------------------------------------


def test_the_limits_are_whole_numbers_within_their_bounds() -> None:
    assert (CHAT_RETENTION_LIMITS.min_days, CHAT_RETENTION_LIMITS.max_days) == (1, 3650)
    assert (CHAT_RETENTION_LIMITS.min_chats, CHAT_RETENTION_LIMITS.max_chats) == (1, 10000)


def test_on_ninety_days_fifty_chats_is_the_default() -> None:
    assert ChatRetentionChoice(True, 90, 50) == DEFAULT_CHAT_RETENTION
    assert ChatRetentionChoice() == DEFAULT_CHAT_RETENTION
    assert chat_retention_choice() == DEFAULT_CHAT_RETENTION


@pytest.mark.parametrize(
    ("days", "chats"),
    [(0, 50), (3651, 50), (90, 0), (90, 10_001), (-1, -1), (1.5, 50), (90, 2.5), (float("nan"), 50), (True, 50), ("90", 50)],
)
def test_invalid_limits_are_refused(days: object, chats: object) -> None:
    for auto in (True, False):  # also when automatic deletion is off: the limits are kept for later
        with pytest.raises(ValueError, match=r"whole numbers"):
            ChatRetentionChoice(auto, days, chats)  # pyright: ignore[reportArgumentType]


def test_the_refusal_names_the_bounds() -> None:
    with pytest.raises(ValueError, match=r"The days must be whole numbers from 1 to 3650\."):
        chat_retention_choice(max_age_days=0)
    with pytest.raises(ValueError, match=r"The chats must be whole numbers from 1 to 10000\."):
        chat_retention_choice(max_sessions=10_001)


@pytest.mark.parametrize(("days", "chats"), [(1, 1), (3650, 10000)])
def test_the_bounds_themselves_are_allowed(days: int, chats: int) -> None:
    assert ChatRetentionChoice(True, days, chats).max_sessions == chats
    assert chat_retention_choice(max_age_days=1, max_sessions=1) == ChatRetentionChoice(True, 1, 1)
    assert chat_retention_choice(max_age_days=3650, max_sessions=10_000).max_sessions == 10_000


def test_a_missing_auto_delete_is_true_and_a_given_one_is_kept() -> None:
    assert chat_retention_choice(max_age_days=7).auto_delete is True
    assert chat_retention_choice(auto_delete=False, max_age_days=7, max_sessions=9) == ChatRetentionChoice(False, 7, 9)


def test_the_validators_take_whole_numbers_within_the_bounds_only() -> None:
    assert [is_valid_retention_days(d) for d in (0, 1, 3650, 3651, 1.5, 90.0, True, "9", None)] == [
        False, True, True, False, False, True, False, False, False,
    ]  # fmt: skip
    assert [is_valid_retention_chats(c) for c in (0, 1, 10000, 10001, 2.5, 5.0, False, "5", None)] == [
        False, True, True, False, False, True, False, False, False,
    ]  # fmt: skip


def test_the_apps_limits_become_a_choice_that_is_on_within_the_bounds() -> None:
    assert chat_retention_from_app(SessionRetention(max_sessions=20, max_age_days=30)) == ChatRetentionChoice(True, 30, 20)
    assert chat_retention_from_app(SessionRetention(max_sessions=0, max_age_days=100_000)) == ChatRetentionChoice(True, 3650, 1)
    assert chat_retention_from_app(SessionRetention(max_sessions=99_999, max_age_days=-5)) == ChatRetentionChoice(True, 1, 10_000)


# -- the state -----------------------------------------------------------------------------------------------------------


def test_only_the_person_can_change_it() -> None:
    assert chat_retention_state(ChatRetentionControl.PERSON, True, 90, 50).can_change
    assert not chat_retention_state(ChatRetentionControl.ORGANISATION, True, 90, 3, True).can_change
    assert not chat_retention_state(ChatRetentionControl.MACHINE_POLICY, True, 30, 4).can_change
    assert [c.value for c in ChatRetentionControl] == ["person", "organisation", "machinePolicy"]


def test_a_state_is_a_value_that_compares_by_what_it_says() -> None:
    state = chat_retention_state(ChatRetentionControl.ORGANISATION, True, 90, 3, organisation_sets_limit=True)
    assert state == ChatRetentionState(ChatRetentionControl.ORGANISATION, True, 90, 3, organisation_sets_limit=True)
    assert state != ChatRetentionState(ChatRetentionControl.ORGANISATION, True, 90, 3)
    assert ChatRetentionState(ChatRetentionControl.PERSON, True, 90, 50) == chat_retention_state(
        ChatRetentionControl.PERSON, True, 90, 50
    )


def test_a_state_as_a_choice_is_brought_within_the_bounds() -> None:
    state = ChatRetentionState(ChatRetentionControl.ORGANISATION, True, 100_000, 0, organisation_sets_limit=True)
    assert chat_retention_choice_of(state) == ChatRetentionChoice(True, 3650, 1)
    assert chat_retention_choice_of(ChatRetentionState(ChatRetentionControl.PERSON, False, 7, 9)) == ChatRetentionChoice(
        False, 7, 9
    )


def test_the_limits_to_apply_are_none_when_automatic_deletion_is_off() -> None:
    assert retention_limits(ChatRetentionState(ChatRetentionControl.PERSON, True, 30, 20)) == SessionRetention(20, 30)
    assert retention_limits(ChatRetentionState(ChatRetentionControl.PERSON, False, 30, 20)) is None
    assert retention_limits(ChatRetentionChoice(True, 14, 20)) == SessionRetention(max_sessions=20, max_age_days=14)
    assert retention_limits(ChatRetentionChoice(False, 14, 20)) is None


# -- where the choice is kept (the stored-choice cases of .NET) ------------------------------------------------------------


def person_folder(tmp_path: Path, user: str) -> Path:
    return Path(tmp_path, "root", "data", "users", user, "preferences")


def write_choice(tmp_path: Path, user: str, text: str) -> Path:
    folder = person_folder(tmp_path, user)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "retention.json").write_bytes(text.encode("utf-8"))
    return folder


async def test_a_choice_is_kept_in_the_persons_file_and_read_by_a_new_store(tmp_path: Path) -> None:
    folder = user_data_folder("preferences", PrincipalIds("t-1", "standalone"))
    assert await FileChatRetentionStore(folder).get() is None
    await FileChatRetentionStore(folder).set(ChatRetentionChoice(False, 7, 9))
    assert (person_folder(tmp_path, "standalone") / "retention.json").is_file()
    assert await FileChatRetentionStore(folder).get() == ChatRetentionChoice(False, 7, 9)


async def test_the_file_is_one_compact_object_in_the_order_dotnet_writes_it(tmp_path: Path) -> None:
    store = FileChatRetentionStore(tmp_path)
    await store.set(ChatRetentionChoice(True, 14, 20))
    assert (tmp_path / "retention.json").read_bytes() == b'{"autoDelete":true,"maxAgeDays":14,"maxSessions":20}'
    await store.set(ChatRetentionChoice(False, 3650, 10_000))
    assert (tmp_path / "retention.json").read_bytes() == b'{"autoDelete":false,"maxAgeDays":3650,"maxSessions":10000}'
    assert json.loads((tmp_path / "retention.json").read_text()) == {
        "autoDelete": False,
        "maxAgeDays": 3650,
        "maxSessions": 10000,
    }


async def test_by_default_the_choice_is_in_the_shared_preferences_folder(tmp_path: Path) -> None:
    await FileChatRetentionStore().set(ChatRetentionChoice(True, 5, 5))
    assert Path(tmp_path, "root", "data", "preferences", "retention.json").is_file()  # noqa: ASYNC240


@pytest.mark.parametrize(
    "text",
    [
        '{"autoDelete":false,"maxAgeDays":0,"maxSessions":5}',
        '{"autoDelete":false,"maxAgeDays":10,"maxSessions":99999}',
        '{"autoDelete":"no","maxAgeDays":10,"maxSessions":5}',
        '{"autoDelete":false}',
        "not json",
        "",
        "null",
        "[]",
        '{"autoDelete":false,"maxAgeDays":10.0,"maxSessions":5}',  # not a whole number as written: .NET's `TryGetInt32` refuses
        '{"autoDelete":false,"maxAgeDays":1e1,"maxSessions":5}',
        '{"autoDelete":false,"maxAgeDays":"10","maxSessions":5}',
        '{"autoDelete":0,"maxAgeDays":10,"maxSessions":5}',
        '{"AutoDelete":false,"MaxAgeDays":10,"MaxSessions":5}',  # `TryGetProperty` matches the names exactly
        '{"autoDelete":false,"maxAgeDays":NaN,"maxSessions":5}',
    ],
)
async def test_a_damaged_stored_choice_counts_as_none(tmp_path: Path, text: str) -> None:
    folder = write_choice(tmp_path, "standalone", text)
    assert await FileChatRetentionStore(folder).get() is None


async def test_a_choice_dotnet_wrote_is_read_with_its_extra_members_and_a_byte_order_mark(tmp_path: Path) -> None:
    folder = write_choice(tmp_path, "u-1", chr(0xFEFF) + '{"autoDelete":false,"maxAgeDays":3650,"maxSessions":10000,"later":1}')
    assert await FileChatRetentionStore(folder).get() == ChatRetentionChoice(False, 3650, 10_000)


async def test_one_persons_choice_is_not_anothers(tmp_path: Path) -> None:
    await FileChatRetentionStore(user_data_folder("preferences", PrincipalIds("t-1", "standalone"))).set(
        ChatRetentionChoice(False, 5, 5)
    )
    governed = FileChatRetentionStore(user_data_folder("preferences", PrincipalIds("t-1", "u-1")))
    assert await governed.get() is None
    assert not (person_folder(tmp_path, "u-1") / "retention.json").exists()
    assert (person_folder(tmp_path, "standalone") / "retention.json").is_file()


async def test_the_choice_is_written_again_after_the_persons_data_was_deleted(tmp_path: Path) -> None:
    folder = person_folder(tmp_path, "u-1")
    store = FileChatRetentionStore(folder)
    await store.set(ChatRetentionChoice(True, 14, 20))
    paths.delete_under_data(Path(tmp_path, "root", "data", "users", "u-1"))
    assert await store.get() is None
    await store.set(ChatRetentionChoice(True, 15, 21))
    assert await store.get() == ChatRetentionChoice(True, 15, 21)


async def test_a_choice_that_cannot_be_written_raises_nothing(tmp_path: Path) -> None:
    blocker = tmp_path / "blocked"
    blocker.write_text("a file where the folder should be")
    store = FileChatRetentionStore(blocker / "preferences")
    await store.set(ChatRetentionChoice(True, 14, 20))
    assert await store.get() is None


async def test_the_memory_store_keeps_the_choice_for_the_run() -> None:
    store: ChatRetentionStore = MemoryChatRetentionStore()
    assert await store.get() is None
    await store.set(ChatRetentionChoice(False, 7, 9))
    assert await store.get() == ChatRetentionChoice(False, 7, 9)
