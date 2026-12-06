"""Where an MCP server over plain http may be reached, decided before anything is sent. TypeScript: `@fadenstack/mcp`
`plainHttp.ts`. .NET: `McpPlainHttpRefusedException`, `LocalMcpModule.PlainHttpPermitted`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol

import httpx2

from fadenstack.agents.machine_policy import PolicyAccess
from fadenstack.client.endpoints.host_scope import AddressResolver, AddressScope, host_scope
from fadenstack.client.models import PlainHttpMode
from fadenstack.mcp.errors import McpError

if TYPE_CHECKING:
    from fadenstack.agents.machine_policy import MachinePolicy
    from fadenstack.client import AgentProfile

__all__ = [
    "PLAIN_HTTP_EVENT_FEATURE",
    "RESOLVE_TIMEOUT",
    "McpPlainHttpRefusal",
    "McpPlainHttpRefusedError",
    "PlainHttpWarningVersion",
    "PolicyContext",
    "check_mcp_plain_http",
    "mcp_origin",
    "plain_http_permitted",
]


class McpPlainHttpRefusal(StrEnum):
    """Why plain http to an MCP server was refused. An app shows its own words for each. .NET: `McpPlainHttpRefusal`.
    TypeScript: the string union `McpPlainHttpRefusal` (same values).

    - `noOptIn`: the address is beyond this computer and the person has not switched on "Allow plain http on the local network";
    - `notLocal`: the switch is on, but the host is not on the local network;
    - `secret`: the server is sent a header value (a token), which plain http carries only to `localhost`, `127.0.0.1` or `::1`;
    - `notAllowed`: the agent's profile (`local_mcp.plain_http` not `allow`) or this computer's policy (`plainHttp: forbidden`)
      does not allow plain http on the local network: "Plain http is not allowed here".
    """

    NO_OPT_IN = "noOptIn"
    NOT_LOCAL = "notLocal"
    SECRET = "secret"  # noqa: S105
    NOT_ALLOWED = "notAllowed"


class McpPlainHttpRefusedError(McpError):
    """A connection over plain http was refused before anything was sent; `reason` says why. .NET:
    `McpPlainHttpRefusedException`."""

    def __init__(self, reason: McpPlainHttpRefusal, message: str) -> None:
        super().__init__(message)
        self.reason: McpPlainHttpRefusal = reason


PLAIN_HTTP_EVENT_FEATURE: Final = "client_events.local_mcp_plain_http"
"""The profile's feature that lets the SDK send `local_mcp.plain_http`. .NET: `LocalMcpModule.PlainHttpEventFeature`."""

RESOLVE_TIMEOUT: Final = timedelta(seconds=30)
"""How long a name may take to resolve in the plain-http check (the connect limit): the check runs under the module's attach lock,
and a lookup that never answers must not hold every other server of the agent."""

PlainHttpWarningVersion = str
"""The version of the warning a person confirms before the switch turns on; the app shows that warning and passes this."""


class PolicyContext(Protocol):
    """What the plain-http rule reads of the running agent: its profile and this computer's policy (an `AgentContext` is one).
    TypeScript: `Pick<AgentContext, "profile" | "machinePolicy">`."""

    @property
    def profile(self) -> AgentProfile: ...

    @property
    def machine_policy(self) -> MachinePolicy: ...


def plain_http_permitted(context: PolicyContext) -> bool:
    """Plain http on the local network is allowed here: the agent's profile says `local_mcp.plain_http: allow` (absent or
    anything else is deny; developer mode does not override it) and this computer's policy does not forbid plain http. The
    person's switch per server is still needed. .NET: `LocalMcpModule.PlainHttpPermitted`. TypeScript: `plainHttpPermitted`."""
    return (
        context.profile.local_mcp.plain_http == PlainHttpMode.ALLOW and context.machine_policy.plain_http == PolicyAccess.ALLOWED
    )


def _exactly_this_computer(url: httpx2.URL) -> bool:
    """The three spellings where a header value may go over plain http."""
    return url.host.removeprefix("[").removesuffix("]").lower() in ("localhost", "127.0.0.1", "::1")


async def check_mcp_plain_http(
    url: httpx2.URL,
    *,
    headers: Mapping[str, str] | None = None,
    plain_http_in_lan: bool = False,
    permitted: bool,
    resolve: AddressResolver | None = None,
    resolve_timeout: timedelta = RESOLVE_TIMEOUT,
) -> bool:
    """Where an MCP server over plain http may be reached (OWASP ASVS 5.0 V12), decided before anything is sent:

    - https goes anywhere (returns False);
    - plain http goes to this computer (loopback; with a header value, only `localhost`, `127.0.0.1` or `::1`), and returns
      False;
    - plain http to the local network (a host that is an RFC 1918, link-local or fc00::/7 address, or a name that resolves
      only to such addresses) needs the person's switch, where `permitted`, and never with a header value; returns True;
    - anything else is refused (`McpPlainHttpRefusedError`).

    `resolve` is the name resolver (the system's by default); a name that is not resolved within `resolve_timeout` (30 seconds,
    the connect limit) counts as one that does not resolve: public, so plain http to it is refused. TypeScript:
    `checkMcpPlainHttp`, a plain function.

    PARITY: TypeScript sorts a host by how it is written (a browser cannot resolve a name); this follows .NET and resolves a
    name, as `fadenstack.client.endpoints.host_scope` does. .NET also holds the connection to the address it checked; here
    the transport connects by name, so a name that changes its answer between the check and the connect is not caught."""
    if url.scheme != "http":
        return False
    secrets = len(headers or {}) > 0
    try:
        async with asyncio.timeout(resolve_timeout.total_seconds()):
            scope = await host_scope(url.host, resolve)
    except TimeoutError:
        scope = AddressScope.PUBLIC  # the lookup hangs: fail closed, as for a name that does not resolve
    if scope == AddressScope.LOOPBACK:
        if secrets and not _exactly_this_computer(url):
            raise McpPlainHttpRefusedError(
                McpPlainHttpRefusal.SECRET,
                "A header value goes over plain http only to localhost, 127.0.0.1 or ::1: use https.",
            )
        return False
    if secrets:
        raise McpPlainHttpRefusedError(
            McpPlainHttpRefusal.SECRET,
            "A server with a header value is reached over plain http only on this computer: use https.",
        )
    if not plain_http_in_lan:
        raise McpPlainHttpRefusedError(
            McpPlainHttpRefusal.NO_OPT_IN,
            'Plain http goes only to this computer unless "Allow plain http on the local network" is on for this server.',
        )
    if not permitted:
        raise McpPlainHttpRefusedError(McpPlainHttpRefusal.NOT_ALLOWED, "Plain http is not allowed here.")
    if scope != AddressScope.PRIVATE:
        raise McpPlainHttpRefusedError(
            McpPlainHttpRefusal.NOT_LOCAL, "Plain http goes only to the local network; this address is outside it."
        )
    return True


def mcp_origin(url: httpx2.URL) -> str:
    """A server's origin, `http://host[:port]`, as core wants it in `local_mcp.plain_http` and the audit log keeps it.
    TypeScript: `mcpOrigin`."""
    host = f"[{url.host}]" if ":" in url.host else url.host
    return f"{url.scheme}://{host}" + (f":{url.port}" if url.port is not None else "")
