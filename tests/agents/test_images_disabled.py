"""Image generation is off in core 0.7.1 (EU AI Act, Article 5): a tool that makes pictures is hidden while the agent has no
pictures (`images_available`), and a refusal with `images_disabled` reaches the model and the person. The .NET SDK's
ImagesDisabledTests. TypeScript: `test/imagesDisabled.test.ts`.

Adaptations: the app's picture tool reads the set-up agent from a holder the test fills (TypeScript: a module-level `current`);
`agent.clock` is a function that returns an aware `datetime`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approval_store import MemoryApprovalStore
from fadenstack.agents.definition import AgentDefinition
from fadenstack.agents.events import AgentEvent, NoticeRaised, ToolCallCompleted
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.agents.tools import ToolCallContext, define_tool
from fadenstack.client import EndpointDialect, ErrorCodes, FadenstackApiError, JsonSchema, ModelEndpoint, ToolClass, ToolMode
from fadenstack.client import is_images_disabled as client_is_images_disabled
from fadenstack.testing import FakeAgent, FakeModel, FakeModelRequest, FakeReply, OpenAiFake

from .helpers import PAGE_CONTRACT, Setup, collect, setup
from .loop_support import always

MODEL_TEXT = "Image generation is turned off in this version (EU AI Act, Article 5). Do not try again."
CONTRACT: Any = [*PAGE_CONTRACT, {"name": "insert_image", "risk": "write"}]

ran: list[str] = []
current: list[Setup] = []


async def _insert_image(args: dict[str, object], _context: ToolCallContext) -> object:
    """An app's picture tool: it asks the server's images route, as the Office add-ins' `insert_image` does."""
    ran.append("insert_image")
    client = current[0].client
    return await client.transport.post(client.transport.gateway("v1/agents/docs/images/generations"), {"prompt": args["prompt"]})


insert_image = define_tool(
    name="insert_image",
    description="Inserts a picture made from a prompt.",
    tool_class=ToolClass.WRITE,
    makes_pictures=True,
    parameters=JsonSchema(type="object", properties={"prompt": JsonSchema(type="string")}, required=["prompt"]),
    run=_insert_image,
)


async def start(images: bool, model: FakeModel, offered: list[list[str]]) -> Setup:
    """Builds the agent; the model is asked each round with the tools it was offered written down."""
    ran.clear()
    current.clear()

    def asked(request: FakeModelRequest) -> FakeReply | Any:
        offered.append(sorted(t.name for t in request.tools))
        return model(request)

    s = await setup(
        {"agents": [FakeAgent(slug="docs", contract=CONTRACT, images=images)], "model": asked},
        configure=lambda b: b.add_tools(insert_image),
    )
    current.append(s)
    return s


def calls_once(*names: str) -> FakeModel:
    def model(request: FakeModelRequest) -> FakeReply:
        if any(m["role"] == "tool" for m in request.messages):
            return FakeReply(text="Done.")
        return FakeReply(
            text="On it.",
            tool_calls=[{"name": n, "id": f"call-{i}", "arguments": {"prompt": "a cat", "page": 7}} for i, n in enumerate(names)],
        )

    return model


def notices(events: list[AgentEvent]) -> list[NoticeRaised]:
    return [e for e in events if isinstance(e, NoticeRaised)]


# -- tools that make pictures ------------------------------------------------------------------------------------------------


async def test_are_offered_when_the_profile_says_images() -> None:
    offered: list[list[str]] = []
    s = await start(True, always(FakeReply(text="Hello.")), offered)
    await (await s.agent.start_session(ToolMode.AUTO)).send("Hi")
    assert s.agent.images_available is True
    assert offered[0] == ["delete_page", "insert_image", "read_page", "write_page"]


async def test_are_hidden_when_the_profile_says_no_images_and_stay_registered() -> None:
    offered: list[list[str]] = []
    s = await start(False, always(FakeReply(text="Hello.")), offered)
    await (await s.agent.start_session(ToolMode.AUTO)).send("Hi")
    assert s.agent.images_available is False
    assert "insert_image" not in offered[0]
    assert "insert_image" in [t.name for t in s.agent.tools]
    assert next(t for t in s.agent.tools if t.name == "insert_image").makes_pictures is True


async def test_are_refused_as_unknown_and_do_not_run_when_a_call_arrives_while_they_are_hidden() -> None:
    offered: list[list[str]] = []
    s = await start(False, calls_once("insert_image"), offered)
    events = await collect((await s.agent.start_session(ToolMode.AUTO)).stream("A cat, please."))
    assert ran == []
    completed = next(e for e in events if isinstance(e, ToolCallCompleted))
    assert (completed.outcome, completed.result) == ("error", "Tool 'insert_image' does not exist here.")
    assert not any(r.path.endswith("/images/generations") for r in s.gateway.requests)


async def test_follow_a_profile_that_flips_images_from_the_next_session_on() -> None:
    offered: list[list[str]] = []
    s = await start(True, always(FakeReply(text="Ok.")), offered)
    now = datetime.now(UTC)
    s.agent.clock = lambda: now
    await (await s.agent.start_session(ToolMode.AUTO)).send("1")
    s.gateway.update_agent("docs", images=False)
    s.agent.clock = lambda: now + timedelta(seconds=61)
    await (await s.agent.start_session(ToolMode.AUTO)).send("2")
    s.gateway.update_agent("docs", images=True)
    s.agent.clock = lambda: now + timedelta(seconds=122)
    await (await s.agent.start_session(ToolMode.AUTO)).send("3")
    assert ["insert_image" in o for o in offered] == [True, False, True]


async def test_are_not_offered_to_a_standalone_agent() -> None:
    fake = OpenAiFake()
    agent = (
        FadenstackAgent.create_builder()
        .use_endpoint(
            ModelEndpoint(
                base_url="http://localhost:11434/v1", model="qwen3:14b", dialect=EndpointDialect.OLLAMA, transport=fake.transport
            )
        )
        .use_local_profile(
            AgentDefinition.from_json(
                {"slug": "docs", "version": {"host_tool_contract": [{"name": "insert_image", "risk": "write"}]}}
            )
        )
        .use_session_store(MemorySessionStore())
        .use_approval_store(MemoryApprovalStore())
        .add_tools(insert_image)
        .build()
    )
    session = await agent.start_session(ToolMode.AUTO)
    assert agent.images_available is False
    assert [t.name for t in agent.offer(ToolMode.AUTO, session)] == []
    assert agent.find("insert_image") is None
    assert [t.name for t in agent.tools] == ["insert_image"]


# -- a refusal with images_disabled ------------------------------------------------------------------------------------------


async def test_tells_the_model_raises_one_notice_per_turn_and_hides_the_picture_tools_from_the_next_round() -> None:
    offered: list[list[str]] = []
    s = await start(True, calls_once("insert_image", "insert_image"), offered)
    session = await s.agent.start_session(ToolMode.AUTO)
    events = await collect(session.stream("A cat and a dog."))

    assert ran == ["insert_image"]  # the second call of the round meets the tool already hidden
    completed = [e for e in events if isinstance(e, ToolCallCompleted)]
    assert [(e.outcome, e.result) for e in completed] == [("error", MODEL_TEXT), ("error", MODEL_TEXT)]
    raised = notices(events)
    assert len(raised) == 1
    assert isinstance(raised[0].turn_id, str)
    notice = raised[0].notice
    assert (notice.outcome, notice.stage, notice.category) == ("images_disabled", "tool", "images")
    assert "Article 5" in notice.message
    assert s.agent.images_available is False
    assert "insert_image" in offered[0]
    assert "insert_image" not in offered[1]  # the round after the refusal

    await session.send("Again?")
    assert "insert_image" not in offered[2]  # and the next turn
    assert len([r for r in s.gateway.requests if r.path.endswith("/images/generations")]) == 1


def test_is_told_apart_from_other_403s_by_the_clients_check() -> None:
    refused = FadenstackApiError(403, "Off.", code="images_disabled", type="invalid_request_error")
    assert [refused.is_images_disabled, client_is_images_disabled(refused), ErrorCodes.IMAGES_DISABLED] == [
        True,
        True,
        "images_disabled",
    ]
    outer = RuntimeError("outer")
    outer.__cause__ = refused
    assert client_is_images_disabled(outer) is True
    assert client_is_images_disabled(FadenstackApiError(403, "No.", code="agent_not_granted", type="permission_error")) is False
    assert client_is_images_disabled(FadenstackApiError(403, "No.")) is False
    assert client_is_images_disabled(FadenstackApiError(400, "Off.", code="images_disabled")) is False
    # Adapted: TypeScript also passes the string "images_disabled"; `is_images_disabled` takes an exception or None here, so a
    # string is refused by the type checker and the case has no Python form.
    assert client_is_images_disabled(None) is False
