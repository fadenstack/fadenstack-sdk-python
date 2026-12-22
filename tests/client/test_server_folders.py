"""A server's people get folders of that server: two servers that give the same user id never share one. The shared key vectors
are the same in every SDK. .NET: `ServerFolderTests.cs`. TypeScript: `serverKey.test.ts`."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any

import pytest

from fadenstack.client.models import to_agent_principal
from fadenstack.client.storage import paths, person_folders, servers
from fadenstack.client.storage.servers import server_address, server_key

A = "https://a.example"
B = "https://b.example"


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    person_folders.reset_for_tests()
    with paths.use_root_for_tests(tmp_path / "root"):
        yield
    person_folders.reset_for_tests()


def users(*parts: str) -> str:
    return os.path.join(paths.data_root(), "users", *parts)


def earlier(name: str, *servers: str | None, data: bool = True) -> str:
    """An earlier folder as an app on 0.3.1 to 0.3.4 left it: a chat, and one app record per server (None: a record without
    one)."""
    folder = users(name)
    os.makedirs(os.path.join(folder, "apps"), exist_ok=True)
    if data:
        os.makedirs(os.path.join(folder, "sessions", "docs"), exist_ok=True)
        Path(folder, "sessions", "docs", "s1.jsonl").write_text("{}\n", encoding="utf-8")
    for i, server in enumerate(servers):
        record: dict[str, object] = {"app": f"app-{i}", "agents": ["docs"]}
        if server is not None:
            record["server"] = server
        Path(folder, "apps", f"app-{i}.json").write_text(json.dumps(record), encoding="utf-8")
    return folder


def aside() -> list[str]:
    return sorted(n for n in os.listdir(users()) if n.startswith("aside."))


@pytest.mark.parametrize(
    ("given", "normalised", "key"),
    [
        ("https://Example.COM:443/", "https://example.com", "100680ad546ce6a577f42f52"),
        ("https://example.com", "https://example.com", "100680ad546ce6a577f42f52"),
        ("http://localhost:8080/api/", "http://localhost:8080/api", "82af95de8f8876e6c0b3e0f9"),
        ("http://localhost:8080/api", "http://localhost:8080/api", "82af95de8f8876e6c0b3e0f9"),
        ("https://example.com/a", "https://example.com/a", "2dce0a4c50441bfccfa9caf4"),
        ("https://example.com/b", "https://example.com/b", "d7fe568b31ae0fb9ee8a1311"),
        ("https://fadenstack.example:8443/gateway//", "https://fadenstack.example:8443/gateway", "fb027e1441de68b7dd2507e4"),
        ("https://user:secret@example.com/?q=1#top", "https://example.com", "100680ad546ce6a577f42f52"),
    ],
)
def test_the_shared_key_vectors_hold(given: str, normalised: str, key: str) -> None:
    assert server_address(given) == normalised
    assert server_key(given) == key


@pytest.mark.parametrize("address", ["ftp://example.com", "example.com", "", "https://", "file:///etc"])
def test_only_an_http_or_https_address_has_a_key(address: str) -> None:
    with pytest.raises(ValueError, match="http"):
        server_key(address)


def test_the_kept_id_carries_the_server_and_the_folder_is_that_servers() -> None:
    principal = to_agent_principal({"tenant_id": "t", "user_id": "user-1", "agent_id": "docs"}, A + "/")
    assert principal is not None
    assert principal.user_id == f"s.{server_key(A)}.user-1"
    assert os.path.basename(paths.user_folder(principal.user_id)) == f"s.{server_key(A)}.user-1"
    assert os.path.basename(paths.user_folder(paths.server_user_id(A, "Anna.Smith"))).startswith(f"s.{server_key(A)}.h.")


def test_two_servers_that_give_the_same_user_id_get_two_folders() -> None:
    first = paths.user(paths.server_user_id(A, "user-1"))
    second = paths.user(paths.server_user_id(B, "user-1"))
    assert first != second
    assert os.path.basename(first) == f"s.{server_key(A)}.user-1"
    assert os.path.basename(second) == f"s.{server_key(B)}.user-1"


@pytest.mark.parametrize("raw", ["standalone", "Standalone", "governed:standalone", "STANDA~1", "s.0123456789abcdef01234567.x"])
def test_a_server_id_never_gets_the_own_ais_or_another_servers_folder(raw: str) -> None:
    own = paths.user(paths.STANDALONE_USER_ID)
    folder = paths.user(paths.server_user_id(B, raw))
    assert folder != own
    assert os.path.basename(folder).startswith(f"s.{server_key(B)}.")


def test_an_earlier_folder_whose_records_all_name_this_server_stays_in_place() -> None:
    folder = earlier("user-1", A + "/", A)
    kept = paths.user(paths.server_user_id(A, "user-1"))
    assert kept == folder
    assert os.path.isfile(os.path.join(folder, "sessions", "docs", "s1.jsonl"))
    assert not os.path.isdir(users(f"s.{server_key(A)}.user-1"))
    assert aside() == []
    assert not os.path.isfile(person_folders.notice_file(folder))


def test_an_earlier_folder_of_another_server_only_is_left_as_it_is() -> None:
    folder = earlier("user-1", A)
    mine = paths.user(paths.server_user_id(B, "user-1"))
    assert os.path.basename(mine) == f"s.{server_key(B)}.user-1"
    assert os.path.isfile(os.path.join(folder, "sessions", "docs", "s1.jsonl"))
    assert aside() == []
    assert not os.path.isfile(person_folders.notice_file(mine))
    # And the server the records name still keeps it, in the same process.
    assert paths.user(paths.server_user_id(A, "user-1")) == folder


@pytest.mark.parametrize(
    "servers",
    [(), (None,), (A, None), (A, B), ("not an address",)],
    ids=["no record", "a record without a server", "this server and one without", "this server and another", "damaged"],
)
def test_an_earlier_folder_no_record_gives_to_this_server_alone_is_set_aside_unopened_with_a_notice(
    servers: tuple[str | None, ...],
) -> None:
    earlier("user-1", *servers)
    mine = paths.user(paths.server_user_id(A, "user-1"))
    assert os.path.basename(mine) == f"s.{server_key(A)}.user-1"
    assert not os.path.isdir(users("user-1"))
    [moved] = aside()
    assert moved.endswith(".user-1")
    assert os.path.isfile(os.path.join(users(moved), "sessions", "docs", "s1.jsonl"))  # unopened: as it was
    assert os.path.isfile(person_folders.notice_file(mine))


def test_an_empty_earlier_folder_is_neither_kept_nor_set_aside() -> None:
    os.makedirs(users("user-1"))
    mine = paths.user(paths.server_user_id(A, "user-1"))
    assert os.path.basename(mine) == f"s.{server_key(A)}.user-1"
    assert os.path.isdir(users("user-1"))
    assert aside() == []


def test_a_marked_earlier_folder_is_not_kept_but_set_aside_so_it_is_offered_and_the_person_is_told() -> None:
    folder = earlier("user-1", A)
    Path(folder, person_folders.SHARED_MARKER_NAME).write_text("marker", encoding="utf-8")
    mine = paths.user(paths.server_user_id(A, "user-1"))
    assert os.path.basename(mine) == f"s.{server_key(A)}.user-1"
    assert not os.path.isdir(folder)
    assert len(aside()) == 1
    assert os.path.isfile(person_folders.notice_file(mine))


def test_an_earlier_name_that_starts_with_s_dot_is_never_kept() -> None:
    earlier(f"s.{server_key(A)}.user-1", A)
    assert person_folders.classify_earlier(users(), f"s.{server_key(A)}.user-1", server_key(A), "") == "none"


def test_an_earlier_id_that_starts_with_s_dot_is_never_kept_and_the_folder_it_looks_like_stays_closed() -> None:
    hostile = f"s.{server_key(B)}.user-1"  # server A names a user after server B's person, as the SDK keeps that person
    bens = users(hostile)
    os.makedirs(os.path.join(bens, "sessions", "docs"))
    Path(bens, "sessions", "docs", "s1.jsonl").write_text("{}\n", encoding="utf-8")
    name = paths._segment(hostile)  # pyright: ignore[reportPrivateUsage]
    assert not name.startswith("s.")  # an earlier SDK hashed it: only the id shows what it looks like
    folder = earlier(name, A)  # its records all name server A

    mine = paths.user(paths.server_user_id(A, hostile))

    assert mine != folder  # not kept in place, as in .NET and TypeScript
    assert os.path.basename(mine).startswith(f"s.{server_key(A)}.h.")
    assert os.path.isfile(os.path.join(folder, "sessions", "docs", "s1.jsonl"))  # left as it was
    assert os.path.isfile(os.path.join(bens, "sessions", "docs", "s1.jsonl"))
    assert aside() == []
    assert not os.path.isfile(person_folders.notice_file(mine))


def test_an_earlier_folder_whose_owner_record_names_another_id_is_not_kept() -> None:
    folder = earlier("user-1", A)
    Path(folder, person_folders.OWNER_RECORD_NAME).write_text(person_folders.sha256_hex("user-2"), encoding="ascii")
    mine = paths.user(paths.server_user_id(A, "user-1"))
    assert os.path.basename(mine) == f"s.{server_key(A)}.user-1"
    assert len(aside()) == 1


def test_once_the_new_folder_exists_the_earlier_one_is_no_longer_considered() -> None:
    mine = paths.user(paths.server_user_id(A, "user-1"))
    earlier("user-1", A)
    person_folders.reset_for_tests()  # a new process start
    assert paths.user(paths.server_user_id(A, "user-1")) == mine


def test_the_decision_holds_for_the_whole_process() -> None:
    folder = earlier("user-1", A)
    assert paths.user_folder(paths.server_user_id(A, "user-1")) == folder
    Path(folder, "apps", "other.json").write_text(json.dumps({"app": "x", "server": B}), encoding="utf-8")
    assert paths.user_folder(paths.server_user_id(A, "user-1")) == folder
    person_folders.reset_for_tests()  # at the next start the mixed records count
    mine = paths.user(paths.server_user_id(A, "user-1"))
    assert os.path.basename(mine) == f"s.{server_key(A)}.user-1"
    assert len(aside()) == 1


def test_a_hashed_earlier_folder_is_found_by_the_governed_id_of_the_server_id() -> None:
    raw = "Anna.Smith@example.com"
    name = paths.user_segment(raw)
    folder = earlier(name, A)
    assert paths.user(paths.server_user_id(A, raw)) == folder
    governed = earlier(paths.user_segment(paths.governed_user_id("standalone")), B)
    assert paths.user(paths.server_user_id(B, "standalone")) == governed


def test_a_kept_folder_keeps_its_owner_record_of_the_earlier_id() -> None:
    folder = earlier("user-1", A)
    paths.user(paths.server_user_id(A, "user-1"))
    assert Path(folder, person_folders.OWNER_RECORD_NAME).read_text(encoding="ascii") == person_folders.sha256_hex("user-1")
    mine = paths.user(paths.server_user_id(B, "user-1"))
    assert Path(mine, person_folders.OWNER_RECORD_NAME).read_text(encoding="ascii") == person_folders.sha256_hex(
        paths.server_user_id(B, "user-1")
    )


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symbolic links here")
def test_an_earlier_folder_that_is_a_link_is_never_kept(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "apps").mkdir()
    (target / "apps" / "a.json").write_text(json.dumps({"app": "a", "server": A}), encoding="utf-8")
    os.makedirs(users(), exist_ok=True)
    try:
        os.symlink(target, users("user-1"), target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links need a privilege here")
    mine = paths.user(paths.server_user_id(A, "user-1"))
    assert os.path.basename(mine) == f"s.{server_key(A)}.user-1"
    assert os.path.islink(users("user-1"))


def other_server_flag(folder: str) -> bool:
    return os.path.isfile(person_folders.other_address_notice_file(folder))


def test_earlier_data_another_server_alone_recorded_raises_the_other_server_flag_and_stays_untouched() -> None:
    folder = earlier("user-1", B)
    mine = paths.user(paths.server_user_id(A, "user-1"))
    assert other_server_flag(mine)
    assert not os.path.isfile(person_folders.notice_file(mine))  # nothing was set aside
    assert os.path.isfile(os.path.join(folder, "sessions", "docs", "s1.jsonl"))
    assert Path(person_folders.other_address_notice_file(mine)).read_bytes() == b""  # it names nothing of that data


def test_the_same_id_in_another_servers_folder_raises_the_other_server_flag() -> None:
    os.makedirs(users(f"s.{server_key(B)}.user-1", "sessions"))
    mine = paths.user(paths.server_user_id(A, "user-1"))
    assert other_server_flag(mine)
    assert not os.path.isfile(person_folders.notice_file(mine))


@pytest.mark.parametrize(
    "other",
    [
        f"s.{server_key(B)}.user-2",
        f"s.{server_key(B)}.user-10",
        f"s.{server_key(B)[:-1]}.user-1",
        "s.not-a-key-at-all-here.user-1",
    ],
    ids=["another id", "a longer id", "a short key", "no key"],
)
def test_only_the_same_name_under_another_key_counts(other: str) -> None:
    os.makedirs(users(other, "sessions"))
    assert not other_server_flag(paths.user(paths.server_user_id(A, "user-1")))


@pytest.mark.parametrize(
    "setup",
    ["nothing", "kept", "mixed"],
)
def test_no_other_server_flag_without_another_servers_data(setup: str) -> None:
    if setup == "kept":
        earlier("user-1", A)
    elif setup == "mixed":
        earlier("user-1", A, B)  # set aside, with its own notice
    folder = paths.user(paths.server_user_id(A, "user-1"))
    assert not other_server_flag(folder)


def test_the_other_server_flag_is_raised_once_before_the_new_folder_exists() -> None:
    earlier("user-1", B)
    mine = paths.user(paths.server_user_id(A, "user-1"))
    os.remove(person_folders.other_address_notice_file(mine))  # the app showed it
    person_folders.reset_for_tests()  # a new process
    assert not other_server_flag(paths.user(paths.server_user_id(A, "user-1")))


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symbolic links here")
def test_another_servers_folder_that_is_a_link_does_not_count(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    (target / "sessions").mkdir(parents=True)
    os.makedirs(users(), exist_ok=True)
    try:
        os.symlink(target, users(f"s.{server_key(B)}.user-1"), target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links need a privilege here")
    assert not other_server_flag(paths.user(paths.server_user_id(A, "user-1")))


API = "https://api.a.example"


def test_a_record_naming_the_noted_api_address_counts_as_this_servers() -> None:
    servers.note_api_address(A, API)
    folder = earlier("user-1", API + "/", A)
    assert paths.user(paths.server_user_id(A, "user-1")) == folder
    assert aside() == []


def test_without_the_api_address_noted_a_record_naming_it_is_another_servers() -> None:
    earlier("user-1", API, A)
    mine = paths.user(paths.server_user_id(A, "user-1"))
    assert os.path.basename(mine) == f"s.{server_key(A)}.user-1"
    assert len(aside()) == 1  # this server and, as far as this process knows, another


def test_records_of_other_servers_only_stay_theirs_with_the_api_address_noted() -> None:
    servers.note_api_address(A, API)
    folder = earlier("user-1", B)
    mine = paths.user(paths.server_user_id(A, "user-1"))
    assert os.path.basename(mine) == f"s.{server_key(A)}.user-1"
    assert os.path.isdir(folder)
    assert other_server_flag(mine)


@pytest.mark.parametrize(
    ("server", "gateway", "expected"),
    [
        (
            "https://api.a.example/backend",
            "https://a.example/",
            "keep",
        ),  # an API address this process does not know, this gateway
        (None, "https://a.example", "keep"),
        ("not an address", "https://a.example/", "keep"),
        ("https://a.example/", "https://a.example/ ", "keep"),
        ("https://api.a.example/backend", "https://b.example/", "theirs"),
        ("https://api.a.example/backend", None, "theirs"),  # before 0.3.4: the API address only
        (None, "ftp://a.example/", "aside"),  # names no server at all
    ],
)
def test_a_record_of_this_gateway_counts_as_this_servers_whatever_api_address_it_names(
    server: str | None, gateway: str | None, expected: str
) -> None:
    folder = earlier("user-1")
    record: dict[str, object] = {"app": "office", "agents": ["docs"]}
    if server is not None:
        record["server"] = server
    if gateway is not None:
        record["gateway"] = gateway
    Path(folder, "apps", "office.json").write_text(json.dumps(record), encoding="utf-8")

    assert person_folders.classify_earlier(users(), "user-1", server_key(A), "") == expected


def test_a_folder_keyed_by_the_api_address_is_not_another_servers() -> None:
    servers.note_api_address(A, API)
    os.makedirs(users(f"s.{server_key(API)}.user-1", "sessions"))
    assert not other_server_flag(paths.user(paths.server_user_id(A, "user-1")))


@pytest.mark.parametrize("api", [A, A + "/", "not an address", None])
def test_nothing_is_noted_for_the_servers_own_address_or_none(api: str | None) -> None:
    servers.note_api_address(A, api)
    assert servers.keys_of_this_server(server_key(A)) == frozenset({server_key(A)})


def test_a_new_process_start_forgets_the_noted_api_addresses() -> None:
    servers.note_api_address(A, API)
    person_folders.reset_for_tests()
    assert servers.keys_of_this_server(server_key(A)) == frozenset({server_key(A)})


# -- Compliance, 22 Dec 2026: records that cannot be read, odd server values, and the other-address check ------------------


def record_file(name: str, content: bytes, *, also_this_server: bool) -> str:
    """An earlier folder whose one record holds `content`; with `also_this_server`, a second, good record names server A."""
    folder = earlier(name, *([A] if also_this_server else []))
    Path(folder, "apps", "odd.json").write_bytes(content)
    return folder


BAD_RECORDS = {
    "damaged JSON": b'{"server": "https://a.example"',
    "not an object": json.dumps(["https://a.example"]).encode(),
    "not UTF-8": b"\xff\xfe\x00{",
    "empty": b"",
    "too large": json.dumps({"server": A, "pad": "x" * (64 * 1024)}).encode(),
}


@pytest.mark.parametrize("also_this_server", [False, True], ids=["alone", "beside a record of this server"])
@pytest.mark.parametrize("content", list(BAD_RECORDS.values()), ids=list(BAD_RECORDS))
def test_a_record_that_cannot_be_read_never_keeps_the_folder(content: bytes, also_this_server: bool) -> None:
    folder = record_file("user-1", content, also_this_server=also_this_server)
    mine = paths.user(paths.server_user_id(A, "user-1"))
    assert mine != folder
    assert not os.path.isdir(folder)
    [moved] = aside()
    assert os.path.isfile(users(moved, "sessions", "docs", "s1.jsonl"))  # moved whole, unopened
    assert os.path.isfile(person_folders.notice_file(mine))
    assert not other_server_flag(mine)


def test_a_record_the_device_refuses_to_open_never_keeps_the_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    folder = record_file("user-1", json.dumps({"server": A}).encode(), also_this_server=True)

    def refusing(file: str, mode: str = "r") -> IO[Any]:
        if os.path.basename(file) == "odd.json":
            raise PermissionError("access denied")
        return open(file, mode)

    monkeypatch.setattr(person_folders, "open", refusing, raising=False)  # the module's own `open`: nothing else is touched
    mine = paths.user(paths.server_user_id(A, "user-1"))
    monkeypatch.undo()
    assert mine != folder  # the other record names this server, but the one it could not read may not
    assert len(aside()) == 1
    assert os.path.isfile(person_folders.notice_file(mine))


def test_a_folder_named_like_a_record_or_too_many_records_never_keep_the_folder() -> None:
    folder = earlier("user-1", A)
    os.makedirs(os.path.join(folder, "apps", "folder.json"))
    assert person_folders.classify_earlier(users(), "user-1", server_key(A), "") == "aside"
    many = earlier("user-2", *([A] * 257))
    assert person_folders.classify_earlier(users(), "user-2", server_key(A), "") == "aside"
    assert os.path.isdir(many)  # only classified here: nothing moved


MALFORMED = [
    42,
    None,
    True,
    [A],
    {"url": A},
    "",
    "a.example",
    "ftp://a.example",
    "file:///C:/data",
    "https://",
    "//a.example",
    "https://a.example:99999",
    "https://[::1",
    "javascript:alert(1)",
]


@pytest.mark.parametrize("also_this_server", [False, True], ids=["alone", "beside a record of this server"])
@pytest.mark.parametrize("server", MALFORMED, ids=[repr(v)[:24] for v in MALFORMED])
def test_a_malformed_server_value_names_no_server_and_never_keeps_the_folder(server: object, also_this_server: bool) -> None:
    content = json.dumps({"app": "odd", "agents": ["docs"], "server": server}).encode()
    record_file("user-1", content, also_this_server=also_this_server)
    assert person_folders.classify_earlier(users(), "user-1", server_key(A), "") == "aside"
    mine = paths.user(paths.server_user_id(A, "user-1"))
    assert len(aside()) == 1
    assert os.path.isfile(person_folders.notice_file(mine))
    assert not other_server_flag(mine)  # an odd value never makes it another server's


def test_another_tenants_person_at_another_address_raises_no_flag() -> None:
    theirs = to_agent_principal({"tenant_id": "t-2", "user_id": "user-2", "agent_id": "docs"}, B)
    mine = to_agent_principal({"tenant_id": "t-1", "user_id": "user-1", "agent_id": "docs"}, A)
    assert theirs is not None
    assert mine is not None
    os.makedirs(os.path.join(paths.user(theirs.user_id), "sessions"))
    assert not other_server_flag(paths.user(mine.user_id))


@pytest.mark.parametrize(
    ("theirs", "mine"),
    [("USER-1", "user-1"), ("user-1 ", "user-1"), ("Anna Smith", "anna smith"), ("user_1", "user.1")],
    ids=["letter case", "a trailing space", "hashed ids in two cases", "an underscore against a dot"],
)
def test_another_user_of_a_similar_id_at_another_address_raises_no_flag(theirs: str, mine: str) -> None:
    os.makedirs(os.path.join(paths.user(paths.server_user_id(B, theirs)), "sessions"))
    assert not other_server_flag(paths.user(paths.server_user_id(A, mine)))


@pytest.mark.parametrize(
    "crafted",
    [
        f"S.{server_key(B)}.user-1",
        f"s.{server_key(B).upper()}.user-1",
        f"s.{server_key(B)}.x.user-1",
        f"s.{server_key(B)}.user-1.x",
        f"s.{server_key(B)}..user-1",
        f"s.{server_key(B)}user-1",
        f"aside.20261222T000000Z.s.{server_key(B)}.user-1",
        f"s.{server_key(A)}.user-1.old",
    ],
    ids=["capital S", "upper-case key", "a part in front", "a part behind", "two dots", "no dot", "an aside folder", "own key"],
)
def test_a_crafted_folder_name_raises_no_flag(crafted: str) -> None:
    os.makedirs(users(crafted, "sessions"))
    mine = paths.user(paths.server_user_id(A, "user-1"))
    assert not other_server_flag(mine)
    assert os.path.isdir(users(crafted, "sessions"))  # never opened or moved


def test_a_file_named_like_another_servers_folder_raises_no_flag() -> None:
    os.makedirs(users())
    Path(users(f"s.{server_key(B)}.user-1")).write_bytes(b"")
    assert not other_server_flag(paths.user(paths.server_user_id(A, "user-1")))


def test_a_crafted_id_that_names_another_servers_folder_raises_no_flag_and_leaves_it_closed() -> None:
    bens = users(f"s.{server_key(B)}.user-1")
    os.makedirs(os.path.join(bens, "sessions"))
    mine = paths.user(paths.server_user_id(A, f"s.{server_key(B)}.user-1"))
    assert not other_server_flag(mine)
    assert os.listdir(bens) == ["sessions"]
