"""The innermost chat stage: it tells the session's turn whether `read_result` reached the transport. TypeScript:
`@fadenstack/agents` `readBackGuard.ts`. .NET: `ReadBackGuardChatClient`.

PARITY: TypeScript carries the probe under a symbol key in the request's options. `ChatOptions` is a frozen value here and the
wire must never carry the probe, so this port uses what .NET uses: the call's own flow (a `contextvars.ContextVar`, which an
`asyncio` task keeps and a spawned task copies). `watch_read_back` therefore takes no options: the session calls it in the task
that makes the request, just before the model call, and the guard reads it when the request is sent in that flow. A stage that
sends a request from another flow (a thread it started, a new context) leaves the probe unset, as a stage that sends with options
of its own does in TypeScript; the session then keeps the texts without `read_result`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Final

from fadenstack.agents.context_builder import without_read_back
from fadenstack.agents.log import AgentLog
from fadenstack.agents.read_result import READ_RESULT_NAME
from fadenstack.client import ChatMessage, ChatOptions, ChatStreamer, ChatUpdate, FadenstackLogger, write_log

__all__ = ["ReadBackGuardChatStreamer", "ReadBackProbe", "watch_read_back"]


@dataclass(slots=True)
class ReadBackProbe:
    """What one request of a session's turn carried to the transport (`watch_read_back`): whether the SDK offered `read_result`,
    and whether it was still in the tools when the request left the last stage. `reached` stays None while no request reached the
    guard. .NET: `ReadBackProbe`."""

    offered: bool
    reached: bool | None = None


_PROBE: Final[ContextVar[ReadBackProbe | None]] = ContextVar("fadenstack_read_back_probe", default=None)


def watch_read_back(offered: bool) -> ReadBackProbe:
    """Watches the requests made from here on in this flow (the session's turn sets it before each model call). .NET:
    `ReadBackGuardChatClient.Watch`. TypeScript: `watchReadBack(options, offered)`; see the module's `PARITY` note."""
    probe = ReadBackProbe(offered=offered)
    _PROBE.set(probe)
    return probe


class ReadBackGuardChatStreamer:
    """The innermost chat stage (SDK 0.3.1-rc.4, compaction part B; found by the Nextcloud kit): it sees the request after every
    host stage. It tells the session's turn whether `read_result` reached the transport (`watch_read_back`), and the session
    shortens earlier results to previews and points to `read_result` only once its own request carried the tool there (the
    Nextcloud kit: with the tool taken out by a stage, a preview made a 14B model answer one file's question from another's). When
    a host stage takes the tool out after that, the history's read-back texts are turned into the texts without it (call the tool
    that gave the result again), and a warning says so once. The SDK never puts the tool back: a host that narrows its tools
    decides what the model may call. .NET: `ReadBackGuardChatClient`."""

    def __init__(self, inner: ChatStreamer, logger: FadenstackLogger | None) -> None:
        self._inner = inner
        self._logger = logger
        self._warned = False

    def stream(self, messages: Sequence[ChatMessage], options: ChatOptions | None = None) -> AsyncIterator[ChatUpdate]:
        return self._inner.stream(self._guard(messages, options), options)

    def _guard(self, messages: Sequence[ChatMessage], options: ChatOptions | None) -> Sequence[ChatMessage]:
        tools = options.tools if options is not None else None
        present = tools is not None and any(t.name == READ_RESULT_NAME for t in tools)
        probe = _PROBE.get()
        if probe is not None:
            # Any request of the turn's call that carried it (a stage may send a side request of its own besides).
            probe.reached = probe.reached is True or present
            if probe.offered and not present and tools is not None:
                self._warn()
        if present:
            return messages
        shown = without_read_back(messages)
        if shown.changed:
            self._warn()
        return shown.messages

    def _warn(self) -> None:
        if self._warned:
            return
        self._warned = True
        write_log(self._logger, AgentLog.READ_BACK_REMOVED_BY_STAGE, {})
