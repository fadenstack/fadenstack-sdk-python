"""The person's on/off switch per skill: in memory, in their file (the .NET file; TypeScript keeps them in IndexedDB), and
honoured by the module. TypeScript: `packages/skills/test/skillSwitches.test.ts`.

PARITY: `IndexedDbSkillSwitches` is `FileSkillSwitches` (`users/<user>/preferences/skills.json`), so the cases keep their intent
against the file. The principal that is a function is `PersonSkillSwitches`; one that gives none selects the standalone person's
file, where TypeScript selects the shared database. `databaseName` has no counterpart (the path is asserted).

Not portable (no IndexedDB on a device): "work again after the person's data was deleted while they were open" keeps its intent
(the file deleted); "are picked by openSkillSwitches where there is an IndexedDB, and memory where there is not" becomes "are the
file".
"""

from __future__ import annotations

import os
from pathlib import Path

from fadenstack.agents.user_data import PrincipalIds
from fadenstack.client.storage import paths
from fadenstack.skills import (
    FileSkillSwitches,
    FolderSkillStore,
    MemorySkillStore,
    MemorySkillSwitches,
    SkillDefinition,
    open_skill_switches,
    skills_module,
)
from fadenstack.skills.person_guard import PersonSkillSwitches

from .rig import Entries, Rig, ask, calls, standalone, standard

BUNDLED_SLIDE_DESIGN = SkillDefinition(
    name="slide-design",
    description="Designs a slide.",
    body="Use one idea per slide.",
    resources={"layouts": "Title, then two columns."},
    faden_yaml="trigger_rules:\n  keywords:\n    - slide\n    - deck\n",
)


def instructions_of(rig: Rig, index: int = 0) -> str:
    return calls(rig.fake)[index].instructions or ""


def switch_file(user_id: str) -> str:
    return os.path.join(paths.user_folder(user_id), "preferences", "skills.json")


async def test_memory_switches_keep_a_skill_on_until_it_is_switched_off_and_say_whether_a_switch_changed_anything() -> None:
    switches = MemorySkillSwitches()

    assert await switches.is_enabled("a-skill") is True
    assert await switches.set("a-skill", False) is True
    assert await switches.set("a-skill", False) is False
    assert await switches.is_enabled("a-skill") is False
    assert list(await switches.disabled()) == ["a-skill"]
    assert await switches.set("a-skill", True) is True
    assert await switches.set("a-skill", True) is False
    assert len(await switches.disabled()) == 0


async def test_file_switches_work_again_after_the_persons_data_was_deleted_while_they_were_open() -> None:
    switches = FileSkillSwitches.for_user("standalone")
    await switches.set("a-skill", False)
    os.remove(switch_file("standalone"))

    assert await switches.is_enabled("a-skill") is True
    assert await switches.set("a-skill", False) is True
    switches.close()


async def test_file_switches_are_kept_and_survive_a_new_instance_on_the_same_file() -> None:
    first = FileSkillSwitches.for_user("standalone")
    assert await first.is_enabled("a-skill") is True
    assert await first.set("a-skill", False) is True
    assert await first.set("a-skill", False) is False
    first.close()

    second = FileSkillSwitches.for_user("standalone")

    assert await second.is_enabled("a-skill") is False
    assert await second.is_enabled("another") is True
    assert list(await second.disabled()) == ["a-skill"]
    assert await second.set("a-skill", True) is True
    assert await FileSkillSwitches.for_user("standalone").is_enabled("a-skill") is True
    second.close()


async def test_file_switches_are_kept_per_person_two_people_on_one_account_do_not_see_each_others() -> None:
    standalone_switches = FileSkillSwitches.for_user("standalone")
    ana = FileSkillSwitches.for_user("ana/1")
    ben = FileSkillSwitches.for_user("ben")

    assert standalone_switches.path == switch_file("standalone")
    assert ana.path == switch_file("ana/1")
    await ana.set("shared-name", False)
    await ben.set("ben-only", False)

    assert list(await ana.disabled()) == ["shared-name"]
    assert list(await ben.disabled()) == ["ben-only"]
    assert await ben.is_enabled("shared-name") is True
    assert len(await standalone_switches.disabled()) == 0


async def test_file_switches_follow_a_principal_given_as_a_function_and_open_the_other_persons_file_when_it_changes() -> None:
    principal: PrincipalIds | None = PrincipalIds(tenant_id="t", user_id="one")
    switches = PersonSkillSwitches(lambda: principal)

    await switches.set("a-skill", False)
    principal = PrincipalIds(tenant_id="t", user_id="two")
    assert await switches.is_enabled("a-skill") is True
    principal = PrincipalIds(tenant_id="t", user_id="one")
    assert await switches.is_enabled("a-skill") is False
    principal = None  # a server that names no user: here the standalone person's file (see the module's PARITY note)
    assert await switches.is_enabled("a-skill") is True


async def test_file_switches_see_a_change_made_through_another_instance_on_the_same_file() -> None:
    here = FileSkillSwitches.for_user("standalone")
    there = FileSkillSwitches.for_user("standalone")

    await there.set("a-skill", False)

    assert await here.is_enabled("a-skill") is False


def test_open_skill_switches_gives_the_persons_file() -> None:
    switches = open_skill_switches()

    assert isinstance(switches, FileSkillSwitches)
    assert switches.path == switch_file("standalone")


async def test_the_module_does_not_list_an_off_own_skill_nor_an_off_bundled_skill() -> None:
    store = MemorySkillStore()
    await store.add(standard("house-style"))
    await store.add(standard("nda-review", "Reviews NDAs."))
    switches = MemorySkillSwitches()
    rig = standalone(module=skills_module(store=store, switches=switches, bundled=[BUNDLED_SLIDE_DESIGN]))

    await ask(rig, "First slide.")
    await switches.set("house-style", False)
    await switches.set("slide-design", False)
    await ask(rig, "Second slide.")
    await switches.set("house-style", True)
    await ask(rig, "Third slide.")

    assert "<name>house-style</name>" in instructions_of(rig, 0)
    assert "<name>slide-design</name>" in instructions_of(rig, 0)
    assert "house-style" not in instructions_of(rig, 1)
    assert "slide-design" not in instructions_of(rig, 1)
    assert "<name>nda-review</name>" in instructions_of(rig, 1)
    assert "<name>house-style</name>" in instructions_of(rig, 2)
    assert "slide-design" not in instructions_of(rig, 2)


async def test_the_module_does_not_let_a_skill_of_the_persons_take_the_name_of_an_off_bundled_skill_meanwhile() -> None:
    store = MemorySkillStore()
    await store.add(SkillDefinition(name="slide-design", description="Mine, with a bundled name.", body="Mine."))
    switches = MemorySkillSwitches()
    await switches.set("slide-design", False)
    rig = standalone(module=skills_module(store=store, switches=switches, bundled=[BUNDLED_SLIDE_DESIGN]))

    await ask(rig, "hello")

    assert "slide-design" not in instructions_of(rig)


async def test_the_module_reads_switches_kept_in_a_file_the_same_way(tmp_path: Path) -> None:
    store = FolderSkillStore(folder=tmp_path / "skills")
    await store.add(standard("house-style"))
    await store.add(standard("kept-own", "Still on."))  # a skill of the person's that stays on, so that the skills are listed
    switches = FileSkillSwitches(tmp_path / "skills.json")
    await switches.set("house-style", False)
    await switches.set("slide-design", False)
    other = SkillDefinition(name="other-bundled", description="Another.", body="B")
    rig = standalone(module=skills_module(store=store, switches=switches, bundled=[BUNDLED_SLIDE_DESIGN, other]))

    await ask(rig, "A slide, please.")

    assert "<name>other-bundled</name>" in instructions_of(rig)
    assert "house-style" not in instructions_of(rig)
    assert "slide-design" not in instructions_of(rig)
    store.close()
    switches.close()


async def test_the_module_keeps_its_default_switches_in_the_persons_file_where_the_workshop_sets_them() -> None:
    module = skills_module(bundled=[BUNDLED_SLIDE_DESIGN])
    rig = standalone(module=module)
    await ask(rig, "Hello")  # the agent starts: the module learns the person (standalone) from the profile
    assert module.switches is not None

    await module.workshop().set_enabled("slide-design", False)
    await ask(rig, "A slide, please.")

    assert "slide-design" not in instructions_of(rig, 0)
    assert list(await FileSkillSwitches.for_user("standalone").disabled()) == ["slide-design"]


async def test_the_module_lists_every_skill_when_the_app_keeps_no_switches() -> None:
    module = skills_module(store=False, switches=False, bundled=[BUNDLED_SLIDE_DESIGN])
    rig = standalone(module=module)

    await ask(rig, "A slide, please.")

    assert module.switches is None
    assert "slide-design" in instructions_of(rig)


_ = Entries
