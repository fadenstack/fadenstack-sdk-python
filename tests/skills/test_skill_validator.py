"""The checks before saving: one validator for the editor, the import and the draft, one test per rule. Port of the .NET
`SkillValidatorTests`.

TypeScript: `packages/skills/test/skillValidator.test.ts`.

The workshop and the document helpers are the rig's (`workshopRig.ts`): here they are built in the file (a workshop over a store
and switches in memory and one bundled skill, `slide-design`), so that the file stands alone.
"""

from __future__ import annotations

import dataclasses

import pytest

from fadenstack.agents.skill_authoring import (
    SkillCheck,
    SkillDocument,
    SkillExtensionFields,
    SkillFile,
    SkillIssueCode,
    SkillLimits,
    SkillSeverity,
    create_extension_fields,
    create_skill_document,
)
from fadenstack.agents.skill_markdown import (
    SkillMarkdownParseOk,
    parse_skill_markdown,
    slugify_skill_name,
    write_extension_yaml,
    write_skill_markdown,
)
from fadenstack.skills import MemorySkillStore, MemorySkillSwitches, SkillDefinition, StoreSkillWorkshop

BUNDLED_SLIDE_DESIGN = SkillDefinition(
    name="slide-design",
    description="Designs a slide.",
    body="Use one idea per slide.",
    resources={"layouts": "Title, then two columns."},
    faden_yaml="trigger_rules:\n  keywords:\n    - slide\n    - deck\n",
)


def doc(
    name: str = "contract-review", description: str = "Reviews a contract clause by clause.", **more: object
) -> SkillDocument:
    """A document with a body, as `WorkshopRig.Doc`."""
    document = create_skill_document(
        name=name,
        description=description,
        instructions="## Goal\nReview the contract.\n\n## Procedure\n1. Read each clause.\n2. Flag the risky ones.\n",
    )
    return dataclasses.replace(document, **more)  # pyright: ignore[reportArgumentType]


def fields(**changes: object) -> SkillExtensionFields:
    return create_extension_fields(**changes)  # pyright: ignore[reportArgumentType]


def text_file(path: str, content: str) -> SkillFile:
    return SkillFile(path, content.encode("utf-8"))


def binary_file(path: str, content: list[int]) -> SkillFile:
    return SkillFile(path, bytes(content))


workshop = StoreSkillWorkshop(store=MemorySkillStore(), switches=MemorySkillSwitches(), bundled=[BUNDLED_SLIDE_DESIGN])


def good() -> SkillDocument:
    return doc()


def check(document: SkillDocument, folder: str | None = None) -> SkillCheck:
    return workshop.check(document, folder)


def codes(result: SkillCheck) -> list[SkillIssueCode]:
    return [i.code for i in result.issues]


def hide(code_point: int) -> str:
    return chr(code_point)


def changed(**more: object) -> SkillDocument:
    return dataclasses.replace(good(), **more)  # pyright: ignore[reportArgumentType]


def test_passes_a_good_skill_without_a_finding() -> None:
    result = check(good(), "contract-review")

    assert result.ok is True
    assert result.issues == ()


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("", SkillIssueCode.NAME_MISSING),
        ("Contract-Review", SkillIssueCode.NAME_FORM),
        ("contract review", SkillIssueCode.NAME_FORM),
        ("contract--review", SkillIssueCode.NAME_FORM),
        ("-contract", SkillIssueCode.NAME_FORM),
        ("contract-", SkillIssueCode.NAME_FORM),
        ("contract_review", SkillIssueCode.NAME_FORM),
        ("vertragspr\u00fcfung", SkillIssueCode.NAME_FORM),
    ],
)
def test_wants_the_name_as_lower_case_words_with_single_hyphens(name: str, expected: SkillIssueCode) -> None:
    result = check(changed(name=name))

    assert result.ok is False
    assert expected in codes(result)


def test_keeps_the_name_to_64_characters() -> None:
    assert check(changed(name="a" * 64)).ok is True

    long = check(changed(name="a" * 65))

    assert any(i.code == SkillIssueCode.NAME_TOO_LONG and i.limit == 64 and i.actual == 65 for i in long.issues)


def test_wants_the_name_to_be_the_one_the_skill_is_kept_under() -> None:
    result = check(good(), "other-name")

    assert any(i.code == SkillIssueCode.NAME_NOT_FOLDER and i.detail == "other-name" for i in result.issues)
    assert check(good(), "contract-review").ok is True


def test_takes_a_bundled_skills_name() -> None:
    assert SkillIssueCode.NAME_RESERVED in codes(check(changed(name="slide-design")))


def test_needs_a_description_of_at_most_1024_characters() -> None:
    assert SkillIssueCode.DESCRIPTION_MISSING in codes(check(changed(description="  ")))
    assert check(changed(description="d" * 1024)).ok is True
    too_long = check(changed(description="d" * 1025))
    assert any(i.code == SkillIssueCode.DESCRIPTION_TOO_LONG and i.limit == 1024 and i.actual == 1025 for i in too_long.issues)


def test_keeps_the_compatibility_note_to_500_characters() -> None:
    assert check(changed(compatibility="c" * 500)).ok is True
    assert SkillIssueCode.COMPATIBILITY_TOO_LONG in codes(check(changed(compatibility="c" * 501)))


def test_refuses_a_key_beyond_the_six_standard_fields_naming_each() -> None:
    result = check(changed(unknown_keys=("version", "triggers")))

    assert result.ok is False
    assert [i.detail for i in result.issues if i.code == SkillIssueCode.UNKNOWN_KEY] == ["version", "triggers"]


@pytest.mark.parametrize(
    "code_point",
    [
        0x200B,
        0x200C,
        0x200D,
        0x2060,
        0xFEFF,
        0x202A,
        0x202B,
        0x202C,
        0x202D,
        0x202E,
        0x2066,
        0x2067,
        0x2068,
        0x2069,
        0x200E,
        0x00AD,
        0xE0041,
        0x061C,
        0x180E,
        0x2061,
        0xFE00,
        0xE0100,
        0xE01EF,
    ],
    ids=lambda c: f"U+{c:X}",
)
def test_refuses_an_invisible_character_wherever_it_hides(code_point: int) -> None:
    hidden = hide(code_point)
    documents = [
        changed(description=f"Reviews{hidden} contracts."),
        changed(instructions=f"Read{hidden} the clause."),
        changed(license=f"MIT{hidden}"),
        changed(compatibility=f"any{hidden}"),
        changed(metadata={"a": f"b{hidden}"}),
        changed(allowed_tools=f"read_page{hidden}"),
        changed(resources=(text_file("references/a.md", f"Fine{hidden} text."),)),
    ]
    detail = f"U+{code_point:04X}"

    for document in documents:
        result = check(document)

        assert result.ok is False
        assert any(i.code == SkillIssueCode.INVISIBLE_CHARACTER and i.detail == detail for i in result.issues)


def test_takes_a_leading_byte_order_mark_in_a_resources_text_as_an_encoding_signature_not_hidden_text() -> None:
    assert check(changed(resources=(text_file("references/a.md", f"{hide(0xFEFF)}Fine."),))).ok is True


@pytest.mark.parametrize("code_point", [0x00, 0x07, 0x1B, 0x7F, 0x85], ids=lambda c: f"U+{c:X}")
def test_refuses_a_control_character(code_point: int) -> None:
    assert SkillIssueCode.CONTROL_CHARACTER in codes(check(changed(instructions=f"Read{hide(code_point)}this.")))


def test_lets_tab_and_line_breaks_stand_in_the_instructions() -> None:
    assert check(changed(instructions="a\tb\r\nc\nd")).ok is True


def test_warns_for_a_long_body_and_for_an_empty_one_and_refuses_neither() -> None:
    long = check(changed(instructions="x" * (5001 * 4)))
    empty = check(changed(instructions=""))

    assert long.ok is True
    assert any(
        i.code == SkillIssueCode.BODY_LARGE and i.severity == SkillSeverity.WARNING and i.limit == 5000 for i in long.issues
    )
    assert empty.ok is True
    assert SkillIssueCode.BODY_EMPTY in codes(empty)
    assert check(changed(instructions="x" * (5000 * 4))).issues == ()


def test_refuses_a_file_over_1_mib_a_total_over_5_mib_and_more_than_100_files() -> None:
    big = text_file("references/big.md", "a" * (SkillLimits.FILE_MAX_BYTES + 1))
    many = tuple(text_file(f"references/f{i}.md", "x") for i in range(100))
    heavy = tuple(text_file(f"references/b{i}.md", "a" * SkillLimits.FILE_MAX_BYTES) for i in range(6))

    assert any(
        i.code == SkillIssueCode.FILE_TOO_LARGE and i.subject == "references/big.md"
        for i in check(changed(resources=(big,))).issues
    )
    assert SkillIssueCode.TOO_MANY_FILES in codes(check(changed(resources=many)))  # 100 resources + SKILL.md = 101
    assert SkillIssueCode.TOTAL_TOO_LARGE in codes(check(changed(resources=heavy)))
    assert check(changed(resources=many[:98])).ok is True


def test_refuses_a_resource_that_is_not_text_with_binary_file() -> None:
    result = check(changed(resources=(binary_file("assets/pic.bin", [1, 2, 3, 0, 255]), text_file("references/ok.md", "Fine."))))

    assert result.ok is False
    assert [i.subject for i in result.issues if i.code == SkillIssueCode.BINARY_FILE] == ["assets/pic.bin"]
    bad_utf8 = check(changed(resources=(binary_file("assets/bad-utf8.md", [0xC3, 0x28]),)))
    assert any(i.code == SkillIssueCode.BINARY_FILE for i in bad_utf8.issues)


@pytest.mark.parametrize(
    "path",
    [
        "scripts/run.py",
        "scripts/notes.txt",
        "helper.ps1",
        "tools/build.sh",
        "setup.exe",
        "lib/native.dll",
        "check.bat",
        "hook.js",
    ],
)
def test_does_not_keep_a_script_or_a_program_as_runnable(path: str) -> None:
    result = check(changed(resources=(text_file(path, "echo hi"),)))

    assert result.ok is False
    assert any(i.code == SkillIssueCode.SCRIPT_FILE and i.subject == path for i in result.issues)


@pytest.mark.parametrize(
    "path",
    [
        "../evil.md",
        "a/../../evil.md",
        "/etc/passwd",
        "C:/windows/x.md",
        "C:\\windows\\x.md",
        "C:x.md",
        "a\\b.md",
        "a//b.md",
        "./a.md",
        "a/",
        "SKILL.md",
        "faden.yaml",
        "CON:.md",
        "a/b./c.md",
    ],
)
def test_refuses_an_unsafe_resource_path(path: str) -> None:
    result = check(changed(resources=(text_file(path, "x"),)))

    assert result.ok is False
    assert SkillIssueCode.UNSAFE_PATH in codes(result)


def test_refuses_two_files_of_one_name_whatever_the_case() -> None:
    result = check(changed(resources=(text_file("references/A.md", "1"), text_file("references/a.md", "2"))))

    assert SkillIssueCode.DUPLICATE_PATH in codes(result)


def test_wants_the_faden_yaml_fields_to_read_with_the_modules_own_reader() -> None:
    assert check(changed(extension=fields(keywords=("contract",), priority=100, activation="manual"))).ok is True

    assert SkillIssueCode.FADEN_YAML_UNREADABLE in codes(check(changed(extension=fields(priority=101))))
    assert SkillIssueCode.FADEN_YAML_UNREADABLE in codes(check(changed(extension=fields(activation="sometimes"))))
    assert SkillIssueCode.FADEN_YAML_UNREADABLE in codes(check(changed(extension=fields(keywords=("k" * 101,)))))
    assert SkillIssueCode.INVISIBLE_CHARACTER in codes(check(changed(extension=fields(keywords=(f"a{hide(0x200B)}",)))))


def test_warns_for_a_faden_yaml_field_the_editor_does_not_keep_and_does_not_refuse() -> None:
    result = check(changed(extension=fields(unknown_keys=("mystery",), keywords=("a",))))

    assert result.ok is True
    assert any(
        i.code == SkillIssueCode.FADEN_YAML_UNKNOWN_KEY and i.detail == "mystery" and i.severity == SkillSeverity.WARNING
        for i in result.issues
    )


def test_the_faden_yaml_fields_survive_writing_and_reading_awkward_text_included() -> None:
    original = fields(
        title="Contract: review # 1",
        tags=("legal", "yes"),
        priority=61,
        activation="always",
        keywords=("clause", "Vertragspr\u00fcfung", 'say "hi"', "it's", "a: b", "true", "123", "c:\\x"),
        file_types=(".docx", "pdf"),
        preferred_tools=("read_page", "search.web"),
        allowed_tools=("x",),
        forbidden_tools=("y",),
        knowledge_sources=("z",),
    )
    yaml = write_extension_yaml(original)
    assert yaml is not None

    parsed = workshop.parse_extension(yaml)

    assert parsed.fields is not None
    back = parsed.fields
    assert back.title == original.title
    assert back.tags == original.tags
    assert back.keywords == original.keywords
    assert back.file_types == original.file_types
    assert back.preferred_tools == original.preferred_tools
    assert [back.priority, back.activation] == [61, "always"]
    assert back.allowed_tools == ("x",)
    assert back.forbidden_tools == ("y",)
    assert back.knowledge_sources == ("z",)
    assert parsed.issues == ()


def test_the_faden_yaml_fields_come_back_as_an_error_when_they_do_not_read_and_an_unknown_field_as_a_warning() -> None:
    bad = workshop.parse_extension("priority: 500\n")
    anchors = workshop.parse_extension("a: &x 1\nb: *x\n")
    extra = workshop.parse_extension("title: T\nmystery: 1\ntrigger_rules:\n  keywords: [a]\n  intents: [b]\n")

    assert bad.fields is None
    assert any(i.code == SkillIssueCode.FADEN_YAML_UNREADABLE and i.is_error for i in bad.issues)
    assert anchors.fields is None
    assert extra.fields is not None
    assert extra.fields.unknown_keys == ("mystery", "trigger_rules.intents")
    assert len(extra.issues) > 0
    assert all(i.severity == SkillSeverity.WARNING for i in extra.issues)


def test_skill_md_round_trips_and_reads_loose_forms() -> None:
    document = changed(license="MIT", compatibility="needs: nothing", metadata={"a": "b: c"}, allowed_tools="read_page")

    parsed = parse_skill_markdown(write_skill_markdown(document))

    assert isinstance(parsed, SkillMarkdownParseOk)
    back = parsed.document
    assert [back.name, back.description, back.license, back.compatibility, back.allowed_tools] == [
        document.name,
        document.description,
        "MIT",
        "needs: nothing",
        "read_page",
    ]
    assert back.metadata["a"] == "b: c"
    assert back.instructions.strip() == document.instructions.strip()

    loose = parse_skill_markdown(
        "\r\n---\r\nname: a-b\r\ndescription: >\r\n  Folded text\r\n  over lines.\r\n"
        "allowed-tools:\r\n  - read_page\r\n  - find_tool\r\nextra: 1\r\n---\r\nBody\r\n"
    )
    assert isinstance(loose, SkillMarkdownParseOk)
    assert [
        loose.document.name,
        loose.document.description,
        loose.document.allowed_tools,
        loose.document.instructions.strip(),
    ] == [
        "a-b",
        "Folded text over lines.",
        "read_page find_tool",
        "Body",
    ]
    assert loose.document.unknown_keys == ("extra",)

    assert not isinstance(parse_skill_markdown("# no frontmatter"), SkillMarkdownParseOk)
    assert not isinstance(parse_skill_markdown("---\nname: a\n"), SkillMarkdownParseOk)
    assert not isinstance(parse_skill_markdown("---\nname: a\nname: b\n---\n"), SkillMarkdownParseOk)
    assert not isinstance(parse_skill_markdown('---\nname: "unclosed\n---\n'), SkillMarkdownParseOk)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SQL Review", "sql-review"),
        ("  Code  Review!! ", "code-review"),
        ("\u00dcberpr\u00fcfung", "berpr-fung"),
        ("!!!", "new-skill"),
        ("", "new-skill"),
    ],
)
def test_makes_a_name_from_any_text_as_core_does(text: str, expected: str) -> None:
    assert slugify_skill_name(text) == expected


def test_cuts_a_slug_at_64_characters_without_a_trailing_hyphen() -> None:
    slug = slugify_skill_name(f"{'a' * 63} b")

    assert len(slug) <= 64
    assert not slug.endswith("-")


def test_keeps_the_six_fields_only_when_it_writes_a_skill() -> None:
    text = write_skill_markdown(changed(extension=fields(keywords=("clause",), title="Contract review")))

    assert text.startswith("---\nname: contract-review\ndescription: ")
    assert "keywords" not in text
    assert "title" not in text


def test_keeps_an_emojis_presentation_selector_after_the_emoji_and_refuses_one_on_its_own_or_a_second_one() -> None:
    assert check(changed(description="Reviews contracts \u2764\ufe0f and \u263a\ufe0e.")).ok is True
    for text in (
        "\ufe0fReviews contracts.",
        "Reviews \u2764\ufe0f\ufe0f contracts.",
        "Reviews \u200b\ufe0f contracts.",
        "Reviews \ufe0f contracts.",
    ):
        assert check(changed(description=text)).ok is False, repr(text)
