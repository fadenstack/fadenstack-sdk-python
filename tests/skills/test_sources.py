"""The sources: bundled skills and the person's own, listed together. Port of the .NET `SkillSourcesTests`.

TypeScript: `packages/skills/test/sources.test.ts`.

PARITY: the case "reads the sources once per refresh, not on every turn" replaces `store.list` on the object in TypeScript; here
a subclass of `MemorySkillStore` counts the reads.
"""

from __future__ import annotations

from fadenstack.skills import MemorySkillStore, SkillDefinition, SkillStore, skills_module
from fadenstack.skills.skill_rules import SkillRecord
from fadenstack.testing.open_ai_fake import OpenAiFake

from .rig import ask, call, calls, standalone, standard


async def test_loads_a_bundled_skill_and_reads_its_resource_without_any_store() -> None:
    rig = standalone(
        skills={
            "bundled": [
                SkillDefinition(
                    name="slide-design",
                    description="Designs a slide.",
                    body="Use one idea per slide.",
                    resources={"layouts": "Title, then two columns."},
                )
            ]
        }
    )
    rig.fake.answers.append(call("load_skill", {"skillName": "slide-design"}, "c1"))  # type: ignore[arg-type]
    rig.fake.answers.append(call("read_skill_resource", {"skillName": "slide-design", "resourceName": "layouts"}, "c2"))  # type: ignore[arg-type]
    rig.fake.answers.append(OpenAiFake.text("Done."))  # type: ignore[arg-type]

    await ask(rig, "Make a slide.")

    all_calls = calls(rig.fake)
    assert "slide-design" in (all_calls[0].instructions or "")
    assert "Use one idea per slide." in " ".join(all_calls[1].tool_results)
    assert "Title, then two columns." in " ".join(all_calls[2].tool_results)
    assert rig.asked == []


async def test_lists_the_persons_skills_with_the_bundled_ones_and_a_bundled_name_is_not_taken_by_a_stored_skill() -> None:
    store = MemorySkillStore()
    await store.add(standard("house-style", "From the store."))
    await store.add(standard("store-only"))
    await store.add(standard("extra-skill"))
    rig = standalone(
        skills={
            "store": store,
            "bundled": [SkillDefinition(name="house-style", description="From the app.", body="Bundled body.")],
        }
    )
    rig.fake.answers.append(call("load_skill", {"skillName": "house-style"}))  # type: ignore[arg-type]

    await ask(rig, "Hi")

    all_calls = calls(rig.fake)
    instructions = all_calls[0].instructions or ""
    assert "store-only" in instructions
    assert "extra-skill" in instructions
    assert "From the app." in instructions
    assert "From the store." not in instructions
    assert "Bundled body." in " ".join(all_calls[1].tool_results)


async def test_reads_only_the_resources_the_skill_lists() -> None:
    rig = standalone(skills={"bundled": [standard()]})
    rig.fake.answers.append(call("read_skill_resource", {"skillName": "house-style", "resourceName": "scripts/check.py"}))  # type: ignore[arg-type]

    await ask(rig, "Hi")

    assert "Resource 'scripts/check.py' not found in skill 'house-style'" in " ".join(calls(rig.fake)[1].tool_results)


async def test_offers_a_skill_added_later_from_the_next_turn_after_refresh() -> None:
    module = skills_module(store=MemorySkillStore(), bundled=[standard()])
    rig = standalone(module=module)
    agent = rig.builder.build()
    session = await agent.start_session()

    await session.send("First.")
    module.refresh()  # no change: the skills are read again, the same ones
    assert module.store is not None
    await module.store.add(standard("added-later"))  # the store tells the module: the next turn reads the sources again
    await session.send("Second.")

    all_calls = calls(rig.fake)
    assert "added-later" not in (all_calls[0].instructions or "")
    assert "added-later" in (all_calls[1].instructions or "")


async def test_stops_offering_a_skill_that_was_removed() -> None:
    store = MemorySkillStore()
    await store.add(standard("short-lived"))
    module = skills_module(store=store)
    rig = standalone(module=module)
    session = await rig.builder.build().start_session()

    await session.send("First.")
    await store.remove("short-lived")
    await session.send("Second.")

    all_calls = calls(rig.fake)
    assert "short-lived" in (all_calls[0].instructions or "")
    assert "short-lived" not in (all_calls[1].instructions or "")


class _CountingStore(MemorySkillStore):
    reads = 0

    async def list(self) -> list[SkillRecord]:
        self.reads += 1
        return await super().list()


async def test_reads_the_sources_once_per_refresh_not_on_every_turn() -> None:
    store = _CountingStore()
    await store.add(standard())
    module = skills_module(store=store)
    rig = standalone(module=module)
    session = await rig.builder.build().start_session()

    await session.send("One.")
    await session.send("Two.")
    await session.send("Three.")

    assert store.reads == 1


async def test_has_no_skills_without_the_module() -> None:
    rig = standalone(without=True)

    await ask(rig, "Hi")

    assert "load_skill" not in calls(rig.fake)[0].tools
    assert calls(rig.fake)[0].instructions == "You are the docs assistant."


async def test_keeps_the_first_of_two_bundled_skills_with_one_name() -> None:
    rig = standalone(skills={"bundled": [standard("same-name", "The first."), standard("same-name", "The second.")]})

    await ask(rig, "Hi")

    instructions = calls(rig.fake)[0].instructions or ""
    assert "The first." in instructions
    assert "The second." not in instructions


async def test_offers_no_tool_and_lists_nothing_while_there_is_no_skill() -> None:
    rig = standalone(skills={"store": False})

    await ask(rig, "Hi")

    assert calls(rig.fake)[0].tools == []
    assert calls(rig.fake)[0].instructions == "You are the docs assistant."


def test_has_an_option_for_no_store_of_the_persons_own() -> None:
    module = skills_module(store=False)
    own: SkillStore | None = module.store
    assert own is None
