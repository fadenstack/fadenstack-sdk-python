"""A workshop over a store in memory, the switches in memory and a bundled skill (the .NET tests' `WorkshopRig`,
without a folder). TypeScript: `packages/skills/test/workshopRig.ts`.

PARITY: a record a store holds is a `SkillDefinition` or a mapping with `snake_case` keys (see
`fadenstack.skills.skill_rules`), so `RawSkillStore` keeps what it is given, mappings included.
`FailingStore` overrides `add` and `save` as TypeScript's does.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from fadenstack.agents.skill_authoring import (
    OrganisationSkills,
    SkillDocument,
    SkillExtensionFields,
    SkillFile,
    create_extension_fields,
    create_skill_document,
)
from fadenstack.skills import (
    MemorySkillStore,
    MemorySkillSwitches,
    SkillDefinition,
    SkillsModule,
    SkillStore,
    StoreSkillWorkshop,
    skills_module,
)
from fadenstack.skills.skill_rules import SkillRecord

GOOD_SKILL_MD = "---\nname: contract-review\ndescription: Reviews a contract clause by clause.\n---\n## Goal\nReview it.\n"

BUNDLED_SLIDE_DESIGN = SkillDefinition(
    name="slide-design",
    description="Designs a slide.",
    body="Use one idea per slide.",
    resources={"layouts": "Title, then two columns."},
    faden_yaml="trigger_rules:\n  keywords:\n    - slide\n    - deck\n",
)
"""The bundled skill of the rig: its name is taken, its resource is a file called `layouts`, its faden.yaml keys on slide and
deck."""


def doc(name: str = "contract-review", description: str = "Reviews a contract clause by clause.", **more: Any) -> SkillDocument:
    """A document with a body, as `WorkshopRig.Doc`."""
    changes: dict[str, Any] = {
        "name": name,
        "description": description,
        "instructions": "## Goal\nReview the contract.\n\n## Procedure\n1. Read each clause.\n2. Flag the risky ones.\n",
        **more,
    }
    return create_skill_document(**changes)


def fields(**changes: Any) -> SkillExtensionFields:
    return create_extension_fields(**changes)


def text_file(path: str, content: str) -> SkillFile:
    return SkillFile(path, content.encode("utf-8"))


def binary_file(path: str, content: list[int]) -> SkillFile:
    return SkillFile(path, bytes(content))


def fields_of_record(record: SkillRecord | None) -> dict[str, object]:
    """The fields a record has (a definition's that are set; a mapping's keys)."""
    from fadenstack.skills.skill_rules import fields_of  # noqa: PLC0415

    return fields_of(record) or {}


class RawSkillStore:
    """A store that keeps a record as it is given, however it breaks the rules (a store written by another version, or by hand).
    It has no `save` of its own."""

    def __init__(self) -> None:
        self.records: dict[str, SkillRecord] = {}
        self.fail_writes = False
        self._listeners: list[Callable[[], None]] = []

    async def list(self) -> list[SkillRecord]:
        return list(self.records.values())

    async def get(self, name: str) -> SkillRecord | None:
        return self.records.get(name)

    async def add(self, skill: SkillDefinition) -> None:
        if self.fail_writes:
            raise RuntimeError("the disk is full")
        self.records[skill.name] = skill
        for listener in list(self._listeners):
            listener()

    async def remove(self, name: str) -> bool:
        return self.records.pop(name, None) is not None

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        return unsubscribe

    def close(self) -> None:
        return None


class FailingStore(MemorySkillStore):
    """A store of which every write fails at the end, after it has looked at the skill: nothing of it is kept."""

    async def add(self, skill: SkillDefinition) -> None:
        raise RuntimeError("the write failed")

    async def save(self, skill: SkillDefinition, previous_name: str | None = None) -> None:
        raise RuntimeError("the write failed")


@dataclass(slots=True)
class Changes:
    count: int = 0


@dataclass(slots=True)
class WorkshopRig:
    store: SkillStore
    switches: MemorySkillSwitches
    module: SkillsModule
    workshop: StoreSkillWorkshop
    changes: Changes = field(default_factory=Changes)


def workshop_rig(store: SkillStore | None = None, organisation: OrganisationSkills | None = None) -> WorkshopRig:
    """The rig: the module over the store and the switches, and its workshop. `changes` counts the module's own refreshes."""
    kept: SkillStore = store if store is not None else MemorySkillStore()
    switches = MemorySkillSwitches()
    module = skills_module(store=kept, switches=switches, bundled=[BUNDLED_SLIDE_DESIGN])
    changes = Changes()

    def count() -> None:
        changes.count += 1

    module.on_changed(count)
    workshop = module.workshop(organisation=organisation)
    return WorkshopRig(kept, switches, module, workshop, changes)


_ = replace
