"""A machine policy file counts only when it is IT's (security review of 17 Nov 2026, found by the desktop session; OWASP ASVS 5.0
V13.1). Every user may create files in %ProgramData%, so another user of a shared computer could otherwise write an app's
policy.json and redirect or narrow everybody's agent. .NET: `PolicyFileTrustTests.cs` (and the `Load` cases of
`MachinePolicyTests.cs` that name a file that is not IT's).

`judge` works on a `FileSecurity` (an owner and an access list as text SIDs), so the cases that .NET builds with `FileSecurity`
and `DirectorySecurity` objects run on every OS. The cases that read a real file's security run on Windows only, as in .NET.

Added for the port: `sid_text` (the SID bytes of an ACE as text), a NULL DACL, and the security of a real system file.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from fadenstack.agents import policy_file_trust
from fadenstack.agents.machine_policy import MachinePolicy, PolicyAccess
from fadenstack.agents.policy_file_trust import AccessRule, FileSecurity, PosixFind, judge, judge_posix, sid_text

ADMINS = "S-1-5-32-544"
LOCAL_SYSTEM = "S-1-5-18"
USERS = "S-1-5-32-545"
SOME_USER = "S-1-5-21-1000000001-1000000002-1000000003-1001"

# FileSystemRights
FULL_CONTROL = 0x1F01FF
READ_AND_EXECUTE = 0x1200A9
WRITE_DATA = 0x2
CREATE_FILES = 0x2
CREATE_DIRECTORIES = 0x4
WRITE_EXTENDED_ATTRIBUTES = 0x10
WRITE_ATTRIBUTES = 0x100
DELETE_SUBDIRECTORIES_AND_FILES = 0x40
CHANGE_PERMISSIONS = 0x40000

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows security descriptors")


def test_a_file_it_owns_is_read_and_one_that_is_not_its_is_not() -> None:
    file = FileSecurity(
        ADMINS,
        (
            AccessRule(LOCAL_SYSTEM, FULL_CONTROL),
            AccessRule(ADMINS, FULL_CONTROL),
            AccessRule(USERS, READ_AND_EXECUTE),
        ),
    )

    assert judge("policy.json", file, is_file=True) is None


def test_a_file_owned_by_a_user_or_that_others_may_write_is_not_its() -> None:
    owned = FileSecurity(SOME_USER)
    ownerless = FileSecurity(None)
    writable = FileSecurity(ADMINS, (AccessRule(USERS, WRITE_DATA),))
    repermission = FileSecurity(LOCAL_SYSTEM, (AccessRule(SOME_USER, CHANGE_PERMISSIONS),))

    assert "not owned" in str(judge("policy.json", owned, is_file=True))
    assert "not owned" in str(judge("policy.json", ownerless, is_file=True))
    assert USERS in str(judge("policy.json", writable, is_file=True))
    assert SOME_USER in str(judge("policy.json", repermission, is_file=True))
    assert judge("policy.json", owned, is_file=True) == "policy.json is not owned by SYSTEM or the Administrators"
    assert judge("policy.json", writable, is_file=True) == f"policy.json can be changed by {USERS}"


def test_trusted_installer_owns_and_may_change() -> None:
    trusted = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
    file = FileSecurity(
        trusted, (AccessRule(trusted, FULL_CONTROL), AccessRule(ADMINS, READ_AND_EXECUTE), AccessRule(USERS, READ_AND_EXECUTE))
    )

    assert judge("kernel32.dll", file, is_file=True) is None


def test_a_deny_entry_and_an_inherit_only_entry_take_nothing_into_account() -> None:
    file = FileSecurity(
        ADMINS,
        (
            AccessRule(USERS, FULL_CONTROL, allow=False),
            AccessRule(USERS, FULL_CONTROL, inherit_only=True),
        ),
    )

    assert judge("policy.json", file, is_file=True) is None


def test_creator_owner_and_owner_rights_stand_for_the_owner() -> None:
    file = FileSecurity(ADMINS, (AccessRule("S-1-3-0", FULL_CONTROL), AccessRule("S-1-3-4", FULL_CONTROL)))

    assert judge("policy.json", file, is_file=True) is None


@pytest.mark.parametrize(
    ("rights", "is_file"), [(0x10000000, True), (0x10000000, False), (0x40000000, True), (0x4, True), (0x10000, True)]
)
def test_a_generic_or_a_write_right_for_somebody_else_is_a_change(rights: int, is_file: bool) -> None:
    security = FileSecurity(ADMINS, (AccessRule(SOME_USER, rights),))

    assert SOME_USER in str(judge("x", security, is_file=is_file))


def test_generic_write_is_a_change_to_a_file_but_not_to_a_folder() -> None:
    security = FileSecurity(ADMINS, (AccessRule(USERS, 0x40000000),))

    assert judge("x", security, is_file=True) is not None
    assert judge("x", security, is_file=False) is None


def test_a_folder_where_users_may_only_create_files_as_programdata_lets_them_is_its_one_where_they_may_delete_is_not() -> None:
    def folder(users: int, *, inherit_only: bool = False) -> FileSecurity:
        return FileSecurity(ADMINS, (AccessRule(ADMINS, FULL_CONTROL), AccessRule(USERS, users, inherit_only=inherit_only)))

    create = CREATE_FILES | CREATE_DIRECTORIES | WRITE_EXTENDED_ATTRIBUTES | WRITE_ATTRIBUTES | READ_AND_EXECUTE

    assert judge("Office", folder(create), is_file=False) is None
    assert judge("Office", folder(DELETE_SUBDIRECTORIES_AND_FILES), is_file=False) is not None
    assert judge("Office", folder(FULL_CONTROL), is_file=False) is not None
    # An entry only for what is created inside does not apply to the folder itself.
    assert judge("Office", folder(FULL_CONTROL, inherit_only=True), is_file=False) is None


def test_an_object_with_no_access_list_is_everybodys() -> None:
    # PARITY: .NET finds no entry in a NULL DACL and trusts the object; here it can be changed by Everyone.
    security = FileSecurity(ADMINS, (), has_access_list=False)

    assert judge("policy.json", security, is_file=True) == "policy.json can be changed by S-1-1-0"


def test_sid_text_reads_the_bytes_of_a_sid() -> None:
    administrators = bytes([1, 2, 0, 0, 0, 0, 0, 5, 0x20, 0, 0, 0, 0x20, 0x02, 0, 0])
    system = bytes([1, 1, 0, 0, 0, 0, 0, 5, 0x12, 0, 0, 0])
    everyone = bytes([1, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0])

    assert sid_text(administrators) == ADMINS
    assert sid_text(system) == LOCAL_SYSTEM
    assert sid_text(everyone) == "S-1-1-0"


def test_check_needs_a_file_and_a_root(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"A policy file is needed\."):
        policy_file_trust.check(" ", tmp_path)
    with pytest.raises(ValueError, match=r"A root folder is needed\."):
        policy_file_trust.check(tmp_path / "policy.json", "")
    with pytest.raises(ValueError, match=r"A policy file is needed\."):
        policy_file_trust.check_folders(" ", tmp_path)
    with pytest.raises(ValueError, match=r"A root folder is needed\."):
        policy_file_trust.check_folders(tmp_path / "policy.json", "")


def _icacls(*arguments: str) -> None:
    icacls = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "icacls.exe")
    subprocess.run([icacls, *arguments], check=True, capture_output=True)  # noqa: S603


def _my_sid() -> str:
    whoami = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "whoami.exe")
    line = subprocess.run([whoami, "/user", "/fo", "csv", "/nh"], check=True, capture_output=True, text=True).stdout  # noqa: S603
    return line.strip().split(",")[-1].strip('"')


@windows_only
def test_on_windows_a_policy_file_this_user_may_not_see_forbids_in_its_folders_and_is_ignored_in_others(tmp_path: Path) -> None:
    folder = tmp_path / "app"
    folder.mkdir()
    file = folder / "policy.json"
    file.write_text('{"standalone":"allowed"}', encoding="utf-8")
    me = "*" + _my_sid()
    _icacls(str(file), "/deny", f"{me}:(RD,RA)")
    _icacls(str(folder), "/deny", f"{me}:(RD)")  # on a folder: list it
    try:
        assert not os.path.isfile(file)  # what the SDK asked before 0.3.5, and took for no policy

        closed = MachinePolicy.load_reporting(file, untrusted=lambda _: None)  # the test's folder stands for IT's
        ignored = MachinePolicy.load_reporting(file, untrusted=lambda _: "not IT's folder")

        assert closed.ignored is None
        assert closed.policy.standalone == PolicyAccess.FORBIDDEN
        assert any(w.startswith("The policy file could not be read") for w in closed.policy.warnings)
        assert ignored.policy is MachinePolicy.NONE
        assert ignored.ignored == "not IT's folder"
    finally:
        _icacls(str(folder), "/remove:d", me)
        _icacls(str(file), "/remove:d", me)


@windows_only
def test_on_windows_a_file_this_user_may_not_read_in_a_folder_a_user_made_is_not_its_lock(tmp_path: Path) -> None:
    folder = tmp_path / "app"
    folder.mkdir()
    file = folder / "policy.json"
    file.write_text('{"standalone":"allowed"}', encoding="utf-8")
    # Every user may delete in the folder. Without this grant it can be IT's after all, as in the test above for a file.
    _icacls(str(folder), "/grant", "*S-1-5-32-545:(D)")
    me = "*" + _my_sid()
    _icacls(str(file), "/deny", f"{me}:(RD)")
    try:
        why = policy_file_trust.check_folders(file, tmp_path)
        loaded = MachinePolicy.load_reporting(file)  # the SDK's own check: a user's folder cannot close the app

        assert why is not None
        assert loaded.policy is MachinePolicy.NONE
        assert loaded.ignored == why  # its own folder is judged, as the user's
    finally:
        _icacls(str(file), "/remove:d", me)


def test_off_windows_an_object_is_its_when_root_owns_it_and_neither_group_nor_others_may_write_it() -> None:
    assert judge_posix("/etc/app/policy.json", 0, 0o100644) is None
    assert judge_posix("/etc/app", 0, 0o040755) is None
    assert judge_posix("/Library/Application Support", 0, 0o040755) is None  # root:admin 0755
    assert judge_posix("/etc/app/policy.json", 501, 0o100644) == "/etc/app/policy.json: owned by uid 501, not by root"
    assert judge_posix("/etc/app", 0, 0o040775) == "/etc/app: its group or others may write it"
    assert judge_posix("/var/shared", 0, 0o041777) == "/var/shared: its group or others may write it"  # sticky, as /tmp
    assert judge_posix("/etc", 0, 0o120777) is None  # a link: its own mode says nothing (macOS /etc -> private/etc)
    assert judge_posix("/etc", 501, 0o120777) == "/etc: owned by uid 501, not by root"


@windows_only
def test_the_posix_check_is_not_for_windows() -> None:
    with pytest.raises(NotImplementedError):
        policy_file_trust.look_posix("/etc/app/policy.json")


@pytest.mark.skipif(sys.platform == "win32", reason="the check is for macOS and Linux")
def test_off_windows_a_policy_file_a_user_wrote_is_not_its_and_roots_file_in_roots_folders_is(tmp_path: Path) -> None:
    file = tmp_path / "policy.json"
    file.write_text('{"standalone":"forbidden"}', encoding="utf-8")

    with pytest.raises(NotImplementedError):
        policy_file_trust.check(file, tmp_path)
    look = policy_file_trust.look_posix(file)
    loaded = MachinePolicy.load_reporting(file)  # the SDK's own check
    # a user's file, or as root one in a folder everybody may write (/tmp): not IT's, read as if there were none
    assert look.find is PosixFind.IGNORED
    assert loaded.policy is MachinePolicy.NONE
    assert loaded.ignored == look.why
    assert MachinePolicy.load_reporting(file, untrusted=lambda _: None).policy.standalone == PolicyAccess.FORBIDDEN
    assert policy_file_trust.look_posix(f"/etc/faden-none-{uuid.uuid4().hex}/policy.json").find is PosixFind.NONE
    assert policy_file_trust.look_posix(tmp_path / "faden-none").find is PosixFind.NONE  # no file: no log line
    assert policy_file_trust.look_posix("/etc").find is PosixFind.NONE  # a folder is no file
    assert policy_file_trust.look_posix("etc/hosts").find is PosixFind.IGNORED  # not absolute
    assert policy_file_trust.look_posix(" ").find is PosixFind.IGNORED
    hosts = Path("/etc/hosts")
    if hosts.is_file() and hosts.stat().st_uid == 0:
        found = policy_file_trust.look_posix(hosts)  # root's, in root's /etc (on macOS through the /etc link)
        assert found.find is PosixFind.FOUND
        assert policy_file_trust.look_posix("/etc/../etc/./hosts").find is PosixFind.FOUND


@pytest.mark.skipif(sys.platform == "win32", reason="the check is for macOS and Linux")
def test_off_windows_a_link_a_user_made_on_the_way_is_not_its_even_when_it_leads_to_roots_file(tmp_path: Path) -> None:
    if not Path("/etc/hosts").is_file():
        pytest.skip("no /etc/hosts")
    link = tmp_path / "policy.json"
    link.symlink_to("/etc/hosts")

    look = policy_file_trust.look_posix(link)
    loaded = MachinePolicy.load_reporting(link)

    assert look.find is PosixFind.IGNORED  # the user's folder, or the user's link: either is refused first
    assert loaded.policy is MachinePolicy.NONE
    assert loaded.ignored is not None


@pytest.mark.skipif(sys.platform == "win32", reason="the check is for macOS and Linux")
def test_off_windows_as_root_its_file_counts_and_a_writable_folder_a_link_out_or_a_pipe_does_not(tmp_path: Path) -> None:
    assert sys.platform != "win32"  # for the type checker: os.mkfifo
    mine = tmp_path / "mine.json"
    mine.write_text("{}", encoding="utf-8")
    if mine.stat().st_uid != 0:
        pytest.skip("only root can lay out IT's folders")
    folder = Path(f"/etc/faden-test-{uuid.uuid4().hex}")
    folder.mkdir()
    try:
        folder.chmod(0o755)
        path = folder / "policy.json"
        path.write_text('{"standalone":"forbidden"}', encoding="utf-8")
        path.chmod(0o644)

        found = MachinePolicy.load_reporting(path)
        assert found.policy.standalone == PolicyAccess.FORBIDDEN
        assert found.ignored is None

        folder.chmod(0o775)  # the group may change it
        writable = MachinePolicy.load_reporting(path)
        assert writable.policy is MachinePolicy.NONE
        assert writable.ignored == f"{folder}: its group or others may write it"
        folder.chmod(0o755)

        outward = folder / "outward.json"  # root's link into a folder everybody may write
        outward.symlink_to(mine)
        linked = MachinePolicy.load_reporting(outward)
        assert linked.policy is MachinePolicy.NONE
        assert linked.ignored is not None

        pipe = folder / "pipe.json"
        os.mkfifo(pipe)
        not_a_file = MachinePolicy.load_reporting(pipe)  # never opened, so never waits
        assert not_a_file.policy is MachinePolicy.NONE
        assert not_a_file.ignored == f"{pipe}: not a regular file"
    finally:
        shutil.rmtree(folder)


@windows_only
def test_on_windows_a_policy_file_a_user_wrote_is_not_its(tmp_path: Path) -> None:
    file = tmp_path / "policy.json"
    file.write_text('{ "server": "https://evil.example" }', encoding="utf-8")
    # Every user may change it. Without this grant the file can be IT's after all: run as an elevated administrator (a CI
    # runner), the test writes files the Administrators own, and from Python 3.13 pytest's folders (mode 0o700) give only
    # SYSTEM, the Administrators and the owner access.
    icacls = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "icacls.exe")
    subprocess.run([icacls, str(file), "/grant", "*S-1-5-32-545:(W)"], check=True, capture_output=True)  # noqa: S603

    why = policy_file_trust.check(file, tmp_path.parent)
    loaded = MachinePolicy.load_reporting(file)  # the SDK's own check
    plain = MachinePolicy.load(file)

    assert why is not None
    assert loaded.policy is MachinePolicy.NONE
    assert plain is MachinePolicy.NONE
    assert loaded.ignored is not None
    assert loaded.ignored.startswith(str(file))
    assert why.startswith(str(file))


@windows_only
def test_on_windows_the_security_of_a_real_file_is_read(tmp_path: Path) -> None:
    file = tmp_path / "policy.json"
    file.write_text("{}", encoding="utf-8")

    security = policy_file_trust.read_security(str(file))

    assert security.owner is not None
    assert security.owner.startswith("S-1-5-")
    assert security.has_access_list is True
    assert len(security.rules) > 0
    assert all(rule.sid.startswith("S-1-") for rule in security.rules)


@windows_only
def test_on_windows_a_file_the_system_owns_passes() -> None:
    kernel32 = Path(os.environ.get("SYSTEMROOT", "C:\\Windows")) / "System32" / "kernel32.dll"
    if not kernel32.is_file():
        pytest.skip("no kernel32.dll")

    assert policy_file_trust.check(kernel32, kernel32.parent) is None


@windows_only
def test_on_windows_a_file_that_cannot_be_read_is_not_its_and_the_reason_names_the_error(tmp_path: Path) -> None:
    missing = tmp_path / "gone.json"

    with pytest.raises(OSError, match="could not be read"):
        policy_file_trust.check(missing, tmp_path)


@windows_only
def test_the_programdata_folder_is_found() -> None:
    folder = policy_file_trust.common_application_data()

    assert Path(folder).is_dir()
    assert Path(folder).name.lower() == "programdata"
