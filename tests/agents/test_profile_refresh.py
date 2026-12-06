"""The profile read again when older than a minute at a session's start or opening. TypeScript:
`test/profileRefresh.test.ts`.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from fadenstack.client import FadenstackUnreachableError, ToolMode
from fadenstack.client.models import AgentProfile
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent

from .helpers import PAGE_CONTRACT, Setup, setup


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def profile_reads(s: Setup) -> int:
    return len([r for r in s.gateway.requests if r.path.endswith("/profile")])


def docs() -> dict[str, object]:
    return {"agents": [FakeAgent(slug="docs", contract=list(PAGE_CONTRACT))]}


async def test_is_read_again_only_when_it_is_older_than_a_minute() -> None:
    s = await setup(docs())
    await s.agent.start()
    now = datetime.now(UTC)
    assert profile_reads(s) == 1

    await s.agent.start_session()
    s.agent.clock = lambda: now + timedelta(seconds=59)
    await s.agent.start_session()
    assert profile_reads(s) == 1

    s.agent.clock = lambda: now + timedelta(seconds=61)
    await s.agent.start_session()
    assert profile_reads(s) == 2
    await s.agent.start_session()  # just read: not again
    assert profile_reads(s) == 2


async def test_brings_a_ceiling_an_administrator_lowered_and_a_tools_new_class_to_the_next_session_without_a_restart() -> None:
    s = await setup(docs())
    first = await s.agent.start_session()
    write = s.agent.find("write_page")
    assert write is not None
    assert [str(s.agent.ceiling), str(write.tool_class), str(first.effective_tool_mode)] == ["auto", "write", "ask"]

    s.gateway.update_agent(
        "docs",
        ceiling="read_only",
        contract=[{**c, "risk": "destructive"} if c["name"] == "write_page" else c for c in PAGE_CONTRACT],
    )
    now = datetime.now(UTC)
    s.agent.clock = lambda: now + timedelta(seconds=61)
    second = await s.agent.start_session(ToolMode.ASK)

    write = s.agent.find("write_page")
    assert write is not None
    assert [str(s.agent.ceiling), str(write.tool_class), str(second.effective_tool_mode)] == [
        "read_only",
        "destructive",
        "read_only",
    ]


async def test_is_read_again_when_a_session_is_opened() -> None:
    s = await setup(docs())
    session = await s.agent.start_session(ToolMode.ASK)
    await session.send("Hi.")
    s.gateway.update_agent("docs", ceiling="read_only")
    now = datetime.now(UTC)
    s.agent.clock = lambda: now + timedelta(seconds=61)

    reopened = await s.agent.open_session(session.id)

    assert [str(s.agent.ceiling), str(reopened.effective_tool_mode)] == ["read_only", "read_only"]


async def test_stays_as_it_was_when_the_server_cannot_be_reached_and_a_session_still_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = await setup(docs())
    await s.agent.start()
    assert s.client.agent is not None

    async def down() -> AgentProfile:
        raise FadenstackUnreachableError("down")

    monkeypatch.setattr(s.client.agent, "get_profile", down)
    now = datetime.now(UTC)
    s.agent.clock = lambda: now + timedelta(seconds=61)

    session = await s.agent.start_session(ToolMode.ASK)

    assert [str(session.effective_tool_mode), str(s.agent.ceiling)] == ["ask", "auto"]


async def test_refuses_a_profile_of_another_signed_in_user_the_stores_and_grants_are_the_first_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = await setup({"principal": True, **docs()})
    await s.agent.start()
    real = s.agent.profile
    assert s.client.agent is not None
    assert real.principal is not None
    other = replace(real, principal=replace(real.principal, user_id="user-9"))

    async def another() -> AgentProfile:
        return other

    monkeypatch.setattr(s.client.agent, "get_profile", another)
    now = datetime.now(UTC)
    s.agent.clock = lambda: now + timedelta(seconds=61)

    with pytest.raises(Exception, match="signed-in user changed"):
        await s.agent.start_session()
