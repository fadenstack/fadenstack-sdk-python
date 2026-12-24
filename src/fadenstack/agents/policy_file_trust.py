"""Whether a machine policy file on Windows is IT's (OWASP ASVS 5.0 V13.1: configuration only from a trusted source). .NET:
`Fadenstack.Agents/PolicyFileTrust.cs` (`PolicyFileTrust`). No TypeScript file: a browser reads its policy from managed storage.

Every user may create folders and files in `%ProgramData%`, and the creator owns them. Where IT has deployed no policy, another
user of the computer (a shared PC, a terminal server) could write an app's `policy.json` there and send everybody's agent to a
server of theirs, or switch their own AI off. So `MachinePolicy.load` reads the file only when:

- the file is owned by SYSTEM, the Administrators or TrustedInstaller, and nobody else may write, delete or re-permission it;
- each folder from the file up to `%ProgramData%` is owned by one of them, and nobody else may delete in it or re-permission it
  (creating files in it is what Windows lets every user do there; an existing file owned by IT stays IT's).

A deployment by an administrator, by Intune or by a group policy (as SYSTEM) passes. The desktop agent's check, shared (security
review of 17 Nov 2026). `check` is for Windows (elsewhere it raises `NotImplementedError`).

On macOS and Linux `check_posix` asks the same of the file's owner and mode bits: the file and each folder above it, up to `/`,
are owned by root, and neither their group nor others may write them; for a link, the folders of the path as given and of the
real path. `/etc`, `/Library/Application Support` and `/Library/Managed Preferences` (an MDM profile) pass as they come. .NET:
not yet (its owner check off Windows is open).

The owner and the allow entries are read with `GetNamedSecurityInfoW` (advapi32) through `ctypes`, as .NET reads them with
`GetAccessControl`; `judge` works on what was read (`FileSecurity`), so it is tested without a file.

PARITY: a file or folder whose security descriptor has no access list at all (a NULL DACL, which gives everybody full control) is
judged "can be changed by S-1-1-0" (Everyone) here; .NET's `GetAccessRules` finds no entry and so trusts it. Listed in the
hand-over.
"""

from __future__ import annotations

import os
import struct
import sys
from dataclasses import dataclass
from typing import Final

__all__ = [
    "AccessRule",
    "FileSecurity",
    "check",
    "check_folders",
    "check_posix",
    "check_posix_folders",
    "common_application_data",
    "judge",
    "judge_posix",
    "read_security",
    "sid_text",
]

# FileSystemRights (the bits of an access mask on a file or folder).
_WRITE_DATA: Final = 0x2
_APPEND_DATA: Final = 0x4
_DELETE_SUBDIRECTORIES_AND_FILES: Final = 0x40
_DELETE: Final = 0x10000
_CHANGE_PERMISSIONS: Final = 0x40000
_TAKE_OWNERSHIP: Final = 0x80000
_GENERIC_ALL: Final = 0x10000000
_GENERIC_WRITE: Final = 0x40000000

_FILE_WRITES: Final = _WRITE_DATA | _APPEND_DATA | _DELETE | _CHANGE_PERMISSIONS | _TAKE_OWNERSHIP
_FOLDER_WRITES: Final = _DELETE_SUBDIRECTORIES_AND_FILES | _DELETE | _CHANGE_PERMISSIONS | _TAKE_OWNERSHIP

_LOCAL_SYSTEM: Final = "S-1-5-18"
_BUILTIN_ADMINISTRATORS: Final = "S-1-5-32-544"
_TRUSTED_INSTALLER: Final = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
_CREATOR_OWNER: Final = "S-1-3-0"
_OWNER_RIGHTS: Final = "S-1-3-4"
_EVERYONE: Final = "S-1-1-0"

_ACCESS_ALLOWED: Final = (0, 9)  # ACCESS_ALLOWED_ACE_TYPE, ACCESS_ALLOWED_CALLBACK_ACE_TYPE
_ACCESS_DENIED: Final = (1, 10)
_INHERIT_ONLY_ACE: Final = 0x08


@dataclass(frozen=True, slots=True)
class AccessRule:
    """One entry of a security descriptor's access list, as `judge` needs it. .NET: `FileSystemAccessRule`."""

    sid: str
    """Who it is for, as a SID in text form (`S-1-5-32-544`). .NET: `IdentityReference`."""
    rights: int
    """The access mask. .NET: `FileSystemRights`."""
    allow: bool = True
    """False for a deny entry, which takes away. .NET: `AccessControlType`."""
    inherit_only: bool = False
    """The entry is for what is created inside, not for this object. .NET: `PropagationFlags.InheritOnly`."""


@dataclass(frozen=True, slots=True)
class FileSecurity:
    """The owner and the access list of a file or a folder. .NET: `FileSystemSecurity`."""

    owner: str | None
    """The owner's SID in text form; None when there is none."""
    rules: tuple[AccessRule, ...] = ()
    """The access list."""
    has_access_list: bool = True
    """False when the object has no access list at all (a NULL DACL: everybody has full control); see the module docstring."""


def _is_administration(sid: str) -> bool:
    return sid in (_LOCAL_SYSTEM, _BUILTIN_ADMINISTRATORS, _TRUSTED_INSTALLER)


def _is_owner_placeholder(sid: str) -> bool:
    """CREATOR OWNER and OWNER RIGHTS stand for the owner, who is checked first."""
    return sid in (_CREATOR_OWNER, _OWNER_RIGHTS)


def judge(name: str, security: FileSecurity, *, is_file: bool) -> str | None:
    """Why the object at `name` is not IT's, by its owner and the rights its allow entries grant to others; None when it is.
    .NET: `Judge`."""
    if security.owner is None or not _is_administration(security.owner):
        return f"{name} is not owned by SYSTEM or the Administrators"
    writes = _FILE_WRITES if is_file else _FOLDER_WRITES
    if not security.has_access_list:
        return f"{name} can be changed by {_EVERYONE}"
    for rule in security.rules:
        if not rule.allow or rule.inherit_only:
            continue  # a deny takes away; an inherit-only entry is for what is created inside, not for this object
        if _is_administration(rule.sid) or _is_owner_placeholder(rule.sid):
            continue
        rights = rule.rights
        if (rights & writes) != 0 or (rights & _GENERIC_ALL) != 0 or (is_file and (rights & _GENERIC_WRITE) != 0):
            return f"{name} can be changed by {rule.sid}"
    return None


def _trim(path: str) -> str:
    """The path without a closing separator; `C:\\` stays."""
    return path.rstrip("\\/") if len(path) > 3 else path


def check(file: str | os.PathLike[str], root: str | os.PathLike[str]) -> str | None:
    """Why `file` is not IT's, or None when it is: the file, and each folder above it up to (not including) `root`; a file outside
    `root` is judged with its own folder only. Raises `ValueError` for an empty `file` or `root`, `OSError` when the security
    cannot be read, `NotImplementedError` off Windows. .NET: `Check`."""
    file_text = os.fspath(file)
    root_text = os.fspath(root)
    if not file_text.strip():
        raise ValueError("A policy file is needed.")
    if not root_text.strip():
        raise ValueError("A root folder is needed.")
    if sys.platform != "win32":
        raise NotImplementedError("The policy file trust check is for Windows.")
    full_file = os.path.abspath(file_text)
    why = judge(full_file, read_security(full_file), is_file=True)
    if why is not None:
        return why
    return check_folders(full_file, root_text)


def check_folders(file: str | os.PathLike[str], root: str | os.PathLike[str]) -> str | None:
    """Why the folders above `file` are not IT's, or None when they are: each folder up to (not including) `root`, as `check`
    judges them, without the file. For a file that is there but cannot be read, whose own owner and permissions may not be
    readable either: in IT's folders it is IT's lock. Raises as `check` does. .NET: `CheckFolders`."""
    file_text = os.fspath(file)
    root_text = os.fspath(root)
    if not file_text.strip():
        raise ValueError("A policy file is needed.")
    if not root_text.strip():
        raise ValueError("A root folder is needed.")
    if sys.platform != "win32":
        raise NotImplementedError("The policy file trust check is for Windows.")
    full_file = os.path.abspath(file_text)
    top = _trim(os.path.abspath(root_text)).casefold()
    folder = os.path.dirname(full_file)
    while folder:
        full = _trim(folder)
        if full.casefold() == top:
            break
        bad = judge(full, read_security(full), is_file=False)
        if bad is not None:
            return bad
        if not full.casefold().startswith(top + os.sep):
            break  # not below the root: the file and its own folder are what can be judged
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    return None


_GROUP_OR_OTHERS_WRITE: Final = 0o022
_LINK: Final = 0o120000
_TYPE: Final = 0o170000


def judge_posix(name: str, owner: int, mode: int) -> str | None:
    """Why the object at `name` is not IT's on macOS or Linux, by its owner (uid) and mode bits; None when it is: root owns it,
    and neither its group nor others may write it. A link's own mode bits say nothing (Linux gives every link 0777), so a link
    is judged by its owner only."""
    if owner != 0:
        return f"{name}: owned by uid {owner}, not by root"
    if mode & _TYPE != _LINK and mode & _GROUP_OR_OTHERS_WRITE:
        return f"{name}: its group or others may write it"
    return None


def check_posix(file: str | os.PathLike[str]) -> str | None:
    """macOS and Linux: why `file` is not IT's, or None when it is: the file, and each folder above it up to `/` (of the path
    as given and of the real path), as `judge_posix` judges them. Raises `ValueError` for an empty `file`, `OSError` when one
    cannot be read, `NotImplementedError` on Windows."""
    full_file = _posix_path(file)
    real = os.path.realpath(full_file)
    status = os.stat(real)
    why = judge_posix(real, status.st_uid, status.st_mode)
    if why is not None:
        return why
    return check_posix_folders(full_file)


def check_posix_folders(file: str | os.PathLike[str]) -> str | None:
    """macOS and Linux: why the folders above `file` are not IT's, or None when they are, as `check_posix` judges them, without
    the file. For a file that is there but cannot be read: in IT's folders it is IT's lock. Raises as `check_posix` does."""
    full_file = _posix_path(file)
    # The path as given, with each link judged as itself (lstat), and the real path, with each folder as it is.
    for start, look in ((os.path.dirname(full_file), os.lstat), (os.path.dirname(os.path.realpath(full_file)), os.stat)):
        folder = start
        while True:
            status = look(folder)
            why = judge_posix(folder, status.st_uid, status.st_mode)
            if why is not None:
                return why
            parent = os.path.dirname(folder)
            if parent == folder:
                break
            folder = parent
    return None


def _posix_path(file: str | os.PathLike[str]) -> str:
    text = os.fspath(file)
    if not text.strip():
        raise ValueError("A policy file is needed.")
    if sys.platform == "win32":
        raise NotImplementedError("This policy file trust check is for macOS and Linux.")
    return os.path.abspath(text)


def sid_text(sid: bytes) -> str:
    """A SID's bytes as its text form: `S-1-5-32-544`."""
    revision, count = sid[0], sid[1]
    authority = int.from_bytes(sid[2:8], "big")
    parts = struct.unpack_from(f"<{count}I", sid, 8)
    return "S-" + "-".join(str(part) for part in (revision, authority, *parts))


def common_application_data() -> str:
    """`%ProgramData%`, as the OS names it. .NET: `Environment.GetFolderPath(SpecialFolder.CommonApplicationData)`."""
    if sys.platform != "win32":
        raise NotImplementedError("%ProgramData% is a Windows folder.")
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

    value = UUID("62AB5D82-FDC1-4DC3-A9DD-070D1D495D97")  # FOLDERID_ProgramData
    guid = Guid(value.time_low, value.time_mid, value.time_hi_version, (ctypes.c_ubyte * 8)(*value.bytes[8:]))
    result = ctypes.c_wchar_p()
    function = ctypes.WinDLL("shell32").SHGetKnownFolderPath
    function.argtypes = (ctypes.POINTER(Guid), wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p))
    function.restype = ctypes.c_long
    try:
        if function(ctypes.byref(guid), 0, None, ctypes.byref(result)) != 0 or result.value is None:
            return os.environ.get("PROGRAMDATA", "C:\\ProgramData")
        return result.value
    finally:
        ctypes.WinDLL("ole32").CoTaskMemFree(result)


def read_security(path: str) -> FileSecurity:
    """The owner and the access list of a file or folder (Windows): `GetNamedSecurityInfoW` with the owner and the DACL. Raises
    `OSError` when they cannot be read. .NET: `GetAccessControl(AccessControlSections.Owner | AccessControlSections.Access)`."""
    if sys.platform != "win32":
        raise NotImplementedError("Security descriptors are read on Windows.")
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    function = advapi32.GetNamedSecurityInfoW
    function.argtypes = (
        wintypes.LPCWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    )
    function.restype = wintypes.DWORD
    free = kernel32.LocalFree
    free.argtypes = (ctypes.c_void_p,)
    free.restype = ctypes.c_void_p
    owner = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    descriptor = ctypes.c_void_p()
    file_object, owner_information, dacl_information = (
        1,
        0x1,
        0x4,
    )  # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION, DACL_SECURITY_INFORMATION
    status = function(
        path,
        file_object,
        owner_information | dacl_information,
        ctypes.byref(owner),
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(descriptor),
    )
    if status != 0:
        raise OSError(None, "The owner and permissions could not be read.", None, status)
    try:
        owner_sid: str | None = None
        if owner.value:
            count = ctypes.string_at(owner.value + 1, 1)[0]
            owner_sid = sid_text(ctypes.string_at(owner.value, 8 + 4 * count))
        if not dacl.value:
            return FileSecurity(owner_sid, (), has_access_list=False)
        header = ctypes.string_at(dacl.value, 8)
        _revision, _padding, size, ace_count, _padding2 = struct.unpack("<BBHHH", header)
        acl = ctypes.string_at(dacl.value, size)
        rules: list[AccessRule] = []
        offset = 8
        for _ in range(ace_count):
            ace_type, flags, ace_size = struct.unpack_from("<BBH", acl, offset)
            if ace_type in _ACCESS_ALLOWED or ace_type in _ACCESS_DENIED:
                (mask,) = struct.unpack_from("<I", acl, offset + 4)
                sid_count = acl[offset + 9]
                sid = acl[offset + 8 : offset + 8 + 8 + 4 * sid_count]
                rules.append(
                    AccessRule(
                        sid_text(sid), mask, allow=ace_type in _ACCESS_ALLOWED, inherit_only=bool(flags & _INHERIT_ONLY_ACE)
                    )
                )
            offset += ace_size
        return FileSecurity(owner_sid, tuple(rules))
    finally:
        free(descriptor)
