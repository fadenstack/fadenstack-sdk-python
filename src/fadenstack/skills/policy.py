"""Whether local skills are on for an agent. TypeScript: `@fadenstack/skills` `policy.ts`. .NET:
`Fadenstack.Skills/LocalSkillsPolicy.cs` (`ILocalSkillsPolicy`, `CoreLocalSkillsPolicy`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Protocol

if TYPE_CHECKING:
    from fadenstack.client import AgentProfile

__all__ = ["CORE_LOCAL_SKILLS_POLICY", "LocalSkillsDecision", "LocalSkillsPolicy"]


@dataclass(frozen=True, slots=True)
class LocalSkillsDecision:
    """Whether local skills are on for an agent, and why (shown to the user when they are not)."""

    allowed: bool
    reason: str


class LocalSkillsPolicy(Protocol):
    """Decides whether an agent may use skills kept on the device. An extension with further modes replaces the core policy
    with its own; local configuration can only tighten this, never widen it. .NET: `ILocalSkillsPolicy`."""

    def decide(self, profile: AgentProfile) -> LocalSkillsDecision: ...


class _CoreLocalSkillsPolicy:
    """The core rule, the shape of the local MCP rule: the profile's `local_skills.mode` is `allow`, or the user's
    `developer_mode` is on. Absent or unknown means off. A standalone agent's profile says `allow` unless the person switched
    local skills off, and the machine policy has already turned the profile off where it forbids skills
    (`AgentBuilder.use_machine_policy`). .NET: `CoreLocalSkillsPolicy`."""

    __slots__ = ()

    def decide(self, profile: AgentProfile) -> LocalSkillsDecision:
        settings = profile.local_skills
        mode = settings.mode if settings is not None else None
        if mode == "allow":
            return LocalSkillsDecision(True, "The agent allows local skills.")
        if settings is not None and settings.developer_mode is True:
            return LocalSkillsDecision(True, "Developer mode.")
        if mode is None or mode in ("", "disable"):
            return LocalSkillsDecision(False, "The agent does not allow local skills.")
        return LocalSkillsDecision(False, f"The agent's local skills mode '{mode}' needs a policy this app does not have.")


CORE_LOCAL_SKILLS_POLICY: Final[LocalSkillsPolicy] = _CoreLocalSkillsPolicy()
"""The core rule (see `_CoreLocalSkillsPolicy`). TypeScript: `coreLocalSkillsPolicy`."""
