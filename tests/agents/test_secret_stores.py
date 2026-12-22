"""The encrypted stores. TypeScript: `test/secretStores.test.ts` (the WebCrypto key, the encrypted session store and the
encrypted approval store). .NET: `StoreFailureTests.cs`, `TranscriptProtectionTests.cs`.

Adaptations: the TypeScript tests read and change IndexedDB rows behind the store's back; these read and change the session
files (one protected line per entry). The device's stores follow the .NET SDK, so the protector is the OS key store's
(here a stand-in that XORs the bytes), not a WebCrypto key.

The .NET `TranscriptProtectionTests.cs` is at the end (through the agent).

Ported elsewhere: the three approval cases ("keeps the class and the time as ciphertext...", "treats a record under another
key, or moved to another tool, as absent...") are in `test_approval_store.py`.

Not portable (WebCrypto and IndexedDB mechanics; the device keeps its key in the OS key store, tested in `tests/secrets`):
- "is a non-extractable AES-GCM key: the page can use it but never read its bytes"
- "is kept in IndexedDB: a later start finds the same key, and two tabs at once agree on one"
- "uses a fresh IV for every record, stored in front of the ciphertext"
- "binds a record to its place: the same bytes do not decrypt under another store or key name"
- "refuses a changed record and another user's key, and says nothing of the contents" (the changed line and the other key are
  ported below for the session store)
- "writes an earlier SDK's plain records back encrypted, once, and reads them meanwhile" and, for the approvals, "writes an
  earlier SDK's plain records back encrypted": there is no earlier database version (version 1) on the device.
"""

from __future__ import annotations

import base64
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.file_session_store import FileSessionStore
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.agents.store_support import StoreName, StoreProblem, StoreProblemKind
from fadenstack.agents.transcript import TranscriptEntry, new_id
from fadenstack.client.logging import LogEvent, LogLevel
from fadenstack.client.storage import paths
from fadenstack.secrets import OwnerOnlyFileProtector, SecretProtectionError

from .agent_level_support import agent_for, gateway_with, kept_id

SECRET_TEXT = "The merger with Contoso closes on Friday"


class ListLogger:
    def __init__(self) -> None:
        self.events: list[LogEvent] = []

    def log(self, event: LogEvent) -> None:
        self.events.append(event)


class XorProtector:
    encrypts = True

    def protect(self, data: bytes) -> bytes:
        return bytes(b ^ 0x5A for b in data)

    def unprotect(self, data: bytes) -> bytes:
        if data[:1] != bytes([ord("{") ^ 0x5A]):
            raise SecretProtectionError("The data could not be unprotected.")
        return self.protect(data)


class OtherKeyProtector:
    """Cannot read what the other key wrote (another user's key store, or a lost key)."""

    encrypts = True

    def protect(self, data: bytes) -> bytes:
        return bytes(b ^ 0x33 for b in data)

    def unprotect(self, data: bytes) -> bytes:
        if data[:1] != bytes([ord("{") ^ 0x33]):
            raise SecretProtectionError("The data could not be unprotected.")
        return bytes(b ^ 0x33 for b in data)


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def entry(type: str, data: dict[str, object]) -> TranscriptEntry:
    return TranscriptEntry(
        id=new_id(), parent_id=None, timestamp="2026-12-06T10:00:00.000Z", type=type, turn_id="t1", status=None, data=data
    )


class TestTheEncryptedSessionStore:
    async def test_keeps_no_chat_text_in_the_database_what_is_on_the_disk_is_ciphertext(self, tmp_path: Path) -> None:
        store = FileSessionStore(tmp_path, XorProtector())
        await store.append("docs", "s1", entry("user.message", {"text": SECRET_TEXT}))
        await store.append("docs", "s1", entry("assistant.message", {"text": "Noted."}))
        raw = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())  # noqa: ASYNC240
        assert b"Contoso" not in raw
        assert b"Noted" not in raw
        decoded = b"".join(base64.b64decode(line) for line in raw.split())
        assert b"Contoso" not in decoded
        assert [e.data["text"] for e in await store.read("docs", "s1")] == [SECRET_TEXT, "Noted."]
        assert [s.id for s in await store.list("docs")] == ["s1"]
        assert (await store.list("docs"))[0].title == SECRET_TEXT
        assert await store.agents() == ["docs"]

    async def test_treats_a_record_under_another_key_as_absent_and_reports_it_without_its_contents(self, tmp_path: Path) -> None:
        problems: list[StoreProblem] = []
        await FileSessionStore(tmp_path, XorProtector()).append("docs", "s1", entry("user.message", {"text": SECRET_TEXT}))
        other = FileSessionStore(tmp_path, OtherKeyProtector(), on_problem=problems.append)
        assert await other.read("docs", "s1") == []
        assert await other.list("docs") == []
        assert len(problems) >= 2
        assert all(p.store == StoreName.SESSIONS and p.kind == StoreProblemKind.UNDECRYPTABLE for p in problems)
        assert "Contoso" not in repr(problems)

    async def test_treats_a_record_changed_as_absent(self, tmp_path: Path) -> None:
        """Adapted: the part of "moved to another place, or changed" that applies; see the moved case below."""
        problems: list[StoreProblem] = []
        store = FileSessionStore(tmp_path, XorProtector(), on_problem=problems.append)
        await store.append("docs", "s1", entry("user.message", {"text": SECRET_TEXT}))
        file = tmp_path / "docs" / "s1.jsonl"
        raw = bytearray(base64.b64decode(file.read_bytes().strip()))
        raw[0] ^= 1  # the first byte is the protector's check byte here; a flipped bit is a changed record
        file.write_bytes(base64.b64encode(bytes(raw)) + b"\n")
        assert await store.read("docs", "s1") == []
        assert len(problems) == 1

    @pytest.mark.xfail(
        strict=True, reason="PARITY: a line copied into another chat is read there; the line has no place bound to it"
    )
    async def test_treats_a_record_moved_to_another_place_as_absent(self, tmp_path: Path) -> None:
        """TypeScript secretStores.test.ts:163-185 binds each record to its database, session and sequence number (additional
        data of the AES-GCM). The .NET line (`SessionStore.cs`) is the protected JSON of the entry alone, so a line moved to
        another session file reads there."""
        problems: list[StoreProblem] = []
        store = FileSessionStore(tmp_path, XorProtector(), on_problem=problems.append)
        await store.append("docs", "s1", entry("user.message", {"text": SECRET_TEXT}))
        await store.append("docs", "s2", entry("user.message", {"text": "mine"}))
        moved = (tmp_path / "docs" / "s1.jsonl").read_bytes()
        with (tmp_path / "docs" / "s2.jsonl").open("ab") as stream:
            stream.write(moved)
        assert [e.data["text"] for e in await store.read("docs", "s2")] == ["mine"]
        assert len(problems) == 1

    async def test_keeps_working_in_plain_form_where_the_host_supplies_no_protector(self, tmp_path: Path) -> None:
        store = FileSessionStore(tmp_path, OwnerOnlyFileProtector())
        await store.append("docs", "s1", entry("user.message", {"text": SECRET_TEXT}))
        [file] = list(tmp_path.rglob("*.jsonl"))  # noqa: ASYNC240
        assert b"Contoso" in base64.b64decode(file.read_bytes().strip())
        assert [e.data["text"] for e in await store.read("docs", "s1")] == [SECRET_TEXT]


class TestTheTranscriptReachesTheDiskOnlyEncrypted:
    """.NET `TranscriptProtectionTests.cs`: without a protector that encrypts, the session stays in memory."""

    @staticmethod
    async def agent(protector: object, sessions: MemorySessionStore | None, logger: ListLogger) -> FadenstackAgent:
        def configure(builder: AgentBuilder) -> AgentBuilder:
            builder.use_secret_protector(protector).use_logging(logger)  # type: ignore[arg-type]
            return builder.use_session_store(sessions) if sessions is not None else builder

        return await agent_for(gateway_with(), "anna@example.com", configure, memory_sessions=False)

    async def test_without_encryption_and_without_a_host_store_the_session_stays_in_memory_and_one_warning_says_so(self) -> None:
        logs = ListLogger()
        agent = await self.agent(OwnerOnlyFileProtector(), None, logs)

        await agent.start()
        await agent.start_session()

        assert isinstance(agent.session_store, MemorySessionStore)
        assert not Path(paths.data_root(), "sessions").exists()  # noqa: ASYNC240
        [warning] = [e for e in logs.events if e.event_id == 2040]
        assert warning.level == LogLevel.WARNING
        assert warning.message == (
            "Agent docs keeps session transcripts in memory only: no OS key store is available to encrypt them on disk"
        )

    async def test_with_encryption_the_session_goes_to_the_file_store_and_nothing_is_warned(self) -> None:
        logs = ListLogger()
        agent = await self.agent(XorProtector(), None, logs)

        await agent.start()
        await agent.start_session()

        assert isinstance(agent.session_store, FileSessionStore)
        assert [e for e in logs.events if e.event_id == 2040] == []
        assert len(list(Path(paths.user_folder(kept_id("user-1")), "sessions").rglob("*.jsonl"))) == 1  # noqa: ASYNC240

    async def test_a_store_the_host_passed_is_kept_even_without_encryption(self) -> None:
        logs = ListLogger()
        sessions = MemorySessionStore()
        agent = await self.agent(OwnerOnlyFileProtector(), sessions, logs)

        await agent.start()

        assert agent.session_store is sessions
        assert [e for e in logs.events if e.event_id == 2040] == []
