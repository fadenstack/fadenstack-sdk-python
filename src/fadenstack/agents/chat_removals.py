"""How often the data in a person's folder was removed while this process runs ("Remove my data", GDPR Art. 17).

An answer that is still running when its chat is removed goes on on the screen, but it is not written any more. Without this the
chat came back with its next line, after the person had been told that it is gone. The counts are kept for the process, by
folder, so they also hold for a second agent of the same person and for the agents of an identity that another agent removes
(OWASP ASVS 5.0 V14.2.7: data that was removed does not come back). .NET: `ChatRemovals`.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import Final

from fadenstack.client.storage import paths

__all__ = ["count", "removing", "write", "write_now"]

_PATIENCE: Final = 5.0
"""How long a removal waits, in seconds, for lines that are being written at that moment."""


class _Chats:
    __slots__ = ("agents", "all", "writing")

    def __init__(self) -> None:
        self.all = 0
        """Removals of every agent's chats."""
        self.agents: dict[str, int] = {}
        """Removals of one agent's chats, by its safe name."""
        self.writing = 0
        """Lines being written now."""

    def of(self, agent: str | None) -> int:
        return self.all + (self.agents.get(paths.safe_name(agent), 0) if agent is not None else 0)


_lock = threading.Condition()
_folders: dict[str, _Chats] = {}


def _of(folder: str) -> _Chats:
    key = os.path.normcase(os.path.abspath(folder)).rstrip("\\/")
    chats = _folders.get(key)
    if chats is None:
        chats = _folders[key] = _Chats()
    return chats


def count(folder: str | None, agent: str | None) -> int:
    """How often the agent's data in `folder` has been removed so far. Without an agent: the data no single app owns, which only
    goes with the whole folder. 0 without a folder."""
    if folder is None:
        return 0
    with _lock:
        return _of(folder).of(agent)


def _begin(folder: str, agent: str | None, removals: int) -> bool:
    with _lock:
        chats = _of(folder)
        if removals != chats.of(agent):
            return False
        chats.writing += 1
        return True


def _end(folder: str) -> None:
    with _lock:
        _of(folder).writing -= 1
        _lock.notify_all()


async def write(folder: str | None, agent: str | None, removals: int, writer: Callable[[], Awaitable[None]]) -> bool:
    """Writes what belongs to a time with `removals` removals (`count`). False, and nothing written, when the data was removed
    since. Without a folder (a store of the host's own, which a removal leaves) it always writes."""
    if folder is not None and not _begin(folder, agent, removals):
        return False
    try:
        await writer()
        return True
    finally:
        if folder is not None:
            _end(folder)


def write_now(folder: str | None, agent: str | None, removals: int, writer: Callable[[], None]) -> bool:
    """The same for a write that does not wait."""
    if folder is not None and not _begin(folder, agent, removals):
        return False
    try:
        writer()
        return True
    finally:
        if folder is not None:
            _end(folder)


def removing(folder: str, agents: Iterable[str] | None) -> None:
    """The chats of `agents` (None: of all, and the data no single app owns) in `folder` are about to go. From here on nothing of
    a turn that already runs is written. The lines being written now are finished first, so the removal takes them too; on a
    thread that runs an event loop it does not wait, as those lines could not finish while it does."""
    try:
        asyncio.get_running_loop()
        wait = False
    except RuntimeError:
        wait = True
    with _lock:
        chats = _of(folder)
        if agents is None:
            chats.all += 1
        else:
            for agent in dict.fromkeys(paths.safe_name(a) for a in agents):
                chats.agents[agent] = chats.agents.get(agent, 0) + 1
        until = time.monotonic() + _PATIENCE
        while wait and chats.writing > 0 and (left := until - time.monotonic()) > 0:
            _lock.wait(left)
