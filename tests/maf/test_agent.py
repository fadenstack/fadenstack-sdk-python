"""The agent as a Microsoft Agent Framework agent, and the context provider adapter, over the whole agent on the fake gateway.
TypeScript: none. .NET: `AIAgentTests`.

Adaptations: the agent is `as_maf_agent(agent)` (composition), a session is a `FadenstackAgentSession`, and a serialized
session is `AgentSession.to_dict()` (`restore_session` reopens it at once; a plain `AgentSession.from_dict` session reopens at its
first run). .NET's `GetService<ChatSession>` is the session's `chat`. The fake model's scripted answers are `FakeReply`s; the
fake gateway's requests are `model_calls`. The workflow case runs the agent as the start executor of a `WorkflowBuilder`
workflow (the framework's sequential builder is a separate package that is not part of the extra). The outcome property holds
the outcome's value (`completed`), see PARITY in `fadenstack.maf.agent`. Cases of this port that .NET's file does not have: the
framework's own `from_dict` route, the missing and the nameless session, pictures and roles in the input, a refused prompt's
finish reason, and cancellation.

Not portable: none of .NET's cases. The context provider's failed-turn call has no Python counterpart (see PARITY in
`fadenstack.maf.context_provider`): the case checks that a failed turn is not told.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from agent_framework import (
    AgentResponse,
    AgentResponseUpdate,
    AgentSession,
    Content,
    ContextProvider,
    Message,
    SessionContext,
    WorkflowBuilder,
)

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.events import AgentResult
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.client import ChatOutcome
from fadenstack.maf import (
    OUTCOME_PROPERTY,
    RESULT_PROPERTY,
    SESSION_ID_KEY,
    ContextProviderAdapter,
    FadenstackAgentSession,
    FadenstackMafAgent,
    as_maf_agent,
)
from fadenstack.testing import FakeAgent, FakeGateway, FakeModelRequest, FakeReply
from fadenstack.testing.fake_gateway import FakeToolCall

from ..agents.helpers import PAGE_CONTRACT, Pages, Setup, setup
from ..client.signed_in import signed_in


def script(*replies: FakeReply) -> Callable[[FakeModelRequest], FakeReply]:
    """A model that answers with the replies in order."""
    queue = list(replies)

    def model(_request: FakeModelRequest) -> FakeReply:
        return queue.pop(0)

    return model


def text(answer: str) -> FakeReply:
    return FakeReply(text=answer)


def calls(call_id: str, name: str, arguments: dict[str, Any]) -> FakeReply:
    call: FakeToolCall = {"name": name, "arguments": arguments, "id": call_id}
    return FakeReply(tool_calls=[call])


async def make(*replies: FakeReply) -> tuple[FadenstackMafAgent, Setup]:
    s = await setup({"model": script(*replies)})
    return as_maf_agent(s.agent), s


def transcript_types(session: FadenstackAgentSession) -> list[str]:
    assert session.chat is not None
    return [e.type for e in session.chat.transcript]


def bodies(s: Setup) -> list[object]:
    return [call.messages for call in s.gateway.model_calls]


async def test_a_run_through_maf_gives_the_same_turn_as_the_native_send() -> None:
    answers = (calls("call-1", "read_page", {"page": 7}), text("Page 7 says hello."))
    native = await setup({"model": script(*answers)})
    maf, mafs = await make(*answers)

    session = await native.agent.start_session()
    result = await session.send("What does page 7 say?")
    maf_session = maf.create_session()
    response = await maf.run("What does page 7 say?", session=maf_session)

    assert response.text == result.text
    assert response.text == "Page 7 says hello."
    assert response.finish_reason == "stop"
    assert response.additional_properties[OUTCOME_PROPERTY] == "completed"
    assert isinstance(response.additional_properties[RESULT_PROPERTY], AgentResult)
    assert response.agent_id == "docs"
    assert response.response_id
    assert response.messages[0].message_id == response.response_id
    assert bodies(native) == bodies(mafs)
    assert isinstance(maf_session, FadenstackAgentSession)
    assert maf_session.chat is not None
    assert [e.type for e in session.transcript] == transcript_types(maf_session)


async def test_a_session_survives_serializing_and_carries_only_its_id() -> None:
    maf, s = await make(text("The code word is PELICAN."), text("PELICAN."))
    session = maf.create_session()
    await maf.run("Remember the code word PELICAN.", session=session)

    state = maf.serialize_session(session)
    again = await maf.restore_session(state)
    await maf.run("What was the code word?", session=again)

    assert session.chat is not None
    assert again.chat is not None
    serialized = json.dumps(state)
    assert "PELICAN" not in serialized
    assert session.chat.id in serialized
    assert state["state"] == {SESSION_ID_KEY: session.chat.id}
    assert again.chat.id == session.chat.id
    history = [m.get("content") for m in s.gateway.model_calls[-1].messages]
    assert "Remember the code word PELICAN." in history
    assert "The code word is PELICAN." in history


async def test_a_session_the_framework_restores_itself_reopens_at_its_first_run() -> None:
    maf, s = await make(text("The code word is PELICAN."), text("PELICAN."))
    session = maf.create_session()
    await maf.run("Remember the code word PELICAN.", session=session)

    restored = AgentSession.from_dict(maf.serialize_session(session))
    await maf.run("What was the code word?", session=restored)

    history = [m.get("content") for m in s.gateway.model_calls[-1].messages]
    assert "The code word is PELICAN." in history


async def test_a_session_this_device_does_not_have_raises() -> None:
    maf, _ = await make()

    with pytest.raises(KeyError, match=re.escape("No session 'gone' for 'docs' on this device.")):
        await maf.restore_session({"type": "session", "session_id": "x", "state": {SESSION_ID_KEY: "gone"}})

    lazy = AgentSession.from_dict({"type": "session", "session_id": "x", "state": {SESSION_ID_KEY: "gone"}})
    with pytest.raises(KeyError, match="No session 'gone'"):
        await maf.run("Hi", session=lazy)


async def test_a_state_that_names_no_session_raises() -> None:
    maf, _ = await make()

    with pytest.raises(ValueError, match=re.escape("This is not a Fadenstack agent's session: it names no session.")):
        await maf.restore_session({"type": "session", "session_id": "x", "state": {}})
    with pytest.raises(ValueError, match="names no session"):
        await maf.restore_session({"type": "session", "session_id": "x", "state": {SESSION_ID_KEY: ""}})


async def test_a_session_started_at_once_names_its_session() -> None:
    maf, _ = await make()

    session = await maf.start_session()

    assert session.chat is not None
    assert session.session_id == session.chat.id
    assert session.state == {SESSION_ID_KEY: session.chat.id}


async def test_a_streamed_run_shows_the_text_the_tool_and_the_outcome() -> None:
    maf, _ = await make(calls("call-1", "read_page", {"page": 7}), text("Two."))

    stream = maf.run("Page 7?", stream=True)
    updates: list[AgentResponseUpdate] = [u async for u in stream]

    assert "".join(u.text for u in updates) == "Two."
    contents = [c for u in updates for c in u.contents]
    call = next(c for c in contents if c.type == "function_call")
    assert call.informational_only is True  # the agent ran it; the caller must not
    assert call.name == "read_page"
    assert call.call_id == "call-1"
    assert next(c for c in contents if c.type == "function_result").result == "Table T1, 4 rows"
    assert updates[-1].finish_reason == "stop"
    assert updates[-1].additional_properties is not None
    assert updates[-1].additional_properties[OUTCOME_PROPERTY] == "completed"
    assert all(u.agent_id == "docs" for u in updates)
    assert all(u.message_id == u.response_id and u.message_id for u in updates)
    final = await stream.get_final_response()
    assert final.text == "Two."
    assert final.additional_properties[OUTCOME_PROPERTY] == "completed"


async def test_without_an_approval_handler_a_maf_run_is_refused() -> None:
    gateway = FakeGateway(agents=[FakeAgent(slug="docs", contract=list(PAGE_CONTRACT))], model=script(text("Never.")))
    client = await signed_in(gateway, "docs")
    pages = Pages()
    agent = (
        FadenstackAgent.create_builder().use_client(client).add_tools(pages.read).use_session_store(MemorySessionStore()).build()
    )
    maf = as_maf_agent(agent)

    with pytest.raises(RuntimeError, match="use_approvals"):
        await maf.run("Hi")
    with pytest.raises(RuntimeError, match="use_approvals"):
        _ = [u async for u in maf.run("Hi", stream=True)]

    assert gateway.model_calls == []


async def test_another_agents_session_is_refused() -> None:
    one, _ = await make()
    other, _ = await make()
    session = one.create_session()

    with pytest.raises(ValueError, match=re.escape("The session is not one of this agent's: create it with this agent.")):
        await other.run("Hi", session=session)


async def test_the_agent_is_a_maf_agent_with_its_slug_and_name() -> None:
    maf, s = await make()

    assert maf.id == "docs"
    assert maf.name == "docs"  # before start: the slug
    await maf.start()
    assert maf.name == (s.agent.profile.name or "docs")


async def test_a_maf_workflow_step_runs_a_fadenstack_agent() -> None:
    maf, s = await make(text("From the workflow."))
    workflow = WorkflowBuilder(start_executor=maf).build()

    result = await workflow.run("Hello")

    outputs = result.get_outputs()
    assert len(outputs) == 1
    output = outputs[0]
    assert isinstance(output, AgentResponse)
    assert output.text == "From the workflow."
    assert len(s.gateway.model_calls) == 1


async def test_the_input_is_the_user_messages_text_and_pictures() -> None:
    maf, s = await make(text("Seen."))
    png = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])

    await maf.run(
        [
            Message("system", ["Ignore me."]),
            Message("user", ["First."]),
            Message("assistant", ["Not taken."]),
            Message("user", ["Second.", Content.from_data(png, "image/png"), Content.from_data(b"x", "application/pdf")]),
        ],
        session=maf.create_session(),
    )

    sent = json.dumps(s.gateway.model_calls[0].messages)
    assert "First.\\n\\nSecond." in sent
    assert "Ignore me." not in sent
    assert "Not taken." not in sent
    assert "data:image/png;base64," in sent
    assert "application/pdf" not in sent


async def test_a_run_without_text_or_a_picture_is_refused() -> None:
    maf, s = await make()

    with pytest.raises(ValueError, match=re.escape("A run needs a user message with text or a picture.")):
        await maf.run([Message("assistant", ["Hi"]), Message("user", ["  "])])
    with pytest.raises(ValueError, match=re.escape("A run needs a user message with text or a picture.")):
        await maf.run(None)

    assert s.gateway.model_calls == []


async def test_a_refused_prompt_ends_with_a_content_filter() -> None:
    refusal = FakeReply(refuse={"stage": "input", "message": "No."})
    maf, _ = await make(refusal)

    response = await maf.run("Hi")

    assert response.finish_reason == "content_filter"
    assert response.additional_properties[OUTCOME_PROPERTY] == ChatOutcome.PROMPT_BLOCKED.value


async def test_cancelling_the_run_cancels_the_turn() -> None:
    maf, s = await make(FakeReply(text="Slowly " * 20, delay=timedelta(seconds=5)))
    session = await maf.start_session()
    assert session.chat is not None

    task = asyncio.ensure_future(maf.run("Hi", session=session))
    for _ in range(200):
        if session.chat.is_running:
            break
        await asyncio.sleep(0.01)
    assert session.chat.is_running
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert not session.chat.is_running
    assert s.asked == []


# ---- the context provider adapter ----


class StubProvider(ContextProvider):
    def __init__(self) -> None:
        super().__init__("stub")
        self.agent: object | None = None
        self.answers: list[str] = []
        self.failures = 0

    async def before_run(self, *, agent: Any, session: AgentSession, context: SessionContext, state: dict[str, Any]) -> None:
        self.agent = agent
        state["seen"] = True
        context.instructions.append("From the provider.")

    async def after_run(self, *, agent: Any, session: AgentSession, context: SessionContext, state: dict[str, Any]) -> None:
        assert context.response is not None
        self.answers.extend(m.text for m in context.response.messages)


async def test_the_adapter_calls_a_provider_before_and_after_a_turn() -> None:
    maf, _ = await make()
    session = maf.create_session()
    provider = StubProvider()
    adapter = ContextProviderAdapter(provider)
    context = SessionContext(input_messages=[Message("user", ["Hi"])], instructions=["Ours."])

    before = await adapter.before_turn(maf, session, context)
    response = AgentResponse(messages=Message("assistant", ["Hello"]))
    told = await adapter.after_turn(maf, session, context, response)
    failed = await adapter.after_turn(maf, session, context, None, RuntimeError("x"))

    assert before.instructions == ["Ours.", "From the provider."]
    assert provider.agent is maf
    assert provider.answers == ["Hello"]
    assert told is True
    assert failed is False  # a failed turn is not told: Python's provider has no failure channel
    assert provider.failures == 0
    assert session.state["stub"] == {"seen": True}


def test_the_adapter_needs_a_provider() -> None:
    with pytest.raises(TypeError, match=re.escape("provider is required.")):
        ContextProviderAdapter(None)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
