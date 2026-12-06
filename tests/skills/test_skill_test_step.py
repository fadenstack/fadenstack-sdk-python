"""The editor's Test step: the module's own pre-selection over the edited skill and the person's others. Port of the .NET
`SkillTestStepTests`.

TypeScript: `packages/skills/test/skillTestStep.test.ts`.
"""

from __future__ import annotations

from fadenstack.agents.skill_authoring import SkillDocument, SkillTestMatch
from fadenstack.skills import SkillDefinition

from .workshop_rig import doc, fields, workshop_rig


def keyed(name: str = "contract-review", *keywords: str) -> SkillDocument:
    return doc(name, extension=fields(keywords=list(keywords)))


async def test_lists_a_keyword_match_and_pre_loads_the_edited_skill() -> None:
    workshop = workshop_rig().workshop

    result = await workshop.test("Please review this clause.", keyed("contract-review", "clause"))

    assert "contract-review" in result.listed
    assert result.matches == (SkillTestMatch("contract-review", "trigger", 80),)
    assert result.preloaded == ("contract-review",)
    assert result.edited_listed is True
    assert result.model_instructions is not None
    assert "contract-review" in result.model_instructions
    assert "slide-design" not in result.listed


async def test_picks_a_skill_the_prompt_names_as_explicit_whatever_its_activation() -> None:
    workshop = workshop_rig().workshop
    manual = doc("contract-review", extension=fields(keywords=["clause"], activation="manual"))

    result = await workshop.test("Use $contract-review here.", manual)

    assert len(result.matches) == 1
    assert result.matches[0].matched_by == "explicit"
    assert result.preloaded == ("contract-review",)


async def test_lists_a_skill_without_a_faden_yaml_for_the_model_but_never_pre_loads_it() -> None:
    workshop = workshop_rig().workshop

    result = await workshop.test("Anything at all.", doc())

    assert result.listed == ("contract-review",)
    assert result.matches == ()
    assert result.preloaded == ()
    assert result.edited_listed is True


async def test_does_not_offer_a_skill_the_prompt_does_not_match_and_says_so() -> None:
    workshop = workshop_rig().workshop

    result = await workshop.test("Something about cooking.", keyed("contract-review", "clause"))

    assert result.edited_listed is False
    assert "contract-review" not in result.listed
    assert result.model_instructions is None


async def test_lets_the_edited_skill_stand_in_for_the_saved_one_it_came_from_and_for_its_old_name() -> None:
    workshop = workshop_rig().workshop
    await workshop.save(doc("contract-review", "The saved description."))

    edited = await workshop.test("hello", doc("contract-review", "The edited description."))
    renamed = await workshop.test("hello", doc("nda-review"), "contract-review")

    assert edited.model_instructions is not None
    assert "The edited description." in edited.model_instructions
    assert "The saved description." not in edited.model_instructions
    assert renamed.listed == ("nda-review",)


async def test_does_not_offer_an_off_skill_but_the_one_being_edited_is_always_offered() -> None:
    workshop = workshop_rig().workshop
    await workshop.save(doc("contract-review"))
    await workshop.save(doc("nda-review", "Reviews NDAs."))
    await workshop.set_enabled("nda-review", False)
    await workshop.set_enabled("slide-design", False)

    others = await workshop.test("Make a slide deck.", None)
    editing = await workshop.test("Make a slide deck.", doc("nda-review", "Reviews NDAs."))

    assert others.listed == ("contract-review",)
    assert others.matches == ()
    assert "nda-review" in editing.listed


async def test_picks_a_bundled_skill_on_its_keywords_like_the_server_would() -> None:
    workshop = workshop_rig().workshop

    result = await workshop.test("Build me a slide deck.", None)

    assert len(result.matches) == 1
    assert result.matches[0].name == "slide-design"
    assert result.preloaded == ("slide-design",)


async def test_does_not_offer_a_stored_record_that_breaks_a_rule() -> None:
    rig = workshop_rig()
    await rig.workshop.save(doc("contract-review"))
    await rig.store.add(SkillDefinition(name="plain-one", description="x", body="Body"))

    result = await rig.workshop.test("hello", None)

    assert result.listed == ("contract-review", "plain-one")


async def test_never_writes_anything() -> None:
    rig = workshop_rig()

    await rig.workshop.test("a clause", keyed("contract-review", "clause"))
    await rig.workshop.test("hello", doc("nda-review"), "contract-review")

    assert await rig.store.list() == []
    assert list(await rig.switches.disabled()) == []
    assert rig.changes.count == 0
