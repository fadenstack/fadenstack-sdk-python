"""Where an agent's sessions live: on the device. Integrators may plug their own (e.g. into the host application's project).
TypeScript: `@fadenstack/agents` `sessionStore.ts`. .NET: `Fadenstack.Agents/Sessions/SessionStore.cs` (`ISessionStore`,
`SessionRetention`, `IPrunesSessions`, `MemorySessionStore`).

The SDK's own store is `fadenstack.agents.file_session_store.FileSessionStore` (TypeScript: `IndexedDbSessionStore`).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Protocol, runtime_checkable

from fadenstack.agents.store_support import parse_instant
from fadenstack.agents.transcript import SessionInfo, TranscriptEntry, session_info

__all__ = [
    "DEFAULT_RETENTION",
    "MemorySessionStore",
    "PrunesSessions",
    "SessionRetention",
    "SessionStore",
    "newest_first",
    "within_server_retention",
]

# `list` is also a method of the store below, which hides the builtin in the class body: these names are the types.
_Entries = list[TranscriptEntry]
_Infos = list[SessionInfo]


class SessionStore(Protocol):
    """Where an agent's sessions live: on the device. Integrators may plug their own (e.g. into the host application's
    project). TypeScript: `SessionStore`. .NET: `ISessionStore`."""

    async def append(self, agent: str, session_id: str, entry: TranscriptEntry) -> None: ...

    async def read(self, agent: str, session_id: str) -> _Entries: ...

    async def list(self, agent: str) -> _Infos:
        """Newest first."""
        ...

    async def delete(self, agent: str, session_id: str) -> None: ...


@runtime_checkable
class PrunesSessions(Protocol):
    """A store that can delete a person's old chats by the rules in force (the SDK's own `FileSessionStore`). TypeScript:
    `PrunesSessions`. .NET: `IPrunesSessions`."""

    async def prune(self, agent: str, keep: tuple[str, ...] | list[str] = ()) -> int:
        """Deletes the agent's chats that are too old or too many; the `keep` ones (the open ones) are never deleted. Returns
        how many went."""
        ...


@dataclass(frozen=True, slots=True)
class SessionRetention:
    """How many sessions, and how old, are kept per agent (defaults: 50, 90 days). TypeScript: `SessionRetention`. .NET:
    `SessionRetention`."""

    max_sessions: int = 50
    """TypeScript: `maxSessions`."""
    max_age_days: int = 90
    """TypeScript: `maxAgeDays`."""


DEFAULT_RETENTION: Final = SessionRetention(max_sessions=50, max_age_days=90)


class _ServerRetention(Protocol):
    @property
    def max_sessions(self) -> int | None: ...

    @property
    def max_age_days(self) -> int | None: ...


def within_server_retention(own: SessionRetention, server: _ServerRetention | None) -> SessionRetention:
    """The stricter of the device's limits and the server's (`local_retention` in the profile; `LocalRetention` is one); a limit
    the server leaves out stays. TypeScript: `withinServerRetention`. .NET: `SessionRetention.Within`."""
    if server is None:
        return own
    return SessionRetention(
        max_sessions=min(own.max_sessions, own.max_sessions if server.max_sessions is None else server.max_sessions),
        max_age_days=min(own.max_age_days, own.max_age_days if server.max_age_days is None else server.max_age_days),
    )


_EARLIEST: Final = datetime.min.replace(tzinfo=UTC)


def newest_first(infos: _Infos) -> _Infos:
    """The sessions, the latest activity first. The times are compared as times, not as text: the SDKs write them with a
    different zone and fraction (`...123Z`, `...1230000+00:00`). A time that is not one sorts last. TypeScript: the
    `localeCompare` of its stores' `list`. .NET: `OrderByDescending(s => s.LastActivity)`."""

    def key(info: SessionInfo) -> tuple[datetime, str]:
        return (parse_instant(info.last_activity) or _EARLIEST, info.last_activity)

    return sorted(infos, key=key, reverse=True)


class MemorySessionStore:
    """Sessions in memory only: gone with the process. TypeScript: `MemorySessionStore`. .NET: `MemorySessionStore`."""

    def __init__(self) -> None:
        self._sessions: dict[str, _Entries] = {}

    async def append(self, agent: str, session_id: str, entry: TranscriptEntry) -> None:
        self._sessions.setdefault(f"{agent}/{session_id}", []).append(copy.deepcopy(entry))

    async def read(self, agent: str, session_id: str) -> _Entries:
        return copy.deepcopy(self._sessions.get(f"{agent}/{session_id}", []))

    async def list(self, agent: str) -> _Infos:
        prefix = f"{agent}/"
        infos = [
            session_info(agent, key[len(prefix) :], entries)
            for key, entries in self._sessions.items()
            if key.startswith(prefix) and entries
        ]
        return newest_first(infos)

    async def delete(self, agent: str, session_id: str) -> None:
        self._sessions.pop(f"{agent}/{session_id}", None)

    async def delete_agent(self, agent: str) -> None:
        """Every session of the agent. TypeScript: `deleteAgent`."""
        prefix = f"{agent}/"
        for key in [key for key in self._sessions if key.startswith(prefix)]:
            del self._sessions[key]
