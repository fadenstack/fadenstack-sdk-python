"""How long old chats are kept: the person's choice, who decides, and the file the choice is kept in. TypeScript:
`test/chatRetention.test.ts` (the choice and its file; the agent's cases at the end, on the person's files). .NET:
`ChatRetentionTests.cs` (the choice's bounds, the stored choice and its file).

Not portable: "an earlier database (version 1, thinking level only) gets the new store" (an IndexedDB schema upgrade: the choice
and the thinking level are two files here, which `test_the_thinking_level_and_the_retention_share_the_preferences_folder`
checks). The cases "refuses the limits", "allows the bounds themselves" and "a damaged stored choice counts as none" are the first
half of this file, on the choice and the file store.

Added for the port: the file's bytes as .NET writes them and reads them, `chat_retention_choice`, `chat_retention_from_app`,
`chat_retention_choice_of`, `chat_retention_state`, `retention_limits`, `is_valid_retention_days`, `is_valid_retention_chats` and
`MemoryChatRetentionStore`.
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.builder import AgentBuilder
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
from fadenstack.agents.file_session_store import FileSessionStore
from fadenstack.agents.machine_policy import MachinePolicy
from fadenstack.agents.my_data import DataScope, MyDataOptions
from fadenstack.agents.reasoning import ReasoningLevel
from fadenstack.agents.session_store import SessionRetention
from fadenstack.agents.transcript import EntryTypes, TranscriptEntry
from fadenstack.agents.user_data import PrincipalIds, user_data_folder
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeReply

from .agent_level_support import SLUG, USERS, agent_for, file_exists, kept_id, standalone_agent
from .my_data_support import PROTECTOR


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


# -- the agent (TypeScript: "chat retention"; the IndexedDB databases are the person's files) --------------------------------

DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
STANDALONE = "standalone"
GOVERNED = kept_id("user-1")


def seed_folder(user: str) -> str:
    return os.path.join(paths.user(user), "sessions")


async def seed(user: str, agent: str, count: int, age: timedelta, step: timedelta = timedelta(minutes=1)) -> list[str]:
    """Saves `count` chats of `agent` in the person's own sessions folder; chat i is `age + i * step` old, newest first. A
    chat's age is its file's time. Returns the ids."""
    store = FileSessionStore(seed_folder(user), PROTECTOR, SessionRetention(max_sessions=100_000, max_age_days=100_000))
    ids: list[str] = []
    for i in range(count):
        session_id = f"c{i:03d}"
        moment = datetime.now(UTC) - age - i * step
        await store.append(
            agent,
            session_id,
            TranscriptEntry(
                id=f"e-{session_id}",
                parent_id=None,
                timestamp=moment.isoformat(),
                type=EntryTypes.SESSION_START,
                turn_id=None,
                status=None,
                data={},
            ),
        )
        file = os.path.join(seed_folder(user), agent, f"{session_id}.jsonl")
        os.utime(file, (moment.timestamp(), moment.timestamp()))
        ids.append(session_id)
    return ids


def preferences_of(user: str) -> str:
    return os.path.join(paths.user(user), "preferences")


async def kept(agent: FadenstackAgent) -> list[str]:
    return sorted(s.id for s in await agent.list_sessions())


async def governed(
    local_retention: object = None, configure: Callable[[AgentBuilder], AgentBuilder] | None = None
) -> FadenstackAgent:
    options = {} if local_retention is None else {"local_retention": local_retention}
    gateway = FakeGateway(
        users=USERS,
        principal=True,
        model=lambda _r: FakeReply(text="Hello."),
        agents=[FakeAgent(slug="docs", **options)],  # type: ignore[arg-type]
    )

    def with_protector(builder: AgentBuilder) -> AgentBuilder:
        builder.use_secret_protector(PROTECTOR)
        return configure(builder) if configure is not None else builder

    return await agent_for(gateway, "anna@example.com", with_protector, memory_sessions=False)


def shape(state: ChatRetentionState) -> tuple[object, ...]:
    return (
        state.control,
        state.auto_delete,
        state.max_age_days,
        state.max_sessions,
        state.organisation_sets_limit,
        state.can_change,
    )


# -- standalone: the person chooses


async def test_defaults_to_on_90_days_50_chats_or_the_apps_limits() -> None:
    agent = standalone_agent()
    await agent.start()
    assert shape(agent.chat_retention) == (ChatRetentionControl.PERSON, True, 90, 50, False, True)
    app = standalone_agent(configure=lambda b: b.use_session_retention(SessionRetention(max_sessions=20, max_age_days=30)))
    await app.start()
    state = app.chat_retention
    assert [state.auto_delete, state.max_age_days, state.max_sessions] == [True, 30, 20]
    await agent.dispose()
    await app.dispose()


async def test_prunes_at_start_the_newest_50_none_older_than_90_days() -> None:
    await seed(STANDALONE, SLUG, 60, HOUR)
    await seed(STANDALONE, "old-agent-chat", 0, timedelta())
    agent = standalone_agent()
    await agent.start()
    ids = await kept(agent)
    assert len(ids) == 50
    assert "c049" in ids
    assert "c050" not in ids
    await agent.dispose()


async def test_lets_an_idle_profile_age_out_at_start() -> None:
    await seed(STANDALONE, SLUG, 3, 120 * DAY)
    agent = standalone_agent()
    await agent.start()
    assert await kept(agent) == []
    await agent.dispose()


async def test_off_keeps_everything_at_start_and_when_a_chat_is_created() -> None:
    await FileChatRetentionStore(preferences_of(STANDALONE)).set(
        chat_retention_choice(auto_delete=False, max_age_days=30, max_sessions=5)
    )
    await seed(STANDALONE, SLUG, 12, 200 * DAY)
    agent = standalone_agent()
    await agent.start()
    assert agent.chat_retention.auto_delete is False
    assert len(await kept(agent)) == 12
    await (await agent.start_session()).send("Hi")
    await agent.start_session()
    assert len(await agent.list_sessions()) >= 12
    ids = await kept(agent)
    assert "c000" in ids
    assert "c011" in ids
    await agent.dispose()


async def test_keeps_the_persons_change_per_person_and_a_new_agent_reads_it() -> None:
    first = standalone_agent()
    state = await first.set_chat_retention(ChatRetentionChoice(auto_delete=False, max_age_days=7, max_sessions=9))
    assert shape(state)[:4] == (ChatRetentionControl.PERSON, False, 7, 9)
    await first.dispose()
    assert file_exists(os.path.join(preferences_of(STANDALONE), "retention.json"))

    second = standalone_agent()
    await second.start()
    state = second.chat_retention
    assert [state.auto_delete, state.max_age_days, state.max_sessions] == [False, 7, 9]
    await second.dispose()

    # A governed person's folder is another one: nothing of it is there.
    assert await FileChatRetentionStore(preferences_of(GOVERNED)).get() is None


async def test_the_thinking_level_and_the_retention_share_the_preferences_folder_without_disturbing_each_other() -> None:
    agent = standalone_agent()
    await agent.set_chat_retention(ChatRetentionChoice(auto_delete=True, max_age_days=10, max_sessions=10))
    await agent.set_reasoning(ReasoningLevel.LOW)
    await agent.dispose()
    again = standalone_agent()
    await again.start()
    assert [again.reasoning_choice, again.chat_retention.max_age_days] == [ReasoningLevel.LOW, 10]
    await again.dispose()


async def test_turning_it_on_prunes_at_once() -> None:
    await FileChatRetentionStore(preferences_of(STANDALONE)).set(chat_retention_choice(auto_delete=False))
    await seed(STANDALONE, SLUG, 10, HOUR)
    agent = standalone_agent()
    await agent.start()
    assert len(await kept(agent)) == 10
    await agent.set_chat_retention(ChatRetentionChoice(auto_delete=True, max_age_days=90, max_sessions=4))
    assert await kept(agent) == ["c000", "c001", "c002", "c003"]
    await agent.dispose()


async def test_lowering_a_limit_prunes_at_once() -> None:
    await seed(STANDALONE, SLUG, 6, 10 * DAY)
    agent = standalone_agent()
    await agent.start()
    assert len(await kept(agent)) == 6
    await agent.set_chat_retention(ChatRetentionChoice(auto_delete=True, max_age_days=5, max_sessions=50))
    assert await kept(agent) == []
    await agent.dispose()


async def test_never_deletes_the_chat_that_is_open() -> None:
    await FileChatRetentionStore(preferences_of(STANDALONE)).set(chat_retention_choice(auto_delete=False))
    ids = await seed(STANDALONE, SLUG, 5, 200 * DAY)
    agent = standalone_agent()
    await agent.start()
    opened = await agent.open_session(ids[2])
    await agent.set_chat_retention(ChatRetentionChoice(auto_delete=True, max_age_days=30, max_sessions=1))
    assert await kept(agent) == [opened.id]
    await agent.dispose()


async def test_counts_a_new_chat_among_the_chats_kept() -> None:
    await FileChatRetentionStore(preferences_of(STANDALONE)).set(chat_retention_choice(max_sessions=3))
    await seed(STANDALONE, SLUG, 3, HOUR)
    agent = standalone_agent()
    await agent.start()
    created = await agent.start_session()
    ids = await kept(agent)
    assert len(ids) == 3
    assert created.id in ids
    await agent.dispose()


# -- governed: the server decides


async def test_governed_ignores_the_persons_choice_and_follows_the_stricter_server_limit() -> None:
    await FileChatRetentionStore(preferences_of(GOVERNED)).set(
        chat_retention_choice(auto_delete=False, max_age_days=3650, max_sessions=10_000)
    )
    await seed(GOVERNED, "docs", 8, HOUR)
    agent = await governed({"max_sessions": 3})
    await agent.start()
    assert shape(agent.chat_retention) == (ChatRetentionControl.ORGANISATION, True, 90, 3, True, False)
    assert len(await kept(agent)) == 3
    after = await agent.set_chat_retention(ChatRetentionChoice(auto_delete=False, max_age_days=1, max_sessions=1))
    assert after == agent.chat_retention
    stored = await FileChatRetentionStore(preferences_of(GOVERNED)).get()
    assert stored is not None
    assert (stored.auto_delete, stored.max_age_days) == (False, 3650)  # untouched
    assert len(await kept(agent)) == 3
    await agent.dispose()


async def test_governed_takes_the_apps_limit_when_it_is_stricter_and_says_when_the_server_sets_none() -> None:
    def app_limits(builder: AgentBuilder) -> AgentBuilder:
        return builder.use_session_retention(SessionRetention(max_sessions=10, max_age_days=20))

    plain = await governed(None, app_limits)
    await plain.start()
    state = plain.chat_retention
    assert (state.control, state.max_age_days, state.max_sessions, state.organisation_sets_limit) == (
        ChatRetentionControl.ORGANISATION,
        20,
        10,
        False,
    )
    stricter = await governed({"max_sessions": 50, "max_age_days": 7}, app_limits)
    await stricter.start()
    assert [stricter.chat_retention.max_age_days, stricter.chat_retention.max_sessions] == [7, 10]
    await plain.dispose()
    await stricter.dispose()


# -- the machine policy


def fixed(text: str) -> MachinePolicy:
    return MachinePolicy.from_json('{"chatRetention":' + text + "}")


async def test_the_machine_policy_fixes_it_and_the_persons_choice_cannot_change_it() -> None:
    await FileChatRetentionStore(preferences_of(STANDALONE)).set(chat_retention_choice(auto_delete=False))
    await seed(STANDALONE, SLUG, 6, HOUR)
    agent = standalone_agent(fixed('{"autoDelete":true,"maxAgeDays":30,"maxSessions":4}'))
    await agent.start()
    assert shape(agent.chat_retention) == (ChatRetentionControl.MACHINE_POLICY, True, 30, 4, False, False)
    assert len(await kept(agent)) == 4
    await agent.set_chat_retention(ChatRetentionChoice(auto_delete=True, max_age_days=90, max_sessions=50))
    assert agent.chat_retention.max_sessions == 4
    stored = await FileChatRetentionStore(preferences_of(STANDALONE)).get()
    assert stored is not None
    assert stored.auto_delete is False
    await agent.dispose()


async def test_the_machine_policy_can_turn_pruning_off() -> None:
    await seed(STANDALONE, SLUG, 6, 400 * DAY)
    agent = standalone_agent(fixed('{"autoDelete":false}'))
    await agent.start()
    assert len(await kept(agent)) == 6
    await agent.dispose()


def test_the_policy_entry_reads_with_defaults_and_warns_about_what_it_does_not_understand_without_echoing_the_value() -> None:
    full = fixed('{"autoDelete":true,"maxAgeDays":30,"maxSessions":100}')
    assert full.chat_retention == ChatRetentionChoice(auto_delete=True, max_age_days=30, max_sessions=100)
    assert full.warnings == ()
    assert "chatRetention" in full.locked
    assert MachinePolicy.NONE.chat_retention is None
    assert fixed("{}").chat_retention == ChatRetentionChoice(auto_delete=True, max_age_days=90, max_sessions=50)
    bad = fixed('{"autoDelete":"yes","maxAgeDays":0,"maxSessions":2.5,"colour":1}')
    assert bad.chat_retention == ChatRetentionChoice(auto_delete=True, max_age_days=90, max_sessions=50)
    assert len(bad.warnings) == 4
    assert "yes" not in " ".join(bad.warnings)
    not_object = fixed('"30"')
    assert not_object.chat_retention == ChatRetentionChoice(auto_delete=True, max_age_days=90, max_sessions=50)
    assert len(not_object.warnings) == 1


async def test_a_governed_agent_follows_its_server_not_the_policy() -> None:
    agent = await governed({"max_sessions": 7}, lambda b: b.use_machine_policy(fixed('{"autoDelete":false}')))
    await agent.start()
    state = agent.chat_retention
    assert (state.control, state.max_sessions) == (ChatRetentionControl.ORGANISATION, 7)
    await agent.dispose()


# -- the person's data


async def test_the_export_includes_the_choice_and_the_deletion_removes_it() -> None:
    agent = standalone_agent()
    await agent.set_chat_retention(ChatRetentionChoice(auto_delete=True, max_age_days=14, max_sessions=20))
    buffer = io.BytesIO()
    await agent.export_my_data(buffer, MyDataOptions(scope=DataScope.ALL_APPS))
    with zipfile.ZipFile(io.BytesIO(buffer.getvalue())) as archive:
        assert json.loads(archive.read("preferences/retention.json")) == {"autoDelete": True, "maxAgeDays": 14, "maxSessions": 20}

    await agent.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))
    state = agent.chat_retention
    assert [state.auto_delete, state.max_age_days, state.max_sessions] == [True, 90, 50]
    assert not file_exists(os.path.join(preferences_of(STANDALONE), "retention.json"))
    await agent.dispose()
