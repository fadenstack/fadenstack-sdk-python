"""The key of a server, for the folders of the people it signs in: two servers that give the same user id keep their people's
data apart on one device (OWASP ASVS 5.0 V8.2.2). .NET: `FadenstackPaths.ServerKey`. TypeScript: `serverKey`.

The key is taken from the server's address (`server_url`): the gateway that gives the profile, and so names the person. An
API address of its own does not feed it, so apps that set one and apps that do not keep one folder per person. It is never
taken from a string the server sends: a server chooses its user ids, not the address the person signed in to. An earlier app
record that names the API address still counts as this server's (`note_api_address`).
"""

from __future__ import annotations

import contextlib
import hashlib
import threading
from typing import Final
from urllib.parse import urlsplit

__all__ = [
    "SERVER_KEY_LENGTH",
    "keys_of_this_server",
    "note_api_address",
    "reset_for_tests",
    "server_address",
    "server_key",
    "server_key_or_none",
]

SERVER_KEY_LENGTH: Final = 24
"""The hex characters of a server key: 96 bits of SHA-256."""

_DEFAULT_PORTS: Final = {"http": 80, "https": 443}

_lock = threading.Lock()
_api_keys: dict[str, frozenset[str]] = {}
"""By server key: the keys of the API addresses clients of that server connect to in this process."""


def server_address(address: str) -> str:
    """The address a server key is taken from, normalised: an absolute http or https URL with the scheme and host in lower case,
    the host in ASCII, no default port, the path without trailing slashes, and no user info, query or fragment
    (`https://example.com`, `http://localhost:8080/api`). Raises `ValueError` for anything else. .NET:
    `FadenstackPaths.ServerAddress` (internal).

    PARITY: an internationalised host is converted with Python's IDNA codec. Where .NET's conversion differs, the two SDKs give
    that server two folders, never one folder to two servers."""
    parts = urlsplit(address.strip())
    scheme = parts.scheme.lower()
    host = parts.hostname
    port = parts.port  # raises ValueError for a port that is not a number in range
    if scheme not in _DEFAULT_PORTS or not host:
        raise ValueError("A server address is an absolute http or https URL.")
    if not host.isascii():
        with contextlib.suppress(UnicodeError):  # kept as given: at worst its own folder
            host = host.encode("idna").decode("ascii")
    shown = f"[{host}]" if ":" in host else host
    if port is not None and port != _DEFAULT_PORTS[scheme]:
        shown = f"{shown}:{port}"
    return f"{scheme}://{shown}{parts.path.rstrip('/')}"


def server_key(address: str) -> str:
    """The first 24 lowercase hex characters of the SHA-256 of `server_address(address)` (UTF-8). Raises `ValueError` for an
    address that is not an absolute http or https URL. .NET: `FadenstackPaths.ServerKey`."""
    return hashlib.sha256(server_address(address).encode("utf-8")).hexdigest()[:SERVER_KEY_LENGTH]


def server_key_or_none(address: object) -> str | None:
    """`server_key`, or None for anything that is not an http or https address (an app record without a server)."""
    if not isinstance(address, str) or not address:
        return None
    try:
        return server_key(address)
    except ValueError:
        return None


def note_api_address(server: str, api: str | None) -> None:
    """Notes that a client of `server` makes its calls at `api`. An app on 0.3.3 recorded that address as its server, so an
    earlier app record that names it counts as this server's (`keys_of_this_server`). Nothing is noted for an `api` that is the
    server's own address or no http or https address. Raises `ValueError` for a `server` that is none."""
    key = server_key(server)
    other = server_key_or_none(api)
    if other is None or other == key:
        return
    with _lock:
        _api_keys[key] = _api_keys.get(key, frozenset()) | {other}


def keys_of_this_server(key: str) -> frozenset[str]:
    """The keys an app record may carry and still be this server's: its own, and those of the API addresses noted for it in
    this process (`note_api_address`)."""
    with _lock:
        return frozenset({key}) | _api_keys.get(key, frozenset())


def reset_for_tests() -> None:
    """Forgets the API addresses noted so far."""
    with _lock:
        _api_keys.clear()
