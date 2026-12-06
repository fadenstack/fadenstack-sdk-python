"""What the skill editor and the skills module share. The layers keep `@fadenstack/ui` from importing a module and a module
from importing `@fadenstack/ui` (the architecture test), so the contracts sit here, in the core, as .NET puts them in
`Fadenstack.Agents` (`Fadenstack.SkillAuthoring`): `@fadenstack/ui` builds its view models on `SkillWorkshop`, and
`@fadenstack/skills` implements it over the person's skills in IndexedDB. TypeScript: `@fadenstack/agents`
`skillAuthoring.ts`. .NET: `SkillAuthoring.cs`.

Python adaptations: the string unions are `StrEnum`s with TypeScript's values; the options objects of `createSkillDocument`
and `createExtensionFields` are keyword-only arguments; the values are frozen dataclasses, their lists are tuples, and a
derived flag (`isError`, `hasErrors`, `ok`, `saved`) is a property; there is no `signal` (Python cancels the task).
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Protocol, TypedDict, Unpack

from fadenstack.client import SkillOption

__all__ = [
    "DEFAULT_SKILL_PRIORITY",
    "LOAD_SKILL_TOOL",
    "ImportAnalysis",
    "OrganisationSkills",
    "SkillCheck",
    "SkillDocument",
    "SkillDocumentChanges",
    "SkillEntry",
    "SkillExtensionChanges",
    "SkillExtensionFields",
    "SkillExtensionParse",
    "SkillFile",
    "SkillIssue",
    "SkillIssueCode",
    "SkillLimits",
    "SkillOrigin",
    "SkillReadResult",
    "SkillSaveResult",
    "SkillSaveStatus",
    "SkillSeverity",
    "SkillTestMatch",
    "SkillTestResult",
    "SkillWorkshop",
    "SkillZipFile",
    "create_extension_fields",
    "create_skill_document",
    "create_skill_entry",
    "extension_fields_are_empty",
    "import_analysis",
    "skill_check",
    "skill_file_from_text",
    "skill_file_text",
    "skill_issue",
    "skill_save_result",
]

_Bytes = bytes


class SkillLimits:
    """The limits of a skill (core's `NAME_MAX` and `DESCRIPTION_MAX`, and the editor's own for sizes). TypeScript:
    `SkillLimits` (`nameMax` is `NAME_MAX`, and so on). Lengths count code points."""

    NAME_MAX: Final = 64
    """The name: 1 to 64 characters."""
    DESCRIPTION_MAX: Final = 1024
    COMPATIBILITY_MAX: Final = 500
    BODY_ADVISORY_TOKENS: Final = 5000
    """The body's advisory size in tokens (a warning, not a refusal); a token is counted as 4 characters."""
    CHARACTERS_PER_TOKEN: Final = 4
    FILE_MAX_BYTES: Final = 1024 * 1024
    """A file of a skill, in bytes."""
    TOTAL_MAX_BYTES: Final = 5 * 1024 * 1024
    """All the files of a skill, in bytes (what a zip may expand to)."""
    FILES_MAX: Final = 100
    """The files of a skill, SKILL.md and faden.yaml included."""
    EXPANSION_RATIO_MAX: Final = 100
    """A zip that expands to more than this many times its size is refused."""
    PATH_MAX: Final = 200
    """The longest path of a resource, and of one of its parts."""
    PATH_PART_MAX: Final = 100
    ZIP_MAX_BYTES: Final = 6 * 1024 * 1024
    """The longest zip taken in (the compressed file)."""


class SkillOrigin(StrEnum):
    """Where a skill comes from. TypeScript: `SkillOrigin` (same values)."""

    BUNDLED = "bundled"
    """Inside the app, signed with it: read only."""
    OWN = "own"
    """The person's own, kept in their browser's database: not reviewed by anyone."""
    ORGANISATION = "organisation"
    """The organisation's, from the server (governed mode): read only, never its instructions."""


class SkillSeverity(StrEnum):
    """How bad a finding is. TypeScript: `SkillSeverity` (same values)."""

    ERROR = "error"
    """Saving is refused."""
    WARNING = "warning"
    """Said, not refused."""


class SkillIssueCode(StrEnum):
    """What a check found. TypeScript: `SkillIssueCode` (same values)."""

    NAME_MISSING = "NameMissing"
    NAME_FORM = "NameForm"
    NAME_TOO_LONG = "NameTooLong"
    NAME_NOT_FOLDER = "NameNotFolder"
    NAME_RESERVED = "NameReserved"
    DESCRIPTION_MISSING = "DescriptionMissing"
    DESCRIPTION_TOO_LONG = "DescriptionTooLong"
    COMPATIBILITY_TOO_LONG = "CompatibilityTooLong"
    UNKNOWN_KEY = "UnknownKey"
    INVISIBLE_CHARACTER = "InvisibleCharacter"
    CONTROL_CHARACTER = "ControlCharacter"
    BODY_EMPTY = "BodyEmpty"
    BODY_LARGE = "BodyLarge"
    TOTAL_TOO_LARGE = "TotalTooLarge"
    FILE_TOO_LARGE = "FileTooLarge"
    TOO_MANY_FILES = "TooManyFiles"
    SCRIPT_FILE = "ScriptFile"
    UNSAFE_PATH = "UnsafePath"
    DUPLICATE_PATH = "DuplicatePath"
    LINK_ENTRY = "LinkEntry"
    ZIP_BOMB = "ZipBomb"
    NOT_A_ZIP = "NotAZip"
    SKILL_MD_MISSING = "SkillMdMissing"
    SKILL_MD_UNREADABLE = "SkillMdUnreadable"
    FADEN_YAML_UNREADABLE = "FadenYamlUnreadable"
    FADEN_YAML_UNKNOWN_KEY = "FadenYamlUnknownKey"
    READ_FAILED = "ReadFailed"
    BINARY_FILE = "BinaryFile"
    """TypeScript only (a skill is text in a browser's database, with no file system): a resource that is not text."""


class SkillSaveStatus(StrEnum):
    """How a save went. TypeScript: `SkillSaveStatus` (same values)."""

    SAVED = "saved"
    EXISTS = "exists"
    """A skill of that name exists and the person has not confirmed replacing it."""
    REFUSED = "refused"
    """The checks found errors; nothing was written."""
    NOT_ALLOWED = "notAllowed"
    """A bundled or organisation skill, or a name that is not the person's to write."""
    FAILED = "failed"
    """The skill could not be written; nothing was changed."""


DEFAULT_SKILL_PRIORITY: Final = 50


@dataclass(frozen=True, slots=True)
class SkillIssue:
    """One finding of a check: what, how bad, where (a field or a file), and the numbers or text that go with it."""

    code: SkillIssueCode
    severity: SkillSeverity
    subject: str | None = None
    limit: int = 0
    actual: int = 0
    detail: str | None = None

    @property
    def is_error(self) -> bool:
        """TypeScript: `isError`."""
        return self.severity == SkillSeverity.ERROR


def skill_issue(
    code: SkillIssueCode,
    severity: SkillSeverity,
    subject: str | None = None,
    *,
    limit: int | None = None,
    actual: int | None = None,
    detail: str | None = None,
) -> SkillIssue:
    """A finding; `limit` and `actual` are 0 when not given. TypeScript: `skillIssue`."""
    return SkillIssue(code, severity, subject, 0 if limit is None else limit, 0 if actual is None else actual, detail)


@dataclass(frozen=True, slots=True)
class SkillEntry:
    """One skill in the library."""

    name: str
    description: str
    origin: SkillOrigin
    enabled: bool
    is_broken: bool
    """The record breaks a rule: the module does not list it; the person can open it to fix or delete it. TypeScript:
    `isBroken`."""
    broken_issue: SkillIssue | None
    """Why it is broken, as a check's finding, when the library knows (`None` otherwise); the view model says it in words.
    TypeScript: `brokenIssue`."""
    is_read_only: bool
    """Not the person's own: bundled and organisation skills are read only. TypeScript: `isReadOnly`."""
    can_switch: bool
    """The on/off switch is the person's for bundled and own skills; the organisation decides its own. TypeScript:
    `canSwitch`."""
    not_reviewed: bool
    """Own skills carry the label "not reviewed". TypeScript: `notReviewed`."""


def create_skill_entry(  # noqa: PLR0917
    name: str,
    description: str,
    origin: SkillOrigin,
    enabled: bool,
    is_broken: bool = False,
    broken_issue: SkillIssue | None = None,
) -> SkillEntry:
    """A library entry with what follows from its origin worked out. TypeScript: `createSkillEntry`."""
    return SkillEntry(
        name=name,
        description=description,
        origin=origin,
        enabled=enabled,
        is_broken=is_broken,
        broken_issue=broken_issue if is_broken else None,
        is_read_only=origin != SkillOrigin.OWN,
        can_switch=origin != SkillOrigin.ORGANISATION,
        not_reviewed=origin == SkillOrigin.OWN,
    )


@dataclass(frozen=True, slots=True)
class SkillFile:
    """A file of a skill (a resource): its path relative to the skill, with forward slashes, and its content."""

    path: str
    bytes: _Bytes


_SURROGATE: Final = re.compile("[\ud800-\udfff]")


def merge_surrogates(text: str) -> str:
    """Joins the UTF-16 halves a `\\uXXXX` escape may leave in a Python string into the characters they spell, as
    JavaScript does without being asked; a half that has no partner stays as it is."""
    if _SURROGATE.search(text) is None:
        return text
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")


def skill_file_text(file: SkillFile) -> str | None:
    """The content as UTF-8 text when it is text (no NUL byte, valid UTF-8; a byte order mark is kept); `None` for a binary
    file. TypeScript: `skillFileText`."""
    if 0 in file.bytes:
        return None
    try:
        return file.bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None


def skill_file_from_text(path: str, text: str) -> SkillFile:
    """A file from text, as UTF-8 without a byte order mark; a lone surrogate half becomes U+FFFD, as the browser's
    encoder does. TypeScript: `skillFileFromText`."""
    clean = _SURROGATE.sub("\ufffd", merge_surrogates(text))
    return SkillFile(path, clean.encode("utf-8"))


class SkillExtensionChanges(TypedDict, total=False):
    """The fields `create_extension_fields` takes in place of the defaults. TypeScript: `Partial<SkillExtensionFields>`."""

    title: str
    tags: tuple[str, ...]
    priority: int
    activation: str
    keywords: tuple[str, ...]
    file_types: tuple[str, ...]
    preferred_tools: tuple[str, ...]
    allowed_tools: tuple[str, ...]
    forbidden_tools: tuple[str, ...]
    knowledge_sources: tuple[str, ...]
    unknown_keys: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SkillExtensionFields:
    """What a skill's `faden.yaml` says (Fadenstack's extras: filter, rank, pre-load, preferred tools). The defaults are
    what no file says."""

    title: str = ""
    tags: tuple[str, ...] = ()
    priority: int = DEFAULT_SKILL_PRIORITY
    """0 to 100."""
    activation: str = "auto"
    """`auto` (when the message matches), `always`, `manual` (only when named)."""
    keywords: tuple[str, ...] = ()
    file_types: tuple[str, ...] = ()
    """TypeScript: `fileTypes`."""
    preferred_tools: tuple[str, ...] = ()
    """A hint in the prompt, nothing else: it grants nothing. TypeScript: `preferredTools`."""
    allowed_tools: tuple[str, ...] = ()
    """Read and kept, never used (core's fields). TypeScript: `allowedTools`."""
    forbidden_tools: tuple[str, ...] = ()
    """TypeScript: `forbiddenTools`."""
    knowledge_sources: tuple[str, ...] = ()
    """TypeScript: `knowledgeSources`."""
    unknown_keys: tuple[str, ...] = ()
    """Keys of the file this editor does not know: a Save would drop them. TypeScript: `unknownKeys`."""

    def __post_init__(self) -> None:
        # Lists given by a caller become tuples, so the values stay as they were made.
        for name in (
            "tags",
            "keywords",
            "file_types",
            "preferred_tools",
            "allowed_tools",
            "forbidden_tools",
            "knowledge_sources",
            "unknown_keys",
        ):
            object.__setattr__(self, name, tuple(getattr(self, name)))


def create_extension_fields(**changes: Unpack[SkillExtensionChanges]) -> SkillExtensionFields:
    """The defaults with `changes` laid over them. TypeScript: `createExtensionFields`."""
    return SkillExtensionFields(**changes)


def extension_fields_are_empty(fields: SkillExtensionFields) -> bool:
    """Whether the fields say nothing (no `faden.yaml` is written). The unknown keys are not said, so they do not count.
    TypeScript: `extensionFieldsAreEmpty`."""
    return (
        len(fields.title) == 0
        and len(fields.tags) == 0
        and fields.priority == DEFAULT_SKILL_PRIORITY
        and fields.activation == "auto"
        and len(fields.keywords) == 0
        and len(fields.file_types) == 0
        and len(fields.preferred_tools) == 0
        and len(fields.allowed_tools) == 0
        and len(fields.forbidden_tools) == 0
        and len(fields.knowledge_sources) == 0
    )


class SkillDocumentChanges(TypedDict, total=False):
    """The fields `create_skill_document` takes in place of the defaults. TypeScript: `Partial<SkillDocument>`."""

    name: str
    description: str
    license: str
    compatibility: str
    metadata: Mapping[str, str]
    allowed_tools: str
    instructions: str
    extension: SkillExtensionFields
    resources: tuple[SkillFile, ...]
    unknown_keys: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SkillDocument:
    """A skill as the editor works on it: the six standard fields, the instructions, the `faden.yaml` fields and the
    resource files. Frozen: `dataclasses.replace` makes the edited copy."""

    name: str = ""
    description: str = ""
    license: str = ""
    compatibility: str = ""
    metadata: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    allowed_tools: str = ""
    """The experimental `allowed-tools` field, as written (space-separated). TypeScript: `allowedTools`."""
    instructions: str = ""
    """The SKILL.md's body: the instructions, Markdown."""
    extension: SkillExtensionFields = field(default_factory=SkillExtensionFields)
    resources: tuple[SkillFile, ...] = ()
    """The files beside SKILL.md and faden.yaml."""
    unknown_keys: tuple[str, ...] = ()
    """Frontmatter keys beyond the six: a document that has any cannot be saved (claude.ai rejects them, and a clean
    SKILL.md moves to any agent). TypeScript: `unknownKeys`."""

    def __post_init__(self) -> None:
        # A copy nobody can change behind the document's back.
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))
        object.__setattr__(self, "resources", tuple(self.resources))
        object.__setattr__(self, "unknown_keys", tuple(self.unknown_keys))


def create_skill_document(**changes: Unpack[SkillDocumentChanges]) -> SkillDocument:
    """The defaults with `changes` laid over them. TypeScript: `createSkillDocument`."""
    return SkillDocument(**changes)


@dataclass(frozen=True, slots=True)
class SkillCheck:
    """The result of the checks before saving (one validator, used by the editor, the import and the draft)."""

    issues: tuple[SkillIssue, ...]

    @property
    def has_errors(self) -> bool:
        """TypeScript: `hasErrors`."""
        return any(i.is_error for i in self.issues)

    @property
    def ok(self) -> bool:
        return not self.has_errors


def skill_check(issues: Sequence[SkillIssue]) -> SkillCheck:
    """The result of a check over its findings. TypeScript: `skillCheck`."""
    return SkillCheck(tuple(issues))


@dataclass(frozen=True, slots=True)
class SkillSaveResult:
    status: SkillSaveStatus
    issues: tuple[SkillIssue, ...] = ()
    name: str | None = None

    @property
    def saved(self) -> bool:
        return self.status == SkillSaveStatus.SAVED


def skill_save_result(status: SkillSaveStatus, issues: Sequence[SkillIssue] = (), name: str | None = None) -> SkillSaveResult:
    """The result of a save. TypeScript: `skillSaveResult`."""
    return SkillSaveResult(status, tuple(issues), name)


@dataclass(frozen=True, slots=True)
class SkillReadResult:
    """A skill read from the library, or why it could not be."""

    document: SkillDocument | None
    origin: SkillOrigin
    issues: tuple[SkillIssue, ...]


@dataclass(frozen=True, slots=True)
class ImportAnalysis:
    """What an import found; nothing is written until `SkillWorkshop.commit_import`, after the person confirms."""

    source: str
    document: SkillDocument | None
    issues: tuple[SkillIssue, ...]
    would_replace: bool
    """TypeScript: `wouldReplace`."""
    file_count: int
    """TypeScript: `fileCount`."""
    total_bytes: int
    """TypeScript: `totalBytes`."""

    @property
    def ok(self) -> bool:
        """The import can go ahead (it may still need the person's confirmation to replace)."""
        return self.document is not None and all(not i.is_error for i in self.issues)


def import_analysis(  # noqa: PLR0917
    source: str,
    document: SkillDocument | None,
    issues: Sequence[SkillIssue],
    would_replace: bool,
    file_count: int,
    total_bytes: int,
) -> ImportAnalysis:
    """What an import found. TypeScript: `importAnalysis`."""
    return ImportAnalysis(source, document, tuple(issues), would_replace, file_count, total_bytes)


@dataclass(frozen=True, slots=True)
class SkillZipFile:
    """A zip the person chose to import: its name and bytes."""

    name: str
    bytes: _Bytes


@dataclass(frozen=True, slots=True)
class SkillExtensionParse:
    """A `faden.yaml`, read."""

    fields: SkillExtensionFields | None
    issues: tuple[SkillIssue, ...]


@dataclass(frozen=True, slots=True)
class SkillTestMatch:
    """One skill the test step found for a prompt, and why."""

    name: str
    matched_by: str
    """TypeScript: `matchedBy`."""
    score: float


@dataclass(frozen=True, slots=True)
class SkillTestResult:
    """What the pre-selection does for a prompt (the module's own resolver, over the edited skill and the person's others)."""

    listed: tuple[str, ...]
    matches: tuple[SkillTestMatch, ...]
    preloaded: tuple[str, ...]
    model_instructions: str | None
    """What the model is told for the prompt (the module's instructions); `None` when no skill is listed. TypeScript:
    `modelInstructions`."""
    edited_listed: bool
    """TypeScript: `editedListed`."""


LOAD_SKILL_TOOL: Final = "load_skill"
"""The name of `load_skill`, the one tool the optional model call is offered."""

OrganisationSkills = Callable[[], Awaitable[Sequence[SkillOption]]]
"""The organisation's skills in governed mode (the agent's `list_skills`). TypeScript: `OrganisationSkills`."""


class SkillWorkshop(Protocol):
    """The person's skills for the editor: list, read, check, save, delete, switch on and off, import, export and test. A
    module implements it; nothing here saves on its own: `save` is only called when the person pressed Save. .NET:
    `ISkillWorkshop` (a folder or a zip there; here a zip only, as a browser has no folders)."""

    async def list(self) -> Sequence[SkillEntry]:
        """The bundled, own and (governed mode) organisation skills."""
        ...

    async def read(self, name: str) -> SkillReadResult: ...

    def check(self, document: SkillDocument, folder_name: str | None = None) -> SkillCheck:
        """The checks before saving. `folder_name`: the name the skill is kept under, when it already is."""
        ...

    async def save(
        self,
        document: SkillDocument,
        previous_name: str | None = None,
        replace_existing: bool = False,
    ) -> SkillSaveResult:
        """Checks, then writes the skill as one record. `previous_name`: the skill it was renamed from."""
        ...

    async def delete(self, name: str) -> bool:
        """Deletes an own skill; `False` when there is none or it is not the person's."""
        ...

    async def set_enabled(self, name: str, enabled: bool) -> None:
        """Switches a bundled or own skill on or off in the person's settings; the module does not list an off skill."""
        ...

    async def analyze_zip(self, zip: _Bytes, source: str) -> ImportAnalysis:
        """Reads and checks a zip; writes nothing."""
        ...

    async def commit_import(self, analysis: ImportAnalysis, replace_existing: bool) -> SkillSaveResult:
        """Writes what `analyze_zip` found, checking it again; an existing skill of the name is replaced only when
        `replace_existing`."""
        ...

    async def export_zip(self, name: str) -> _Bytes | None:
        """One skill as a zip (`<name>/SKILL.md`, `faden.yaml` and the resources); `None` when there is none."""
        ...

    def parse_extension(self, text: str) -> SkillExtensionParse:
        """Reads the text of a `faden.yaml` into fields."""
        ...

    async def test(self, prompt: str, edited: SkillDocument | None = None, edited_from: str | None = None) -> SkillTestResult:
        """For a prompt: which skills the pre-selection lists and pre-loads, with `edited` in place of the saved skill it came
        from (`edited_from`, when it was renamed)."""
        ...
