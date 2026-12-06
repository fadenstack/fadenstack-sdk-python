"""What `FadenstackAgent.stop_all()` did: counts, never content. TypeScript: `@fadenstack/agents` `stopAll.ts`. .NET:
`StopAllResult`.
"""

from __future__ import annotations

from dataclasses import dataclass

from fadenstack.client import AgentGrant

__all__ = ["StopAllResult", "add_stop_results", "empty_stop_result", "nothing_ran"]


@dataclass(frozen=True, slots=True)
class StopAllResult:
    """What `FadenstackAgent.stop_all()` did: counts, never content. .NET: `StopAllResult`."""

    turns_stopped: int = 0
    """The turns that were running and were stopped: one per chat that was busy. TypeScript: `turnsStopped`."""
    grants_ended: int = 0
    """The grants that ended: the server's grants of this device (time, work, plan, Bypass) and the tools the person had
    allowed for a chat. Those the server could not be told about (`grants_not_told`) are counted too: they ended on this
    device. TypeScript: `grantsEnded`."""
    chat_approvals_ended: int = 0
    """How many of `grants_ended` are the chats' "for this chat" approvals. TypeScript: `chatApprovalsEnded`."""
    grants_not_told: int = 0
    """The server's grants it could not be told about (offline, or it kept refusing): they ended on this device at once and
    end at their time on the server. TypeScript: `grantsNotTold`."""


def empty_stop_result() -> StopAllResult:
    """The result of a stop that found nothing. TypeScript: `emptyStopResult`."""
    return StopAllResult(0, 0, 0, 0)


def add_stop_results(a: StopAllResult, b: StopAllResult) -> StopAllResult:
    """The sum of two results (several agents). .NET: `StopAllResult.Plus`. TypeScript: `addStopResults`."""
    return StopAllResult(
        turns_stopped=a.turns_stopped + b.turns_stopped,
        grants_ended=a.grants_ended + b.grants_ended,
        chat_approvals_ended=a.chat_approvals_ended + b.chat_approvals_ended,
        grants_not_told=a.grants_not_told + b.grants_not_told,
    )


def nothing_ran(result: StopAllResult) -> bool:
    """Whether nothing ran and nothing was granted. .NET: `StopAllResult.NothingRan`. TypeScript: `nothingRan`."""
    return result.turns_stopped == 0 and result.grants_ended == 0


@dataclass(frozen=True, slots=True)
class StopPlan:
    """Internal: what the part on this device left for the server (not exported by the package)."""

    turns: int
    chat_approvals: int
    grants: list[AgentGrant]
