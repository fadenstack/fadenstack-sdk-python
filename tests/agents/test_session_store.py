"""The session store's interface, the limits and the store in memory. Added for the port: TypeScript's `sessionStore.ts` has no
test file of its own; its cases are in `test/stores.test.ts` (`IndexedDbSessionStore`, ported in `test_file_session_store.py`).
The expected values are the TypeScript source's and .NET's `SessionRetention.Within`.
"""

from __future__ import annotations

from fadenstack.agents.session_store import (
    DEFAULT_RETENTION,
    MemorySessionStore,
    PrunesSessions,
    SessionRetention,
    newest_first,
    within_server_retention,
)
from fadenstack.agents.transcript import SessionInfo, TranscriptEntry, new_id
from fadenstack.client.models import LocalRetention


def entry(type: str, data: dict[str, object] | None = None, at: str = "2026-12-01T10:00:00.000Z") -> TranscriptEntry:
    return TranscriptEntry(id=new_id(), parent_id=None, timestamp=at, type=type, turn_id="t1", status=None, data=data or {})


def test_the_default_limits_are_fifty_chats_and_ninety_days() -> None:
    assert SessionRetention(max_sessions=50, max_age_days=90) == DEFAULT_RETENTION
    assert SessionRetention() == DEFAULT_RETENTION


def test_the_stricter_of_the_devices_limits_and_the_servers_wins() -> None:
    own = SessionRetention(max_sessions=50, max_age_days=90)
    assert within_server_retention(own, None) is own
    assert within_server_retention(own, LocalRetention(max_sessions=10, max_age_days=365)) == SessionRetention(10, 90)
    assert within_server_retention(own, LocalRetention(max_age_days=30)) == SessionRetention(50, 30)  # a limit left out stays
    assert within_server_retention(own, LocalRetention()) == own


def test_sessions_order_by_time_not_by_text() -> None:
    def info(id: str, at: str) -> SessionInfo:
        return SessionInfo(id=id, agent="a", started=at, last_activity=at, title=None)

    # .NET writes `+00:00` and up to seven digits, TypeScript `Z` and three: as text the first would sort before the second
    infos = [
        info("dotnet-later", "2026-12-06T10:00:00.5000000+00:00"),
        info("ts-earlier", "2026-12-06T10:00:00.400Z"),
        info("broken", "not a time"),
    ]
    assert [s.id for s in newest_first(infos)] == ["dotnet-later", "ts-earlier", "broken"]


async def test_a_session_in_memory_is_kept_entry_by_entry_and_listed_by_its_first_message() -> None:
    store = MemorySessionStore()
    await store.append("docs", "s1", entry("session.start"))
    await store.append("docs", "s1", entry("user.message", {"text": "What is on page 7?"}))
    await store.append("docs", "s1", entry("assistant.message", {"text": "Table T1"}))
    assert [e.type for e in await store.read("docs", "s1")] == ["session.start", "user.message", "assistant.message"]
    listed = await store.list("docs")
    assert [(s.id, s.agent, s.title) for s in listed] == [("s1", "docs", "What is on page 7?")]
    assert await store.list("other") == []
    await store.delete("docs", "s1")
    assert await store.read("docs", "s1") == []
    assert await store.list("docs") == []


async def test_what_is_read_is_a_copy() -> None:
    store = MemorySessionStore()
    await store.append("docs", "s1", entry("user.message", {"text": "one"}))
    first = await store.read("docs", "s1")
    first.append(entry("x"))
    first[0].data["text"] = "changed"  # pyright: ignore[reportIndexIssue]
    assert [(e.type, e.data["text"] if e.data else None) for e in await store.read("docs", "s1")] == [("user.message", "one")]


async def test_the_newest_session_is_listed_first_and_an_agent_can_be_deleted_whole() -> None:
    store = MemorySessionStore()
    await store.append("docs", "old", entry("session.start", at="2026-12-01T10:00:00.000Z"))
    await store.append("docs", "new", entry("session.start", at="2026-12-02T10:00:00.000Z"))
    await store.append("docs2", "other", entry("session.start"))
    assert [s.id for s in await store.list("docs")] == ["new", "old"]
    await store.delete_agent("docs")
    assert await store.list("docs") == []
    assert [s.id for s in await store.list("docs2")] == ["other"]  # `docs2` is not under the prefix `docs/`


def test_the_memory_store_does_not_prune() -> None:
    assert not isinstance(MemorySessionStore(), PrunesSessions)
