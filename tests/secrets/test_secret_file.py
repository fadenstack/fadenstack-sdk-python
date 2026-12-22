"""`write_owner_only`: the file every store keeps a secret in (tokens, stored approvals); `write_new_owner_only` for a file that
must not be there yet (a key). .NET: `Fadenstack.Client.Tests/SecretFileTests.cs`.
"""

from __future__ import annotations

import os
import stat
import sys
import threading
import time
from pathlib import Path

import pytest

from fadenstack.secrets import read_kept, read_shared, write_owner_only
from fadenstack.secrets.secret_protection import owner_only_failed, write_new_owner_only


def test_writers_at_once_never_clash_and_never_tear_the_file(tmp_path: Path) -> None:
    target = tmp_path / "x.token"
    # Each writer writes its own letter, large enough that a torn file would mix two.
    payloads = [bytes([ord("a") + i]) * (128 * 1024) for i in range(6)]
    torn = 0
    reads = 0
    stop = threading.Event()
    errors: list[BaseException] = []

    def reader() -> None:
        nonlocal torn, reads
        # Reads the way the stores do; on Windows a read can find the file just replaced and be refused, which is told "try
        # again", not a torn file.
        while not stop.is_set():
            try:
                data = read_shared(target)
                reads += 1
                if data not in payloads:
                    torn += 1
            except OSError:
                pass  # before the first write, or the instant of a replace
            time.sleep(0.001)

    def writer(payload: bytes) -> None:
        try:
            for _ in range(15):
                write_owner_only(target, payload)
        except BaseException as error:
            errors.append(error)

    read_thread = threading.Thread(target=reader)
    read_thread.start()
    try:
        writers = [threading.Thread(target=writer, args=(p,)) for p in payloads]
        for thread in writers:
            thread.start()
        for thread in writers:
            thread.join()
    finally:
        stop.set()
        read_thread.join()

    assert errors == []  # none threw
    assert torn == 0
    assert reads > 0, "the reader never read the file, so it proved nothing"
    assert target.read_bytes() in payloads
    assert list(tmp_path.iterdir()) == [target]  # no temporary file left behind


def _write_new(target: Path, number: int, start: threading.Barrier, written: list[bool | None]) -> None:
    start.wait()
    written[number] = write_new_owner_only(target, bytes([number]))


def test_of_several_writers_of_a_new_file_exactly_one_writes_it(tmp_path: Path) -> None:
    for round_number in range(50):
        target = tmp_path / f"x.key{round_number}"
        start = threading.Barrier(6)
        written: list[bool | None] = [None] * 6
        threads = [threading.Thread(target=_write_new, args=(target, i, start, written)) for i in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert sorted(written, key=bool) == [False] * 5 + [True]  # none threw
        first = written.index(True)
        assert target.read_bytes() == bytes([first])  # the one that was told so
        assert not write_new_owner_only(target, bytes([99]))
        assert target.read_bytes() == bytes([first])
        assert list(tmp_path.iterdir()) == [target]  # no temporary file left behind
        target.unlink()


def test_the_file_is_made_owner_only_while_it_is_still_empty(tmp_path: Path) -> None:
    target = tmp_path / "x.token"
    length_when_restricted: list[int] = []
    write_owner_only(target, b"secret", lambda file: length_when_restricted.append(os.path.getsize(file)))

    assert length_when_restricted == [0]
    assert target.read_bytes() == b"secret"


def test_when_the_file_cannot_be_made_owner_only_nothing_is_written_and_the_old_file_stays(tmp_path: Path) -> None:
    target = tmp_path / "x.token"
    target.write_bytes(b"old")

    def refuse(_: str) -> None:
        raise OSError("The mode could not be set.")

    with pytest.raises(OSError, match="mode could not be set"):
        write_owner_only(target, b"secret", refuse)

    assert target.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [target]


def test_the_error_names_the_kind_of_failure_never_the_path() -> None:
    error = owner_only_failed("errno 1")

    assert isinstance(error, OSError)
    assert "errno 1" in str(error)
    assert os.sep not in str(error)


@pytest.mark.skipif(sys.platform == "win32", reason="the user profile is the user's, and DPAPI encrypts")
def test_on_macos_and_linux_the_file_is_the_owners_only(tmp_path: Path) -> None:
    target = tmp_path / "x.token"
    write_owner_only(target, b"secret")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    write_owner_only(target, b"again")  # replacing keeps it so
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert write_new_owner_only(tmp_path / "x.key", b"secret")
    assert stat.S_IMODE((tmp_path / "x.key").stat().st_mode) == 0o600


async def test_a_missing_file_reads_as_nothing_kept_and_a_present_one_as_its_bytes(tmp_path: Path) -> None:
    target = tmp_path / "x.token"
    assert await read_kept(target) is None
    assert await read_kept(tmp_path / "no-such-folder" / "x.token") is None
    write_owner_only(target, b"kept")
    assert await read_kept(target) == b"kept"


def test_a_reader_that_shares_does_not_hold_up_a_writers_rename(tmp_path: Path) -> None:
    target = tmp_path / "x.token"
    write_owner_only(target, b"one")
    # read_shared returns the bytes it opened; a writer may replace the file at once afterwards
    assert read_shared(target) == b"one"
    write_owner_only(target, b"two")
    assert read_shared(target) == b"two"
