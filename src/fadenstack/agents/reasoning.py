"""How long a model thinks before it answers: what the person picks in the agent's UI, the levels an agent offers, and where the
pick is kept. TypeScript: `@fadenstack/agents` `reasoning.ts`. .NET: `Fadenstack.Agents/ReasoningLevel.cs` (`ReasoningLevel`,
`ReasoningLevels`, `ReasoningChoices`) and `ReasoningChoiceStore.cs`.

`IndexedDbReasoningStore` (and `reasoningStoreName`, the name of a person's database) have no meaning here: `FileReasoningStore`
keeps the pick in the file the .NET SDK keeps it in.

A Python app and a .NET app of one OS user share the pick: `users/<user>/preferences/reasoning.json` in the data root (the shared
`preferences/reasoning.json` when the server names no user), one JSON object of the agent's slug and the level's wire name
(`{"docs-assistant":"high","other":"none"}`), compact. It holds a preference, not content, so it is not encrypted. Anything
unreadable counts as no pick.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Mapping
from enum import StrEnum
from typing import ClassVar, Final, Protocol, cast

from fadenstack.agents.store_support import dotnet_json
from fadenstack.client.chat.types import ReasoningEffort
from fadenstack.client.storage import paths

__all__ = [
    "REASONING_LEVELS",
    "FileReasoningStore",
    "MemoryReasoningStore",
    "ReasoningChoices",
    "ReasoningLevel",
    "ReasoningStore",
    "parse_reasoning_level",
    "reasoning_effort",
    "reasoning_level_of",
    "reasoning_record",
    "reasoning_wire",
]


class ReasoningLevel(StrEnum):
    """How long a model thinks before it answers: what the person picks in the agent's UI. `AUTO` is the agent's own (nothing is
    sent, or the server's maximum), `OFF` answers at once. .NET: `ReasoningLevel`."""

    AUTO = "auto"
    OFF = "off"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


REASONING_LEVELS: Final[tuple[ReasoningLevel, ...]] = (
    ReasoningLevel.AUTO,
    ReasoningLevel.OFF,
    ReasoningLevel.LOW,
    ReasoningLevel.MEDIUM,
    ReasoningLevel.HIGH,
)
"""All levels, in the order a menu lists them. .NET: `ReasoningLevels.All`."""


def reasoning_wire(level: ReasoningLevel) -> str:
    """The level's name on the wire and in the profile: `auto`, `none`, `low`, `medium` or `high`. .NET: `ToWire`."""
    return "none" if level is ReasoningLevel.OFF else level.value


def parse_reasoning_level(name: object) -> ReasoningLevel | None:
    """The level a name stands for (`off` too, any case, white space around it ignored); None for anything else. .NET:
    `ReasoningLevels.Parse`."""
    if not isinstance(name, str):
        return None
    match name.strip().lower():
        case "auto":
            return ReasoningLevel.AUTO
        case "none" | "off":
            return ReasoningLevel.OFF
        case "low":
            return ReasoningLevel.LOW
        case "medium":
            return ReasoningLevel.MEDIUM
        case "high":
            return ReasoningLevel.HIGH
        case _:
            return None


def reasoning_effort(level: ReasoningLevel) -> ReasoningEffort | None:
    """What a request carries for the level: None for `AUTO`, which sends no field. .NET: `ToEffort`."""
    match level:
        case ReasoningLevel.OFF:
            return ReasoningEffort.NONE
        case ReasoningLevel.LOW:
            return ReasoningEffort.LOW
        case ReasoningLevel.MEDIUM:
            return ReasoningEffort.MEDIUM
        case ReasoningLevel.HIGH:
            return ReasoningEffort.HIGH
        case _:
            return None


def reasoning_level_of(effort: ReasoningEffort | None) -> ReasoningLevel:
    """The level an app's `use_reasoning` comes closest to (`MINIMAL` shows as Low, since it does think; extra high is High).
    .NET: `ReasoningLevels.FromEffort`."""
    match effort:
        case ReasoningEffort.NONE:
            return ReasoningLevel.OFF
        case ReasoningEffort.MINIMAL | ReasoningEffort.LOW:
            return ReasoningLevel.LOW
        case ReasoningEffort.MEDIUM:
            return ReasoningLevel.MEDIUM
        case ReasoningEffort.HIGH | ReasoningEffort.XHIGH:
            return ReasoningLevel.HIGH
        case _:
            return ReasoningLevel.AUTO


def reasoning_record(effort: ReasoningEffort | None) -> str:
    """The wire value a turn's record carries for `effort`, or `auto` when it carries none. .NET: `ReasoningLevels.Record`."""
    return "auto" if effort is None else effort.value


_RANK: Final[Mapping[ReasoningEffort, int]] = {
    ReasoningEffort.NONE: 0,
    ReasoningEffort.MINIMAL: 1,
    ReasoningEffort.LOW: 2,
    ReasoningEffort.MEDIUM: 3,
    ReasoningEffort.HIGH: 4,
    ReasoningEffort.XHIGH: 5,
}

_AUTO_AND_OFF: Final[tuple[ReasoningLevel, ...]] = (ReasoningLevel.AUTO, ReasoningLevel.OFF)
"""The levels left where the model takes no level (`ui.reasoning.effort_levels: false`): the others would send nothing."""


class ReasoningChoices:
    """The levels an agent offers: always Auto and Off, and Low, Medium and High up to the maximum the server may set in the
    agent's profile, `ui.reasoning` (`{"max": "low"}`; the gateway's scale none, minimal, low, medium, high, xhigh or max:
    `minimal` caps at none, the nearest level the SDK can pick, and `max` sets no cap). Without a maximum, or with one that is
    not readable, all five are offered and Auto sends no field. With one, Auto means the maximum. `ui.reasoning.offered: false`
    (a standalone agent on a dialect with no thinking switch, F7) offers no level at all. `ui.reasoning.thinks_when_off`
    (`"lowest"`: Off sends the model's lowest level; `"always"`: the model thinks even when Off, F10) only changes what the Off
    item says. `ui.reasoning.effort_levels: false` (a standalone model that takes no level, such as qwen3 on Ollama) offers only
    Auto and Off. .NET: `ReasoningChoices`."""

    EVERYTHING: ClassVar[ReasoningChoices]
    """All five levels and no maximum: what an agent offers when its profile says nothing usable. TypeScript: `everything`."""
    NONE: ClassVar[ReasoningChoices]
    """No level: the agent's dialect sends no thinking switch, so a pick would change nothing (F7). TypeScript: `none`."""

    __slots__ = ("levels", "max", "thinks_when_off")

    levels: tuple[ReasoningLevel, ...]
    """The levels offered, in menu order."""
    max: ReasoningEffort | None
    """The most the server lets the agent think; None when it sets none."""
    thinks_when_off: str | None
    """The model thinks although Off is sent (the check found it, F10): `lowest` when Off then sends the model's lowest level,
    `always` when it thinks even with the off switch (a chat template has no lower level); None when Off turns it off.
    TypeScript: `thinksWhenOff`."""

    def __init__(
        self, levels: tuple[ReasoningLevel, ...], max: ReasoningEffort | None, thinks_when_off: str | None = None
    ) -> None:
        self.levels = levels
        self.max = max
        self.thinks_when_off = thinks_when_off

    def offers(self, level: ReasoningLevel) -> bool:
        return level in self.levels

    def cap(self, effort: ReasoningEffort | None) -> ReasoningEffort | None:
        """The effort a request carries for `effort`: lowered to the maximum when above it."""
        if effort is not None and self.max is not None and _RANK[effort] > _RANK[self.max]:
            return self.max
        return effort

    @staticmethod
    def from_ui(ui: object) -> ReasoningChoices:
        """Reads `ui.reasoning.max` out of a profile's `ui`; never raises on what a server wrote there. TypeScript: `fromUi`."""
        node = cast("Mapping[str, object]", ui).get("reasoning") if isinstance(ui, Mapping) else None
        fields = cast("Mapping[str, object]", node) if isinstance(node, Mapping) else None
        if fields is not None and fields.get("offered") is False:
            return ReasoningChoices.NONE
        when = fields.get("thinks_when_off") if fields is not None else None
        thinks = when if when in ("lowest", "always") else None
        raw = fields.get("max") if fields is not None else None
        if fields is not None and fields.get("effort_levels") is False:
            # Low, Medium and High would send nothing; a maximum of none still leaves only Off and Auto (which then means Off).
            no_cap = isinstance(raw, str) and raw.strip().lower() in ("none", "minimal")
            return ReasoningChoices(_AUTO_AND_OFF, ReasoningEffort.NONE if no_cap else None, thinks)
        everything = ReasoningChoices(REASONING_LEVELS, None, thinks) if thinks is not None else ReasoningChoices.EVERYTHING
        if not isinstance(raw, str):
            return everything
        name = raw.strip().lower()
        # "max" is the top of the gateway's scale: the server lets the agent think as long as it likes.
        # "minimal" lies between none and low; the SDK's levels have no such step, so the cap is the level below it.
        cap: ReasoningEffort | None
        if name in ("none", "minimal"):
            cap = ReasoningEffort.NONE
        elif name in ("low", "medium", "high", "xhigh"):
            cap = ReasoningEffort(name)
        else:
            cap = None
        if cap is None:
            return everything
        levels = tuple(
            level for level in REASONING_LEVELS if (effort := reasoning_effort(level)) is None or _RANK[effort] <= _RANK[cap]
        )
        return ReasoningChoices(levels, cap, thinks)


ReasoningChoices.EVERYTHING = ReasoningChoices(REASONING_LEVELS, None)
ReasoningChoices.NONE = ReasoningChoices((), None)


class ReasoningStore(Protocol):
    """The level each person picked for each agent, kept on the device (or by the host): a preference, not content. Anything
    unreadable counts as no pick. The SDK's own can also name the agents with a pick (`agents`; the per-app removal and the app
    list use it), which `lists_agents` checks. TypeScript: `ReasoningStore`. .NET: `ReasoningChoiceStore`."""

    async def get(self, agent: str) -> ReasoningLevel | None: ...

    async def set(self, agent: str, level: ReasoningLevel | None) -> None:
        """Keeps the pick; None forgets it."""
        ...


class MemoryReasoningStore:
    """The pick in memory only: gone with the process. TypeScript: `MemoryReasoningStore`."""

    def __init__(self) -> None:
        self._picks: dict[str, ReasoningLevel] = {}

    async def get(self, agent: str) -> ReasoningLevel | None:
        return self._picks.get(agent)

    async def agents(self) -> list[str]:
        return list(self._picks)

    async def set(self, agent: str, level: ReasoningLevel | None) -> None:
        if level is None:
            self._picks.pop(agent, None)
        else:
            self._picks[agent] = level


class FileReasoningStore:
    """The level each person picked for each agent, on this device: one small file in the signed-in user's own folder
    (`users/<user>/preferences/reasoning.json`; the shared `preferences` folder when the server names no user). It holds a
    preference, not content, so it is not encrypted. Anything unreadable counts as no pick. Takes the place of TypeScript's
    `IndexedDbReasoningStore`. .NET: `ReasoningChoiceStore`.

    PARITY: .NET reads a file whose values are not all text, or that is not an object, as no picks at all; so does this store. An
    entry of another agent is kept as it is when this agent's pick is written (as .NET keeps it)."""

    def __init__(self, folder: str | os.PathLike[str] | None = None) -> None:
        """`folder`: the preferences folder; the data root's shared `preferences` by default (the agent passes the person's:
        `user_data_folder("preferences", principal)`)."""
        self._path = os.path.join(os.fspath(folder) if folder is not None else paths.data("preferences"), "reasoning.json")
        self._lock = asyncio.Lock()

    async def get(self, agent: str) -> ReasoningLevel | None:
        async with self._lock:
            picks = await asyncio.to_thread(self._read)
        return parse_reasoning_level(picks.get(agent))

    async def set(self, agent: str, level: ReasoningLevel | None) -> None:
        """Keeps the pick; None forgets it. A file that cannot be written leaves the pick for this run only."""
        async with self._lock:
            await asyncio.to_thread(self._write, agent, level)

    async def agents(self) -> list[str]:
        """The agents with a pick."""
        async with self._lock:
            return list(await asyncio.to_thread(self._read))

    def _write(self, agent: str, level: ReasoningLevel | None) -> None:
        everything = self._read()
        if level is not None:
            everything[agent] = reasoning_wire(level)
        else:
            everything.pop(agent, None)
        try:
            # the user's data may have been deleted (the data removal)
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            with open(self._path, "wb") as stream:
                stream.write(dotnet_json(everything).encode("utf-8"))
        except OSError:
            pass  # the pick still holds for this run; it is just not remembered

    def _read(self) -> dict[str, str | None]:
        try:
            if os.path.isfile(self._path):
                with open(self._path, "rb") as stream:
                    parsed: object = json.loads(stream.read().decode("utf-8-sig"))
                if isinstance(parsed, dict):
                    picks = cast("dict[str, object]", parsed)
                    if all(value is None or isinstance(value, str) for value in picks.values()):
                        return cast("dict[str, str | None]", dict(picks))
        except (ValueError, OSError):
            pass  # damaged or unreadable: no pick
        return {}
