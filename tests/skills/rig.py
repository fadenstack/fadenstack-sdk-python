"""What the skills tests share: an agent on a scripted endpoint with a skills module, the standard skill, the model calls as the
endpoint saw them, and the Office agent's slide-design skill. TypeScript: `packages/skills/test/rig.ts`.

PARITY: the fixtures are read from `tests/skills/fixtures/`. A skill record with a field the standard does not have is a mapping
with `snake_case` keys (see `fadenstack.skills.skill_rules`); `standard(..., **more)` gives a `SkillDefinition`, and `rec` in a
test makes the mapping.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approval_store import MemoryApprovalStore
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.definition import AgentDefinition
from fadenstack.agents.local_backend import LocalProfileOptions
from fadenstack.agents.machine_policy import MachinePolicy
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.client import EndpointDialect, FadenstackClient, LogEvent, LogLevel, ModelEndpoint, ToolMode
from fadenstack.skills import MemorySkillStore, SkillDefinition, SkillsModule, skills_module
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeReply
from fadenstack.testing.open_ai_fake import OpenAiFake

from ..client.signed_in import signed_in

BASE = "You are the docs assistant."
"""The agent's own instructions in every test."""

DEFINITION: dict[str, Any] = {"slug": "docs-assistant", "name": "Docs assistant", "version": {"instructions": BASE}}
LOCAL = "http://localhost:11434/v1"
FIXTURES = Path(__file__).parent / "fixtures"

HOUSE_BODY = "Always greet the customer by name, then answer in two short paragraphs."
HOUSE_RESOURCE = "Keep the tone warm and never use the word 'unfortunately'."


def standard(
    name: str = "house-style", description: str = "Writes customer replies in the house style.", **more: Any
) -> SkillDefinition:
    """The standard skill of the tests (the .NET tests' `SkillFolders.Standard`): the six fields, a body and a resource."""
    fields: dict[str, Any] = {
        "name": name,
        "description": description,
        "license": "Apache-2.0",
        "compatibility": "any",
        "metadata": {"author": "tests"},
        "allowed_tools": "read_page",
        "body": f"# House style\n{HOUSE_BODY}\n",
        "resources": {"references/tone.md": HOUSE_RESOURCE},
        **more,
    }
    return SkillDefinition(**fields)


@dataclass(frozen=True, slots=True)
class ModelCall:
    """One model call as the endpoint saw it."""

    tools: list[str]
    instructions: str | None
    """The system message the call started with, if any (the agent's instructions, then the skills')."""
    messages: list[dict[str, Any]]
    tool_results: list[str]
    """The text of every tool message, in order."""


def calls(fake: OpenAiFake) -> list[ModelCall]:
    found: list[ModelCall] = []
    for request in fake.requests:
        if not request.url.path.endswith("/chat/completions"):
            continue
        body = request.json()
        messages: list[dict[str, Any]] = body["messages"]
        listed: list[dict[str, Any]] = body.get("tools") or []
        tools: list[str] = [t["function"]["name"] for t in listed]
        first = messages[0] if messages else None
        found.append(
            ModelCall(
                tools=tools,
                instructions=str(first["content"]) if first is not None and first["role"] == "system" else None,
                messages=messages,
                tool_results=[str(m["content"]) for m in messages if m["role"] == "tool"],
            )
        )
    return found


@dataclass(slots=True)
class Entries:
    """A log that keeps what it is told."""

    lines: list[LogEvent] = field(default_factory=list[LogEvent])

    def log(self, event: LogEvent) -> None:
        self.lines.append(event)

    @property
    def warnings(self) -> list[LogEvent]:
        """The skills module's warnings (the agent's own note that it runs without the provenance module is not about skills)."""
        return [line for line in self.lines if line.level == LogLevel.WARNING and line.category == "Fadenstack.Skills"]


@dataclass(slots=True)
class Rig:
    fake: OpenAiFake
    module: SkillsModule | None
    asked: list[str]
    builder: AgentBuilder


def quiet_own_store() -> MemorySkillStore:
    """The person's own skills when a test gives none: one that comes only by name (`activation: manual`). A module with nothing
    but the app's own skills offers no tools and no list (`test_builtin_skills.py`); with this one the tests of the list and the
    tools work as before, and nothing more is listed."""
    store = MemorySkillStore()
    store._skills["person-notes"] = standard("person-notes", "The person's own notes.", faden_yaml="activation: manual\n")
    return store


def standalone(
    *,
    skills: dict[str, Any] | None = None,
    logs: Entries | None = None,
    policy: MachinePolicy | None = None,
    local: LocalProfileOptions | None = None,
    mode: ToolMode | None = None,
    module: SkillsModule | None = None,
    without: bool = False,
) -> Rig:
    """A standalone agent on a scripted endpoint, with a skills module over memory (the person's folder only when a test gives a
    folder store)."""
    fake = OpenAiFake()
    asked: list[str] = []

    async def approve(request: ApprovalRequest) -> ApprovalDecision:
        asked.append(request.tool_name)
        return ApprovalDecision(approved=True)

    builder = (
        FadenstackAgent.create_builder()
        .use_endpoint(ModelEndpoint(base_url=LOCAL, model="qwen3:14b", dialect=EndpointDialect.OLLAMA, transport=fake.transport))
        .use_local_profile(AgentDefinition.from_json(DEFINITION), None, local)
        .use_session_store(MemorySessionStore())
        .use_approval_store(MemoryApprovalStore())
        .use_approvals(approve)
    )
    if logs is not None:
        builder.use_logging(logs)
    if policy is not None:
        builder.use_machine_policy(policy)
    if mode is not None:
        builder.use_default_tool_mode(mode)
    chosen = module
    if chosen is None and not without:
        options: dict[str, Any] = {"store": quiet_own_store(), **(skills or {})}
        if logs is not None:
            options["logger"] = logs
        chosen = skills_module(**options)
    if chosen is not None:
        builder.use(chosen)
    return Rig(fake, chosen, asked, builder)


async def ask(rig: Rig, message: str) -> None:
    """Sends one message to a new session of the rig's agent."""
    agent = rig.builder.build()
    try:
        await (await agent.start_session()).send(message)
    finally:
        await agent.dispose()


def call(name: str, args: dict[str, object], call_id: str = "call-1") -> object:
    """Plays the endpoint's answers: a tool call."""
    import json  # noqa: PLC0415

    return OpenAiFake.calls((call_id, name, json.dumps(args)))


async def governed(
    agent: dict[str, Any],
    module: SkillsModule,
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


def slide_design_yaml() -> str:
    return (FIXTURES / "slide-design" / "faden.yaml").read_text(encoding="utf-8")


def slide_design(with_yaml: bool = True) -> SkillDefinition:
    """The slide-design skill of the Office agent (the fixture), as a skill: its frontmatter's two fields, its body, its
    faden.yaml."""
    text = (FIXTURES / "slide-design" / "SKILL.md").read_text(encoding="utf-8")
    match = re.fullmatch(r"---\n(.*?)\n---\n(.*)", text, re.DOTALL)
    if match is None:
        raise ValueError("The fixture has no frontmatter.")

    def read_field(key: str) -> str:
        found = re.search(f"^{key}: (.*)$", match.group(1), re.MULTILINE)
        assert found is not None
        return found.group(1)

    return SkillDefinition(
        name=read_field("name"),
        description=read_field("description"),
        body=match.group(2),
        faden_yaml=slide_design_yaml() if with_yaml else None,
    )


_ = (MachinePolicy, ToolMode)
