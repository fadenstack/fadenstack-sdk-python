"""Where the SDK keeps things on a device: always in the OS user's own folders, never in a machine-wide one, and personal
content apart per Fadenstack user (`user`). The one place that knows these paths. .NET:
`Fadenstack.Client/Storage/FadenstackPaths.cs` (`FadenstackPaths`, a static class; its members are module functions here).

A Python app and a .NET app on one device use the same folders: `%LOCALAPPDATA%\\Fadenstack` on Windows,
`~/Library/Application Support/Fadenstack` on macOS, the XDG folders on Linux.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import re
import stat
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Final

from fadenstack.client.storage import person_folders
from fadenstack.client.storage.servers import SERVER_KEY_LENGTH, server_key
from fadenstack.secrets import owner_only

__all__ = [
    "GOVERNED_MARKER",
    "SERVER_USER_PREFIX",
    "STANDALONE_USER_ID",
    "Os",
    "Roots",
    "SpecialFolder",
    "TestRootScope",
    "data",
    "data_root",
    "delete_under_data",
    "governed_user_id",
    "log_folder",
    "log_root",
    "logs",
    "resolve",
    "safe_name",
    "server_user_id",
    "set_fallback_root_for_tests",
    "set_root_for_tests",
    "settings_root",
    "use_root_for_tests",
    "user",
    "user_folder",
]

_NAME: Final = "Fadenstack"


class Os(StrEnum):
    """The operating systems whose folders differ. .NET: the internal `Os` enum."""

    WINDOWS = "windows"
    MACOS = "macos"
    UNIX = "unix"


class SpecialFolder(StrEnum):
    """The folders `resolve` asks for. .NET: `Environment.SpecialFolder` (the three the SDK uses)."""

    USER_PROFILE = "user_profile"
    LOCAL_APPLICATION_DATA = "local_application_data"
    APPLICATION_DATA = "application_data"


@dataclass(frozen=True, slots=True)
class Roots:
    """The three roots of one device and user. .NET: `FadenstackPaths.Roots`."""

    data: str
    settings: str
    logs: str


def _current_os() -> Os:
    if sys.platform == "win32":
        return Os.WINDOWS
    if sys.platform == "darwin":
        return Os.MACOS
    return Os.UNIX


def _real_folder(which: SpecialFolder) -> str:
    """The folder the OS names, as .NET's `Environment.GetFolderPath` gives it ("" when there is none)."""
    if sys.platform == "win32":
        known = {
            SpecialFolder.USER_PROFILE: "{5E6C858F-0E22-4760-9AFE-EA3317B67173}",
            SpecialFolder.LOCAL_APPLICATION_DATA: "{F1B32785-6FBA-4FCF-9D55-7B8E7F157091}",
            SpecialFolder.APPLICATION_DATA: "{3EB685DB-65F9-4CF6-A03A-E3EF65729F3D}",
        }[which]
        return _known_folder(known)
    if which is SpecialFolder.USER_PROFILE:
        return str(Path.home())
    return ""


def _known_folder(folder_id: str) -> str:
    if sys.platform != "win32":  # read by the type checker, too: the rest is Windows only
        raise OSError("Windows only")
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415
    from uuid import UUID  # noqa: PLC0415

    class Guid(ctypes.Structure):
        _fields_ = (
            ("Data1", ctypes.c_uint32),
            ("Data2", ctypes.c_uint16),
            ("Data3", ctypes.c_uint16),
            ("Data4", ctypes.c_ubyte * 8),
        )

    value = UUID(folder_id)
    guid = Guid(value.time_low, value.time_mid, value.time_hi_version, (ctypes.c_ubyte * 8)(*value.bytes[8:]))
    result = ctypes.c_wchar_p()
    function = ctypes.WinDLL("shell32").SHGetKnownFolderPath
    function.argtypes = (ctypes.POINTER(Guid), wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p))
    function.restype = ctypes.c_long
    try:
        if function(ctypes.byref(guid), 0, None, ctypes.byref(result)) != 0 or result.value is None:
            return ""
        return result.value
    finally:
        ctypes.WinDLL("ole32").CoTaskMemFree(result)


def _folder(
    folder: Callable[[SpecialFolder], str], which: SpecialFolder, profile: str, join: Callable[..., str], *fallback: str
) -> str:
    path = folder(which)
    return path if path else join(profile, *fallback)


def _xdg(env: Mapping[str, str], variable: str, home: str, *fallback: str) -> str:
    """An XDG base directory: the variable when it is an absolute path (the specification ignores others), else the default
    below home."""
    value = env.get(variable)
    if value and (value[0] == "/" or os.path.isabs(value)):
        return value
    return posixpath.join(home, *fallback)


def resolve(os_: Os, env: Mapping[str, str], folder: Callable[[SpecialFolder], str]) -> Roots:
    """The roots for an OS, given its environment and special folders (the real ones, or a test's). .NET:
    `FadenstackPaths.Resolve(os, env, folder)`.

    PARITY: on Windows the settings root is the local folder too (`%LOCALAPPDATA%\\Fadenstack`, as the data root), not
    Roaming, which is where the .NET SDK keeps it until 0.3.2. The owner decided on 2 December 2026 that .NET moves there;
    Python starts there.
    """
    profile = folder(SpecialFolder.USER_PROFILE)
    if os_ is Os.WINDOWS:
        local = _folder(folder, SpecialFolder.LOCAL_APPLICATION_DATA, profile, ntpath.join, "AppData", "Local")
        data_folder = ntpath.join(local, _NAME)
        return Roots(data_folder, data_folder, ntpath.join(data_folder, "logs"))
    home = env.get("HOME") or profile
    if os_ is Os.MACOS:
        data_folder = posixpath.join(home, "Library", "Application Support", _NAME)
        return Roots(data_folder, data_folder, posixpath.join(home, "Library", "Logs", _NAME))
    return Roots(
        posixpath.join(_xdg(env, "XDG_DATA_HOME", home, ".local", "share"), _NAME),
        posixpath.join(_xdg(env, "XDG_CONFIG_HOME", home, ".config"), _NAME),
        posixpath.join(_xdg(env, "XDG_STATE_HOME", home, ".local", "state"), _NAME, "logs"),
    )


_real: Roots | None = None
_root_for_tests: str | None = None
_fallback_root_for_tests: str | None = None


def _current() -> Roots:
    global _real  # noqa: PLW0603
    root = _root_for_tests or _fallback_root_for_tests
    if root is not None:
        return Roots(os.path.join(root, "data"), os.path.join(root, "settings"), os.path.join(root, "logs"))
    if _real is None:
        _real = resolve(_current_os(), os.environ, _real_folder)
    return _real


def set_root_for_tests(root: str | None) -> None:
    """Points all roots at a folder (`data`, `settings` and `logs` below it), or back at the real ones with None. .NET:
    `FadenstackPaths.RootForTests` (internal)."""
    global _root_for_tests  # noqa: PLW0603
    _root_for_tests = root


def set_fallback_root_for_tests(root: str | None) -> None:
    """What a test suite's start-up sets: the root in force while no test has set one with `set_root_for_tests` (a test that
    sets it and then clears it falls back to this), so no test ever writes into the OS user's own folders. .NET:
    `FadenstackPaths.FallbackRootForTests` (internal)."""
    global _fallback_root_for_tests  # noqa: PLW0603
    _fallback_root_for_tests = root


class TestRootScope:
    """What `use_root_for_tests` returns: a context manager that puts back the roots there were before. .NET: the scope
    `IDisposable`."""

    __test__ = False  # not a pytest class

    def __init__(self, previous: str | None) -> None:
        self._previous = previous
        self._closed = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        set_root_for_tests(self._previous)

    def __enter__(self) -> TestRootScope:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None) -> None:
        self.close()


def use_root_for_tests(folder: str | os.PathLike[str]) -> TestRootScope:
    """For an app's own tests: points every root (`data_root`, `settings_root`, `log_root`) at `data`, `settings` and `logs`
    below `folder` until the returned scope is closed, so a test never writes into the OS user's own folders (the standalone
    language, sessions, approvals, keys, logs). The roots are process-wide: set it once for a test run (a fixture), or keep
    the tests that use it from running beside tests that expect another root. Never for a shipped app: the person's data
    belongs in their own folders. The folder is created when something is written. Raises `ValueError` when the folder is empty
    or not absolute. .NET: `FadenstackPaths.UseRootForTests`."""
    text = os.fspath(folder)
    if not text.strip() or not os.path.isabs(text):
        raise ValueError("An absolute folder is required.")
    scope = TestRootScope(_root_for_tests)
    set_root_for_tests(os.path.abspath(text))
    return scope


def data_root() -> str:
    """Personal data: sessions, approvals, tokens. `%LOCALAPPDATA%\\Fadenstack` on Windows (local, never roamed). .NET:
    `DataRoot`."""
    return _current().data


def settings_root() -> str:
    """Preferences, which hold no personal content. `%LOCALAPPDATA%\\Fadenstack` on Windows too (see `resolve`). .NET:
    `SettingsRoot`."""
    return _current().settings


def log_root() -> str:
    """Logs; `data_root()\\logs` on Windows. .NET: `LogRoot`."""
    return _current().logs


def data(*parts: str) -> str:
    """A folder under `data_root()`, created, readable by its owner only (Unix). .NET: `Data`."""
    return _ensure(data_root(), parts)


def user(user_id: str, *parts: str) -> str:
    """A folder of one user's own content (`data_root()/users/<user>/...`), created, owner only. The first time in a process for
    a person it gets their folder ready (`person_folders.prepare`): one folder per exact id, and a folder two ids may share is set
    aside unopened. A server's person (`server_user_id`) gets the folder of that server: see `user_segment`. .NET: `User`."""
    root = data_root()
    server = _split_server_user_id(user_id)
    if server is None:
        person_folders.prepare(root, user_id, user_segment(user_id), legacy_user_segment(user_id), is_plain_id(user_id))
    else:
        key, raw = server
        governed = governed_user_id(raw)
        person_folders.prepare_server_person(
            root,
            user_id,
            governed_id=governed,
            key=key,
            new=_server_segment(key, raw),
            earlier=_segment(governed),
            legacy_segment=legacy_user_segment(governed),
            plain=is_plain_id(governed),
        )
    return _ensure(root, ("users", user_segment(user_id), *parts))


def logs(user_id: str | None) -> str:
    """The log folder, or one user's below it; created, owner only. .NET: `Logs`."""
    return _ensure(log_root(), () if user_id is None else (user_segment(user_id),))


def log_folder(folder: str | os.PathLike[str]) -> str:
    """A log folder a host chose: `log_root()` itself or a folder below it, created, owner only. Anywhere else is refused
    (`ValueError`) -- logs stay in the OS user's own folder, never in a machine-wide one. .NET: `LogFolder`."""
    full = os.path.abspath(folder)
    root = os.path.abspath(log_root())
    if not _is_within(root, full):
        raise ValueError(f"A log folder must lie under the user's log root ({root}).")
    _own(root)
    _own(full)
    return full


def user_folder(user_id: str) -> str:
    """One user's folder (`data_root()/users/<user>`), not created. Public: an app asks here, not by its own copy of the rule.
    .NET: `UserFolder` (public)."""
    return os.path.join(data_root(), "users", user_segment(user_id))


STANDALONE_USER_ID: Final = "standalone"
"""The user id of standalone mode, the person's own AI: its folder is `users/standalone/`, no governed person's. .NET:
`StandaloneUserId`."""

GOVERNED_MARKER: Final = "governed:"
"""What `governed_user_id` puts in front of a user id a server chose that would share the standalone folder. .NET:
`GovernedMarker`."""


SERVER_USER_PREFIX: Final = "s."
"""What `server_user_id` puts in front of a server's user id, with the server's key and a dot."""

_SERVER_USER_ID: Final = re.compile(rf"s\.([0-9a-f]{{{SERVER_KEY_LENGTH}}})\.(.+)", re.DOTALL)


def server_user_id(server: str, user_id: str) -> str:
    """The id the SDK keeps for a person a server signed in (`AgentPrincipal.user_id`): `s.<key>.<user id>`, with the key of the
    server's address, `server_url` (`servers.server_key`), and the user id exactly as the server gave it. Two servers that give
    the same user id get two ids, and so two folders (OWASP ASVS 5.0 V8.2.2). Raises `ValueError` for an address that is not an
    http or https URL. The id stays on the device: what goes to a server is its own user id. .NET:
    `FadenstackPaths.ServerUserId`."""
    return f"{SERVER_USER_PREFIX}{server_key(server)}.{user_id}"


def _split_server_user_id(user_id: str) -> tuple[str, str] | None:
    """The key and the server's own user id of a `server_user_id`; None for any other id."""
    match = _SERVER_USER_ID.fullmatch(user_id)
    return None if match is None else (match.group(1), match.group(2))


def governed_user_id(user_id: str) -> str:
    """The user id of a person a governed server named, as the SDK keeps it. The standalone folder is `users/standalone/`; a
    server that names a user `standalone` (any case: Windows and macOS do not tell them apart) would get it and the person's
    own AI's chats, keys and skills with it, and could delete them with "Remove my data". Such an id gets `GOVERNED_MARKER` in
    front, so its folder is `users/governed.standalone/` (see `user_folder`). So does an id that already starts with the marker:
    a server id that is literally `governed:standalone` would otherwise get that same folder; it gets
    `users/governed.governed_standalone/`. Any other id stays as it is. .NET: `GovernedUserId`."""
    if safe_name(user_id).casefold() == STANDALONE_USER_ID or user_id.startswith(GOVERNED_MARKER):
        return GOVERNED_MARKER + user_id
    return user_id


_PLAIN_ID_MAX_LENGTH: Final = 64


def is_plain_id(user_id: str) -> bool:
    """Whether an id is plain: 1 to 64 characters, only `a-z`, `0-9`, `-` and `_`, and `safe_name` leaves it as it is (so a
    device name such as `con` is not plain). A plain id is its own folder name. A server's ids are lowercase UUIDs, so they are
    plain, and so is `standalone`. .NET: `IsPlainId` (internal)."""
    return person_folders.matches_plain_characters(user_id) and safe_name(user_id) == user_id


def _hashed_or_plain(identifier: str) -> str:
    if is_plain_id(identifier):
        return identifier
    tail = safe_name(identifier)[:_PLAIN_ID_MAX_LENGTH]
    if tail.endswith(" "):
        tail = tail[:-1] + "_"
    return "h." + person_folders.sha256_hex(identifier)[:20] + "." + tail


def user_segment(user_id: str) -> str:
    """The folder name of a user below `users/`. For a server's person (`server_user_id`): `s.<key>.` and the rule below
    applied to the server's user id, unless the person's earlier folder (the rule below applied to `governed_user_id` of that
    id) holds only app records that name this server: then that folder, kept in place (decided once per process,
    `person_folders.server_folder`).

    For any other id: a plain id (`is_plain_id`) is its own name. Any other id gets `h.`, the first 20 lowercase hex characters
    of the SHA-256 of the id exactly as given (UTF-8), a dot, and its `safe_name` cut to 64 characters (a space left at the end
    becomes `_`): one folder per exact id, so ids that differ only in letter case, or in a dot against an underscore, never
    share one. An id that starts with `GOVERNED_MARKER` gets `governed.` and the same rule applied to the rest. No plain id has
    a dot, so no name here equals another id's. .NET: `UserSegment` (internal)."""
    server = _split_server_user_id(user_id)
    if server is not None:
        key, raw = server
        users = os.path.join(data_root(), "users")
        governed = governed_user_id(raw)
        return person_folders.server_folder(
            users, _server_segment(key, raw), _segment(governed), key, person_folders.sha256_hex(governed), earlier_id=governed
        )
    return _segment(user_id)


def other_address_left(user_id: str) -> bool:
    """Whether data of the server person `user_id` (`server_user_id`) for another address of a server is still on this device
    (`person_folders.other_address_left`); False for any other id. .NET: `PersonFolderPreparer.OtherAddressLeft`."""
    server = _split_server_user_id(user_id)
    if server is None:
        return False
    key, raw = server
    governed = governed_user_id(raw)
    return person_folders.other_address_left(
        os.path.join(data_root(), "users"),
        key=key,
        new=_server_segment(key, raw),
        earlier=_segment(governed),
        owner=person_folders.sha256_hex(governed),
    )


def _server_segment(key: str, raw: str) -> str:
    """The folder name of a server's person: `s.<key>.` and the plain or hashed name of the server's user id."""
    return f"{SERVER_USER_PREFIX}{key}.{_hashed_or_plain(raw)}"


def _segment(user_id: str) -> str:
    if user_id.startswith(GOVERNED_MARKER):
        return "governed." + _hashed_or_plain(user_id[len(GOVERNED_MARKER) :])
    return _hashed_or_plain(user_id)


def legacy_user_segment(user_id: str) -> str:
    """The folder name an earlier SDK gave a user: the safe name (`governed.` and the safe name of the rest for a governed id).
    Not one-to-one; used only to find a folder two ids may share. .NET: `LegacyUserSegment` (internal)."""
    if user_id.startswith(GOVERNED_MARKER):
        return "governed." + safe_name(user_id[len(GOVERNED_MARKER) :])
    return safe_name(user_id)


_REPARSE_POINT: Final = 0x400
"""FILE_ATTRIBUTE_REPARSE_POINT: a junction, a symbolic link or another reparse point on Windows."""


def delete_under_data(folder: str | os.PathLike[str]) -> bool:
    """Deletes a folder with all it holds, if it exists; True when it did. Only a folder strictly below `data_root()` is
    deleted -- anything else, the root itself included, is refused (`ValueError`). Each folder is listed exactly and no link is
    ever followed: a symbolic link or, on Windows, any reparse point (a junction too) goes as itself, never what it leads to.
    So is `folder` when it is one (OWASP ASVS 5.0 V5.3.2). .NET: `DeleteUnderData` (internal)."""
    full = os.path.abspath(folder)
    root = os.path.abspath(data_root())
    if not _is_within(root, full) or _same(root.rstrip(os.sep), full.rstrip(os.sep)):
        raise ValueError(f"Only a folder below the data root ({root}) can be deleted.")
    if _is_link(full):
        if not os.path.isdir(full):
            return False  # a link to a file, or to nothing: not a folder of the person's
        _remove_link(full)
        return True
    if not os.path.isdir(full):
        return False
    _remove_tree(full)
    return True


def _is_link(path: str) -> bool:
    """A symbolic link, or on Windows any reparse point (a junction too); False when there is nothing there."""
    try:
        status = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(status.st_mode) or bool(getattr(status, "st_file_attributes", 0) & _REPARSE_POINT)


def _remove_link(path: str) -> None:
    """Removes a link itself: on Windows `RemoveDirectory` takes a junction or a link to a folder, not what it leads to;
    elsewhere unlink does."""
    if sys.platform == "win32" and os.path.isdir(path):
        os.rmdir(path)
    else:
        os.remove(path)


def _remove_tree(folder: str) -> None:
    """Removes `folder` and all below it, deepest first, without recursion: each folder is listed exactly (`os.scandir`), a
    link in it goes as itself, a folder in it is listed in turn, and the rest are files. Raises `OSError` for what cannot go."""
    pending: list[tuple[str, bool]] = [(folder, False)]
    while pending:
        current, listed = pending.pop()
        if listed:
            os.rmdir(current)
            continue
        pending.append((current, True))
        with os.scandir(current) as scanned:
            entries = [entry.path for entry in scanned]
        for path in entries:
            if _is_link(path):
                _remove_link(path)
            elif os.path.isdir(path):
                pending.append((path, False))
            else:
                os.remove(path)


def _fold(path: str) -> str:
    return path.casefold() if sys.platform == "win32" else path


def _same(first: str, second: str) -> bool:
    return _fold(first) == _fold(second)


def _is_within(root: str, full: str) -> bool:
    """Whether `full` is `root` or lies below it (both full paths)."""
    return _fold(full.rstrip(os.sep) + os.sep).startswith(_fold(root.rstrip(os.sep) + os.sep))


_NOT_IN_NAMES: Final = '\\/:*?"<>|'
"""The characters Windows refuses in a file or folder name, refused on every OS."""

_DEVICE_NAMES: Final = frozenset(
    ["CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(1, 10)), *(f"LPT{n}" for n in range(1, 10))]
)
"""Windows' device names, which no file or folder may have (any case)."""


def safe_name(name: str) -> str:
    """A name that is safe as one file or folder name, and the same on every OS: control characters, the characters Windows
    refuses in a name (`\\ / : * ? " < > |`) and dots become underscores, whatever OS this runs on. A trailing space, which
    Windows drops, becomes an underscore, and a Windows device name (`CON`, `NUL`, `COM1`...) gets one in front. So a person's
    folders have the same names on Windows, macOS and Linux. .NET: `SafeName`."""
    safe = "".join("_" if c < " " or c == "." or c in _NOT_IN_NAMES else c for c in name)
    if len(safe) == 0:
        return "_"
    if safe[-1] == " ":
        safe = safe[:-1] + "_"
    return "_" + safe if safe.upper() in _DEVICE_NAMES else safe


def _ensure(root: str, parts: tuple[str, ...]) -> str:
    path = root
    _own(path)
    for part in parts:
        path = os.path.join(path, part)
        _own(path)
    return path


def _own(directory: str) -> None:
    os.makedirs(directory, exist_ok=True)
    owner_only(directory, directory=True)
