"""Export and removal never follow a folder link: a symbolic link or, on Windows, a junction in a person's folder could lead to
another person's data or anywhere on the disk. Each folder is listed exactly; a link goes as itself and is named in the export's
README (OWASP ASVS 5.0 V5.3.2). .NET: `DataRightsTests.cs`, `OwnAiPersonsTests.cs`."""

from __future__ import annotations

import importlib
import io
import os
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents import person_folders as person_folders_of
from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.my_data import DataScope, MyDataOptions
from fadenstack.client.storage import paths
from fadenstack.client.tools.tool_modes import ToolMode
from fadenstack.testing import FakeGateway

from .agent_level_support import agent_for, gateway_with, kept_id
from .my_data_support import PROTECTOR, seed_record

SECRET = "Ben's merger closes on Friday."


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def link_folder(target: str, link: str) -> None:
    """A junction on Windows (no privilege needed), a symbolic link elsewhere."""
    if sys.platform == "win32":
        importlib.import_module("_winapi").CreateJunction(target, link)
    else:
        os.symlink(target, link, target_is_directory=True)


async def agent_of(gateway: FakeGateway, email: str) -> FadenstackAgent:
    def configured(builder: AgentBuilder) -> AgentBuilder:
        return builder.use_secret_protector(PROTECTOR)

    agent: FadenstackAgent = await agent_for(gateway, email, configured, memory_sessions=False)
    await agent.start()
    return agent


async def export_of(agent: FadenstackAgent) -> dict[str, str]:
    data = io.BytesIO()
    await agent.export_my_data(data, MyDataOptions(scope=DataScope.ALL_APPS))
    data.seek(0)
    with zipfile.ZipFile(data) as archive:
        return {name: archive.read(name).decode("utf-8") for name in archive.namelist()}


def anna() -> str:
    return paths.user_folder(kept_id("user-1"))


def ben() -> str:
    return paths.user_folder(kept_id("user-2"))


async def bens_chat(gateway: FakeGateway) -> None:
    agent = await agent_of(gateway, "ben@example.com")
    await (await agent.start_session(ToolMode.ASK)).send(SECRET)
    await agent.dispose()


def bens_skill() -> str:
    folder = os.path.join(ben(), "skills", "secret")
    os.makedirs(folder)
    Path(folder, "SKILL.md").write_text("---\nname: secret\n---\nBen's own skill.\n", encoding="utf-8")
    return folder


async def test_the_export_lists_a_link_in_the_persons_folder_and_never_follows_it() -> None:
    gateway = gateway_with()
    agent = await agent_of(gateway, "anna@example.com")
    os.makedirs(os.path.join(anna(), "skills"), exist_ok=True)
    link_folder(bens_skill(), os.path.join(anna(), "skills", "bens"))

    exported = await export_of(agent)

    assert not any(name.startswith("skills/bens") for name in exported)
    assert all("Ben's own skill" not in text for text in exported.values())
    assert "skills/bens" in exported["README.txt"]
    await agent.dispose()


async def test_a_store_reached_through_a_link_is_not_read() -> None:
    gateway = gateway_with()
    await bens_chat(gateway)
    agent = await agent_of(gateway, "anna@example.com")
    sessions = os.path.join(anna(), "sessions")
    os.makedirs(sessions, exist_ok=True)
    if os.path.isdir(os.path.join(sessions, "docs")):  # noqa: ASYNC240
        os.rmdir(os.path.join(sessions, "docs"))  # Anna's own, empty: no chat yet
    link_folder(os.path.join(ben(), "sessions", "docs"), os.path.join(sessions, "docs"))

    exported = await export_of(agent)

    assert not any(name.startswith("sessions/") for name in exported)
    assert all("Friday" not in text for text in exported.values())
    assert "sessions/docs" in exported["README.txt"]
    await agent.dispose()


async def test_a_persons_folder_that_is_a_link_itself_is_not_read() -> None:
    gateway = gateway_with()
    await bens_chat(gateway)
    agent = await agent_of(gateway, "anna@example.com")
    os.rename(anna(), anna() + ".moved")
    link_folder(ben(), anna())

    exported = await export_of(agent)

    assert not any(name.startswith("sessions/") for name in exported)
    assert all("Friday" not in text for text in exported.values())
    assert "(your whole folder)" in exported["README.txt"]
    await agent.dispose()


async def test_the_removal_takes_a_link_in_the_persons_folder_and_never_what_it_leads_to() -> None:
    gateway = gateway_with()
    await bens_chat(gateway)
    agent = await agent_of(gateway, "anna@example.com")
    skill = bens_skill()
    os.makedirs(os.path.join(anna(), "skills"), exist_ok=True)
    link_folder(skill, os.path.join(anna(), "skills", "bens"))
    link_folder(os.path.join(ben(), "sessions"), os.path.join(anna(), "bens-sessions"))

    await agent.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))

    assert not os.path.lexists(anna())  # noqa: ASYNC240
    assert os.path.isfile(os.path.join(skill, "SKILL.md"))  # noqa: ASYNC240
    assert len(os.listdir(os.path.join(ben(), "sessions", "docs"))) == 1
    await agent.dispose()


def test_a_folder_below_the_data_root_that_is_a_link_goes_as_itself(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep.txt").write_text("kept", encoding="utf-8")
    inner = Path(paths.data_root(), "users", "x")
    inner.mkdir(parents=True)
    (inner / "own.txt").write_text("own", encoding="utf-8")
    link_folder(str(target), str(inner / "link"))
    link_folder(str(target), str(Path(paths.data_root(), "users", "y")))

    assert paths.delete_under_data(inner)
    assert paths.delete_under_data(Path(paths.data_root(), "users", "y"))

    assert not os.path.lexists(inner)
    assert not os.path.lexists(Path(paths.data_root(), "users", "y"))
    assert (target / "keep.txt").read_text(encoding="utf-8") == "kept"


def test_a_nested_tree_is_removed_deepest_first() -> None:
    top = Path(paths.data_root(), "users", "deep")
    deepest = top
    for i in range(60):
        deepest = deepest / f"{i}"
    deepest.mkdir(parents=True)
    (deepest / "f.txt").write_text("x", encoding="utf-8")
    assert paths.delete_under_data(top)
    assert not top.exists()


async def test_this_apps_removal_removes_nothing_through_a_link_and_counts_it_as_left() -> None:
    gateway = gateway_with()
    await bens_chat(gateway)
    agent = await agent_of(gateway, "anna@example.com")
    seed_record(anna(), "Other app", "excel")  # another app uses Anna's data: only this app's part goes
    sessions = os.path.join(anna(), "sessions")
    os.makedirs(sessions, exist_ok=True)
    if os.path.isdir(os.path.join(sessions, "docs")):  # noqa: ASYNC240
        os.rmdir(os.path.join(sessions, "docs"))
    link_folder(os.path.join(ben(), "sessions", "docs"), os.path.join(sessions, "docs"))

    deletion = await agent.delete_my_data(MyDataOptions(scope=DataScope.THIS_APP))

    assert deletion.other_apps == ("Other app",)
    assert deletion.person_folders_left == 1
    assert len(os.listdir(os.path.join(ben(), "sessions", "docs"))) == 1
    await agent.dispose()


def test_a_persons_folder_that_is_a_link_goes_as_the_link_and_what_it_leads_to_stays(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    (target / "sessions").mkdir(parents=True)
    (target / "sessions" / "s.jsonl").write_text("{}\n", encoding="utf-8")
    folder = os.path.join(paths.data_root(), "users", "linked")
    os.makedirs(os.path.dirname(folder), exist_ok=True)
    link_folder(str(target), folder)

    assert person_folders_of.remove_whole(folder, ["browser"]) == person_folders_of.Removal(0, 1)

    assert not os.path.lexists(folder)
    assert (target / "sessions" / "s.jsonl").is_file()
