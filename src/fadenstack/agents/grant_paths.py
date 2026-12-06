"""Where a stretch of work's places lead, as far as an SDK that does not ask the file system can tell (ASVS 5.0 5.3.2, file
paths from untrusted input; CWE-59, link following). The gateway matches a call's place against the grant's by their text:
it cannot see that a link, a junction or a mount point on the device leads somewhere else. The host's place resolver
(`GrantPlaceResolver`) resolves each place and each target as the operating system does (every link on the way, in every
part of the path; a file that does not exist yet below the real path of the part that does), and this module compares the
real paths, as text and for Windows and POSIX paths alike. What cannot be resolved covers nothing: the person is asked.
TypeScript: `@fadenstack/agents` `grantPaths.ts`. .NET: `Fadenstack.Agents.GrantPaths` (`Lies`, `Named`, `IsLocal`).

Not caught: a hard link (one file under two names, both real), and a link that changes between this check and the tool's own
opening of the path.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from fadenstack.client.grants import GrantTargetType

__all__ = ["is_local_path", "lies", "named", "names_path"]

_DRIVE = re.compile(r"[A-Za-z]:[\\/]")
_DRIVE_ROOT = re.compile(r"[A-Za-z]:/")
_DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443, "ftp": 21}
_SPECIAL = ("http", "https", "ws", "wss", "ftp", "file")
_FORBIDDEN_HOST = re.compile(r"[\x00-\x20#%/<>?@\\^|]")


def names_path(type: GrantTargetType | str) -> bool:
    """Whether places of `type` may name a path on this device (an app by its executable's path). TypeScript: `namesPath`."""
    return type in (GrantTargetType.DOCUMENT, GrantTargetType.FOLDER, GrantTargetType.APP)


def is_local_path(value: str) -> bool:
    """Whether `value` is a full path on a device, not a URL and not relative: `C:\\x`, `C:/x`, `\\\\server\\share`, `/x`.
    TypeScript: `isLocalPath`."""
    return _DRIVE.match(value) is not None or value.startswith(("\\\\", "/"))


def _windows_like(value: str) -> bool:
    return _DRIVE.match(value) is not None or value.startswith("\\\\")


def _trim(path: str) -> str:
    """A root keeps its separator (`C:/`, `/`); every other path loses a trailing one. Backslashes are separators only in a
    Windows path: elsewhere one is a letter of a name."""
    value = path.replace("\\", "/") if _windows_like(path) else path
    while len(value) > 1 and value.endswith("/") and _DRIVE_ROOT.fullmatch(value) is None:
        value = value[:-1]
    return value


def lies(type: GrantTargetType | str, target: str, place: str) -> bool:
    """Whether the real `place` is the real `target`, or for a folder lies under it. Both are canonical paths as the resolver
    gives them: compared as they are, so a difference of case asks (the safe side) rather than covers. TypeScript: `lies`."""
    folder = _trim(target)
    where = _trim(place)
    if folder == where:
        return True
    if type != GrantTargetType.FOLDER:
        return False
    under = folder if folder.endswith("/") else f"{folder}/"
    return where.startswith(under)


def _slashed(value: str) -> str:
    return value.replace("\\", "/").rstrip("/")


def _origin(value: str) -> str | None:
    """A URL's origin as text, as far as `new URL(...).origin` gives it for what a grant names: scheme, host and a port that
    is not the scheme's default; "null" for a scheme that is not a web one (its origin is opaque); None where the text is
    no URL or has no host."""
    # PARITY: TypeScript asks the WHATWG URL parser; this takes the part of it a grant needs (scheme, host, port, backslashes
    # as slashes for web schemes). Host forms the parser normalises further (numeric IPv4 spellings, IDNA mappings) are not
    # normalised here, so two spellings of one host may differ here and match there.
    text = re.sub(r"[\t\n\r]", "", value.strip("".join(chr(c) for c in range(0x21))))
    text = text if "://" in text else f"https://{text}"
    scheme = text.split(":", 1)[0].lower()
    if scheme in _SPECIAL:
        text = text.replace("\\", "/")
    try:
        parts = urlsplit(text)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if not host or _FORBIDDEN_HOST.search(host):
        return None
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if scheme not in _DEFAULT_PORTS:
        return "null"
    shown = f"[{host}]" if ":" in host else host
    return f"{scheme}://{shown}" + ("" if port is None or port == _DEFAULT_PORTS[scheme] else f":{port}")


def named(type: GrantTargetType | str, target: str, place: str) -> bool:
    """A place that names no path on a device (a site, a desk, an app by its name, a document by its URL or id), matched by
    its text as the gateway does: documents, apps and desks by identity, folders by path, sites by origin. TypeScript:
    `named`."""
    if type == GrantTargetType.FOLDER:
        return ".." not in place.replace("\\", "/").split("/") and f"{_slashed(place)}/".lower().startswith(
            f"{_slashed(target)}/".lower()
        )
    if type == GrantTargetType.DOCUMENT:
        return _slashed(place).lower() == _slashed(target).lower()
    if type == GrantTargetType.SITE:
        mine = _origin(place)
        return mine is not None and mine == _origin(target)
    return place.lower() == target.lower()
