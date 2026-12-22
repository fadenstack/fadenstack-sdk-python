"""The last marking rule each server gave, kept by server address and agent, in the person's own folder: used when the rule
cannot be read, so an organisation's rule holds while its server does not answer (056). TypeScript: `@fadenstack/provenance`
`keptPolicies.ts` (`KeptPolicies`, `MemoryKeptPolicies`, `policyServerKey`). .NET: `KeptPolicies`.

The file is `users/<user>/provenance/policies.json` under the data root: one JSON object, each server's key (`policy_server_key`)
naming the rule as the server gave it, the latest last; at most 64 are kept, the earliest going first. "Remove my data" takes it
with the person's folder, and "Export my data" carries it (`provenance/policies.json`). Device data stays per user (ASVS 5.0
V8.2.2): a person a server names no user for keeps no rule on the device. Written owner only and atomically (ASVS 5.0 V14.2).

PARITY: TypeScript keeps the rules in the person's IndexedDB database (`fadenstack-provenance-policy`); here, as in .NET, they
are a file in the person's folder, so a Python app and a .NET app of the person share them.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from typing import Final, Protocol, cast, runtime_checkable
from urllib.parse import urlsplit

from fadenstack.client import FadenstackClient, ProvenancePolicy, to_provenance_policy
from fadenstack.client.storage import paths
from fadenstack.secrets import read_kept, write_owner_only

__all__ = [
    "KEPT_POLICIES_FILE",
    "FileKeptPolicies",
    "KeptPolicies",
    "MemoryKeptPolicies",
    "policy_server_key",
]

KEPT_POLICIES_FILE: Final = "policies.json"
"""The file in the person's `provenance` folder."""

_MAX_KEPT: Final = 64
"""At most this many servers and agents are kept; the earliest go first."""

_DEFAULT_PORTS: Final = {"http": 80, "https": 443}


@runtime_checkable
class KeptPolicies(Protocol):
    """Where the last marking rule each server gave is kept, by server (`policy_server_key`). A store may also have `clear()`
    ("Remove my data" calls it on a host's own store; without it the store stays the host's to clear) and `close()`. 0.3.4.
    TypeScript: `KeptPolicies`."""

    async def read(self, server: str) -> ProvenancePolicy | None:
        """The rule kept for this server; None when there is none."""
        ...

    async def keep(self, server: str, policy: ProvenancePolicy) -> None: ...


class MemoryKeptPolicies:
    """Kept for the run only: for a host that keeps nothing on the device, and tests. TypeScript: `MemoryKeptPolicies`."""

    def __init__(self) -> None:
        self._kept: dict[str, ProvenancePolicy] = {}

    async def read(self, server: str) -> ProvenancePolicy | None:
        return self._kept.get(server)

    async def keep(self, server: str, policy: ProvenancePolicy) -> None:
        self._kept[server] = policy

    async def clear(self) -> None:
        self._kept.clear()


class FileKeptPolicies:
    """Kept on the device, in the person's own folder (`users/<user>/provenance/policies.json`). Once closed it writes nothing
    more: a person whose data was removed meanwhile gets no rule back (GDPR Art. 17)."""

    _lock: Final = threading.Lock()
    """One writer at a time in the process: two agents of a person keep their rules in one file."""

    def __init__(self, user_id: str) -> None:
        if not user_id:
            raise ValueError("A kept rule belongs to a person: user_id must not be empty.")
        self._user_id = user_id
        self._closed = False

    @property
    def path(self) -> str:
        """The file, whether it is there or not."""
        return os.path.join(paths.user_folder(self._user_id), "provenance", KEPT_POLICIES_FILE)

    async def read(self, server: str) -> ProvenancePolicy | None:
        try:
            kept = await read_kept(self.path)
        except OSError:
            return None  # it stays unreadable: as if none was kept
        document = _parse(kept)
        rule = document.get(server) if document is not None else None
        # What was kept is read as the server's answer is: anything else in it falls back to the contract's values.
        return to_provenance_policy(cast("dict[str, object]", rule)) if isinstance(rule, dict) else None

    async def keep(self, server: str, policy: ProvenancePolicy) -> None:
        if self._closed:
            return
        await asyncio.to_thread(self._keep, server, policy)

    def _keep(self, server: str, policy: ProvenancePolicy) -> None:
        with self._lock:
            if self._closed:
                return
            path = self.path
            try:
                with open(path, "rb") as stream:
                    document = _parse(stream.read()) or {}
            except OSError:
                document = {}
            document.pop(server, None)  # the latest goes last, so the earliest go first
            document[server] = policy.model_dump(mode="json", exclude_none=True)
            while len(document) > _MAX_KEPT:
                del document[next(iter(document))]
            folder = paths.user(self._user_id, "provenance")
            data = json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            write_owner_only(os.path.join(folder, KEPT_POLICIES_FILE), data)

    def close(self) -> None:
        self._closed = True


def _parse(data: bytes | None) -> dict[str, object] | None:
    if data is None:
        return None
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None  # a damaged file is as if none was kept
    return cast("dict[str, object]", document) if isinstance(document, dict) else None


def policy_server_key(client: FadenstackClient | None) -> str | None:
    """The server a rule is kept for: the address its sign-in is kept under (the API's address, else the server's), normalised
    (scheme and host in lower case, the host in ASCII, no default port, no trailing slash), then `|` and the agent. None for an
    agent without a server, or an address that is none. TypeScript: `policyServerKey`; .NET `KeptPolicies.ServerKey` gives the
    same."""
    if client is None:
        return None
    options = client.options
    raw = options.api_url if options.api_url is not None else options.server_url
    try:
        parts = urlsplit(str(raw))
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if not scheme or not host:
        return None
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if ":" in host:
        host = f"[{host}]"  # an IPv6 address, as a URL writes it
    port_text = "" if port is None or port == _DEFAULT_PORTS.get(scheme) else f":{port}"
    return f"{scheme}://{host}{port_text}{parts.path.rstrip('/')}|{options.agent or ''}"
