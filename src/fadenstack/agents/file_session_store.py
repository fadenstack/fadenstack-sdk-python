"""The SDK's own session store: one append-only JSONL file per session, per agent, in the signed-in user's own folder. Not in
TypeScript (a browser keeps sessions in IndexedDB: `indexedDbSessionStore.ts`; PORTING.md section 1 sends a desktop store to the
.NET SDK's file). .NET: `Fadenstack.Agents/Sessions/SessionStore.cs` (`FileSessionStore`).

A Python app and a .NET app of one OS user read and write the same files:

- the folder is the data root's `users/<user>/sessions/<agent>/` (`sessions/<agent>/` when the server names no user); the agent
  and the session are `safe_name`s, the file is `<session>.jsonl`;
- a line is the entry as JSON (snake_case names in the order `id`, `parent_id`, `timestamp`, `type`, `turn_id`, `status`, `data`;
  a null member left out; System.Text.Json's escaping), protected with the secret protector (DPAPI on Windows), as Base64 in
  ASCII, then a line feed. A line is never rewritten: a session grows by appends;
- on macOS and Linux the files are made owner-only (0600), the agent folders 0700;
- the .NET store takes no lock file: one `SemaphoreSlim` per store serialises its writers, here an `asyncio.Lock`. Readers share
  the file (`read_kept`), so a writer of another process is not held up.

Each line is protected on its own, so a line that cannot be read (torn by a crash while it was appended, another user's, damaged)
costs that line only, and a file another process holds for longer than a moment reads as empty for now. The log gives counts and
kinds only (OWASP ASVS 5.0 V16, V14.2).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import shutil
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Final, cast

from fadenstack.agents.log import AgentLog
from fadenstack.agents.session_store import DEFAULT_RETENTION, SessionRetention, newest_first
from fadenstack.agents.store_support import (
    StoreName,
    StoreProblem,
    StoreProblemHandler,
    StoreProblemKind,
    TimeText,
    dotnet_json,
    failure_kind,
)
from fadenstack.agents.transcript import SessionInfo, TranscriptEntry, new_id, session_info
from fadenstack.client.logging import FadenstackLogger, write_log
from fadenstack.client.storage import paths
from fadenstack.secrets import SecretProtector, default_protector, owner_only, read_kept

__all__ = ["FileSessionStore"]

_LINE_BREAKS: Final = re.compile(r"\r\n|\r|\n")

# `list` is also a method below, which hides the builtin in the class body: these names are the types.
_Entries = list[TranscriptEntry]
_Infos = list[SessionInfo]
_Names = list[str]


class FileSessionStore:
    """One append-only JSONL file per session, per agent, in the signed-in user's own folder (see the module docstring). Each
    line is protected with the secret protector (DPAPI on Windows); elsewhere the files are readable by their owner only.
    TypeScript: `IndexedDbSessionStore` (the same methods: `append`, `read`, `list`, `delete`, `delete_agent`, `agents`,
    `prune`, `set_retention`). .NET: `FileSessionStore`.

    PARITY: the title of a listed session comes from `session_info` (TypeScript's: the first user message, else the first host
    command, white space folded), .NET's `Title` takes the first user message only and cuts it without folding. The list is
    computed from the lines on every call, so only what is shown differs.

    PARITY: `delete_agent` is TypeScript's (the per-app removal); .NET's store has none, its data removal deletes the folders.

    PARITY: a line is the protected JSON of its entry alone, as .NET's, so a line copied into another session's file reads
    there. TypeScript binds each record to its database, session and sequence number (the AES-GCM additional data) and treats
    a moved record as absent. Binding the line to its place changes the file format both SDKs read.
    """

    def __init__(
        self,
        directory: str | os.PathLike[str] | None = None,
        protector: SecretProtector | None = None,
        retention: SessionRetention | None = None,
        logger: FadenstackLogger | None = None,
        *,
        retention_source: Callable[[], SessionRetention | None] | None = None,
        on_problem: StoreProblemHandler | None = None,
    ) -> None:
        """`directory`: the folder; the data root's `sessions` by default. `protector`: how each line is protected;
        `default_protector()` by default. `retention`: how many chats, and how old, are kept (default 50, 90 days).
        `retention_source`: instead of a fixed `retention`, limits read each time they are needed, None meaning no automatic
        deletion (the person turned it off); .NET's internal constructor. `logger`: where lines and files that cannot be read
        are logged (counts and kinds only); nowhere if not given. `on_problem`: told of the same (the store and the kind, never a
        record), as TypeScript's `onProblem` is; .NET's store only logs. Creates the folder."""
        self._root = os.fspath(directory) if directory is not None else paths.data("sessions")
        os.makedirs(self._root, exist_ok=True)
        self._protector = protector if protector is not None else default_protector()
        fixed = retention if retention is not None else DEFAULT_RETENTION
        self._retention: Callable[[], SessionRetention | None] = (
            retention_source if retention_source is not None else (lambda: fixed)
        )
        self._logger = logger
        self._on_problem = on_problem
        self._lock = asyncio.Lock()

    @property
    def root(self) -> str:
        """Internal. The folder the store keeps its files in: an export reads it only when no link leads there. .NET: `Root`."""
        return self._root

    def set_retention(self, retention: SessionRetention | None) -> None:
        """The limits the store prunes by; None is off: nothing is deleted. TypeScript: `setRetention`."""
        self._retention = lambda: retention

    async def append(self, agent: str, session_id: str, entry: TranscriptEntry) -> None:
        path = self._path_of(agent, session_id)
        line = base64.b64encode(self._protector.protect(_entry_json(entry).encode("utf-8"))).decode("ascii") + "\n"
        async with self._lock:
            await asyncio.to_thread(self._append_line, path, line, agent, session_id)

    def _append_line(self, path: str, line: str, agent: str, session_id: str) -> None:
        created = not os.path.exists(path)
        with open(path, "ab") as stream:
            stream.write(line.encode("ascii"))
        if created:
            owner_only(path, directory=False)
            self._prune(agent, (session_id,))

    async def read(self, agent: str, session_id: str) -> _Entries:
        """The chat's entries. A line that cannot be read (torn by a crash while it was appended, another user's, damaged) is
        skipped and the rest kept; a file another process holds for longer than a moment reads as empty for now. The log gives
        counts and kinds only."""
        entries: _Entries = []
        try:
            data = await read_kept(await asyncio.to_thread(self._path_of, agent, session_id))
        except OSError as error:
            write_log(self._logger, AgentLog.CHAT_UNREADABLE, {"Kind": failure_kind(error)})
            self._problem(StoreProblemKind.UNREADABLE, agent)
            return entries
        if data is None:
            return entries
        skipped = 0
        first_kind: str | None = None
        for line in _LINE_BREAKS.split(data.decode("ascii", "replace")):
            if not line:
                continue
            try:
                entries.append(_entry_of(self._protector.unprotect(base64.b64decode(line, validate=True))))
            except Exception as error:  # any failure to decode one line -- the host's protector may raise its own kind
                skipped += 1
                first_kind = first_kind or failure_kind(error)
        if skipped > 0:
            write_log(self._logger, AgentLog.CHAT_LINES_SKIPPED, {"Count": skipped, "Kind": first_kind})
            self._problem(StoreProblemKind.UNDECRYPTABLE, agent)  # another key's lines, or damaged ones
        return entries

    def _problem(self, kind: StoreProblemKind, agent: str) -> None:
        if self._on_problem is not None:
            with contextlib.suppress(Exception):  # a host's handler that throws never fails the store
                self._on_problem(StoreProblem(StoreName.SESSIONS, kind, agent))

    async def list(self, agent: str) -> _Infos:
        """The agent's chats, newest first."""
        sessions: _Infos = []
        for name in await asyncio.to_thread(self._session_files, agent):
            session_id = name[: -len(".jsonl")]
            entries = await self.read(agent, session_id)
            if entries:
                sessions.append(session_info(agent, session_id, entries))
        return newest_first(sessions)

    async def delete(self, agent: str, session_id: str) -> None:
        await asyncio.to_thread(self._delete, agent, session_id)

    def _delete(self, agent: str, session_id: str) -> None:
        path = self._path_of(agent, session_id)
        if os.path.exists(path):
            os.remove(path)

    async def delete_agent(self, agent: str) -> None:
        """Every chat of the agent, by file, not by what lists: a file that does not read is the person's to be rid of as well
        (the per-app removal, GDPR Art. 17). TypeScript: `deleteAgent`."""
        async with self._lock:
            await asyncio.to_thread(self._delete_agent, agent)

    def _delete_agent(self, agent: str) -> None:
        folder = os.path.join(self._root, paths.safe_name(agent))
        if os.path.isdir(folder):
            shutil.rmtree(folder)

    async def agents(self) -> _Names:
        """The agents this folder holds sessions for (the export walks them), by their folder names (`safe_name`s). .NET:
        `IListsAgents.Agents`."""
        return await asyncio.to_thread(self._agent_folders)

    def _agent_folders(self) -> _Names:
        if not os.path.isdir(self._root):
            return []
        with os.scandir(self._root) as entries:
            return [entry.name for entry in entries if entry.is_dir()]

    async def prune(self, agent: str, keep: tuple[str, ...] | list[str] = ()) -> int:
        """Deletes the chats that are too old or beyond the newest `max_sessions`, when automatic deletion is on (at the agent's
        start, when the person turns it on or lowers a limit). The chats in `keep` are open: they are never deleted, and they
        count among the chats kept. Returns how many went. .NET: `PruneAsync`."""
        async with self._lock:
            return await asyncio.to_thread(self._prune, agent, keep)

    def _prune(self, agent: str, keep: tuple[str, ...] | list[str]) -> int:
        """Keeps the newest `max_sessions` not older than the age limit; the `keep` chats always stay."""
        retention = self._retention()
        if retention is None:
            return 0  # off: every chat stays until the person deletes it
        cutoff = datetime.now(UTC) - timedelta(days=retention.max_age_days)
        open_ids = {paths.safe_name(session_id) for session_id in keep}
        files = [(name[: -len(".jsonl")], self._modified(agent, name)) for name in self._session_files(agent)]
        others = sorted(
            ((session_id, modified) for session_id, modified in files if session_id not in open_ids),
            key=lambda item: item[1],
            reverse=True,
        )
        room = max(0, retention.max_sessions - (len(files) - len(others)))  # the open ones are among the kept
        removed = 0
        for index, (session_id, modified) in enumerate(others):
            if index >= room or modified < cutoff:
                os.remove(os.path.join(self._agent_directory(agent), f"{session_id}.jsonl"))
                removed += 1
        return removed

    def _modified(self, agent: str, name: str) -> datetime:
        return datetime.fromtimestamp(os.stat(os.path.join(self._agent_directory(agent), name)).st_mtime, UTC)

    def _session_files(self, agent: str) -> _Names:
        with os.scandir(self._agent_directory(agent)) as entries:
            return [entry.name for entry in entries if entry.is_file() and entry.name.endswith(".jsonl")]

    def _agent_directory(self, agent: str) -> str:
        path = os.path.join(self._root, paths.safe_name(agent))
        if not os.path.isdir(path):
            os.makedirs(path, exist_ok=True)
            owner_only(path, directory=True)
        return path

    def _path_of(self, agent: str, session_id: str) -> str:
        return os.path.join(self._agent_directory(agent), paths.safe_name(session_id) + ".jsonl")


def _entry_json(entry: TranscriptEntry) -> str:
    """The entry as the .NET SDK writes it: its members in order, snake_case names, a null member left out."""
    members: dict[str, object] = {"id": entry.id}
    if entry.parent_id is not None:
        members["parent_id"] = entry.parent_id
    members["timestamp"] = TimeText(entry.timestamp)  # .NET's is a DateTimeOffset: its `+` is written as it is
    members["type"] = entry.type
    if entry.turn_id is not None:
        members["turn_id"] = entry.turn_id
    if entry.status is not None:
        members["status"] = entry.status
    members["data"] = entry.data
    return dotnet_json(members)


def _entry_of(data: bytes) -> TranscriptEntry:
    """A line's entry. The names match without regard to case, as System.Text.Json's web defaults match them; a member of the
    wrong kind is an error (the line is skipped). A line that is not an entry is a `ValueError`.

    PARITY: .NET keeps `data` as whatever JSON it is; here it is a mapping, so a line whose `data` is an array, text or a number
    is skipped. The SDK writes an object every time."""
    parsed: object = json.loads(data.decode("utf-8-sig"))
    if not isinstance(parsed, dict):
        raise ValueError("The line holds no entry.")
    fields = {name.lower(): member for name, member in cast("dict[str, object]", parsed).items()}
    body = fields.get("data")
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise ValueError("The entry's data is not an object.")
    return TranscriptEntry(
        id=_text(fields, "id", new_id()) or "",
        parent_id=_text(fields, "parent_id", None),
        timestamp=_text(fields, "timestamp", _now()) or "",
        type=_text(fields, "type", "") or "",
        turn_id=_text(fields, "turn_id", None),
        status=_text(fields, "status", None),
        data=cast("Mapping[str, object]", body),
    )


def _text(fields: Mapping[str, object], name: str, default: str | None) -> str | None:
    if name not in fields:
        return default
    value = fields[name]
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"The entry's {name} is not text.")
    return value


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
