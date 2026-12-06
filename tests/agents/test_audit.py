"""The person's record of tool calls: the chain's format (shared vectors with the other SDKs), the file log, and what verify finds
when a line is changed, deleted, swapped, borrowed or forged. OWASP ASVS 5.0 V16 (security logging: integrity). TypeScript:
`test/audit.test.ts`. .NET: `Fadenstack.Agents.Tests/AuditLogTests.cs`.

Adaptations: the TypeScript tests change an IndexedDB database behind the log's back; these change the .NET SDK's files
(`audit.jsonl`, `audit-head.json`, `audit-anchor.json`), as the .NET tests do. A protector that XORs the bytes (the .NET tests'
`FakeEncryptingProtector`) makes the files readable by the test, and the clock is the test's.

Not yet ported:
- "a row copied as it is from another person's database cannot be opened" (TypeScript): a browser binds a record to its database
  through the protector's `context`; a file has no such context (a line from another person's log is found by its seal: "a line
  from another person's log does not hold").
- the six machine policy cases and "without a policy the retention is not set" (TypeScript and .NET): they need `MachinePolicy`,
  which is not ported yet. `AuditRetention` itself is tested at the end.
- the AuditWiring cases (the agent writes the record, the events carry the hash) are in `test_audit_wiring.py`.

Added for the port (at the end): files that are exactly the bytes the .NET SDK writes (a chain, its key, its head, its anchor)
read and verified,
and what this SDK writes is the same shape; `audit_iso`, `audit_to_wire`, `audit_from_wire`, `next_audit_entry`,
`verify_audit_chain`, `AuditRetention`, the constants, the log's own files and the default folder.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from fadenstack.agents.audit import (
    ARGUMENTS_SHA256_FEATURE,
    AUDIT_VERSION,
    AUDIT_ZEROS,
    AuditAnchor,
    AuditDecisions,
    AuditEntry,
    AuditExportFormat,
    AuditHead,
    AuditKinds,
    AuditLog,
    AuditOutcomes,
    AuditProblems,
    AuditRecord,
    AuditRetention,
    AuditScopes,
    AuditVerification,
    FileAuditLog,
    MemoryAuditLog,
    arguments_sha256,
    audit_anchor_seal,
    audit_canonical_text,
    audit_export_text,
    audit_from_wire,
    audit_hash,
    audit_head_seal,
    audit_iso,
    audit_seal,
    audit_to_wire,
    next_audit_entry,
    verify_audit_chain,
)
from fadenstack.client.storage import paths


class XorProtector:
    """The .NET tests' `FakeEncryptingProtector`: every byte XOR 0x5A."""

    encrypts = True

    def protect(self, data: bytes) -> bytes:
        return bytes(b ^ 0x5A for b in data)

    def unprotect(self, data: bytes) -> bytes:
        return self.protect(data)


PROTECTOR = XorProtector()
START = datetime(2026, 11, 16, 9, 30, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path / "audit-tests"


@pytest.fixture
def open_log(folder: Path, clock: Clock) -> Callable[..., FileAuditLog]:
    def make(name: str = "log") -> FileAuditLog:
        return FileAuditLog(folder / name, PROTECTOR, clock)

    return make


def record(
    tool: str = "read_page",
    decision: str = AuditDecisions.MODE,
    outcome: str = AuditOutcomes.RAN,
    app: str = "Word",
    **more: object,
) -> AuditRecord:
    values: dict[str, object] = {
        "app": app,
        "agent": "writer",
        "chat": "chat-1",
        "turn": "turn-1",
        "tool": tool,
        "class_": "read",
        "source": "host",
        "decision": decision,
        "outcome": outcome,
        "arguments_sha256": arguments_sha256('{"page":1}'),
    }
    values.update(more)
    return AuditRecord(**values)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]


def file_of(folder: Path, name: str = "log") -> Path:
    return folder / name / FileAuditLog.FILE_NAME


def lines_of(path: Path) -> list[str]:
    return path.read_bytes().decode("ascii").split("\n")[:-1]


def put_lines(path: Path, lines: list[str]) -> None:
    path.write_bytes("".join(line + "\n" for line in lines).encode("ascii"))


def decode(line: str) -> AuditEntry:
    entry = audit_from_wire(json.loads(PROTECTOR.unprotect(base64.b64decode(line))))
    assert entry is not None
    return entry


def encode(entry: AuditEntry) -> str:
    return base64.b64encode(PROTECTOR.protect(json.dumps(audit_to_wire(entry), separators=(",", ":")).encode("ascii"))).decode(
        "ascii"
    )


def key_of(folder: Path, name: str = "log") -> bytes:
    return PROTECTOR.unprotect((folder / name / FileAuditLog.SEAL_KEY_NAME).read_bytes())


def reseal(entry: AuditEntry, key: bytes) -> AuditEntry:
    """An entry as an attacker who holds the key would forge it: hash and seal both hold."""
    digest = audit_hash(entry)
    return replace(entry, hash=digest, seal=audit_seal(key, digest))


async def append_many(log: AuditLog, count: int, make: Callable[[], AuditRecord] = record) -> None:
    for _ in range(count):
        await log.append(make())


# ---- the format, the same vectors as the other SDKs ----

VECTOR_KEY = bytes(range(32))


def vector_one() -> AuditEntry:
    return AuditEntry(
        seq=1,
        time=datetime(2026, 11, 16, 9, 30, 0, 123000, tzinfo=UTC),
        kind="tool",
        app="Word",
        agent="writer",
        chat="chat-1",
        turn="turn-1",
        tool="read_page",
        class_="read",
        source="host",
        decision="mode",
        outcome="ran",
        arguments_sha256=arguments_sha256('{"page":1}'),
        prev=AUDIT_ZEROS,
    )


def vector_two() -> AuditEntry:
    return AuditEntry(
        seq=2,
        time=datetime(2026, 11, 16, 9, 30, 5, 7000, tzinfo=UTC),
        kind="tool",
        app="Excel",
        agent="writer",
        chat="chat-1",
        turn="turn-2",
        tool="delete_page",
        class_="destructive",
        source="mcp",
        server="files",
        decision="asked_approved",
        scope="once",
        outcome="ran",
        arguments_sha256=arguments_sha256('{"name":"café"}'),
        prev="bd9a85855ec1225e80f87aca01e2df62576b870b10dde8646a8f753e38fafea9",
    )


def test_the_shared_vectors_give_the_same_arguments_hashes_hashes_and_seals_as_the_other_sdks() -> None:
    one = vector_one()
    two = vector_two()
    assert one.arguments_sha256 == "70fb0185588d2e765454a7927f2792ae2b6faa2516781deb69864246e0803d05"
    assert two.arguments_sha256 == "645fa443126a8954fc6d871912b8fc67bc2ee8feae417efe55546251962ca74d"  # UTF-8
    assert audit_hash(one) == "bd9a85855ec1225e80f87aca01e2df62576b870b10dde8646a8f753e38fafea9"
    assert audit_seal(VECTOR_KEY, audit_hash(one)) == "91k1kG1HT7VKBq8H4KqYLxwIOpCel/S/XC3OSfDoGfg="
    assert audit_hash(two) == "4ede970e8bfea453d7762d5b94669e6ec36fb8b6175ff9419fcc61228dffc6a2"
    assert audit_seal(VECTOR_KEY, audit_hash(two)) == "W96Za/zLEg2/Eopq8rv7EgtpDs/Jbc6h/mUCQblIsO8="
    assert audit_anchor_seal(VECTOR_KEY, 7, audit_hash(one)) == "k1NEiONJG9RFLUFaoPd4RhaN7N+bJVDg5RLzCmrVrbQ="
    assert audit_head_seal(VECTOR_KEY, 7, audit_hash(one)) == "kQnmGQD/HVREn3S+2Wge+RAR7wEUNYQggSql1Ys2i+w="


def test_the_canonical_text_is_the_version_and_the_fields_in_order_with_nothing_for_an_absent_one() -> None:
    assert audit_canonical_text(vector_one()) == (
        "fadenstack.audit.v1\n1\n2026-11-16T09:30:00.123Z\ntool\nWord\nwriter\nchat-1\nturn-1\nread_page\nread\nhost\n\nmode\n\nran\n"
        f"70fb0185588d2e765454a7927f2792ae2b6faa2516781deb69864246e0803d05\n{AUDIT_ZEROS}"
    )


# ---- the log ----


async def test_numbers_entries_from_one_links_them_and_verifies_intact(
    open_log: Callable[..., FileAuditLog], clock: Clock
) -> None:
    log = open_log()
    first = await log.append(record())
    clock.advance(seconds=1)
    second = await log.append(record("add_comment", AuditDecisions.ASKED_APPROVED))

    assert (first.seq, first.prev) == (1, AUDIT_ZEROS)
    assert (second.seq, second.prev) == (2, first.hash)
    assert await log.verify() == AuditVerification(
        intact=True, entries=2, first_seq=1, first_time=START, last_time=START + timedelta(seconds=1)
    )


async def test_an_empty_log_is_intact_and_the_lines_on_disk_hold_no_readable_text(
    open_log: Callable[..., FileAuditLog], folder: Path
) -> None:
    log = open_log()
    assert (await log.verify()).intact
    await log.append(record("read_page_secret_name"))

    on_disk = file_of(folder).read_text("ascii")
    assert "read_page_secret_name" not in on_disk
    assert "writer" not in on_disk
    assert (folder / "log" / FileAuditLog.SEAL_KEY_NAME).exists()


async def test_another_instance_carries_on_the_same_chain(open_log: Callable[..., FileAuditLog]) -> None:
    await open_log().append(record())
    nxt = await open_log().append(record())

    assert nxt.seq == 2
    assert (await open_log().verify()).intact


async def test_two_writers_of_two_apps_in_parallel_never_fork_the_chain(open_log: Callable[..., FileAuditLog]) -> None:
    one = open_log()
    two = open_log()  # another process in real life: its own instance, the same folder

    entries = await asyncio.gather(
        *[one.append(record(app="Word")) for _ in range(20)], *[two.append(record(app="Excel")) for _ in range(20)]
    )

    assert sorted(e.seq for e in entries) == list(range(1, 41))
    result = await one.verify()
    assert result.intact, result.problem
    assert result.entries == 40


async def test_a_changed_field_is_found_at_its_entry(open_log: Callable[..., FileAuditLog], folder: Path) -> None:
    log = open_log()
    await append_many(log, 4)
    lines = lines_of(file_of(folder))
    lines[2] = encode(replace(decode(lines[2]), decision=AuditDecisions.ASKED_APPROVED))  # hash and seal left as they were
    put_lines(file_of(folder), lines)

    result = await log.verify()

    assert not result.intact
    assert (result.broken_at_seq, result.problem) == (3, AuditProblems.HASH_MISMATCH)


async def test_a_deleted_line_is_found_where_the_number_is_missing(open_log: Callable[..., FileAuditLog], folder: Path) -> None:
    log = open_log()
    await append_many(log, 4)
    lines = lines_of(file_of(folder))
    del lines[1]
    put_lines(file_of(folder), lines)

    result = await log.verify()

    assert not result.intact
    assert (result.broken_at_seq, result.problem) == (2, AuditProblems.SEQ_GAP)


async def test_swapped_lines_are_found(open_log: Callable[..., FileAuditLog], folder: Path) -> None:
    log = open_log()
    await append_many(log, 4)
    lines = lines_of(file_of(folder))
    lines[1], lines[2] = lines[2], lines[1]
    put_lines(file_of(folder), lines)

    result = await log.verify()

    assert not result.intact
    assert (result.broken_at_seq, result.problem) == (2, AuditProblems.SEQ_GAP)


async def test_a_line_from_another_persons_log_does_not_hold(open_log: Callable[..., FileAuditLog], folder: Path) -> None:
    mine = open_log("mine")
    theirs = open_log("theirs")
    for _ in range(3):
        await mine.append(record())  # the same fields and times: only the keys differ
        await theirs.append(record())
    lines = lines_of(file_of(folder, "mine"))
    lines[1] = lines_of(file_of(folder, "theirs"))[1]
    put_lines(file_of(folder, "mine"), lines)

    result = await mine.verify()

    assert not result.intact
    assert (result.broken_at_seq, result.problem) == (2, AuditProblems.SEAL_MISMATCH)


async def test_a_forged_seal_does_not_hold(open_log: Callable[..., FileAuditLog], folder: Path) -> None:
    log = open_log()
    await append_many(log, 3)
    lines = lines_of(file_of(folder))
    lines[1] = encode(replace(decode(lines[1]), seal=audit_seal(bytes(32), decode(lines[1]).hash)))
    put_lines(file_of(folder), lines)

    result = await log.verify()

    assert (result.broken_at_seq, result.problem) == (2, AuditProblems.SEAL_MISMATCH)


async def test_an_entry_that_links_to_the_wrong_predecessor_is_found_even_when_hash_and_seal_hold(
    open_log: Callable[..., FileAuditLog], folder: Path
) -> None:
    log = open_log()
    await append_many(log, 3)
    key = key_of(folder)
    lines = lines_of(file_of(folder))
    lines[1] = encode(reseal(replace(decode(lines[1]), prev="a" * 64), key))  # someone who holds the key, linking elsewhere
    put_lines(file_of(folder), lines)

    result = await log.verify()

    assert (result.broken_at_seq, result.problem) == (2, AuditProblems.PREV_MISMATCH)


async def test_a_line_that_cannot_be_read_is_found_without_its_content(
    open_log: Callable[..., FileAuditLog], folder: Path
) -> None:
    log = open_log()
    await append_many(log, 3)
    lines = lines_of(file_of(folder))
    lines[1] = "not-an-entry"
    put_lines(file_of(folder), lines)

    result = await log.verify()

    assert (result.broken_at_seq, result.problem) == (2, AuditProblems.UNREADABLE)
    assert "not-an-entry" not in repr(result)
    assert "read_page" not in repr(result)


async def test_a_damaged_last_line_does_not_stop_the_log_and_the_next_verify_reports_it(
    open_log: Callable[..., FileAuditLog], folder: Path
) -> None:
    log = open_log()
    await log.append(record())
    with file_of(folder).open("ab") as stream:
        stream.write(b"garbage-without-newline")

    nxt = await log.append(record())  # still written, on a line of its own

    assert nxt.seq == 2
    result = await log.verify()
    assert not result.intact
    assert result.problem == AuditProblems.UNREADABLE


# ---- the sealed head: the end of the log ----


async def test_a_tail_cut_by_one_entry_or_by_several_is_found(open_log: Callable[..., FileAuditLog], folder: Path) -> None:
    log = open_log()
    await append_many(log, 5)
    lines = lines_of(file_of(folder))

    put_lines(file_of(folder), lines[:4])
    one = await log.verify()
    assert not one.intact
    assert (one.broken_at_seq, one.problem) == (5, AuditProblems.HEAD_MISMATCH)

    put_lines(file_of(folder), lines[:2])
    several = await log.verify()
    assert (several.broken_at_seq, several.problem) == (3, AuditProblems.HEAD_MISMATCH)

    file_of(folder).write_bytes(b"")
    assert (await log.verify()).problem == AuditProblems.HEAD_MISMATCH  # everything gone


async def test_a_deleted_head_is_found_and_a_log_from_before_the_head_takes_one_with_its_next_append(
    open_log: Callable[..., FileAuditLog], folder: Path
) -> None:
    log = open_log()
    await append_many(log, 3)
    head = folder / "log" / FileAuditLog.HEAD_NAME
    head.unlink()

    missing = await log.verify()
    assert (missing.broken_at_seq, missing.problem) == (3, AuditProblems.HEAD_MISSING)

    await log.append(record())  # a valid chain without a head: the head is written once, with this entry
    assert (await log.verify()).intact
    assert head.exists()


async def test_a_forged_or_stale_head_is_found(open_log: Callable[..., FileAuditLog], folder: Path) -> None:
    log = open_log()
    await append_many(log, 3)
    head = folder / "log" / FileAuditLog.HEAD_NAME
    text = head.read_text("ascii")

    head.write_text(text.replace('"seq":3', '"seq":2'), "ascii")  # another number, the old seal
    assert (await log.verify()).problem == AuditProblems.HEAD_MISMATCH

    head.write_text("not json", "ascii")
    assert (await log.verify()).problem == AuditProblems.HEAD_MISMATCH

    head.write_text(text, "ascii")
    assert (await log.verify()).intact


async def test_pruning_leaves_the_head_alone_and_the_head_goes_with_the_log(
    open_log: Callable[..., FileAuditLog], folder: Path, clock: Clock
) -> None:
    log = open_log()
    await append_many(log, 2)
    head = (folder / "log" / FileAuditLog.HEAD_NAME).read_text("ascii")
    clock.advance(days=400)
    await log.prune(180)

    assert (folder / "log" / FileAuditLog.HEAD_NAME).read_text("ascii") == head
    assert (await log.verify()).intact


# ---- retention ----


async def three_at_one_hundred_days(log: AuditLog, clock: Clock) -> None:
    for _ in range(3):
        await log.append(record())
        clock.advance(days=100)


async def test_pruning_removes_the_old_start_and_leaves_a_sealed_anchor_so_the_rest_still_verifies(
    open_log: Callable[..., FileAuditLog], folder: Path, clock: Clock
) -> None:
    log = open_log()
    await three_at_one_hundred_days(log, clock)  # entries at day 0, 100 and 200; now is day 300: 180 days keep the last one

    assert await log.prune(180) == 2

    result = await log.verify()
    assert result.intact, result.problem
    assert (result.entries, result.first_seq) == (1, 3)
    assert (folder / "log" / FileAuditLog.ANCHOR_NAME).exists()
    assert (await log.append(record())).seq == 4  # the chain goes on
    assert (await log.verify()).intact


async def test_without_its_anchor_or_with_a_changed_one_a_pruned_log_does_not_verify(
    open_log: Callable[..., FileAuditLog], folder: Path, clock: Clock
) -> None:
    log = open_log()
    await three_at_one_hundred_days(log, clock)
    await log.prune(180)
    anchor = folder / "log" / FileAuditLog.ANCHOR_NAME
    kept = anchor.read_text("ascii")

    anchor.write_text(kept.replace('"seq":2', '"seq":5'), "ascii")
    assert (await log.verify()).problem == AuditProblems.ANCHOR_MISMATCH

    anchor.unlink()
    missing = await log.verify()
    assert (missing.broken_at_seq, missing.problem) == (3, AuditProblems.ANCHOR_MISSING)


async def test_pruning_everything_leaves_an_empty_log_that_carries_on_from_the_anchor(
    open_log: Callable[..., FileAuditLog], clock: Clock
) -> None:
    log = open_log()
    await append_many(log, 2)
    clock.advance(days=400)

    assert await log.prune(180) == 2

    assert (await log.verify()).intact
    assert (await log.append(record())).seq == 3
    assert (await log.verify()).intact


async def test_nothing_old_means_nothing_removed_and_no_anchor(open_log: Callable[..., FileAuditLog], folder: Path) -> None:
    log = open_log()
    await log.append(record())

    assert await log.prune(180) == 0
    assert not (folder / "log" / FileAuditLog.ANCHOR_NAME).exists()


# ---- export ----


async def test_the_csv_has_the_verification_on_top_and_one_row_per_entry_and_is_safe_in_a_spreadsheet(
    open_log: Callable[..., FileAuditLog],
) -> None:
    log = open_log()
    await log.append(record('=HYPERLINK("x")', server="a,b"))

    lines = (await log.export(AuditExportFormat.CSV)).split("\r\n")

    assert lines[0] == "verification,intact,entries,first_seq,first_time,last_time,broken_at_seq,problem"
    assert lines[1] == "verification,true,1,1,2026-11-16T09:30:00.000Z,2026-11-16T09:30:00.000Z,,"
    assert (
        lines[3]
        == "seq,time,kind,app,agent,chat,turn,tool,class,source,server,decision,scope,outcome,arguments_sha256,prev,hash,seal"
    )
    assert '\'=HYPERLINK(""x"")' in lines[4]  # quoted, and not a formula
    assert '"a,b"' in lines[4]


async def test_the_csv_of_a_damaged_log_says_so_at_the_top(open_log: Callable[..., FileAuditLog], folder: Path) -> None:
    log = open_log()
    await append_many(log, 2)
    put_lines(file_of(folder), [lines_of(file_of(folder))[0], "junk"])

    assert (await log.export(AuditExportFormat.CSV)).split("\r\n")[1].startswith("verification,false,1,1,")


async def test_the_html_is_one_page_with_escaped_text_inline_style_no_script_and_no_outside_resource(
    open_log: Callable[..., FileAuditLog],
) -> None:
    log = open_log()
    await log.append(record("<script>alert(1)</script>", server='"><img src=http://evil.test/x>'))

    page = await log.export(AuditExportFormat.HTML)

    assert page.startswith("<!DOCTYPE html>")
    tags = {m.replace("/", "") for m in re.findall(r"<(/?[a-zA-Z0-9]+)", page)}
    assert tags <= {
        "html",
        "head",
        "meta",
        "title",
        "style",
        "body",
        "h1",
        "p",
        "span",
        "table",
        "thead",
        "tbody",
        "tr",
        "th",
        "td",
    }
    assert "@import" not in page
    assert "url(" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<table>" in page
    assert "Intact" in page


# ---- in memory ----


async def test_the_memory_log_keeps_the_same_chain_and_checks(clock: Clock) -> None:
    log = MemoryAuditLog(clock)
    await append_many(log, 2)
    clock.advance(days=400)

    assert (await log.verify()).intact
    assert await log.prune(180) == 2
    assert (await log.append(record())).seq == 3
    assert (await log.verify()).intact


# ---- added for the port: the files are the bytes the .NET SDK writes ----

DOTNET_ONE = (
    '{"seq":1,"time":"2026-11-16T09:30:00.123Z","kind":"tool","app":"Word","agent":"writer","chat":"chat-1","turn":"turn-1",'
    '"tool":"read_page","class":"read","source":"host","server":null,"decision":"mode","scope":null,"outcome":"ran",'
    '"arguments_sha256":"70fb0185588d2e765454a7927f2792ae2b6faa2516781deb69864246e0803d05",'
    '"prev":"0000000000000000000000000000000000000000000000000000000000000000",'
    '"hash":"bd9a85855ec1225e80f87aca01e2df62576b870b10dde8646a8f753e38fafea9","seal":"91k1kG1HT7VKBq8H4KqYLxwIOpCel/S/XC3OSfDoGfg="}'
)
"""What .NET's `AuditChain.ToJson` writes for the first vector (`Utf8JsonWriter`: compact, fixed order, nulls kept; the `/` of the
seal is not escaped)."""

DOTNET_TWO = (
    '{"seq":2,"time":"2026-11-16T09:30:05.007Z","kind":"tool","app":"Excel","agent":"writer","chat":"chat-1","turn":"turn-2",'
    '"tool":"delete_page","class":"destructive","source":"mcp","server":"files","decision":"asked_approved","scope":"once",'
    '"outcome":"ran","arguments_sha256":"645fa443126a8954fc6d871912b8fc67bc2ee8feae417efe55546251962ca74d",'
    '"prev":"bd9a85855ec1225e80f87aca01e2df62576b870b10dde8646a8f753e38fafea9",'
    '"hash":"4ede970e8bfea453d7762d5b94669e6ec36fb8b6175ff9419fcc61228dffc6a2","seal":"W96Za/zLEg2/Eopq8rv7EgtpDs/Jbc6h/mUCQblIsO8="}'
)


def line_of(json_text: str) -> str:
    """One line of `audit.jsonl`: the JSON protected, in base64, ASCII."""
    return base64.b64encode(PROTECTOR.protect(json_text.encode("utf-8"))).decode("ascii")


def dotnet_text(seal: str) -> str:
    """A base64 seal as .NET's `Utf8JsonWriter` writes it into JSON: its default encoder writes `+` as a backslash and
    `u002B` (and leaves `/` and `=`)."""
    return seal.replace("+", chr(92) + "u002B")


def hmac_base64(text: str) -> str:
    return base64.b64encode(hmac.new(VECTOR_KEY, text.encode("utf-8"), hashlib.sha256).digest()).decode("ascii")


def write_dotnet_files(directory: Path, *, lines: list[str] | None = None, newline: str = "\n", head_seq: int = 2) -> None:
    """A folder as the .NET `FileAuditLog` leaves it after two appends of the vectors' entries."""
    directory.mkdir(parents=True)
    body = lines if lines is not None else [line_of(DOTNET_ONE), line_of(DOTNET_TWO)]
    (directory / "audit.jsonl").write_bytes("".join(line + newline for line in body).encode("ascii"))
    (directory / "audit-seal.key").write_bytes(PROTECTOR.protect(VECTOR_KEY))
    head_hash = "4ede970e8bfea453d7762d5b94669e6ec36fb8b6175ff9419fcc61228dffc6a2"  # the hash of the second vector
    seal = hmac_base64(f"fadenstack.audit.head.v1\n{head_seq}\n{head_hash}")
    (directory / "audit-head.json").write_bytes(f'{{"seq":{head_seq},"hash":"{head_hash}","seal":"{seal}"}}'.encode("ascii"))


async def test_a_log_written_by_the_dotnet_sdk_reads_and_verifies(tmp_path: Path, clock: Clock) -> None:
    write_dotnet_files(tmp_path / "net")
    log = FileAuditLog(tmp_path / "net", PROTECTOR, clock)

    result = await log.verify()

    assert result.intact, result.problem
    assert (result.entries, result.first_seq) == (2, 1)
    assert result.first_time == datetime(2026, 11, 16, 9, 30, 0, 123000, tzinfo=UTC)
    assert result.last_time == datetime(2026, 11, 16, 9, 30, 5, 7000, tzinfo=UTC)
    csv = (await log.export(AuditExportFormat.CSV)).split("\r\n")
    assert csv[4].startswith("1,2026-11-16T09:30:00.123Z,tool,Word,writer,chat-1,turn-1,read_page,read,host,,mode,,ran,70fb0185")
    assert csv[5].startswith("2,2026-11-16T09:30:05.007Z,tool,Excel,writer,chat-1,turn-2,delete_page,destructive,mcp,files,")


async def test_a_log_written_by_the_dotnet_sdk_on_windows_with_crlf_line_ends_reads_too(tmp_path: Path, clock: Clock) -> None:
    write_dotnet_files(tmp_path / "net", newline="\r\n")

    assert (await FileAuditLog(tmp_path / "net", PROTECTOR, clock).verify()).intact


async def test_this_sdk_carries_on_a_log_the_dotnet_sdk_began_and_writes_the_same_shape(tmp_path: Path, clock: Clock) -> None:
    write_dotnet_files(tmp_path / "net")
    log = FileAuditLog(tmp_path / "net", PROTECTOR, clock)
    clock.advance(seconds=7)

    entry = await log.append(record("edit_page", AuditDecisions.SAVED_APPROVAL, scope=AuditScopes.ALWAYS, server="files"))

    assert (entry.seq, entry.prev) == (3, "4ede970e8bfea453d7762d5b94669e6ec36fb8b6175ff9419fcc61228dffc6a2")
    assert (await log.verify()).intact
    written = lines_of(tmp_path / "net" / "audit.jsonl")
    assert written[:2] == [line_of(DOTNET_ONE), line_of(DOTNET_TWO)]  # what was there is untouched
    text = PROTECTOR.unprotect(base64.b64decode(written[2])).decode("ascii")
    assert text == (
        f'{{"seq":3,"time":"2026-11-16T09:30:07.000Z","kind":"tool","app":"Word","agent":"writer","chat":"chat-1","turn":"turn-1",'
        f'"tool":"edit_page","class":"read","source":"host","server":"files","decision":"saved_approval","scope":"always",'
        '"outcome":"ran","arguments_sha256":"70fb0185588d2e765454a7927f2792ae2b6faa2516781deb69864246e0803d05",'
        f'"prev":"{entry.prev}","hash":"{entry.hash}","seal":"{dotnet_text(entry.seal)}"}}'
    )
    head = (tmp_path / "net" / "audit-head.json").read_text("ascii")
    seal = hmac_base64("fadenstack.audit.head.v1\n3\n" + entry.hash)
    assert head == f'{{"seq":3,"hash":"{entry.hash}","seal":"{dotnet_text(seal)}"}}'
    assert (tmp_path / "net" / "audit.lock").exists()


async def test_the_first_entry_of_a_fresh_folder_makes_the_key_the_log_and_the_head(tmp_path: Path, clock: Clock) -> None:
    log = FileAuditLog(tmp_path / "fresh", PROTECTOR, clock)

    entry = await log.append(record())

    names = sorted(p.name for p in (tmp_path / "fresh").iterdir())
    assert names == ["audit-head.json", "audit-seal.key", "audit.jsonl", "audit.lock"]
    key = PROTECTOR.unprotect((tmp_path / "fresh" / "audit-seal.key").read_bytes())
    assert len(key) == 32
    assert entry.seal == base64.b64encode(hmac.new(key, entry.hash.encode("ascii"), hashlib.sha256).digest()).decode("ascii")
    raw = (tmp_path / "fresh" / "audit.jsonl").read_bytes()
    assert raw.endswith(b"\n")
    assert raw.isascii()
    assert (json.loads(PROTECTOR.unprotect(base64.b64decode(raw.strip())))["source"]) == "host"


async def test_a_prune_writes_the_anchor_the_dotnet_sdk_reads(tmp_path: Path, clock: Clock) -> None:
    log = FileAuditLog(tmp_path / "pruned", PROTECTOR, clock)
    first = await log.append(record())
    clock.advance(days=200)
    await log.append(record())

    assert await log.prune(180) == 1

    key = PROTECTOR.unprotect((tmp_path / "pruned" / "audit-seal.key").read_bytes())
    seal = base64.b64encode(
        hmac.new(key, f"fadenstack.audit.anchor.v1\n1\n{first.hash}".encode(), hashlib.sha256).digest()
    ).decode("ascii")
    assert (tmp_path / "pruned" / "audit-anchor.json").read_text("ascii") == (
        f'{{"seq":1,"hash":"{first.hash}","pruned_at":"2027-06-04T09:30:00.000Z","seal":"{dotnet_text(seal)}"}}'
    )
    assert len(lines_of(tmp_path / "pruned" / "audit.jsonl")) == 1


async def test_an_anchor_the_dotnet_sdk_wrote_with_seven_digit_times_reads(tmp_path: Path, clock: Clock) -> None:
    # .NET writes `pruned_at` through `AuditChain.Iso` (milliseconds); a hand-edited one with more digits still reads.
    log = FileAuditLog(tmp_path / "net", PROTECTOR, clock)
    first = await log.append(record())
    clock.advance(days=200)
    await log.append(record())
    await log.prune(180)
    anchor = tmp_path / "net" / "audit-anchor.json"
    anchor.write_text(anchor.read_text("ascii").replace("09:30:00.000Z", "09:30:00.0000000Z"), "ascii")

    assert (await log.verify()).intact
    assert first.seq == 1


async def test_a_seal_key_that_is_not_32_bytes_or_gone_makes_every_seal_unprovable(tmp_path: Path, clock: Clock) -> None:
    log = FileAuditLog(tmp_path / "k", PROTECTOR, clock)
    await log.append(record())
    key_file = tmp_path / "k" / "audit-seal.key"

    key_file.write_bytes(PROTECTOR.protect(b"short"))
    assert (await log.verify()).problem == AuditProblems.KEY_MISSING

    key_file.unlink()
    result = await log.verify()
    assert (result.broken_at_seq, result.problem) == (1, AuditProblems.KEY_MISSING)

    key_file.write_bytes(PROTECTOR.protect(b"short"))
    with pytest.raises(OSError, match="seal key"):
        await log.append(record())  # a key that cannot be read is not replaced: the chain is not started over

    key_file.unlink()
    await log.append(record())  # a key made again vouches for nothing before it
    assert (await log.verify()).problem == AuditProblems.SEAL_MISMATCH


async def test_prune_does_nothing_without_a_file_or_a_key(tmp_path: Path, clock: Clock) -> None:
    assert await FileAuditLog(tmp_path / "none", PROTECTOR, clock).prune(180) == 0
    log = FileAuditLog(tmp_path / "nokey", PROTECTOR, clock)
    await log.append(record())
    clock.advance(days=400)
    (tmp_path / "nokey" / "audit-seal.key").unlink()

    assert await log.prune(180) == 0


async def test_prune_keeps_a_damaged_line_and_everything_after_it(tmp_path: Path, clock: Clock) -> None:
    log = FileAuditLog(tmp_path / "d", PROTECTOR, clock)
    await append_many(log, 3)
    lines = lines_of(tmp_path / "d" / "audit.jsonl")
    lines[1] = "junk"
    put_lines(tmp_path / "d" / "audit.jsonl", lines)
    clock.advance(days=400)

    assert await log.prune(180) == 1
    assert lines_of(tmp_path / "d" / "audit.jsonl")[0] == "junk"


async def test_a_default_log_is_in_the_data_roots_audit_folder(tmp_path: Path) -> None:
    with paths.use_root_for_tests(tmp_path):
        log = FileAuditLog(protector=PROTECTOR)
        entry = await log.append(record())

        assert (Path(paths.data_root()) / "audit" / "audit.jsonl").exists()
        assert (await FileAuditLog(protector=PROTECTOR).verify()).intact
        assert entry.time <= datetime.now(UTC)


def test_the_default_protector_is_the_secret_protectors(tmp_path: Path) -> None:
    from fadenstack.secrets import default_protector  # noqa: PLC0415
    from fadenstack.secrets.secret_protection import reset_for_tests  # noqa: PLC0415

    reset_for_tests()
    try:
        log = FileAuditLog(tmp_path / "d")

        assert log._protector is default_protector()
    finally:
        reset_for_tests()


async def test_the_log_files_have_the_names_the_dotnet_sdk_gives_them() -> None:
    assert (FileAuditLog.FILE_NAME, FileAuditLog.SEAL_KEY_NAME, FileAuditLog.ANCHOR_NAME, FileAuditLog.HEAD_NAME) == (
        "audit.jsonl",
        "audit-seal.key",
        "audit-anchor.json",
        "audit-head.json",
    )
    assert FileAuditLog.LOCK_NAME == "audit.lock"


# ---- added for the port: the pure functions ----


def test_audit_iso_writes_utc_to_the_millisecond_from_a_datetime_a_number_or_a_text() -> None:
    plus_two = datetime(2026, 11, 16, 11, 30, 0, 123999, tzinfo=timezone(timedelta(hours=2)))
    assert audit_iso(plus_two) == "2026-11-16T09:30:00.123Z"
    assert audit_iso(datetime(2026, 11, 16, 9, 30, 0, 5000)) == "2026-11-16T09:30:00.005Z"  # naive: taken as UTC
    assert audit_iso(1_794_821_400_123) == "2026-11-16T09:30:00.123Z"
    assert audit_iso("2026-11-16T09:30:00.123456Z") == "2026-11-16T09:30:00.123Z"
    assert audit_iso("2026-11-16T09:30:00+02:00") == "2026-11-16T07:30:00.000Z"
    assert audit_iso(datetime(1, 1, 1, tzinfo=UTC)) == "0001-01-01T00:00:00.000Z"


def test_next_audit_entry_takes_the_defaults_and_drops_empty_optionals() -> None:
    entry = next_audit_entry(record(source="", scope="", arguments_sha256=""), None, VECTOR_KEY, START)

    assert (entry.seq, entry.prev, entry.kind, entry.time) == (1, AUDIT_ZEROS, AuditKinds.TOOL, START)
    assert (entry.source, entry.server, entry.scope, entry.arguments_sha256) == (None, None, None, None)
    assert entry.hash == audit_hash(entry)
    assert entry.seal == audit_seal(VECTOR_KEY, entry.hash)


def test_next_audit_entry_links_to_what_it_is_given_and_keeps_a_time_and_kind_of_the_record() -> None:
    one = vector_one()
    when = datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)

    entry = next_audit_entry(record(time=when, kind="other"), AuditHead(41, "h" * 64, "s"), VECTOR_KEY, START)

    assert (entry.seq, entry.prev, entry.kind) == (42, "h" * 64, "other")
    assert entry.time == when.replace(microsecond=678000)
    assert next_audit_entry(record(), one, VECTOR_KEY, START).seq == 2


def test_the_wire_form_has_the_dotnet_names_in_order_and_keeps_nulls() -> None:
    wire = audit_to_wire(replace(vector_one(), hash="h", seal="s"))

    assert list(wire) == [
        "seq", "time", "kind", "app", "agent", "chat", "turn", "tool", "class", "source", "server", "decision", "scope",
        "outcome", "arguments_sha256", "prev", "hash", "seal",
    ]  # fmt: skip
    assert (wire["server"], wire["scope"], wire["class"], wire["time"]) == (None, None, "read", "2026-11-16T09:30:00.123Z")


def test_a_wire_entry_reads_back_and_a_bad_one_reads_as_nothing() -> None:
    entry = replace(vector_two(), hash="h", seal="s")
    assert audit_from_wire(audit_to_wire(entry)) == entry
    assert audit_from_wire(json.loads(DOTNET_ONE)) == replace(
        vector_one(), hash=audit_hash(vector_one()), seal=audit_seal(VECTOR_KEY, audit_hash(vector_one()))
    )

    good = audit_to_wire(entry)
    assert audit_from_wire(None) is None
    assert audit_from_wire([]) is None
    assert audit_from_wire("text") is None
    for name in ("time", "kind", "app", "agent", "chat", "turn", "tool", "class", "decision", "outcome", "prev", "hash", "seal"):
        assert audit_from_wire({k: v for k, v in good.items() if k != name}) is None, name
        assert audit_from_wire({**good, name: 5}) is None, name
    for name in ("source", "server", "scope", "arguments_sha256"):
        assert audit_from_wire({**good, name: 5}) is None, name
        assert audit_from_wire({k: v for k, v in good.items() if k != name}) is not None, name
    assert audit_from_wire({**good, "seq": 0}) is None
    assert audit_from_wire({**good, "seq": "2"}) is None
    assert audit_from_wire({**good, "seq": True}) is None
    assert audit_from_wire({**good, "seq": 2.5}) is None
    assert audit_from_wire({**good, "seq": 2.0}) is not None
    for bad_time in (
        "2026-11-16T09:30:00Z",
        "2026-11-16 09:30:00.000Z",
        "2026-11-16T09:30:00.000+00:00",
        "2026-13-16T09:30:00.000Z",
    ):
        assert audit_from_wire({**good, "time": bad_time}) is None, bad_time


def test_an_empty_optional_field_reads_as_absent() -> None:
    wire = {**audit_to_wire(vector_two()), "source": "", "scope": None}

    entry = audit_from_wire(wire)

    assert entry is not None
    assert (entry.source, entry.scope, entry.server) == (None, None, "files")


def make_chain(count: int, key: bytes = VECTOR_KEY) -> list[AuditEntry]:
    chain: list[AuditEntry] = []
    for _ in range(count):
        chain.append(next_audit_entry(record(), chain[-1] if chain else None, key, START))
    return chain


def head_of(entry: AuditEntry, key: bytes = VECTOR_KEY) -> AuditHead:
    return AuditHead(entry.seq, entry.hash, audit_head_seal(key, entry.seq, entry.hash))


def test_verify_audit_chain_accepts_a_chain_and_names_where_it_breaks() -> None:
    chain = make_chain(3)

    assert verify_audit_chain(chain, VECTOR_KEY, None, head_of(chain[-1])) == AuditVerification(
        intact=True, entries=3, first_seq=1, first_time=START, last_time=START
    )
    assert verify_audit_chain([], VECTOR_KEY, None) == AuditVerification(intact=True, entries=0)
    no_key = verify_audit_chain(chain, None, None, head_of(chain[-1]))
    assert (no_key.problem, no_key.broken_at_seq, no_key.entries) == (AuditProblems.KEY_MISSING, 1, 0)
    unreadable = verify_audit_chain([chain[0], None, chain[2]], VECTOR_KEY, None, head_of(chain[-1]))
    assert (unreadable.problem, unreadable.broken_at_seq, unreadable.entries, unreadable.first_seq) == (
        AuditProblems.UNREADABLE,
        2,
        1,
        1,
    )
    forged_head = AuditHead(3, chain[-1].hash, "x")
    assert verify_audit_chain(chain, VECTOR_KEY, None, forged_head).problem == AuditProblems.HEAD_MISMATCH
    assert verify_audit_chain(chain, None, None, head_of(chain[-1])).problem == AuditProblems.KEY_MISSING
    ahead = verify_audit_chain(chain[:2], VECTOR_KEY, None, head_of(chain[2]))
    assert (ahead.problem, ahead.broken_at_seq) == (AuditProblems.HEAD_MISMATCH, 3)


def test_verify_audit_chain_checks_the_anchor_and_that_it_names_the_first_entry() -> None:
    chain = make_chain(3)
    anchor = AuditAnchor(1, chain[0].hash, START, audit_anchor_seal(VECTOR_KEY, 1, chain[0].hash))
    head = head_of(chain[-1])

    assert verify_audit_chain(chain[1:], VECTOR_KEY, anchor, head).intact
    assert verify_audit_chain(chain, VECTOR_KEY, anchor, head).intact  # a prune that did not finish still verifies
    wrong = AuditAnchor(1, "b" * 64, START, audit_anchor_seal(VECTOR_KEY, 1, "b" * 64))
    assert verify_audit_chain(chain, VECTOR_KEY, wrong, head).problem == AuditProblems.ANCHOR_MISMATCH
    assert verify_audit_chain(chain[1:], VECTOR_KEY, replace(anchor, seal="x"), head).problem == AuditProblems.ANCHOR_MISMATCH
    assert verify_audit_chain(chain[1:], None, anchor, head).problem == AuditProblems.ANCHOR_MISMATCH
    assert verify_audit_chain(chain[1:], VECTOR_KEY, None, head).problem == AuditProblems.ANCHOR_MISSING
    only = verify_audit_chain([], VECTOR_KEY, anchor, AuditHead(1, chain[0].hash, audit_head_seal(VECTOR_KEY, 1, chain[0].hash)))
    assert only.intact


def test_a_log_with_only_a_head_and_no_entries_is_a_cut_tail() -> None:
    chain = make_chain(1)

    result = verify_audit_chain([], VECTOR_KEY, None, head_of(chain[0]))

    assert (result.problem, result.broken_at_seq) == (AuditProblems.HEAD_MISMATCH, 1)


def test_the_export_text_of_a_verification_and_entries_without_a_log() -> None:
    entries = [replace(vector_one(), hash="h", seal="s")]
    bad = AuditVerification(intact=False, entries=0, broken_at_seq=3, problem="seq_gap")

    csv = audit_export_text(AuditExportFormat.CSV, bad, entries).split("\r\n")
    assert csv[1] == "verification,false,0,,,,3,seq_gap"
    assert csv[2] == ""
    assert csv[-1] == ""
    html = audit_export_text(AuditExportFormat.HTML, bad, entries)
    assert '<span class="bad">Damaged</span>: 0 entries. Problem: seq_gap at entry 3.</p>' in html
    assert html.endswith("</html>\n")
    assert html.count('<td class="hash">') == 4  # prev, hash, seal, and arguments_sha256
    good = AuditVerification(intact=True, entries=1, first_seq=1, first_time=START, last_time=START)
    assert "Intact</span>: 1 entries, from 2026-11-16T09:30:00.000Z to 2026-11-16T09:30:00.000Z.</p>" in audit_export_text(
        AuditExportFormat.HTML, good, entries
    )


def test_the_html_escapes_the_five_characters() -> None:
    entries = [replace(vector_one(), tool='<a href="x">\'&', hash="h", seal="s")]

    html = audit_export_text(AuditExportFormat.HTML, AuditVerification(intact=True, entries=1), entries)

    assert "&lt;a href=&quot;x&quot;&gt;&#39;&amp;" in html


def test_the_audit_retention_limits() -> None:
    assert (AuditRetention.DEFAULT_DAYS, AuditRetention.MIN_DAYS, AuditRetention.MAX_DAYS) == (180, 30, 3650)
    assert [AuditRetention.is_valid(d) for d in (29, 30, 180, 3650, 3651)] == [False, True, True, True, False]
    assert not AuditRetention.is_valid(True)
    assert not AuditRetention.is_valid(90.5)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]


def test_the_constants_are_the_wire_values() -> None:
    assert AUDIT_VERSION == "fadenstack.audit.v1"
    assert ARGUMENTS_SHA256_FEATURE == "client_events.arguments_sha256"
    assert AUDIT_ZEROS == "0" * 64
    assert AuditKinds.TOOL == "tool"
    assert [
        AuditDecisions.ASKED_APPROVED,
        AuditDecisions.ASKED_DENIED,
        AuditDecisions.ASKED_TIMEOUT,
        AuditDecisions.SAVED_APPROVAL,
        AuditDecisions.MODE,
        AuditDecisions.RULE_ALLOWED,
        AuditDecisions.RULE_DENIED,
        AuditDecisions.SERVER_GRANT,
        AuditDecisions.FLOOR,
        AuditDecisions.HIDDEN,
        AuditDecisions.NONE,
    ] == [
        "asked_approved", "asked_denied", "asked_timeout", "saved_approval", "mode", "rule_allowed", "rule_denied",
        "server_grant",
        "floor", "hidden", "none",
    ]  # fmt: skip
    assert [AuditOutcomes.RAN, AuditOutcomes.FAILED, AuditOutcomes.REFUSED, AuditOutcomes.CANCELLED, AuditOutcomes.NOT_RUN] == [
        "ran", "failed", "refused", "cancelled", "not_run",
    ]  # fmt: skip
    assert [AuditScopes.ONCE, AuditScopes.CHAT, AuditScopes.ALWAYS, AuditScopes.TIME] == ["once", "chat", "always", "time"]
    assert [
        AuditProblems.UNREADABLE,
        AuditProblems.SEQ_GAP,
        AuditProblems.PREV_MISMATCH,
        AuditProblems.HASH_MISMATCH,
        AuditProblems.SEAL_MISMATCH,
        AuditProblems.ANCHOR_MISMATCH,
        AuditProblems.ANCHOR_MISSING,
        AuditProblems.KEY_MISSING,
        AuditProblems.HEAD_MISMATCH,
        AuditProblems.HEAD_MISSING,
    ] == [
        "unreadable_line", "seq_gap", "prev_mismatch", "hash_mismatch", "seal_mismatch", "anchor_mismatch", "anchor_missing",
        "key_missing", "head_mismatch", "head_missing",
    ]  # fmt: skip
    assert [AuditExportFormat.CSV, AuditExportFormat.HTML] == ["csv", "html"]


async def test_the_memory_log_hands_out_copies_of_its_entries_and_uses_the_real_clock_by_default() -> None:
    log = MemoryAuditLog()
    entry = await log.append(record())

    assert log.entries == [entry]
    log.entries.clear()
    assert len(log.entries) == 1
    assert abs(entry.time - datetime.now(UTC)) < timedelta(seconds=30)
    exported = await log.export(AuditExportFormat.CSV)
    assert exported.split("\r\n")[1].startswith("verification,true,1,1,")
