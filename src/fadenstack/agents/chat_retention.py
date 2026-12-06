"""How long old chats are kept on a device: what the person chose, who decides, and where the choice is kept. TypeScript:
`@fadenstack/agents` `chatRetention.ts`. .NET: `Fadenstack.Agents/ChatRetention.cs` (`ChatRetentionChoice`,
`ChatRetentionControl`, `ChatRetentionState`, `ChatRetentionStore`).

`IndexedDbChatRetentionStore` has no meaning here: `FileChatRetentionStore` keeps the choice in the file the .NET SDK keeps it in.

A Python app and a .NET app of one OS user share the choice: `users/<user>/preferences/retention.json` in the data root (the
shared `preferences/retention.json` when the server names no user), one compact JSON object, `{"autoDelete":true,"maxAgeDays":90,
"maxSessions":50}` in that order. It holds a preference, not content, so it is not encrypted. Anything unreadable or out of
bounds counts as no choice.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Protocol, cast

from fadenstack.agents.session_store import SessionRetention
from fadenstack.agents.store_support import dotnet_json
from fadenstack.client.storage import paths

__all__ = [
    "CHAT_RETENTION_LIMITS",
    "DEFAULT_CHAT_RETENTION",
    "ChatRetentionChoice",
    "ChatRetentionControl",
    "ChatRetentionLimits",
    "ChatRetentionState",
    "ChatRetentionStore",
    "FileChatRetentionStore",
    "MemoryChatRetentionStore",
    "chat_retention_choice",
    "chat_retention_choice_of",
    "chat_retention_from_app",
    "chat_retention_state",
    "is_valid_retention_chats",
    "is_valid_retention_days",
    "retention_limits",
]


@dataclass(frozen=True, slots=True)
class ChatRetentionLimits:
    """The bounds of the limits: whole numbers, days 1 to 3650, chats 1 to 10000. .NET: `ChatRetentionChoice.MinDays` and the
    others."""

    min_days: int = 1
    max_days: int = 3650
    min_chats: int = 1
    max_chats: int = 10000


CHAT_RETENTION_LIMITS: Final = ChatRetentionLimits()


def _is_whole(value: object) -> bool:
    """A JavaScript `Number.isInteger`: a number with no fraction (not a `bool`)."""
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, float) and value.is_integer())


def is_valid_retention_days(days: object) -> bool:
    """Whether `days` is a whole number within the bounds. TypeScript: `isValidRetentionDays`."""
    return _is_whole(days) and CHAT_RETENTION_LIMITS.min_days <= cast("float", days) <= CHAT_RETENTION_LIMITS.max_days


def is_valid_retention_chats(chats: object) -> bool:
    """Whether `chats` is a whole number within the bounds. TypeScript: `isValidRetentionChats`."""
    return _is_whole(chats) and CHAT_RETENTION_LIMITS.min_chats <= cast("float", chats) <= CHAT_RETENTION_LIMITS.max_chats


@dataclass(frozen=True, slots=True)
class ChatRetentionChoice:
    """What a person chose, in a standalone agent, for the old chats on their device: whether they are deleted automatically, and
    the limits (how old, how many) when they are. Off keeps every chat until the person deletes it. The limits are whole numbers
    within the bounds (`CHAT_RETENTION_LIMITS`), also when automatic deletion is off: they are kept for later. Raises
    `ValueError` for a limit outside its bounds. TypeScript: `ChatRetentionChoice`. .NET: `ChatRetentionChoice`."""

    auto_delete: bool = True
    """Delete old chats automatically (the default); False keeps every chat. TypeScript: `autoDelete`."""
    max_age_days: int = 90
    """Chats older than this many days go. TypeScript: `maxAgeDays`."""
    max_sessions: int = 50
    """Only the newest this many chats are kept. TypeScript: `maxSessions`."""

    def __post_init__(self) -> None:
        if not is_valid_retention_days(self.max_age_days):
            raise ValueError(
                f"The days must be whole numbers from {CHAT_RETENTION_LIMITS.min_days} to {CHAT_RETENTION_LIMITS.max_days}."
            )
        if not is_valid_retention_chats(self.max_sessions):
            raise ValueError(
                f"The chats must be whole numbers from {CHAT_RETENTION_LIMITS.min_chats} to {CHAT_RETENTION_LIMITS.max_chats}."
            )


DEFAULT_CHAT_RETENTION: Final = ChatRetentionChoice(auto_delete=True, max_age_days=90, max_sessions=50)
"""On, 90 days, 50 chats."""


def chat_retention_choice(
    *, auto_delete: bool | None = None, max_age_days: int | None = None, max_sessions: int | None = None
) -> ChatRetentionChoice:
    """A choice, checked: the limits must be whole numbers within their bounds (also when automatic deletion is off: they are
    kept for later). A missing `auto_delete` is true. Raises `ValueError` for a limit outside its bounds. TypeScript:
    `chatRetentionChoice`."""
    return ChatRetentionChoice(
        auto_delete=True if auto_delete is None else auto_delete,
        max_age_days=DEFAULT_CHAT_RETENTION.max_age_days if max_age_days is None else max_age_days,
        max_sessions=DEFAULT_CHAT_RETENTION.max_sessions if max_sessions is None else max_sessions,
    )


def _within(number: int, low: int, high: int) -> int:
    return min(max(number, low), high)


def chat_retention_from_app(app: SessionRetention) -> ChatRetentionChoice:
    """The app's own limits as a choice that is on, brought within the bounds. TypeScript: `chatRetentionFromApp`. .NET:
    `ChatRetentionChoice.From`."""
    return ChatRetentionChoice(
        auto_delete=True,
        max_age_days=_within(app.max_age_days, CHAT_RETENTION_LIMITS.min_days, CHAT_RETENTION_LIMITS.max_days),
        max_sessions=_within(app.max_sessions, CHAT_RETENTION_LIMITS.min_chats, CHAT_RETENTION_LIMITS.max_chats),
    )


class ChatRetentionControl(StrEnum):
    """Who decides how long chats are kept on this device. TypeScript: `ChatRetentionControl`. .NET: `ChatRetentionControl`."""

    PERSON = "person"
    """A standalone agent: the person, in their settings."""
    ORGANISATION = "organisation"
    """A governed agent: the organisation's server (`local_retention`), within the app's limits. The person has no setting."""
    MACHINE_POLICY = "machinePolicy"
    """A standalone agent on a computer whose machine policy fixes it (`chatRetention`). The person sees it and cannot change
    it."""


@dataclass(frozen=True, slots=True)
class ChatRetentionState:
    """What keeps old chats off a device now (`FadenstackAgent.chat_retention`). TypeScript: `ChatRetentionState`. .NET:
    `ChatRetentionState`."""

    control: ChatRetentionControl
    """Who decides."""
    auto_delete: bool
    """Whether old chats are deleted automatically. Always true in governed mode, where the limits are the server's and the
    app's. TypeScript: `autoDelete`."""
    max_age_days: int
    """Chats older than this go. TypeScript: `maxAgeDays`."""
    max_sessions: int
    """Only the newest this many are kept. TypeScript: `maxSessions`."""
    organisation_sets_limit: bool = False
    """Governed mode only: whether the server set a limit (`local_retention`) at all. TypeScript: `organisationSetsLimit`."""

    @property
    def can_change(self) -> bool:
        """The person may change it: standalone, and the machine policy leaves it to them. TypeScript: `canChange`."""
        return self.control is ChatRetentionControl.PERSON


def chat_retention_state(
    control: ChatRetentionControl,
    auto_delete: bool,
    max_age_days: int,
    max_sessions: int,
    organisation_sets_limit: bool = False,
) -> ChatRetentionState:
    """The state of a given control; `can_change` follows from it. TypeScript: `chatRetentionState`."""
    return ChatRetentionState(control, auto_delete, max_age_days, max_sessions, organisation_sets_limit)


def chat_retention_choice_of(state: ChatRetentionState) -> ChatRetentionChoice:
    """The state as a choice, for a settings form to start from (limits brought within the bounds). TypeScript:
    `chatRetentionChoiceOf`. .NET: `ChatRetentionState.ToChoice`."""
    return ChatRetentionChoice(
        auto_delete=state.auto_delete,
        max_age_days=_within(state.max_age_days, CHAT_RETENTION_LIMITS.min_days, CHAT_RETENTION_LIMITS.max_days),
        max_sessions=_within(state.max_sessions, CHAT_RETENTION_LIMITS.min_chats, CHAT_RETENTION_LIMITS.max_chats),
    )


def retention_limits(state: ChatRetentionState | ChatRetentionChoice) -> SessionRetention | None:
    """The limits to apply, or None when automatic deletion is off. TypeScript: `retentionLimits`. .NET:
    `ChatRetentionChoice.Limits`."""
    if not state.auto_delete:
        return None
    return SessionRetention(max_sessions=state.max_sessions, max_age_days=state.max_age_days)


class ChatRetentionStore(Protocol):
    """The choice each person made, kept on the device (or by the host): a preference, not content. Anything unreadable or out of
    bounds counts as no choice. TypeScript: `ChatRetentionStore`. .NET: `ChatRetentionStore` (`preferences/retention.json`)."""

    async def get(self) -> ChatRetentionChoice | None: ...

    async def set(self, choice: ChatRetentionChoice) -> None: ...


class MemoryChatRetentionStore:
    """The choice in memory only: gone with the process. TypeScript: `MemoryChatRetentionStore`."""

    def __init__(self) -> None:
        self._choice: ChatRetentionChoice | None = None

    async def get(self) -> ChatRetentionChoice | None:
        return self._choice

    async def set(self, choice: ChatRetentionChoice) -> None:
        self._choice = choice


class FileChatRetentionStore:
    """The choice each person made, on this device: one small file in the signed-in user's own folder
    (`users/<user>/preferences/retention.json`; the shared `preferences` folder when the server names no user). It holds a
    preference, not content, so it is not encrypted. Anything unreadable or out of bounds counts as no choice. Takes the place of
    TypeScript's `IndexedDbChatRetentionStore`. .NET: `ChatRetentionStore`.

    PARITY: a number that is not written as a whole number (`90.0`, `9e1`) is no choice, as in .NET (`TryGetInt32`), though
    `is_valid_retention_days(90.0)` is true, as TypeScript's `isValidRetentionDays(90)` is for every JavaScript number."""

    def __init__(self, folder: str | os.PathLike[str] | None = None) -> None:
        """`folder`: the preferences folder; the data root's shared `preferences` by default (the agent passes the person's:
        `user_data_folder("preferences", principal)`)."""
        self._path = os.path.join(os.fspath(folder) if folder is not None else paths.data("preferences"), "retention.json")
        self._lock = asyncio.Lock()

    async def get(self) -> ChatRetentionChoice | None:
        async with self._lock:
            return await asyncio.to_thread(self._read)

    async def set(self, choice: ChatRetentionChoice) -> None:
        """Keeps the choice. A file that cannot be written leaves the choice for this run only."""
        async with self._lock:
            await asyncio.to_thread(self._write, choice)

    def _write(self, choice: ChatRetentionChoice) -> None:
        text = dotnet_json(
            {"autoDelete": choice.auto_delete, "maxAgeDays": choice.max_age_days, "maxSessions": choice.max_sessions}
        )
        try:
            # the user's data may have been deleted (the data removal)
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            with open(self._path, "wb") as stream:
                stream.write(text.encode("utf-8"))
        except OSError:
            pass  # the choice still holds for this run; it is just not remembered

    def _read(self) -> ChatRetentionChoice | None:
        try:
            if not os.path.isfile(self._path):
                return None
            with open(self._path, "rb") as stream:
                root: object = json.loads(stream.read().decode("utf-8-sig"), parse_constant=_refuse)
        except (ValueError, OSError):
            return None  # damaged or unreadable: no choice
        if not isinstance(root, dict):
            return None
        fields = cast("dict[str, object]", root)
        auto, days, chats = fields.get("autoDelete"), fields.get("maxAgeDays"), fields.get("maxSessions")
        if (
            isinstance(auto, bool)
            and _is_int(days)
            and _is_int(chats)
            and is_valid_retention_days(days)
            and is_valid_retention_chats(chats)
        ):
            return ChatRetentionChoice(auto, cast("int", days), cast("int", chats))
        return None


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _refuse(constant: str) -> object:
    raise ValueError(f"{constant} is not JSON.")
