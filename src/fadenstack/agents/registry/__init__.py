"""The device agent registry: the Fadenstack agents active on this device for this user, each in one small owner-only file, so
that any process (the desktop agent, an add-in, a service) can list them. No TypeScript package (a browser has no registry). .NET:
`Fadenstack.Agents.Registry`. The files, their names and their JSON are .NET's, so a Python agent and a .NET agent see each other.
"""

from fadenstack.agents.registry.agent_presence import (
    AgentCardSkill,
    AgentCardSummary,
    AgentDelegationEndpoint,
    AgentPresence,
    AgentStatus,
    presence_from_json,
    presence_to_json,
)
from fadenstack.agents.registry.device_agent_registry import AgentRegistration, DeviceAgentRegistry
from fadenstack.agents.registry.processes import (
    START_TICKS_TOLERANCE,
    ProcessSnapshot,
    ProcessSource,
    SystemProcessSource,
    is_alive,
)

__all__ = [
    "START_TICKS_TOLERANCE",
    "AgentCardSkill",
    "AgentCardSummary",
    "AgentDelegationEndpoint",
    "AgentPresence",
    "AgentRegistration",
    "AgentStatus",
    "DeviceAgentRegistry",
    "ProcessSnapshot",
    "ProcessSource",
    "SystemProcessSource",
    "is_alive",
    "presence_from_json",
    "presence_to_json",
]
