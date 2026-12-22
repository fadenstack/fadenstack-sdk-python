"""Gets a person's folder (`data_root()/users/<segment>`) ready, once per process for each data root and segment: a folder two ids
may share is set aside unopened, and the folder records whose it is. See `paths.user_segment` for the names. Nothing here reads,
moves or deletes the contents of a folder: a folder is renamed whole or marked, never opened. .NET:
`Fadenstack.Client/Storage/PersonFolderPreparer.cs`.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import threading
from datetime import UTC, datetime
from typing import Final, Literal, cast

from fadenstack.client.storage import servers
from fadenstack.client.storage.servers import SERVER_KEY_LENGTH, server_key_or_none
from fadenstack.secrets import owner_only, write_owner_only

SHARED_MARKER_NAME: Final = "shared-folder.marker"
"""The file in a folder that two ids may share. Its content names nobody."""

OWNER_RECORD_NAME: Final = "owner.sha256"
"""The file in a person's folder that holds the SHA-256 of the exact id (64 lowercase hex characters)."""

NOTICE_PARTS: Final = ("notices", "earlier-data-set-aside")
"""The empty file in a person's folder that says earlier data was set aside. It stays: each app tells the person until it has
shown the notice itself (`told_file`), and the notice stops once nothing set aside is left."""

_SERVER_FOLDER: Final = re.compile(rf"s\.([0-9a-f]{{{SERVER_KEY_LENGTH}}})\.(.+)", re.DOTALL)
"""A server person's folder name: `s.<key>.<name>`."""

OTHER_ADDRESS_NOTICE_PARTS: Final = ("notices", "earlier-data-other-address")
"""The empty file in a server person's new folder that says earlier data of the same user id is kept for another server address
(each app tells the person until it has shown the notice itself, `told_file`). It names nothing of that data."""

OWN_AI_SEGMENT: Final = "standalone"
"""The folder of the own AI. No marker is ever written into it."""

ASIDE_PREFIX: Final = "aside."
"""The prefix of a folder that was set aside whole."""

_MARKER_TEXT: Final = b"This folder may hold data of more than one identity. The Fadenstack SDK leaves it unopened.\n"

APPS_FOLDER: Final = "apps"
"""The folder of the app records in a person's folder (`apps/<app>.json`, `fadenstack.agents.my_data`)."""

_MAX_RECORDS: Final = 256
_MAX_RECORD_BYTES: Final = 64 * 1024

_lock = threading.Lock()
_done: set[str] = set()
_resolved: dict[str, str] = {}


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
    """Makes the next `prepare` run again, as a new process start would; the API addresses noted are forgotten too."""
    with _lock:
        _done.clear()
        _resolved.clear()
    servers.reset_for_tests()


def other_address_notice_file(person_folder: str) -> str:
    """The path of the flag that earlier data of the same user id is kept for another server address."""
    return os.path.join(person_folder, *OTHER_ADDRESS_NOTICE_PARTS)


def notice_file(person_folder: str) -> str:
    """The path of the notice flag in a person's folder."""
    return os.path.join(person_folder, *NOTICE_PARTS)


TOLD_FOLDER: Final = "told"
"""The folder next to the notice flags that holds, per app, the notices it told the person of."""


def told_file(flag: str, app_folder: str) -> str:
    """The mark in a person's folder that an app told the person of the notice whose flag is `flag`:
    `notices/told/<app>/<flag name>`, `app_folder` being the app's name made safe (`paths.safe_name`). The flag stays for the
    person's other apps; this mark lives as long as it. .NET: `PersonFolderPreparer.ToldFile`."""
    return os.path.join(os.path.dirname(flag), TOLD_FOLDER, app_folder, os.path.basename(flag))


def mark_told(flag: str, app_folder: str) -> None:
    """Notes that the app told the person of the notice `flag` (`told_file`). Raises `OSError` when it cannot be written.
    .NET: `PersonFolderPreparer.MarkTold`."""
    mark = told_file(flag, app_folder)
    folder = os.path.dirname(mark)
    os.makedirs(folder, exist_ok=True)
    owner_only(folder, directory=True)
    write_owner_only(mark, b"")


def set_aside_left(users: str) -> bool:
    """Whether set-aside data is still below `users`: a folder set aside whole (`aside.*`) or one marked as shared, not a link.
    Once "Remove my data" took the last of it, no app tells of it any more. True when the folder cannot be read: the notice
    stays. .NET: `PersonFolderPreparer.SetAsideLeft`."""
    try:
        with os.scandir(users) as scanned:
            folders = [entry.path for entry in scanned if entry.is_dir(follow_symlinks=False)]
        return any(not _is_link(folder) and not is_listable(folder) for folder in folders)
    except FileNotFoundError:
        return False
    except OSError:
        return True


def other_address_left(users: str, *, key: str, new: str, earlier: str, owner: str) -> bool:
    """Whether data of a server person (folder `new`, `s.<key>.<name>`) for another address of a server is still below `users`:
    the folder an earlier version kept for the same id (`earlier`, its owner record `owner`), whose records name only other
    servers, or a folder of the same id under another server key. Once "Remove my data" took it, no app tells of it any more.
    True when it cannot be read. .NET: `PersonFolderPreparer.OtherAddressLeft`."""
    try:
        return _another_servers_folder(users, new, key) or (
            earlier != new and classify_earlier(users, earlier, key, owner) == "theirs"
        )
    except FileNotFoundError:
        return False
    except OSError:
        return True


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


_REPARSE_POINT: Final = 0x400
"""FILE_ATTRIBUTE_REPARSE_POINT: a junction, a symbolic link, a cloud placeholder or another reparse point on Windows."""


def _is_link(folder: str) -> bool:
    try:
        attributes: int = getattr(os.lstat(folder), "st_file_attributes", 0)
        return os.path.islink(folder) or bool(attributes & _REPARSE_POINT)
    except OSError:
        return True


def _run(
    users: str, user_id: str, segment: str, legacy_segment: str, plain: bool, *, notice: bool = False, other_address: bool = False
) -> None:
    folder = os.path.join(users, segment)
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
    for flag in ([notice_file(folder)] if notice else []) + ([other_address_notice_file(folder)] if other_address else []):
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


Earlier = Literal["keep", "theirs", "aside", "marked", "none"]
"""What a server person's earlier folder is to them (`classify_earlier`)."""


def record_keys(folder: str) -> list[frozenset[str] | None] | None:
    """The server keys of each app record in a folder (`apps/<app>.json`): those of its `server` (the address the app connects
    to, its API address when one is set) and its `gateway` (0.3.4 and later). None for a record that names no server, is
    damaged, is a link, or is too large. None for all of them when there are too many to read. Only the records are read, never
    other data. .NET: `PersonFolderPreparer.ServerKeysOf`."""
    apps = os.path.join(folder, APPS_FOLDER)
    if not os.path.isdir(apps) or _is_link(apps):
        return []
    keys: list[frozenset[str] | None] = []
    with os.scandir(apps) as entries:
        for entry in entries:
            if not entry.name.lower().endswith(".json"):
                continue
            if len(keys) >= _MAX_RECORDS:
                return None
            keys.append(_record_key(entry))
    return keys


def _record_key(entry: os.DirEntry[str]) -> frozenset[str] | None:
    try:
        status = entry.stat(follow_symlinks=False)
        if (
            not entry.is_file(follow_symlinks=False)
            or getattr(status, "st_file_attributes", 0) & _REPARSE_POINT  # a link or a cloud placeholder: not read, as in .NET
            or status.st_size > _MAX_RECORD_BYTES
        ):
            return None
        with open(entry.path, "rb") as stream:
            parsed: object = json.loads(stream.read(_MAX_RECORD_BYTES + 1))
    except (OSError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    record = cast("dict[str, object]", parsed)
    found = frozenset(k for k in (server_key_or_none(record.get(name)) for name in ("server", "gateway")) if k is not None)
    return found or None


def classify_earlier(users: str, earlier: str, key: str, owner: str) -> Earlier:
    """What the earlier folder `users/<earlier>` of a person of the server with `key` is to them; `owner` is the SHA-256 of the
    id the folder is named for. A record is this server's when its `server` or its `gateway` names the server's address, or an
    API address noted for it (`servers.keys_of_this_server`). `keep`: its records are all this server's, there is at least one,
    and an owner record, if there is one, names that id. `theirs`: its records all name other servers. `aside`: it has no
    record, a record without a server, records of this server and another, or an owner record of another id. `marked`: an
    earlier start marked it as a folder two ids may share. `none`: there is none, it is empty, or it is a link."""
    folder = os.path.join(users, earlier)
    # No earlier name starts with `s.` (a plain id has no dot); checked anyway, so a server's new folder is never another's.
    if earlier.lower().startswith("s.") or not _is_listed_exactly(users, earlier) or _is_link(folder) or not os.listdir(folder):
        return "none"
    if os.path.isfile(os.path.join(folder, SHARED_MARKER_NAME)):
        return "marked"
    if _owner_differs(folder, owner):
        return "aside"
    keys = record_keys(folder)
    ours = servers.keys_of_this_server(key)
    # A record is this server's when its server or its gateway names it.
    if keys and all(k is not None and k & ours for k in keys):
        return "keep"
    if keys and all(k is not None and not k & ours for k in keys):
        return "theirs"
    return "aside"


def server_folder(users: str, new: str, earlier: str, key: str, owner: str, *, earlier_id: str) -> str:
    """The folder name of a server person, decided once per process: `new` when it exists; else the earlier folder when its
    records all name this server (it stays in place, so an app on an earlier SDK still finds it); else `new`. Ruling (B) of
    22 Dec 2026: an earlier folder is kept only when every app record in it names this server (OWASP ASVS 5.0 V8.2.2). It is
    never kept when the earlier id (`earlier_id`) starts with `s.`: a server could give a user the id another server's person
    is kept under. .NET: `ServerSegment`."""
    cached = users + "\n" + new
    with _lock:
        if cached in _resolved:
            return _resolved[cached]
    choice = new
    with contextlib.suppress(OSError):
        if (
            not earlier_id.startswith("s.")
            and not os.path.isdir(os.path.join(users, new))
            and classify_earlier(users, earlier, key, owner) == "keep"
        ):
            choice = earlier
    with _lock:
        return _resolved.setdefault(cached, choice)


def prepare_server_person(
    data_root: str, user_id: str, *, governed_id: str, key: str, new: str, earlier: str, legacy_segment: str, plain: bool
) -> None:
    """Prepares the folder of a server person (`user_id` is `s.<key>.<id>`), once per process. A kept earlier folder is
    prepared as its own id's (`governed_id`), so its owner record stays valid. Before a new folder is made, an earlier folder
    with no record, a record without a server, or records of this server and another is set aside unopened, and the person is
    told; so is one an earlier start marked as a folder two ids may share. One whose records name only other servers is left as
    it is. An I/O or access error leaves things as they are."""
    users = os.path.join(data_root, "users")
    owner = sha256_hex(governed_id)
    done = data_root + "\n" + new
    with _lock:
        if done in _done:
            return
        _done.add(done)
    with contextlib.suppress(OSError):
        if server_folder(users, new, earlier, key, owner, earlier_id=governed_id) == earlier:
            _run(users, governed_id, earlier, legacy_segment, plain)
            return
        notice = other_address = False
        if not os.path.isdir(os.path.join(users, new)):
            kind = classify_earlier(users, earlier, key, owner)
            # A marked one too: no server person has its name any more, so only this keeps it offered in "Remove my data".
            if kind in ("aside", "marked"):
                _set_aside(users, os.path.join(users, earlier), earlier)
                notice = True
            # Earlier data of this user id that another server address keeps: the person is told it is there, nothing of it.
            other_address = kind == "theirs" or _another_servers_folder(users, new, key)
        _run(users, user_id, new, legacy_segment, plain, notice=notice, other_address=other_address)


def _another_servers_folder(users: str, new: str, key: str) -> bool:
    """Whether `users` holds the folder of the same name for another server key (`s.<other key>.<same name>`) that is a
    directory and not a link or other reparse point."""
    name = new[len(f"s.{key}.") :]
    ours = servers.keys_of_this_server(key)
    try:
        with os.scandir(users) as scanned:
            entries = [(entry.name, entry.path) for entry in scanned if entry.is_dir(follow_symlinks=False)]
    except OSError:  # no folder yet, or it cannot be read: nothing to tell
        return False
    for entry_name, path in entries:
        found = _SERVER_FOLDER.fullmatch(entry_name)
        if found is not None and found.group(1) not in ours and found.group(2) == name and not _is_link(path):
            return True
    return False
