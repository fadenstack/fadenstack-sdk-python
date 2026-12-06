"""Where an address points, for the plain-http rule (D3): this device, a private network, or anywhere else. TypeScript:
`@fadenstack/client` `endpoints/hostScope.ts`. .NET: `NetworkAddress`."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Final

__all__ = ["AddressScope", "host_scope"]


class AddressScope(StrEnum):
    """Where an address points, for the plain-http rule (D3): this device, a private network, or anywhere else.
    TypeScript: the string union `AddressScope` (same values)."""

    LOOPBACK = "loopback"
    PRIVATE = "private"
    PUBLIC = "public"


_DIGITS: Final = re.compile(r"^[0-9]{1,3}$")
_GROUP: Final = re.compile(r"^[0-9a-f]{1,4}$")
_LOCAL_SUFFIXES: Final = (".local", ".lan", ".home.arpa", ".internal")


def host_scope(host: str) -> AddressScope:
    """The scope of a host, for the plain-http rule (D3; OWASP ASVS 5.0 V12). **This differs from .NET's
    `NetworkAddress.OfHostAsync`, because a browser cannot resolve names:** .NET resolves a name and takes the widest scope
    of every address it answers with, then checks the address actually connected to; here only the host's own spelling
    decides.

    - An IPv4 or IPv6 literal is sorted by its range exactly like .NET: loopback 127/8 and ::1; private 10/8, 172.16/12,
      192.168/16, 169.254/16, fe80::/10 and fc00::/7; everything else public, 100.64/10 (CGNAT) included. An IPv4-mapped
      IPv6 address (`::ffff:a.b.c.d`) counts as the IPv4 address.
    - `localhost` and `*.localhost` (RFC 6761) are loopback.
    - Any other name counts as private only when it is a single label (`nas`) or ends in `.local`, `.lan`, `.home.arpa` or
      `.internal`; every other name is public, so plain http to it is refused.

    A name that merely looks local can still point anywhere: that is the price of not resolving, and why https stays the way
    for anything beyond this device. TypeScript: `hostScope`.
    """
    # PARITY: TypeScript sorts a name by its spelling only; .NET resolves it and takes the widest scope of its addresses.
    # Ported: TypeScript's rule.
    name = host.strip().lower()
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1]
    if name.endswith("."):
        name = name[:-1]
    v4 = _parse_ipv4(name)
    if v4 is not None:
        return _scope_of_v4(v4)
    v6 = _parse_ipv6(name) if ":" in name else None
    if v6 is not None:
        return _scope_of_v6(v6)
    if ":" in name:
        return AddressScope.PUBLIC  # not an address we can read
    if name == "localhost" or name.endswith(".localhost"):
        return AddressScope.LOOPBACK
    if "." not in name:
        return AddressScope.PUBLIC if name == "" else AddressScope.PRIVATE
    return AddressScope.PRIVATE if any(name.endswith(suffix) for suffix in _LOCAL_SUFFIXES) else AddressScope.PUBLIC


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
