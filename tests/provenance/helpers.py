"""What the provenance tests share: a long text, a web editor, an agent with the module on a fake gateway that sends receipts,
and a picture with its marks. TypeScript: `packages/provenance/test/helpers.ts`.

PARITY: TypeScript's `run(tools, call, options)` is `run(tools, tool, args, *, ...)` with the options as keyword parameters:
`provenance` (the gateway's `provenance`), `policy` (the agent's `provenancePolicy`), `agent` (more fields of the fake agent,
`requiredClientModules` as `required_client_modules`), `model` (the gateway's model), `module` (the keyword parameters of
`provenance_module`), `without_module` and `gateway` (more keyword parameters of the fake gateway, `principal` for one).
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fadenstack.agents import AgentTool, FadenstackAgent, MemorySessionStore
from fadenstack.agents.approvals import ApprovalDecision
from fadenstack.agents.session import ChatSession
from fadenstack.agents.transcript import TranscriptEntry
from fadenstack.client import ProvenancePolicy, ToolMode
from fadenstack.client.auth.tokens import login_with_password
from fadenstack.client.client import FadenstackClient
from fadenstack.provenance import SinkInfo, provenance_module
from fadenstack.testing import FakeAgent, FakeGateway, FakeProvenanceOptions
from fadenstack.testing.fake_gateway import FakeModelRequest, FakeReply, last_tool_results

__all__ = ["LONG", "Editor", "Run", "marked_picture", "run"]

LONG = ("The delivery for order 4711 arrives on Friday, and the missing part comes with it. " * 11).strip()
"""About 235 tokens: long enough to be marked under the default threshold of 200."""

_DATA_ATTRIBUTE = re.compile(r'\sdata-[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*="[^"]*"')


class Editor:
    """A web editor (a container: its HTML carries metadata) that keeps everything inserted, or drops `data-` attributes as Gmail
    does."""

    def __init__(self, drops_data_attributes: bool = False, carries: tuple[str, ...] = ("html-attribute", "html-title")) -> None:
        self.html = ""
        self._drops_data_attributes = drops_data_attributes
        self.sink = SinkInfo(kind="html.editor", container=True, carries=carries, read_back=lambda: self.html)

    def insert(self, html: str) -> str:
        self.html += _DATA_ATTRIBUTE.sub("", html) if self._drops_data_attributes else html
        return "inserted"


@dataclass(slots=True)
class Run:
    gateway: FakeGateway
    agent: FadenstackAgent
    session: ChatSession

    def tool_result(self) -> str:
        """The last tool result, as the model got it."""
        found = [e for e in self.session.transcript if e.type == "tool.execution_complete" and e.data.get("origin") == "client"]
        return str(found[-1].data.get("result", "")) if found else ""

    def entries(self, type: str) -> list[TranscriptEntry]:
        return [e for e in self.session.transcript if e.type == type]


async def run(
    tools: list[AgentTool],
    tool: str,
    args: dict[str, object],
    *,
    provenance: FakeProvenanceOptions | None = None,
    policy: ProvenancePolicy | None = None,
    agent: dict[str, Any] | None = None,
    model: Callable[[FakeModelRequest], FakeReply | Awaitable[FakeReply]] | None = None,
    module: dict[str, Any] | None = None,
    without_module: bool = False,
    gateway: dict[str, Any] | None = None,
) -> Run:
    """An agent with `tools` (all in its contract as write tools) and the provenance module, on a fake gateway that sends
    receipts; its model calls `tool` with `args` once, then answers. `session.send` runs one turn."""

    def scripted(request: FakeModelRequest) -> FakeReply:
        if last_tool_results(request):
            return FakeReply(text="Done.")
        return FakeReply(text="", tool_calls=[{"name": tool, "arguments": args}])

    fake_agent = FakeAgent(
        slug="writer",
        contract=[{"name": t.name, "risk": "write"} for t in tools],
        provenance_policy=policy,
        **(agent or {}),
    )
    received = provenance or FakeProvenanceOptions(receipts=True)
    if not received.receipts:
        received = FakeProvenanceOptions(
            enabled=received.enabled,
            down=received.down,
            receipts=True,
            policy=received.policy,
            watermark=received.watermark,
        )
    fake = FakeGateway(agents=[fake_agent], provenance=received, model=model or scripted, **(gateway or {}))
    client, tokens = FadenstackClient.for_agent(server_url=fake.server_url, agent="writer", transport=fake.transport)
    await tokens.sign_in(
        await login_with_password(
            api_url=fake.server_url,
            email="user@example.com",
            password="secret",
            transport=fake.transport,
        ),
        "Test device",
    )

    async def approve(_request: object) -> ApprovalDecision:
        return ApprovalDecision(approved=True)

    builder = FadenstackAgent.create_builder().use_client(client).add_tools(*tools).use_session_store(MemorySessionStore())
    builder = builder.use_approvals(approve)
    if not without_module:
        builder = builder.use(provenance_module(**(module or {})))
    built = builder.build()
    session = await built.start_session(ToolMode.AUTO)
    return Run(gateway=fake, agent=built, session=session)


def marked_picture(c2pa: bool = True, xmp: bool = True) -> bytes:
    """Pretend PNG bytes with a C2PA manifest store (JUMBF, label c2pa) and an XMP packet: what the byte check looks for."""
    parts = ["\x89PNG\r\n\x1a\n", "IHDRfake"]
    if c2pa:
        parts += ["caBX", "\x00\x00\x00\x40jumb\x00\x00\x00\x1ejumdc2pa\x00\x11\x00\x10", "c2pa.manifest"]
    if xmp:
        parts += [
            "iTXtXML:com.adobe.xmp",
            '<x:xmpmeta xmlns:x="adobe:ns:meta/"><Iptc4xmpExt:DigitalSourceType>'
            "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia</Iptc4xmpExt:DigitalSourceType></x:xmpmeta>",
        ]
    parts.append("IDATpixelsIEND")
    return "".join(parts).encode("latin-1")
