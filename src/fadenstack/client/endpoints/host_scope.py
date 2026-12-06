"""Where an address points, for the plain-http rule (D3): this device, a private network, or anywhere else. TypeScript:
`@fadenstack/client` `endpoints/hostScope.ts`. .NET: `NetworkAddress`.

A desktop resolves names, so this follows .NET's `NetworkAddress.OfHostAsync` and not TypeScript's `hostScope`, which cannot
resolve a name in a browser and sorts it by how it is written (PORTING.md section 1). The resolver is a parameter, so a test
or a host with its own resolver never reaches real DNS; the default asks the event loop (`loop.getaddrinfo`, which runs in a
thread), so a lookup never blocks the loop.
"""

from __future__ import annotations

import asyncio
import re
import socket
from collections.abc import Awaitable, Callable, Sequence
from enum import StrEnum
from typing import Final

__all__ = ["AddressResolver", "AddressScope", "host_scope", "resolve_host"]


class AddressScope(StrEnum):
    """Where an address points, for the plain-http rule (D3): this device, a private network, or anywhere else.
    TypeScript: the string union `AddressScope` (same values)."""

    LOOPBACK = "loopback"
    PRIVATE = "private"
    PUBLIC = "public"


AddressResolver = Callable[[str], Awaitable[Sequence[str]]]
"""Turns a host name into the addresses it stands for, written as text (`"192.168.1.5"`, `"fe80::1"`). It raises an `OSError`
(`socket.gaierror` for DNS) for a name that does not resolve. .NET: `ModelEndpoint.Resolve`, a
`Func<string, Task<IPAddress[]>>`."""

_DIGITS: Final = re.compile(r"^[0-9]{1,3}$")
_GROUP: Final = re.compile(r"^[0-9a-f]{1,4}$")
_NARROWNESS: Final = {AddressScope.PUBLIC: 0, AddressScope.PRIVATE: 1, AddressScope.LOOPBACK: 2}


async def resolve_host(host: str) -> list[str]:
    """The addresses of a host name by the system's resolver, asked through the event loop (a thread), so the loop never
    waits on DNS. Raises an `OSError` when the name does not resolve. .NET: `Dns.GetHostAddressesAsync`."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


async def host_scope(host: str, resolve: AddressResolver | None = None) -> AddressScope:
    """The scope of a host, for the plain-http rule (D3; OWASP ASVS 5.0 V12), as .NET's `NetworkAddress.OfHostAsync` sorts it.

    - An IPv4 or IPv6 literal is sorted by its range: loopback 127/8 and ::1; private 10/8, 172.16/12, 192.168/16, 169.254/16,
      fe80::/10 and fc00::/7; everything else public, 100.64/10 (CGNAT) included. An IPv4-mapped IPv6 address
      (`::ffff:a.b.c.d`) counts as the IPv4 address. A literal is never resolved.
    - `localhost` and `*.localhost` (RFC 6761) are loopback, without asking the resolver.
    - Any other name takes the widest scope of every address it resolves to (so one public address makes it public); a name
      that does not resolve, or resolves to nothing, is public, so plain http to it is refused.

    `resolve` is the resolver (the system's by default, see `resolve_host`). The transport decides again on every request it
    sends. TypeScript: `hostScope`, which sorts a name by its spelling only (a browser cannot resolve names).
    """
    name = host.strip().lower()
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1]
    if name.endswith("."):
        name = name[:-1]
    literal = _scope_of_literal(name)
    if literal is not None:
        return literal
    if ":" in name or name == "":
        return AddressScope.PUBLIC  # not an address we can read, and not a name
    if name == "localhost" or name.endswith(".localhost"):
        return AddressScope.LOOPBACK
    try:
        addresses = await (resolve or resolve_host)(name)
    except (OSError, UnicodeError):
        return AddressScope.PUBLIC  # does not resolve: nothing says it is near
    if len(addresses) == 0:
        return AddressScope.PUBLIC
    # An address the resolver gives that cannot be read counts as public. The widest scope wins: public < private < loopback.
    return min(
        (_scope_of_literal(a.strip().strip("[]").lower()) or AddressScope.PUBLIC for a in addresses), key=_NARROWNESS.__getitem__
    )


def _scope_of_literal(name: str) -> AddressScope | None:
    """The scope of an IPv4 or IPv6 literal, or None when the text is not one."""
    v4 = _parse_ipv4(name)
    if v4 is not None:
        return _scope_of_v4(v4)
    v6 = _parse_ipv6(name) if ":" in name else None
    return _scope_of_v6(v6) if v6 is not None else None


def _parse_ipv4(text: str) -> list[int] | None:
    parts = text.split(".")
    if len(parts) != 4:
        return None
    octets: list[int] = []
    for part in parts:
        if not _DIGITS.fullmatch(part):
            return None
        n = int(part)
        if n > 255:
            return None
        octets.append(n)
    return octets


def _scope_of_v4(b: list[int]) -> AddressScope:
    a, c = b[0], b[1]
    if a == 127:
        return AddressScope.LOOPBACK
    is_private = a == 10 or (a == 172 and 16 <= c <= 31) or (a == 192 and c == 168) or (a == 169 and c == 254)
    return AddressScope.PRIVATE if is_private else AddressScope.PUBLIC


def _group(s: str) -> list[int] | None:
    if s == "":
        return []
    out: list[int] = []
    for g in s.split(":"):
        if not _GROUP.fullmatch(g):
            return None
        out.append(int(g, 16))
    return out


def _parse_ipv6(text: str) -> list[int] | None:
    """Eight 16-bit groups, or None when the text is not an IPv6 address."""
    rest = text
    zone = rest.find("%")
    if zone >= 0:
        rest = rest[:zone]
    tail: list[int] = []
    last_colon = rest.rfind(":")
    dotted = _parse_ipv4(rest[last_colon + 1 :])
    if dotted is not None:
        tail.extend((dotted[0] * 256 + dotted[1], dotted[2] * 256 + dotted[3]))
        rest = rest[: last_colon + 1] + "0:0"  # a placeholder for the two groups, replaced below
    halves = rest.split("::")
    if len(halves) > 2:
        return None
    head = _group(halves[0])
    back = _group(halves[1]) if len(halves) == 2 else []
    if head is None or back is None:
        return None
    if len(halves) == 2:
        fill = 8 - len(head) - len(back)
        if fill < 1:
            return None
        groups = [*head, *([0] * fill), *back]
    else:
        groups = head
    if len(groups) != 8:
        return None
    if dotted is not None:
        groups = [*groups[:6], *tail]
    return groups


def _scope_of_v6(g: list[int]) -> AddressScope:
    if all(x == 0 for x in g[:5]) and g[5] == 0xFFFF:
        return _scope_of_v4([g[6] >> 8, g[6] & 255, g[7] >> 8, g[7] & 255])  # IPv4-mapped
    if all(x == 0 for x in g[:7]) and g[7] == 1:
        return AddressScope.LOOPBACK
    if (g[0] & 0xFFC0) == 0xFE80 or (g[0] & 0xFE00) == 0xFC00:
        return AddressScope.PRIVATE
    return AddressScope.PUBLIC
