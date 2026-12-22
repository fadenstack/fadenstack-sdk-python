"""Person folders: one folder per exact id. A plain id keeps its name; any other id gets a name with a hash of the exact id; a
folder two ids may share is set aside unopened, and the person starts in a fresh one. .NET:
`Fadenstack.Client.Tests/PersonFolderTests.cs`."""

from __future__ import annotations

import hashlib
import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.client.storage import paths, person_folders

MARKER_TEXT = "This folder may hold data of more than one identity. The Fadenstack SDK leaves it unopened.\n"


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    person_folders.reset_for_tests()
    with paths.use_root_for_tests(tmp_path / "root"):
        yield
    person_folders.reset_for_tests()


def users() -> str:
    return os.path.join(paths.data_root(), "users")


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def put(folder: str, relative: str, text: str) -> None:
    path = os.path.join(folder, relative)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as stream:
        stream.write(text.encode("utf-8"))


def snapshot(folder: str) -> dict[str, bytes]:
    found: dict[str, bytes] = {}
    for where, _, names in os.walk(folder):
        for name in names:
            full = os.path.join(where, name)
            with open(full, "rb") as stream:
                found[os.path.relpath(full, folder)] = stream.read()
    return found


def asides() -> list[str]:
    return sorted(os.path.join(users(), n) for n in os.listdir(users()) if n.startswith("aside."))


@pytest.mark.parametrize("user_id", ["0b6d3c1e-5a4f-4f0e-9c1a-2d3e4f5a6b7c", "standalone", "a_b-c", "a", "a" * 64])
def test_a_plain_id_keeps_its_own_folder_name(user_id: str) -> None:
    assert paths.is_plain_id(user_id)
    assert paths.user_segment(user_id) == user_id


@pytest.mark.parametrize(
    "user_id",
    ["", "a" * 65, "Ann", "aNn", "j.doe", "j:doe", "j|doe", "j doe", "j\u00f6rg", "con", "nul", "com1", "governed:abc"],
)
def test_any_other_id_gets_a_name_with_a_hash_of_the_exact_id(user_id: str) -> None:
    assert not paths.is_plain_id(user_id)
    segment = paths.user_segment(user_id)
    rest = user_id[len("governed:") :] if user_id.startswith("governed:") else user_id
    if paths.is_plain_id(rest):
        assert segment == "governed." + rest
    else:
        assert "h." + sha(rest)[:20] + "." in segment


def test_the_name_of_a_long_id_is_cut_and_never_ends_in_a_space() -> None:
    identifier = "A" * 63 + " tail"
    assert paths.user_segment(identifier) == "h." + sha(identifier)[:20] + "." + "A" * 63 + "_"
    assert paths.user_segment("Ann") == "h." + sha("Ann")[:20] + ".Ann"
    assert paths.user_segment("governed:Std") == "governed.h." + sha("Std")[:20] + ".Std"
    assert paths.user_segment("governed:standalone") == "governed.standalone"


def test_about_two_thousand_generated_ids_never_share_a_name_even_when_case_is_ignored() -> None:
    ids = {"standalone", "Standalone", "STANDALONE", "governed:standalone", "governed:Standalone"}
    for i in range(220):
        for form in (
            "user{0}", "User{0}", "USER{0}", "uSeR{0}", "u.ser{0}", "u_ser{0}", "u:ser{0}", "u|ser{0}", "u ser{0}", "u-ser{0}",
            "governed:user{0}", "governed:User{0}", "governed:u.ser{0}", "governed:u_ser{0}",
        ):  # fmt: skip
            ids.add(form.format(i))
        ids.add("x" * 70 + str(i))
        ids.add("X" * 70 + str(i))
        ids.add("x" * 64 + str(i) + ".")
    assert len(ids) >= 2000
    segments = [paths.user_segment(i) for i in ids]
    assert len({s.casefold() for s in segments}) == len(ids)
    assert all(len(s) <= 100 and s.strip() == s and not s.endswith(".") for s in segments)


def test_the_log_folder_of_a_person_has_the_name_of_the_data_folder() -> None:
    assert paths.logs("u-1") == os.path.join(paths.log_root(), "u-1")
    assert os.path.basename(paths.logs("J.Doe")) == paths.user_segment("J.Doe")
    assert os.path.basename(paths.logs("J.Doe")).startswith("h.")


def test_an_id_that_is_not_plain_with_an_older_folder_marks_that_folder_and_starts_fresh() -> None:
    legacy = os.path.join(users(), paths.legacy_user_segment("J.Doe"))
    assert os.path.basename(legacy) == "J_Doe"
    put(legacy, "sessions/a/s1.jsonl", "chat one")
    put(legacy, "keys/k.json", "key")
    before = snapshot(legacy)

    sessions = paths.user("J.Doe", "sessions")

    with open(os.path.join(legacy, "shared-folder.marker"), encoding="ascii", newline="") as stream:
        marker = stream.read()
    assert marker == MARKER_TEXT
    assert "Doe" not in marker
    after = snapshot(legacy)
    assert len(after) == len(before) + 1
    assert all(after[name] == data for name, data in before.items())
    fresh = os.path.join(users(), paths.user_segment("J.Doe"))
    assert sessions == os.path.join(fresh, "sessions")
    assert os.listdir(sessions) == []
    with open(os.path.join(fresh, "owner.sha256"), encoding="ascii") as stream:
        assert stream.read() == sha("J.Doe")
    assert os.path.getsize(person_folders.notice_file(fresh)) == 0
    assert asides() == []


def test_a_plain_ids_folder_that_holds_the_marker_is_set_aside_whole_and_unopened() -> None:
    folder = os.path.join(users(), "u-1")
    put(folder, "sessions/a/s1.jsonl", "chat one")
    put(folder, "shared-folder.marker", MARKER_TEXT)
    before = snapshot(folder)

    paths.user("u-1", "sessions")

    (aside,) = asides()
    assert re.fullmatch(r"aside\.\d{8}T\d{6}Z\.u-1", os.path.basename(aside))
    assert snapshot(aside) == before
    assert not os.path.exists(os.path.join(folder, "sessions", "a", "s1.jsonl"))
    assert not os.path.exists(os.path.join(folder, "shared-folder.marker"))
    assert os.path.isfile(person_folders.notice_file(folder))
    with open(os.path.join(folder, "owner.sha256"), encoding="ascii") as stream:
        assert stream.read() == sha("u-1")


def test_a_folder_whose_owner_record_names_another_id_is_set_aside_the_same_way() -> None:
    folder = os.path.join(users(), "u-1")
    put(folder, "sessions/s.jsonl", "mine or not")
    put(folder, "owner.sha256", sha("U-1"))
    before = snapshot(folder)

    paths.user("u-1")

    (aside,) = asides()
    assert snapshot(aside) == before
    assert os.path.isfile(person_folders.notice_file(folder))
    with open(os.path.join(folder, "owner.sha256"), encoding="ascii") as stream:
        assert stream.read() == sha("u-1")
    assert not os.path.exists(os.path.join(folder, "sessions", "s.jsonl"))


def test_a_plain_id_without_a_marker_stays_where_it_is_and_gets_its_owner_record() -> None:
    folder = os.path.join(users(), "standalone")
    put(folder, "sessions/s.jsonl", "own chats")

    paths.user("standalone", "sessions")

    with open(os.path.join(folder, "sessions", "s.jsonl"), encoding="utf-8") as stream:
        assert stream.read() == "own chats"
    with open(os.path.join(folder, "owner.sha256"), encoding="ascii") as stream:
        assert stream.read() == sha("standalone")
    assert asides() == []
    assert not os.path.exists(person_folders.notice_file(folder))


def test_a_folder_set_aside_a_second_time_gets_a_name_of_its_own() -> None:
    folder = os.path.join(users(), "u-1")
    put(folder, "one.txt", "1")
    put(folder, "shared-folder.marker", MARKER_TEXT)
    paths.user("u-1")
    put(folder, "two.txt", "2")
    put(folder, "shared-folder.marker", MARKER_TEXT)
    person_folders.reset_for_tests()

    paths.user("u-1")

    found = asides()
    assert len(found) == 2
    assert any(os.path.isfile(os.path.join(a, "one.txt")) for a in found)
    assert any(os.path.isfile(os.path.join(a, "two.txt")) for a in found)


def test_the_folder_is_prepared_once_per_process() -> None:
    folder = os.path.join(users(), "u-1")
    paths.user("u-1")
    os.remove(os.path.join(folder, "owner.sha256"))
    put(folder, "shared-folder.marker", MARKER_TEXT)

    paths.user("u-1")
    assert not os.path.exists(os.path.join(folder, "owner.sha256"))
    assert asides() == []

    person_folders.reset_for_tests()
    paths.user("u-1")
    assert len(asides()) == 1
    assert os.path.isfile(os.path.join(folder, "owner.sha256"))


def test_a_failed_rename_leaves_the_folder_as_it_is_and_raises_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    folder = os.path.join(users(), "u-1")
    put(folder, "keep.txt", "kept")
    put(folder, "shared-folder.marker", MARKER_TEXT)

    def refuse(_source: str, _target: str) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(os, "rename", refuse)

    result = paths.user("u-1", "sessions")

    assert result == os.path.join(folder, "sessions")
    assert asides() == []
    assert os.path.isfile(os.path.join(folder, "keep.txt"))
    assert os.path.isfile(os.path.join(folder, "shared-folder.marker"))
    assert not os.path.exists(os.path.join(folder, "owner.sha256"))


LOOKALIKES = ["\u017ftandalone", "\ufb06andalone", "\ufb05andalone", "STANDA~1", "GOVERN~1", "Standalone", "STANDALONE"]


@pytest.mark.parametrize("user_id", LOOKALIKES)
def test_an_id_that_looks_like_the_own_ai_gets_a_hashed_name_and_leaves_no_marker_in_its_folders(user_id: str) -> None:
    own = os.path.join(users(), "standalone")
    governed = os.path.join(users(), "governed.standalone")
    put(own, "sessions/s.jsonl", "own chats")
    put(governed, "sessions/s.jsonl", "governed chats")
    before = (snapshot(own), snapshot(governed))

    for candidate in (user_id, paths.governed_user_id(user_id), "governed:" + user_id):
        assert paths.user_segment(candidate).split(".")[0] in ("h", "governed")
        assert paths.user_segment(candidate) not in ("standalone", "governed.standalone")
        paths.user(candidate, "sessions")

    assert (snapshot(own), snapshot(governed)) == before
    assert paths.user_segment(user_id).startswith("h.")


def test_only_the_exact_id_standalone_maps_to_the_plain_folder_standalone() -> None:
    assert paths.user_segment("standalone") == "standalone"
    others = [*LOOKALIKES, "standalone ", "standalone.", " standalone", "standalone\u0000"]
    assert all(paths.user_segment(i) != "standalone" for i in others)
    assert all(paths.user_segment(i).casefold() != "standalone" for i in others)


@pytest.mark.skipif(sys.platform != "win32", reason="8.3 short names exist on Windows only")
@pytest.mark.parametrize("user_id", ["STANDA~1", "standa~1", "GOVERN~1"])
def test_a_short_name_id_never_reaches_the_own_ai_folder_through_its_8_3_alias(user_id: str) -> None:
    own = os.path.join(users(), "standalone")
    put(own, "sessions/s.jsonl", "own chats")
    if not os.path.isdir(os.path.join(users(), "STANDA~1")):
        pytest.skip("this volume makes no short names")
    before = snapshot(own)

    folder = paths.user_folder(user_id)
    paths.user(user_id, "sessions")

    assert os.path.basename(folder).startswith("h.")
    assert not os.path.samefile(paths.user_folder(user_id), own)
    assert snapshot(own) == before
    assert not os.path.exists(os.path.join(own, "shared-folder.marker"))
