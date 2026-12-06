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

    def decide(
        self, label: str, url: str, profile: AgentProfile, machine_policy: MachinePolicy, program: str | None = None
    ) -> LocalMcpDecision:
        """TypeScript: `decide(server, profile, machinePolicy)`, with the server's label and address as a pair. `program`: for a
        server that starts a program, the file it will really start (its command as given when none was found), and `url` is
        empty; a policy is only given `program` for such a server."""
        ...


def mcp_source_names(url: str, program: str | None = None) -> list[str]:
    """The names a machine policy's `mcp` list can name a server by: for a program the file that will really start, its file
    name and the file name without an extension (so an item naming a program matches that file and not only the word the person
    typed); for an address its address, its origin, the address without a final slash. TypeScript: `mcpSourceNames` (the
    address). .NET: `McpSources.Names`."""
    names: list[str] = []
    if program:
        names.append(program)
        name = program.rstrip("/\\").replace("\\", "/").rsplit("/", 1)[-1]
        if name != "":
            names.append(name)
            dot = name.rfind(".")
            if dot > 0:
                names.append(name[:dot])
    try:
        parsed = httpx2.URL(url)
    except httpx2.InvalidURL:
        return names
    if parsed.scheme == "" or parsed.host == "":
        return names
    host = f"[{parsed.host}]" if ":" in parsed.host else parsed.host
    origin = f"{parsed.scheme}://{host}" + (f":{parsed.port}" if parsed.port is not None else "")
    href = origin + (parsed.raw_path.decode("ascii") or "/") + (f"#{parsed.fragment}" if parsed.fragment else "")
    return list(dict.fromkeys([*names, href, origin, href.rstrip("/")]))


class _CoreLocalMcpPolicy:
    """The core rule:

    - governed: the profile's `local_mcp.mode` is `allow`, or the user's developer mode is on; absent or unknown means off;
    - standalone: the profile says `allow` unless the person switched local MCP off (the person's settings), and the machine
      policy (`mcp`) comes first: `forbidden` turns every server off, and a list allows only the servers whose source it names:
      the address, its origin, or the address without a final slash; for a program the file that will start, its file name, or
      its file name without an extension (`mcp_source_names`). A label is the person's own word, so it is never a source (as
      .NET's `McpSources`);
    - a server that was imported arrives off, whatever the policy says (the person switches each on;
      `McpServerRecord.enabled`).

    .NET: `CoreLocalMcpPolicy` with `McpSources.Decide`."""

    def decide(
        self, label: str, url: str, profile: AgentProfile, machine_policy: MachinePolicy, program: str | None = None
    ) -> LocalMcpDecision:
        if not any(machine_policy.mcp.allows(name) for name in mcp_source_names(url, program)):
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
