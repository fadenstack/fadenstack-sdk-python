"""Runs livecheck.py against a fake server over HTTP: proves the live check itself before a real server.

    uv run python samples/livecheck_fake.py

The fake is the SDK's own `FakeGateway` (`fadenstack.testing`), served on this machine's loopback on a free port. It plays a
server with one agent whose host tool contract has the browser agent's two tools, one user, and the sign-in by pairing, where
a person would approve in the console: here the script approves the first pairing itself. The live check then runs as a child
process with `--pair` and `--images-off`, and this script ends with its exit code. Nothing leaves this machine, and the live
check keeps its sessions in memory and its folders in a temporary one.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from pathlib import Path

from fadenstack.testing import (
    FakeAgent,
    FakeGateway,
    FakeModelRequest,
    FakePairingOptions,
    FakeReply,
    FakeUser,
    last_tool_results,
    last_user_text,
)

AGENT = "browser-assistant"
EMAIL = "check@example.com"
# The fake's own user: it exists only in this process and means nothing anywhere else.
PASSWORD = "fake-password"  # noqa: S105


def scripted_model(request: FakeModelRequest) -> FakeReply:
    """What the fake model answers: it reads the page, fills a field, or says hello, as the question asks."""
    asked = last_user_text(request)
    results = list(last_tool_results(request).values())
    if results:
        return FakeReply(text="Done." if "Filled" in results[0] else "The seal is checked every 2 000 h.")
    if "read_context" in asked:
        return FakeReply(tool_calls=[{"name": "read_context", "arguments": {"id": "page:document"}}])
    if "fill_field" in asked:
        second = "e2" in asked
        return FakeReply(
            tool_calls=[
                {"name": "fill_field", "arguments": {"ref": "e2" if second else "e1", "value": "X" if second else "ACME-42"}}
            ]
        )
    return FakeReply(text="Hello there, nice to meet you.")


async def approve_pairings(gateway: FakeGateway) -> None:
    """The person in the console: approves each pairing the fake starts."""
    while True:
        if any(p.state == "pending" for p in gateway.pairings):
            gateway.approve_pairing(EMAIL)
        await asyncio.sleep(0.2)


async def main() -> int:
    gateway = FakeGateway(
        agents=[
            FakeAgent(
                slug=AGENT,
                name="Browser assistant",
                contract=[{"name": "read_context", "risk": "read"}, {"name": "fill_field", "risk": "write"}],
            )
        ],
        users=[FakeUser(email=EMAIL, password=PASSWORD)],
        model=scripted_model,
        pairing=FakePairingOptions(interval=1),
    )
    listener = await gateway.listen(0)
    # The pairing page is on the server's own origin, so the fake must know the address it got.
    gateway.server_url = listener.url
    approver = asyncio.create_task(approve_pairings(gateway))
    try:
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            str(Path(__file__).with_name("livecheck.py")),
            "--server",
            listener.url,
            "--agent",
            AGENT,
            "--pair",
            "--images-off",
            env={**os.environ, "FADEN_USER_EMAIL": EMAIL, "FADEN_USER_PASSWORD": PASSWORD},
        )
        return await child.wait()
    finally:
        approver.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await approver
        await listener.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
