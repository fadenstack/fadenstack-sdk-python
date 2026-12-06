"""The agent as a Microsoft Agent Framework agent: the framework's workflows and hosting run it, and its parts plug in through
the framework's documented contract. It is an additional face, not a new loop: a run is a turn of a `ChatSession`, with the
same tools, approvals, policy and local transcript as a native one. TypeScript: none. .NET: `Fadenstack.Agents`
`FadenstackAgent.Maf.cs` (`FadenstackAgent` as an `AIAgent`, and `FadenstackAgentSession`).

It is built by composition: `as_maf_agent(agent)` wraps a `FadenstackAgent`, and `fadenstack.agents` never imports the
framework.

The contract implemented is Python's: a `BaseAgent` with `run(messages, *, stream, session, function_invocation_kwargs,
client_kwargs)` (an awaitable for a whole answer, a `ResponseStream` of `AgentResponseUpdate` for a streamed one),
`create_session`, and `AgentSession.to_dict()` / `AgentSession.from_dict(...)` for serializing.

PARITY: .NET creates, serializes and deserializes a session asynchronously on the agent. Python's `create_session` is
synchronous and `AgentSession.from_dict` is a class method with no agent, so: `create_session` hands out a session that starts
(or reopens) our own session at its first run; `start_session` and `restore_session` do it at once, and `restore_session`
raises at once for a session this device does not have (a lazy one raises at its first run, with the same text).
PARITY: the outcome property holds the outcome's value (`completed`, as TypeScript and the wire name it); .NET holds the name of
its enum (`Completed`). PARITY: the refusal that asks for an approval handler names `use_approvals` (.NET: `UseApprovals`),
and .NET's `ArgumentException` and `InvalidOperationException` are `ValueError` and `RuntimeError`.
"""

from __future__ import annotations

import asyncio
import contextlib
import weakref
from collections.abc import AsyncIterator, Awaitable, Mapping
from typing import Any, Literal, cast, overload

from agent_framework import (
    AgentResponse,
    AgentResponseUpdate,
    AgentRunInputs,
    AgentSession,
    BaseAgent,
    Content,
    Message,
    ResponseStream,
    UsageDetails,
    normalize_messages,
)

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approvals import DENY_ALL_APPROVALS
from fadenstack.agents.attachments import MessageAttachment, is_picture
from fadenstack.agents.events import (
    AgentEvent,
    AgentResult,
    ReasoningDelta,
    TextDelta,
    ToolCallCompleted,
    ToolCallStarted,
    TurnCompleted,
)
from fadenstack.agents.session import ChatSession
from fadenstack.client import ChatOutcome
from fadenstack.client.chat.types import Usage

__all__ = [
    "OUTCOME_PROPERTY",
    "RESULT_PROPERTY",
    "SESSION_ID_KEY",
    "FadenstackAgentSession",
    "FadenstackMafAgent",
    "as_maf_agent",
]

SESSION_ID_KEY = "fadenstack.session_id"
"""The state key that holds our session's id: the only thing a serialized framework session carries. .NET: `SessionIdKey`."""

OUTCOME_PROPERTY = "fadenstack.outcome"
"""The key of a response's `ChatOutcome` (its value, as text) in its `additional_properties`. .NET: `OutcomeProperty`."""

RESULT_PROPERTY = "fadenstack.result"
"""The key of a response's whole `AgentResult` in its `additional_properties`. .NET: `ResultProperty`."""

_NO_SESSION = "This is not a Fadenstack agent's session: it names no session."
_NOT_OURS = "The session is not one of this agent's: create it with this agent."
_NO_APPROVALS = (
    "Give the agent an approval handler (AgentBuilder.use_approvals) before running it through the Agent Framework: "
    "without one, every call that needs a person is declined."
)
_NO_INPUT = "A run needs a user message with text or a picture."


class FadenstackAgentSession(AgentSession):
    """A `ChatSession` as a framework session: what `FadenstackMafAgent` hands the framework. Its state holds only the session's
    id; the transcript stays in the device's encrypted store. `chat` is the session itself, or None until a lazy session
    (`create_session`) has run. .NET: `FadenstackAgentSession`."""

    def __init__(self, owner: FadenstackAgent, chat: ChatSession | None = None, *, session_id: str | None = None) -> None:
        super().__init__(session_id=chat.id if chat is not None else session_id)
        self.owner = owner
        self.chat: ChatSession | None = None
        if chat is not None:
            self.bind(chat)

    def bind(self, chat: ChatSession) -> None:
        """Ties the framework session to our own session and records its id in the state."""
        self.chat = chat
        self.state[SESSION_ID_KEY] = chat.id


class FadenstackMafAgent(BaseAgent):
    """A `FadenstackAgent` as a framework `BaseAgent`. Its id is the agent's slug; its `name` is the profile's name once the agent
    started (`start`, or a run), the slug before. .NET: `FadenstackAgent` as an `AIAgent`."""

    name: str | None

    def __init__(self, agent: FadenstackAgent) -> None:
        if agent is None:  # pyright: ignore[reportUnnecessaryComparison]
            raise TypeError("agent is required.")
        self._agent = agent
        self._resolving = asyncio.Lock()
        self._opened: weakref.WeakKeyDictionary[AgentSession, ChatSession] = weakref.WeakKeyDictionary()
        super().__init__(id=agent.slug, name=agent.slug)  # the slug before start; `start` sets the profile's name

    @property
    def agent(self) -> FadenstackAgent:
        """The agent this one wraps."""
        return self._agent

    async def start(self) -> None:
        """Starts the agent, so its name is the profile's. A run does it too. .NET: `Name` (from its profile once started)."""
        await self._agent.start()
        self.name = self._agent.profile.name or self._agent.slug

    # ---- sessions ----

    def create_session(self, *, session_id: str | None = None) -> FadenstackAgentSession:
        """A new framework session. It starts one of our own sessions at its first run (see PARITY in the module docstring);
        `start_session` does it at once. .NET: `CreateSessionAsync`."""
        return FadenstackAgentSession(self._agent, session_id=session_id)

    async def start_session(self) -> FadenstackAgentSession:
        """A new framework session that has started one of our own sessions. .NET: `CreateSessionAsync`."""
        return FadenstackAgentSession(self._agent, await self._agent.start_session())

    async def restore_session(self, serialized: Mapping[str, Any]) -> FadenstackAgentSession:
        """Reopens the session a serialized framework session (`AgentSession.to_dict()`) names, from this device's store; one
        this device does not have raises. .NET: `DeserializeSessionAsync`."""
        restored = AgentSession.from_dict(dict(serialized))
        session_id = _session_id_of(restored)
        if session_id is None:
            raise ValueError(_NO_SESSION)
        return FadenstackAgentSession(self._agent, await self._agent.open_session(session_id))

    def serialize_session(self, session: AgentSession) -> dict[str, Any]:
        """Only our session's id: the transcript stays encrypted on the device and is never put into the state.
        .NET: `SerializeSessionAsync`."""
        if not isinstance(session, FadenstackAgentSession):
            raise ValueError("The session is not a Fadenstack agent's.")
        return session.to_dict()

    # ---- runs ----

    @overload
    def run(
        self,
        messages: AgentRunInputs | None = None,
        *,
        stream: Literal[False] = ...,
        session: AgentSession | None = None,
        function_invocation_kwargs: Mapping[str, Any] | None = None,
        client_kwargs: Mapping[str, Any] | None = None,
    ) -> Awaitable[AgentResponse[Any]]: ...

    @overload
    def run(
        self,
        messages: AgentRunInputs | None = None,
        *,
        stream: Literal[True],
        session: AgentSession | None = None,
        function_invocation_kwargs: Mapping[str, Any] | None = None,
        client_kwargs: Mapping[str, Any] | None = None,
    ) -> ResponseStream[AgentResponseUpdate, AgentResponse[Any]]: ...

    def run(
        self,
        messages: AgentRunInputs | None = None,
        *,
        stream: bool = False,
        session: AgentSession | None = None,
        function_invocation_kwargs: Mapping[str, Any] | None = None,
        client_kwargs: Mapping[str, Any] | None = None,
    ) -> Awaitable[AgentResponse[Any]] | ResponseStream[AgentResponseUpdate, AgentResponse[Any]]:
        """A turn of one of our sessions: the user messages' text and pictures are the person's message. The agent keeps its
        own history and instructions, so other roles are not taken, and the framework's per-run options are not used (the
        agent's own policy decides). A whole answer is awaited; with `stream=True` the updates arrive as the turn goes on.
        Cancelling the task cancels the turn. .NET: `RunCoreAsync`, `RunCoreStreamingAsync`."""
        if stream:
            return ResponseStream(
                self._updates(messages, session),
                finalizer=AgentResponse.from_updates,
            )
        return self._respond(messages, session)

    async def _respond(self, messages: AgentRunInputs | None, session: AgentSession | None) -> AgentResponse[Any]:
        chat = await self._chat_of(session)
        text, attachments = _input(messages)
        result = await chat.send(text, attachments=attachments)
        return AgentResponse(
            messages=Message("assistant", [result.text], message_id=result.turn_id),
            response_id=result.turn_id,
            agent_id=self.id,
            usage_details=_usage_details(result.usage),
            finish_reason=_finish(result.outcome),
            additional_properties=_properties(result),
        )

    async def _updates(self, messages: AgentRunInputs | None, session: AgentSession | None) -> AsyncIterator[AgentResponseUpdate]:
        chat = await self._chat_of(session)
        text, attachments = _input(messages)
        async with contextlib.aclosing(chat.stream(text, attachments=attachments)) as events:
            async for event in events:
                update = self._update_of(event)
                if update is not None:
                    yield update

    def _update_of(self, event: AgentEvent) -> AgentResponseUpdate | None:
        role: str
        contents: list[Content]
        finish: str | None = None
        properties: dict[str, Any] | None = None
        match event:
            case TextDelta():
                role, contents = "assistant", [Content.from_text(event.text)]
            case ReasoningDelta():
                role, contents = "assistant", [Content.from_text_reasoning(text=event.text)]
            case ToolCallStarted():
                # The agent runs its tools itself: the calls are for showing, never for the caller to run again.
                role = "assistant"
                contents = [
                    Content.from_function_call(
                        event.call_id, event.name, arguments=dict(event.arguments), informational_only=True
                    )
                ]
            case ToolCallCompleted():
                role, contents = "tool", [Content.from_function_result(event.call_id, result=event.result)]
            case TurnCompleted():
                usage = _usage_details(event.result.usage)
                role = "assistant"
                contents = [Content.from_usage(usage)] if usage is not None else []
                finish = _finish(event.result.outcome)
                properties = _properties(event.result)
            case _:
                return None
        return AgentResponseUpdate(
            contents=contents,
            role=role,
            agent_id=self.id,
            response_id=event.turn_id,
            message_id=event.turn_id,
            finish_reason=finish,  # pyright: ignore[reportArgumentType]
            additional_properties=properties,
        )

    async def _chat_of(self, session: AgentSession | None) -> ChatSession:
        """The session to run in: the one given, which must be this agent's; or a new one. A run through the framework needs the
        app's approval handler: without one every call that needs a person would be declined unseen."""
        if self._agent.settings.approvals is DENY_ALL_APPROVALS:
            raise RuntimeError(_NO_APPROVALS)
        await self.start()
        if session is None:
            return await self._agent.start_session()
        if isinstance(session, FadenstackAgentSession):
            if session.owner is not self._agent or (session.chat is not None and session.chat.agent is not self._agent):
                raise ValueError(_NOT_OURS)
            async with self._resolving:
                if session.chat is None:
                    session.bind(await self._resolve(session))
                return cast("ChatSession", session.chat)
        async with self._resolving:
            known = self._opened.get(session)
            if known is None:
                known = await self._resolve(session)
                self._opened[session] = known
                session.state[SESSION_ID_KEY] = known.id
            return known

    async def _resolve(self, session: AgentSession) -> ChatSession:
        """A lazy session starts our session; one that names a session reopens it from the device's store."""
        session_id = _session_id_of(session)
        if session_id is None:
            return await self._agent.start_session()
        return await self._agent.open_session(session_id)


def as_maf_agent(agent: FadenstackAgent) -> FadenstackMafAgent:
    """The agent as a framework agent: `run`, `create_session`, and the serializing of its sessions."""
    return FadenstackMafAgent(agent)


def _session_id_of(session: AgentSession) -> str | None:
    value = session.state.get(SESSION_ID_KEY)
    return value if isinstance(value, str) and value else None


def _input(messages: AgentRunInputs | None) -> tuple[str, list[MessageAttachment]]:
    """The person's new message from the framework's messages: the text of the user messages, and their pictures as
    attachments. The agent keeps its own history and instructions, so other roles are not taken. .NET: `Input`."""
    users = [m for m in normalize_messages(messages) if m.role == "user"]
    text = "\n\n".join(t for t in (m.text for m in users) if t.strip())
    pictures: list[MessageAttachment] = []
    for message in users:
        for content in message.contents:
            if content.type != "data" or content.uri is None:
                continue
            attachment = MessageAttachment(
                title=f"Picture {len(pictures) + 1}", content=content.uri, media_type=content.media_type, kind="picture"
            )
            if is_picture(attachment):
                pictures.append(attachment)
    if not text and not pictures:
        raise ValueError(_NO_INPUT)
    return text, pictures


def _finish(outcome: ChatOutcome) -> Literal["stop", "content_filter"] | None:
    if outcome in (ChatOutcome.COMPLETED, ChatOutcome.TOOL_DENIED):
        return "stop"
    if outcome in (ChatOutcome.PROMPT_BLOCKED, ChatOutcome.RESPONSE_BLOCKED):
        return "content_filter"
    return None


def _usage_details(usage: Usage | None) -> UsageDetails | None:
    if usage is None:
        return None
    details = UsageDetails(
        input_token_count=usage.prompt_tokens,
        output_token_count=usage.completion_tokens,
        total_token_count=usage.total_tokens,
    )
    if usage.cached_prompt_tokens is not None:
        details["cache_read_input_token_count"] = usage.cached_prompt_tokens
    return details


def _properties(result: AgentResult) -> dict[str, Any]:
    return {OUTCOME_PROPERTY: result.outcome.value, RESULT_PROPERTY: result}
