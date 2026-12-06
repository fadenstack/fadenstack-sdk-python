"""Whether a local MCP server may be attached, and why not. TypeScript: `@fadenstack/mcp` `policy.ts`. .NET: `ILocalMcpPolicy`,
`CoreLocalMcpPolicy` with `McpSources.Decide`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Protocol

import httpx2

if TYPE_CHECKING:
    from fadenstack.agents.machine_policy import MachinePolicy
    from fadenstack.client import AgentProfile

__all__ = ["CORE_LOCAL_MCP_POLICY", "LocalMcpDecision", "LocalMcpPolicy", "mcp_source_names"]


@dataclass(frozen=True, slots=True)
class LocalMcpDecision:
    """Whether a local server may be attached, and why not (shown to the person). .NET: `LocalMcpDecision`."""

    allowed: bool
    reason: str


class LocalMcpPolicy(Protocol):
    """Decides which local MCP servers an agent may attach. The core policy knows the profile's modes `disable` (the default) and
    `allow`, the user's developer mode, and the machine policy's `mcp`. An extension with further modes replaces it with its
    own; local configuration can only tighten this, never widen it. .NET: `ILocalMcpPolicy`."""

    def decide(self, label: str, url: str, profile: AgentProfile, machine_policy: MachinePolicy) -> LocalMcpDecision:
        """TypeScript: `decide(server, profile, machinePolicy)`, with the server's label and address as a pair."""
        ...


def mcp_source_names(url: str) -> list[str]:
    """The names a machine policy's `mcp` list can name a server by: its address, its origin, the address without a final
    slash. TypeScript: `mcpSourceNames`."""
    try:
        parsed = httpx2.URL(url)
    except httpx2.InvalidURL:
        return []
    if parsed.scheme == "" or parsed.host == "":
        return []
    host = f"[{parsed.host}]" if ":" in parsed.host else parsed.host
    origin = f"{parsed.scheme}://{host}" + (f":{parsed.port}" if parsed.port is not None else "")
    href = origin + (parsed.raw_path.decode("ascii") or "/") + (f"#{parsed.fragment}" if parsed.fragment else "")
    return list(dict.fromkeys([href, origin, href.rstrip("/")]))


class _CoreLocalMcpPolicy:
    """The core rule:

    - governed: the profile's `local_mcp.mode` is `allow`, or the user's developer mode is on; absent or unknown means off;
    - standalone: the profile says `allow` unless the person switched local MCP off (the person's settings), and the machine
      policy (`mcp`) comes first: `forbidden` turns every server off, and a list allows only the servers whose source it names:
      the address, its origin, or the address without a final slash (`mcp_source_names`). A label is the person's own word, so
      it is never a source (as .NET's `McpSources`, which also takes a program's path);
    - a server that was imported arrives off, whatever the policy says (the person switches each on;
      `McpServerRecord.enabled`).

    .NET: `CoreLocalMcpPolicy` with `McpSources.Decide`."""

    def decide(self, label: str, url: str, profile: AgentProfile, machine_policy: MachinePolicy) -> LocalMcpDecision:
        if not any(machine_policy.mcp.allows(name) for name in mcp_source_names(url)):
            return LocalMcpDecision(
                allowed=False,
                reason="The machine policy does not list this MCP source."
                if machine_policy.mcp.allows_any
                else "The machine policy does not allow local MCP servers.",
            )
        settings = profile.local_mcp
        mode = settings.mode
        if mode == "allow":
            return LocalMcpDecision(allowed=True, reason="The agent allows local MCP servers.")
        if settings.developer_mode:
            return LocalMcpDecision(allowed=True, reason="Developer mode.")
        if mode in ("", "disable"):
            return LocalMcpDecision(allowed=False, reason="The agent does not allow local MCP servers.")
        return LocalMcpDecision(
            allowed=False, reason=f"The agent's local MCP mode '{mode}' needs a policy this app does not have."
        )


CORE_LOCAL_MCP_POLICY: Final[LocalMcpPolicy] = _CoreLocalMcpPolicy()
"""The core rule (see `_CoreLocalMcpPolicy`). TypeScript: `coreLocalMcpPolicy`."""
