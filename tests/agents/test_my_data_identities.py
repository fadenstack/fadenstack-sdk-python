"""The device's other identities: listed, confirmed and removed. TypeScript: `test/myDataIdentities.test.ts`. .NET:
`MyDataIdentitiesTests.cs`.

Adaptations: the TypeScript cases write IndexedDB databases and `localStorage` keys; these write the person's folders below the
data root's `users`, as the .NET cases do (the chats are `.jsonl` files). The cases that go through a whole agent
(`MyDataIdentitiesAsync`, `DeleteMyDataAsync`) are run on `list_identities`, `confirm_identities` and `delete_my_data`.

Not yet ported: the cases that need the agent itself (`FadenstackAgent`, `FakeGateway`, `AgentTokenProvider.ForgetAsync` and its
key, "An app records the server its identity uses" through `StartAsync`); the TypeScript cases of `parseStoreName` and
`principalOf` (IndexedDB database names: a device has none).

Added for the port: `clean_server_url`, a link in `users`, and the guard of `remove_identity` against a name that is not one
folder below `users`.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from fadenstack.agents.data_rights import delete_my_data
from fadenstack.agents.my_data import DataScope, clean_server_url, recorded
from fadenstack.agents.my_data import chats as count
from fadenstack.agents.my_data_identities import (
    HostDataRemoval,
    MyDataIdentity,
    confirm_identities,
    current_folder_name,
    list_identities,
    remove_identity,
)
from fadenstack.client.storage import paths

from .my_data_support import AT, folder_of, seed_record, write

APP_A = "Word add-in"
APP_B = "Desktop agent"
SLUG = "docs"
AGENT_B = "desktop-assistant"
EARLIER = "https://ai.example.test/"
LONG_AGO = datetime(2026, 10, 1, 9, 0, 0, tzinfo=UTC)
IN_USE = "u-1"
SERVER = "https://faden.test"


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def chats(user: str, agent: str, count: int) -> None:
    for i in range(count):
        write(os.path.join(folder_of(user), "sessions", paths.safe_name(agent)), f"s{i}.jsonl", "{}\n")


def has(user: str) -> bool:
    return os.path.isdir(folder_of(user))


def seed() -> None:
    """The own AI (3 chats of app A), u-2 on a server app A recorded (2 chats), u-3 from before 0.3.1 (1 chat, no record), u-4
    with app B only."""
    chats("standalone", SLUG, 3)
    seed_record(folder_of("standalone"), APP_A, SLUG)
    chats("u-2", SLUG, 2)
    seed_record(folder_of("u-2"), APP_A, SLUG, server=EARLIER)
    chats("u-3", SLUG, 1)
    old = LONG_AGO.timestamp()
    os.utime(os.path.join(folder_of("u-3"), "sessions"), (old, old))
    chats("u-4", AGENT_B, 4)
    seed_record(folder_of("u-4"), APP_B, AGENT_B, at=LONG_AGO)


def listed(scope: DataScope) -> list[MyDataIdentity]:
    return list_identities(IN_USE, scope, APP_A, SLUG, SERVER)


def test_this_apps_removal_lists_the_own_ai_first_then_the_server_accounts_and_never_the_identity_in_use() -> None:
    chats(IN_USE, SLUG, 1)
    seed()
    found = listed(DataScope.THIS_APP)
    assert [i.folder for i in found] == ["standalone", "u-2", "u-3"]
    assert (found[0].is_own_ai, found[0].server, found[0].chats) == (True, None, 3)
    assert (found[1].is_own_ai, found[1].server, found[1].chats) == (False, EARLIER, 2)
    assert (found[2].is_own_ai, found[2].server, found[2].chats) == (False, None, 1)  # an earlier connection: no address
    assert found[2].last_seen == LONG_AGO
    assert all(i.agents == (SLUG,) for i in found)


def test_removing_everything_lists_every_identity_with_data_and_counts_all_their_chats() -> None:
    seed()
    found = listed(DataScope.ALL_APPS)
    assert [i.folder for i in found] == ["standalone", "u-2", "u-3", "u-4"]
    assert next(i for i in found if i.folder == "u-4").chats == 4


def test_an_identity_with_nothing_in_it_and_a_link_are_not_listed(tmp_path: Path) -> None:
    seed()
    os.makedirs(folder_of("empty"))
    outside = tmp_path / "outside"
    (outside / "sessions" / SLUG).mkdir(parents=True)
    (outside / "sessions" / SLUG / "s0.jsonl").write_text("{}\n")
    try:
        os.symlink(outside, folder_of("linked"), target_is_directory=True)
    except OSError:
        pytest.skip("no link can be made here")
    assert "empty" not in [i.folder for i in listed(DataScope.ALL_APPS)]
    assert "linked" not in [i.folder for i in listed(DataScope.ALL_APPS)]


def test_only_the_ticked_identity_loses_this_apps_data_and_the_others_keep_theirs() -> None:
    seed()
    ticked = next(i for i in listed(DataScope.THIS_APP) if i.server == EARLIER)
    confirmed = confirm_identities([ticked], IN_USE, DataScope.THIS_APP, APP_A, SLUG)
    assert [remove_identity(i, DataScope.THIS_APP, APP_A, SLUG)[0] > 0 for i in confirmed] == [True]
    assert not has("u-2")  # no other app used its data: all of it went
    assert len(list_identities(None, DataScope.ALL_APPS, APP_A, SLUG)) == 3  # not ticked: kept


def test_a_ticked_identity_keeps_another_apps_data_when_only_this_apps_goes() -> None:
    chats("u-5", SLUG, 2)
    seed_record(folder_of("u-5"), APP_A, SLUG, server=EARLIER)
    chats("u-5", AGENT_B, 3)
    seed_record(folder_of("u-5"), APP_B, AGENT_B, server=EARLIER)
    (ticked,) = listed(DataScope.THIS_APP)
    remove_identity(ticked, DataScope.THIS_APP, APP_A, SLUG)
    assert count(folder_of("u-5"), [SLUG]) == 0
    assert count(folder_of("u-5"), [AGENT_B]) == 3  # app B's stays


def test_removing_everything_takes_the_ticked_identities_whole_folder_and_only_theirs() -> None:
    seed()
    wanted = [i for i in listed(DataScope.ALL_APPS) if i.folder in ("standalone", "u-4")]
    for identity in confirm_identities(wanted, IN_USE, DataScope.ALL_APPS, APP_A, SLUG):
        remove_identity(identity, DataScope.ALL_APPS, APP_A, SLUG)
    assert not has("standalone")
    assert not has("u-4")
    assert has("u-2")
    assert has("u-3")


@pytest.mark.parametrize("folder", ["u-1", chr(92) + "u-2", "../u-2", "nobody"])
def test_an_identity_a_fresh_listing_does_not_hold_is_refused_and_nothing_is_removed(folder: str) -> None:
    seed()
    chats(IN_USE, SLUG, 2)
    with pytest.raises(ValueError, match="not one this device lists now"):
        confirm_identities([MyDataIdentity(folder=folder)], IN_USE, DataScope.ALL_APPS, APP_A, SLUG)
    assert has("u-1")
    assert has("u-2")
    assert has("standalone")


def test_something_that_is_no_identity_is_a_type_error() -> None:
    with pytest.raises(TypeError):
        confirm_identities("u-2", IN_USE, DataScope.ALL_APPS, APP_A, SLUG)  # pyright: ignore[reportArgumentType]
    with pytest.raises(TypeError):
        confirm_identities([object()], IN_USE, DataScope.ALL_APPS, APP_A, SLUG)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("name", ["", "..", "../u-2", chr(92) + "u-2", "u-2/sessions"])
def test_a_removal_never_reaches_outside_users_whatever_the_name(name: str) -> None:
    seed()
    assert remove_identity(MyDataIdentity(folder=name), DataScope.ALL_APPS, APP_A, SLUG) == (0, 0)
    assert has("u-2")
    assert os.path.isdir(os.path.join(paths.data_root(), "users"))


async def test_the_host_learns_which_identities_went_with_their_server_and_agents() -> None:
    seed()
    chats(IN_USE, SLUG, 1)
    told: list[HostDataRemoval] = []

    async def host(removal: HostDataRemoval) -> int:
        told.append(removal)
        return 0

    ticked = [i for i in listed(DataScope.THIS_APP) if i.server == EARLIER]
    deletion = await delete_my_data(
        DataScope.THIS_APP, ticked, user_id=IN_USE, app_name=APP_A, slug=SLUG, sign_in_server=SERVER, host_removal=host
    )
    assert deletion.other_identities_removed == 1
    assert told[0].scope is DataScope.THIS_APP
    (gone,) = told[0].other_identities
    assert (gone.server, gone.agents) == (EARLIER, (SLUG,))
    told.clear()
    await delete_my_data(DataScope.THIS_APP, user_id=IN_USE, app_name=APP_A, slug=SLUG, host_removal=host)
    assert told[0].other_identities == ()  # the plain removal tells the host of no other identity


def test_an_identity_this_app_ran_for_without_a_chat_still_names_its_agent_so_a_host_can_forget_the_sign_in() -> None:
    seed_record(folder_of("u-6"), APP_A, SLUG, server=EARLIER)  # signed in, no chat
    (found,) = listed(DataScope.THIS_APP)
    assert (found.folder, found.chats, found.agents) == ("u-6", 0, (SLUG,))


def test_an_identity_on_the_server_in_use_is_marked_because_its_kept_sign_in_is_the_one_in_use() -> None:
    seed()
    chats("u-7", SLUG, 1)
    seed_record(folder_of("u-7"), APP_A, SLUG, server="https://FADEN.test")
    found = listed(DataScope.ALL_APPS)
    assert next(i for i in found if i.folder == "u-7").shares_sign_in_with_current
    assert not any(i.shares_sign_in_with_current for i in found if i.folder != "u-7")  # another server, the own AI, no address


async def test_the_host_learns_that_a_removed_identity_shares_the_sign_in_in_use() -> None:
    chats("u-7", SLUG, 1)
    seed_record(folder_of("u-7"), APP_A, SLUG, server="https://faden.test/")
    told: list[HostDataRemoval] = []

    async def host(removal: HostDataRemoval) -> int:
        told.append(removal)
        return 0

    await delete_my_data(
        DataScope.THIS_APP,
        listed(DataScope.THIS_APP),
        user_id=IN_USE,
        app_name=APP_A,
        slug=SLUG,
        sign_in_server=SERVER,
        host_removal=host,
    )
    assert told[0].other_identities[0].shares_sign_in_with_current


def test_the_server_an_app_records_is_an_http_or_https_address_only() -> None:
    seed_record(folder_of(IN_USE), APP_A, SLUG, server="https://faden.test")
    assert recorded(folder_of(IN_USE), APP_A) == ("https://faden.test/", AT)
    assert clean_server_url("https://faden.test") == "https://faden.test/"
    assert clean_server_url("ftp://faden.test") is None
    assert clean_server_url("not an address") is None
    assert clean_server_url(None) is None


def test_the_identity_in_use_is_named_by_its_folder() -> None:
    assert current_folder_name(None) is None
    assert current_folder_name("../..") == "_____"  # a hostile user id stays one folder below `users`
    assert current_folder_name("u-1") == "u-1"


def test_an_identity_does_not_show_its_folder_in_its_text() -> None:
    assert "u-2" not in repr(MyDataIdentity(folder="u-2"))
