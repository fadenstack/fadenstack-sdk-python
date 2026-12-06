"""The person's skills and switches of a module that does not yet know the person. TypeScript: `@fadenstack/skills`
`personGuard.ts`. .NET: `SkillsModule.OwnFolder` (null until the profile names a person).

PARITY: TypeScript guards a shared IndexedDB database (a profile with no person selects the standalone principal's database).
The folder store has the same hole: a path is the standalone person's until a profile names another. A profile that names no
principal is "not known" here, as in .NET, where `OwnFolder` is null.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable

from fadenstack.agents.user_data import StorePrincipal
from fadenstack.skills.skill_rules import SkillDefinition, SkillRecord
from fadenstack.skills.skill_switches import FileSkillSwitches, SkillSwitches
from fadenstack.skills.store import SkillStore

__all__ = ["PersonGuardedSkillStore", "PersonGuardedSkillSwitches", "PersonSkillSwitches", "SkillsPersonUnknownError"]


class SkillsPersonUnknownError(Exception):
    """A change was asked before the skills module knows whose skills these are: the agent has not started, so it has not read
    the profile that names the person. .NET: "Whose skills these are is not known yet: start the agent first, so that the skills
    module has read its profile."."""

    def __init__(self) -> None:
        super().__init__(
            "Whose skills these are is not known yet: start the agent first, so that the skills module has read its profile."
        )


class PersonGuardedSkillStore:
    """The person's own skills of a module that does not yet know the person (as .NET's `SkillsModule.OwnFolder`, which is null
    until the profile names one): nothing is listed, and a change raises `SkillsPersonUnknownError`, so that no skill is ever
    written to the folder of the wrong person (the standalone principal's, before a governed profile names the real one)."""

    def __init__(self, inner: SkillStore, known: Callable[[], bool]) -> None:
        self._inner = inner
        self._known = known

    async def list(self) -> list[SkillRecord]:
        return await self._inner.list() if self._known() else []

    async def get(self, name: str) -> SkillRecord | None:
        return await self._inner.get(name) if self._known() else None

    async def add(self, skill: SkillDefinition) -> None:
        if not self._known():
            raise SkillsPersonUnknownError
        await self._inner.add(skill)

    async def save(self, skill: SkillDefinition, previous_name: str | None = None) -> None:
        if not self._known():
            raise SkillsPersonUnknownError
        keeper = getattr(self._inner, "save", None)
        if keeper is not None:
            await keeper(skill, previous_name)
            return
        await self._inner.add(skill)
        if previous_name is not None and previous_name != skill.name:
            await self._inner.remove(previous_name)

    async def remove(self, name: str) -> bool:
        if not self._known():
            raise SkillsPersonUnknownError
        return await self._inner.remove(name)

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        return self._inner.on_changed(listener)

    def close(self) -> None:
        self._inner.close()


class PersonSkillSwitches:
    """The switches in the file of the person the profile names now (`FileSkillSwitches.for_user`); a new person gets theirs."""

    def __init__(self, principal: Callable[[], StorePrincipal | None]) -> None:
        self._principal = principal

    def _current(self) -> FileSkillSwitches:
        principal = self._principal()
        return FileSkillSwitches.for_user("standalone" if principal is None else principal.user_id)

    async def disabled(self) -> frozenset[str]:
        return await self._current().disabled()

    async def is_enabled(self, name: str) -> bool:
        return await self._current().is_enabled(name)

    async def set(self, name: str, enabled: bool) -> bool:
        return await self._current().set(name, enabled)

    def close(self) -> None:
        """Nothing is held open."""


class PersonGuardedSkillSwitches:
    """The person's switches of a module that does not yet know the person: every skill is on, and a change raises."""

    def __init__(self, inner: SkillSwitches, known: Callable[[], bool]) -> None:
        self._inner = inner
        self._known = known

    async def disabled(self) -> frozenset[str]:
        return await self._inner.disabled() if self._known() else frozenset()

    async def is_enabled(self, name: str) -> bool:
        return await self._inner.is_enabled(name) if self._known() else True

    async def set(self, name: str, enabled: bool) -> bool:
        if not self._known():
            raise SkillsPersonUnknownError
        return await self._inner.set(name, enabled)

    def close(self) -> None:
        closer = getattr(self._inner, "close", None)
        if closer is not None:
            with contextlib.suppress(Exception):
                closer()
