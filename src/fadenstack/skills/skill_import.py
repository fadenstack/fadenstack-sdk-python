"""Import of a zip, and export of a skill as a zip. TypeScript: `@fadenstack/skills` `skillImport.ts`. .NET:
`Fadenstack.Skills/SkillImport.cs`.

What comes in is untrusted: a zip is checked entry by entry before any byte is expanded (path traversal and zip-slip, absolute
and drive paths, backslashes, links, the number of files, each file's size and the total, the expansion ratio), and read through
a counter that stops at the limit whatever the zip claims. Nothing is written here: the result is a document in memory, checked
by the validator, which the person confirms before the store writes it.

PARITY: TypeScript's comment says there are no folders in a browser, so a zip is the only way in. The same holds here: the
folder import of .NET (`SkillImport.AnalyzeFolder`) is not ported. Lengths count code points.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from typing import Final

from fadenstack.agents.skill_authoring import (
    ImportAnalysis,
    SkillDocument,
    SkillExtensionParse,
    SkillFile,
    SkillIssue,
    SkillIssueCode,
    SkillLimits,
    SkillSeverity,
    create_extension_fields,
    import_analysis,
    skill_issue,
)
from fadenstack.agents.skill_markdown import (
    SkillMarkdownParseError,
    parse_skill_markdown,
    write_extension_yaml,
    write_skill_markdown,
)
from fadenstack.skills.skill_validator import check_skill_document, path_problem, valid_name
from fadenstack.skills.zip import (
    InflateFailed,
    ZipBudget,
    ZipEntry,
    ZipProblem,
    ZipReadFailed,
    inflate_entry,
    read_zip,
    write_zip,
)

__all__ = ["ImportServices", "analyze_zip", "skill_to_zip"]

_BOMB_FLOOR: Final = 64 * 1024
_JUNK: Final = (".git", "__macosx", ".ds_store", "thumbs.db", "desktop.ini")
_INT_MAX: Final = 2147483647


@dataclass(frozen=True, slots=True, kw_only=True)
class ImportServices:
    """What the import needs from the workshop."""

    extension: Callable[[str], SkillExtensionParse]
    """Reads the text of a faden.yaml (the workshop's `parse_extension`)."""
    exists: Callable[[str], Awaitable[bool]]
    """Whether a skill of the person's has this name."""
    reserved: Collection[str]
    """The bundled names an own skill may not take."""


def _refuse(source: str, code: SkillIssueCode, subject: str | None = None, **extra: int | str) -> ImportAnalysis:
    issue = skill_issue(
        code,
        SkillSeverity.ERROR,
        subject,
        limit=extra.get("limit"),  # pyright: ignore[reportArgumentType]
        actual=extra.get("actual"),  # pyright: ignore[reportArgumentType]
        detail=extra.get("detail"),  # pyright: ignore[reportArgumentType]
    )
    return import_analysis(source, None, [issue], False, 0, 0)


def _shorten(text: str) -> str:
    return text[:60] if len(text) > 60 else text


def _is_junk(path: str) -> bool:
    return any(part.lower() in _JUNK for part in path.split("/"))


async def analyze_zip(zip: bytes, source: str, services: ImportServices) -> ImportAnalysis:  # noqa: PLR0915
    """Checks a zip and reads the skill in it. Writes nothing. TypeScript: `analyzeZip`."""
    if not isinstance(zip, (bytes, bytearray, memoryview)):  # pyright: ignore[reportUnnecessaryIsInstance]
        return _refuse(source, SkillIssueCode.NOT_A_ZIP, source)
    zip = bytes(zip)
    if len(zip) > SkillLimits.ZIP_MAX_BYTES:
        return _refuse(
            source, SkillIssueCode.FILE_TOO_LARGE, source, limit=SkillLimits.ZIP_MAX_BYTES, actual=min(len(zip), _INT_MAX)
        )
    read = read_zip(zip, SkillLimits.FILES_MAX * 2)
    if isinstance(read, ZipReadFailed):
        if read.problem == ZipProblem.TOO_MANY_ENTRIES:
            return _refuse(
                source, SkillIssueCode.TOO_MANY_FILES, None, limit=SkillLimits.FILES_MAX, actual=SkillLimits.FILES_MAX * 2 + 1
            )
        return _refuse(source, SkillIssueCode.NOT_A_ZIP, source)
    issues: list[SkillIssue] = []
    # The entries first: names and the sizes the zip says, before a byte is expanded.
    declared = 0
    files: list[tuple[ZipEntry, str]] = []
    names: set[str] = set()
    for entry in read.entries:
        name = entry.name
        if name is None:
            issues.append(skill_issue(SkillIssueCode.UNSAFE_PATH, SkillSeverity.ERROR, "", detail="a name that is not text"))
            continue
        trimmed = name.rstrip("/") if entry.is_directory else name
        if len(trimmed) == 0:
            continue
        if _is_junk(trimmed):
            continue
        problem = path_problem(trimmed)
        if problem is not None and problem != "reserved":
            issues.append(skill_issue(SkillIssueCode.UNSAFE_PATH, SkillSeverity.ERROR, _shorten(name), detail=problem))
            continue
        if entry.is_link:
            issues.append(skill_issue(SkillIssueCode.LINK_ENTRY, SkillSeverity.ERROR, _shorten(name)))
            continue
        if entry.is_directory:
            continue
        if trimmed.lower() in names:
            issues.append(skill_issue(SkillIssueCode.DUPLICATE_PATH, SkillSeverity.ERROR, _shorten(name)))
            continue
        names.add(trimmed.lower())
        files.append((entry, name))
        declared += entry.size
        if entry.size > SkillLimits.FILE_MAX_BYTES:
            issues.append(
                skill_issue(
                    SkillIssueCode.FILE_TOO_LARGE,
                    SkillSeverity.ERROR,
                    _shorten(name),
                    limit=SkillLimits.FILE_MAX_BYTES,
                    actual=min(entry.size, _INT_MAX),
                )
            )
        elif entry.size > _BOMB_FLOOR and entry.compressed_size * SkillLimits.EXPANSION_RATIO_MAX < entry.size:
            issues.append(
                skill_issue(SkillIssueCode.ZIP_BOMB, SkillSeverity.ERROR, _shorten(name), limit=SkillLimits.EXPANSION_RATIO_MAX)
            )
    if len(files) > SkillLimits.FILES_MAX:
        issues.append(
            skill_issue(SkillIssueCode.TOO_MANY_FILES, SkillSeverity.ERROR, None, limit=SkillLimits.FILES_MAX, actual=len(files))
        )
    if declared > SkillLimits.TOTAL_MAX_BYTES:
        code = (
            SkillIssueCode.ZIP_BOMB if declared > len(zip) * SkillLimits.EXPANSION_RATIO_MAX else SkillIssueCode.TOTAL_TOO_LARGE
        )
        issues.append(
            skill_issue(code, SkillSeverity.ERROR, None, limit=SkillLimits.TOTAL_MAX_BYTES, actual=min(declared, _INT_MAX))
        )
    elif declared > _BOMB_FLOOR and declared > len(zip) * SkillLimits.EXPANSION_RATIO_MAX:
        issues.append(skill_issue(SkillIssueCode.ZIP_BOMB, SkillSeverity.ERROR, None, limit=SkillLimits.EXPANSION_RATIO_MAX))
    if issues:
        return import_analysis(source, None, issues, False, len(files), declared)  # nothing was expanded

    # Then the content, through a counter that stops at the limit whatever the zip claims.
    bag: list[SkillFile] = []
    budget = ZipBudget(0, SkillLimits.TOTAL_MAX_BYTES)
    for entry, path in files:
        inflated = await inflate_entry(zip, entry, min(entry.size, SkillLimits.FILE_MAX_BYTES), budget)
        if isinstance(inflated, InflateFailed):
            if inflated.problem == "tooLarge":
                return _refuse(source, SkillIssueCode.ZIP_BOMB, _shorten(path), limit=SkillLimits.EXPANSION_RATIO_MAX)
            return _refuse(source, SkillIssueCode.NOT_A_ZIP, _shorten(path))
        bag.append(SkillFile(path, inflated.bytes))
    return await _assemble(bag, source, services)


async def _assemble(input: list[SkillFile], source: str, services: ImportServices) -> ImportAnalysis:
    """The files as a skill: SKILL.md at the root (or under the one folder every entry shares), its faden.yaml, the rest as
    resources. The whole is checked as a save would check it; a zip's top folder that is not the skill's name is said, not refused
    (the skill is kept under its name)."""
    bag = input
    top: str | None = None
    if not any(f.path == "SKILL.md" for f in bag):
        firsts = list(dict.fromkeys(f.path.split("/")[0] for f in bag))
        if len(firsts) == 1 and all("/" in f.path for f in bag):
            top = firsts[0]
            prefix = len(top) + 1
            bag = [SkillFile(f.path[prefix:], f.bytes) for f in bag]
    total = sum(len(f.bytes) for f in bag)
    head = next((f for f in bag if f.path == "SKILL.md"), None)
    if head is None:
        return import_analysis(
            source, None, [skill_issue(SkillIssueCode.SKILL_MD_MISSING, SkillSeverity.ERROR, source)], False, len(bag), total
        )
    issues: list[SkillIssue] = []
    parsed = parse_skill_markdown(head.bytes.decode("utf-8-sig", errors="replace"))
    if isinstance(parsed, SkillMarkdownParseError):
        issues.append(skill_issue(SkillIssueCode.SKILL_MD_UNREADABLE, SkillSeverity.ERROR, "SKILL.md", detail=parsed.error))
        return import_analysis(source, None, issues, False, len(bag), total)
    fields = create_extension_fields()
    yaml_file = next((f for f in bag if f.path == "faden.yaml"), None)
    if yaml_file is not None:
        extension = services.extension(yaml_file.bytes.decode("utf-8-sig", errors="replace"))
        issues.extend(extension.issues)
        if extension.fields is not None:
            fields = extension.fields
    resources = tuple(SkillFile(f.path, f.bytes) for f in bag if f.path not in ("SKILL.md", "faden.yaml"))
    document = dataclasses.replace(parsed.document, extension=fields, resources=resources)
    issues.extend(check_skill_document(document, None, services.reserved).issues)
    if top is not None and len(document.name) > 0 and top != document.name:
        issues.append(skill_issue(SkillIssueCode.NAME_NOT_FOLDER, SkillSeverity.WARNING, "name", detail=top))
    replace = len(document.name) > 0 and valid_name(document.name) and await services.exists(document.name)
    return import_analysis(source, document, _dedupe(issues), replace, len(bag), total)


def _dedupe(issues: list[SkillIssue]) -> list[SkillIssue]:
    seen: set[str] = set()
    kept: list[SkillIssue] = []
    for issue in issues:
        key = json.dumps([str(issue.code), str(issue.severity), issue.subject, issue.limit, issue.actual, issue.detail])
        if key in seen:
            continue
        seen.add(key)
        kept.append(issue)
    return kept


async def skill_to_zip(document: SkillDocument) -> bytes:
    """The skill as a zip: `<name>/SKILL.md`, `faden.yaml` and the resources. TypeScript: `skillToZip`."""
    files = [SkillFile(f"{document.name}/SKILL.md", write_skill_markdown(document).encode("utf-8"))]
    yaml = write_extension_yaml(document.extension)
    if yaml is not None:
        files.append(SkillFile(f"{document.name}/faden.yaml", yaml.encode("utf-8")))
    files.extend(SkillFile(f"{document.name}/{file.path}", file.bytes) for file in document.resources)
    return await write_zip(files)
