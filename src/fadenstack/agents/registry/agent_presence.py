"""A Fadenstack agent active on this device, as it registered itself in the device agent registry (`device_agent_registry`). No
TypeScript file (a browser has no registry). .NET: `Fadenstack.Agents/Registry/AgentPresence.cs` (`AgentStatus`, `AgentPresence`,
`AgentDelegationEndpoint`, `AgentCardSummary`, `AgentCardSkill`).

The agent's loop may run in the instance itself (an add-in) or in a service next to it (a thin host), so the instance and the host
process are separate.

The entry is one JSON file, as .NET writes it (`System.Text.Json` with `JsonSerializerDefaults.Web`): the members in the order
below under their camelCase names (`agent`, `instance`, `window`, `workspaces`, `status`, `bridge`, `delegation`, `hostProcessId`,
`hostStartTicks`, `heartbeatUtc`), `null` written as `null`, the status as a number (0 idle, 1 busy), the time as ISO 8601 with up
to seven fractional digits and a `Z`, every character outside ASCII (and `"`, `<`, `>`, `&`, `'`, `+`, a backtick) as a `\\uXXXX`
escape. `presence_to_json` writes that; `presence_from_json` reads what .NET reads: the names without regard to letter case,
numbers as numbers or as text, members it does not know ignored, a member of the wrong kind refused (`ValueError`).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import IntEnum
from typing import cast

from fadenstack.agents.store_support import dotnet_json, parse_instant

__all__ = [
    "AgentCardSkill",
    "AgentCardSummary",
    "AgentDelegationEndpoint",
    "AgentPresence",
    "AgentStatus",
    "presence_from_json",
    "presence_to_json",
]


class AgentStatus(IntEnum):
    """Whether an agent is working on a turn. .NET: `AgentStatus` (written as its number)."""

    IDLE = 0
    BUSY = 1


@dataclass(frozen=True, slots=True)
class AgentCardSkill:
    """One thing an agent can do: a short name and a line about it. .NET: `AgentCardSkill`."""

    name: str
    description: str


@dataclass(frozen=True, slots=True)
class AgentCardSummary:
    """A short Agent Card: who the agent is and what it can do, in lines a model can choose by. .NET: `AgentCardSummary`."""

    slug: str = ""
    """The server agent's slug."""
    name: str = ""
    """The name people know it by: `Word`."""
    description: str = ""
    """One line on what it is for."""
    skills: tuple[AgentCardSkill, ...] = ()


@dataclass(frozen=True, slots=True)
class AgentDelegationEndpoint:
    """Where and how an agent takes delegated tasks: a local pipe, the secret of this launch, and its card. .NET:
    `AgentDelegationEndpoint`."""

    pipe: str = ""
    """The local pipe the agent listens on (a name, not a path)."""
    secret: str = ""
    """Random per launch; the first message on the pipe must carry it."""
    card: AgentCardSummary = field(default_factory=AgentCardSummary)
    """What the agent says about itself, for a caller that picks among agents."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentPresence:
    """A Fadenstack agent active on this device, as it registered itself (`DeviceAgentRegistry`). .NET: `AgentPresence`."""

    agent: str = ""
    """The server agent's slug: `word-assistant`."""
    instance: str = ""
    """The instance it works in (`InstanceKey` text); empty for the desktop agent."""
    window: str | None = None
    """The host's window key, for hosts with an agent per window (Office panes)."""
    workspaces: tuple[str, ...] = ()
    """Locations of the workspaces it is attached to."""
    status: AgentStatus = AgentStatus.IDLE
    bridge: str | None = None
    """A pipe name, when the agent accepts delegation or lends tools; None otherwise."""
    delegation: AgentDelegationEndpoint | None = None
    """How to hand this agent a task, when it accepts delegation (`Fadenstack.Agents.Delegation.DelegationHost` in .NET); None
    otherwise. Holds the launch's secret: the registry folder is the OS user's own (owner-only)."""
    host_process_id: int = 0
    """The process the agent's loop runs in, and its start time (to tell a restarted process). .NET: `HostProcessId`."""
    host_start_ticks: int = 0
    """.NET: `HostStartTicks`."""
    heartbeat_utc: datetime = datetime(1, 1, 1, tzinfo=UTC)
    """When the agent last renewed its entry. .NET: `HeartbeatUtc`."""


# ---- writing -------------------------------------------------------------------------------------------------------------


def _instant(moment: datetime) -> str:
    """A UTC time as System.Text.Json writes a `DateTime`: seconds, then the fraction in as many digits as it needs (up to seven),
    then `Z`."""
    utc = moment.astimezone(UTC) if moment.tzinfo is not None else moment
    text = f"{utc.year:04d}-{utc:%m-%dT%H:%M:%S}"  # glibc's %Y leaves year 1 (DateTime.MinValue) unpadded
    fraction = f"{utc.microsecond * 10:07d}".rstrip("0")
    return f"{text}.{fraction}Z" if fraction else f"{text}Z"


def _skill_data(skill: AgentCardSkill) -> dict[str, object]:
    return {"name": skill.name, "description": skill.description}


def _delegation_data(endpoint: AgentDelegationEndpoint) -> dict[str, object]:
    return {
        "pipe": endpoint.pipe,
        "secret": endpoint.secret,
        "card": {
            "slug": endpoint.card.slug,
            "name": endpoint.card.name,
            "description": endpoint.card.description,
            "skills": [_skill_data(s) for s in endpoint.card.skills],
        },
    }


def presence_to_json(entry: AgentPresence) -> str:
    """The entry as the JSON text .NET writes for it (see the module docstring)."""
    return dotnet_json(
        {
            "agent": entry.agent,
            "instance": entry.instance,
            "window": entry.window,
            "workspaces": list(entry.workspaces),
            "status": int(entry.status),
            "bridge": entry.bridge,
            "delegation": None if entry.delegation is None else _delegation_data(entry.delegation),
            "hostProcessId": entry.host_process_id,
            "hostStartTicks": entry.host_start_ticks,
            "heartbeatUtc": _instant(entry.heartbeat_utc),
        }
    )


# ---- reading -------------------------------------------------------------------------------------------------------------


def _members(value: object, what: str) -> dict[str, object]:
    """The members of a JSON object by lower-case name (`PropertyNameCaseInsensitive`); the last of a repeated name counts."""
    if not isinstance(value, Mapping):
        raise ValueError(f"{what} is not an object.")
    return {name.lower(): member for name, member in cast("Mapping[str, object]", value).items()}


def _text(members: Mapping[str, object], name: str) -> str | None:
    value = members.get(name)
    if value is None or isinstance(value, str):
        return value
    raise ValueError(f"'{name}' is not text.")


def _number(members: Mapping[str, object], name: str, low: int, high: int, *, from_text: bool = True) -> int:
    """A whole number in `low` to `high`: a JSON number, or text holding one (`NumberHandling.AllowReadingFromString`, not for an
    enum). Missing is 0; `null` is refused, as .NET refuses it for a number."""
    if name not in members:
        return 0
    value = members[name]
    if from_text and isinstance(value, str) and value.lstrip("-").isascii() and value.lstrip("-").isdigit():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"'{name}' is not a whole number in range.")
    return value


def _list(members: Mapping[str, object], name: str) -> list[object]:
    value = members.get(name)
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"'{name}' is not a list.")
    return cast("list[object]", value)


def _card_skill(value: object) -> AgentCardSkill:
    members = _members(value, "A skill")
    return AgentCardSkill(_text(members, "name") or "", _text(members, "description") or "")


def _card(value: object) -> AgentCardSummary:
    if value is None:
        return AgentCardSummary()
    members = _members(value, "'card'")
    return AgentCardSummary(
        slug=_text(members, "slug") or "",
        name=_text(members, "name") or "",
        description=_text(members, "description") or "",
        skills=tuple(_card_skill(s) for s in _list(members, "skills")),
    )


def _delegation(value: object) -> AgentDelegationEndpoint | None:
    if value is None:
        return None
    members = _members(value, "'delegation'")
    return AgentDelegationEndpoint(_text(members, "pipe") or "", _text(members, "secret") or "", _card(members.get("card")))


def presence_from_json(text: str) -> AgentPresence | None:
    """The entry from the JSON text of an entry file, as .NET reads it (see the module docstring). None for `null`. Raises
    `ValueError` for text that is not JSON or holds a member of the wrong kind (.NET: `JsonException`)."""
    root: object = json.loads(text)
    if root is None:
        return None
    members = _members(root, "The entry")
    status = _number(members, "status", 0, 2**31 - 1, from_text=False)
    if status not in (AgentStatus.IDLE, AgentStatus.BUSY):
        raise ValueError("'status' is not a status.")
    heartbeat = members.get("heartbeatutc")
    moment = datetime(1, 1, 1, tzinfo=UTC)
    if heartbeat is not None:
        parsed = parse_instant(heartbeat) if isinstance(heartbeat, str) else None
        if parsed is None:
            raise ValueError("'heartbeatUtc' is not a time.")
        moment = parsed
    workspaces: list[str] = []
    for item in _list(members, "workspaces"):
        if not isinstance(item, str):
            raise ValueError("'workspaces' holds an entry that is not text.")
        workspaces.append(item)
    return AgentPresence(
        agent=_text(members, "agent") or "",
        instance=_text(members, "instance") or "",
        window=_text(members, "window"),
        workspaces=tuple(workspaces),
        status=AgentStatus(status),
        bridge=_text(members, "bridge"),
        delegation=_delegation(members.get("delegation")),
        host_process_id=_number(members, "hostprocessid", -(2**31), 2**31 - 1),
        host_start_ticks=_number(members, "hoststartticks", -(2**63), 2**63 - 1),
        heartbeat_utc=moment,
    )
