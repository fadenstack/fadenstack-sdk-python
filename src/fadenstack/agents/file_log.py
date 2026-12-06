"""A small log of the SDK's own entries on the device, in the OS user's own log folder. TypeScript: `@fadenstack/agents`
`browserLog.ts` (`BrowserLog`, `teeLoggers`, `StoredLogEntry`). .NET: `Fadenstack.Client/Logging/FadenstackFileLoggerProvider.cs`,
`LogRemoval.cs` and `DiagnosticText.cs`.

Python adaptation: a browser keeps its log in an IndexedDB database; here, as in the .NET SDK (PORTING.md section 1), the log is
rolling text files in the log root (`paths.log_root()`), so a Python app and a .NET app of one OS user write the same files:

- `<app>-<yyyyMMdd>.log` (the app's name made safe as a file name; the date in UTC), one line per entry: the UTC time as
  .NET's `O` format writes it (`2026-10-28T09:30:00.0000000Z`), the level (`DBG`, `INF`, `WRN`, `ERR`), the category, the
  event id and the message with its line breaks written as `\\n`, separated by single spaces, then the platform's line break;
- a file that would pass `max_file_bytes` is closed under the next free number (`<app>-<yyyyMMdd>.log.1` is the oldest) and a new
  one started; files older than `max_age`, and the oldest ones beyond `max_total_bytes`, are deleted at start and whenever a file
  rolls. Only this app's files are touched: add-ins and the desktop agent share the folder;
- on macOS and Linux a file is created with mode 0600 and the folder is 0700 (checked, not only set); a file that cannot be made
  owner-only is not written: its entries are dropped and counted, never thrown at the caller.

Logging never holds up or fails the caller: entries go to a bounded queue and one background thread; when the queue is full an
entry is dropped and counted (`dropped`, and a line in the file). The SDK's own entries carry no content: no prompts, answers,
reasoning, attachments, tool arguments or results, tokens, secrets, and not who the user is. What a host logs through the same
logger is the host's responsibility: this one writes every entry it is given as it is.

PARITY: a line keeps what .NET's keeps (time, level, category, event id, message), not the whole `LogEvent` TypeScript's database
keeps: the event's name, its fields and its scope are not in the file, so `StoredLogEntry` has no `event_name`, `fields` or
`scope`. TypeScript keeps 500 entries for 7 days; the files keep 14 days and 50 MB, .NET's limits.

`mask_user_paths` is `DiagnosticText.MaskUserPaths`: the text a person copies out of the app to send someone. As in .NET, the
log files do not apply it (the SDK's entries hold no path).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import os
import queue
import re
import sys
import threading
from collections.abc import Callable, Generator, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import IO, ClassVar, Final

from fadenstack.agents.store_support import parse_instant
from fadenstack.client.logging import FadenstackLogger, LogEvent, LogLevel
from fadenstack.client.storage import paths
from fadenstack.secrets.secret_protection import require_owner_only

__all__ = [
    "FileLog",
    "LogRemoval",
    "StoredLogEntry",
    "mask_user_paths",
    "tee_loggers",
]


@dataclass(frozen=True, slots=True)
class StoredLogEntry:
    """One entry as the file keeps it: the SDK's `LogEvent` as far as a line holds it, plus the time it was written. Nothing
    else. TypeScript: `StoredLogEntry` (the whole `LogEvent` and `at`; see the module docstring)."""

    at: datetime
    """When it was written (UTC)."""
    level: LogLevel
    category: str
    event_id: int
    """TypeScript: `eventId`."""
    message: str
    """The message with its line breaks written as `\\n`."""


@dataclass(frozen=True, slots=True)
class LogRemoval:
    """What a removal of log files did: the files deleted and the files that stayed (held open by another process, or refused).
    .NET: `LogRemoval`."""

    removed: int = 0
    left: int = 0

    def __add__(self, other: LogRemoval) -> LogRemoval:
        return LogRemoval(self.removed + other.removed, self.left + other.left)

    @staticmethod
    def delete(files: Iterable[str | os.PathLike[str]]) -> LogRemoval:
        """Deletes the files; one that cannot be deleted is counted as left. One that is gone already (another provider of the
        same app removed it) is not counted."""
        removed = left = 0
        for file in files:
            try:
                os.remove(file)
                removed += 1
            except (FileNotFoundError, NotADirectoryError):
                pass  # gone already
            except OSError:
                left += 1
        return LogRemoval(removed, left)

    @staticmethod
    def delete_tree(folder: str | os.PathLike[str]) -> LogRemoval:
        """Deletes every file in the folder and the folders below it (a link to a folder is not followed; the folders stay)."""
        result = LogRemoval()
        files: list[str] = []
        folders: list[str] = []
        with os.scandir(folder) as entries:
            for entry in entries:
                if _is_folder(entry):
                    if not _is_link(entry):
                        folders.append(entry.path)
                elif not _is_link(entry) or not entry.is_dir():
                    files.append(entry.path)
        result += LogRemoval.delete(files)
        for sub in folders:
            with contextlib.suppress(OSError):  # a folder that cannot be read: what is in it stays
                result += LogRemoval.delete_tree(sub)
        return result


_REPARSE_POINT: Final = 0x400


def _is_link(entry: os.DirEntry[str]) -> bool:
    """A symbolic link, or a Windows junction or other reparse point."""
    if entry.is_symlink():
        return True
    attributes: int = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    return bool(attributes & _REPARSE_POINT)


def _is_folder(entry: os.DirEntry[str]) -> bool:
    return entry.is_dir(follow_symlinks=False) or (entry.is_symlink() and entry.is_dir())


_ORDER: Final[dict[LogLevel, int]] = {LogLevel.DEBUG: 0, LogLevel.INFORMATION: 1, LogLevel.WARNING: 2, LogLevel.ERROR: 3}
_ABBREVIATIONS: Final[dict[LogLevel, str]] = {
    LogLevel.DEBUG: "DBG",
    LogLevel.INFORMATION: "INF",
    LogLevel.WARNING: "WRN",
    LogLevel.ERROR: "ERR",
}
_LEVELS: Final[dict[str, LogLevel]] = {
    "TRC": LogLevel.DEBUG,
    "DBG": LogLevel.DEBUG,
    "INF": LogLevel.INFORMATION,
    "WRN": LogLevel.WARNING,
    "ERR": LogLevel.ERROR,
    "CRT": LogLevel.ERROR,
}
_LINE: Final = re.compile(r"(\S+) (TRC|DBG|INF|WRN|ERR|CRT) (\S+) (-?\d+) ?(.*)", re.ASCII | re.DOTALL)

_skip_files: contextvars.ContextVar[bool] = contextvars.ContextVar("fadenstack_log_skip_files", default=False)
"""Set while the report of a removal is logged (`FileLog.not_into_files`): these logs skip it there."""


@dataclass(frozen=True, slots=True)
class _Entry:
    at: datetime
    line: str
    generation: int


def _iso(at: datetime) -> str:
    """.NET's `DateTime.ToString("O")` for a UTC time: `2026-10-28T09:30:00.0000000Z`."""
    t = at.astimezone(UTC) if at.tzinfo is not None else at.replace(tzinfo=UTC)
    return f"{t.year:04d}-{t.month:02d}-{t.day:02d}T{t.hour:02d}:{t.minute:02d}:{t.second:02d}.{t.microsecond:06d}0Z"


def _one_line(text: str) -> str:
    return text.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")


def _now() -> datetime:
    return datetime.now(UTC)


def _folder_is_owner_only(folder: str) -> bool:
    """Whether the folder is owner-only (0700) after `paths` tightened it; always true on Windows, and where the mode cannot be
    read."""
    if sys.platform == "win32":
        return True
    try:
        return os.stat(folder).st_mode & 0o077 == 0
    except OSError:
        return True  # no mode to read: nothing to say


def _open_append(path: str) -> IO[bytes]:
    """Opens the file for appending, created 0600 on macOS and Linux; on Windows shared for reading, writing and deleting as .NET
    opens it, so that another process can read or remove it."""
    if sys.platform != "win32":
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        return os.fdopen(descriptor, "ab")
    import ctypes  # noqa: PLC0415
    import msvcrt  # noqa: PLC0415

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = (
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    )
    create.restype = ctypes.c_void_p
    file_append_data, share_all, open_always, normal = 0x4, 0x7, 4, 0x80
    handle = create(path, file_append_data, share_all, None, open_always, normal, None)
    if handle is None or handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    descriptor = msvcrt.open_osfhandle(handle, os.O_APPEND | os.O_WRONLY)
    return os.fdopen(descriptor, "ab")


class FileLog:
    """Writes log entries to rolling files in the OS user's own log folder (see the module docstring). A `FadenstackLogger`
    (`AgentBuilder.use_logging`, the client's `logger` option). TypeScript: `BrowserLog` (`log`, `flush`, `entries`, `clear`,
    `release`, `dropped`, `min_level`). .NET: `FadenstackFileLoggerProvider`.

    Only this app's files are touched. `close` writes what is queued (so does leaving a `with` block). Each part of `__init__`
    is an option of .NET's `FadenstackFileLoggerOptions`, but for `min_level` (TypeScript's) and the last three (the internal
    constructor's, for tests).
    """

    _registry_gate: ClassVar[threading.Lock] = threading.Lock()
    _registry: ClassVar[list[FileLog]] = []

    def __init__(
        self,
        app: str,
        *,
        folder: str | os.PathLike[str] | None = None,
        max_file_bytes: int = 5 * 1024 * 1024,
        max_age: timedelta = timedelta(days=14),
        max_total_bytes: int = 50 * 1024 * 1024,
        queue_capacity: int = 4096,
        min_level: LogLevel = LogLevel.INFORMATION,
        clock: Callable[[], datetime] | None = None,
        writer_gate: threading.Event | None = None,
        owner_only_step: Callable[[str], None] | None = None,
        folder_is_owner_only: Callable[[str], bool] | None = None,
    ) -> None:
        """`app`: the app's name, in the file names (`<app>-20261028.log`); made safe as a file name with `paths.safe_name`.
        `folder`: the folder, which must be `paths.log_root()` or below it (anything else is refused with `ValueError`: logs
        stay in the OS user's own folder); the log root itself by default. `max_file_bytes`: a file is closed and numbered once
        it would pass this size (5 MB). `max_age`: files older than this are deleted (14 days). `max_total_bytes`: the oldest
        files are deleted while all of the app's files together are bigger than this (50 MB). `queue_capacity`: entries
        waiting for the writer; more are dropped (and counted) instead of holding up the caller (4096). `min_level`: the
        lowest level kept (information). `clock`: the time, for tests. `writer_gate`: holds the writer until set, for tests
        that fill the queue. `owner_only_step`: the step that makes a file owner-only and checks it (tests simulate its
        failure); `require_owner_only` by default. `folder_is_owner_only`: whether the folder is owner-only (0700) after it was
        tightened (tests simulate a wider one); a check of its mode by default. Raises `ValueError` for a blank `app`."""
        if not app or not app.strip():
            raise ValueError("An app name is required.")
        self._app = paths.safe_name(app)
        self._folder = paths.logs(None) if folder is None else paths.log_folder(folder)
        self._max_file_bytes = max(1, max_file_bytes)
        self._max_age = max_age
        self._max_total_bytes = max_total_bytes
        self._own_files = re.compile(rf"{re.escape(self._app)}-\d{{8}}\.log(\.\d+)?", re.ASCII)
        self._min_level = min_level if min_level in _ORDER else LogLevel.INFORMATION
        self._clock = clock if clock is not None else _now
        self._gate = writer_gate
        self._owner_only = owner_only_step if owner_only_step is not None else require_owner_only
        self._queue: queue.Queue[_Entry | None] = queue.Queue(max(1, queue_capacity))
        self._file_gate = threading.RLock()
        self._counters = threading.Lock()
        self._generation = 0
        self._dropped = 0
        self._reported = 0
        self._refused = 0
        self._refused_reported = 0
        self._closed = False
        self._file: IO[bytes] | None = None
        self._path: str | None = None
        self._size = 0
        self._delete_old()
        self._writer = threading.Thread(target=self._run, name="Fadenstack file logger", daemon=True)
        self._writer.start()
        if not (folder_is_owner_only if folder_is_owner_only is not None else _folder_is_owner_only)(self._folder):
            now = self._clock()
            warning = (
                f"{_iso(now)} WRN Fadenstack.Logging 0 The log folder is open to other users (its mode is wider than 0700); "
                "the files are owner-only anyway"
            )
            with contextlib.suppress(queue.Full):
                self._queue.put_nowait(_Entry(now, warning, 0))
        with FileLog._registry_gate:
            FileLog._registry.append(self)

    # ---- the logger ----

    @property
    def min_level(self) -> LogLevel:
        """The lowest level kept."""
        return self._min_level

    @property
    def folder(self) -> str:
        """The folder the files are in."""
        return self._folder

    @property
    def dropped(self) -> int:
        """How many entries were dropped: the queue was full, or a file could not be made owner-only."""
        with self._counters:
            return self._dropped + self._refused

    def log(self, event: LogEvent) -> None:
        """Queues one entry. Never throws and never waits."""
        try:
            if self._closed or _skip_files.get() or event.level not in _ORDER or _ORDER[event.level] < _ORDER[self._min_level]:
                return
            at = self._clock()
            line = f"{_iso(at)} {_ABBREVIATIONS[event.level]} {event.category} {event.event_id} {_one_line(event.message)}"
            try:
                self._queue.put_nowait(_Entry(at, line, self._generation))
            except queue.Full:
                with self._counters:
                    self._dropped += 1
        except Exception:  # noqa: S110 - a log never fails its caller
            pass

    async def flush(self) -> None:
        """Waits until what is queued is written (a failure is counted, not thrown)."""
        await asyncio.to_thread(self._queue.join)

    async def entries(self) -> list[StoredLogEntry]:
        """The kept entries of this app's files, the oldest first. Where the folder cannot be read: none."""
        await self.flush()
        return await asyncio.to_thread(self._read_entries)

    async def clear(self) -> None:
        """Removes this app's files and what is queued."""
        await asyncio.to_thread(self.remove_own_files)

    def release(self) -> None:
        """For "Remove my data": drops what is queued without writing it and closes the file, so that nothing written before the
        removal comes back after it. A later entry starts a new file."""
        with self._file_gate:
            self._generation += 1
            self._drain()
            self._close_file()

    def close(self) -> None:
        """Writes what is queued and stops the writer (it waits up to five seconds). A later entry is ignored."""
        if self._closed:
            return
        self._closed = True
        with FileLog._registry_gate, contextlib.suppress(ValueError):
            FileLog._registry.remove(self)
        with contextlib.suppress(queue.Full):
            self._queue.put(None, timeout=1)
        self._writer.join(5)

    def __enter__(self) -> FileLog:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None) -> None:
        self.close()

    # ---- the writer ----

    def _run(self) -> None:
        while True:
            if self._gate is not None:
                self._gate.wait()
            try:
                entry = self._queue.get(timeout=0.25)
            except queue.Empty:
                if self._closed:
                    break
                continue
            try:
                if entry is None:
                    break
                with self._file_gate:
                    if entry.generation == self._generation:
                        self._write(entry)
                    self._note_dropped()
            finally:
                self._queue.task_done()
        with self._file_gate:
            self._note_dropped()
            self._close_file()

    def _note_dropped(self) -> None:
        """A line in the file for the entries dropped since the last one."""
        with self._counters:
            dropped, refused = self._dropped, self._refused
        if dropped > self._reported:
            now = self._clock()
            self._write(
                _Entry(
                    now,
                    f"{_iso(now)} WRN Fadenstack.Logging 0 {dropped - self._reported} entries were dropped: the queue was full",
                    0,
                ),
                note=True,
            )
            self._reported = dropped
        if refused > self._refused_reported:
            now = self._clock()
            count = refused - self._refused_reported
            # Said once a file can be written; a note that is refused too is not counted again, and tried with the next entry.
            line = f"{_iso(now)} WRN Fadenstack.Logging 0 {count} entries were dropped: the log file could not be made owner-only"
            if self._write(_Entry(now, line, 0), note=True):
                self._refused_reported = refused

    def _write(self, entry: _Entry, *, note: bool = False) -> bool:
        try:
            data = (entry.line + os.linesep).encode("utf-8")
            path = os.path.join(self._folder, f"{self._app}-{entry.at.astimezone(UTC):%Y%m%d}.log")
            if self._file is None or self._path != path:
                if not self._open(path):
                    self._refuse(note=note)
                    return False
                self._delete_old()
            elif self._size > 0 and self._size + len(data) > self._max_file_bytes and not self._roll():
                self._refuse(note=note)
                return False
            assert self._file is not None  # noqa: S101 - opened above
            self._file.write(data)
            self._file.flush()
            self._size += len(data)
        except Exception:
            self._close_file()  # the next entry tries again; a log never fails its caller
            return False
        return True

    def _refuse(self, *, note: bool) -> None:
        """An entry that could not be written because its file cannot be made owner-only: dropped and counted; the next one tries
        again."""
        if not note:
            with self._counters:
                self._refused += 1

    def _open(self, path: str) -> bool:
        """Opens the file for appending, owner-only on macOS and Linux (created 0600); False, with nothing written and no file
        left that this call created, when it cannot be made so."""
        self._close_file()
        existed = os.path.exists(path)
        stream = _open_append(path)
        try:
            self._owner_only(path)  # also tightens a file an older SDK left with the umask's mode
        except OSError:
            stream.close()
            if not existed:
                with contextlib.suppress(OSError):
                    os.remove(path)  # an empty file stays
            return False
        self._file = stream
        self._path = path
        self._size = os.fstat(stream.fileno()).st_size
        return True

    def _roll(self) -> bool:
        """Closes the file under the next free number (`.1` is the oldest) and starts a new one."""
        assert self._path is not None  # noqa: S101 - a file is open
        path = self._path
        self._close_file()
        prefix = os.path.basename(path) + "."
        last = 0
        for name in os.listdir(self._folder):
            if name.startswith(prefix) and name[len(prefix) :].isascii() and name[len(prefix) :].isdigit():
                last = max(last, int(name[len(prefix) :]))
        os.rename(path, f"{path}.{last + 1}")
        if not self._open(path):
            return False
        self._delete_old()
        return True

    def _close_file(self) -> None:
        if self._file is not None:
            with contextlib.suppress(OSError):
                self._file.close()
        self._file = None
        self._path = None

    def _own_file_paths(self) -> list[str]:
        return [
            os.path.join(self._folder, name)
            for name in os.listdir(self._folder)
            if self._own_files.fullmatch(name) is not None and os.path.isfile(os.path.join(self._folder, name))
        ]

    def _delete_old(self) -> None:
        """Deletes this app's files that are too old, then the oldest while they are too big together; never the open one."""
        try:
            cutoff = (self._clock().astimezone(UTC) - self._max_age).timestamp()
            files = sorted(((p, os.stat(p)) for p in self._own_file_paths()), key=lambda item: item[1].st_mtime)
            total = sum(info.st_size for _, info in files)
            for path, info in files:
                if path == self._path:
                    continue
                if info.st_mtime < cutoff or total > self._max_total_bytes:
                    total -= info.st_size
                    os.remove(path)
        except Exception:  # noqa: S110
            pass  # what stays is deleted next time

    def _drain(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return
            self._queue.task_done()

    def _read_entries(self) -> list[StoredLogEntry]:
        try:
            names = [Path(p).name for p in self._own_file_paths()]
        except OSError:
            return []

        def order(name: str) -> tuple[str, int]:
            base, _, number = name.partition(".log")
            return base, int(number[1:]) if number else 1 << 30  # the numbered parts are older than the open file of the day

        found: list[StoredLogEntry] = []
        for name in sorted(names, key=order):
            try:
                text = Path(self._folder, name).read_bytes().decode("utf-8", errors="replace")
            except OSError:
                continue
            for line in text.splitlines():
                parsed = _LINE.fullmatch(line)
                at = parse_instant(parsed.group(1)) if parsed is not None else None
                if parsed is None or at is None:
                    continue
                found.append(StoredLogEntry(at, _LEVELS[parsed.group(2)], parsed.group(3), int(parsed.group(4)), parsed.group(5)))
        return found

    # ---- removal ("Remove my data") ----

    def remove_own_files(self) -> LogRemoval:
        """Removes this app's files (`<app>-*.log` and the numbered parts) from its folder: what is queued is dropped (nothing
        of it is written afterwards), the open file is closed, and the next entry starts a new file. .NET: `RemoveOwnFiles`."""
        with self._file_gate:
            self._generation += 1
            self._drain()
            self._reported = self.dropped  # the entries dropped for a full queue before the removal are not reported after it
            self._close_file()
            try:
                return LogRemoval.delete(self._own_file_paths())
            except OSError:
                return LogRemoval()  # the folder is gone, or cannot be read

    @staticmethod
    def remove_files_of_registered_logs() -> LogRemoval:
        """Removes the files of every `FileLog` alive in this process (`remove_own_files`). .NET:
        `RemoveFilesOfRegisteredProviders`."""
        with FileLog._registry_gate:
            alive = list(FileLog._registry)
        result = LogRemoval()
        for log in alive:
            result += log.remove_own_files()
        return result

    @staticmethod
    def remove_every_log_file() -> LogRemoval:
        """Removes the files of every `FileLog` alive in this process, then every other file in `paths.log_root()` and the
        folders below it (other apps' logs; the person's data too). A file another process holds open goes where the OS allows
        it and is counted as left otherwise. .NET: `RemoveEveryLogFile`."""
        result = FileLog.remove_files_of_registered_logs()
        root = paths.log_root()
        try:
            if os.path.isdir(root):
                result += LogRemoval.delete_tree(root)
        except OSError:
            pass  # the folder cannot be read: what is in it stays
        return result

    @staticmethod
    @contextlib.contextmanager
    def not_into_files() -> Generator[None]:
        """Runs the `with` block, whose entries reach the app's other loggers but not these files: the report of a removal would
        otherwise start the file it just removed again at once. What is logged afterwards starts a new file, as before. .NET:
        `NotIntoFiles`."""
        token = _skip_files.set(True)
        try:
            yield
        finally:
            _skip_files.reset(token)

    @staticmethod
    def retention_days() -> int | None:
        """The longest `max_age` among the logs alive in this process, in whole days (at least 1); None when there is none: then
        nothing here says how long the logs stay. .NET: `RetentionDays`."""
        with FileLog._registry_gate:
            if not FileLog._registry:
                return None
            return max(1, int(max(log._max_age for log in FileLog._registry).total_seconds() // 86400))


def tee_loggers(first: FadenstackLogger | None, second: FadenstackLogger) -> FadenstackLogger:
    """Two loggers as one: both get every entry; a broken one never stops the other."""
    if first is None:
        return second
    return _Tee(first, second)


class _Tee:
    def __init__(self, first: FadenstackLogger, second: FadenstackLogger) -> None:
        self._first = first
        self._second = second

    def log(self, event: LogEvent) -> None:
        with contextlib.suppress(Exception):  # the host's logger broke: the other still gets the entry
            self._first.log(event)
        self._second.log(event)


# ---- DiagnosticText ----


def mask_user_paths(text: str, profile: str | None = None, windows: bool | None = None) -> str:
    r"""Replaces the user's profile folder in `text` with `%USERPROFILE%` on Windows and `~` elsewhere, so that an exception
    message such as `Could not find file 'C:\Users\anna\Documents\plan.docx'` says
    `'%USERPROFILE%\Documents\plan.docx'` and no longer names the person. On Windows the match ignores the letter case, takes
    both slash forms (`C:/Users/anna/...`) and the `\?\` prefix, and also masks `<drive>:\Users\<name>` of the same user name on
    another drive or written in another way. A path of another user is left as it is, and so is a longer name
    (`C:\Users\anna2`). The rest of the path keeps its slashes.

    `text`: the text to mask; not changed when the profile folder is not known. `profile`: the profile folder; the real one by
    default. `windows`: whether the OS is Windows (the paths are read in its way); this one by default (a test, and a host that
    formats for another machine, give their own). Raises `TypeError` for text that is None. .NET: `DiagnosticText.MaskUserPaths`.
    """
    if text is None:  # pyright: ignore[reportUnnecessaryComparison]
        raise TypeError("text must not be None.")
    if profile is None and windows is None:
        profile = str(Path.home())
    if windows is None:
        windows = sys.platform == "win32"
    profile = (profile or "").rstrip("\\/")
    if not profile or not text:
        return text
    replacement = "%USERPROFILE%" if windows else "~"
    flags = re.IGNORECASE if windows else 0
    parts = re.split(r"[\\/]" if windows else "/", profile)
    join = r"[\\/]+" if windows else "/+"
    # A match starts at a path's start (not inside a word or a longer path) and ends at the folder's end (not in a longer name).
    before = r"(?<![\w.\-])"
    after = r"(?![\w\-]|\.\w)"
    literal = join.join(re.escape(part) for part in parts)
    pattern = (r"(?:\\\\\?\\)?" if windows else "") + literal
    masked = re.sub(before + pattern + after, lambda _: replacement, text, flags=flags)
    if windows:
        name = parts[-1]
        if name:
            other_drive = before + r"(?:\\\\\?\\)?[A-Za-z]:[\\/]+Users[\\/]+" + re.escape(name) + after
            masked = re.sub(other_drive, lambda _: replacement, masked, flags=flags)
    return masked
