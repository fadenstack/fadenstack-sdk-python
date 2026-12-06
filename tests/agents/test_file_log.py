"""The file log: rolling text files in the OS user's own log folder. TypeScript: `test/browserLog.test.ts` (the cases that hold
without a browser database: the minimum level, the bounds, the drop count, never failing the caller, clearing). .NET:
`FileLoggerTests.cs` (the file sink), `LogRemovalTests.cs` (the removal of the files) and `DiagnosticTextTests.cs`.

Adaptations: the TypeScript log keeps whole events in IndexedDB; the files keep the .NET line (see the module docstring of
`file_log`). The .NET tests that go through `FadenstackAgent.DeleteMyDataAsync` need a whole agent; they are tested here on the
removal functions that call makes.

Not yet ported:
- TypeScript: the batching of IndexedDB writes, the per-person database and its removal with the person's data
  (`usePrincipal`); the events' fields and scope are not in a line.
- .NET `LogRemovalTests`: the four cases through `DeleteMyDataAsync` (the report of the removal, the 2092 entry reaching the
  other loggers) need the agent's data-removal round.

Added for the port (at the end): the line as .NET's bytes, `entries` reading it back, `tee_loggers`, `retention_days`.
"""

from __future__ import annotations

import os
import stat
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from fadenstack.agents.file_log import FileLog, LogRemoval, StoredLogEntry, mask_user_paths, tee_loggers
from fadenstack.client.logging import LogEvent, LogLevel
from fadenstack.client.storage import paths

NOW = datetime(2026, 10, 28, 9, 30, 0, tzinfo=UTC)
UNIX = sys.platform != "win32"


@pytest.fixture
def root(tmp_path: Path) -> Iterator[Path]:
    with paths.use_root_for_tests(tmp_path):
        yield tmp_path


def logs(root: Path) -> Path:
    return root / "logs"


def event(n: int = 1, message: str = "entry", level: LogLevel = LogLevel.INFORMATION, category: str = "c") -> LogEvent:
    return LogEvent(category=category, event_id=n, event_name="Probe", level=level, message=message, fields={})


def make(app: str = "addin", **options: Any) -> FileLog:
    return FileLog(app, clock=lambda: NOW, **options)


def names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def wait_for(condition: Callable[[], bool]) -> None:
    until = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < until, "timed out"
        time.sleep(0.02)


def lines(path: Path) -> list[str]:
    return path.read_bytes().decode("utf-8").splitlines()


# ---- .NET FileLoggerTests ----


def test_entries_go_to_a_dated_file_in_the_log_root_one_line_each(root: Path) -> None:
    with make() as log:
        log.log(event(1000, "first", category="Fadenstack.Test"))
        log.log(event(1001, "two\nlines", LogLevel.WARNING, "Fadenstack.Test"))

    [file] = list(logs(root).iterdir())
    assert file == logs(root) / "addin-20261028.log"
    written = lines(file)
    assert written == [
        "2026-10-28T09:30:00.0000000Z INF Fadenstack.Test 1000 first",
        "2026-10-28T09:30:00.0000000Z WRN Fadenstack.Test 1001 two\\nlines",
    ]


def test_the_app_name_is_made_safe_as_a_file_name(root: Path) -> None:
    with FileLog("../evil/app", clock=lambda: NOW) as log:
        log.log(event())

    assert names(logs(root)) == ["___evil_app-20261028.log"]


def test_a_blank_app_name_is_refused(root: Path) -> None:
    for blank in ("", "   "):
        with pytest.raises(ValueError, match="app name"):
            FileLog(blank)


def test_a_folder_below_the_log_root_is_allowed_and_any_other_is_refused(root: Path) -> None:
    inside = logs(root) / "agent"
    with FileLog("addin", folder=inside, clock=lambda: NOW) as log:
        log.log(event())
    assert len(list(inside.iterdir())) == 1

    for outside in (root / "data", logs(root) / ".." / "elsewhere", root / "logs-x", Path(root.anchor)):
        with pytest.raises(ValueError, match="log root"):
            FileLog("addin", folder=outside)
    assert not (root / "elsewhere").exists()


def test_a_file_that_would_pass_the_size_limit_is_numbered_and_a_new_one_started(root: Path) -> None:
    with make(max_file_bytes=300) as log:
        for i in range(10):
            log.log(event(i, "x" * 60))

    found = names(logs(root))
    assert "addin-20261028.log" in found
    assert "addin-20261028.log.1" in found
    assert "addin-20261028.log.2" in found
    assert all(p.stat().st_size <= 300 for p in logs(root).iterdir())
    assert sum(len(lines(p)) for p in logs(root).iterdir()) == 10
    assert lines(logs(root) / "addin-20261028.log.1")[0].startswith("2026-10-28T09:30:00.0000000Z INF c 0 ")  # .1 is the oldest


def test_files_older_than_the_limit_are_deleted_at_start_but_only_this_apps(root: Path) -> None:
    folder = logs(root)
    folder.mkdir(parents=True)

    def old(name: str, days_old: int) -> Path:
        path = folder / name
        path.write_text("old", "ascii")
        stamp = (NOW - timedelta(days=days_old)).timestamp()
        os.utime(path, (stamp, stamp))
        return path

    gone = old("addin-20260801.log", 90)
    rolled = old("addin-20260801.log.3", 90)
    recent = old("addin-20261020.log", 8)
    other_app = old("agent-20260801.log", 90)
    not_a_log = old("addin-notes.txt", 90)

    with make(max_age=timedelta(days=14)):
        pass

    assert not gone.exists()
    assert not rolled.exists()
    assert recent.exists()
    assert other_app.exists()
    assert not_a_log.exists()


def test_the_oldest_files_go_first_when_the_total_is_over_its_cap(root: Path) -> None:
    folder = logs(root)
    folder.mkdir(parents=True)
    for day in range(1, 5):
        path = folder / f"addin-2026102{day}.log"
        path.write_text("x" * 100, "ascii")
        stamp = (NOW + timedelta(days=day - 5)).timestamp()
        os.utime(path, (stamp, stamp))

    with make(max_total_bytes=250):
        pass

    assert names(folder) == ["addin-20261023.log", "addin-20261024.log"]


def test_a_full_queue_drops_entries_instead_of_holding_up_the_caller_and_says_so_in_the_file(root: Path) -> None:
    gate = threading.Event()  # the writer waits: the queue fills
    log = make(queue_capacity=2, writer_gate=gate)
    started = time.monotonic()
    for i in range(10):
        log.log(event(i))
    assert time.monotonic() - started < 2
    dropped = log.dropped
    gate.set()
    log.close()

    assert dropped == 8
    [file] = list(logs(root).iterdir())
    written = lines(file)
    assert len(written) == 3
    assert sum(1 for line in written if line.endswith("8 entries were dropped: the queue was full")) == 1


@pytest.mark.skipif(
    sys.platform != "win32", reason="only Windows refuses a write to a file another process holds without sharing"
)
def test_a_log_that_cannot_be_written_never_throws_into_the_caller(root: Path) -> None:
    from fadenstack.agents.audit import _ExclusiveFile  # noqa: PLC0415  # pyright: ignore[reportPrivateUsage]

    folder = logs(root)
    folder.mkdir(parents=True)
    (folder / "addin-20261028.log").write_text("", "ascii")
    held = _ExclusiveFile(str(folder / "addin-20261028.log"))
    assert held.acquire()
    try:
        with make() as log:
            log.log(event(1, "x"))
    finally:
        held.release()


def test_a_broken_event_never_throws_into_the_caller(root: Path) -> None:
    class Broken:
        level = LogLevel.INFORMATION

        @property
        def category(self) -> str:
            raise RuntimeError("formatter")

    with make() as log:
        log.log(Broken())  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]


def test_close_writes_what_is_queued_and_a_later_entry_is_ignored(root: Path) -> None:
    log = make()
    for i in range(50):
        log.log(event(i))

    log.close()
    log.log(event(99, "late"))
    log.close()  # a second close is nothing

    [file] = list(logs(root).iterdir())
    assert len(lines(file)) == 50


def test_a_file_that_cannot_be_made_owner_only_is_not_written_and_its_entries_are_counted(root: Path) -> None:
    refuse = True

    def step(path: str) -> None:
        if refuse:
            raise OSError("test")

    log = make(owner_only_step=step)
    for i in range(3):
        log.log(event(i, "secret entry"))
    # After each refused entry the writer also tries its "entries were dropped" note, which is refused too and leaves no file.
    wait_for(lambda: log.dropped == 3 and not any(logs(root).iterdir()))
    before = names(logs(root))
    refuse = False
    log.log(event(9, "later entry"))
    log.close()

    assert log.dropped == 3
    assert before == []  # no file was left behind
    [file] = list(logs(root).iterdir())
    text = file.read_text("utf-8")
    assert "secret entry" not in text
    assert "later entry" in text
    assert "3 entries were dropped: the log file could not be made owner-only" in text


def test_a_folder_that_stays_wider_than_owner_only_gets_one_warning_entry(root: Path) -> None:
    def wide(folder: str) -> bool:
        return False

    with make(folder_is_owner_only=wide) as log:
        log.log(event(1, "one"))
        log.log(event(2, "two"))

    [file] = list(logs(root).iterdir())
    written = lines(file)
    assert len(written) == 3
    assert "open to other users" in written[0]
    assert sum("open to other users" in line for line in written) == 1


@pytest.mark.skipif(not UNIX, reason="modes are for macOS and Linux")
def test_on_macos_and_linux_the_folder_is_0700_and_a_new_file_is_0600(root: Path) -> None:
    with make() as log:
        log.log(event())

    assert stat.S_IMODE(os.stat(logs(root)).st_mode) == 0o700
    [file] = list(logs(root).iterdir())
    assert stat.S_IMODE(file.stat().st_mode) == 0o600


@pytest.mark.skipif(not UNIX, reason="modes are for macOS and Linux")
def test_on_macos_and_linux_a_file_an_older_sdk_left_wide_is_made_0600_before_it_is_written(root: Path) -> None:
    folder = logs(root)
    folder.mkdir(parents=True)
    old = folder / "addin-20261028.log"
    old.write_text("old line\n", "ascii")
    old.chmod(0o644)

    with make() as log:
        log.log(event(1, "new line"))

    assert stat.S_IMODE(old.stat().st_mode) == 0o600
    assert len(lines(old)) == 2


@pytest.mark.skipif(not UNIX, reason="modes are for macOS and Linux")
def test_on_macos_and_linux_a_wide_folder_is_tightened_and_the_real_check_then_says_nothing(root: Path) -> None:
    folder = logs(root)
    folder.mkdir(parents=True)
    folder.chmod(0o750)

    with make() as log:
        log.log(event())

    assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700
    [file] = list(folder.iterdir())
    assert "open to other users" not in file.read_text("utf-8")


# ---- the TypeScript log's direct cases ----


def test_min_level_keeps_only_entries_at_or_above_it(root: Path) -> None:
    with make(min_level=LogLevel.WARNING) as log:
        for n, level in enumerate((LogLevel.DEBUG, LogLevel.INFORMATION, LogLevel.WARNING, LogLevel.ERROR), 1):
            log.log(event(n, f"Probe {n}", level))
        assert log.min_level is LogLevel.WARNING

    [file] = list(logs(root).iterdir())
    assert [line.split(" ", 4)[4] for line in lines(file)] == ["Probe 3", "Probe 4"]


async def test_entries_come_back_oldest_first_and_clear_removes_them(root: Path) -> None:
    clock = [NOW]
    with FileLog("addin", clock=lambda: clock[0]) as log:
        for n in range(3):
            clock[0] = NOW + timedelta(seconds=n)
            log.log(event(2000 + n, f"Probe {n}", LogLevel.WARNING, "Fadenstack.Agents"))

        got = await log.entries()
        assert got == [
            StoredLogEntry(NOW + timedelta(seconds=n), LogLevel.WARNING, "Fadenstack.Agents", 2000 + n, f"Probe {n}")
            for n in range(3)
        ]
        await log.clear()
        assert await log.entries() == []
        assert names(logs(root)) == []


# ---- LogRemoval ----


def test_remove_own_files_takes_this_apps_files_and_logging_goes_on_in_a_new_file(root: Path) -> None:
    log = make("word")
    log.log(event(1, "before"))
    wait_for(lambda: "word-20261028.log" in names(logs(root)))
    other = logs(root) / "desktop-20261028.log"
    other.write_text("another app's line\n", "ascii")

    removal = log.remove_own_files()

    assert removal == LogRemoval(1, 0)
    assert other.exists()  # another app's log is not this app's
    assert "word-20261028.log" not in names(logs(root))
    log.log(event(2, "after"))
    wait_for(lambda: "word-20261028.log" in names(logs(root)))
    log.close()
    text = (logs(root) / "word-20261028.log").read_text("utf-8")
    assert "after" in text
    assert "before" not in text


def test_remove_every_log_file_takes_every_other_file_and_the_folders_below_it(root: Path) -> None:
    log = make("word")
    log.log(event(1, "before"))
    wait_for(lambda: "word-20261028.log" in names(logs(root)))
    (logs(root) / "desktop-20261028.log").write_text("x", "ascii")
    (logs(root) / "desktop-20261028.log.1").write_text("x", "ascii")
    per_user = logs(root) / "u-1"
    per_user.mkdir()
    (per_user / "agent-20261028.log").write_text("x", "ascii")

    removal = FileLog.remove_every_log_file()

    assert removal == LogRemoval(4, 0)
    assert names(logs(root)) == ["u-1"]  # the folders stay, empty
    assert names(per_user) == []
    log.close()


def test_what_was_queued_before_the_removal_is_not_written_after_it(root: Path) -> None:
    gate = threading.Event()
    log = make("word", writer_gate=gate)
    log.log(event(1, "queued one"))
    log.log(event(2, "queued two"))

    removal = log.remove_own_files()
    gate.set()
    log.log(event(3, "after the removal"))
    wait_for(lambda: "word-20261028.log" in names(logs(root)))
    log.close()

    assert removal == LogRemoval(0, 0)  # nothing was written yet
    text = (logs(root) / "word-20261028.log").read_text("utf-8")
    assert "after the removal" in text
    assert "queued" not in text


def test_release_drops_what_is_queued_and_a_later_entry_starts_a_new_file(root: Path) -> None:
    gate = threading.Event()
    log = make(writer_gate=gate)
    log.log(event(1, "queued"))

    log.release()
    gate.set()
    log.log(event(2, "later"))
    log.close()

    [file] = list(logs(root).iterdir())
    assert file.read_text("utf-8").count("queued") == 0
    assert "later" in file.read_text("utf-8")


def test_the_report_of_a_removal_reaches_the_other_loggers_but_starts_no_new_file(root: Path) -> None:
    log = make("desktop")
    other: list[LogEvent] = []

    class Other:
        def log(self, event: LogEvent) -> None:
            other.append(event)

    both = tee_loggers(log, Other())
    both.log(event(1, "before"))
    wait_for(lambda: "desktop-20261028.log" in names(logs(root)))

    removal = FileLog.remove_files_of_registered_logs()
    with FileLog.not_into_files():
        both.log(event(2092, "report"))
    log.close()  # writes what is queued

    assert removal == LogRemoval(1, 0)
    assert [e.event_id for e in other] == [1, 2092]
    assert names(logs(root)) == []
    # Only that report skips the files: what is logged afterwards starts a new file, as before.
    with make("desktop") as next_log:
        next_log.log(event(5, "after"))
    assert "after" in (logs(root) / "desktop-20261028.log").read_text("utf-8")


@pytest.mark.skipif(
    sys.platform != "win32", reason="only Windows refuses to delete a file another process holds open without sharing"
)
def test_a_file_another_process_holds_without_sharing_is_counted_as_left(root: Path) -> None:
    logs(root).mkdir(parents=True)
    path = logs(root) / "desktop-20261028.log"
    path.write_text("another app's line\n", "ascii")
    with path.open("rb"):  # Python opens without FILE_SHARE_DELETE
        removal = FileLog.remove_every_log_file()

    assert removal == LogRemoval(0, 1)
    assert path.exists()


# ---- added for the port ----


def test_the_line_is_the_bytes_the_dotnet_sdk_writes(root: Path) -> None:
    with FileLog("addin", clock=lambda: NOW + timedelta(microseconds=123456)) as log:
        log.log(event(7, "a\r\nb\rc", LogLevel.ERROR, "Cat"))
        log.log(event(8, "plain", LogLevel.DEBUG, "Cat"))  # below the default level: not kept

    data = (logs(root) / "addin-20261028.log").read_bytes()
    assert data == b"2026-10-28T09:30:00.1234560Z ERR Cat 7 a\\nb\\nc" + os.linesep.encode("ascii")


def test_a_file_the_dotnet_sdk_wrote_reads_back_and_a_damaged_line_is_skipped(root: Path) -> None:
    folder = logs(root)
    folder.mkdir(parents=True)
    (folder / "addin-20261028.log.1").write_bytes(b"2026-10-28T09:29:00.0000000Z WRN Fadenstack.Client 1004 old one\r\n")
    (folder / "addin-20261028.log").write_bytes(
        b"2026-10-28T09:30:00.0000000Z CRT Cat 2 two words\n"
        b"not a line\n"
        b"yesterday INF Cat 3 bad time\n"
        b"2026-10-28T09:31:00.0000000Z INF Cat 4 \n"
    )
    (folder / "agent-20261028.log").write_bytes(b"2026-10-28T09:32:00.0000000Z INF Cat 5 another app\n")

    async def read() -> list[StoredLogEntry]:
        with make() as log:
            return await log.entries()

    import asyncio  # noqa: PLC0415

    got = asyncio.run(read())

    assert [(e.event_id, e.level, e.message) for e in got] == [
        (1004, LogLevel.WARNING, "old one"),
        (2, LogLevel.ERROR, "two words"),
        (4, LogLevel.INFORMATION, ""),
    ]
    assert got[0].at == datetime(2026, 10, 28, 9, 29, tzinfo=UTC)


def test_tee_loggers_gives_both_every_entry_and_a_broken_one_never_stops_the_other() -> None:
    first: list[LogEvent] = []
    second: list[LogEvent] = []

    class Good:
        def __init__(self, into: list[LogEvent]) -> None:
            self._into = into

        def log(self, event: LogEvent) -> None:
            self._into.append(event)

    class Broken:
        def log(self, event: LogEvent) -> None:
            raise RuntimeError("host logger broke")

    only = Good(second)
    assert tee_loggers(None, only) is only
    tee_loggers(Good(first), only).log(event(1))
    tee_loggers(Broken(), only).log(event(2))

    assert [e.event_id for e in first] == [1]
    assert [e.event_id for e in second] == [1, 2]


def test_retention_days_is_the_longest_age_among_the_logs_alive(root: Path) -> None:
    assert FileLog.retention_days() is None
    short = make("a", max_age=timedelta(days=3, hours=5))
    long = make("b", max_age=timedelta(days=30))
    try:
        assert FileLog.retention_days() == 30
        long.close()
        assert FileLog.retention_days() == 3
    finally:
        short.close()
        long.close()
    assert FileLog.retention_days() is None
    with make("c", max_age=timedelta(hours=2)):
        assert FileLog.retention_days() == 1


def test_the_options_have_the_dotnet_defaults_and_the_folder_is_the_log_root(root: Path) -> None:
    with make() as log:
        assert log.folder == str(logs(root))
        assert log.min_level is LogLevel.INFORMATION
        assert log.dropped == 0


def test_log_removal_adds_and_counts_a_missing_file_as_nothing(tmp_path: Path) -> None:
    kept = tmp_path / "a.log"
    kept.write_text("x", "ascii")

    removal = LogRemoval.delete([kept, tmp_path / "missing.log"])

    assert removal == LogRemoval(1, 0)
    assert removal + LogRemoval(2, 3) == LogRemoval(3, 3)
    assert LogRemoval() == LogRemoval(0, 0)


# ---- DiagnosticText ----

PROFILE = "C:\\Users\\anna"


def win(text: str, profile: str = PROFILE) -> str:
    return mask_user_paths(text, profile, windows=True)


def unix(text: str, profile: str = "/home/anna") -> str:
    return mask_user_paths(text, profile, windows=False)


def test_a_path_inside_an_exception_message_is_masked_with_either_slash() -> None:
    assert win("Could not find file 'C:\\Users\\anna\\Documents\\plan.docx'.") == (
        "Could not find file '%USERPROFILE%\\Documents\\plan.docx'."
    )
    assert (
        win("Could not find file 'C:/Users/anna/Documents/plan.docx'.")
        == "Could not find file '%USERPROFILE%/Documents/plan.docx'."
    )
    assert win("System.IO.IOException: access to C:\\Users\\anna\\a.txt and c:\\users\\ANNA\\b.txt") == (
        "System.IO.IOException: access to %USERPROFILE%\\a.txt and %USERPROFILE%\\b.txt"
    )


def test_the_letter_case_does_not_matter_on_windows_and_the_long_path_prefix_goes() -> None:
    assert win("c:\\USERS\\Anna\\x") == "%USERPROFILE%\\x"
    assert win("\\\\?\\C:\\Users\\anna\\x") == "%USERPROFILE%\\x"
    assert win("C:\\\\Users\\\\anna\\\\x") == "%USERPROFILE%\\\\x"  # escaped backslashes (JSON)
    assert win("file:///C:/Users/anna/x") == "file:///%USERPROFILE%/x"


def test_the_same_user_name_on_another_drive_is_masked_too() -> None:
    assert win("D:\\Users\\anna\\x and C:/users/anna/y") == "%USERPROFILE%\\x and %USERPROFILE%/y"
    assert mask_user_paths("E:\\Profiles\\anna\\x and C:\\Users\\anna\\y", "E:\\Profiles\\anna", windows=True) == (
        "%USERPROFILE%\\x and %USERPROFILE%\\y"
    )


def test_a_path_of_another_user_is_left_alone() -> None:
    other = (
        r"Access to C:\Users\bert\Documents\x.txt and C:\Users\anna2\y "
        r"and C:\Users\anna-old\z and C:\Users\anna.old\w is denied"
    )
    assert win(other) == other
    assert win("C:\\Users\\bert\\x and C:\\Users\\anna\\y") == "C:\\Users\\bert\\x and %USERPROFILE%\\y"
    assert win("D:\\Data\\Users\\bert\\x and C:\\Program Files\\x") == "D:\\Data\\Users\\bert\\x and C:\\Program Files\\x"


def test_the_profile_alone_at_the_end_of_a_sentence_or_a_quote_is_masked() -> None:
    assert win("in C:\\Users\\anna.") == "in %USERPROFILE%."
    assert win('in "C:\\Users\\anna"') == 'in "%USERPROFILE%"'
    assert win("C:\\Users\\anna\\") == "%USERPROFILE%\\"


def test_elsewhere_the_profile_becomes_a_tilde_and_the_case_counts() -> None:
    assert unix("Could not find file '/home/anna/Documents/plan.docx'.") == "Could not find file '~/Documents/plan.docx'."
    assert unix("/home/bert/x and /home/Anna/y and /mnt/home/anna/z and /home/anna/w") == (
        "/home/bert/x and /home/Anna/y and /mnt/home/anna/z and ~/w"
    )
    assert unix("/Users/anna/Library/x", "/Users/anna") == "~/Library/x"
    assert unix("/home/annabel/x") == "/home/annabel/x"
    assert unix("C:\\Users\\anna\\x") == "C:\\Users\\anna\\x"  # no Windows form where the OS is not Windows


def test_text_without_a_path_and_an_unknown_profile_stay_as_they_are() -> None:
    assert win("nothing here") == "nothing here"
    assert win("") == ""
    assert mask_user_paths("C:\\Users\\anna\\x", "", windows=True) == "C:\\Users\\anna\\x"
    with pytest.raises(TypeError):
        mask_user_paths(None)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]


def test_the_real_profile_of_this_user_is_masked() -> None:
    profile = str(Path.home())
    if not profile:
        return

    masked = mask_user_paths(f"Could not find file '{Path(profile) / 'Documents' / 'plan.docx'}'.")

    token = "%USERPROFILE%" if sys.platform == "win32" else "~"
    assert masked.startswith(f"Could not find file '{token}")
    assert profile.lower() not in masked.lower() if sys.platform == "win32" else profile not in masked
