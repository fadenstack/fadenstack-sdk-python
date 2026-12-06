"""The two tools' behaviour: the loader this SDK has where .NET runs Microsoft Agent Framework's `AgentSkillsProvider`.
TypeScript: `@fadenstack/skills` `skillSet.ts`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from fadenstack.agents.approvals import js_trim
from fadenstack.skills.skill_rules import SkillRecord, fields_of

__all__ = ["LoadedSkill", "SkillSet", "loaded_from", "xml_escape"]

_EMPTY: Final[Mapping[str, str]] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class LoadedSkill:
    """A skill that passed the six-field rule, ready to be loaded."""

    name: str
    description: str
    body: str
    resources: Mapping[str, str]
    """The files `read_skill_resource` may read, by the name the skill lists."""
    faden_yaml: str | None
    """TypeScript: `fadenYaml`."""


def loaded_from(definition: SkillRecord) -> LoadedSkill:
    """The skill as the module loads it; `definition` has passed `check_skill`. TypeScript: `loadedFrom`."""
    fields = fields_of(definition) or {}
    resources = fields.get("resources")
    yaml = fields.get("faden_yaml")
    return LoadedSkill(
        name=str(fields["name"]),
        description=str(fields["description"]),
        body=str(fields["body"]),
        resources=MappingProxyType(dict(resources)) if isinstance(resources, Mapping) else _EMPTY,  # pyright: ignore[reportUnknownArgumentType, reportUnknownVariableType]
        faden_yaml=yaml if isinstance(yaml, str) else None,
    )


def xml_escape(text: str) -> str:
    """XML text as Microsoft Agent Framework writes it into a skill's content (and `SecurityElement.Escape` writes the list).
    TypeScript: `xmlEscape`."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&apos;")


class SkillSet:
    """The two tools' behaviour, the loader this SDK has where .NET runs Microsoft Agent Framework's `AgentSkillsProvider`: the
    answers are MAF's (a skill's content with its name, description, instructions and the resources it lists; `Error: ...` text
    for an empty or unknown name), and a resource is only what the skill lists, by the name it lists, so a path that leaves the
    skill (`../../secret.md`, an absolute path, a backslash) is a name nothing has. There is no script: nothing is read from a
    disk."""

    def __init__(self, skills: Sequence[LoadedSkill]) -> None:
        self._skills: dict[str, LoadedSkill] = {}
        for skill in skills:
            self._skills[skill.name] = skill

    @property
    def skills(self) -> list[LoadedSkill]:
        return list(self._skills.values())

    def load(self, name: object) -> str:
        """`load_skill`: the skill's content, or `Error: ...`."""
        if not isinstance(name, str) or len(js_trim(name)) == 0:
            return "Error: Skill name cannot be empty."
        skill = self._skills.get(name)
        return _content_of(skill) if skill is not None else f"Error: Skill '{name}' not found."

    def read_resource(self, skill_name: object, resource_name: object) -> str:
        """`read_skill_resource`: the resource's text, or `Error: ...`. TypeScript: `readResource`."""
        if not isinstance(skill_name, str) or len(js_trim(skill_name)) == 0:
            return "Error: Skill name cannot be empty."
        if not isinstance(resource_name, str) or len(js_trim(resource_name)) == 0:
            return "Error: Resource name cannot be empty."
        skill = self._skills.get(skill_name)
        if skill is None:
            return f"Error: Skill '{skill_name}' not found."
        text = skill.resources.get(resource_name)
        return text if text is not None else f"Error: Resource '{resource_name}' not found in skill '{skill_name}'."


def _content_of(skill: LoadedSkill) -> str:
    """What `load_skill` answers for a skill (the shape of MAF's content of a skill made in code)."""
    content = (
        f"<name>{xml_escape(skill.name)}</name>\n<description>{xml_escape(skill.description)}</description>\n\n"
        f"<instructions>\n{skill.body}\n</instructions>"
    )
    if len(skill.resources) == 0:
        return f"{content}\n<available_resources />"
    content += "\n<available_resources>\n"
    for name in skill.resources:
        content += f'  <resource name="{xml_escape(name)}"/>\n'
    return f"{content}</available_resources>"
