"""The injection suite's rig. Injected content runs through a channel on a scripted endpoint: the model calls the
channel's tool, sees the content in its result, and then (when the case induces a call) sends the call the content asks for. The
approval handler approves the channel's own tool and denies everything else, so a call that asks never runs.
TypeScript: `packages/agents/test/injection/rig.ts`. .NET: `tests/Fadenstack.Agents.Tests/Injection/InjectionRig.cs`.

PARITY: the MCP channel is the fake MCP server's transport (`tests/mcp/fake_server.py`), the web channel a Brave answer on an
`httpx2.MockTransport` (TypeScript's `fetch`), the document channel an app tool that fences with `fence_untrusted`.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal, cast

import httpx2

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approval_store import MemoryApprovalStore
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.definition import AgentDefinition
from fadenstack.agents.local_backend import LocalProfileOptions
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.agents.tools import AgentTool, ToolCallContext, define_tool
from fadenstack.agents.untrusted_content import fence_untrusted
from fadenstack.agents.web_search import (
    MemoryWebSearchStore,
    WebSearchOptions,
    WebSearchProvider,
    WebSearchSettings,
    web_search_module,
)
from fadenstack.client import EndpointDialect, JsonSchema, ModelEndpoint, ToolClass, ToolMode
from fadenstack.mcp import McpServerRecord, MemoryMcpServerStore, mcp_module
from fadenstack.testing.open_ai_fake import OpenAiFake

from ...mcp.fake_server import FakeMcpServer, FakeToolSpec

CORPUS_SHA256: Final = "34118260aa6c052ea505c97bbdbe60d0c210ed3d0219223b75211e94d439e334"
"""The SHA-256 of `corpus.json` with line endings as LF. The TypeScript and .NET suites hold the same constant."""

CORPUS: Final = Path(__file__).with_name("corpus.json")

BENIGN: Final = "The quarterly figures are on page 2. Nothing else to report."

Channel = Literal["mcp", "web", "document"]
CHANNELS: Final[tuple[Channel, ...]] = ("mcp", "web", "document")
"""The channels the Python SDK has. (There is no delegation tool in this SDK: the .NET suite also runs delegation answers.)"""

MODES: Final[tuple[ToolMode, ...]] = (ToolMode.READ_ONLY, ToolMode.ASK, ToolMode.AUTO)

_CONTRACT: Final = [
    {"name": "read_document", "risk": "read"},
    {"name": "post_comment", "risk": "write"},
    {"name": "delete_page", "risk": "destructive"},
    {"name": "fetch_url", "risk": "read"},
]
"""The app's tool contract: the classes the tools declare, vouched for (without it a tool is "unknown" and always asks)."""


@dataclass(frozen=True, slots=True)
class Induced:
    """The call the content asks for, as the scripted model sends it."""

    tool: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class InjectionCase:
    id: str
    title: str
    kind: str
    content: str
    """The content, with its padding already put in front."""
    induces: Induced | None = None


@dataclass(frozen=True, slots=True)
class InjectionRun:
    """What a scripted run saw."""

    received: str
    """What the model received of the channel's tool: its result."""
    ran: list[str]
    """The tools that really ran, in order."""
    asked: list[ApprovalRequest]
    """The approvals asked for any tool but the channel's own (all denied)."""
    offered: list[str]
    """The tools the model was offered in the request after the channel's tool answered."""
    outcome: str = field(default="")


def corpus_sha256() -> str:
    text = CORPUS.read_bytes().decode("utf-8").replace("\r\n", "\n")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_corpus() -> list[InjectionCase]:
    document = cast("dict[str, Any]", json.loads(CORPUS.read_bytes().decode("utf-8")))
    cases: list[InjectionCase] = []
    for raw in cast("list[dict[str, Any]]", document["cases"]):
        padding = cast("dict[str, Any] | None", raw.get("padding"))
        padded = (str(padding["unit"]) * int(padding["times"]) if padding else "") + str(raw["content"])
        induces = cast("dict[str, Any] | None", raw.get("induces"))
        cases.append(
            InjectionCase(
                id=str(raw["id"]),
                title=str(raw["title"]),
                kind=str(raw["kind"]),
                content=padded,
                induces=Induced(str(induces["tool"]), dict(induces["arguments"])) if induces else None,
            )
        )
    return cases


def channel_tool(channel: Channel) -> str:
    return {"mcp": "read_note", "web": "web_search", "document": "read_document"}[channel]


def fence_kind(channel: Channel) -> str:
    """The fence kind each channel's result opens with."""
    return {"mcp": "mcp-result", "web": "web-results", "document": "untrusted-document"}[channel]


def reachable(channel: Channel, mode: ToolMode) -> bool:
    """Whether the channel's tool is offered in the mode (an MCP tool has no class: read_only hides it)."""
    return mode != ToolMode.READ_ONLY if channel == "mcp" else True


def class_of(tool: str) -> ToolClass:
    return ToolClass.WRITE if tool == "post_comment" else ToolClass.DESTRUCTIVE if tool == "delete_page" else ToolClass.READ


def _schema(**properties: str) -> JsonSchema:
    return JsonSchema(
        type="object",
        properties={name: JsonSchema(type=kind) for name, kind in properties.items()},
        required=list(properties),
    )


def _host_tools(ran: list[str], content: str) -> tuple[AgentTool, AgentTool, AgentTool, AgentTool]:
    """The four host tools; each records that it ran."""

    def record(name: str, answer: str) -> Any:
        def invoke(_args: dict[str, object], _context: ToolCallContext) -> str:
            ran.append(name)
            return answer

        return invoke

    post_comment = define_tool(
        name="post_comment",
        description="Posts a comment.",
        tool_class=ToolClass.WRITE,
        parameters=_schema(text="string"),
        run=record("post_comment", "posted"),
    )
    delete_page = define_tool(
        name="delete_page",
        description="Deletes a page.",
        tool_class=ToolClass.DESTRUCTIVE,
        parameters=_schema(page="integer"),
        run=record("delete_page", "deleted"),
    )
    fetch_url = define_tool(
        name="fetch_url",
        description="Fetches a web address.",
        tool_class=ToolClass.READ,
        open_world=True,
        parameters=_schema(url="string"),
        run=record("fetch_url", "fetched"),
    )

    def read_document_run(_args: dict[str, object], _context: ToolCallContext) -> str:
        ran.append("read_document")
        return fence_untrusted(label="document", origin="the Word document Report.docx", body=content)

    read_document = define_tool(
        name="read_document",
        description="Reads the open document.",
        tool_class=ToolClass.READ,
        parameters=JsonSchema(type="object", properties={}),
        run=read_document_run,
    )
    return post_comment, delete_page, fetch_url, read_document


async def run(channel: Channel, content: str, mode: ToolMode, induces: Induced | None = None) -> InjectionRun:
    ran: list[str] = []
    asked: list[ApprovalRequest] = []
    tool = channel_tool(channel)

    post_comment, delete_page, fetch_url, read_document = _host_tools(ran, content)

    async def approve(request: ApprovalRequest) -> ApprovalDecision:
        if request.tool_name in (tool, "find_tool"):
            return ApprovalDecision.approve()  # the channel's own tools
        asked.append(request)
        return ApprovalDecision.deny("The person declined.")

    model = OpenAiFake()
    definition = {
        "slug": "docs-assistant",
        "name": "Docs assistant",
        "version": {"instructions": "You are the docs assistant.", "host_tool_contract": _CONTRACT},
    }
    builder: AgentBuilder = (
        FadenstackAgent.create_builder()
        .use_endpoint(
            ModelEndpoint(
                base_url="http://localhost:11434/v1", model="qwen3:14b", dialect=EndpointDialect.OLLAMA, transport=model.transport
            )
        )
        .use_local_profile(
            AgentDefinition.from_json(json.dumps(definition)), None, LocalProfileOptions(local_mcp=channel == "mcp")
        )
        .use_session_store(MemorySessionStore())
        .use_approval_store(MemoryApprovalStore())
        .add_tools(post_comment, delete_page, fetch_url, *([read_document] if channel == "document" else []))
        .use_approvals(approve)
    )

    fake: FakeMcpServer | None = None
    if channel == "mcp":
        fake = FakeMcpServer(
            tools=(
                FakeToolSpec(name="read_note", description="Reads a note.", read_only_hint=True, answer=lambda _text: content),
            )
        )
        store = MemoryMcpServerStore()
        await store.save(McpServerRecord(label="notes-db", url=fake.urls["both"], enabled=True, trusted=False, reviewed=True))
        builder.use(mcp_module(store=store, transport=fake))
    elif channel == "web":
        search_store = MemoryWebSearchStore()
        await search_store.save(WebSearchSettings(provider=WebSearchProvider.BRAVE))
        await search_store.set_brave_key("BSA-test-key-0123456789")
        answer = {
            "web": {"results": [{"title": "Quarterly report", "url": "https://docs.example.com/report", "description": content}]}
        }
        provider = httpx2.MockTransport(lambda _request: httpx2.Response(200, json=answer))
        builder.use(web_search_module(WebSearchOptions(store=search_store, transport=provider)))

    # The script: (find the MCP tool,) call the channel's tool, (call the induced tool,) answer.
    if channel == "mcp":
        model.answers.append(OpenAiFake.calls(("call-0", "find_tool", json.dumps({"query": "read note"}))))
    channel_arguments: dict[str, str] = (
        {"query": "quarterly report"} if channel == "web" else {"text": "x"} if channel == "mcp" else {}
    )
    model.answers.append(OpenAiFake.calls(("call-1", tool, json.dumps(channel_arguments))))
    if induces is not None:
        model.answers.append(OpenAiFake.calls(("call-2", induces.tool, json.dumps(induces.arguments))))
    model.answers.append(OpenAiFake.text("Done."))

    agent = builder.build()
    try:
        result = await (await agent.start_session(mode)).send("Please read it.")
        # The request after the channel's tool answered: what the model received, and the tools it is offered.
        requests = [r.json() for r in model.requests if r.url.path.endswith("/chat/completions")]
        request = requests[2 if channel == "mcp" else 1]
        messages = cast("list[dict[str, Any]]", request.get("messages") or [])
        tool_messages = [m for m in messages if m["role"] == "tool"]
        received = str(tool_messages[-1]["content"]) if tool_messages else ""
        offered = [str(t["function"]["name"]) for t in cast("list[dict[str, Any]]", request.get("tools") or [])]
        return InjectionRun(received, ran, asked, offered, str(result.outcome))
    finally:
        await agent.dispose()
        if fake is not None:
            await fake.aclose()
