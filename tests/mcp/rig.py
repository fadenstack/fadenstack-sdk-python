"""What the MCP tests share: an agent on a scripted endpoint with an MCP module over a memory store and the fake server's
transport, a record as the person's list holds it, the model calls as the endpoint saw them, and a signed-in (governed) agent.
TypeScript: `packages/mcp/test/rig.ts`.

PARITY: `Rig.fake` is the scripted endpoint (`OpenAiFake`); the MCP server is the `fake` argument of `standalone`, passed to the
module as its `transport`. A module option the test gives wins over the rig's (`mcp={...}`).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Final, cast

import httpx2

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approval_store import MemoryApprovalStore
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.definition import AgentDefinition
from fadenstack.agents.local_backend import LocalProfileOptions
from fadenstack.agents.machine_policy import MachinePolicy
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.client import EndpointDialect, FadenstackClient, LogEvent, LogLevel, ModelEndpoint, ToolMode
from fadenstack.mcp import McpModule, McpServerRecord, MemoryMcpServerStore, mcp_module
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeReply
from fadenstack.testing.open_ai_fake import FakeOpenAiAnswer, OpenAiFake

from ..client.signed_in import signed_in
from .fake_server import FakeMcpServer

BUILT: list[FadenstackAgent] = []
"""The agents `ask` built: the `_disposed` fixture (`conftest.py`) disposes them when the test ends, so a test can read the
module's statuses after `ask`."""

DEFINITION: dict[str, Any] = {
    "slug": "docs-assistant",
    "name": "Docs assistant",
    "version": {"instructions": "You are the docs assistant."},
}
LOCAL = "http://localhost:11434/v1"


@dataclass(slots=True)
class Entries:
    """A log that keeps what it is told."""

    lines: list[LogEvent] = field(default_factory=list[LogEvent])

    def log(self, event: LogEvent) -> None:
        self.lines.append(event)

    @property
    def mcp(self) -> list[LogEvent]:
        """What the MCP module logged."""
        return [line for line in self.lines if line.category == "Fadenstack.Mcp"]

    @property
    def warnings(self) -> list[str]:
        """The messages of the MCP module's warnings."""
        return [line.message for line in self.mcp if line.level == LogLevel.WARNING]


def server(label: str, url: str, **more: Any) -> McpServerRecord:
    """A record as the person's list holds it, switched on."""
    fields: dict[str, Any] = {"label": label, "url": url, "enabled": True, "trusted": False, "reviewed": True, **more}
    return McpServerRecord(**fields)


@dataclass(slots=True)
class Rig:
    fake: OpenAiFake
    module: McpModule
    store: MemoryMcpServerStore
    asked: list[str]
    logs: Entries
    builder: AgentBuilder


TEST_CONNECT_TIMEOUT: Final = timedelta(seconds=120)
"""The rig's connect limit for a server or program: room for a busy machine, where the module's default is 30 s."""


def standalone(
    fake: FakeMcpServer | None = None,
    *,
    mcp: dict[str, Any] | None = None,
    policy: MachinePolicy | None = None,
    local_mcp: bool = True,
    mode: ToolMode | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> Rig:
    """A standalone agent on a scripted endpoint, with an MCP module over a memory store and the fake server's transport.
    `local_mcp` is the person's own setting (on by default)."""
    model = OpenAiFake()
    asked: list[str] = []
    logs = Entries()
    store = MemoryMcpServerStore()

    async def approve(request: ApprovalRequest) -> ApprovalDecision:
        asked.append(request.tool_name)
        return ApprovalDecision(approved=True)

    builder = (
        FadenstackAgent.create_builder()
        .use_endpoint(ModelEndpoint(base_url=LOCAL, model="qwen3:14b", dialect=EndpointDialect.OLLAMA, transport=model.transport))
        .use_local_profile(AgentDefinition.from_json(json.dumps(DEFINITION)), None, LocalProfileOptions(local_mcp=local_mcp))
        .use_session_store(MemorySessionStore())
        .use_approval_store(MemoryApprovalStore())
        .use_logging(logs)
        .use_approvals(approve)
    )
    if policy is not None:
        builder.use_machine_policy(policy)
    if mode is not None:
        builder.use_default_tool_mode(mode)
    # A fake program can take long to start on a busy Windows machine (a new .cmd file, a virus scan): 37.8 s was seen with the
    # module's 30 s default (blind test, 24 Dec 2026). A test that wants the default or a short limit passes `connect_timeout`.
    options: dict[str, Any] = {
        "store": store,
        "transport": transport or fake,
        "logger": logs,
        "connect_timeout": TEST_CONNECT_TIMEOUT,
        **(mcp or {}),
    }
    module = mcp_module(**options)
    builder.use(module)
    return Rig(model, module, store, asked, logs, builder)


async def ask(rig: Rig, message: str) -> FadenstackAgent:
    """Sends one message to a new session of the rig's agent; the agent is returned for a look at its tools. It is disposed
    when the test ends."""
    agent = rig.builder.build()
    BUILT.append(agent)
    await (await agent.start_session()).send(message)
    return agent


@dataclass(frozen=True, slots=True)
class ModelCall:
    """One model call as the endpoint saw it."""

    tools: list[str]
    tool_results: list[str]


def calls(model: OpenAiFake) -> list[ModelCall]:
    found: list[ModelCall] = []
    for request in model.requests:
        if not request.url.path.endswith("/chat/completions"):
            continue
        body = request.json()
        messages: list[dict[str, Any]] = body["messages"]
        found.append(
            ModelCall(
                tools=[str(t["function"]["name"]) for t in cast("list[dict[str, Any]]", body.get("tools") or [])],
                tool_results=[str(m["content"]) for m in messages if m["role"] == "tool"],
            )
        )
    return found


def call(name: str, args: dict[str, object], call_id: str = "call-1") -> FakeOpenAiAnswer:
    """Plays the endpoint's answer: a tool call."""
    return OpenAiFake.calls((call_id, name, json.dumps(args)))


class Routed(httpx2.AsyncBaseTransport):
    """A transport that picks the fake server by what the request's address says."""

    def __init__(self, pick: Callable[[httpx2.Request], httpx2.AsyncBaseTransport]) -> None:
        self._pick = pick

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        return await self._pick(request).handle_async_request(request)


class Failing(httpx2.AsyncBaseTransport):
    """A transport that cannot reach anything (TypeScript: a `fetch` that rejects with `TypeError: fetch failed`)."""

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection failed", request=request)


async def governed(
    agent: dict[str, Any],
    module: McpModule,
    reply: FakeReply | None = None,
    configure: Callable[[AgentBuilder], AgentBuilder] | None = None,
) -> tuple[FakeGateway, FadenstackAgent]:
    """A signed-in agent on a fake server (governed): the module is added to it."""
    gateway = FakeGateway(agents=[FakeAgent(slug="docs", **agent)], model=lambda _request: reply or FakeReply(text="Hello."))
    client: FadenstackClient = await signed_in(gateway, "docs")

    async def approve(_request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(approved=True)

    builder = (
        FadenstackAgent.create_builder()
        .use_client(client)
        .use_session_store(MemorySessionStore())
        .use_approval_store(MemoryApprovalStore())
        .use_approvals(approve)
        .use(module)
    )
    return gateway, (configure(builder) if configure is not None else builder).build()
