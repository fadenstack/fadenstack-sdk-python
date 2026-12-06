"""A tool of one of the organisation's MCP servers, as the agent's server lists it for the signed-in user
(`AgentResource.list_tools`): names and descriptions only, never how the server is reached. TypeScript: `@fadenstack/client`
`serverTools.ts`. .NET: `AgentToolInfo`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

__all__ = ["AgentToolInfo", "to_agent_tool_list"]


@dataclass(frozen=True, slots=True)
class AgentToolInfo:
    """A tool of one of the organisation's MCP servers, as the agent's server lists it for the signed-in user
    (`AgentResource.list_tools`): names and descriptions only, never how the server is reached. TypeScript:
    `AgentToolInfo`. .NET: `AgentToolInfo`."""

    name: str
    """The name the model calls it by, such as `mcp.github.search`."""
    server: str
    """The MCP server that brings it."""
    description: str
    allowed: bool
    """Whether this agent's tool rules let its requests be offered and run the tool. Anything but `True` reads as no."""
    enabled: bool
    """Whether the tool is switched on (an administrator may have switched it off). Anything but `True` reads as no."""


def to_agent_tool_list(wire: object) -> list[AgentToolInfo]:
    """The list `GET /v1/agents/{agent}/tools` sends (`{"tools":[...]}`); never throws on what a server wrote, an entry
    without a name is left out. TypeScript: `toAgentToolList`."""
    listed = cast("dict[str, Any]", wire).get("tools") if isinstance(wire, dict) else None
    if not isinstance(listed, list):
        return []
    tools: list[AgentToolInfo] = []
    for entry in cast("list[Any]", listed):
        if not isinstance(entry, dict):
            continue
        e = cast("dict[str, Any]", entry)
        name = e.get("name")
        if not isinstance(name, str) or not name:
            continue
        server = e.get("server")
        description = e.get("description")
        tools.append(
            AgentToolInfo(
                name=name,
                server=server if isinstance(server, str) else "",
                description=description if isinstance(description, str) else "",
                allowed=e.get("allowed") is True,
                enabled=e.get("enabled") is True,
            )
        )
    return tools
