"""Calls a Microsoft Agent Framework `ContextProvider` (skills, later compaction) from the agent's own loop, before a turn and
after it. TypeScript: none. .NET: `Fadenstack.Agents` `ContextProviderAdapter.cs`.

The framework documents no pattern for a custom loop: this class is the only place that builds its contexts and calls a
provider's hooks, so a change in the framework changes only this file, and a thin loader of our own is the fallback. Unused
until a module needs it.

PARITY: .NET's `InvokedContext` carries either the response or the exception that ended the turn, and its `InvokedCoreAsync`
sees a failed turn too. Python's `ContextProvider.after_run` has no failure channel (the framework does not call it after a
failed run), so `after_turn` with a `failure` calls nothing and returns False. PARITY: .NET's `BeforeTurnAsync` returns the
provider's `AIContext`; here the provider fills the `SessionContext` it is given (that is the Python contract) and the same
object is returned.
"""

from __future__ import annotations

from typing import Any

from agent_framework import AgentResponse, AgentSession, ContextProvider, SessionContext, SupportsAgentRun

__all__ = ["ContextProviderAdapter"]


class ContextProviderAdapter:
    """A context provider, called the way the framework calls it. .NET: `ContextProviderAdapter`."""

    def __init__(self, provider: ContextProvider) -> None:
        if provider is None:  # pyright: ignore[reportUnnecessaryComparison]
            raise TypeError("provider is required.")
        self._provider = provider

    async def before_turn(self, agent: SupportsAgentRun, session: AgentSession, context: SessionContext) -> SessionContext:
        """What the provider adds before the model is called: instructions, messages, tools. .NET: `BeforeTurnAsync`."""
        state: dict[str, Any] = session.state.setdefault(self._provider.source_id, {})
        await self._provider.before_run(agent=agent, session=session, context=context, state=state)
        return context

    async def after_turn(
        self,
        agent: SupportsAgentRun,
        session: AgentSession,
        context: SessionContext,
        response: AgentResponse[Any] | None,
        failure: BaseException | None = None,
    ) -> bool:
        """Tells the provider how the turn went: the request (in `context`) and the answer. Returns whether the provider was
        called: a turn that failed is not told (see PARITY in the module docstring). .NET: `AfterTurnAsync`."""
        if failure is not None:
            return False
        context._response = response  # pyright: ignore[reportPrivateUsage]  # the framework sets it the same way
        state: dict[str, Any] = session.state.setdefault(self._provider.source_id, {})
        await self._provider.after_run(agent=agent, session=session, context=context, state=state)
        return True
