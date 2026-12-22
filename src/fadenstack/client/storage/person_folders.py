"""Gets a person's folder (`data_root()/users/<segment>`) ready, once per process for each data root and segment: a folder two ids
may share is set aside unopened, and the folder records whose it is. See `paths.user_segment` for the names. Nothing here reads,
moves or deletes the contents of a folder: a folder is renamed whole or marked, never opened. .NET:
`Fadenstack.Client/Storage/PersonFolderPreparer.cs`.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import threading
from datetime import UTC, datetime
from typing import Final

from fadenstack.secrets import owner_only, write_owner_only

SHARED_MARKER_NAME: Final = "shared-folder.marker"
"""The file in a folder that two ids may share. Its content names nobody."""

OWNER_RECORD_NAME: Final = "owner.sha256"
"""The file in a person's folder that holds the SHA-256 of the exact id (64 lowercase hex characters)."""

NOTICE_PARTS: Final = ("notices", "earlier-data-set-aside")
"""The empty file in a person's folder that says earlier data was set aside (the app shows a notice once and removes it)."""

OWN_AI_SEGMENT: Final = "standalone"
"""The folder of the own AI. No marker is ever written into it."""

ASIDE_PREFIX: Final = "aside."
"""The prefix of a folder that was set aside whole."""

_MARKER_TEXT: Final = b"This folder may hold data of more than one identity. The Fadenstack SDK leaves it unopened.\n"

_lock = threading.Lock()
_done: set[str] = set()


def sha256_hex(text: str) -> str:
    """The SHA-256 of the text's UTF-8 bytes, as 64 lowercase hex characters. A lone surrogate becomes U+FFFD first, as .NET's
    UTF-8 encoder does."""
    clean = text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return hashlib.sha256(clean.encode("utf-8")).hexdigest()


def is_listable(folder: str) -> bool:
    """Whether a folder below `users` is one an app lists or opens: not set aside, and without the shared marker."""
    name = os.path.basename(folder.rstrip("/\\"))
    return not name.lower().startswith(ASIDE_PREFIX) and not os.path.isfile(os.path.join(folder, SHARED_MARKER_NAME))


def reset_for_tests() -> None:
    """Makes the next `prepare` run again, as a new process start would."""
    with _lock:
        _done.clear()


def notice_file(person_folder: str) -> str:
    """The path of the notice flag in a person's folder."""
    return os.path.join(person_folder, *NOTICE_PARTS)


def prepare(data_root: str, user_id: str, segment: str, legacy_segment: str, plain: bool) -> None:
    """Prepares the folder of `user_id` under `data_root`, once per process. An I/O or access error leaves things as they are,
    raises nothing, and is tried again at the next process start."""
    key = data_root + "\n" + segment
    with _lock:
        if key in _done:
            return
        _done.add(key)
        # An error leaves things as they are; the next process start tries again (no logger here; the error would name a path).
        with contextlib.suppress(OSError):
            _run(os.path.join(data_root, "users"), user_id, segment, legacy_segment, plain)


def _may_be_marked(segment: str) -> bool:
    """No marker goes into the own AI's folder or into any folder whose name starts with `governed.`."""
    return segment != OWN_AI_SEGMENT and not segment.startswith("governed.")


def _is_listed_exactly(users: str, name: str) -> bool:
    """Whether a listing of `users` holds a folder whose name equals `name` exactly (ordinal). A path lookup is not used: case
    folding and Windows short names can make it open another folder (`users/STANDA~1` can open `users/standalone`)."""
    if not os.path.isdir(users):
        return False
    with os.scandir(users) as entries:
        return any(entry.name == name and entry.is_dir(follow_symlinks=False) for entry in entries)


def _is_link(folder: str) -> bool:
    try:
        attributes: int = getattr(os.lstat(folder), "st_file_attributes", 0)
        return os.path.islink(folder) or bool(attributes & 0x400)
    except OSError:
        return True


def _run(users: str, user_id: str, segment: str, legacy_segment: str, plain: bool) -> None:
    folder = os.path.join(users, segment)
    notice = False
    if not plain and not os.path.isdir(folder):
        legacy = os.path.join(users, legacy_segment)
        if _is_listed_exactly(users, legacy_segment) and _may_be_marked(legacy_segment) and not _is_link(legacy):
            marker = os.path.join(legacy, SHARED_MARKER_NAME)
            if not os.path.exists(marker):
                write_owner_only(marker, _MARKER_TEXT)
            notice = True
    digest = sha256_hex(user_id)
    if os.path.isdir(folder):
        if _is_link(folder):
            return
        if os.path.isfile(os.path.join(folder, SHARED_MARKER_NAME)) or _owner_differs(folder, digest):
            _set_aside(users, folder, segment)
            notice = True
    os.makedirs(folder, exist_ok=True)
    owner_only(folder, directory=True)
    if notice:
        flag = notice_file(folder)
        os.makedirs(os.path.dirname(flag), exist_ok=True)
        owner_only(os.path.dirname(flag), directory=True)
        write_owner_only(flag, b"")
    owner = os.path.join(folder, OWNER_RECORD_NAME)
    if not os.path.exists(owner):
        write_owner_only(owner, digest.encode("ascii"))


def _owner_differs(folder: str, digest: str) -> bool:
    owner = os.path.join(folder, OWNER_RECORD_NAME)
    if not os.path.isfile(owner):
        return False
    with open(owner, "rb") as stream:
        return stream.read().decode("ascii", "replace").strip() != digest


def _set_aside(users: str, folder: str, segment: str) -> None:
    """Renames the whole folder to `aside.<UTC time>.<segment>` (with `.2`, `.3`... when that name is taken). Nothing is opened
    or deleted."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = os.path.join(users, f"{ASIDE_PREFIX}{stamp}.{segment}")
    n = 2
    while os.path.exists(target):
        target = os.path.join(users, f"{ASIDE_PREFIX}{stamp}.{segment}.{n}")
        n += 1
    os.rename(folder, target)


_PLAIN: Final = re.compile(r"[a-z0-9_-]{1,64}")


def matches_plain_characters(user_id: str) -> bool:
    """Whether the id is 1 to 64 characters of `a-z`, `0-9`, `-` and `_` only."""
    return _PLAIN.fullmatch(user_id) is not None
