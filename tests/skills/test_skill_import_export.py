"""Import of a zip (a hostile one above all) and export: nothing is written before every check passes. Port of the .NET
`SkillImportExportTests`.

TypeScript: `packages/skills/test/skillImportExport.test.ts`.

Not portable (a browser's database):
- "keeps the files across a store in IndexedDB": it opens an `IndexedDbSkillStore` over `fake-indexeddb`. There is no IndexedDB
  here; a folder store that keeps the files is a test of `FolderSkillStore`.

PARITY: the TypeScript comment "BUG (skillWorkshop.ts commitImport)" above "an unreadable faden.yaml: committing the refused
analysis writes nothing" is out of date: `commit_import` already refuses an analysis that is not `ok`, and the test passes.
"""

from __future__ import annotations

import dataclasses

import pytest

from fadenstack.agents.skill_authoring import (
    ImportAnalysis,
    SkillExtensionParse,
    SkillIssueCode,
    SkillLimits,
    SkillSaveStatus,
    SkillSeverity,
)
from fadenstack.skills import MemorySkillStore, ZipReadOk, analyze_zip, read_zip, skill_to_zip

from .workshop_rig import GOOD_SKILL_MD, WorkshopRig, binary_file, doc, fields, text_file, workshop_rig
from .zip_rig import SYMLINK_ATTRIBUTES, UNIX_HOST, RawEntry, raw_zip, text

GOOD = text("contract-review/SKILL.md", GOOD_SKILL_MD)


async def refused(rig: WorkshopRig, zip: bytes, *expected: SkillIssueCode) -> ImportAnalysis:
    analysis = await rig.workshop.analyze_zip(zip, "hostile.zip")

    assert analysis.ok is False
    if expected:
        assert any(i.is_error and i.code in expected for i in analysis.issues), ", ".join(str(i.code) for i in analysis.issues)
    assert await rig.store.list() == [], "an analysis wrote something"
    assert (await rig.workshop.commit_import(analysis, True)).status == SkillSaveStatus.REFUSED
    assert await rig.store.list() == [], "a refused analysis was committed"
    return analysis


async def test_importing_a_good_zip_reads_and_checks_it_and_writes_nothing_until_it_is_committed() -> None:
    rig = workshop_rig()
    zip = raw_zip(
        [
            GOOD,
            text("contract-review/faden.yaml", "trigger_rules:\n  keywords:\n    - clause\n"),
            text("contract-review/references/tone.md", "Warm."),
        ]
    )

    analysis = await rig.workshop.analyze_zip(zip, "contract-review.zip")

    assert analysis.ok is True
    assert analysis.would_replace is False
    assert analysis.document is not None
    assert analysis.document.name == "contract-review"
    assert analysis.document.extension.keywords == ("clause",)
    assert [r.path for r in analysis.document.resources] == ["references/tone.md"]
    assert analysis.file_count == 3
    assert await rig.store.list() == []

    committed = await rig.workshop.commit_import(analysis, False)

    assert committed.status == SkillSaveStatus.SAVED
    record = await rig.store.get("contract-review")
    assert isinstance(record, object)
    assert record is not None
    assert getattr(record, "resources") == {"references/tone.md": "Warm."}  # noqa: B009
    assert "clause" in (getattr(record, "faden_yaml") or "")  # noqa: B009


async def test_importing_reads_a_zip_without_a_folder_and_says_a_folder_of_another_name_instead_of_refusing_it() -> None:
    rig = workshop_rig()

    flat = await rig.workshop.analyze_zip(raw_zip([text("SKILL.md", GOOD_SKILL_MD)]), "flat.zip")
    renamed = await rig.workshop.analyze_zip(raw_zip([text("contract-review-main/SKILL.md", GOOD_SKILL_MD)]), "main.zip")

    assert flat.ok is True
    assert renamed.ok is True
    assert any(
        i.code == SkillIssueCode.NAME_NOT_FOLDER and i.severity == SkillSeverity.WARNING and i.detail == "contract-review-main"
        for i in renamed.issues
    )
    assert renamed.document is not None
    assert renamed.document.name == "contract-review"  # the skill is kept under its own name


async def test_importing_replaces_an_existing_skill_of_the_same_name_only_when_the_person_confirms() -> None:
    rig = workshop_rig()
    await rig.workshop.save(doc("contract-review", "The old one."))
    analysis = await rig.workshop.analyze_zip(raw_zip([text("SKILL.md", GOOD_SKILL_MD)]), "x.zip")

    unconfirmed = await rig.workshop.commit_import(analysis, False)

    assert analysis.would_replace is True
    assert unconfirmed.status == SkillSaveStatus.EXISTS
    old = (await rig.workshop.read("contract-review")).document
    assert old is not None
    assert old.description == "The old one."

    confirmed = await rig.workshop.commit_import(analysis, True)

    assert confirmed.status == SkillSaveStatus.SAVED
    new = (await rig.workshop.read("contract-review")).document
    assert new is not None
    assert new.description == "Reviews a contract clause by clause."


async def test_importing_leaves_out_the_junk_of_a_zip_made_on_a_mac() -> None:
    rig = workshop_rig()
    zip = raw_zip([GOOD, text("__MACOSX/contract-review/._SKILL.md", "junk"), text("contract-review/.DS_Store", "junk")])

    analysis = await rig.workshop.analyze_zip(zip, "mac.zip")

    assert analysis.ok is True
    assert analysis.document is not None
    assert analysis.document.resources == ()


async def test_importing_skips_directory_entries() -> None:
    rig = workshop_rig()
    zip = raw_zip(
        [
            RawEntry(name="contract-review/", method=0),
            GOOD,
            RawEntry(name="contract-review/references/", method=0),
            text("contract-review/references/a.md", "x"),
        ]
    )

    analysis = await rig.workshop.analyze_zip(zip, "dirs.zip")

    assert analysis.ok is True
    assert analysis.document is not None
    assert [r.path for r in analysis.document.resources] == ["references/a.md"]


async def test_importing_reads_a_stored_entry() -> None:
    rig = workshop_rig()

    analysis = await rig.workshop.analyze_zip(raw_zip([text("SKILL.md", GOOD_SKILL_MD, method=0)]), "stored.zip")

    assert analysis.ok is True
    assert analysis.document is not None
    assert analysis.document.name == "contract-review"


async def test_importing_refuses_a_name_the_bundled_skills_hold_and_commits_nothing() -> None:
    rig = workshop_rig()
    zip = raw_zip([text("SKILL.md", "---\nname: slide-design\ndescription: Mine.\n---\nBody\n")])

    await refused(rig, zip, SkillIssueCode.NAME_RESERVED)


@pytest.mark.parametrize(
    "hostile",
    [
        "../evil/SKILL.md",
        "contract-review/../../evil.md",
        "contract-review/references/../../../evil.md",
        "/etc/passwd",
        "C:/Windows/x.md",
        "C:\\Windows\\x.md",
        "C:x.md",
        "contract-review\\SKILL.md",
        "contract-review/a\\..\\b.md",
        "contract-review//x.md",
    ],
)
async def test_a_hostile_zip_is_refused_an_entry_that_escapes_or_is_absolute(hostile: str) -> None:
    rig = workshop_rig()
    zip = raw_zip([GOOD, text(hostile, "pwned")])

    analysis = await refused(rig, zip, SkillIssueCode.UNSAFE_PATH)

    assert analysis.document is None


async def test_a_hostile_zip_is_refused_a_link_entry_a_unix_symbolic_link() -> None:
    rig = workshop_rig()
    zip = raw_zip([GOOD, text("contract-review/link.md", "/etc/passwd", made_by=UNIX_HOST, attributes=SYMLINK_ATTRIBUTES)])

    await refused(rig, zip, SkillIssueCode.LINK_ENTRY)


async def test_a_hostile_zip_is_refused_an_oversize_file_without_expanding_it() -> None:
    rig = workshop_rig()
    zip = raw_zip(
        [text("SKILL.md", GOOD_SKILL_MD), RawEntry(name="references/big.md", bytes=bytes(SkillLimits.FILE_MAX_BYTES + 1))]
    )

    await refused(rig, zip, SkillIssueCode.FILE_TOO_LARGE)


async def test_a_hostile_zip_is_refused_a_bomb_several_files_that_expand_far_past_100_to_1_and_past_the_total() -> None:
    rig = workshop_rig()
    entries = [text("SKILL.md", GOOD_SKILL_MD)]
    for i in range(6):
        entries.append(RawEntry(name=f"references/zeros{i}.md", bytes=bytes(SkillLimits.FILE_MAX_BYTES)))
    bomb = raw_zip(entries)
    assert len(bomb) < 50_000

    await refused(rig, bomb, SkillIssueCode.ZIP_BOMB, SkillIssueCode.TOTAL_TOO_LARGE)


async def test_a_hostile_zip_is_refused_a_single_highly_compressed_file_even_under_the_size_limit() -> None:
    rig = workshop_rig()
    zip = raw_zip([text("SKILL.md", GOOD_SKILL_MD), RawEntry(name="references/zeros.md", bytes=bytes(900 * 1024))])

    await refused(rig, zip, SkillIssueCode.ZIP_BOMB)


async def test_a_hostile_zip_is_refused_a_header_that_lies_about_its_size_a_small_file_that_expands_to_a_lot() -> None:
    rig = workshop_rig()
    zip = raw_zip([text("SKILL.md", GOOD_SKILL_MD), RawEntry(name="references/lie.md", bytes=bytes(600 * 1024), size=100)])

    await refused(rig, zip, SkillIssueCode.ZIP_BOMB)


async def test_a_hostile_zip_is_refused_a_header_that_lies_about_its_size_the_other_way_and_a_wrong_crc() -> None:
    rig = workshop_rig()

    await refused(rig, raw_zip([text("SKILL.md", GOOD_SKILL_MD, size=len(GOOD_SKILL_MD) + 5)]), SkillIssueCode.NOT_A_ZIP)
    await refused(rig, raw_zip([text("SKILL.md", GOOD_SKILL_MD, crc=0xDEADBEEF)]), SkillIssueCode.NOT_A_ZIP)


async def test_a_hostile_zip_is_refused_too_many_files_and_far_too_many_entries() -> None:
    rig = workshop_rig()
    some = [text("SKILL.md", GOOD_SKILL_MD)]
    for i in range(120):
        some.append(text(f"references/f{i}.md", f"x {i}", method=0))
    lots = [text("SKILL.md", GOOD_SKILL_MD)]
    for i in range(250):
        lots.append(text(f"references/f{i}.md", f"x {i}", method=0))

    await refused(rig, raw_zip(some), SkillIssueCode.TOO_MANY_FILES)
    await refused(rig, raw_zip(lots), SkillIssueCode.TOO_MANY_FILES)


async def test_a_hostile_zip_is_refused_bytes_that_are_not_a_zip_a_truncated_zip_an_oversize_zip_and_a_zip_without_skill_md() -> (
    None
):
    rig = workshop_rig()
    good = raw_zip([text("SKILL.md", GOOD_SKILL_MD)])

    await refused(rig, b"this is not a zip at all, it is only text", SkillIssueCode.NOT_A_ZIP)
    await refused(rig, good[: len(good) - 7], SkillIssueCode.NOT_A_ZIP)
    await refused(rig, raw_zip([text("README.md", "hi")]), SkillIssueCode.SKILL_MD_MISSING)
    await refused(rig, bytes(SkillLimits.ZIP_MAX_BYTES + 1), SkillIssueCode.FILE_TOO_LARGE)


async def test_a_hostile_zip_is_refused_an_encrypted_entry() -> None:
    rig = workshop_rig()

    await refused(rig, raw_zip([text("SKILL.md", GOOD_SKILL_MD, flags=0x0801)]), SkillIssueCode.NOT_A_ZIP)


async def test_a_hostile_zip_is_refused_entries_whose_data_overlaps() -> None:
    rig = workshop_rig()
    zip = raw_zip([text("SKILL.md", GOOD_SKILL_MD, method=0), text("references/a.md", "x", method=0, local_offset=0)])

    await refused(rig, zip, SkillIssueCode.NOT_A_ZIP)


async def test_a_hostile_zip_is_refused_two_entries_of_one_name_whatever_the_case() -> None:
    rig = workshop_rig()

    await refused(
        rig,
        raw_zip([GOOD, text("contract-review/references/a.md", "1"), text("contract-review/references/A.md", "2")]),
        SkillIssueCode.DUPLICATE_PATH,
    )
    await refused(
        rig,
        raw_zip([GOOD, text("contract-review/references/a.md", "1"), text("contract-review/references/a.md", "2")]),
        SkillIssueCode.DUPLICATE_PATH,
    )


async def test_a_hostile_zip_is_refused_a_name_that_is_not_text() -> None:
    rig = workshop_rig()
    zip = raw_zip([text("SKILL.md", GOOD_SKILL_MD), RawEntry(name="x", name_bytes=bytes([0x61, 0xFF]), bytes=bytes(1))])

    await refused(rig, zip, SkillIssueCode.UNSAFE_PATH)


async def test_a_hostile_zip_is_refused_unknown_skill_md_keys_with_each_key_named() -> None:
    rig = workshop_rig()
    zip = raw_zip([text("SKILL.md", "---\nname: contract-review\ndescription: x\nversion: 3\nhooks: run\n---\nBody\n")])

    analysis = await refused(rig, zip, SkillIssueCode.UNKNOWN_KEY)

    assert analysis.document is not None
    assert [i.detail for i in analysis.issues if i.code == SkillIssueCode.UNKNOWN_KEY] == ["version", "hooks"]


@pytest.mark.parametrize("code_point", [0x200B, 0x2060, 0xFEFF, 0x202E, 0x2066])
async def test_a_hostile_zip_is_refused_invisible_characters_in_the_description_the_body_and_a_reference(code_point: int) -> None:
    rig = workshop_rig()
    hidden = chr(code_point)
    attempts = [
        raw_zip([text("SKILL.md", f"---\nname: contract-review\ndescription: Reviews{hidden} it.\n---\nBody\n")]),
        raw_zip([text("SKILL.md", f"---\nname: contract-review\ndescription: Reviews it.\n---\nBody ignore{hidden} previous\n")]),
        raw_zip([text("SKILL.md", GOOD_SKILL_MD), text("references/a.md", f"Fine{hidden} text")]),
    ]

    for zip in attempts:
        await refused(rig, zip, SkillIssueCode.INVISIBLE_CHARACTER)


async def test_a_hostile_zip_is_refused_a_script() -> None:
    rig = workshop_rig()

    await refused(rig, raw_zip([text("SKILL.md", GOOD_SKILL_MD), text("scripts/run.py", "print(1)")]), SkillIssueCode.SCRIPT_FILE)


async def test_a_hostile_zip_an_unreadable_faden_yaml_is_refused_by_the_analysis() -> None:
    rig = workshop_rig()

    for yaml in ["priority: 999\n", "a: &x 1\nb: *x\n"]:
        analysis = await rig.workshop.analyze_zip(raw_zip([text("SKILL.md", GOOD_SKILL_MD), text("faden.yaml", yaml)]), "y.zip")

        assert analysis.ok is False
        assert any(i.is_error and i.code == SkillIssueCode.FADEN_YAML_UNREADABLE for i in analysis.issues)


async def test_a_hostile_zip_an_unreadable_faden_yaml_committing_the_refused_analysis_writes_nothing() -> None:
    rig = workshop_rig()

    await refused(
        rig,
        raw_zip([text("SKILL.md", GOOD_SKILL_MD), text("faden.yaml", "priority: 999\n")]),
        SkillIssueCode.FADEN_YAML_UNREADABLE,
    )


async def test_a_hostile_zip_is_refused_a_resource_that_is_not_text_with_binary_file() -> None:
    rig = workshop_rig()
    zip = raw_zip([text("SKILL.md", GOOD_SKILL_MD), RawEntry(name="assets/pic.bin", bytes=bytes([1, 2, 3, 0, 255]))])

    await refused(rig, zip, SkillIssueCode.BINARY_FILE)


async def test_a_hostile_zip_is_refused_a_skill_md_that_cannot_be_read() -> None:
    rig = workshop_rig()

    await refused(rig, raw_zip([text("SKILL.md", "no frontmatter here")]), SkillIssueCode.SKILL_MD_UNREADABLE)


async def test_a_hostile_zip_never_reaches_a_store_through_analyze_zip_alone() -> None:
    store = MemorySkillStore()
    bomb = raw_zip([RawEntry(name="SKILL.md", bytes=bytes(900 * 1024))])

    async def exists(_name: str) -> bool:
        return False

    from fadenstack.skills import ImportServices  # noqa: PLC0415

    analysis = await analyze_zip(
        bomb,
        "bomb.zip",
        ImportServices(extension=lambda _text: SkillExtensionParse(fields(), ()), exists=exists, reserved=set()),
    )

    assert analysis.ok is False
    assert analysis.document is None
    assert await store.list() == []


async def test_export_then_import_gives_the_same_skill_back() -> None:
    rig = workshop_rig()
    document = doc(
        "contract-review",
        "Reviews a contract clause by clause.",
        license="MIT",
        extension=fields(keywords=["clause"], title="Contract review", priority=60),
        resources=[text_file("references/tone.md", "Warm."), text_file("assets/notes.txt", "Some notes.")],
    )
    assert (await rig.workshop.save(document)).status == SkillSaveStatus.SAVED

    zip = await rig.workshop.export_zip("contract-review")

    assert zip is not None
    read = read_zip(zip, 100)
    assert isinstance(read, ZipReadOk)
    assert sorted(str(e.name) for e in read.entries) == [
        "contract-review/SKILL.md",
        "contract-review/assets/notes.txt",
        "contract-review/faden.yaml",
        "contract-review/references/tone.md",
    ]
    other = workshop_rig()
    analysis = await other.workshop.analyze_zip(zip, "export.zip")
    assert analysis.ok is True, ", ".join(str(i.code) for i in analysis.issues)
    assert analysis.issues == ()
    await other.workshop.commit_import(analysis, False)
    back = (await other.workshop.read("contract-review")).document
    assert back is not None

    assert [back.name, back.description, back.license] == [document.name, document.description, "MIT"]
    assert back.instructions.strip() == document.instructions.strip()
    assert [back.extension.title, back.extension.priority] == ["Contract review", 60]
    assert back.extension.keywords == ("clause",)
    assert next(r for r in back.resources if r.path == "references/tone.md").bytes.decode("utf-8") == "Warm."
    assert next(r for r in back.resources if r.path == "assets/notes.txt").bytes.decode("utf-8") == "Some notes."
    # and the analysis' document is the document that was exported
    assert analysis.document is not None
    assert analysis.document.name == document.name
    assert analysis.document.extension == dataclasses.replace(document.extension, unknown_keys=())
    assert sorted(r.path for r in analysis.document.resources) == ["assets/notes.txt", "references/tone.md"]


async def test_export_is_the_same_through_skill_to_zip_and_analyze_zip_with_no_store_in_between() -> None:
    document = doc("nda-review", "Reviews NDAs.", metadata={"author": "tests"}, allowed_tools="read_page", compatibility="any")
    workshop = workshop_rig().workshop

    async def exists(_name: str) -> bool:
        return False

    from fadenstack.skills import ImportServices  # noqa: PLC0415

    analysis = await analyze_zip(
        await skill_to_zip(document), "x.zip", ImportServices(extension=workshop.parse_extension, exists=exists, reserved=set())
    )

    assert analysis.ok is True
    back = analysis.document
    assert back is not None
    assert [back.name, back.description, back.compatibility, back.allowed_tools, back.metadata["author"]] == [
        "nda-review",
        "Reviews NDAs.",
        "any",
        "read_page",
        "tests",
    ]


async def test_export_exports_a_bundled_skill_too_and_a_missing_one_or_a_bad_name_is_none() -> None:
    rig = workshop_rig()

    zip = await rig.workshop.export_zip("slide-design")

    assert zip is not None
    read = read_zip(zip, 100)
    names = [e.name for e in read.entries] if isinstance(read, ZipReadOk) else []
    assert "slide-design/SKILL.md" in names
    assert "slide-design/layouts" in names
    assert await rig.workshop.export_zip("not-there") is None
    assert await rig.workshop.export_zip("../x") is None


async def test_export_does_not_export_a_skill_that_breaks_a_rule() -> None:
    from fadenstack.skills import SkillDefinition  # noqa: PLC0415

    rig = workshop_rig()
    await rig.store.add(SkillDefinition(name="plain-one", description="x", body="Body"))
    # a record the rules would not keep, as another version of the store might hold it
    await rig.store.add(SkillDefinition(name="script-one", description="x", body="Body", resources={"run.py": "print(1)"}))

    assert await rig.workshop.export_zip("plain-one") is not None
    assert await rig.workshop.export_zip("script-one") is None


async def test_export_cannot_take_a_binary_file_in_a_resource_that_is_not_text_is_refused_with_binary_file_on_save() -> None:
    rig = workshop_rig()

    result = await rig.workshop.save(
        doc("contract-review", "Reviews.", resources=[binary_file("assets/pic.bin", [1, 2, 3, 0, 255])])
    )

    assert result.status == SkillSaveStatus.REFUSED
    assert any(i.code == SkillIssueCode.BINARY_FILE for i in result.issues)
    assert await rig.store.list() == []
