"""An app's own folders in a person's folder (sdk 0.3.1-rc.4; the desktop session's Ask 3): the browser lane keeps a person's
browser profile, with their site sign-ins, in `users/<id>/desktop-browser`. "Remove my data" takes it as this app's part, for
the identity in use and each ticked one, after the app had the chance to stop its browser; a folder another app names too stays;
a link is never followed; a folder in use leaves only itself (GDPR Art. 17; OWASP ASVS 5.0 V14). .NET: `PersonFoldersTests.cs`.

Not yet ported: the .NET cases that run an agent and its data rights
(`The_apps_record_names_its_folders_at_every_start_and_PersonFolder_gives_the_identitys_path`,
`This_apps_removal_takes_its_folder_and_leaves_what_the_other_app_uses`,
`A_folder_another_apps_record_names_too_stays_with_this_apps_removal`,
`A_ticked_identity_loses_the_folder_its_record_names_and_the_one_the_app_declares_now`,
`The_hook_runs_before_anything_goes_and_hears_the_scope_and_the_ticked_identities`,
`When_the_hook_throws_nothing_is_removed_and_the_caller_gets_the_exception`,
`A_cancelled_removal_removes_nothing_and_ends_in_the_cancellation`,
`The_export_never_carries_an_apps_folder_and_its_README_names_it`,
`A_folder_the_app_marks_for_the_export_goes_in_as_its_files_and_the_profile_still_never_does`, and the builder's check in
`A_name_too_long_a_repeat_or_too_many_names_are_refused`) need `AgentBuilder.use_person_folders`, the apps' records
(`MyDataApps`) and the removal and export of "My Data", which are ported apart. What they check of this module, the names, the
removal of one folder, of a link, of a folder in use, and the removal of a whole person folder, is tested here directly.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents import person_folders
from fadenstack.agents.person_folders import Removal
from fadenstack.client.storage import paths

BROWSER = "desktop-browser"


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def _user(user: str, *parts: str) -> Path:
    return Path(paths.user_folder(user), *parts)


def _profile(user: str, name: str = BROWSER) -> Path:
    """A browser profile in a person's folder: a cookie file and a nested folder."""
    folder = _user(user, name, "Default")
    folder.mkdir(parents=True)
    (folder / "Cookies").write_text("site sign-ins", encoding="utf-8")
    return _user(user, name)


def _link(link: Path, target: Path) -> None:
    """A junction on Windows (mklink /J, no rights needed), a symbolic link elsewhere."""
    if sys.platform == "win32":
        done = subprocess.run(  # noqa: S603
            ["cmd.exe", "/c", "mklink", "/J", str(link), str(target)],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr
    else:
        link.symlink_to(target, target_is_directory=True)


# ---- the names ---------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["desktop-browser", "Office_cache-2", "a"])
def test_a_single_name_of_the_allowed_letters_may_be_a_person_folder(name: str) -> None:
    assert person_folders.check([name]) == (name,)


@pytest.mark.parametrize(
    "name",
    [
        "",
        "..",
        ".",
        "a/b",
        "a" + chr(92) + "b",
        "c:x",
        "profile.old",
        "two words",
        "CON",
        "nul",
        "sessions",
        "Approvals",
        "KEYS",
        "apps",
        "mcp",
        "provenance",
        "users",
    ],
)
def test_a_path_a_dot_a_device_name_or_one_of_the_sdks_own_folders_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="cannot be a person folder"):
        person_folders.check([name])


def test_the_refusal_is_worded_as_net_words_it() -> None:
    with pytest.raises(ValueError, match=r".") as refused:
        person_folders.check(["two words"])
    assert str(refused.value) == (
        "'two words' cannot be a person folder: use 1 to 64 of A-Z, a-z, 0-9, '_' and '-', "
        "and none of the SDK's own folder names."
    )
    with pytest.raises(ValueError, match=r".") as twice:
        person_folders.check(["desktop-browser", "Desktop-Browser"])
    assert str(twice.value) == "'Desktop-Browser' is named twice."
    with pytest.raises(ValueError, match=r".") as many:
        person_folders.check(f"f{i}" for i in range(17))
    assert str(many.value) == "An app declares at most 16 person folders."


def test_a_name_too_long_a_repeat_or_too_many_names_are_refused() -> None:
    with pytest.raises(ValueError, match="cannot be a person folder"):
        person_folders.check(["a" * 65])
    assert person_folders.check(["a" * 64]) == ("a" * 64,)
    with pytest.raises(ValueError, match="named twice"):
        person_folders.check(["desktop-browser", "Desktop-Browser"])
    with pytest.raises(ValueError, match="at most 16"):
        person_folders.check(f"f{i}" for i in range(17))
    assert len(person_folders.check(f"f{i}" for i in range(16))) == 16
    with pytest.raises(ValueError, match="cannot be a person folder"):
        person_folders.check(["../x"])


def test_a_name_that_ends_in_a_line_break_is_refused() -> None:
    assert person_folders.is_valid("abc") is True
    assert person_folders.is_valid("abc\n") is False
    assert person_folders.is_valid(None) is False


def test_valid_keeps_the_valid_names_without_repeats() -> None:
    assert person_folders.valid(["Browser", "sessions", "browser", "a b", "x"]) == ["Browser", "x"]
    assert person_folders.valid(None) == []


# ---- the removal -------------------------------------------------------------------------------------------------------------


def test_remove_takes_a_folder_with_all_it_holds_and_counts_it() -> None:
    _profile("u-1")
    _profile("u-1", "desktop-cache")

    removal = person_folders.remove(paths.user_folder("u-1"), [BROWSER, "sessions", "not-there"])

    assert removal == Removal(removed=1, left=0)
    assert not _user("u-1", BROWSER).exists()
    assert _user("u-1", "desktop-cache", "Default", "Cookies").is_file()


def test_remove_ignores_a_name_that_may_not_be_a_folder() -> None:
    sessions = _user("u-1", "sessions")
    sessions.mkdir(parents=True)
    (sessions / "s0.jsonl").write_text("{}\n", encoding="utf-8")

    removal = person_folders.remove(paths.user_folder("u-1"), ["sessions", "..", "a/b"])

    assert removal == Removal(0, 0)
    assert (sessions / "s0.jsonl").is_file()


def test_a_link_in_place_of_the_folder_goes_and_what_it_points_to_stays(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("not the person's", encoding="utf-8")
    _user("u-1").mkdir(parents=True)
    _link(_user("u-1", BROWSER), outside)

    removal = person_folders.remove(paths.user_folder("u-1"), [BROWSER])

    assert removal == Removal(1, 0)
    assert not _user("u-1", BROWSER).exists()
    assert (outside / "keep.txt").is_file()


@pytest.mark.skipif(sys.platform == "win32", reason="a dangling symbolic link: Unix")
def test_a_dangling_link_goes_too(tmp_path: Path) -> None:
    _user("u-1").mkdir(parents=True)
    _user("u-1", BROWSER).symlink_to(tmp_path / "nowhere", target_is_directory=True)

    removal = person_folders.remove(paths.user_folder("u-1"), [BROWSER])

    assert removal == Removal(1, 0)
    assert not _user("u-1", BROWSER).is_symlink()


@pytest.mark.skipif(sys.platform != "win32", reason="elsewhere an open file does not keep its folder")
def test_a_folder_in_use_stays_alone_and_is_counted_while_the_rest_of_the_removal_goes() -> None:
    profile = _profile("u-1")
    sessions = _user("u-1", "sessions")
    sessions.mkdir()
    (sessions / "s0.jsonl").write_text("{}\n", encoding="utf-8")
    _profile("u-1", "desktop-cache")

    with (profile / "Default" / "Cookies").open(
        "r+b"
    ):  # open files can be deleted on Windows only with share-delete, which Python lacks
        removal = person_folders.remove(paths.user_folder("u-1"), [BROWSER, "desktop-cache"])
        assert removal.left == 1
        assert removal.removed == 1
        whole = person_folders.remove_whole(paths.user_folder("u-1"), [BROWSER])
        assert whole == Removal(0, 1)
        assert [p.name for p in _user("u-1").iterdir()] == [BROWSER]  # everything else went

    again = person_folders.remove_whole(paths.user_folder("u-1"), [BROWSER])  # closed: it goes now
    assert again == Removal(1, 0)
    assert not _user("u-1").exists()


# ---- the whole person folder -------------------------------------------------------------------------------------------------


def test_remove_whole_takes_the_person_folder_with_the_app_folders_in_it() -> None:
    _profile("u-1")
    sessions = _user("u-1", "sessions")
    sessions.mkdir()
    (sessions / "s0.jsonl").write_text("{}\n", encoding="utf-8")
    (_user("u-1") / "note.txt").write_text("x", encoding="utf-8")

    removal = person_folders.remove_whole(paths.user_folder("u-1"), [BROWSER])

    assert removal == Removal(1, 0)
    assert not _user("u-1").exists()


def test_remove_whole_of_a_folder_that_is_not_there_is_nothing() -> None:
    assert person_folders.remove_whole(paths.user_folder("nobody"), [BROWSER]) == Removal(0, 0)


def test_remove_whole_never_follows_a_link_in_the_person_folder(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("not the person's", encoding="utf-8")
    _user("u-1").mkdir(parents=True)
    _link(_user("u-1", BROWSER), outside)
    _link(_user("u-1", "other"), outside)

    removal = person_folders.remove_whole(paths.user_folder("u-1"), [BROWSER])

    assert removal == Removal(1, 0)
    assert not _user("u-1").exists()
    assert (outside / "keep.txt").is_file()


def test_nothing_outside_the_data_root_is_ever_removed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()

    with pytest.raises(ValueError, match="Only a folder below the data root"):
        person_folders.remove_whole(str(outside), [])
    assert outside.is_dir()
