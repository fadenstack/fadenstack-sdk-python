"""The folders an app keeps for itself in a person's folder (`AgentBuilder.use_person_folders`, sdk 0.3.1-rc.4; the desktop
session's Ask 3): single names, checked when the app declares them and again when a record names them, removed as that app's part
of "Remove my data" (GDPR Art. 17; OWASP ASVS 5.0 V14), never exported, never followed through a link. No TypeScript file (a
browser has no folders). .NET: `Fadenstack.Agents/PersonFolders.cs` (`PersonFolders`, internal; its members are module functions
here).

PARITY: .NET raises `ArgumentException` for a name that may not be a person folder, a repeat or too many; here it is a
`ValueError` (PORTING.md section 5), with the message as .NET words it (without the parameter name .NET's `Message` appends).

A path that is a dangling link counts as a link here (it is found with `lstat`) and goes, only the link; .NET's `File.Exists` and
`Directory.Exists` follow the link and find nothing.

Not yet ported: the builder's `use_person_folders`, `FadenstackAgent.person_folder` and the removal and export that call this
module (data rights, My Data), which are ported apart; the cases of .NET's `PersonFoldersTests` that run an agent need them.
"""

from __future__ import annotations

import os
import re
import stat
import sys
from collections.abc import Iterable
from typing import Final, NamedTuple

from fadenstack.agents import chat_removals
from fadenstack.client.storage import paths

__all__ = ["MAX_NAMES", "Removal", "check", "is_link", "is_valid", "link_on", "remove", "remove_whole", "valid"]

MAX_NAMES: Final = 16
"""The most names one app declares."""

_ALLOWED: Final = re.compile(r"[A-Za-z0-9_-]{1,64}", re.ASCII)

_RESERVED: Final = frozenset(
    [
        "sessions",
        "approvals",
        "preferences",
        "audit",
        "apps",
        "keys",
        "skills",
        "mcp",
        "provenance",
        "language",
        "logs",
        "users",
        "attachments",
        "files",
        "export",
        "cache",
        "tmp",
        "temp",
    ]
)
"""The names the SDK uses in a person's folder, now or for what it keeps there; compared without letter case."""


class Removal(NamedTuple):
    """What a removal did: the folders that went and the ones that could not (a file in use on Windows)."""

    removed: int
    left: int


def is_valid(name: str | None) -> bool:
    """Whether `name` may be a person folder of an app: the allowed letters, the same name on every OS, not the SDK's. .NET:
    `IsValid`."""
    return (
        name is not None
        and _ALLOWED.fullmatch(name) is not None
        and paths.safe_name(name) == name
        and name.lower() not in _RESERVED
    )


def check(names: Iterable[str]) -> tuple[str, ...]:
    """The declared names, checked: `ValueError` for a name that may not be one, a repeat or too many. .NET: `Check`."""
    found: list[str] = []
    for name in names:
        if not is_valid(name):
            raise ValueError(
                f"'{name}' cannot be a person folder: use 1 to 64 of A-Z, a-z, 0-9, '_' and '-', "
                "and none of the SDK's own folder names."
            )
        if any(name.lower() == other.lower() for other in found):
            raise ValueError(f"'{name}' is named twice.")
        found.append(name)
    if len(found) > MAX_NAMES:
        raise ValueError(f"An app declares at most {MAX_NAMES} person folders.")
    return tuple(found)


def valid(names: Iterable[str] | None) -> list[str]:
    """The valid names of `names` (a record on disk may hold anything), without repeats (letter case aside). .NET: `Valid`."""
    result: list[str] = []
    seen: set[str] = set()
    for name in names or ():
        if is_valid(name) and name.lower() not in seen:
            seen.add(name.lower())
            result.append(name)
    return result


def remove(person_folder: str, names: Iterable[str]) -> Removal:
    """Removes each of `names` in `person_folder`. A folder that is a link is never followed: only the link goes. A folder that
    cannot go (a file in use on Windows) is left and counted, so the rest of the removal still runs. .NET: `Remove`."""
    removed = 0
    left = 0
    for name in valid(names):
        path = os.path.join(person_folder, name)
        try:
            if _is_link(path):
                _remove_link(path)
                removed += 1
            elif os.path.isdir(path):
                paths.delete_under_data(path)
                removed += 1
        except OSError:
            left += 1
    return Removal(removed, left)


def remove_whole(person_folder: str, app_folders: Iterable[str]) -> Removal:
    """Removes the whole of `person_folder`, the app folders in it first, each on its own: when one of them cannot go, everything
    else still goes and the folder itself stays with what is left in it. `removed` is 1 when the folder went, else 0. A
    person's folder that is a link goes as the link; what it leads to stays and is counted as left. .NET: `RemoveWhole`."""
    if not os.path.isdir(person_folder):
        return Removal(0, 0)
    chat_removals.removing(person_folder, None)
    if _is_link(person_folder):
        _remove_link(person_folder)  # what it leads to stays, and is said to (OWASP ASVS 5.0 V5.3.2)
        return Removal(0, 1)
    names = valid(app_folders)
    left = remove(person_folder, names).left
    if left == 0:
        return Removal(1 if paths.delete_under_data(person_folder) else 0, 0)
    kept = {n.lower() for n in names if os.path.isdir(os.path.join(person_folder, n))}
    for name in os.listdir(person_folder):
        if name.lower() in kept:
            continue
        entry = os.path.join(person_folder, name)
        if os.path.isfile(entry) and not _is_link(entry):
            os.remove(entry)
        elif _is_link(entry):
            _remove_link(entry)
        else:
            paths.delete_under_data(entry)
    return Removal(0, left)


def is_link(path: str) -> bool:
    """Whether `path` is a link itself, not what it leads to: a symbolic link, or on Windows any reparse point (a junction too).
    False when there is nothing there. .NET: `IsLink`."""
    return _is_link(path)


def link_on(person_folder: str, *parts: str) -> str | None:
    """The first of `parts` below `person_folder` that is a link (`a/b`, from the person's folder); None when no step is one.
    .NET: `LinkOn`."""
    path = person_folder
    for i, part in enumerate(parts):
        path = os.path.join(path, part)
        if _is_link(path):
            return "/".join(parts[: i + 1])
    return None


def _is_link(path: str) -> bool:
    """A symbolic link, or on Windows any reparse point (a junction too)."""
    try:
        status = os.lstat(path)
    except OSError:
        return False
    if sys.platform == "win32":
        return bool(getattr(status, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return stat.S_ISLNK(status.st_mode)


def _remove_link(path: str) -> None:
    """A junction or a link to a folder: on Windows `RemoveDirectory` takes the link, not what it points to; elsewhere unlink
    does."""
    if sys.platform == "win32" and os.path.isdir(path):
        os.rmdir(path)
    else:
        os.remove(path)
