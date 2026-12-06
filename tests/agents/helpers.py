"""A signed-in agent on the fake gateway, built through the builder, with page tools and approvals answered by a function.
TypeScript: `test/helpers.ts` (`Pages`, `PAGE_CONTRACT`, `setup`, `until`, `collect`, `types`).

`setup(options)` takes the fake gateway's keyword options as a dict (TypeScript: `FakeGatewayOptions`, spread over the default
agent). The narrower stand-ins of `agent_support.py`, `session_support.py` and `grant_support.py` stay for the cases written on
them.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterable, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.events import AgentEvent
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.agents.tools import ToolCallContext, define_tool
from fadenstack.client import JsonSchema, ToolClass
from fadenstack.client.client import FadenstackClient
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeContractEntry

from ..client.signed_in import signed_in

__all__ = ["PAGE_CONTRACT", "Pages", "Setup", "collect", "setup", "types", "until"]


def _page(args: Mapping[str, object]) -> int:
    page = args["page"]
    assert isinstance(page, int)
    return page


class Pages:
    """A page document the tools work on."""

    def __init__(self) -> None:
        self.pages: dict[int, str] = {7: "Table T1, 4 rows", 8: "Figure F2"}
        self.deleted: list[int] = []
        page = JsonSchema(type="integer")
        self.read = define_tool(
            name="read_page",
            description="Reads a page.",
            tool_class=ToolClass.READ,
            parameters=JsonSchema(type="object", properties={"page": page}, required=["page"]),
            run=self._read,
        )
        self.write = define_tool(
            name="write_page",
            tool_class=ToolClass.WRITE,
            parameters=JsonSchema(
                type="object", properties={"page": page, "text": JsonSchema(type="string")}, required=["page", "text"]
            ),
            run=self._write,
        )
        self.delete = define_tool(
            name="delete_page",
            tool_class=ToolClass.DESTRUCTIVE,
            parameters=JsonSchema(type="object", properties={"page": page}, required=["page"]),
            run=self._delete,
        )

    def _read(self, args: dict[str, object], _context: ToolCallContext) -> str:
        page = _page(args)
        return self.pages.get(page, f"No page {page}.")

    def _write(self, args: dict[str, object], _context: ToolCallContext) -> dict[str, object]:
        page = _page(args)
        text = args["text"]
        assert isinstance(text, str)
        self.pages[page] = text
        return {"written": page}

    def _delete(self, args: dict[str, object], _context: ToolCallContext) -> str:
        self.deleted.append(_page(args))
        return "deleted"


PAGE_CONTRACT: list[FakeContractEntry] = [
    {"name": "read_page", "risk": "read"},
    {"name": "write_page", "risk": "write"},
    {"name": "delete_page", "risk": "destructive"},
]
"""The contract the server keeps for the page tools: their classes, vouched for."""


@dataclass(slots=True)
class Setup:
    gateway: FakeGateway
    client: FadenstackClient
    pages: Pages
    store: MemorySessionStore
    asked: list[ApprovalRequest]
    agent: FadenstackAgent


Answer = Callable[[ApprovalRequest], ApprovalDecision | Awaitable[ApprovalDecision]]


def _approve(_request: ApprovalRequest) -> ApprovalDecision:
    return ApprovalDecision(approved=True)


def _as_is(builder: AgentBuilder) -> AgentBuilder:
    return builder


async def setup(
    options: Mapping[str, Any] | None = None,
    answer: Answer = _approve,
    configure: Callable[[AgentBuilder], AgentBuilder] = _as_is,
) -> Setup:
    """A signed-in agent on a fake gateway, with page tools and approvals answered by `answer`."""
    given: dict[str, Any] = {"agents": [FakeAgent(slug="docs", contract=list(PAGE_CONTRACT))], **(options or {})}
    gateway = FakeGateway(**given)
    client = await signed_in(gateway, "docs")
    pages = Pages()
    store = MemorySessionStore()
    asked: list[ApprovalRequest] = []

    async def approvals(request: ApprovalRequest) -> ApprovalDecision:
        asked.append(request)
        decision = answer(request)
        return await decision if inspect.isawaitable(decision) else decision

    builder = (
        FadenstackAgent.create_builder()
        .use_client(client)
        .add_tools(pages.read, pages.write, pages.delete)
        .use_session_store(store)
        .use_approvals(approvals)
    )
    agent = configure(builder).build()
    return Setup(gateway=gateway, client=client, pages=pages, store=store, asked=asked, agent=agent)


async def until(condition: Callable[[], bool]) -> None:
    """Waits until `condition` holds (up to two seconds): for what the agent does in the background."""
    for _ in range(200):
        if condition():
            return
        await asyncio.sleep(0.01)
    if not condition():
        raise TimeoutError("Timed out.")


async def collect(events: AsyncIterable[AgentEvent]) -> list[AgentEvent]:
    return [e async for e in events]


def types(events: Sequence[AgentEvent]) -> list[str]:
    return [e.type for e in events]
