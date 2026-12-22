"""The module knows the person from the profile's principal once the agent has asked for tools, whatever the policy says;
before that it lists the bundled skills only and refuses a change (as .NET's `SkillsModule`). TypeScript:
`packages/skills/test/personKnown.test.ts`.

PARITY: TypeScript lists the IndexedDB databases that were made (`factory.databases()`); here the folders on disk are looked at
(`users/<user>/skills`). A case that asserts "no database was made for a wrong person" asserts that no folder was made.
"""

# ruff: noqa: ASYNC240

from __future__ import annotations

import os

import pytest

from fadenstack.agents.skill_authoring import SkillSaveStatus, create_skill_document
from fadenstack.client.storage import paths
from fadenstack.skills import (
    MemorySkillStore,
    SkillDefinition,
    SkillsModule,
    SkillsPersonUnknownError,
    skills_module,
)

from ..agents.agent_level_support import agent_for, gateway_with
from .rig import ask, calls, standalone, standard

BUNDLED_SLIDE_DESIGN = SkillDefinition(
    name="slide-design",
    description="Designs a slide.",
    body="Use one idea per slide.",
    resources={"layouts": "Title, then two columns."},
    faden_yaml="trigger_rules:\n  keywords:\n    - slide\n    - deck\n",
)


def skills_folder(user_id: str) -> str:
    return os.path.join(paths.user_folder(user_id), "skills")


def governed_as(agent: dict[str, object], module: SkillsModule):
    gateway = gateway_with(agent)
    return agent_for(gateway, configure=lambda builder: builder.use(module))


async def test_governed_before_the_agent_starts_a_save_is_refused_and_nothing_is_written_and_only_bundled_skills_are_listed() -> (
    None
):
    module = skills_module(bundled=[BUNDLED_SLIDE_DESIGN])
    workshop = module.workshop()
    assert module.store is not None
    assert module.switches is not None

    saved = await workshop.save(create_skill_document(name="mine", description="Mine.", instructions="Body."))
    with pytest.raises(SkillsPersonUnknownError):
        await module.store.add(standard("mine"))
    with pytest.raises(SkillsPersonUnknownError, match="Whose skills these are is not known yet: start the agent first"):
        await module.store.add(standard("mine"))
    with pytest.raises(SkillsPersonUnknownError):
        await module.switches.set("slide-design", False)

    assert saved.status != SkillSaveStatus.SAVED
    assert await module.store.list() == []
    assert [e.name for e in await workshop.list()] == ["slide-design"]
    assert not os.path.exists(os.path.join(paths.data_root(), "users"))  # no folder was made for a wrong person


async def test_governed_after_the_agent_started_the_governed_persons_folder() -> None:
    module = skills_module(bundled=[BUNDLED_SLIDE_DESIGN])
    agent = await governed_as({"local_skills": {"mode": "allow"}}, module)
    await agent.start()
    assert module.store is not None

    await module.store.add(standard("annas"))
    await (await agent.start_session()).send("Hi")

    assert os.listdir(skills_folder(paths.server_user_id("https://faden.test", "user-1"))) == ["annas"]
    assert "annas" in module.skill_names
    await agent.dispose()


async def test_governed_with_local_skills_off_the_module_still_knows_the_person_and_offers_the_model_none_of_their_skills() -> (
    None
):
    module = skills_module(bundled=[BUNDLED_SLIDE_DESIGN])
    agent = await governed_as({"local_skills": {"mode": "disable"}}, module)
    await agent.start()
    assert module.store is not None

    await module.store.add(standard("annas"))  # an editor can work on the person's skills
    assert os.listdir(skills_folder(paths.server_user_id("https://faden.test", "user-1"))) == ["annas"]
    await (await agent.start_session()).send("Hi")

    assert module.instructions is None
    assert module.skill_names == [BUNDLED_SLIDE_DESIGN.name]  # built-in skills have their own switch; none of the person's
    await agent.dispose()


async def test_standalone_the_standalone_persons_folder() -> None:
    module = skills_module()
    rig = standalone(module=module)
    assert module.store is not None
    with pytest.raises(SkillsPersonUnknownError):
        await module.store.add(standard("early"))

    await ask(rig, "Hello")
    await module.store.add(standard("kept"))

    assert os.listdir(skills_folder("standalone")) == ["kept"]
    await ask(rig, "Hi")
    assert "kept" in (calls(rig.fake)[-1].instructions or "")


async def test_a_store_the_app_passes_is_the_apps_own_whoever_the_person_is() -> None:
    own = MemorySkillStore()
    mine = skills_module(store=own, switches=False)
    assert mine.store is not None

    await mine.store.add(standard("app-skill"))

    assert [getattr(s, "name") for s in await own.list()] == ["app-skill"]  # noqa: B009
