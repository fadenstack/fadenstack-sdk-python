"""The reason for declining, and approvals keyed by the source the tool comes from. .NET: `F08ApprovalTests`.
TypeScript: `test/f08.test.ts`.

Not portable:
- "the approval store after the move to sealed records: never reads a plain record planted later, and binds a sealed one to its
  agent and tool": it plants rows in an IndexedDB database with `fake-indexeddb` and seals them with WebCrypto. The Python store
  keeps the .NET SDK's files (PORTING.md section 1); the same two guarantees (a plain record planted later is never read; a sealed
  one copied to another agent or tool answers nothing) are tested on those files in `test_approval_store.py` ("a plain record
  planted later is never read and a sealed one is bound to its agent and tool").
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from fadenstack.agents.approval_store import MemoryApprovalStore, StoredApproval
from fadenstack.agents.approvals import MAX_REASON_CHARS, ApprovalDecision
from fadenstack.client import ToolClass
from fadenstack.testing import FakeModelRequest, FakeReply, last_tool_results

from .approval_support import decisions, once, show
from .approval_support import isolated_storage as isolated_storage  # noqa: PLC0414 -- an autouse fixture
from .helpers import setup

WRITE: dict[str, Any] = {"name": "write_page", "arguments": {"page": 8, "text": "x"}}


async def test_a_reason_for_declining_reaches_the_model_and_the_transcript_cleaned_and_cut() -> None:
    reason = "Not on page 8." + chr(0x202E) + "x" * 700
    told = ""

    def model(request: FakeModelRequest) -> FakeReply:
        nonlocal told
        results = last_tool_results(request)
        if results:
            told = next(iter(results.values()))
            return FakeReply(text="OK.")
        return FakeReply(text="On it.", tool_calls=[WRITE])  # type: ignore[list-item]

    s = await setup({"model": model}, lambda _r: ApprovalDecision.deny(reason))
    session = await s.agent.start_session()

    await session.send("write")

    assert told.startswith(
        "The person declined this call of 'write_page' and it was not run. Do not retry this call unless the person asks for it. "
        "Their reason: Not on page 8.x"
    )
    assert chr(0x202E) not in told
    kept = decisions(session)[0]["reason"]
    assert isinstance(kept, str)
    assert len(kept) == MAX_REASON_CHARS
    assert kept.startswith("Not on page 8.x")


async def test_a_reason_is_not_recorded_for_an_approval() -> None:
    s = await setup({"model": once(WRITE)}, lambda _r: ApprovalDecision.approve())
    session = await s.agent.start_session()
    await session.send("write")
    assert decisions(session)[0].get("reason") is None


@pytest.mark.parametrize(
    ("source", "server", "asked"),
    [("host", None, 0), ("mcp", "old-server", 1), (None, None, 1)],
)
async def test_an_allow_always_from_source_asks_this_many_times(source: str | None, server: str | None, asked: int) -> None:
    approvals = MemoryApprovalStore()
    await approvals.add(
        "docs",
        StoredApproval(
            tool="write_page", tool_class=ToolClass.WRITE, approved_at=datetime.now(UTC), source=source, server=server
        ),
    )
    s = await setup({"model": once(WRITE)}, lambda _r: ApprovalDecision.approve(), lambda b: b.use_approval_store(approvals))
    await (await s.agent.start_session()).send("write")
    assert len(s.asked) == asked


async def test_allow_always_keeps_the_tool_s_source() -> None:
    approvals = MemoryApprovalStore()
    s = await setup(
        {"model": once(WRITE)}, lambda _r: ApprovalDecision.approve_always(), lambda b: b.use_approval_store(approvals)
    )
    await (await s.agent.start_session()).send("write")
    listed = await approvals.list("docs")
    assert len(listed) == 1
    show(listed[0], tool="write_page", source="host")


async def test_allow_for_this_chat_still_lists_the_tool_by_name_and_forgets_it_by_name() -> None:
    s = await setup({"model": once(WRITE)}, lambda _r: ApprovalDecision.approve_for_session())
    session = await s.agent.start_session()
    await session.send("write")
    assert list(session.approved_for_session) == ["write_page"]
    session.reset_approvals("write_page")
    assert len(session.approved_for_session) == 0
