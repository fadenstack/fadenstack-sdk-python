"""Agent Skills on the device: the skills module, the person's own skills in their folder, the skill editor's workshop, the
checks, `faden.yaml` and zip import and export. TypeScript: `@fadenstack/skills` `index.ts`. .NET: `Fadenstack.Skills`.

PARITY: the person's skills and switches are the .NET folder and file (`FolderSkillStore`, `FileSkillSwitches`) where TypeScript
uses IndexedDB; see `store` and `skill_switches`.
"""

from __future__ import annotations

from fadenstack.skills.faden_yaml import MAX_YAML_BYTES, MAX_YAML_DEPTH, FadenYamlError, YamlValue, parse_faden_yaml
from fadenstack.skills.log import SKILLS_LOG_CATEGORY, SkillsLog
from fadenstack.skills.module import (
    SKILL_TOOL_NAMES,
    SKILLS_MODULE,
    SKILLS_PROMPT,
    BundledSkill,
    SkillsModule,
    skills_module,
)
from fadenstack.skills.person_guard import SkillsPersonUnknownError
from fadenstack.skills.policy import CORE_LOCAL_SKILLS_POLICY, LocalSkillsDecision, LocalSkillsPolicy
from fadenstack.skills.skill_extension import Activation, SkillExtension
from fadenstack.skills.skill_import import ImportServices, analyze_zip, skill_to_zip
from fadenstack.skills.skill_resolver import (
    MatchedBy,
    SkillCandidate,
    SkillMatch,
    SkillRequest,
    SkillSelection,
)
from fadenstack.skills.skill_resolver import choose as choose_skills
from fadenstack.skills.skill_resolver import mentions as skill_mentions
from fadenstack.skills.skill_resolver import select as select_skills
from fadenstack.skills.skill_rules import (
    COMPATIBILITY_MAX,
    DESCRIPTION_MAX,
    NAME_MAX,
    STANDARD_FIELDS,
    SkillDefinition,
    SkillRuleError,
    check_skill,
    extra_frontmatter_key,
)
from fadenstack.skills.skill_switches import FileSkillSwitches, MemorySkillSwitches, SkillSwitches, open_skill_switches
from fadenstack.skills.skill_validator import check_skill_document, is_script, path_problem, scan_characters, valid_name
from fadenstack.skills.skill_workshop import StoreSkillWorkshop, to_definition
from fadenstack.skills.store import FolderSkillStore, MemorySkillStore, SkillStore, StorePrincipal, open_skill_store
from fadenstack.skills.zip import (
    InflateFailed,
    InflateOk,
    InflateResult,
    ZipEntry,
    ZipProblem,
    ZipRead,
    ZipReadFailed,
    ZipReadOk,
    crc32,
    inflate_entry,
    read_zip,
    write_zip,
)

__all__ = [
    "COMPATIBILITY_MAX",
    "CORE_LOCAL_SKILLS_POLICY",
    "DESCRIPTION_MAX",
    "MAX_YAML_BYTES",
    "MAX_YAML_DEPTH",
    "NAME_MAX",
    "SKILLS_LOG_CATEGORY",
    "SKILLS_MODULE",
    "SKILLS_PROMPT",
    "SKILL_TOOL_NAMES",
    "STANDARD_FIELDS",
    "Activation",
    "BundledSkill",
    "FadenYamlError",
    "FileSkillSwitches",
    "FolderSkillStore",
    "ImportServices",
    "InflateFailed",
    "InflateOk",
    "InflateResult",
    "LocalSkillsDecision",
    "LocalSkillsPolicy",
    "MatchedBy",
    "MemorySkillStore",
    "MemorySkillSwitches",
    "SkillCandidate",
    "SkillDefinition",
    "SkillExtension",
    "SkillMatch",
    "SkillRequest",
    "SkillRuleError",
    "SkillSelection",
    "SkillStore",
    "SkillSwitches",
    "SkillsLog",
    "SkillsModule",
    "SkillsPersonUnknownError",
    "StorePrincipal",
    "StoreSkillWorkshop",
    "YamlValue",
    "ZipEntry",
    "ZipProblem",
    "ZipRead",
    "ZipReadFailed",
    "ZipReadOk",
    "analyze_zip",
    "check_skill",
    "check_skill_document",
    "choose_skills",
    "crc32",
    "extra_frontmatter_key",
    "inflate_entry",
    "is_script",
    "open_skill_store",
    "open_skill_switches",
    "parse_faden_yaml",
    "path_problem",
    "read_zip",
    "scan_characters",
    "select_skills",
    "skill_mentions",
    "skill_to_zip",
    "skills_module",
    "to_definition",
    "valid_name",
    "write_zip",
]
