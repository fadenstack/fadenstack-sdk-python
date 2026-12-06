"""The SDK's own session store: files on the device. TypeScript: `test/stores.test.ts` (the `IndexedDbSessionStore` cases; the
IndexedDB mechanics do not apply, the retention is by the files' times as .NET prunes, not by the entries' times as TypeScript
does). .NET: `StoreFailureTests.cs` (the two session cases; the approval cases belong to the approval store) and, for the files'
bytes, `Fadenstack.Agents/Sessions/SessionStore.cs`.

The `ChatRetentionTests.cs` and `UserStorageTests.cs` cases that run a whole agent against a store are in `test_chat_retention.py`
and `test_user_stores.py`; `TranscriptProtectionTests.cs` (the session stays in memory without a protector that encrypts, one
warning) is at the end of `test_secret_stores.py`.

Added for the port: the files' names, folders, line format and protection built byte for byte as .NET writes them and read
back, what Python writes read back as .NET reads it, `delete_agent`, `agents`, `set_retention`, owner-only modes, and a file
another process holds. The bytes are derived from the .NET source; the real assembly has not been run against them.
"""

from __future__ import annotations

import base64
import json
import os
import stat
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents import file_session_store
from fadenstack.agents.file_session_store import FileSessionStore
from fadenstack.agents.log import AgentLog
from fadenstack.agents.session_store import PrunesSessions, SessionRetention
from fadenstack.agents.store_support import StoreName, StoreProblem, StoreProblemKind, lists_agents
from fadenstack.agents.transcript import EntryTypes, TranscriptEntry, new_id
from fadenstack.client.logging import LogEvent
from fadenstack.client.storage import paths


class XorProtector:
    """Stands in for the OS key store (.NET: `FakeEncryptingProtector`)."""

    @property
    def encrypts(self) -> bool:
        return True

    def protect(self, data: bytes) -> bytes:
        return bytes(b ^ 0x5A for b in data)

    def unprotect(self, data: bytes) -> bytes:
        return self.protect(data)


class ListLogger:
    def __init__(self) -> None:
        self.events: list[LogEvent] = []

    def log(self, event: LogEvent) -> None:
        self.events.append(event)

    def of(self, event_id: int) -> list[LogEvent]:
        return [e for e in self.events if e.event_id == event_id]


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def entry(type: str, data: dict[str, object] | None = None, at: str = "2026-12-06T10:00:00.000Z") -> TranscriptEntry:
    return TranscriptEntry(id=new_id(), parent_id=None, timestamp=at, type=type, turn_id="t1", status=None, data=data or {})


def said(text: str) -> TranscriptEntry:
    return entry(EntryTypes.USER_MESSAGE, {"text": text})


def line_of(json_text: str) -> str:
    """A line as .NET writes it: the entry's JSON, protected, as Base64, and a line feed."""
    return base64.b64encode(XorProtector().protect(json_text.encode("utf-8"))).decode("ascii") + "\n"


def set_age(path: Path, seconds: float) -> None:
    moment = time.time() - seconds
    os.utime(path, (moment, moment))


# -- test/stores.test.ts -------------------------------------------------------------------------------------------------


async def test_a_session_is_kept_entry_by_entry_and_listed_by_its_first_message(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path / "s", XorProtector())
    await store.append("docs", "s1", entry("session.start"))
    await store.append("docs", "s1", entry("user.message", {"text": "What is on page 7?"}))
    await store.append("docs", "s1", entry("assistant.message", {"text": "Table T1"}))
    read = await store.read("docs", "s1")
    assert [e.type for e in read] == ["session.start", "user.message", "assistant.message"]
    listed = await store.list("docs")
    assert [(s.id, s.agent, s.title) for s in listed] == [("s1", "docs", "What is on page 7?")]
    assert await store.list("other") == []
    await store.delete("docs", "s1")
    assert await store.read("docs", "s1") == []
    assert await store.list("docs") == []


async def test_the_newest_sessions_are_kept_and_none_older_than_the_age_limit(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path / "s", XorProtector(), SessionRetention(max_sessions=3, max_age_days=30))
    await store.append("a", "ancient", entry("session.start", at="2026-10-01T10:00:00.000Z"))
    set_age(tmp_path / "s" / "a" / "ancient.jsonl", 40 * 86400)  # .NET prunes by the file's time
    for i in range(1, 5):
        await store.append("a", f"s{i}", entry("session.start", at=f"2026-12-06T10:00:0{i}.000Z"))
        set_age(tmp_path / "s" / "a" / f"s{i}.jsonl", (10 - i) * 60)
    assert [s.id for s in await store.list("a")] == ["s4", "s3", "s2"]
    assert not (tmp_path / "s" / "a" / "ancient.jsonl").exists()


# -- StoreFailureTests.cs ------------------------------------------------------------------------------------------------


async def test_a_torn_or_foreign_line_is_skipped_and_the_list_still_shows_every_chat(tmp_path: Path) -> None:
    logs = ListLogger()
    store = FileSessionStore(tmp_path, XorProtector(), logger=logs)
    await store.append("a", "s1", said("PLAN-ONE"))
    await store.append("a", "s1", said("PLAN-TWO"))
    await store.append("a", "s2", said("other chat"))
    file = tmp_path / "a" / "s1.jsonl"
    # A line of another user's data (not this protector's), garbage, and a line torn by a crash while appending.
    with file.open("ab") as stream:
        stream.write(base64.b64encode(b'{"not":"an entry"') + b"\n")
        stream.write(b"%%% not base64 %%%\n")
        stream.write(b"eyJ0eXBlIjoidXNlcl9tZXNz")

    entries = await store.read("a", "s1")
    listed = await store.list("a")

    assert [e.data["text"] for e in entries] == ["PLAN-ONE", "PLAN-TWO"]
    assert sorted(s.id for s in listed) == ["s1", "s2"]
    skipped = logs.of(2051)
    assert skipped
    assert all(e.fields["Count"] == 3 for e in skipped)
    assert all(e.event_name == "ChatLinesSkipped" and e.level == "warning" for e in skipped)
    texts = " ".join(e.message for e in logs.events)
    assert str(tmp_path) not in texts
    assert "PLAN" not in texts
    assert "s1.jsonl" not in texts
    assert AgentLog.CHAT_LINES_SKIPPED.event_id == 2051


async def test_the_host_is_told_of_lines_it_cannot_read_never_their_content(tmp_path: Path) -> None:
    """Added for the port: TypeScript's `onProblem` (the agent's store problem handler); .NET's store only logs."""
    problems: list[StoreProblem] = []

    def told(problem: StoreProblem) -> None:
        problems.append(problem)
        raise RuntimeError("a handler that fails never fails the store")

    store = FileSessionStore(tmp_path, XorProtector(), on_problem=told)
    await store.append("a", "s1", said("PLAN-ONE"))
    with (tmp_path / "a" / "s1.jsonl").open("ab") as stream:
        stream.write(b"%%% not base64 %%%\n")

    assert [e.data["text"] for e in await store.read("a", "s1")] == ["PLAN-ONE"]
    assert problems == [StoreProblem(StoreName.SESSIONS, StoreProblemKind.UNDECRYPTABLE, "a")]


async def test_a_session_file_another_process_cannot_be_read_reads_as_empty_and_the_others_are_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logs = ListLogger()
    store = FileSessionStore(tmp_path, XorProtector(), logger=logs)
    await store.append("a", "s1", said("PLAN-ONE"))
    await store.append("a", "s2", said("other chat"))
    real = file_session_store.read_kept

    async def held(path: str | os.PathLike[str]) -> bytes | None:
        if os.fspath(path).endswith("s1.jsonl"):
            error = PermissionError()
            error.winerror = 32  # pyright: ignore[reportAttributeAccessIssue]  # a sharing violation: .NET's `IOException`
            raise error
        return await real(path)

    with monkeypatch.context() as patch:
        patch.setattr(file_session_store, "read_kept", held)
        assert await store.read("a", "s1") == []
        assert [s.id for s in await store.list("a")] == ["s2"]
    assert any(e.fields["Kind"] == "IOException" for e in logs.of(2052))
    assert logs.of(2052)[0].event_name == "ChatUnreadable"
    assert AgentLog.CHAT_UNREADABLE.event_id == 2052
    assert [e.data["text"] for e in await store.read("a", "s1")] == ["PLAN-ONE"]  # free again


@pytest.mark.skipif(sys.platform != "win32", reason="a file opened with no sharing is a Windows (and .NET FileShare.None) thing")
async def test_a_file_opened_with_no_sharing_reads_as_empty_and_is_read_again_when_it_is_free(tmp_path: Path) -> None:
    assert sys.platform == "win32"  # for the type checker: the test is skipped elsewhere
    import ctypes  # noqa: PLC0415
    import msvcrt  # noqa: PLC0415

    logs = ListLogger()
    store = FileSessionStore(tmp_path, XorProtector(), logger=logs)
    await store.append("a", "s1", said("PLAN-ONE"))
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CreateFileW.argtypes = (
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
    )  # fmt: skip
    handle = kernel32.CreateFileW(str(tmp_path / "a" / "s1.jsonl"), 0xC0000000, 0, None, 3, 0x80, None)
    descriptor = msvcrt.open_osfhandle(handle, os.O_RDWR)
    try:
        assert await store.read("a", "s1") == []
    finally:
        os.close(descriptor)
    assert any(e.fields["Kind"] == "IOException" for e in logs.of(2052))
    assert len(await store.read("a", "s1")) == 1


# -- the files .NET writes -----------------------------------------------------------------------------------------------


DOTNET_LINE = (
    '{"id":"0123456789abcdef0123456789abcdef","parent_id":"p1","timestamp":"2026-12-06T10:00:00.1234567+00:00",'
    '"type":"user.message","turn_id":"t1","data":{"text":"Zo\\u00EB \\u003Cb\\u003E"}}'
)


async def test_a_line_as_dotnet_writes_it_is_read(tmp_path: Path) -> None:
    folder = tmp_path / "users" / "u-1" / "sessions" / "docs-assistant"
    folder.mkdir(parents=True)
    # a status and the member names in another case read too (System.Text.Json's web defaults match without case)
    second = '{"Id":"2","Timestamp":"2026-12-06T10:05:00+00:00","Type":"assistant.turn_end","Status":"ok","Data":{}}'
    (folder / "s1.jsonl").write_bytes((line_of(DOTNET_LINE) + line_of(second)).encode("ascii"))

    store = FileSessionStore(tmp_path / "users" / "u-1" / "sessions", XorProtector())
    first, last = await store.read("docs-assistant", "s1")

    assert first == TranscriptEntry(
        id="0123456789abcdef0123456789abcdef",
        parent_id="p1",
        timestamp="2026-12-06T10:00:00.1234567+00:00",
        type="user.message",
        turn_id="t1",
        status=None,
        data={"text": "Zoë <b>"},
    )
    assert (last.id, last.status, last.turn_id, last.parent_id, dict(last.data)) == ("2", "ok", None, None, {})
    listed = await store.list("docs-assistant")
    assert [(s.id, s.started, s.last_activity, s.title) for s in listed] == [
        ("s1", "2026-12-06T10:00:00.1234567+00:00", "2026-12-06T10:05:00+00:00", "Zoë <b>")
    ]


async def test_a_line_python_writes_has_the_shape_dotnet_writes(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path, XorProtector())
    written = TranscriptEntry(
        id="0123456789abcdef0123456789abcdef",
        parent_id="p1",
        timestamp="2026-12-06T10:00:00.123Z",
        type="user.message",
        turn_id="t1",
        status=None,
        data={"text": "Zoë <b>", "n": 2},
    )
    await store.append("docs-assistant", "s1", written)
    await store.append("docs-assistant", "s1", entry("assistant.turn_end", at="2026-12-06T10:05:00.000Z"))

    raw = (tmp_path / "docs-assistant" / "s1.jsonl").read_bytes()
    assert raw.isascii()
    assert raw.endswith(b"\n")
    assert b"\r" not in raw
    lines = raw.decode("ascii").split("\n")
    assert lines.pop() == ""
    assert len(lines) == 2
    first = XorProtector().unprotect(base64.b64decode(lines[0], validate=True)).decode("ascii")
    assert first == (
        '{"id":"0123456789abcdef0123456789abcdef","parent_id":"p1","timestamp":"2026-12-06T10:00:00.123Z",'
        '"type":"user.message","turn_id":"t1","data":{"text":"Zo\\u00EB \\u003Cb\\u003E","n":2}}'
    )
    second = json.loads(XorProtector().unprotect(base64.b64decode(lines[1], validate=True)))
    assert list(second) == ["id", "timestamp", "type", "turn_id", "data"]  # null members are left out, as WhenWritingNull does
    assert (await store.read("docs-assistant", "s1"))[0] == written


async def test_the_entry_ends_with_its_status_when_it_has_one(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path, XorProtector())
    end = TranscriptEntry(
        id="e", parent_id=None, timestamp="2026-12-06T10:00:00.000Z", type="assistant.turn_end", turn_id="t", status="ok", data={}
    )
    await store.append("a", "s", end)
    line = (tmp_path / "a" / "s.jsonl").read_text("ascii").strip()
    text = XorProtector().unprotect(base64.b64decode(line)).decode("ascii")
    assert (
        text
        == '{"id":"e","timestamp":"2026-12-06T10:00:00.000Z","type":"assistant.turn_end","turn_id":"t","status":"ok","data":{}}'
    )


async def test_the_folder_and_the_file_names_are_the_safe_names(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path, XorProtector())
    await store.append("my/agent.x", "s:1", said("hi"))
    assert (tmp_path / "my_agent_x" / "s_1.jsonl").is_file()
    assert [s.id for s in await store.list("my/agent.x")] == ["s_1"]  # the id comes back as the file's name, as in .NET
    assert await store.agents() == ["my_agent_x"]


async def test_by_default_the_store_is_the_data_roots_sessions_folder() -> None:
    store = FileSessionStore(protector=XorProtector())
    await store.append("docs", "s1", said("hi"))
    assert Path(paths.data_root(), "sessions", "docs", "s1.jsonl").is_file()  # noqa: ASYNC240
    user_folder = paths.user("u-1", "sessions")
    person = FileSessionStore(user_folder, XorProtector())
    await person.append("docs", "s1", said("hi"))
    assert Path(paths.data_root(), "users", "u-1", "sessions", "docs", "s1.jsonl").is_file()  # noqa: ASYNC240


async def test_every_line_is_protected_on_its_own_and_a_session_grows_by_appends(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path, XorProtector())
    await store.append("a", "s", said("secret words"))
    one = (tmp_path / "a" / "s.jsonl").read_bytes()
    await store.append("a", "s", said("more"))
    two = (tmp_path / "a" / "s.jsonl").read_bytes()
    assert two.startswith(one)
    assert b"secret" not in two
    assert base64.b64decode(one.strip()) != b""


@pytest.mark.skipif(sys.platform == "win32", reason="modes are a macOS and Linux thing; Windows keeps the user's profile")
async def test_the_files_and_folders_are_owner_only(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path / "s", XorProtector())
    await store.append("a", "s", said("hi"))
    assert stat.S_IMODE((tmp_path / "s" / "a" / "s.jsonl").stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "s" / "a").stat().st_mode) == 0o700


async def test_an_empty_or_missing_session_reads_as_nothing(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path, XorProtector())
    assert await store.read("a", "nothing") == []
    (tmp_path / "a" / "empty.jsonl").write_bytes(b"\n\n")
    assert await store.read("a", "empty") == []
    assert await store.list("a") == []
    await store.delete("a", "nothing")  # nothing to delete: no error


@pytest.mark.parametrize(
    "json_text",
    ["null", "[1]", '"text"', '{"id":5}', '{"type":1}', '{"data":[1]}', '{"parent_id":3}'],
)
async def test_a_line_that_is_not_an_entry_is_skipped(tmp_path: Path, json_text: str) -> None:
    logs = ListLogger()
    store = FileSessionStore(tmp_path, XorProtector(), logger=logs)
    await store.append("a", "s", said("kept"))
    with (tmp_path / "a" / "s.jsonl").open("ab") as stream:
        stream.write(line_of(json_text).encode("ascii"))
    assert [e.data["text"] for e in await store.read("a", "s")] == ["kept"]
    assert logs.of(2051)[0].fields["Count"] == 1


async def test_a_line_with_only_some_members_gets_the_defaults_dotnet_gives(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path, XorProtector())
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "s.jsonl").write_bytes(line_of('{"type":"session.start"}').encode("ascii"))
    (read,) = await store.read("a", "s")
    assert read.type == "session.start"
    assert len(read.id) == 32
    assert read.timestamp.endswith("Z")
    assert dict(read.data) == {}
    assert (read.parent_id, read.turn_id, read.status) == (None, None, None)


async def test_crlf_line_ends_read_as_well(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path, XorProtector())
    (tmp_path / "a").mkdir()
    text = line_of(DOTNET_LINE).strip() + "\r\n" + line_of(DOTNET_LINE).strip() + "\r\n"
    (tmp_path / "a" / "s.jsonl").write_bytes(text.encode("ascii"))
    assert len(await store.read("a", "s")) == 2


# -- retention, pruning and the agents -----------------------------------------------------------------------------------


async def seed(store: FileSessionStore, agent: str, count: int, newest_age: float) -> list[str]:
    """The chats `c000`... newest first, a minute apart, the first `newest_age` seconds old."""
    ids: list[str] = []
    for i in range(count):
        session_id = f"c{i:03d}"
        await store.append(agent, session_id, entry("session.start"))
        set_age(Path(store._root, agent, f"{session_id}.jsonl"), newest_age + 60 * i)  # pyright: ignore[reportPrivateUsage]
        ids.append(session_id)
    return ids


async def test_pruning_keeps_the_newest_fifty_not_older_than_ninety_days(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path, XorProtector(), SessionRetention(100_000, 100_000))
    await seed(store, "docs", 60, 3600)
    (tmp_path / "docs" / "ancient.jsonl").write_bytes(b"")
    set_age(tmp_path / "docs" / "ancient.jsonl", 100 * 86400)
    default = FileSessionStore(tmp_path, XorProtector())  # 50 chats, 90 days
    assert await default.prune("docs") == 11
    kept = sorted(s.id for s in await default.list("docs"))
    assert len(kept) == 50
    assert "c049" in kept
    assert "c050" not in kept
    assert not (tmp_path / "docs" / "ancient.jsonl").exists()


async def test_the_open_chat_is_never_deleted_and_counts_among_the_chats_kept(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path, XorProtector(), SessionRetention(100_000, 100_000))
    ids = await seed(store, "docs", 5, 200 * 86400)
    strict = FileSessionStore(tmp_path, XorProtector(), SessionRetention(1, 30))
    assert await strict.prune("docs", [ids[2]]) == 4
    assert [s.id for s in await strict.list("docs")] == [ids[2]]


async def test_a_new_chat_counts_among_the_chats_kept(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path, XorProtector(), SessionRetention(3, 90))
    await seed(store, "docs", 3, 3600)
    await store.append("docs", "created", entry("session.start"))  # prunes when the file is created, keeping itself
    kept = sorted(s.id for s in await store.list("docs"))
    assert len(kept) == 3
    assert "created" in kept


async def test_off_keeps_everything(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path, XorProtector(), retention_source=lambda: None)
    await seed(store, "docs", 12, 200 * 86400)
    assert await store.prune("docs") == 0
    await store.append("docs", "created", entry("session.start"))
    assert len(await store.list("docs")) == 13


async def test_the_limits_are_read_each_time_and_can_be_changed(tmp_path: Path) -> None:
    limits: list[SessionRetention | None] = [None]
    store = FileSessionStore(tmp_path, XorProtector(), retention_source=lambda: limits[0])
    await seed(store, "docs", 6, 3600)
    assert await store.prune("docs") == 0
    limits[0] = SessionRetention(4, 90)
    assert await store.prune("docs") == 2
    store.set_retention(SessionRetention(100, 90))
    assert await store.prune("docs") == 0
    store.set_retention(None)
    assert await store.prune("docs") == 0
    assert len(await store.list("docs")) == 4
    assert isinstance(store, PrunesSessions)


async def test_an_age_limit_ages_out_an_idle_profile(tmp_path: Path) -> None:
    await seed(FileSessionStore(tmp_path, XorProtector(), SessionRetention(100_000, 100_000)), "docs", 3, 120 * 86400)
    store = FileSessionStore(tmp_path, XorProtector(), SessionRetention(50, 90))
    assert await store.prune("docs") == 3
    assert await store.list("docs") == []


async def test_a_store_names_its_agents_and_deletes_one_whole(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path, XorProtector())
    await store.append("docs", "s1", said("a"))
    await store.append("docs", "s2", said("b"))
    await store.append("excel", "s1", said("c"))
    assert lists_agents(store) is True
    assert sorted(await store.agents()) == ["docs", "excel"]
    (tmp_path / "docs" / "damaged.jsonl").write_bytes(b"\x00\x01")  # a file that does not read goes too
    await store.delete_agent("docs")
    await store.delete_agent("never-there")
    assert await store.agents() == ["excel"]
    assert not (tmp_path / "docs").exists()
    assert [e.data["text"] for e in await store.read("excel", "s1")] == ["c"]


async def test_two_appends_at_once_never_interleave_a_line(tmp_path: Path) -> None:
    import asyncio  # noqa: PLC0415

    store = FileSessionStore(tmp_path, XorProtector())
    await asyncio.gather(*(store.append("a", "s", said(f"message {i}")) for i in range(25)))
    texts = [str(e.data["text"]) for e in await store.read("a", "s")]
    assert sorted(texts) == sorted(f"message {i}" for i in range(25))
