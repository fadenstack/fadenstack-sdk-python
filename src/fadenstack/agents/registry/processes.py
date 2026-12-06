"""The processes of this device, as the device agent registry needs them: identity, start time, session, window title. No
TypeScript file (a browser starts and lists no programs). .NET: `Fadenstack.Agents/Registry/Processes.cs` (`ProcessSnapshot`,
`IProcessSource`, `ProcessSourceExtensions.IsAlive`, `SystemProcessSource`).

A process is told from another that reuses its id by its start time, in .NET ticks (100 ns since 0001-01-01 UTC), which the
registry writes into an agent's entry (`hostStartTicks`). A Python agent and a .NET agent see each other's entries only when both
compute that number the same way, so it is read from the OS at full precision: on Windows the creation time of the process
(`GetProcessTimes`), as .NET's `Process.StartTime` is.

`SystemProcessSource` is `ctypes`-based (no dependency): Windows with kernel32 and user32, Linux with `/proc`, macOS with
`libproc`. It skips processes it may not inspect (another user's, elevated) and, as .NET does, processes of other sessions.

PARITY: on Linux a start time is the boot time plus the clock ticks of `/proc/<id>/stat`, and .NET reads the boot time from the
coarse real-time clock (`CLOCK_REALTIME_COARSE`, one kernel tick of 1 to 10 ms): two .NET processes, checked on Linux with .NET 8,
give one process three start times up to 2 ms apart, and this module (the precise clock) one more, a tick later. So on Linux two
start times up to a second apart count as the same process (`START_TICKS_TOLERANCE`); .NET's `IsAlive` compares exactly, which
fails there even between two .NET processes. On Windows (`GetProcessTimes`) and macOS (`proc_pidinfo`'s seconds and
microseconds) a start time reads the same every time, and the match stays exact; macOS is not yet checked on a device.
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, Protocol

__all__ = ["START_TICKS_TOLERANCE", "ProcessSnapshot", "ProcessSource", "SystemProcessSource", "is_alive", "ticks_of"]

_EPOCH: Final = datetime(1, 1, 1, tzinfo=UTC)
_UNIX_EPOCH_TICKS: Final = 621355968000000000
"""The .NET ticks of 1970-01-01 UTC."""
_FILETIME_EPOCH_TICKS: Final = 504911232000000000
"""The .NET ticks of 1601-01-01 UTC, the start of a Windows FILETIME."""


def ticks_of(moment: datetime) -> int:
    """A point in time as .NET ticks (100 ns since 0001-01-01 UTC): `DateTime.Ticks` of its UTC time. A naive `datetime` is
    UTC."""
    aware = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
    return (aware - _EPOCH) // timedelta(microseconds=1) * 10


@dataclass(frozen=True, slots=True)
class ProcessSnapshot:
    """A process as the framework needs it: identity, start time, session, window title. .NET: `ProcessSnapshot` (which holds the
    start as a `DateTime`; here `start_ticks`, so that the 100 ns of a Windows start time are kept, and `started_utc` follows)."""

    id: int
    name: str
    start_ticks: int
    """When the process started, in .NET ticks. .NET: `StartTicks`."""
    session_id: int
    window_title: str | None = None

    @classmethod
    def at(cls, id: int, name: str, started_utc: datetime, session_id: int, window_title: str | None = None) -> ProcessSnapshot:
        """A snapshot of a process that started at `started_utc`. .NET: the constructor."""
        return cls(id, name, ticks_of(started_utc), session_id, window_title)

    @property
    def started_utc(self) -> datetime:
        """When the process started (to the microsecond). .NET: `StartedUtc`."""
        return _EPOCH + timedelta(microseconds=self.start_ticks // 10)


class ProcessSource(Protocol):
    """The processes of this device. Replaceable in tests. .NET: `IProcessSource`."""

    @property
    def current_session_id(self) -> int:
        """The current user's session; processes of other sessions are never reported."""
        ...

    @property
    def current(self) -> ProcessSnapshot:
        """The current process."""
        ...

    def by_name(self, name: str) -> Sequence[ProcessSnapshot]:
        """Processes of the current session with this name (without extension, case-insensitive on Windows), oldest first."""
        ...

    def by_id(self, id: int) -> ProcessSnapshot | None:
        """The process with this id in the current session; None when it is not running or not ours to inspect."""
        ...


START_TICKS_TOLERANCE: Final = 10_000_000 if sys.platform.startswith("linux") else 0
"""How far apart two readings of one start time may be, in ticks: a second on Linux, where the boot time a start time is counted
from is read from a coarse clock (see the module docstring); none elsewhere."""


def is_alive(processes: ProcessSource, process_id: int, start_ticks: int, *, tolerance_ticks: int | None = None) -> bool:
    """The process still runs and is the same one (not a new process with a reused id): its start time matches, within
    `tolerance_ticks` (`START_TICKS_TOLERANCE` by default). .NET: `ProcessSourceExtensions.IsAlive`."""
    found = processes.by_id(process_id)
    tolerance = START_TICKS_TOLERANCE if tolerance_ticks is None else tolerance_ticks
    return found is not None and abs(found.start_ticks - start_ticks) <= tolerance


class SystemProcessSource:
    """The real processes. Processes it may not inspect (another user's, elevated) are skipped. Get the one instance with
    `SystemProcessSource.instance()`. .NET: `SystemProcessSource`."""

    _instance: SystemProcessSource | None = None

    def __init__(self) -> None:
        self._session_id = _session_of(os.getpid())
        current = _snapshot(os.getpid())
        if current is None:
            raise OSError("The current process could not be inspected.")
        self._current = current

    @classmethod
    def instance(cls) -> SystemProcessSource:
        """The one instance. .NET: `SystemProcessSource.Instance`."""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @property
    def current_session_id(self) -> int:
        return self._session_id

    @property
    def current(self) -> ProcessSnapshot:
        return self._current

    def by_name(self, name: str) -> Sequence[ProcessSnapshot]:
        result: list[ProcessSnapshot] = []
        for process_id in _ids_named(name):
            snapshot = _snapshot(process_id)
            if snapshot is not None and snapshot.session_id == self._session_id:
                result.append(snapshot)
        return sorted(result, key=lambda p: p.start_ticks)

    def by_id(self, id: int) -> ProcessSnapshot | None:
        snapshot = _snapshot(id)
        return snapshot if snapshot is not None and snapshot.session_id == self._session_id else None


def _session_of(process_id: int) -> int:
    if sys.platform == "win32":
        return _windows_session(process_id)
    try:
        return os.getsid(process_id)
    except OSError:
        return -1


def _snapshot(process_id: int) -> ProcessSnapshot | None:
    """The process, or None when it is not running or not ours to inspect."""
    if sys.platform == "win32":
        return _windows_snapshot(process_id)
    if sys.platform == "darwin":
        return _darwin_snapshot(process_id)
    return _linux_snapshot(process_id)


def _ids_named(name: str) -> list[int]:
    if sys.platform == "win32":
        return _windows_ids_named(name)
    if sys.platform == "darwin":
        return _darwin_ids_named(name)
    return _linux_ids_named(name)


# ---- Windows ---------------------------------------------------------------------------------------------------------------

if sys.platform == "win32":
    from ctypes import wintypes

    _PROCESS_QUERY_LIMITED_INFORMATION: Final = 0x1000
    _TH32CS_SNAPPROCESS: Final = 0x2
    _GW_OWNER: Final = 4

    class _FileTime(ctypes.Structure):
        _fields_ = (("low", wintypes.DWORD), ("high", wintypes.DWORD))

    class _ProcessEntry(ctypes.Structure):
        _fields_ = (
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        )

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _user32 = ctypes.WinDLL("user32", use_last_error=True)

    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.GetProcessTimes.argtypes = (
        wintypes.HANDLE,
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
    )
    _kernel32.GetProcessTimes.restype = wintypes.BOOL
    _kernel32.ProcessIdToSessionId.argtypes = (wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    _kernel32.ProcessIdToSessionId.restype = wintypes.BOOL
    _kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
    _kernel32.Process32FirstW.restype = wintypes.BOOL
    _kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
    _kernel32.Process32NextW.restype = wintypes.BOOL

    _EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.EnumWindows.argtypes = (_EnumProc, wintypes.LPARAM)
    _user32.EnumWindows.restype = wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
    _user32.GetWindow.restype = wintypes.HWND
    _user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    _user32.GetWindowTextW.restype = ctypes.c_int

    def _windows_session(process_id: int) -> int:
        session = wintypes.DWORD()
        if not _kernel32.ProcessIdToSessionId(process_id, ctypes.byref(session)):
            return -1
        return int(session.value)

    def _windows_window_title(process_id: int) -> str | None:
        """The title of the process's main window: its first visible top-level window that has no owner (as .NET's
        `MainWindowTitle`)."""
        found: list[str] = []

        def visit(window: int, _parameter: int) -> bool:
            owner = wintypes.DWORD()
            _user32.GetWindowThreadProcessId(window, ctypes.byref(owner))
            if owner.value != process_id or _user32.GetWindow(window, _GW_OWNER) or not _user32.IsWindowVisible(window):
                return True
            length = _user32.GetWindowTextLengthW(window)
            buffer = ctypes.create_unicode_buffer(length + 1)
            _user32.GetWindowTextW(window, buffer, length + 1)
            found.append(buffer.value)
            return False

        callback = _EnumProc(visit)
        _user32.EnumWindows(callback, 0)
        return found[0] if found and found[0] else None

    def _windows_snapshot(process_id: int) -> ProcessSnapshot | None:
        if process_id <= 0:
            return None
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, process_id)
        if not handle:
            return None  # not running, or not ours to inspect
        try:
            created, exited, kernel, user = _FileTime(), _FileTime(), _FileTime(), _FileTime()
            if not _kernel32.GetProcessTimes(handle, created, exited, kernel, user):
                return None
            if exited.low or exited.high:
                return None  # ended; something still holds a handle to it
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            name = ""
            if _kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                name = os.path.basename(buffer.value)
                if name.lower().endswith(".exe"):
                    name = name[:-4]
            file_time = (created.high << 32) | created.low
            return ProcessSnapshot(
                process_id,
                name,
                _FILETIME_EPOCH_TICKS + file_time,
                _windows_session(process_id),
                _windows_window_title(process_id),
            )
        finally:
            _kernel32.CloseHandle(handle)

    def _windows_ids_named(name: str) -> list[int]:
        wanted = name.lower()
        if wanted.endswith(".exe"):
            wanted = wanted[:-4]
        snapshot = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if snapshot is None or snapshot == wintypes.HANDLE(-1).value:
            return []
        ids: list[int] = []
        try:
            entry = _ProcessEntry()
            entry.dwSize = ctypes.sizeof(_ProcessEntry)
            more = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                exe = entry.szExeFile.lower()
                if exe.endswith(".exe"):
                    exe = exe[:-4]
                if exe == wanted:
                    ids.append(int(entry.th32ProcessID))
                more = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            _kernel32.CloseHandle(snapshot)
        return ids

else:

    def _windows_snapshot(process_id: int) -> ProcessSnapshot | None:
        return None

    def _windows_ids_named(name: str) -> list[int]:
        return []

    def _windows_session(process_id: int) -> int:
        return -1


# ---- Linux -----------------------------------------------------------------------------------------------------------------

if sys.platform != "win32" and sys.platform != "darwin":

    def _linux_stat(process_id: int) -> tuple[str, list[str]] | None:
        """The command name and the fields after it of `/proc/<id>/stat`; None when there is no such process."""
        try:
            with open(f"/proc/{process_id}/stat", encoding="utf-8", errors="replace") as stream:
                text = stream.read()
        except OSError:
            return None
        start, end = text.find("("), text.rfind(")")
        if start < 0 or end < start:
            return None
        return text[start + 1 : end], text[end + 2 :].split()

    def _linux_boot_ticks() -> int:
        """When the machine booted, as .NET ticks: the real-time clock less the boot-time clock."""
        boot_ns = time.clock_gettime_ns(time.CLOCK_REALTIME) - time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        return _UNIX_EPOCH_TICKS + boot_ns // 100

    def _linux_snapshot(process_id: int) -> ProcessSnapshot | None:
        found = _linux_stat(process_id)
        if found is None:
            return None
        name, fields = found
        if len(fields) < 20 or fields[0] == "Z":
            return None  # a zombie has ended
        session = int(fields[3])
        started = int(fields[19])
        per_second = os.sysconf("SC_CLK_TCK")
        return ProcessSnapshot(process_id, name, _linux_boot_ticks() + started * 10_000_000 // per_second, session, None)

    def _linux_ids_named(name: str) -> list[int]:
        ids: list[int] = []
        try:
            entries = os.listdir("/proc")
        except OSError:
            return ids
        for entry in entries:
            if not entry.isdigit():
                continue
            found = _linux_stat(int(entry))
            if found is not None and (found[0] == name or found[0] == name[:15]):
                ids.append(int(entry))
        return ids

else:

    def _linux_snapshot(process_id: int) -> ProcessSnapshot | None:
        return None

    def _linux_ids_named(name: str) -> list[int]:
        return []


# ---- macOS -----------------------------------------------------------------------------------------------------------------


def _darwin_libproc() -> ctypes.CDLL:
    library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    library.proc_pidinfo.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int)
    library.proc_pidinfo.restype = ctypes.c_int
    library.proc_listpids.argtypes = (ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int)
    library.proc_listpids.restype = ctypes.c_int
    return library


class _ProcBsdInfo(ctypes.Structure):
    _fields_ = (
        ("pbi_flags", ctypes.c_uint32),
        ("pbi_status", ctypes.c_uint32),
        ("pbi_xstatus", ctypes.c_uint32),
        ("pbi_pid", ctypes.c_uint32),
        ("pbi_ppid", ctypes.c_uint32),
        ("pbi_uid", ctypes.c_uint32),
        ("pbi_gid", ctypes.c_uint32),
        ("pbi_ruid", ctypes.c_uint32),
        ("pbi_rgid", ctypes.c_uint32),
        ("pbi_svuid", ctypes.c_uint32),
        ("pbi_svgid", ctypes.c_uint32),
        ("rfu_1", ctypes.c_uint32),
        ("pbi_comm", ctypes.c_char * 16),
        ("pbi_name", ctypes.c_char * 32),
        ("pbi_nfiles", ctypes.c_uint32),
        ("pbi_pgid", ctypes.c_uint32),
        ("pbi_pjobc", ctypes.c_uint32),
        ("e_tdev", ctypes.c_uint32),
        ("e_tpgid", ctypes.c_uint32),
        ("pbi_nice", ctypes.c_int32),
        ("pbi_start_tvsec", ctypes.c_uint64),
        ("pbi_start_tvusec", ctypes.c_uint64),
    )


_PROC_PIDTBSDINFO: Final = 3
_PROC_ALL_PIDS: Final = 1


def _darwin_snapshot(process_id: int) -> ProcessSnapshot | None:
    try:
        library = _darwin_libproc()
    except OSError:
        return None
    info = _ProcBsdInfo()
    size = library.proc_pidinfo(process_id, _PROC_PIDTBSDINFO, 0, ctypes.byref(info), ctypes.sizeof(info))
    if size != ctypes.sizeof(info):
        return None
    name = (info.pbi_name or info.pbi_comm).decode("utf-8", "replace")
    ticks = _UNIX_EPOCH_TICKS + info.pbi_start_tvsec * 10_000_000 + info.pbi_start_tvusec * 10
    return ProcessSnapshot(process_id, name, ticks, _session_of(process_id), None)


def _darwin_ids_named(name: str) -> list[int]:
    try:
        library = _darwin_libproc()
    except OSError:
        return []
    count = library.proc_listpids(_PROC_ALL_PIDS, 0, None, 0)
    if count <= 0:
        return []
    buffer = (ctypes.c_int * (count // ctypes.sizeof(ctypes.c_int) + 64))()
    written = library.proc_listpids(_PROC_ALL_PIDS, 0, buffer, ctypes.sizeof(buffer))
    ids: list[int] = []
    for process_id in buffer[: max(written, 0) // ctypes.sizeof(ctypes.c_int)]:
        snapshot = _darwin_snapshot(process_id) if process_id > 0 else None
        if snapshot is not None and snapshot.name == name:
            ids.append(process_id)
    return ids
