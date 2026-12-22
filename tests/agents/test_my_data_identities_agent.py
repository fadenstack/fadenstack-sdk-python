"""The device's other identities, through whole agents. TypeScript: `test/myDataIdentities.test.ts` (the cases that run a
`FadenstackAgent` on the `FakeGateway`; the cases on `list_identities`, `confirm_identities` and `delete_my_data` alone are in
`test_my_data_identities.py`). .NET: `MyDataIdentitiesTests.cs`. `user-1` (Anna, on the gateway's address) is the identity in
use; the others are written to the folders below `users` as an app writes them.

Adaptations: folders instead of IndexedDB databases; the host's callback is `use_host_data_removal`; the TypeScript
`TypeError` for an identity that a fresh listing does not hold is a `ValueError` here (a value that is no identity at all stays a
`TypeError`).

Not portable:
- "an identity never carries its tenant or user id where a panel could show them": the TypeScript object hides the tenant and
  the user behind `principalOf` and a frozen copy; the Python identity holds its folder name, which is derived from the user id
  and never shown (`repr=False`); `test_an_identity_does_not_show_its_folder_in_its_text` in `test_my_data_identities.py`.
- "the names of the databases it reads" (`parseStoreName`, `principalOf`: three cases): the names of IndexedDB databases.
- "removing everything takes the ticked identities' databases and localStorage keys, and only theirs" and "the host's own data per
  identity goes for the identity in use and the ticked ones, never the SDK's names (rc.4)": `localStorage` keys and database names
  are a browser's; the identities' folders are tested in `test_my_data_identities.py`.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from fadenstack.agents import data_rights
from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder, AppDescription
from fadenstack.agents.my_data import DataScope, MyDataOptions
from fadenstack.agents.my_data_identities import HostDataRemoval, MyDataIdentity
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeReply

from .agent_level_support import USERS, agent_for, kept_id
from .my_data_support import PROTECTOR, folder_of, seed_record, write

APP_A = "Word add-in"
AGENT_A = "docs"
AGENT_B = "desktop-assistant"
EARLIER = "https://ai.example.test/"
LONG_AGO = datetime(2026, 10, 1, 9, 0, 0, tzinfo=UTC)
RECENT = datetime(2026, 11, 12, 9, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def gateway() -> FakeGateway:
    return FakeGateway(
        users=USERS,
        principal=True,
        model=lambda _request: FakeReply(text="Done."),
        agents=[FakeAgent(slug=AGENT_A), FakeAgent(slug=AGENT_B)],
    )


async def _approve(_request: ApprovalRequest) -> ApprovalDecision:
    return ApprovalDecision.approve_always()


async def anna(gw: FakeGateway, host: list[HostDataRemoval] | None = None) -> FadenstackAgent:
    """Anna on the gateway's address, the identity in use; `host` collects what a host's removal is told."""

    async def removal(told: HostDataRemoval) -> int:
        assert host is not None
        host.append(told)
        return 0

    def configure(builder: AgentBuilder) -> AgentBuilder:
        builder.use_approvals(_approve).use_secret_protector(PROTECTOR).describe_app(AppDescription(name=APP_A))
        return builder.use_host_data_removal(removal) if host is not None else builder

    return await agent_for(gw, "anna@example.com", configure, agent=AGENT_A, memory_sessions=False)


def chats(user: str, agent: str, count: int) -> None:
    for i in range(count):
        write(os.path.join(folder_of(user), "sessions", paths.safe_name(agent)), f"s{i}.jsonl", "{}\n")


def has(user: str) -> bool:
    return os.path.isdir(folder_of(user))


def seed_all() -> None:
    """The own AI (3 chats of app A, no server), a server account (2 chats, recorded server), an earlier connection (1 chat, no
    address), another app's only (4 chats)."""
    chats("standalone", AGENT_A, 3)
    seed_record(folder_of("standalone"), APP_A, AGENT_A, at=RECENT)
    chats("user-2", AGENT_A, 2)
    seed_record(folder_of("user-2"), APP_A, AGENT_A, server=EARLIER, at=RECENT)
    chats("user-3", AGENT_A, 1)
    old = LONG_AGO.timestamp()
    os.utime(os.path.join(folder_of("user-3"), "sessions"), (old, old))
    chats("user-4", AGENT_B, 4)
    seed_record(folder_of("user-4"), "Desktop agent", AGENT_B, at=LONG_AGO)


def chats_of(user: str, agent: str) -> int:
    folder = os.path.join(folder_of(user), "sessions", paths.safe_name(agent))
    return len(os.listdir(folder)) if os.path.isdir(folder) else 0


async def test_this_apps_removal_lists_the_own_ai_first_then_the_server_accounts_never_the_identity_in_use() -> None:
    a = await anna(gateway())
    await a.start()
    seed_all()

    listed = await a.my_data_identities(DataScope.THIS_APP)

    assert [(i.is_own_ai, i.server, i.chats) for i in listed] == [(True, None, 3), (False, EARLIER, 2), (False, None, 1)]
    assert all(i.agents == (AGENT_A,) for i in listed)


async def test_removing_everything_lists_every_identity_with_data_and_counts_all_their_chats() -> None:
    a = await anna(gateway())
    await a.start()
    seed_all()

    listed = await a.my_data_identities(DataScope.ALL_APPS)

    assert [i.chats for i in listed] == [3, 2, 1, 4]  # the own AI first, then the newest used first
    assert listed[-1].agents == ()  # this app has no agent there


async def test_the_agent_records_the_server_it_connects_to_and_the_own_ai_records_none() -> None:
    gw = gateway()
    a = await anna(gw)
    await a.start()

    with open(os.path.join(folder_of(kept_id("user-1")), "apps", f"{APP_A}.json"), encoding="utf-8") as stream:  # noqa: ASYNC230
        record = json.load(stream)
    assert record["app"] == APP_A
    assert record["server"].rstrip("/") == gw.server_url.rstrip("/")
    seed_record(folder_of("standalone"), APP_A, AGENT_A)
    with open(os.path.join(folder_of("standalone"), "apps", f"{APP_A}.json"), encoding="utf-8") as stream:  # noqa: ASYNC230
        assert "server" not in json.load(stream)


async def test_without_a_tick_nothing_of_another_identity_goes() -> None:
    a = await anna(gateway())
    await a.start()
    seed_all()

    deletion = await a.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))

    assert deletion.other_identities_removed == 0
    assert all(has(user) for user in ("standalone", "user-2", "user-3", "user-4"))


async def test_only_the_ticked_identity_loses_this_apps_data_the_others_keep_theirs() -> None:
    a = await anna(gateway())
    await a.start()
    seed_all()
    ticked = [i for i in await a.my_data_identities(DataScope.THIS_APP) if i.server == EARLIER]

    deletion = await a.delete_my_data(MyDataOptions(scope=DataScope.THIS_APP, also_for=tuple(ticked)))

    assert deletion.other_identities_removed == 1
    assert chats_of("user-2", AGENT_A) == 0
    assert chats_of("standalone", AGENT_A) == 3
    assert chats_of("user-3", AGENT_A) == 1
    assert chats_of("user-4", AGENT_B) == 4


async def test_one_identity_that_cannot_go_does_not_stop_the_others_and_the_result_names_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a = await anna(gateway())
    await a.start()
    seed_all()
    ticked = await a.my_data_identities(DataScope.ALL_APPS)
    in_use = next(i for i in ticked if i.folder == "user-2")
    real = data_rights.remove_identity

    def remove(identity: MyDataIdentity, *args: object) -> tuple[int, int]:
        if identity.folder == in_use.folder:
            raise PermissionError("in use")  # Windows: another app holds a file of it open
        return real(identity, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(data_rights, "remove_identity", remove)
    deletion = await a.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS, also_for=tuple(ticked)))

    assert deletion.other_identities_removed == len(ticked) - 1
    assert deletion.other_identities_left == (in_use,)
    assert has("user-2")
    assert not any(has(user) for user in ("standalone", "user-3", "user-4"))


async def test_an_identity_a_fresh_listing_does_not_hold_is_refused_and_nothing_is_removed() -> None:
    a = await anna(gateway())
    await a.start()
    seed_all()
    chats(kept_id("user-1"), AGENT_A, 2)
    listed = await a.my_data_identities(DataScope.THIS_APP)
    made = MyDataIdentity(folder="user-9", is_own_ai=False, chats=0)

    for bad, error in ((made, ValueError), ("u-2", TypeError), (None, TypeError)):
        with pytest.raises(error):
            await a.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS, also_for=(listed[0], bad)))  # type: ignore[arg-type]
    assert chats_of(kept_id("user-1"), AGENT_A) == 2  # not even the identity in use, or the valid one before the refused one
    assert chats_of("standalone", AGENT_A) == 3


async def test_an_identity_whose_data_went_since_the_listing_is_refused_with_nothing_removed() -> None:
    a = await anna(gateway())
    await a.start()
    seed_all()
    listed = await a.my_data_identities(DataScope.THIS_APP)
    for each in os.listdir(folder_of("user-2")):
        for where, _, files in os.walk(os.path.join(folder_of("user-2"), each), topdown=False):
            for name in files:
                os.remove(os.path.join(where, name))

    with pytest.raises(ValueError, match="nothing was removed"):
        await a.delete_my_data(MyDataOptions(scope=DataScope.THIS_APP, also_for=(listed[0], listed[1])))

    assert chats_of("standalone", AGENT_A) == 3


async def test_an_identity_must_be_in_the_fresh_listing_of_the_scope_it_is_removed_in() -> None:
    a = await anna(gateway())
    await a.start()
    seed_all()
    for_this_app = await a.my_data_identities(DataScope.THIS_APP)

    # Every identity of this app's listing is also in the all-apps listing: the wider scope holds them.
    wider = await a.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS, also_for=(for_this_app[2],)))
    assert wider.other_identities_removed == 1
    # The other app's identity is not in this app's listing: a this-app removal refuses it.
    for_all = await a.my_data_identities(DataScope.ALL_APPS)
    other_apps = next(i for i in for_all if i.chats == 4)
    with pytest.raises(ValueError, match="nothing was removed"):
        await a.delete_my_data(MyDataOptions(scope=DataScope.THIS_APP, also_for=(other_apps,)))
    assert chats_of("user-4", AGENT_B) == 4


async def test_the_host_learns_which_identities_went_with_their_server_and_agents_and_a_plain_removal_tells_it_of_none() -> None:
    told: list[HostDataRemoval] = []
    a = await anna(gateway(), told)
    await a.start()
    seed_all()
    ticked = [i for i in await a.my_data_identities(DataScope.THIS_APP) if i.server == EARLIER]

    await a.delete_my_data(MyDataOptions(scope=DataScope.THIS_APP, also_for=tuple(ticked)))
    await a.delete_my_data(MyDataOptions(scope=DataScope.THIS_APP))

    assert told[0].scope == DataScope.THIS_APP
    assert [(i.server, i.agents) for i in told[0].other_identities] == [(EARLIER, (AGENT_A,))]
    assert told[1].other_identities == ()


async def test_an_identity_this_app_ran_for_without_a_chat_still_names_its_agent_so_a_host_can_forget_the_sign_in() -> None:
    a = await anna(gateway())
    await a.start()
    seed_record(folder_of("user-2"), APP_A, AGENT_A, server=EARLIER, at=RECENT)  # signed in, no chat

    listed = await a.my_data_identities(DataScope.THIS_APP)

    assert [(i.server, i.chats, i.agents) for i in listed] == [(EARLIER, 0, (AGENT_A,))]


async def test_an_identity_on_the_server_in_use_is_marked_because_its_kept_sign_in_is_the_one_in_use() -> None:
    a = await anna(gateway())  # connected to the gateway's address
    await a.start()
    seed_all()
    chats("user-7", AGENT_A, 1)
    seed_record(folder_of("user-7"), APP_A, AGENT_A, server=gateway().server_url.upper().replace("HTTP", "http"))

    listed = await a.my_data_identities(DataScope.ALL_APPS)

    assert [i.chats for i in listed if i.shares_sign_in_with_current] == [1]
    assert all(isinstance(i.shares_sign_in_with_current, bool) for i in listed)


async def test_the_host_learns_that_a_removed_identity_shares_the_sign_in_in_use() -> None:
    told: list[HostDataRemoval] = []
    gw = gateway()
    a = await anna(gw, told)
    await a.start()
    chats("user-7", AGENT_A, 1)
    seed_record(folder_of("user-7"), APP_A, AGENT_A, server=gw.server_url + "/")

    await a.delete_my_data(
        MyDataOptions(scope=DataScope.THIS_APP, also_for=tuple(await a.my_data_identities(DataScope.THIS_APP)))
    )

    assert [i.shares_sign_in_with_current for i in told[0].other_identities] == [True]


async def test_a_host_callback_written_for_the_scope_alone_still_works() -> None:
    seen: list[DataScope] = []

    async def remove(scope: DataScope) -> int:
        seen.append(scope)
        return 2

    def configure(builder: AgentBuilder) -> AgentBuilder:
        return builder.use_approvals(_approve).use_secret_protector(PROTECTOR).use_host_data(remove)

    a = await agent_for(gateway(), "anna@example.com", configure, agent=AGENT_A, memory_sessions=False)

    deletion = await a.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))

    assert seen == [DataScope.ALL_APPS]
    assert deletion.folders_removed >= 2
