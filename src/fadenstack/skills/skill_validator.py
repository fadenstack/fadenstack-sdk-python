"""The checks before a skill is saved: one validator, used by the editor, the import and the draft.
TypeScript: `@fadenstack/skills` `skillValidator.ts`. .NET: `Fadenstack.Skills/SkillValidator.cs`.

A skill's text is untrusted input (a zip, a model's draft, a person's paste), so every rule here is about what may come in:
the six standard fields only, the name as the key it is kept under, the lengths, invisible and control characters, the
sizes and the number of files, safe resource paths, no script kept as runnable (scripts never run here), and a
`faden.yaml` that the module's own reader accepts.

Lengths count code points (PORTING.md section 4); a limit keeps its number.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import Final

from fadenstack.agents.approvals import js_trim
from fadenstack.agents.skill_authoring import (
    SkillCheck,
    SkillDocument,
    SkillExtensionFields,
    SkillIssue,
    SkillIssueCode,
    SkillLimits,
    SkillSeverity,
    skill_check,
    skill_file_text,
    skill_issue,
)
from fadenstack.agents.skill_markdown import write_extension_yaml, write_skill_markdown
from fadenstack.skills.skill_extension import SkillExtension

__all__ = ["check_skill_document", "is_script", "path_problem", "scan_characters", "valid_name"]

_NAME_FORM: Final = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

_SCRIPT_EXTENSIONS: Final = frozenset(
    [
        ".ps1",
        ".psm1",
        ".bat",
        ".cmd",
        ".sh",
        ".bash",
        ".zsh",
        ".fish",
        ".vbs",
        ".vbe",
        ".wsf",
        ".wsh",
        ".js",
        ".mjs",
        ".cjs",
        ".jse",
        ".py",
        ".pyw",
        ".rb",
        ".pl",
        ".php",
        ".lua",
        ".exe",
        ".dll",
        ".com",
        ".msi",
        ".scr",
        ".so",
        ".dylib",
        ".jar",
        ".app",
        ".lnk",
        ".reg",
        ".hta",
        ".cpl",
    ]
)
"""Files that are, or look like, programs or scripts: refused, since no script ever runs here and a kept one invites running it
by hand."""
_SCRIPT_FOLDERS: Final = ("scripts",)
_INT_MAX: Final = 2147483647


def _is_invisible(c: int) -> bool:
    """Characters the eye does not see: zero width, direction controls, soft hyphen, invisible operators, line and paragraph
    separators."""
    return (
        c in (0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, 0x200E, 0x200F, 0x061C, 0x00AD, 0x180E, 0x2028, 0x2029, 0x034F)
        or 0x202A <= c <= 0x202E
        or 0x2066 <= c <= 0x2069
        or 0x2061 <= c <= 0x2064
        or 0xFFF9 <= c <= 0xFFFB
        or 0xE0000 <= c <= 0xE007F
    )


def _is_control(c: int) -> bool:
    return (c < 0x20 and c not in (0x09, 0x0A, 0x0D)) or c == 0x7F or 0x80 <= c <= 0x9F


def scan_characters(text: str | None, subject: str, issues: list[SkillIssue], allow_leading_bom: bool = False) -> None:
    """Notes the invisible and control characters of `text` (each distinct one once, at most five). TypeScript:
    `scanCharacters`."""
    if not text:
        return
    seen: set[int] = set()
    first = True
    for character in text:
        if len(seen) >= 5:
            break
        c = ord(character)
        at_start = first
        first = False
        if at_start and c == 0xFEFF and allow_leading_bom:
            continue
        if c not in seen and (_is_invisible(c) or _is_control(c)):
            seen.add(c)
            code = SkillIssueCode.INVISIBLE_CHARACTER if _is_invisible(c) else SkillIssueCode.CONTROL_CHARACTER
            issues.append(skill_issue(code, SkillSeverity.ERROR, subject, detail=f"U+{c:04X}"))


def path_problem(path: str | None) -> str | None:
    """Why a resource path is not safe (None when it is): relative, forward slashes, no `..`, no drive, no empty or
    hidden-by-dots part, not a name SKILL.md or faden.yaml keeps. TypeScript: `pathProblem`."""
    if not path:
        return "empty"
    if len(path) > SkillLimits.PATH_MAX:
        return "too long"
    if "\\" in path or path[0] == "/" or ":" in path or "\0" in path:
        return "absolute or not a forward-slash relative path"
    parts = path.split("/")
    for part in parts:
        if len(part) == 0 or part in (".", "..") or len(part) > SkillLimits.PATH_PART_MAX or part[-1] in (" ", "."):
            return "has an empty, dot or too long part"
        for ch in part:
            c = ord(ch)
            if _is_invisible(c) or _is_control(c) or ch in '*?"<>|':
                return "has a character a file name may not have"
    if len(parts) == 1 and path.lower() in ("skill.md", "faden.yaml"):
        return "reserved"
    return None


def is_script(path: str) -> bool:
    """Whether a path is, or looks like, a program or a script. TypeScript: `isScript`."""
    parts = path.split("/")
    last = parts[-1]
    dot = last.rfind(".")
    extension = last[dot:].lower() if 0 <= dot < len(last) - 1 else ""
    return extension in _SCRIPT_EXTENSIONS or (len(parts) > 1 and parts[0].lower() in _SCRIPT_FOLDERS)


def valid_name(name: str | None) -> bool:
    """Whether `name` is a skill name: lowercase letters, digits and single hyphens, up to 64 characters. TypeScript:
    `validName`."""
    return name is not None and len(name) > 0 and len(name) <= SkillLimits.NAME_MAX and _NAME_FORM.fullmatch(name) is not None


def _utf8_length(text: str) -> int:
    return len(text.encode("utf-8", "surrogatepass"))


def check_skill_document(
    document: SkillDocument, folder_name: str | None = None, reserved: Collection[str] | None = None
) -> SkillCheck:
    """The checks; `folder_name` is the name the skill is kept under (None for a new one), `reserved` the bundled names a skill of
    the person's may not take. TypeScript: `checkSkillDocument`."""
    issues: list[SkillIssue] = []
    name = document.name
    if len(name) == 0:
        issues.append(skill_issue(SkillIssueCode.NAME_MISSING, SkillSeverity.ERROR, "name"))
    else:
        if len(name) > SkillLimits.NAME_MAX:
            issues.append(
                skill_issue(
                    SkillIssueCode.NAME_TOO_LONG, SkillSeverity.ERROR, "name", limit=SkillLimits.NAME_MAX, actual=len(name)
                )
            )
        if _NAME_FORM.fullmatch(name) is None:
            issues.append(skill_issue(SkillIssueCode.NAME_FORM, SkillSeverity.ERROR, "name"))
        elif folder_name is not None and name != folder_name:
            issues.append(skill_issue(SkillIssueCode.NAME_NOT_FOLDER, SkillSeverity.ERROR, "name", detail=folder_name))
        if reserved is not None and name in reserved:
            issues.append(skill_issue(SkillIssueCode.NAME_RESERVED, SkillSeverity.ERROR, "name"))
    description = document.description
    if len(js_trim(description)) == 0:
        issues.append(skill_issue(SkillIssueCode.DESCRIPTION_MISSING, SkillSeverity.ERROR, "description"))
    elif len(description) > SkillLimits.DESCRIPTION_MAX:
        issues.append(
            skill_issue(
                SkillIssueCode.DESCRIPTION_TOO_LONG,
                SkillSeverity.ERROR,
                "description",
                limit=SkillLimits.DESCRIPTION_MAX,
                actual=len(description),
            )
        )
    if len(document.compatibility) > SkillLimits.COMPATIBILITY_MAX:
        issues.append(
            skill_issue(
                SkillIssueCode.COMPATIBILITY_TOO_LONG,
                SkillSeverity.ERROR,
                "compatibility",
                limit=SkillLimits.COMPATIBILITY_MAX,
                actual=len(document.compatibility),
            )
        )
    for key in document.unknown_keys:
        issues.append(skill_issue(SkillIssueCode.UNKNOWN_KEY, SkillSeverity.ERROR, "SKILL.md", detail=key))

    scan_characters(name, "name", issues)
    scan_characters(description, "description", issues)
    scan_characters(document.license, "license", issues)
    scan_characters(document.compatibility, "compatibility", issues)
    scan_characters(document.allowed_tools, "allowed-tools", issues)
    for key, value in document.metadata.items():
        scan_characters(key, "metadata", issues)
        scan_characters(value, "metadata", issues)
    scan_characters(document.instructions, "instructions", issues)

    body = js_trim(document.instructions)
    if len(body) == 0:
        issues.append(skill_issue(SkillIssueCode.BODY_EMPTY, SkillSeverity.WARNING, "instructions"))
    elif len(body) // SkillLimits.CHARACTERS_PER_TOKEN > SkillLimits.BODY_ADVISORY_TOKENS:
        issues.append(
            skill_issue(
                SkillIssueCode.BODY_LARGE,
                SkillSeverity.WARNING,
                "instructions",
                limit=SkillLimits.BODY_ADVISORY_TOKENS,
                actual=len(body) // SkillLimits.CHARACTERS_PER_TOKEN,
            )
        )

    _check_extension(document.extension, issues)
    _check_files(document, issues)
    return skill_check(issues)


def _check_extension(fields: SkillExtensionFields, issues: list[SkillIssue]) -> None:
    for key in fields.unknown_keys:
        issues.append(skill_issue(SkillIssueCode.FADEN_YAML_UNKNOWN_KEY, SkillSeverity.WARNING, "faden.yaml", detail=key))
    yaml = write_extension_yaml(fields)
    if yaml is None:
        return
    scan_characters(yaml, "faden.yaml", issues)
    if any(i.subject == "faden.yaml" and i.is_error for i in issues):
        return
    try:
        SkillExtension.parse(yaml)
    except Exception as error:
        issues.append(skill_issue(SkillIssueCode.FADEN_YAML_UNREADABLE, SkillSeverity.ERROR, "faden.yaml", detail=str(error)))


def _check_files(document: SkillDocument, issues: list[SkillIssue]) -> None:
    yaml = write_extension_yaml(document.extension)
    total = _utf8_length(write_skill_markdown(document)) + (0 if yaml is None else _utf8_length(yaml))
    count = 1 + (0 if yaml is None else 1)
    paths: set[str] = set()
    for file in document.resources:
        count += 1
        total += len(file.bytes)
        problem = path_problem(file.path)
        if problem is not None:
            issues.append(skill_issue(SkillIssueCode.UNSAFE_PATH, SkillSeverity.ERROR, _shorten(file.path), detail=problem))
            continue
        if file.path.lower() in paths:
            issues.append(skill_issue(SkillIssueCode.DUPLICATE_PATH, SkillSeverity.ERROR, file.path))
        paths.add(file.path.lower())
        if len(file.bytes) > SkillLimits.FILE_MAX_BYTES:
            issues.append(
                skill_issue(
                    SkillIssueCode.FILE_TOO_LARGE,
                    SkillSeverity.ERROR,
                    file.path,
                    limit=SkillLimits.FILE_MAX_BYTES,
                    actual=len(file.bytes),
                )
            )
        else:
            text = skill_file_text(file)
            if text is not None:
                scan_characters(text, file.path, issues, True)
            else:
                issues.append(skill_issue(SkillIssueCode.BINARY_FILE, SkillSeverity.ERROR, file.path))
        if is_script(file.path):
            issues.append(skill_issue(SkillIssueCode.SCRIPT_FILE, SkillSeverity.ERROR, file.path))
    if count > SkillLimits.FILES_MAX:
        issues.append(
            skill_issue(SkillIssueCode.TOO_MANY_FILES, SkillSeverity.ERROR, None, limit=SkillLimits.FILES_MAX, actual=count)
        )
    if total > SkillLimits.TOTAL_MAX_BYTES:
        issues.append(
            skill_issue(
                SkillIssueCode.TOTAL_TOO_LARGE,
                SkillSeverity.ERROR,
                None,
                limit=SkillLimits.TOTAL_MAX_BYTES,
                actual=min(total, _INT_MAX),
            )
        )


def _shorten(path: str | None) -> str:
    return "" if path is None else (path[:60] if len(path) > 60 else path)
