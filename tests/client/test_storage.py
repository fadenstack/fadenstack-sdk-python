"""Where the SDK keeps things (`fadenstack.client.storage`). .NET: `Fadenstack.Client.Tests/StorageTests.cs`
(`FadenstackPaths` cases).

One change from .NET: on Windows the settings root is the local folder too (`%LOCALAPPDATA%\\Fadenstack`), not Roaming; the
owner decided that the .NET SDK moves there in 0.3.2.

Not ported: the `AgentPrincipal` and `local_retention` cases of that file (they test the agent profile model, not the paths).
Added for the port: `log_folder`, `delete_under_data`, `governed_user_id` and the standalone folder, which the .NET tests
reach through other classes.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.client import storage
from fadenstack.client.storage import Os, Roots, SpecialFolder
from fadenstack.client.storage.paths import user_segment


@pytest.fixture(autouse=True)
def _reset_root() -> Iterator[None]:
    yield
    storage.set_root_for_tests(None)


def _windows_folders(which: SpecialFolder) -> str:
    return {
        SpecialFolder.LOCAL_APPLICATION_DATA: r"C:\Users\ann\AppData\Local",
        SpecialFolder.APPLICATION_DATA: r"C:\Users\ann\AppData\Roaming",
        SpecialFolder.USER_PROFILE: r"C:\Users\ann",
    }.get(which, "")


def windows() -> Roots:
    return storage.resolve(Os.WINDOWS, {}, _windows_folders)


def unix(os_: Os, **variables: str) -> Roots:
    return storage.resolve(os_, variables, lambda _: "")


def test_windows_keeps_data_and_preferences_local() -> None:
    roots = windows()
    data = ntpath.join(r"C:\Users\ann\AppData\Local", "Fadenstack")
    assert roots.data == data
    # Not Roaming: the owner decided on 2 December 2026 (.NET 0.3.2 moves there too).
    assert roots.settings == data
    assert roots.logs == ntpath.join(data, "logs")


def test_windows_falls_back_to_the_profile_when_the_system_names_no_folder() -> None:
    roots = storage.resolve(Os.WINDOWS, {}, lambda which: r"C:\Users\ann" if which is SpecialFolder.USER_PROFILE else "")
    assert roots.data == ntpath.join(r"C:\Users\ann", "AppData", "Local", "Fadenstack")


def test_macos_uses_application_support_and_library_logs() -> None:
    roots = unix(Os.MACOS, HOME="/Users/ann")
    data = posixpath.join("/Users/ann", "Library", "Application Support", "Fadenstack")
    assert roots.data == data
    assert roots.settings == data
    assert roots.logs == posixpath.join("/Users/ann", "Library", "Logs", "Fadenstack")


def test_linux_uses_the_home_defaults_without_xdg_variables() -> None:
    roots = unix(Os.UNIX, HOME="/home/ann")
    assert roots.data == posixpath.join("/home/ann", ".local", "share", "Fadenstack")
    assert roots.settings == posixpath.join("/home/ann", ".config", "Fadenstack")
    assert roots.logs == posixpath.join("/home/ann", ".local", "state", "Fadenstack", "logs")


def test_linux_follows_absolute_xdg_variables_and_ignores_relative_ones() -> None:
    chosen = unix(
        Os.UNIX,
        HOME="/home/ann",
        XDG_DATA_HOME="/srv/data",
        XDG_CONFIG_HOME="/srv/config",
        XDG_STATE_HOME="/srv/state",
    )
    assert chosen.data == posixpath.join("/srv/data", "Fadenstack")
    assert chosen.settings == posixpath.join("/srv/config", "Fadenstack")
    assert chosen.logs == posixpath.join("/srv/state", "Fadenstack", "logs")

    relative = unix(Os.UNIX, HOME="/home/ann", XDG_DATA_HOME="data", XDG_CONFIG_HOME="", XDG_STATE_HOME="state/x")
    assert relative == unix(Os.UNIX, HOME="/home/ann")


def test_home_comes_from_the_profile_when_home_is_not_set() -> None:
    roots = storage.resolve(Os.UNIX, {}, lambda which: "/home/bob" if which is SpecialFolder.USER_PROFILE else "")
    assert roots.data == posixpath.join("/home/bob", ".local", "share", "Fadenstack")


def test_no_root_lies_in_a_machine_wide_folder() -> None:
    everything = [
        (windows(), r"C:\Users\ann"),
        (unix(Os.MACOS, HOME="/Users/ann"), "/Users/ann"),
        (unix(Os.UNIX, HOME="/home/ann"), "/home/ann"),
    ]
    for roots, home in everything:
        for root in (roots.data, roots.settings, roots.logs):
            assert root.startswith(home)
            assert "ProgramData" not in root


def test_a_user_and_the_logs_get_their_own_sanitised_folders(tmp_path: Path) -> None:
    temporary = str(tmp_path)
    storage.set_root_for_tests(temporary)
    sessions = storage.user("../u:1", "sessions")
    assert sessions == os.path.join(temporary, "data", "users", user_segment("../u:1"), "sessions")
    assert user_segment("../u:1").endswith(".___u_1")
    assert os.path.isdir(sessions)
    assert storage.user("u-2", "sessions") != storage.user("u-1", "sessions")

    assert storage.logs(None) == os.path.join(temporary, "logs")
    assert storage.logs("u-1") == os.path.join(temporary, "logs", "u-1")
    assert storage.data("tokens") == os.path.join(temporary, "data", "tokens")
    assert storage.safe_name("") == "_"


def test_an_apps_tests_keep_every_root_in_their_own_folder_until_the_scope_ends(tmp_path: Path) -> None:
    temporary = str(tmp_path)
    before = (storage.data_root(), storage.settings_root(), storage.log_root())

    with storage.use_root_for_tests(temporary):
        assert storage.data_root() == os.path.join(temporary, "data")
        assert storage.settings_root() == os.path.join(temporary, "settings")
        assert storage.log_root() == os.path.join(temporary, "logs")
        assert storage.user("standalone", "preferences").startswith(temporary)
        with storage.use_root_for_tests(os.path.join(temporary, "inner")):
            assert storage.data_root() == os.path.join(temporary, "inner", "data")
        assert storage.data_root() == os.path.join(temporary, "data")  # the outer scope again

    assert before == (storage.data_root(), storage.settings_root(), storage.log_root())
    with pytest.raises(ValueError, match="absolute"):
        storage.use_root_for_tests("relative")
    with pytest.raises(ValueError, match="absolute"):
        storage.use_root_for_tests(" ")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("u-1", "u-1"),
        ("u:1", "u_1"),
        ("a\\b/c", "a_b_c"),
        ('*?"<>|', "______"),
        ("tab\there", "tab_here"),
        ("../up", "___up"),
        ("name ", "name_"),
        ("CON", "_CON"),
        ("nul", "_nul"),
        ("com7", "_com7"),
        ("CONSOLE", "CONSOLE"),
        ("con.txt", "con_txt"),
        ("Zoë Müller", "Zoë Müller"),
    ],
)
def test_a_name_is_cleaned_the_same_way_on_every_os(name: str, expected: str) -> None:
    assert storage.safe_name(name) == expected


def test_a_log_folder_must_lie_under_the_log_root(tmp_path: Path) -> None:
    storage.set_root_for_tests(str(tmp_path))
    below = os.path.join(str(tmp_path), "logs", "addin")
    assert storage.log_folder(below) == below
    assert os.path.isdir(below)
    assert storage.log_folder(os.path.join(str(tmp_path), "logs")) == os.path.join(str(tmp_path), "logs")
    with pytest.raises(ValueError, match="log root"):
        storage.log_folder(os.path.join(str(tmp_path), "elsewhere"))
    with pytest.raises(ValueError, match="log root"):
        storage.log_folder(os.path.join(str(tmp_path), "logs", "..", "data"))


def test_only_a_folder_strictly_below_the_data_root_is_deleted(tmp_path: Path) -> None:
    storage.set_root_for_tests(str(tmp_path))
    folder = storage.user("u-1", "sessions")
    assert storage.delete_under_data(storage.user_folder("u-1")) is True
    assert not os.path.exists(folder)
    assert storage.delete_under_data(storage.user_folder("u-1")) is False
    with pytest.raises(ValueError, match="data root"):
        storage.delete_under_data(storage.data_root())
    with pytest.raises(ValueError, match="data root"):
        storage.delete_under_data(os.path.join(str(tmp_path), "settings"))


@pytest.mark.parametrize("user_id", ["standalone", "STANDALONE", "Standalone"])
def test_a_governed_user_named_standalone_does_not_share_the_standalone_folder(user_id: str, tmp_path: Path) -> None:
    storage.set_root_for_tests(str(tmp_path))
    governed = storage.governed_user_id(user_id)
    assert governed == "governed:" + user_id
    assert os.path.basename(storage.user_folder(governed)) == user_segment(governed)
    assert storage.user_folder(governed) != storage.user_folder(storage.STANDALONE_USER_ID)


def test_an_id_that_starts_with_the_marker_gets_its_own_folder_and_other_ids_stay(tmp_path: Path) -> None:
    storage.set_root_for_tests(str(tmp_path))
    assert storage.governed_user_id("u-1") == "u-1"
    governed = storage.governed_user_id("governed:standalone")
    assert os.path.basename(storage.user_folder(governed)) == user_segment(governed)
    assert os.path.basename(storage.user_folder(governed)).startswith("governed.h.")
    assert os.path.basename(storage.user_folder("governed:standalone")) == "governed.standalone"


def test_the_real_roots_are_absolute_and_in_the_users_own_folders() -> None:
    storage.set_fallback_root_for_tests(None)  # the suite's own (conftest.py); this test only names the folders, it writes none
    for root in (storage.data_root(), storage.settings_root(), storage.log_root()):
        assert os.path.isabs(root)
        assert root.endswith(("Fadenstack", os.path.join("Fadenstack", "logs")))
