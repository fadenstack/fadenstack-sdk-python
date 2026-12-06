"""The skill store: save as one record, rename, delete, the sources and the on/off switch. Port of the .NET `SkillWorkshopTests`.

TypeScript: `packages/skills/test/skillWorkshop.test.ts`.

Not portable (a browser's database):
- "removes the old record in the same step as it writes the new one (IndexedDB)": it opens an `IndexedDbSkillStore` over
  `fake-indexeddb`. There is no IndexedDB here; the rename of the person's folder store is a test of `FolderSkillStore`.

PARITY: a record the store keeps is a `SkillDefinition`, so "keeps only the six standard fields in the record" reads the fields it
has set (`faden_yaml` for `fadenYaml`); a record that breaks a rule is a mapping with `snake_case` keys.
"""

from __future__ import annotations

import pytest

from fadenstack.agents.skill_authoring import (
    SkillIssueCode,
    SkillOrigin,
    SkillSaveStatus,
    import_analysis,
)
from fadenstack.client import SkillOption
from fadenstack.skills import MemorySkillStore, StoreSkillWorkshop, skills_module

from .rig import ask, calls, standalone
from .workshop_rig import (
    FailingStore,
    RawSkillStore,
    binary_file,
    doc,
    fields,
    fields_of_record,
    text_file,
    workshop_rig,
)


def org_skill(slug: str) -> SkillOption:
    return SkillOption(id="1", slug=slug, name="Org policy", description="From the server.", activation="auto")


async def names(store: object) -> list[str]:
    return [str(fields_of_record(s)["name"]) for s in await store.list()]  # type: ignore[attr-defined]


async def test_saving_a_skill_is_read_back_whole() -> None:
    rig = workshop_rig()
    document = doc(
        "contract-review",
        license="Apache-2.0",
        compatibility="any agent",
        metadata={"author": "tests"},
        allowed_tools="read_page",
        extension=fields(keywords=["contract", "clause"], preferred_tools=["read_page"], priority=70, activation="always"),
        resources=[text_file("references/tone.md", "Warm."), text_file("assets/notes.txt", "Notes.")],
    )

    saved = await rig.workshop.save(document)
    read = await rig.workshop.read("contract-review")

    assert saved.status == SkillSaveStatus.SAVED
    assert saved.saved is True
    assert read.origin == SkillOrigin.OWN
    back = read.document
    assert back is not None
    assert [back.name, back.description, back.license, back.compatibility, back.allowed_tools] == [
        "contract-review",
        "Reviews a contract clause by clause.",
        "Apache-2.0",
        "any agent",
        "read_page",
    ]
    assert back.metadata["author"] == "tests"
    assert back.instructions.strip() == document.instructions.strip()
    assert back.extension.keywords == ("contract", "clause")
    assert [back.extension.activation, back.extension.priority] == ["always", 70]
    assert back.extension.preferred_tools == ("read_page",)
    assert sorted(r.path for r in back.resources) == ["assets/notes.txt", "references/tone.md"]
    assert [i for i in read.issues if i.is_error] == []
    assert await names(rig.store) == ["contract-review"]


async def test_saving_keeps_only_the_six_standard_fields_in_the_record_and_the_extras_in_the_faden_yaml_text() -> None:
    rig = workshop_rig()
    await rig.workshop.save(doc("contract-review", extension=fields(keywords=["clause"], title="Contract review")))

    record = await rig.store.get("contract-review")
    assert record is not None
    kept = fields_of_record(record)

    assert sorted(kept) == ["body", "description", "faden_yaml", "name"]
    assert "keywords" not in str(kept["body"])
    assert "keywords:" in str(kept["faden_yaml"])
    assert "title: Contract review" in str(kept["faden_yaml"])


async def test_saving_is_refused_when_the_checks_find_an_error_and_writes_nothing() -> None:
    rig = workshop_rig()

    result = await rig.workshop.save(doc("contract-review", ""))

    assert result.status == SkillSaveStatus.REFUSED
    assert any(i.code == SkillIssueCode.DESCRIPTION_MISSING for i in result.issues)
    assert await rig.store.list() == []
    assert rig.changes.count == 0


async def test_saving_refuses_a_resource_that_is_not_text_with_binary_file_and_writes_nothing() -> None:
    rig = workshop_rig()

    result = await rig.workshop.save(doc("contract-review", resources=[binary_file("assets/pic.bin", [1, 2, 3, 0, 255])]))

    assert result.status == SkillSaveStatus.REFUSED
    assert any(i.code == SkillIssueCode.BINARY_FILE for i in result.issues)
    assert await rig.store.list() == []


@pytest.mark.parametrize("name", ["../evil", "..\\evil", "a/b", "C:evil", ".hidden"])
async def test_saving_never_takes_a_name_that_is_a_path(name: str) -> None:
    rig = workshop_rig()

    result = await rig.workshop.save(doc(name))
    deleted = await rig.workshop.delete(name)
    read = await rig.workshop.read(name)

    assert result.status == SkillSaveStatus.REFUSED
    assert deleted is False
    assert read.document is None
    assert any(i.code == SkillIssueCode.READ_FAILED for i in read.issues)
    assert await rig.store.list() == []


async def test_saving_asks_before_a_second_skill_of_the_same_name_and_replaces_it_whole_only_when_confirmed() -> None:
    rig = workshop_rig()
    await rig.workshop.save(doc("contract-review", resources=[text_file("old.md", "Old.")]))

    asked = await rig.workshop.save(doc("contract-review", "New one."))

    assert asked.status == SkillSaveStatus.EXISTS
    kept = (await rig.workshop.read("contract-review")).document
    assert kept is not None
    assert kept.description == "Reviews a contract clause by clause."
    assert fields_of_record(await rig.store.get("contract-review"))["resources"] == {"old.md": "Old."}

    confirmed = await rig.workshop.save(doc("contract-review", "New one."), None, True)

    assert confirmed.status == SkillSaveStatus.SAVED
    replaced = (await rig.workshop.read("contract-review")).document
    assert replaced is not None
    assert replaced.description == "New one."
    assert "resources" not in fields_of_record(await rig.store.get("contract-review"))  # nothing of the old one is left


async def test_saving_needs_no_confirmation_for_an_edit_of_the_same_skill() -> None:
    rig = workshop_rig()
    await rig.workshop.save(doc())

    result = await rig.workshop.save(doc("contract-review", "Edited."), "contract-review")

    assert result.status == SkillSaveStatus.SAVED
    edited = (await rig.workshop.read("contract-review")).document
    assert edited is not None
    assert edited.description == "Edited."


async def test_saving_moves_the_skill_and_its_switch_on_a_rename_and_leaves_no_old_record() -> None:
    rig = workshop_rig()
    await rig.workshop.save(doc())
    await rig.workshop.set_enabled("contract-review", False)
    before = rig.changes.count

    result = await rig.workshop.save(doc("nda-review"), "contract-review")

    assert result.status == SkillSaveStatus.SAVED
    assert await names(rig.store) == ["nda-review"]
    entries = await rig.workshop.list()
    assert [e.name for e in entries if e.origin == SkillOrigin.OWN] == ["nda-review"]
    assert next(e for e in entries if e.name == "nda-review").enabled is False
    assert await rig.switches.is_enabled("contract-review") is True
    assert rig.changes.count > before


async def test_saving_renames_in_a_store_that_has_no_save_of_its_own_by_an_add_and_a_remove() -> None:
    store = RawSkillStore()
    rig = workshop_rig(store)
    await rig.workshop.save(doc())

    result = await rig.workshop.save(doc("nda-review"), "contract-review")

    assert result.status == SkillSaveStatus.SAVED
    assert list(store.records) == ["nda-review"]


async def test_saving_asks_first_on_a_rename_onto_another_skill_and_changes_nothing() -> None:
    rig = workshop_rig()
    await rig.workshop.save(doc())
    await rig.workshop.save(doc("nda-review", "Reviews NDAs."))
    before = rig.changes.count

    result = await rig.workshop.save(doc("nda-review"), "contract-review")

    assert result.status == SkillSaveStatus.EXISTS
    assert await names(rig.store) == ["contract-review", "nda-review"]
    other = (await rig.workshop.read("nda-review")).document
    assert other is not None
    assert other.description == "Reviews NDAs."
    assert rig.changes.count == before


async def test_saving_leaves_everything_as_it_was_when_the_write_fails() -> None:
    memory = workshop_rig(FailingStore())
    raw = RawSkillStore()
    raw.records["contract-review"] = {"name": "contract-review", "description": "Kept.", "body": "Body"}
    rig = workshop_rig(raw)
    raw.fail_writes = True

    first = await memory.workshop.save(doc())
    second = await rig.workshop.save(doc("nda-review"), "contract-review")
    third = await rig.workshop.save(doc("contract-review", "Lost."), "contract-review")

    assert [first.status, second.status, third.status] == [SkillSaveStatus.FAILED] * 3
    assert await memory.store.list() == []
    assert list(raw.records) == ["contract-review"]
    kept = await raw.get("contract-review")
    assert kept is not None
    assert fields_of_record(kept)["description"] == "Kept."
    assert memory.changes.count + rig.changes.count == 0


async def test_saving_is_not_allowed_without_a_store() -> None:
    workshop = StoreSkillWorkshop(store=None)

    result = await workshop.save(doc())

    assert result.status == SkillSaveStatus.NOT_ALLOWED
    assert [e.origin for e in await workshop.list()] == []


async def test_deleting_removes_an_own_skill_only() -> None:
    rig = workshop_rig()
    await rig.workshop.save(doc())

    assert await rig.workshop.delete("slide-design") is False  # bundled
    assert await rig.workshop.delete("not-there") is False
    assert await rig.workshop.delete("contract-review") is True

    assert await rig.store.list() == []
    assert not any(e.name == "contract-review" for e in await rig.workshop.list())


async def test_deleting_takes_the_skills_switch_with_it() -> None:
    rig = workshop_rig()
    await rig.workshop.save(doc())
    await rig.workshop.set_enabled("contract-review", False)

    await rig.workshop.delete("contract-review")

    assert await rig.switches.is_enabled("contract-review") is True


async def test_the_library_lists_bundled_own_and_organisation_skills_with_their_sources() -> None:
    async def organisation() -> list[SkillOption]:
        return [org_skill("org-policy")]

    rig = workshop_rig(organisation=organisation)
    await rig.workshop.save(doc())

    entries = await rig.workshop.list()

    assert [e.origin for e in entries] == [SkillOrigin.BUNDLED, SkillOrigin.OWN, SkillOrigin.ORGANISATION]
    bundled, own, org = entries
    assert [bundled.is_read_only, bundled.can_switch, bundled.not_reviewed] == [True, True, False]
    assert [own.is_read_only, own.can_switch, own.not_reviewed] == [False, True, True]
    assert [org.is_read_only, org.can_switch, org.not_reviewed] == [True, False, False]
    assert org.name == "org-policy"
    assert all(e.enabled for e in entries)


async def test_the_library_keeps_the_rest_when_the_organisations_list_fails() -> None:
    async def organisation() -> list[SkillOption]:
        raise RuntimeError("offline")

    rig = workshop_rig(organisation=organisation)
    await rig.workshop.save(doc())

    assert len(await rig.workshop.list()) == 2


async def test_the_library_reads_a_bundled_skill_never_writes_it_and_does_not_let_its_name_be_taken() -> None:
    rig = workshop_rig()

    read = await rig.workshop.read("slide-design")
    save = await rig.workshop.save(doc("slide-design"))
    edit = await rig.workshop.save(doc("slide-design-2"), "slide-design")

    assert read.origin == SkillOrigin.BUNDLED
    assert read.document is not None
    assert read.document.instructions == "Use one idea per slide."
    assert "slide" in read.document.extension.keywords
    assert [(r.path, r.bytes.decode("utf-8")) for r in read.document.resources] == [("layouts", "Title, then two columns.")]
    assert save.status == SkillSaveStatus.REFUSED
    assert any(i.code == SkillIssueCode.NAME_RESERVED for i in save.issues)
    assert edit.status == SkillSaveStatus.NOT_ALLOWED
    assert await rig.store.list() == []


async def test_the_library_lists_a_record_that_breaks_a_rule_as_broken_shows_its_problem_and_still_lets_it_be_deleted() -> None:
    store = RawSkillStore()
    store.records["odd-one"] = {"name": "odd-one", "description": "", "body": "x"}
    store.records["extra-key"] = {"name": "extra-key", "description": "x", "body": "Body", "version": 2}
    store.records["fine-one"] = {"name": "fine-one", "description": "x", "body": "Body"}
    rig = workshop_rig(store)

    entries = [e for e in await rig.workshop.list() if e.origin == SkillOrigin.OWN]
    read = await rig.workshop.read("extra-key")

    assert [(e.name, e.is_broken) for e in entries] == [("extra-key", True), ("fine-one", False), ("odd-one", True)]
    assert any(i.code == SkillIssueCode.UNKNOWN_KEY and i.detail == "version" for i in read.issues)
    assert await rig.workshop.delete("odd-one") is True
    assert sorted(store.records) == ["extra-key", "fine-one"]


async def test_the_library_does_not_list_a_record_that_breaks_a_rule_for_the_model() -> None:
    store = RawSkillStore()
    store.records["extra-key"] = {"name": "extra-key", "description": "x", "body": "Body", "version": 2}
    store.records["fine-one"] = {"name": "fine-one", "description": "x", "body": "Body"}
    rig = standalone(module=skills_module(store=store, switches=False))

    await ask(rig, "hello")

    instructions = calls(rig.fake)[0].instructions or ""
    assert "<name>fine-one</name>" in instructions
    assert "extra-key" not in instructions


async def test_the_library_takes_a_stored_record_under_a_bundled_name_as_broken() -> None:
    store = RawSkillStore()
    store.records["slide-design"] = {"name": "slide-design", "description": "Mine.", "body": "Body"}
    rig = workshop_rig(store)

    own = [e for e in await rig.workshop.list() if e.origin == SkillOrigin.OWN]

    assert [(e.name, e.is_broken) for e in own] == [("slide-design", True)]


async def test_the_switch_is_kept_per_skill_and_the_module_does_not_list_an_off_skill_for_the_model() -> None:
    store = MemorySkillStore()
    rig = workshop_rig(store)
    await rig.workshop.save(doc())
    await rig.workshop.save(doc("nda-review", "Reviews NDAs."))
    agent = standalone(module=rig.module)

    await ask(agent, "First slide.")
    await rig.workshop.set_enabled("contract-review", False)
    await rig.workshop.set_enabled("slide-design", False)
    await ask(agent, "Second slide.")
    await rig.workshop.set_enabled("contract-review", True)
    await ask(agent, "Third slide.")

    everything = calls(agent.fake)
    first, second, third = (c.instructions or "" for c in everything)
    assert "<name>contract-review</name>" in first
    assert "<name>slide-design</name>" in first
    assert "contract-review" not in second
    assert "slide-design" not in second
    assert "<name>nda-review</name>" in second
    assert "<name>contract-review</name>" in third


async def test_the_switch_refuses_a_skill_that_is_not_there_and_switches_a_bundled_one() -> None:
    rig = workshop_rig()

    await rig.workshop.set_enabled("not-there", False)
    await rig.workshop.set_enabled("../evil", False)
    await rig.workshop.set_enabled("slide-design", False)

    assert list(await rig.switches.disabled()) == ["slide-design"]
    assert next(e for e in await rig.workshop.list() if e.name == "slide-design").enabled is False


async def test_the_switch_makes_the_workshop_refresh_the_module_after_a_switch_a_save_and_a_delete_not_a_no_op() -> None:
    module = skills_module(store=False, switches=False)
    refreshed = 0

    def count() -> None:
        nonlocal refreshed
        refreshed += 1

    module.on_changed(count)
    store = MemorySkillStore()
    workshop = StoreSkillWorkshop(store=store, changed=module.refresh)

    await workshop.save(doc())
    await workshop.set_enabled("contract-review", False)
    await workshop.set_enabled("contract-review", False)  # no change
    await workshop.delete("contract-review")

    assert refreshed == 3


async def test_the_switch_tells_the_module_through_its_own_workshop_when_the_store_changes() -> None:
    rig = workshop_rig()

    await rig.workshop.save(doc())

    assert rig.changes.count > 0


async def test_commit_import_writes_what_passes_the_checks_now_whatever_the_analysis_claims() -> None:
    rig = workshop_rig()
    analysis = import_analysis("x.zip", doc("slide-design"), [], False, 1, 1)
    assert analysis.ok is True

    result = await rig.workshop.commit_import(analysis, True)

    assert result.status == SkillSaveStatus.REFUSED
    assert await rig.store.list() == []


async def test_commit_import_refuses_an_analysis_without_a_document() -> None:
    rig = workshop_rig()

    result = await rig.workshop.commit_import(import_analysis("x.zip", None, [], False, 0, 0), True)

    assert result.status == SkillSaveStatus.REFUSED
