"""What the skills module logs: skill names and counts, never a skill's text. TypeScript: `@fadenstack/skills` `log.ts`. .NET:
`Fadenstack.Skills/Log.cs` (`Fadenstack.Skills.Log`).

Event ids 3100-3199, the .NET SDK's; the ones that belong to MAF's provider (a tool it brought that the module leaves out, a body
that could not be loaded) have no use here.

PARITY: the text of `FOLDER_NOT_LISTED` says "here a list means the bundled skills only" where TypeScript says "in a browser"
(a browser word, PORTING.md section 6). It holds here too: a machine policy that lists sources keeps only the bundled skills,
because `folders` of .NET's `SkillsOptions` is not ported. .NET's text for event 3103 is another ("A skills folder the machine
policy does not list was left out").
"""

from __future__ import annotations

from typing import Final

from fadenstack.client.logging import LogLevel, define_log

__all__ = ["SKILLS_LOG_CATEGORY", "SkillsLog"]

SKILLS_LOG_CATEGORY: Final = "Fadenstack.Skills"
"""The category of everything the skills module logs."""


class SkillsLog:
    """What the skills module logs. TypeScript: `SkillsLog` (`on` is `ON`, `folderNotListed` is `FOLDER_NOT_LISTED`)."""

    ON: Final = define_log(
        SKILLS_LOG_CATEGORY,
        3100,
        "On",
        LogLevel.INFORMATION,
        "Skills are on: {Count} of the person's own skills, {Bundled} bundled skills",
    )
    OFF: Final = define_log(SKILLS_LOG_CATEGORY, 3101, "Off", LogLevel.INFORMATION, "Skills are off: {Reason}")
    SKIPPED: Final = define_log(SKILLS_LOG_CATEGORY, 3102, "Skipped", LogLevel.WARNING, "Skill {Skill} was skipped: {Reason}")
    FOLDER_NOT_LISTED: Final = define_log(
        SKILLS_LOG_CATEGORY,
        3103,
        "FolderNotListed",
        LogLevel.INFORMATION,
        "The person's own skills were left out: the machine policy lists sources, and here a list means the bundled skills only",
    )
    EXTENSION_IGNORED: Final = define_log(
        SKILLS_LOG_CATEGORY,
        3105,
        "ExtensionIgnored",
        LogLevel.WARNING,
        "The faden.yaml of skill {Skill} was ignored (the skill still works): {Reason}",
    )
    PRELOADED: Final = define_log(
        SKILLS_LOG_CATEGORY, 3107, "Preloaded", LogLevel.DEBUG, "Skill {Skill} was pre-loaded for the turn ({MatchedBy})"
    )
