"""The Fadenstack agents active on this device for this user: each agent registers itself (one small file in the SDK's data
folder, owner-only) and keeps a heartbeat. Any process can list them -- the desktop agent, an add-in, a service -- without being
linked to them. An entry whose process has ended or restarted, or whose heartbeat stopped, is ignored and removed. No TypeScript
file (a browser has no registry). .NET: `Fadenstack.Agents/Registry/DeviceAgentRegistry.cs` (`DeviceAgentRegistry`,
`AgentRegistration`).

The folder, the file names and the JSON are .NET's, so a Python agent and a .NET agent of one OS user see each other: the folder
is `agents` in the data root (not per Fadenstack user: every agent process of the OS user coordinates through it), a file is
`<agent>-<host process id>-<instance>-<window>.json` with every character that is not a letter, a digit, `-` or `_` replaced by
`_`, and the JSON is described in `agent_presence`.

PARITY: .NET's heartbeat is a `System.Threading.Timer`, and an exception in its callback ends the process; here the heartbeat is a
daemon thread, and a write that fails (the disk is full, a scanner holds the file) is tried again at the next beat.

Added for the port: `clock`, so that a test sets the time an entry is written and judged by.
"""

from __future__ import annotations

import contextlib
import os
import threading
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import TracebackType

from fadenstack.agents.registry.agent_presence import AgentPresence, AgentStatus, presence_from_json, presence_to_json
from fadenstack.agents.registry.processes import ProcessSource, SystemProcessSource, is_alive
from fadenstack.client.storage import paths
from fadenstack.secrets import write_owner_only

__all__ = ["AgentRegistration", "DeviceAgentRegistry"]


def _now() -> datetime:
    return datetime.now(UTC)


class DeviceAgentRegistry:
    """The agents active on this device for this user. .NET: `DeviceAgentRegistry`."""

    def __init__(
        self,
        directory: str | os.PathLike[str] | None = None,
        processes: ProcessSource | None = None,
        stale_after: timedelta | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """`directory`: default `agents` in the data root, not per Fadenstack user. `processes`: default the real processes.
        `stale_after`: how long an entry lives without a heartbeat (default 2 minutes)."""
        self._directory = paths.data("agents") if directory is None else os.fspath(directory)
        os.makedirs(self._directory, exist_ok=True)
        self._processes: ProcessSource = SystemProcessSource.instance() if processes is None else processes
        self._stale_after = timedelta(minutes=2) if stale_after is None else stale_after
        self._clock = _now if clock is None else clock

    @property
    def heartbeat_interval(self) -> timedelta:
        """How often a registration renews itself (a third of the stale time). .NET: `HeartbeatInterval`."""
        return self._stale_after // 3

    def register(self, presence: AgentPresence, *, auto_heartbeat: bool = True) -> AgentRegistration:
        """Registers an agent of this process. The host process fields are filled in; the registration renews itself until it is
        closed."""
        current = self._processes.current
        entry = replace(presence, host_process_id=current.id, host_start_ticks=current.start_ticks, heartbeat_utc=self._clock())
        file = os.path.join(self._directory, _file_name(entry))
        registration = AgentRegistration(file, entry, self.heartbeat_interval if auto_heartbeat else None, self._clock)
        _write(file, entry)
        return registration

    def list(self) -> Sequence[AgentPresence]:
        """The live agents, oldest heartbeat first."""
        result: list[AgentPresence] = []
        for name in os.listdir(self._directory):
            file = os.path.join(self._directory, name)
            if not name.endswith(".json") or not os.path.isfile(file):
                continue
            try:
                with open(file, "rb") as stream:
                    entry = presence_from_json(stream.read().decode("utf-8-sig", "replace"))
            except (OSError, ValueError):
                continue  # being rewritten, or not ours
            if entry is None:
                continue
            if not is_alive(self._processes, entry.host_process_id, entry.host_start_ticks) or (
                self._clock() - entry.heartbeat_utc > self._stale_after
            ):
                _try_delete(file)
                continue
            result.append(entry)
        return sorted(result, key=lambda e: e.heartbeat_utc)


class AgentRegistration:
    """An agent's entry in the `DeviceAgentRegistry`. Close it when the agent closes (or use it as a context manager). .NET:
    `AgentRegistration` (`IDisposable`)."""

    def __init__(
        self, file: str, entry: AgentPresence, heartbeat: timedelta | None, clock: Callable[[], datetime] | None = None
    ) -> None:
        self._file = file
        self._entry = entry
        self._clock = _now if clock is None else clock
        self._gate = threading.Lock()
        self._closed = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        if heartbeat is not None:
            seconds = heartbeat.total_seconds()
            self._thread = threading.Thread(target=self._beat, args=(seconds,), name="fadenstack-agent-heartbeat", daemon=True)
            self._thread.start()

    @property
    def current(self) -> AgentPresence:
        """The entry as it is now."""
        with self._gate:
            return self._entry

    def update(self, status: AgentStatus | None = None, workspaces: Sequence[str] | None = None) -> None:
        """Busy while a turn runs; the workspaces the agent is attached to. Renews the heartbeat."""
        with self._gate:
            if self._closed:
                return
            self._entry = replace(
                self._entry,
                status=self._entry.status if status is None else status,
                workspaces=self._entry.workspaces if workspaces is None else tuple(workspaces),
                heartbeat_utc=self._clock(),
            )
            _write(self._file, self._entry)

    def heartbeat(self) -> None:
        """Renews the entry."""
        self.update()

    def close(self) -> None:
        """Ends the registration: the heartbeat stops and the entry's file is removed. Closing twice does nothing."""
        with self._gate:
            if self._closed:
                return
            self._closed = True
        self._stop.set()
        _try_delete(self._file)

    def __enter__(self) -> AgentRegistration:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None) -> None:
        self.close()

    def _beat(self, seconds: float) -> None:
        while not self._stop.wait(seconds):
            try:
                self.heartbeat()
            except OSError:
                continue  # tried again at the next beat


def _write(file: str, entry: AgentPresence) -> None:
    write_owner_only(file, presence_to_json(entry).encode("utf-8"))


def _try_delete(file: str) -> None:
    with contextlib.suppress(OSError):
        os.remove(file)


def _file_name(entry: AgentPresence) -> str:
    """`<agent>-<host process id>-<instance>-<window>.json`: a letter, a digit, `-` and `_` stay, every other UTF-16 unit becomes
    `_` (`char.IsLetterOrDigit`: a letter of any script or a decimal digit; a character outside the Basic Multilingual Plane is
    two units, so two underscores)."""
    name: list[str] = []
    for c in f"{entry.agent}-{entry.host_process_id}-{entry.instance}-{entry.window or ''}":
        category = unicodedata.category(c)
        if ord(c) > 0xFFFF:
            name.append("__")
        elif category.startswith("L") or category == "Nd" or c in "-_":
            name.append(c)
        else:
            name.append("_")
    return "".join(name) + ".json"
