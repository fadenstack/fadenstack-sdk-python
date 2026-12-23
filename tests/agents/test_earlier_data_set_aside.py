"""The notice that earlier data was set aside: true after start while the flag is there, false once the app acknowledged it, and
on the next start. .NET: `EarlierDataSetAsideTests.cs`. The listing and the plain migration skip such folders."""

from __future__ import annotations

import io
import os
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.builder import AgentBuilder, AppDescription
from fadenstack.agents.my_data import DataScope, MyDataOptions
from fadenstack.agents.my_data_identities import list_identities
from fadenstack.client.storage import paths, person_folders
from fadenstack.client.storage.servers import server_key
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeReply

from .agent_level_support import USERS, agent_for
from .my_data_support import PROTECTOR, write

APP = "Word add-in"
SLUG = "docs"


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    person_folders.reset_for_tests()
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


async def new_agent(app: str = APP) -> FadenstackAgent:
    gateway = FakeGateway(
        users=USERS, principal=True, model=lambda _request: FakeReply(text="Done."), agents=[FakeAgent(slug=SLUG)]
    )

    def configure(builder: AgentBuilder) -> AgentBuilder:
        return builder.use_secret_protector(PROTECTOR).describe_app(AppDescription(name=app))

    return await agent_for(gateway, "anna@example.com", configure, agent=SLUG, memory_sessions=False)


def marked_folder() -> str:
    folder = paths.user_folder("user-1")
    write(folder, "older.txt", "older")
    write(folder, "shared-folder.marker", "marker")
    return folder


async def test_the_notice_is_true_until_it_is_acknowledged_and_false_on_the_next_start() -> None:
    marked_folder()
    first = await new_agent()
    await first.start()

    assert first.earlier_data_set_aside
    assert first.earlier_data_set_aside
    first.acknowledge_earlier_data_set_aside()
    assert not first.earlier_data_set_aside
    first.acknowledge_earlier_data_set_aside()  # gone already: no error
    (aside,) = [n for n in os.listdir(os.path.join(paths.data_root(), "users")) if n.startswith("aside.")]
    assert os.path.isfile(os.path.join(paths.data_root(), "users", aside, "older.txt"))  # noqa: ASYNC240

    person_folders.reset_for_tests()
    second = await new_agent()
    await second.start()
    assert not second.earlier_data_set_aside


async def test_the_notice_stays_true_at_the_next_start_when_it_was_not_acknowledged() -> None:
    marked_folder()
    first = await new_agent()
    await first.start()
    assert first.earlier_data_set_aside

    person_folders.reset_for_tests()
    second = await new_agent()
    await second.start()
    assert second.earlier_data_set_aside


async def started(app: str = APP) -> FadenstackAgent:
    """A new start in a new process."""
    person_folders.reset_for_tests()
    agent = await new_agent(app)
    await agent.start()
    return agent


def other_address_folder() -> str:
    """The same id's folder under another server address."""
    folder = os.path.join(paths.data_root(), "users", f"s.{server_key('https://other.example')}.user-1")
    write(folder, os.path.join("sessions", SLUG, "s0.jsonl"), "{}\n")
    return folder


async def test_a_notice_the_app_showed_stays_for_this_run_and_is_told_for_the_next_start() -> None:
    marked_folder()
    other_address_folder()
    first = await started()
    assert first.earlier_data_set_aside
    assert first.earlier_data_other_address

    first.earlier_data_shown()
    first.earlier_data_shown()  # once is enough: no error
    assert first.earlier_data_set_aside  # until the person dismisses it
    assert first.earlier_data_other_address
    first.acknowledge_earlier_data_other_address()
    assert not first.earlier_data_other_address
    assert first.earlier_data_set_aside

    second = await started()
    assert not second.earlier_data_set_aside
    assert not second.earlier_data_other_address


async def test_a_notice_found_but_never_shown_shows_again_at_the_next_start() -> None:
    other_address_folder()
    first = await started()
    assert first.earlier_data_other_address  # the app ends before it drew the notice

    second = await started()
    assert second.earlier_data_other_address
    second.acknowledge_earlier_data_other_address()  # acknowledging counts as shown

    third = await started()
    assert not third.earlier_data_other_address


@pytest.mark.parametrize("call", ["shown", "acknowledged"])
async def test_a_store_that_refuses_the_told_record_shows_the_notice_again_at_the_next_start(
    call: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    marked_folder()
    first = await started()

    def refusing(_flag: str, _app: str) -> None:
        raise PermissionError("access denied")

    monkeypatch.setattr(person_folders, "mark_told", refusing)
    if call == "shown":
        first.earlier_data_shown()
        assert first.earlier_data_set_aside
    else:
        first.acknowledge_earlier_data_set_aside()
        assert not first.earlier_data_set_aside  # the person dismissed it: gone for this run
    monkeypatch.undo()

    second = await started()
    assert second.earlier_data_set_aside


async def shown_at_start(app: str, *, say_ok: bool = False) -> bool:
    agent = await started(app)
    shown = agent.earlier_data_set_aside
    if say_ok:
        agent.acknowledge_earlier_data_set_aside()
        assert not agent.earlier_data_set_aside
    return shown


async def test_each_app_shows_the_notice_until_the_person_says_ok_in_that_app() -> None:
    # One person, two apps on the device. An OK in one never answers for the other.
    marked_folder()

    assert await shown_at_start("Desktop", say_ok=True)
    assert not await shown_at_start("Desktop")
    assert await shown_at_start(APP)
    assert await shown_at_start(APP, say_ok=True)
    assert not await shown_at_start(APP)
    assert not await shown_at_start("Desktop")


async def test_once_what_was_set_aside_is_gone_no_app_tells_of_it() -> None:
    marked_folder()
    assert await shown_at_start(APP)
    desktop = await started("Desktop")
    assert desktop.earlier_data_set_aside
    (aside,) = [i for i in await desktop.my_data_identities(DataScope.ALL_APPS) if i.set_aside]
    principal = desktop.profile.principal
    assert principal is not None
    flag = person_folders.notice_file(paths.user_folder(principal.user_id))

    assert paths.delete_under_data(os.path.join(paths.data_root(), "users", aside.folder))  # as "Remove my data" takes it

    assert os.path.isfile(flag)  # noqa: ASYNC240 -- the flag stays with the person's data
    assert not desktop.earlier_data_set_aside
    assert not await shown_at_start(APP)


async def export(agent: FadenstackAgent, scope: DataScope) -> zipfile.ZipFile:
    buffer = io.BytesIO()
    await agent.export_my_data(buffer, MyDataOptions(scope=scope))
    return zipfile.ZipFile(io.BytesIO(buffer.getvalue()))


def told_mark(folder: str, app: str) -> str:
    return person_folders.told_file(person_folders.notice_file(folder), paths.safe_name(app))


async def test_export_carries_the_owner_record_the_flag_and_the_apps_mark_at_its_time_and_says_what_each_means() -> None:
    # Compliance (22 Dec): the id hash and the told marks are data about the person; an access export holds them, with times.
    marked_folder()
    desktop = await started("Desktop")
    desktop.acknowledge_earlier_data_set_aside()
    principal = desktop.profile.principal
    assert principal is not None
    folder = paths.user_folder(principal.user_id)
    when = time.mktime((2026, 12, 22, 18, 30, 0, 0, 0, -1))
    os.utime(told_mark(folder, "Desktop"), (when, when))

    archive = await export(desktop, DataScope.ALL_APPS)

    assert archive.read("owner.sha256").decode("ascii") == person_folders.sha256_hex(principal.user_id)
    assert "notices/earlier-data-set-aside" in archive.namelist()
    mark = archive.getinfo(f"notices/told/{paths.safe_name('Desktop')}/earlier-data-set-aside")
    assert mark.date_time == (2026, 12, 22, 18, 30, 0)
    readme = archive.read("README.txt").decode("utf-8")
    assert (
        "- owner.sha256: the SHA-256 of the id whose folder this is: s.<server key>.<your user id> for a server's folder"
        in readme
    )
    assert "  user id for an earlier folder kept in place, the word standalone for your own AI." in readme
    assert "notices/told/<app>/<notice>: that app showed you that notice" in readme
    assert "not known to this version" not in readme


async def test_this_apps_export_carries_its_own_mark_and_leaves_the_shared_files_and_the_other_apps_mark() -> None:
    marked_folder()
    assert await shown_at_start("Desktop", say_ok=True)
    word = await started(APP)
    word.acknowledge_earlier_data_set_aside()

    names = (await export(word, DataScope.THIS_APP)).namelist()

    assert f"notices/told/{paths.safe_name(APP)}/earlier-data-set-aside" in names
    assert f"notices/told/{paths.safe_name('Desktop')}/earlier-data-set-aside" not in names
    assert "owner.sha256" not in names  # shared: the export of all apps holds it
    assert "notices/earlier-data-set-aside" not in names


async def test_nothing_set_aside_means_no_notice() -> None:
    agent = await new_agent()
    assert not agent.earlier_data_set_aside
    await agent.start()
    assert not agent.earlier_data_set_aside


def test_the_listing_offers_folders_that_were_set_aside_and_skips_folders_that_hold_the_shared_marker() -> None:
    users = os.path.join(paths.data_root(), "users")
    for name in ("user-2", "aside.20261201T000000Z.user-9", "user-8"):
        write(os.path.join(users, name), os.path.join("sessions", SLUG, "s0.jsonl"), "{}\n")
    write(os.path.join(users, "user-8"), "shared-folder.marker", "marker")

    listed = list_identities(None, DataScope.ALL_APPS, APP, SLUG)

    assert sorted((i.folder, i.set_aside) for i in listed) == [("aside.20261201T000000Z.user-9", True), ("user-2", False)]
