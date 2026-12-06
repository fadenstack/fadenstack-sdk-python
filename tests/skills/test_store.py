"""The person's own skills: in memory, and in their folder (the .NET folder store; TypeScript keeps them in IndexedDB).
TypeScript: `packages/skills/test/store.test.ts`.

PARITY: `IndexedDbSkillStore` is `FolderSkillStore`, so the cases keep their intent against the folder (`users/<user>/skills`).
A record read back from a folder is a mapping with the fields of the skill (see `fadenstack.skills.store`), so the cases read
the names through `fields_of`. A database per principal is a folder per principal. A principal given as a function that gives none
selects the standalone person's folder, where TypeScript selects the shared database `fadenstack-skills`; the case keeps its
steps.

Not portable (no IndexedDB on a device): the case "works again after the person's data was deleted while it was open" keeps its
intent (the folder deleted while the store is open); `databaseName` has no counterpart (the folder is asserted); "opens in memory
where there is no IndexedDB" becomes "`open_skill_store` gives the folder store"; the databases listed by the IndexedDB factory
become the folders on disk.
"""

# ruff: noqa: ASYNC240

from __future__ import annotations

import dataclasses
import os
import shutil

import pytest

from fadenstack.agents.user_data import PrincipalIds
from fadenstack.client.storage import paths
from fadenstack.skills import (
    FolderSkillStore,
    MemorySkillStore,
    SkillRuleError,
    SkillStore,
    open_skill_store,
    skills_module,
)
from fadenstack.skills.skill_rules import SkillRecord, fields_of

from .rig import ask, calls, standalone, standard


async def names(store: SkillStore) -> list[str]:
    return [str((fields_of(s) or {})["name"]) for s in await store.list()]


async def description_of(store: SkillStore, name: str) -> object:
    record = await store.get(name)
    return None if record is None else (fields_of(record) or {}).get("description")


def folder_of(user_id: str) -> str:
    return os.path.join(paths.user_folder(user_id), "skills")


async def test_adds_lists_and_removes_a_skill_by_name() -> None:
    store = FolderSkillStore()

    await store.add(standard("zeta-skill"))
    await store.add(standard("alpha-skill", "Alpha."))
    await store.add(standard("alpha-skill", "Alpha again."))  # the same name replaces

    assert await names(store) == ["alpha-skill", "zeta-skill"]
    assert await description_of(store, "alpha-skill") == "Alpha again."
    assert await store.get("nothing") is None
    assert await store.remove("zeta-skill") is True
    assert await store.remove("zeta-skill") is False
    assert await names(store) == ["alpha-skill"]
    store.close()


async def test_works_again_after_the_persons_data_was_deleted_while_it_was_open() -> None:
    store = FolderSkillStore()
    await store.add(standard())
    shutil.rmtree(paths.user_folder("standalone"))

    assert await store.list() == []
    await store.add(standard())
    assert await names(store) == ["house-style"]
    store.close()


async def test_keeps_the_skills_for_the_next_time_the_store_is_opened() -> None:
    first = FolderSkillStore()
    await first.add(standard())
    first.close()

    second = FolderSkillStore()

    assert await names(second) == ["house-style"]
    record = await second.get("house-style")
    assert record is not None
    resources = (fields_of(record) or {})["resources"]
    assert isinstance(resources, dict)
    assert list(resources) == ["references/tone.md"]  # pyright: ignore[reportUnknownArgumentType]
    assert isinstance(resources["references/tone.md"], str)  # pyright: ignore[reportUnknownVariableType]
    second.close()


async def test_keeps_a_folder_per_principal_and_standalone_is_its_own_principal() -> None:
    standalone_store = FolderSkillStore()
    ana = FolderSkillStore(principal=PrincipalIds(tenant_id="t 1", user_id="ana/1"))
    ben = FolderSkillStore(principal=PrincipalIds(tenant_id="t 1", user_id="ben"))
    shared = FolderSkillStore(principal=None)  # no principal given: the standalone one

    assert standalone_store.folder == folder_of("standalone")
    assert ana.folder == folder_of("ana/1")
    assert ben.folder != ana.folder
    await ana.add(standard("ana-skill"))
    await ben.add(standard("ben-skill"))

    assert await names(ana) == ["ana-skill"]
    assert await names(ben) == ["ben-skill"]
    assert await standalone_store.list() == []
    assert shared.folder == folder_of("standalone")
    for store in (standalone_store, ana, ben, shared):
        store.close()


async def test_follows_a_principal_that_is_given_as_a_function_and_opens_the_other_folder_when_it_changes() -> None:
    principal: PrincipalIds | None = PrincipalIds(tenant_id="t", user_id="one")
    store = FolderSkillStore(principal=lambda: principal)
    await store.add(standard("one-skill"))

    principal = None  # a server that names no user: here the standalone person's folder (see the module's PARITY note)
    assert store.folder == folder_of("standalone")
    assert await store.list() == []
    principal = PrincipalIds(tenant_id="t", user_id="one")

    assert await names(store) == ["one-skill"]
    store.close()


async def test_refuses_a_skill_that_breaks_the_six_field_rule_and_keeps_nothing_of_it() -> None:
    store = FolderSkillStore()
    broken: SkillRecord = {**(fields_of(standard()) or {}), "extra": 1}

    with pytest.raises(SkillRuleError):
        await store.add(broken)  # pyright: ignore[reportArgumentType]
    with pytest.raises(SkillRuleError, match="lowercase letters"):
        await store.add(standard("Bad_Name"))
    with pytest.raises(SkillRuleError, match="1,024"):
        await store.add(standard("long", "x" * 1025))
    with pytest.raises(SkillRuleError):
        await store.add(None)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]

    assert await store.list() == []
    assert not os.path.exists(folder_of("standalone"))
    store.close()


@pytest.mark.parametrize("kind", ["memory", "folder"])
async def test_tells_the_listeners_about_a_change_and_not_about_a_removal_of_nothing(kind: str) -> None:
    store: SkillStore = MemorySkillStore() if kind == "memory" else FolderSkillStore()
    changes = 0

    def listener() -> None:
        nonlocal changes
        changes += 1

    stop = store.on_changed(listener)

    await store.add(standard())
    await store.remove("nothing")
    await store.remove("house-style")
    stop()
    await store.add(standard())

    assert changes == 2
    store.close()


async def test_gives_a_skill_back_as_it_was_stored_not_as_the_same_object() -> None:
    store = MemorySkillStore()
    resources = {"references/tone.md": "Warm."}
    skill = dataclasses.replace(standard(), resources=resources)
    await store.add(skill)

    resources["references/tone.md"] = "Changed after."  # the skill holds a copy
    with pytest.raises(dataclasses.FrozenInstanceError):
        skill.description = "Changed after."  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]

    assert await description_of(store, "house-style") == "Writes customer replies in the house style."
    kept = await store.get("house-style")
    assert kept is not None
    assert (fields_of(kept) or {})["resources"] == {"references/tone.md": "Warm."}


async def test_open_skill_store_gives_the_persons_folder() -> None:
    store = open_skill_store()

    assert isinstance(store, FolderSkillStore)
    await store.add(standard())
    assert await names(store) == ["house-style"]
    assert os.path.isfile(os.path.join(folder_of("standalone"), "house-style", "SKILL.md"))


async def test_is_the_modules_default_store_in_the_standalone_persons_folder() -> None:
    module = skills_module()
    rig = standalone(module=module)
    await ask(rig, "Hello")  # the agent starts: the module learns the person (standalone) from the profile
    assert module.store is not None
    await module.store.add(standard("kept-on-device"))

    await ask(rig, "Hi")

    assert "kept-on-device" in (calls(rig.fake)[-1].instructions or "")
    assert os.listdir(folder_of("standalone")) == ["kept-on-device"]  # the skills; no switch was set, so no switches file
    assert not os.path.exists(os.path.join(paths.user_folder("standalone"), "preferences", "skills.json"))
    module.store.close()
