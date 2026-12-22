"""Chats and "Allow always" kept per signed-in user. Port of the .NET `UserStorageTests`. TypeScript:
`test/userStores.test.ts`.

Adaptations: the stores are the .NET SDK's files (PORTING.md section 1): a person's folder `users/<user>/` of the data root holds
`sessions` and `approvals` where TypeScript has one IndexedDB database per person; a gateway that names no user keeps them in the
shared `sessions` and `approvals` folders of the data root. The bookkeeping folders (`apps`, `audit`: which apps use the person's
data, the record of tool calls) are left out of what the cases list, as TypeScript leaves out their databases.

Not portable: "falls back to memory where there is no IndexedDB" (a device always has files; a store that cannot be written
keeps its data for the run, which `test_file_session_store.py` and `test_approval_store.py` test), and "names a user's database so
that no two users share one" is `test_user_data.py` (the names and the folders of the users, `test_the_names_escape_as_...`).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approval_store import MemoryApprovalStore
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.client import ToolClass, ToolMode
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeModelRequest, FakeReply, last_tool_results

from .agent_level_support import USERS, agent_for, kept_id
from .helpers import PAGE_CONTRACT, Pages
from .my_data_support import PROTECTOR

BOOKKEEPING = {"apps", "audit", "owner.sha256"}


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def model(request: FakeModelRequest) -> FakeReply:
    """The model writes a page once, then answers."""
    if last_tool_results(request):
        return FakeReply(text="Done.")
    return FakeReply(tool_calls=[{"id": "c-1", "name": "write_page", "arguments": {"page": 8, "text": "x"}}])


def gateway_for(principal: bool = True) -> FakeGateway:
    return FakeGateway(
        users=USERS,
        principal=principal,
        model=model,
        agents=[FakeAgent(slug="docs", contract=list(PAGE_CONTRACT))],  # type: ignore[list-item]
    )


async def always(_request: ApprovalRequest) -> ApprovalDecision:
    return ApprovalDecision.approve_always()


async def agent_of(
    gateway: FakeGateway, email: str, configure: Callable[[AgentBuilder], AgentBuilder] | None = None
) -> FadenstackAgent:
    """An agent for `email` on the device the gateway and the temporary data root stand for, the stores left to the SDK."""
    pages = Pages()

    def build(builder: AgentBuilder) -> AgentBuilder:
        builder.add_tools(pages.read, pages.write, pages.delete).use_approvals(always).use_secret_protector(PROTECTOR)
        return configure(builder) if configure is not None else builder

    return await agent_for(gateway, email, build, memory_sessions=False)


def kept_in(folder: str) -> list[str]:
    """What a folder holds, without the bookkeeping folders and the empty ones (a folder made ready for a preference that was
    never set holds nothing)."""
    if not os.path.isdir(folder):
        return []
    return sorted(
        n
        for n in os.listdir(folder)
        if n not in BOOKKEEPING and not (os.path.isdir(os.path.join(folder, n)) and not os.listdir(os.path.join(folder, n)))
    )


async def test_keeps_sessions_and_what_was_allowed_always_in_the_users_own_folder() -> None:
    anna = await agent_of(gateway_for(), "anna@example.com")
    await (await anna.start_session(ToolMode.ASK)).send("write")
    await anna.dispose()

    assert kept_in(paths.user(kept_id("user-1"))) == ["approvals", "sessions"]
    assert kept_in(paths.data_root()) == ["users"]


async def test_never_lets_two_people_in_one_profile_see_each_others_chats_or_what_they_allowed_always() -> None:
    # Before: "always" was keyed by the agent's slug alone, for every Fadenstack user of the browser profile.
    gateway = gateway_for()
    anna = await agent_of(gateway, "anna@example.com")
    await (await anna.start_session(ToolMode.ASK)).send("write")
    assert [len(await anna.list_sessions()), len(await anna.list_approvals())] == [1, 1]
    await anna.dispose()

    ben = await agent_of(gateway, "ben@example.com")
    await ben.start()
    assert await ben.list_approvals() == []
    assert await ben.list_sessions() == []
    await (await ben.start_session(ToolMode.ASK)).send("write")
    await ben.dispose()

    # Anna comes back, with a new agent: hers are still hers, and Ben's reset leaves them alone.
    again = await agent_of(gateway, "anna@example.com")
    assert [len(await again.list_sessions()), len(await again.list_approvals())] == [1, 1]
    bens_again = await agent_of(gateway, "ben@example.com")
    await bens_again.reset_approvals()
    assert await bens_again.list_approvals() == []
    approvals = await again.list_approvals()
    assert [(a.tool, a.tool_class) for a in approvals] == [("write_page", ToolClass.WRITE)]
    await again.dispose()
    await bens_again.dispose()


@pytest.mark.xfail(
    strict=True,
    reason="PARITY: the first user the SDK learns of adopts what an older SDK kept in the shared folders "
    "(.NET UserDataMigration.Adopt); TypeScript moves nothing to a user",
)
async def test_stays_in_the_shared_folders_of_an_older_sdk_from_a_gateway_that_names_no_user_and_moves_nothing_to_a_user() -> (
    None
):
    gateway = gateway_for(principal=False)
    old = await agent_of(gateway, "anna@example.com")
    await (await old.start_session(ToolMode.ASK)).send("write")
    await old.dispose()
    assert kept_in(paths.data_root()) == ["approvals", "sessions"]

    # The same device, now against a gateway that names its users: nobody inherits what was kept before.
    named = gateway_for()
    ben = await agent_of(named, "ben@example.com")
    await ben.start()
    assert [await ben.list_sessions(), await ben.list_approvals()] == [[], []]
    await ben.dispose()


async def test_uses_a_store_the_host_passed_as_it_is_and_needs_no_start_for_it() -> None:
    gateway = gateway_for()
    sessions, approvals = MemorySessionStore(), MemoryApprovalStore()
    agent = await agent_of(gateway, "anna@example.com", lambda b: b.use_session_store(sessions).use_approval_store(approvals))

    assert await agent.list_sessions() == []  # not started, and no profile read for it
    assert not any(r.path.endswith("/profile") for r in gateway.requests)
    await (await agent.start_session(ToolMode.ASK)).send("write")

    assert agent.session_store is sessions
    assert agent.approval_store is approvals
    # The stores are the host's: the person's folder holds neither chats nor "Allow always".
    assert [n for n in kept_in(paths.user(kept_id("user-1"))) if n in ("sessions", "approvals")] == []
    assert len(await agent.list_approvals()) == 1


async def test_starts_the_agent_first_to_list_or_reset_what_it_keeps_itself() -> None:
    agent = await agent_of(gateway_for(), "anna@example.com")

    assert await agent.list_approvals() == []
    assert agent.is_started is True
    await agent.reset_approvals("write_page")  # nothing to forget, nothing thrown
    await agent.dispose()
