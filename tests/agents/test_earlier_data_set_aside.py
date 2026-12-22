"""The notice that earlier data was set aside: true after start while the flag is there, false once the app acknowledged it, and
on the next start. .NET: `EarlierDataSetAsideTests.cs`. The listing and the plain migration skip such folders."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.builder import AgentBuilder, AppDescription
from fadenstack.agents.my_data import DataScope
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


async def new_agent() -> FadenstackAgent:
    gateway = FakeGateway(
        users=USERS, principal=True, model=lambda _request: FakeReply(text="Done."), agents=[FakeAgent(slug=SLUG)]
    )

    def configure(builder: AgentBuilder) -> AgentBuilder:
        return builder.use_secret_protector(PROTECTOR).describe_app(AppDescription(name=APP))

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


async def started() -> FadenstackAgent:
    """A new start in a new process."""
    person_folders.reset_for_tests()
    agent = await new_agent()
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

    def refusing(_path: str) -> None:
        raise PermissionError("access denied")

    monkeypatch.setattr(os, "remove", refusing)
    if call == "shown":
        first.earlier_data_shown()
        assert first.earlier_data_set_aside
    else:
        first.acknowledge_earlier_data_set_aside()
        assert not first.earlier_data_set_aside  # the person dismissed it: gone for this run
    monkeypatch.undo()

    second = await started()
    assert second.earlier_data_set_aside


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
