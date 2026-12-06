"""The shared contracts of the skill editor, tested directly. TypeScript: none of the TypeScript tests call these functions on
their own (the skills module's tests reach them through the workshop), so every case here is added for the port.

Covered: `SkillLimits`, the enums and their values, `create_skill_entry`, `skill_file_text` and `skill_file_from_text`,
`create_extension_fields`, `extension_fields_are_empty`, `create_skill_document`, `skill_issue`, `skill_check`,
`skill_save_result`, `import_analysis`, `LOAD_SKILL_TOOL`, `DEFAULT_SKILL_PRIORITY`, and the shape of `SkillWorkshop`.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence

import pytest

from fadenstack.agents.skill_authoring import (
    DEFAULT_SKILL_PRIORITY,
    LOAD_SKILL_TOOL,
    ImportAnalysis,
    SkillCheck,
    SkillDocument,
    SkillEntry,
    SkillExtensionFields,
    SkillExtensionParse,
    SkillFile,
    SkillIssue,
    SkillIssueCode,
    SkillLimits,
    SkillOrigin,
    SkillReadResult,
    SkillSaveResult,
    SkillSaveStatus,
    SkillSeverity,
    SkillTestMatch,
    SkillTestResult,
    SkillWorkshop,
    SkillZipFile,
    create_extension_fields,
    create_skill_document,
    create_skill_entry,
    extension_fields_are_empty,
    import_analysis,
    skill_check,
    skill_file_from_text,
    skill_file_text,
    skill_issue,
    skill_save_result,
)

ERROR = SkillSeverity.ERROR
WARNING = SkillSeverity.WARNING


def test_the_limits_keep_their_numbers() -> None:
    assert SkillLimits.NAME_MAX == 64
    assert SkillLimits.DESCRIPTION_MAX == 1024
    assert SkillLimits.COMPATIBILITY_MAX == 500
    assert SkillLimits.BODY_ADVISORY_TOKENS == 5000
    assert SkillLimits.CHARACTERS_PER_TOKEN == 4
    assert SkillLimits.FILE_MAX_BYTES == 1_048_576
    assert SkillLimits.TOTAL_MAX_BYTES == 5_242_880
    assert SkillLimits.FILES_MAX == 100
    assert SkillLimits.EXPANSION_RATIO_MAX == 100
    assert SkillLimits.PATH_MAX == 200
    assert SkillLimits.PATH_PART_MAX == 100
    assert SkillLimits.ZIP_MAX_BYTES == 6_291_456


def test_the_constants() -> None:
    assert DEFAULT_SKILL_PRIORITY == 50
    assert LOAD_SKILL_TOOL == "load_skill"


def test_the_enums_keep_typescripts_values() -> None:
    assert {m.name: m.value for m in SkillOrigin} == {"BUNDLED": "bundled", "OWN": "own", "ORGANISATION": "organisation"}
    assert {m.name: m.value for m in SkillSeverity} == {"ERROR": "error", "WARNING": "warning"}
    assert {m.name: m.value for m in SkillSaveStatus} == {
        "SAVED": "saved",
        "EXISTS": "exists",
        "REFUSED": "refused",
        "NOT_ALLOWED": "notAllowed",
        "FAILED": "failed",
    }
    assert [m.value for m in SkillIssueCode] == [
        "NameMissing",
        "NameForm",
        "NameTooLong",
        "NameNotFolder",
        "NameReserved",
        "DescriptionMissing",
        "DescriptionTooLong",
        "CompatibilityTooLong",
        "UnknownKey",
        "InvisibleCharacter",
        "ControlCharacter",
        "BodyEmpty",
        "BodyLarge",
        "TotalTooLarge",
        "FileTooLarge",
        "TooManyFiles",
        "ScriptFile",
        "UnsafePath",
        "DuplicatePath",
        "LinkEntry",
        "ZipBomb",
        "NotAZip",
        "SkillMdMissing",
        "SkillMdUnreadable",
        "FadenYamlUnreadable",
        "FadenYamlUnknownKey",
        "ReadFailed",
        "BinaryFile",
    ]


def test_an_enum_member_is_its_value_as_text() -> None:
    assert SkillOrigin.OWN == "own"
    assert str(SkillSaveStatus.NOT_ALLOWED) == "notAllowed"


class TestCreateSkillEntry:
    def test_an_own_skill_is_the_persons_to_edit_and_switch_and_is_not_reviewed(self) -> None:
        entry = create_skill_entry("a", "d", SkillOrigin.OWN, True)
        assert entry == SkillEntry(
            name="a",
            description="d",
            origin=SkillOrigin.OWN,
            enabled=True,
            is_broken=False,
            broken_issue=None,
            is_read_only=False,
            can_switch=True,
            not_reviewed=True,
        )

    def test_a_bundled_skill_is_read_only_and_switchable_and_reviewed(self) -> None:
        entry = create_skill_entry("a", "d", SkillOrigin.BUNDLED, False)
        assert (entry.is_read_only, entry.can_switch, entry.not_reviewed, entry.enabled) == (True, True, False, False)

    def test_an_organisation_skill_is_read_only_and_the_organisations_to_switch(self) -> None:
        entry = create_skill_entry("a", "d", SkillOrigin.ORGANISATION, True)
        assert (entry.is_read_only, entry.can_switch, entry.not_reviewed) == (True, False, False)

    def test_a_broken_skill_keeps_its_issue_and_a_sound_one_drops_it(self) -> None:
        issue = skill_issue(SkillIssueCode.NAME_FORM, ERROR, "name")
        assert create_skill_entry("a", "d", SkillOrigin.OWN, True, True, issue).broken_issue == issue
        assert create_skill_entry("a", "d", SkillOrigin.OWN, True, True).broken_issue is None
        assert create_skill_entry("a", "d", SkillOrigin.OWN, True, False, issue).broken_issue is None

    def test_an_entry_cannot_be_changed(self) -> None:
        entry = create_skill_entry("a", "d", SkillOrigin.OWN, True)
        with pytest.raises(dataclasses.FrozenInstanceError):
            entry.name = "b"  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]


class TestSkillFileText:
    def test_text_is_decoded_as_utf8(self) -> None:
        assert skill_file_text(SkillFile("a.md", "café".encode())) == "café"

    def test_an_empty_file_is_empty_text(self) -> None:
        assert skill_file_text(SkillFile("a.md", b"")) == ""

    def test_a_nul_byte_makes_a_file_binary(self) -> None:
        assert skill_file_text(SkillFile("a.bin", b"ab\x00cd")) is None

    @pytest.mark.parametrize("data", [b"\xff\xfe", b"\xc3", b"\xc0\xaf", b"\xed\xa0\x80"])
    def test_bytes_that_are_not_utf8_make_a_file_binary(self, data: bytes) -> None:
        assert skill_file_text(SkillFile("a.bin", data)) is None

    def test_a_byte_order_mark_is_kept_in_the_text(self) -> None:
        assert skill_file_text(SkillFile("a.md", b"\xef\xbb\xbfx")) == chr(0xFEFF) + "x"


class TestSkillFileFromText:
    def test_encodes_as_utf8_without_a_byte_order_mark(self) -> None:
        file = skill_file_from_text("dir/a.md", "xé")
        assert file.path == "dir/a.md"
        assert file.bytes == b"x\xc3\xa9"

    def test_round_trips_through_skill_file_text(self) -> None:
        text = "line\nline" + chr(0x1F600) + chr(0xFEFF)
        assert skill_file_text(skill_file_from_text("a", text)) == text

    def test_a_lone_surrogate_half_becomes_the_replacement_character(self) -> None:
        assert skill_file_from_text("a", "a" + chr(0xD800) + "b").bytes == b"a" + b"\xef\xbf\xbd" + b"b"

    def test_a_pair_of_halves_is_one_character(self) -> None:
        assert skill_file_from_text("a", chr(0xD83D) + chr(0xDE00)).bytes == chr(0x1F600).encode()


class TestExtensionFields:
    def test_the_defaults_are_what_no_file_says(self) -> None:
        fields = create_extension_fields()
        assert fields == SkillExtensionFields()
        assert fields.title == ""
        assert fields.tags == ()
        assert fields.priority == 50
        assert fields.activation == "auto"
        assert fields.keywords == ()
        assert fields.file_types == ()
        assert fields.preferred_tools == ()
        assert fields.allowed_tools == ()
        assert fields.forbidden_tools == ()
        assert fields.knowledge_sources == ()
        assert fields.unknown_keys == ()

    def test_changes_are_laid_over_the_defaults(self) -> None:
        fields = create_extension_fields(title="T", priority=7, keywords=("k",))
        assert (fields.title, fields.priority, fields.keywords, fields.activation) == ("T", 7, ("k",), "auto")

    def test_a_list_given_becomes_a_tuple(self) -> None:
        fields = create_extension_fields(tags=["a", "b"])  # type: ignore[typeddict-item]  # pyright: ignore[reportArgumentType]
        assert fields.tags == ("a", "b")

    def test_the_fields_cannot_be_changed(self) -> None:
        with pytest.raises(dataclasses.FrozenInstanceError):
            create_extension_fields().title = "x"  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]

    def test_defaults_say_nothing(self) -> None:
        assert extension_fields_are_empty(create_extension_fields()) is True

    def test_unknown_keys_are_not_said_so_they_do_not_count(self) -> None:
        assert extension_fields_are_empty(create_extension_fields(unknown_keys=("x",))) is True

    @pytest.mark.parametrize(
        "changes",
        [
            {"title": "t"},
            {"tags": ("a",)},
            {"priority": 51},
            {"priority": 0},
            {"activation": "always"},
            {"keywords": ("a",)},
            {"file_types": ("a",)},
            {"preferred_tools": ("a",)},
            {"allowed_tools": ("a",)},
            {"forbidden_tools": ("a",)},
            {"knowledge_sources": ("a",)},
        ],
    )
    def test_any_field_that_says_something_makes_them_not_empty(self, changes: dict[str, object]) -> None:
        assert extension_fields_are_empty(create_extension_fields(**changes)) is False  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]


class TestCreateSkillDocument:
    def test_the_defaults_are_an_empty_document(self) -> None:
        document = create_skill_document()
        assert document == SkillDocument()
        assert (document.name, document.description, document.license, document.compatibility) == ("", "", "", "")
        assert document.metadata == {}
        assert (document.allowed_tools, document.instructions) == ("", "")
        assert document.extension == create_extension_fields()
        assert document.resources == ()
        assert document.unknown_keys == ()

    def test_changes_are_laid_over_the_defaults(self) -> None:
        extension = create_extension_fields(title="T")
        document = create_skill_document(name="a", instructions="x", extension=extension)
        assert (document.name, document.instructions, document.extension) == ("a", "x", extension)

    def test_the_metadata_is_a_copy_nobody_can_change(self) -> None:
        source = {"a": "b"}
        document = create_skill_document(metadata=source)
        source["c"] = "d"
        assert dict(document.metadata) == {"a": "b"}
        with pytest.raises(TypeError):
            document.metadata["x"] = "y"  # type: ignore[index]  # pyright: ignore[reportIndexIssue]

    def test_resources_and_unknown_keys_become_tuples(self) -> None:
        file = SkillFile("a.md", b"x")
        document = create_skill_document(resources=[file], unknown_keys=["k"])  # type: ignore[typeddict-item]  # pyright: ignore[reportArgumentType]
        assert document.resources == (file,)
        assert document.unknown_keys == ("k",)

    def test_a_changed_copy_is_made_with_replace(self) -> None:
        document = create_skill_document(name="a")
        assert dataclasses.replace(document, name="b").name == "b"
        assert document.name == "a"

    def test_a_document_equals_another_with_the_same_content(self) -> None:
        assert create_skill_document(name="a", metadata={"k": "v"}) == create_skill_document(name="a", metadata={"k": "v"})


class TestSkillIssue:
    def test_an_error_is_an_error(self) -> None:
        issue = skill_issue(SkillIssueCode.NAME_MISSING, ERROR)
        assert issue.is_error is True
        assert (issue.subject, issue.limit, issue.actual, issue.detail) == (None, 0, 0, None)

    def test_a_warning_is_not(self) -> None:
        assert skill_issue(SkillIssueCode.BODY_LARGE, WARNING).is_error is False

    def test_carries_the_subject_the_numbers_and_the_detail(self) -> None:
        issue = skill_issue(SkillIssueCode.NAME_TOO_LONG, ERROR, "name", limit=64, actual=65, detail="x")
        assert issue == SkillIssue(SkillIssueCode.NAME_TOO_LONG, ERROR, "name", 64, 65, "x")

    def test_a_limit_of_zero_given_is_kept_as_zero(self) -> None:
        assert skill_issue(SkillIssueCode.NAME_TOO_LONG, ERROR, limit=0, actual=0).limit == 0


class TestSkillCheck:
    def test_no_findings_is_ok(self) -> None:
        check = skill_check([])
        assert (check.issues, check.has_errors, check.ok) == ((), False, True)

    def test_a_warning_alone_is_ok(self) -> None:
        check = skill_check([skill_issue(SkillIssueCode.BODY_LARGE, WARNING)])
        assert (check.has_errors, check.ok) == (False, True)

    def test_one_error_among_warnings_is_not_ok(self) -> None:
        check = skill_check([skill_issue(SkillIssueCode.BODY_LARGE, WARNING), skill_issue(SkillIssueCode.NAME_FORM, ERROR)])
        assert (check.has_errors, check.ok) == (True, False)

    def test_keeps_the_findings_in_order(self) -> None:
        issues = [skill_issue(SkillIssueCode.NAME_FORM, ERROR), skill_issue(SkillIssueCode.UNKNOWN_KEY, ERROR, "x")]
        assert skill_check(issues) == SkillCheck(tuple(issues))


class TestSkillSaveResult:
    def test_saved_is_only_the_saved_status(self) -> None:
        assert {s: skill_save_result(s).saved for s in SkillSaveStatus} == {
            SkillSaveStatus.SAVED: True,
            SkillSaveStatus.EXISTS: False,
            SkillSaveStatus.REFUSED: False,
            SkillSaveStatus.NOT_ALLOWED: False,
            SkillSaveStatus.FAILED: False,
        }

    def test_defaults_to_no_issues_and_no_name(self) -> None:
        result = skill_save_result(SkillSaveStatus.SAVED)
        assert (result.issues, result.name) == ((), None)

    def test_carries_the_issues_and_the_name(self) -> None:
        issue = skill_issue(SkillIssueCode.NAME_FORM, ERROR)
        result = skill_save_result(SkillSaveStatus.REFUSED, [issue], "a-b")
        assert result == SkillSaveResult(SkillSaveStatus.REFUSED, (issue,), "a-b")


class TestImportAnalysis:
    def test_a_document_without_errors_can_go_ahead(self) -> None:
        analysis = import_analysis(
            "a.zip", create_skill_document(name="a"), [skill_issue(SkillIssueCode.BODY_LARGE, WARNING)], False, 2, 99
        )
        assert analysis.ok is True
        assert (analysis.source, analysis.would_replace, analysis.file_count, analysis.total_bytes) == ("a.zip", False, 2, 99)

    def test_an_error_stops_it(self) -> None:
        analysis = import_analysis("a.zip", create_skill_document(), [skill_issue(SkillIssueCode.NAME_FORM, ERROR)], False, 1, 1)
        assert analysis.ok is False

    def test_no_document_stops_it(self) -> None:
        assert import_analysis("a.zip", None, [], False, 0, 0).ok is False

    def test_may_replace_an_existing_skill_and_still_be_ok(self) -> None:
        assert import_analysis("a.zip", create_skill_document(name="a"), [], True, 1, 1).would_replace is True
        assert import_analysis("a.zip", create_skill_document(name="a"), [], True, 1, 1).ok is True

    def test_the_issues_are_kept_as_a_tuple(self) -> None:
        issue = skill_issue(SkillIssueCode.NAME_FORM, ERROR)
        assert import_analysis("a.zip", None, [issue], False, 0, 0).issues == (issue,)


class TestPlainValues:
    def test_the_read_result_the_zip_file_and_the_parse_hold_what_they_are_given(self) -> None:
        issue = skill_issue(SkillIssueCode.READ_FAILED, ERROR)
        read = SkillReadResult(None, SkillOrigin.OWN, (issue,))
        assert (read.document, read.origin, read.issues) == (None, SkillOrigin.OWN, (issue,))
        assert SkillZipFile("a.zip", b"PK").bytes == b"PK"
        assert SkillExtensionParse(None, (issue,)).fields is None

    def test_the_test_result_holds_what_the_pre_selection_did(self) -> None:
        match = SkillTestMatch("a", "keyword", 2.5)
        result = SkillTestResult(("a",), (match,), ("a",), "instructions", True)
        assert result.matches[0].matched_by == "keyword"
        assert (result.listed, result.preloaded, result.model_instructions, result.edited_listed) == (
            ("a",),
            ("a",),
            "instructions",
            True,
        )
        assert SkillTestResult((), (), (), None, False).model_instructions is None

    def test_an_analysis_is_a_value(self) -> None:
        assert isinstance(import_analysis("s", None, [], False, 0, 0), ImportAnalysis)


class _Workshop:
    """The smallest thing that is a `SkillWorkshop`."""

    async def list(self) -> Sequence[SkillEntry]:
        return []

    async def read(self, name: str) -> SkillReadResult:
        return SkillReadResult(None, SkillOrigin.OWN, ())

    def check(self, document: SkillDocument, folder_name: str | None = None) -> SkillCheck:
        return skill_check([])

    async def save(
        self, document: SkillDocument, previous_name: str | None = None, replace_existing: bool = False
    ) -> SkillSaveResult:
        return skill_save_result(SkillSaveStatus.SAVED, (), document.name)

    async def delete(self, name: str) -> bool:
        return False

    async def set_enabled(self, name: str, enabled: bool) -> None:
        return None

    async def analyze_zip(self, zip: bytes, source: str) -> ImportAnalysis:
        return import_analysis(source, None, [], False, 0, len(zip))

    async def commit_import(self, analysis: ImportAnalysis, replace_existing: bool) -> SkillSaveResult:
        return skill_save_result(SkillSaveStatus.FAILED)

    async def export_zip(self, name: str) -> bytes | None:
        return None

    def parse_extension(self, text: str) -> SkillExtensionParse:
        return SkillExtensionParse(create_extension_fields(), ())

    async def test(self, prompt: str, edited: SkillDocument | None = None, edited_from: str | None = None) -> SkillTestResult:
        return SkillTestResult((), (), (), None, False)


async def test_a_class_with_the_methods_serves_as_a_skill_workshop() -> None:
    workshop: SkillWorkshop = _Workshop()
    assert await workshop.list() == []
    assert workshop.check(create_skill_document()).ok is True
    assert (await workshop.save(create_skill_document(name="a"))).saved is True
    assert (await workshop.analyze_zip(b"PK", "a.zip")).total_bytes == 2
    assert await workshop.export_zip("a") is None
