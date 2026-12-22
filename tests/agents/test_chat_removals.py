"""What "Remove my data" took stays gone: an answer still running at the removal goes on on the screen, but it does not write the
chat again (GDPR Art. 17; OWASP ASVS 5.0 V14.2.7). .NET: `ChatRemovalsTests.cs`."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents import chat_removals
from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.tools import ToolCallContext, define_tool
from fadenstack.client import JsonSchema
from fadenstack.client.storage import paths
from fadenstack.client.tools.tool_modes import ToolClass, ToolMode
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeModelRequest, FakeReply, last_tool_results

from .agent_level_support import USERS, agent_for, kept_id
from .my_data_support import PROTECTOR

SECRET = "The merger closes on Friday."


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


SENT: list[str] = []
"""What each model call was sent, as text."""


def _model(request: FakeModelRequest) -> FakeReply:
    SENT.append(str(request.messages))
    if last_tool_results(request):
        return FakeReply(text="Done.")
    return FakeReply(tool_calls=[{"id": "c-1", "name": "wait_page", "arguments": {}}])


class Gate:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def run(self, _args: dict[str, object], _context: ToolCallContext) -> str:
        self.started.set()
        await self.release.wait()
        return "page 7"


async def agent_with(gate: Gate) -> FadenstackAgent:
    tool = define_tool(name="wait_page", tool_class=ToolClass.READ, parameters=JsonSchema(type="object"), run=gate.run)
    gateway = FakeGateway(
        users=USERS,
        principal=True,
        model=_model,
        agents=[FakeAgent(slug="docs", contract=[{"name": "wait_page", "risk": "read"}])],
    )

    def configured(builder: AgentBuilder) -> AgentBuilder:
        return builder.add_tools(tool).use_secret_protector(PROTECTOR)

    agent: FadenstackAgent = await agent_for(gateway, "anna@example.com", configured, memory_sessions=False)
    await agent.start()
    return agent


def chat_files() -> list[str]:
    sessions = os.path.join(paths.user_folder(kept_id("user-1")), "sessions")
    return [name for _, _, names in os.walk(sessions) for name in names]


async def test_an_answer_still_running_at_the_removal_does_not_write_the_chat_again() -> None:
    gate = Gate()
    agent = await agent_with(gate)
    session = await agent.start_session(ToolMode.AUTO)
    turn = asyncio.ensure_future(session.send(SECRET))
    await asyncio.wait_for(gate.started.wait(), 10)

    await agent.delete_my_data()
    assert await agent.list_sessions() == []

    gate.release.set()
    await asyncio.wait_for(turn, 10)  # the answer goes on on the screen
    assert await agent.list_sessions() == []
    assert chat_files() == []

    # The next turn starts the chat over: what was removed does not go to the model or to the disk again.
    SENT.clear()
    await session.send("Hello again.")
    assert SENT
    assert all("Friday" not in sent for sent in SENT)
    [kept] = await agent.list_sessions()
    entries = await agent.session_store.read(agent.slug, kept.id)
    assert all("Friday" not in str(e.data) for e in entries)
    assert any("Hello again." in str(e.data) for e in entries)
    await agent.dispose()


async def test_a_chat_that_was_not_removed_is_written_as_before() -> None:
    gate = Gate()
    gate.release.set()
    agent = await agent_with(gate)
    await (await agent.start_session(ToolMode.AUTO)).send(SECRET)
    [kept] = await agent.list_sessions()
    entries = await agent.session_store.read(agent.slug, kept.id)
    assert any("Friday" in str(e.data) for e in entries)
    await agent.dispose()


def test_a_removal_counts_per_folder_and_agent_and_a_write_from_before_it_is_refused(tmp_path: Path) -> None:
    folder = str(tmp_path / "person")
    before = chat_removals.count(folder, "docs")
    chat_removals.removing(folder, ["docs"])
    assert chat_removals.count(folder, "docs") == before + 1
    assert chat_removals.count(folder, "excel") == chat_removals.count(folder, None)
    written: list[str] = []
    assert not chat_removals.write_now(folder, "docs", before, lambda: written.append("old"))
    assert chat_removals.write_now(folder, "docs", before + 1, lambda: written.append("new"))
    assert chat_removals.write_now(None, "docs", -1, lambda: written.append("host's own store"))
    assert written == ["new", "host's own store"]
