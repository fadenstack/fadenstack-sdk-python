"""The six-field rule: what a skill is, and when a record is no skill. TypeScript: `@fadenstack/skills` `skillRules.ts`. .NET:
`Fadenstack.Skills/SkillRules.cs` (`SkillRules`).

Python adaptations: a record a store holds is a `SkillDefinition` or a mapping with its fields in `snake_case` (`allowed_tools`,
`faden_yaml`): a store written by another version, or by hand, may hold what no `SkillDefinition` can (a key beyond the six, a
value of the wrong type), and `check_skill` reads such a mapping as TypeScript reads an object. PARITY: the texts of the
findings name a field by its Python name (`its faden_yaml is not text`, where TypeScript says `fadenYaml`). Lengths count code
points.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, TypeAlias, cast

from fadenstack.agents.approvals import js_trim

__all__ = [
    "COMPATIBILITY_MAX",
    "DESCRIPTION_MAX",
    "NAME_MAX",
    "STANDARD_FIELDS",
    "SkillDefinition",
    "SkillRecord",
    "SkillRuleError",
    "check_skill",
    "extra_frontmatter_key",
    "fields_of",
]

NAME_MAX: Final = 64
DESCRIPTION_MAX: Final = 1024
COMPATIBILITY_MAX: Final = 500

STANDARD_FIELDS: Final[tuple[str, ...]] = ("name", "description", "license", "compatibility", "metadata", "allowed-tools")
"""The six standard frontmatter fields, as a SKILL.md spells them."""

_RECORD_FIELDS: Final = frozenset(
    ["name", "description", "license", "compatibility", "metadata", "allowed_tools", "body", "resources", "faden_yaml"]
)
"""What a skill record holds: the six standard fields (`allowed-tools` as `allowed_tools`), the body, the resources and the
`faden.yaml`."""

_NAME_FORM: Final = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_ABSENT: Final = object()


def _strip_quotes(text: str) -> str:
    """`re.sub("^[\\"']+|[\\"']+$", "", text)` in one pass: as in `re`, `$` also matches before a final line feed, which stays."""
    feed = text.endswith("\n")
    return (text[:-1] if feed else text).strip("\"'") + ("\n" if feed else "")


@dataclass(frozen=True, slots=True, kw_only=True)
class SkillDefinition:
    """A skill as the module reads it: the standard fields of a SKILL.md frontmatter, the body (the text after the frontmatter)
    and the resource files by their listed name. Bundled skills (`skills_module(bundled=...)`) and the person's own
    (`SkillStore`) have this shape; nothing else is a field of a skill (see `check_skill`)."""

    name: str
    """1 to 64 characters: lowercase letters, digits and single hyphens. For a stored skill it is the key it is stored under."""
    description: str
    """Up to 1,024 characters."""
    body: str
    """What `load_skill` returns: the skill's instructions (its SKILL.md without the frontmatter)."""
    resources: Mapping[str, str] | None = None
    """Resource files by relative name (`references/style.md`) and their text: what `read_skill_resource` returns."""
    faden_yaml: str | None = None
    """The text of the skill's `faden.yaml` (keywords, preferred tools, priority, activation), or none: the skill is then listed
    as before and never pre-loaded. Text that cannot be read is ignored (and logged); the skill still works. TypeScript:
    `fadenYaml`."""
    license: str | None = None
    """The standard field `license`."""
    compatibility: str | None = None
    """The standard field `compatibility`, up to 500 characters."""
    metadata: Mapping[str, str] | None = None
    """The standard field `metadata`: a string-to-string map."""
    allowed_tools: str | None = None
    """The standard field `allowed-tools` (experimental in the standard); a skill's text never changes a tool's class, mode or
    grant, so nothing reads it. TypeScript: `allowedTools`."""

    def __post_init__(self) -> None:
        # A copy nobody can change behind the skill's back.
        if self.resources is not None:
            object.__setattr__(self, "resources", MappingProxyType(dict(self.resources)))
        if self.metadata is not None:
            object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))


SkillRecord: TypeAlias = "SkillDefinition | Mapping[str, object]"
"""What a store holds for a skill: a `SkillDefinition`, or a mapping with the fields of one (and, for a record another version or
a person wrote by hand, what no definition has: `check_skill` says what is wrong with it). TypeScript: a `SkillDefinition` that
may hold anything."""


class SkillRuleError(Exception):
    """A skill that breaks the six-field rule is refused where it is saved (`SkillStore.add`); read, it is skipped and logged.
    TypeScript: `SkillRuleError`."""


def fields_of(raw: object) -> dict[str, object] | None:
    """The fields of a record as `check_skill` reads them (the fields that are set of a definition, the keys of a mapping);
    None for what is no record at all. Not in TypeScript's exports: the module and the workshop read a record's fields the way
    TypeScript reads an object's properties."""
    if isinstance(raw, SkillDefinition):
        fields: dict[str, object] = {"name": raw.name, "description": raw.description, "body": raw.body}
        for key in ("resources", "faden_yaml", "license", "compatibility", "metadata", "allowed_tools"):
            value: object = getattr(raw, key)
            if value is not None:
                fields[key] = value
        return fields
    if isinstance(raw, Mapping):
        return {str(k): v for k, v in raw.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    return None


def check_skill(raw: object, expected_name: str | None = None) -> str | None:
    """The six-field rule: SKILL.md keeps the standard fields `name`, `description`, `license`, `compatibility`, `metadata` and
    `allowed-tools`; the name is the skill's own (the folder's, here the key the skill is stored under) and
    `[a-z0-9]+(-[a-z0-9]+)*` up to 64 characters; the description is up to 1,024; the compatibility up to 500. A skill that breaks
    it is skipped (and logged), never repaired.

    Returns why `raw` is no skill, or None when it is one. `expected_name` is the name it is kept under; .NET: Microsoft Agent
    Framework checks the name, the description and the compatibility itself, and `SkillRules.ExtraKey` the keys. TypeScript:
    `checkSkill`."""
    skill = fields_of(raw)
    if skill is None:
        return "it is not a skill record"
    for key in skill:
        if key not in _RECORD_FIELDS:
            return f"it has a field the standard does not have ({_cut(key, 40)})"
    name = skill.get("name")
    if not isinstance(name, str) or _NAME_FORM.fullmatch(name) is None or len(name) > NAME_MAX:
        return "its name is not lowercase letters, digits and single hyphens, up to 64 characters"
    if expected_name is not None and name != expected_name:
        return "its name is not the name it is kept under"
    description = skill.get("description")
    if not isinstance(description, str) or len(js_trim(description)) == 0:
        return "it has no description"
    if len(description) > DESCRIPTION_MAX:
        return "its description is over 1,024 characters"
    if not isinstance(skill.get("body"), str):
        return "it has no instructions"
    compatibility = skill.get("compatibility", _ABSENT)
    if compatibility is not _ABSENT and (not isinstance(compatibility, str) or len(compatibility) > COMPATIBILITY_MAX):
        return "its compatibility is not text of up to 500 characters"
    for key in ("license", "allowed_tools", "faden_yaml"):
        if key in skill and not isinstance(skill[key], str):
            return f"its {'allowed-tools' if key == 'allowed_tools' else key} is not text"
    metadata = skill.get("metadata", _ABSENT)
    if metadata is not _ABSENT and not _is_string_map(metadata):
        return "its metadata is not a map of text to text"
    resources = skill.get("resources", _ABSENT)
    if resources is not _ABSENT:
        if not _is_string_map(resources):
            return "its resources are not a map of file names to text"
        for resource in cast("Mapping[str, str]", resources):
            if not _resource_name_ok(resource):
                return "a resource has a name that leaves the skill"
    return None


def _resource_name_ok(name: str) -> bool:
    """Whether `name` is a relative name inside the skill: no empty part, no `.` or `..`, no backslash, no drive and no leading
    slash."""
    if len(name) == 0 or len(name) > 255 or "\\" in name or ":" in name or "\0" in name:
        return False
    return all(len(part) > 0 and part not in (".", "..") for part in name.split("/"))


def _is_string_map(value: object) -> bool:
    if not isinstance(value, Mapping):
        return False
    return all(isinstance(k, str) and isinstance(v, str) for k, v in value.items())  # pyright: ignore[reportUnknownVariableType]


def _cut(text: str, maximum: int) -> str:
    return text[:maximum] if len(text) > maximum else text


def extra_frontmatter_key(skill_md: str) -> str | None:
    """The first top-level key of a SKILL.md's frontmatter that is not one of the six; None when there is none or the text has
    no frontmatter. For the editor and the import, which hold SKILL.md text: a key beyond the six is refused where it is saved.
    .NET: `SkillRules.ExtraKey`. TypeScript: `extraFrontmatterKey`."""
    lines = re.split(r"\r\n|\r|\n", skill_md)
    start = next((i for i, line in enumerate(lines) if len(js_trim(line)) > 0), -1)
    if start < 0 or js_trim(lines[start]) != "---":
        return None
    for line in lines[start + 1 :]:
        if line.rstrip(_TRIM_END) == "---":
            return None
        # A key at the left edge (a nested one is indented, a list item starts with '-', a comment with '#').
        if len(line) == 0 or re.match(r"\s", line[0]) is not None or line[0] in ("-", "#"):
            continue
        colon = line.find(":")
        if colon <= 0:
            continue
        key = _strip_quotes(js_trim(line[:colon]))
        if key not in STANDARD_FIELDS:
            return _cut(key, 40)
    return None


_TRIM_END: Final = "\u0009\u000a\u000b\u000c\u000d \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"  # noqa: E501
