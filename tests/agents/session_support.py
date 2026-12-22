"""An agent's place in the session tests, without the agent: a stand-in that has the members `ChatSession` and its turns
read (`settings`, `session_store`, `reporter`, `audit`, `hooks`, `grants`, `profile`, `find`, `offer`, ...), a store
whose writes can be held and counted, a model whose stream is scripted and records that it was closed, and a reporter
that counts. Not in TypeScript, whose tests build the whole agent (`setup()` of `test/helpers.ts`). `FadenstackAgent` is
a skeleton until a later round; the cases that use this stand-in move to the real agent then (see `grant_support.py`,
which does the same for the grants).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from fadenstack.agents.approvals import DENY_ALL_APPROVALS, ApprovalDecision, ApprovalRequest, PermissionMode
from fadenstack.agents.audit import AuditRecord
from fadenstack.agents.hooks import HookRunner
from fadenstack.agents.session import ChatSession
from fadenstack.agents.tools import AgentTool, ToolRun, define_tool, to_definition
from fadenstack.agents.transcript import TranscriptEntry
from fadenstack.client import ChatMessage, ChatOptions, ToolCall, ToolClass, ToolDefinition, ToolMode
from fadenstack.client.chat.types import ChatUpdate, EventUpdate, FadenstackEvent, FinishUpdate, TextUpdate, ToolCallsUpdate

if TYPE_CHECKING:
    from fadenstack.agents.agent import FadenstackAgent
    from fadenstack.client import AgentGrant

Round = Callable[["FakeChat"], AsyncGenerator[ChatUpdate, None]]
"""One model call's stream, as an async generator the test writes."""


class HeldStore:
    """The device's session store: `disk` is what was written. A write of a type in `hold` waits until `release` is set, and says
    so (`reached`), so a test can stop the turn while that entry is being written."""

    def __init__(self) -> None:
        self.disk: list[TranscriptEntry] = []
        self.hold: set[str] = set()
        self.reached = asyncio.Event()
        self.release = asyncio.Event()

    async def append(self, agent: str, session_id: str, entry: TranscriptEntry) -> None:
        if entry.type in self.hold:
            self.reached.set()
            await self.release.wait()
        self.disk.append(entry)

    @property
    def types(self) -> list[str]:
        return [e.type for e in self.disk]


class CountingReporter:
    def __init__(self) -> None:
        self.flushes = 0
        self.added: list[object] = []

    def add(self, event: object) -> None:
        self.added.append(event)

    async def flush(self) -> None:
        await asyncio.sleep(0)  # a real flush waits for the network
        self.flushes += 1


class RecordingAudit:
    def __init__(self) -> None:
        self.records: list[AuditRecord] = []

    async def append(self, record: AuditRecord) -> None:
        await asyncio.sleep(0)
        self.records.append(record)


class FakeChat:
    """A model: the n-th call of `stream` plays `rounds[n]` (the last one again when there are fewer). `requests` counts the
    calls,
    `closed` the streams that were closed (`aclose` ran)."""

    def __init__(self, *rounds: Round) -> None:
        self.rounds = list(rounds)
        self.requests = 0
        self.closed = 0

    async def stream(
        self, messages: Sequence[ChatMessage], options: ChatOptions | None = None
    ) -> AsyncGenerator[ChatUpdate, None]:
        play = self.rounds[min(self.requests, len(self.rounds) - 1)]
        self.requests += 1
        try:
            async for update in play(self):
                yield update
        finally:
            self.closed += 1


async def says(text: str) -> AsyncGenerator[ChatUpdate, None]:
    yield TextUpdate(text=text)
    yield FinishUpdate(reason="stop")


def answer(text: str) -> Round:
    """A round that writes `text` and ends."""

    def play(chat: FakeChat) -> AsyncGenerator[ChatUpdate, None]:
        return says(text)

    return play


def calls(*names: str) -> Round:
    """A round that asks for one call of each tool in `names`."""

    async def play(chat: FakeChat) -> AsyncGenerator[ChatUpdate, None]:
        yield ToolCallsUpdate(
            calls=[ToolCall(id=f"call-{i}", name=n, arguments_json="{}", arguments={}) for i, n in enumerate(names)]
        )
        yield FinishUpdate(reason="tool_calls")

    return play


def held_by_gateway(approval_id: str = "approval-1") -> Round:
    """A round in which the gateway holds one of its own tools for the person: the event, then nothing until a stop."""

    async def play(chat: FakeChat) -> AsyncGenerator[ChatUpdate, None]:
        value = {"approvalId": approval_id, "toolCallId": "g-1", "toolCallName": "web_search", "message": "Ask first."}
        yield EventUpdate(event=FadenstackEvent(type="CUSTOM", raw={}, name="faden.approval_required", value=value))
        yield FinishUpdate(reason="stop")

    return play


class WaitingApprovals:
    """An approval handler that never answers: the card stays open until the turn is stopped."""

    def __init__(self) -> None:
        self.asked = asyncio.Event()

    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        self.asked.set()
        await asyncio.Event().wait()
        raise AssertionError("never answered")


class RecordingBackend:
    """The server's agent routes, as far as a stopped card reaches them: the answers sent to the gateway."""

    def __init__(self) -> None:
        self.answers: list[tuple[str, bool]] = []

    async def answer_approval(self, approval_id: str, approved: bool, scope: object, digest: str | None) -> None:
        await asyncio.sleep(0)
        self.answers.append((approval_id, approved))


@dataclass(slots=True)
class StubGrants:
    generation: int = 0
    reports: list[tuple[str, list[str]]] = field(default_factory=list[tuple[str, list[str]]])

    def bypass_for(self, conversation_id: str) -> AgentGrant | None:
        return None

    def offers(self, kind: str) -> bool:
        return False

    async def report(self, grant_id: str, calls: Sequence[str]) -> None:
        self.reports.append((grant_id, list(calls)))


class StubAgent:
    """What a session reads of `FadenstackAgent`."""

    def __init__(self, chat: FakeChat, tools: Sequence[AgentTool] = ()) -> None:
        self.slug = "docs"
        self.app_name = "test"
        self.store = HeldStore()
        self.session_store = self.store
        self.chats_folder: str | None = None  # a store of the host's own: a removal leaves it
        self.reporter = CountingReporter()
        self.audit = RecordingAudit()
        self.chat = chat
        self.tools = list(tools)
        self.turned_off = False
        self.ceiling: ToolMode | None = None
        self.reasoning = None
        self.request_effort = None
        self.permission_mode = PermissionMode.ASK
        self.bypass_offered = False
        self.step_up_handler = None
        self.grants = StubGrants()
        self.backend = RecordingBackend()
        self.hooks = HookRunner([], lambda: False, None)
        self.host_tool_policy_checks = False
        self.sends_arguments_hash = False
        self.endpoint_watermark = None
        self.approval_answer_timeout = timedelta(seconds=1)
        self.context = SimpleNamespace()
        self.profile = SimpleNamespace(
            version="1",
            model="model",
            context_length=None,
            thinks_when_off=None,
            features=[],
            principal=None,
            host_tool_contract=[],
            approvals=None,
        )
        self.settings = SimpleNamespace(
            chat=chat,
            logger=None,
            max_rounds=5,
            history_tokens=100_000,
            instructions=None,
            tool_stages=[],
            tool_services={},
            approvals=DENY_ALL_APPROVALS,
            default_mode=None,
        )

    async def refresh_tools(self) -> None:
        await asyncio.sleep(0)

    async def prune_audit_if_due(self) -> None:
        return None

    def find(self, name: str) -> AgentTool | None:
        return next((t for t in self.tools if t.name == name), None)

    def offer(self, mode: ToolMode, session: ChatSession) -> list[ToolDefinition]:
        return [to_definition(t) for t in self.tools]

    def effort_for(self, level: object) -> None:
        return None

    def is_refused_picture_tool(self, name: str) -> bool:
        return False

    def is_gone(self, name: str) -> bool:
        return False

    def mark_turned_off(self) -> None:
        self.turned_off = True

    @property
    def as_agent(self) -> FadenstackAgent:
        return cast("FadenstackAgent", self)

    def session(self, tool_mode: ToolMode = ToolMode.AUTO) -> ChatSession:
        return ChatSession(self.as_agent, "chat-1", [], tool_mode)


def read_tool(name: str, run: ToolRun) -> AgentTool:
    """A host tool that only reads: in Auto mode it runs without asking."""
    return define_tool(name=name, tool_class=ToolClass.READ, run=run)
