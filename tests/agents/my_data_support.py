"""What the my-data tests share: a protector that XORs the bytes (.NET: `FakeEncryptingProtector`), a logger that keeps its lines,
and the seeding of a person's folder with chats, "Allow always", records and preferences the way the SDKs write them."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime

from fadenstack.agents.approval_store import FileApprovalStore, StoredApproval
from fadenstack.agents.file_session_store import FileSessionStore
from fadenstack.agents.my_data import try_record
from fadenstack.agents.transcript import TranscriptEntry, new_id
from fadenstack.client.logging import LogEvent
from fadenstack.client.storage import paths
from fadenstack.client.tools.tool_modes import ToolClass

AT = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)


class XorProtector:
    """Stands in for the OS key store."""

    encrypts = True

    def protect(self, data: bytes) -> bytes:
        return bytes(b ^ 0x5A for b in data)

    def unprotect(self, data: bytes) -> bytes:
        return self.protect(data)


PROTECTOR = XorProtector()


class ListLogger:
    def __init__(self) -> None:
        self.events: list[LogEvent] = []

    def log(self, event: LogEvent) -> None:
        self.events.append(event)

    def of(self, event_id: int) -> list[LogEvent]:
        return [e for e in self.events if e.event_id == event_id]


def folder_of(user: str) -> str:
    return paths.user_folder(user)


def entry(type: str = "user", data: dict[str, object] | None = None) -> TranscriptEntry:
    return TranscriptEntry(
        id=new_id(),
        parent_id=None,
        timestamp="2026-12-01T10:00:00.000Z",
        type=type,
        turn_id="t1",
        status=None,
        data=data if data is not None else {"text": "hello"},
    )


def session_store(person_folder: str) -> FileSessionStore:
    return FileSessionStore(os.path.join(person_folder, "sessions"), PROTECTOR)


def approval_store(person_folder: str) -> FileApprovalStore:
    return FileApprovalStore(os.path.join(person_folder, "approvals"), PROTECTOR)


async def seed_chat(person_folder: str, agent: str, session: str = "s1", text: str = "hello") -> None:
    await session_store(person_folder).append(agent, session, entry(data={"text": text}))


async def seed_approval(person_folder: str, agent: str, tool: str = "files.read") -> None:
    await approval_store(person_folder).add(agent, StoredApproval(tool, ToolClass.READ, AT, source="host"))


def seed_record(
    person_folder: str,
    app: str,
    agent: str,
    *,
    server: str | None = None,
    folders: list[str] | None = None,
    exported: list[str] | None = None,
    at: datetime = AT,
) -> None:
    try_record(person_folder, app, agent, at, server=server, person_folders=folders, exported_folders=exported)


def seed_reasoning(person_folder: str, picks: dict[str, str]) -> str:
    path = os.path.join(person_folder, "preferences", "reasoning.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as file:
        file.write(json.dumps(picks))
    return path


def write(folder: str, name: str, text: str) -> str:
    path = os.path.join(folder, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as file:
        file.write(text)
    return path


def is_file(path: str) -> bool:
    return os.path.isfile(path)


def is_dir(path: str) -> bool:
    return os.path.isdir(path)


def read_json(path: str) -> dict[str, object]:
    with open(path, encoding="utf-8") as file:
        return json.load(file)  # type: ignore[no-any-return]
