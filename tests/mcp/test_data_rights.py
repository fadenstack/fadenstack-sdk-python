"""The person's servers go with the rest of their data on this device (`delete_my_data`), as the skills do. TypeScript:
`packages/mcp/test/dataRights.test.ts`.

PARITY: the TypeScript case lists IndexedDB databases (`fadenstack-mcp:<tenant>:<user>`, `fadenstack-keys:...`); the servers are a
folder of the person's own here (`users/<user>/mcp`), sealed by the secret protector, so the folder is what is looked for. The key
of TypeScript's case is the OS key store's here, not one per user that the removal deletes (`DataDeletion.folders_removed` is
TypeScript's `storesCleared`): the count is of folders and files, and the case checks the folders.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approval_store import MemoryApprovalStore
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.client.storage import paths
from fadenstack.mcp import McpModule, mcp_module
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeReply

from ..agents.agent_level_support import USERS, kept_id, signed_in_as
from ..agents.my_data_support import PROTECTOR
from .fake_server import FakeMcpServer

SECRET = "Bearer s3cret-token-value-0123456789"


def mcp_folder(user: str) -> str:
    return os.path.join(paths.user_folder(kept_id(user)), "mcp")


async def agent_for(gateway: FakeGateway, email: str, module: McpModule) -> FadenstackAgent:
    client = await signed_in_as(gateway, email, "docs")

    async def approve(_request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(approved=True)

    return (
        FadenstackAgent.create_builder()
        .use_client(client)
        .use_session_store(MemorySessionStore())
        .use_approval_store(MemoryApprovalStore())
        .use_approvals(approve)
        .use_secret_protector(PROTECTOR)
        .use(module)
        .build()
    )


async def test_removes_the_users_servers_and_with_their_key_every_header_sealed_in_them_another_users_stay(
    fakes: Callable[..., FakeMcpServer],
) -> None:
    fake = fakes()
    gateway = FakeGateway(
        users=USERS,
        principal=True,
        model=lambda _request: FakeReply(text="Hi."),
        agents=[FakeAgent(slug="docs", local_mcp_mode="allow")],
    )
    bens = mcp_module(transport=fake, protector=PROTECTOR)
    ben = await agent_for(gateway, "ben@example.com", bens)
    await (await ben.start_session()).send("Hi")
    await bens.add("bens", fake.urls["both"], headers={"Authorization": SECRET})
    await ben.dispose()

    annas = mcp_module(transport=fake, protector=PROTECTOR)
    anna = await agent_for(gateway, "anna@example.com", annas)
    await (await anna.start_session()).send("Hi")  # the module learns the principal here
    await annas.add("annas", fake.urls["both"], headers={"Authorization": SECRET}, enabled=True)
    assert os.path.isfile(os.path.join(mcp_folder("user-1"), "servers.dat"))  # noqa: ASYNC240
    assert os.path.isfile(os.path.join(mcp_folder("user-2"), "servers.dat"))  # noqa: ASYNC240
    await (await anna.start_session()).send("Again")
    assert (annas.statuses[0].label, str(annas.statuses[0].state)) == ("annas", "running")

    result = await anna.delete_my_data()

    assert result.folders_removed >= 1
    assert not os.path.exists(mcp_folder("user-1"))  # hers is gone, with the headers sealed in it  # noqa: ASYNC240
    assert os.path.isfile(os.path.join(mcp_folder("user-2"), "servers.dat"))  # Ben's is left  # noqa: ASYNC240
    assert await annas.servers() == []  # and goes on: a new, empty list
    await anna.dispose()

    again = mcp_module(transport=fake, protector=PROTECTOR)
    bens_again = await agent_for(gateway, "ben@example.com", again)
    await (await bens_again.start_session()).send("Hi")
    # Ben's headers still open with Ben's key
    assert [(s.label, dict(s.headers)) for s in await again.servers()] == [("bens", {"Authorization": SECRET})]
    await bens_again.dispose()


async def test_leaves_no_header_value_in_the_folder_it_removes(fakes: Callable[..., FakeMcpServer]) -> None:
    fake = fakes()
    gateway = FakeGateway(
        users=USERS,
        principal=True,
        model=lambda _request: FakeReply(text="Hi."),
        agents=[FakeAgent(slug="docs", local_mcp_mode="allow")],
    )
    module = mcp_module(transport=fake, protector=PROTECTOR)
    agent = await agent_for(gateway, "anna@example.com", module)
    await (await agent.start_session()).send("Hi")
    await module.add("annas", fake.urls["both"], headers={"Authorization": SECRET}, enabled=True)

    found = b""
    for where, _, files in os.walk(mcp_folder("user-1")):
        for name in files:
            with open(os.path.join(where, name), "rb") as stream:  # noqa: ASYNC230
                found += stream.read()

    assert found != b""
    assert b"s3cret" not in found  # the file is sealed whole
    await agent.dispose()
