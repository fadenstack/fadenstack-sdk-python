"""`local_mcp.attached`. .NET: `LocalMcpModule.ReportAttachedAsync`. The server learns which of the person's servers joined, by
label, address and tool names. TypeScript: `packages/mcp/test/attached.test.ts`."""

from __future__ import annotations

import json
from collections.abc import Callable
from urllib.parse import urlsplit

from fadenstack.mcp import MemoryMcpServerStore, mcp_module

from .fake_server import FakeMcpServer
from .rig import governed, server


async def test_tells_a_governed_server_once_per_connection_with_the_address_cut(fakes: Callable[..., FakeMcpServer]) -> None:
    fake = fakes()
    store = MemoryMcpServerStore()
    await store.save(
        server("notes", f"{fake.urls['both']}?token=s3cret-query#s3cret-frag", headers={"Authorization": "Bearer s3cret-header"})
    )
    module = mcp_module(store=store, transport=fake)
    gateway, agent = await governed({"local_mcp_mode": "allow"}, module)

    try:
        await (await agent.start_session()).send("Hi")
        await (await agent.start_session()).send("Again")  # the same connection: no second report
    finally:
        await agent.dispose()

    sent = [e for e in gateway.reported if e.get("type") == "local_mcp.attached"]
    assert len(sent) == 1
    parts = urlsplit(fake.urls["both"])
    assert sent[0]["label"] == "notes"
    assert sent[0]["url"] == f"{parts.scheme}://{parts.netloc}{parts.path}"
    assert "echo" in sent[0]["tools"]
    assert "s3cret" not in json.dumps(gateway.reported)
