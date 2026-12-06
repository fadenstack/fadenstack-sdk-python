"""The person's on/off switch per skill, kept on this device. TypeScript: `@fadenstack/skills` `skillSwitches.ts`. .NET:
`Fadenstack.Skills/SkillSwitches.cs` (`ISkillSwitches`, `MemorySkillSwitches`, `FileSkillSwitches`).

A skill is on until it is switched off. The module does not list an off skill for the model (`SkillsModule(switches=...)`), and
the editor shows and sets it.

PARITY: TypeScript keeps the switches in an IndexedDB database (`IndexedDbSkillSwitches`, one record per switched-off skill). A
browser's database has no counterpart on a device, so `FileSkillSwitches` is the .NET file, so that a Python app and a .NET app
on one device share a person's switches: `users/<user>/preferences/skills.json` in the SDK's data folder, `{"disabled":
["name", ...]}`, compact, the names in ordinal order, written to a temporary file and moved into place. A file of 256 KiB or
more, or one that cannot be read, means every skill is on; one that cannot be written keeps the change for this run only. The
file is read on every call, so a change another program made is seen. `IndexedDbSkillSwitches` is `FileSkillSwitches` here and
`IndexedDbSkillSwitchesOptions` has no counterpart (the person comes from the profile, or `for_user`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import threading
import uuid
from typing import Final, Protocol, cast

from fadenstack.agents.store_support import dotnet_json
from fadenstack.client.storage import paths

__all__ = ["FileSkillSwitches", "MemorySkillSwitches", "SkillSwitches", "open_skill_switches"]

_MAX_FILE_BYTES: Final = 256 * 1024
_GATE: Final = threading.Lock()


class SkillSwitches(Protocol):
    """The person's on/off switch per skill, kept on this device. A skill is on until it is switched off."""

    async def disabled(self) -> frozenset[str]:
        """The names switched off."""
        ...

    async def is_enabled(self, name: str) -> bool:
        """TypeScript: `isEnabled`."""
        ...

    async def set(self, name: str, enabled: bool) -> bool:
        """Switches a skill on or off; whether that changed anything."""
        ...


class MemorySkillSwitches:
    """Switches kept for as long as the process lives (tests, a host that keeps nothing)."""

    def __init__(self) -> None:
        self._off: set[str] = set()

    async def disabled(self) -> frozenset[str]:
        return frozenset(self._off)

    async def is_enabled(self, name: str) -> bool:
        return name not in self._off

    async def set(self, name: str, enabled: bool) -> bool:
        if enabled:
            if name in self._off:
                self._off.discard(name)
                return True
            return False
        if name in self._off:
            return False
        self._off.add(name)
        return True


class FileSkillSwitches:
    """The switches in a JSON file, `{"disabled": ["name", ...]}`; a person's own are beside their skills (`for_user`). A file
    that cannot be read means every skill is on; one that cannot be written keeps the change for this run only. .NET:
    `FileSkillSwitches`. TypeScript: `IndexedDbSkillSwitches` (see the module's PARITY note)."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        if path is None:  # pyright: ignore[reportUnnecessaryComparison]
            raise TypeError("A path is required.")
        self.path: str = os.fspath(path)
        self._cache: set[str] | None = None
        self._unsaved = False

    @classmethod
    def for_user(cls, user_id: str) -> FileSkillSwitches:
        """A person's switches: `users/<user>/preferences/skills.json` in the SDK's data folder, deleted with their data. The
        folder is made when a switch is saved. .NET: `ForUser`."""
        return cls(os.path.join(paths.user_folder(user_id), "preferences", "skills.json"))

    async def disabled(self) -> frozenset[str]:
        return await asyncio.to_thread(self._disabled)

    async def is_enabled(self, name: str) -> bool:
        return name not in await self.disabled()

    async def set(self, name: str, enabled: bool) -> bool:
        return await asyncio.to_thread(self._set, name, enabled)

    def close(self) -> None:
        """Nothing is held open."""

    def _disabled(self) -> frozenset[str]:
        with _GATE:
            return frozenset(self._load())

    def _set(self, name: str, enabled: bool) -> bool:
        with _GATE:
            off = self._load()
            if enabled:
                if name not in off:
                    return False
                off.discard(name)
            else:
                if name in off:
                    return False
                off.add(name)
            temporary = f"{self.path}.{uuid.uuid4().hex}.tmp"
            try:
                os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
                content = dotnet_json({"disabled": sorted(off, key=lambda n: n.encode("utf-8"))})
                with open(temporary, "w", encoding="utf-8", newline="") as stream:
                    stream.write(content)
                os.replace(temporary, self.path)
                self._unsaved = False
            except OSError:
                self._unsaved = True  # kept for this run
                with contextlib.suppress(OSError):
                    os.remove(temporary)
            self._cache = off
            return True

    def _load(self) -> set[str]:
        # The file is read on every call so that a change another program made is seen; it is small.
        if self._unsaved and self._cache is not None:
            return set(self._cache)
        off: set[str] = set()
        try:
            if os.path.isfile(self.path) and os.path.getsize(self.path) < _MAX_FILE_BYTES:
                with open(self.path, "rb") as stream:
                    root: object = json.loads(stream.read().decode("utf-8-sig"))
                if isinstance(root, dict):
                    listed = cast("dict[str, object]", root).get("disabled")
                    if isinstance(listed, list):
                        off.update(item for item in cast("list[object]", listed) if isinstance(item, str))
        except (
            OSError,
            ValueError,
            RecursionError,
        ):  # RecursionError: JSON nested deeper than the parser goes (.NET: JsonException)
            return set(self._cache) if self._cache is not None else off
        self._cache = set(off)
        return off


def open_skill_switches(*, user_id: str | None = None) -> SkillSwitches:
    """The person's switches in their file (`user_id`; standalone when not given). TypeScript: `openSkillSwitches`, which picks
    IndexedDB where there is one and memory where there is not; a device always has files, so this gives the file."""
    return FileSkillSwitches.for_user("standalone" if user_id is None else user_id)
