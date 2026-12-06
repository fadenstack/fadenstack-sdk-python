"""The package's own zip reader and writer: stored and deflated entries, and what it refuses before a byte is expanded.

TypeScript: `packages/skills/test/skillZip.test.ts`.
"""

from __future__ import annotations

from collections.abc import Sequence

from fadenstack.agents.skill_authoring import SkillFile
from fadenstack.skills import (
    InflateFailed,
    InflateOk,
    ZipEntry,
    ZipProblem,
    ZipReadFailed,
    crc32,
    inflate_entry,
    read_zip,
    write_zip,
)
from fadenstack.skills.zip import ZipBudget

from .zip_rig import SYMLINK_ATTRIBUTES, UNIX_HOST, RawEntry, raw_zip, text, utf8


def budget() -> ZipBudget:
    return ZipBudget(0, 5 * 1024 * 1024)


def decode(content: bytes) -> str:
    return content.decode("utf-8")


def entries_of(zip: bytes) -> Sequence[ZipEntry]:
    read = read_zip(zip, 200)
    if isinstance(read, ZipReadFailed):
        raise AssertionError(f"not read: {read.problem}")
    return read.entries


def inflated_text(result: object) -> str:
    assert isinstance(result, InflateOk)
    return decode(result.bytes)


def test_crc32_is_the_standard_crc_32() -> None:
    assert crc32(utf8("123456789")) == 0xCBF43926
    assert crc32(b"") == 0


async def test_round_trips_a_deflated_entry() -> None:
    content = utf8("Review each clause. " * 500)

    zip = await write_zip([SkillFile("a/SKILL.md", content)])
    entry = entries_of(zip)[0]

    assert entry.name == "a/SKILL.md"
    assert entry.method == 8
    assert entry.compressed_size < entry.size
    assert entry.size == len(content)
    assert entry.is_link is False
    assert entry.is_directory is False
    read = await inflate_entry(zip, entry, 1 << 20, budget())
    assert inflated_text(read) == decode(content)


async def test_stores_an_entry_that_does_not_get_smaller_and_an_empty_one() -> None:
    zip = await write_zip([SkillFile("tiny.md", utf8("x")), SkillFile("empty.md", b"")])

    tiny, empty = entries_of(zip)

    assert tiny.method == 0
    assert empty.method == 0
    read = await inflate_entry(zip, tiny, 10, budget())
    assert inflated_text(read) == "x"
    none = await inflate_entry(zip, empty, 10, budget())
    assert isinstance(none, InflateOk)
    assert len(none.bytes) == 0


async def test_gives_the_same_bytes_for_the_same_files() -> None:
    files = [SkillFile("a.md", utf8("same " * 100))]

    assert await write_zip(files) == await write_zip(files)


async def test_keeps_the_names_of_the_files_in_order_and_utf8_names() -> None:
    zip = await write_zip([SkillFile("b.md", utf8("1")), SkillFile("a/00fc.md", utf8("2"))])

    assert [e.name for e in entries_of(zip)] == ["b.md", "a/00fc.md"]


async def test_reads_a_stored_entry_written_by_another_tool() -> None:
    zip = raw_zip([text("SKILL.md", "stored text", method=0)])

    entry = entries_of(zip)[0]
    read = await inflate_entry(zip, entry, 100, budget())

    assert entry.method == 0
    assert inflated_text(read) == "stored text"


def test_reads_the_end_record_before_a_comment() -> None:
    zip = raw_zip([text("a.md", "x", method=0)], comment=utf8("made by a tool"))

    assert [e.name for e in entries_of(zip)] == ["a.md"]


def test_says_an_entry_is_a_directory_when_its_name_ends_with_a_slash() -> None:
    zip = raw_zip([RawEntry(name="refs/", method=0), text("refs/a.md", "x")])

    assert [e.is_directory for e in entries_of(zip)] == [True, False]


def test_says_an_entry_is_a_link_a_unix_symbolic_link_and_not_a_windows_hosts_attribute_bits() -> None:
    zip = raw_zip(
        [
            text("link.md", "/etc/passwd", made_by=UNIX_HOST, attributes=SYMLINK_ATTRIBUTES),
            text("file.md", "x", made_by=UNIX_HOST, attributes=(0o100644 << 16) & 0xFFFFFFFF),
            text("dos.md", "x", made_by=20, attributes=SYMLINK_ATTRIBUTES),
            text("reparse.md", "x", made_by=20, attributes=0x400),
        ]
    )

    assert [e.is_link for e in entries_of(zip)] == [True, False, False, True]


# readZip refuses what a skill's zip never is.
def not_a_zip(zip: bytes) -> str:
    read = read_zip(zip, 200)
    return str(read.problem) if isinstance(read, ZipReadFailed) else "ok"


async def test_refuses_bytes_that_are_not_a_zip_an_empty_input_and_a_truncated_zip() -> None:
    good = await write_zip([SkillFile("a.md", utf8("x" * 200))])

    assert not_a_zip(utf8("this is not a zip, and long enough to hold an end record")) == "notAZip"
    assert not_a_zip(b"") == "notAZip"
    assert not_a_zip(good[: len(good) - 10]) == "notAZip"
    assert not_a_zip(good[:40]) == "notAZip"


def test_refuses_an_encrypted_entry_the_flag_and_the_strong_encryption_flag() -> None:
    assert not_a_zip(raw_zip([text("a.md", "x", flags=0x0801)])) == "notAZip"
    assert not_a_zip(raw_zip([text("a.md", "x", flags=0x0840)])) == "notAZip"


def test_refuses_a_method_that_is_neither_stored_nor_deflated() -> None:
    assert not_a_zip(raw_zip([text("a.md", "x", method=12, data=utf8("x"))])) == "notAZip"


def test_refuses_entry_data_that_lies_over_another_entrys() -> None:
    zip = raw_zip([text("a.md", "first entry, long enough", method=0), text("b.md", "second", method=0, local_offset=0)])

    assert not_a_zip(zip) == "notAZip"


def test_refuses_entry_data_that_lies_outside_the_file() -> None:
    assert not_a_zip(raw_zip([text("a.md", "x", method=0, compressed_size=5000)])) == "notAZip"
    assert not_a_zip(raw_zip([text("a.md", "x", method=0, local_offset=4000)])) == "notAZip"


def test_refuses_zip64_markers() -> None:
    assert not_a_zip(raw_zip([text("a.md", "x", method=0, size=0xFFFFFFFF)])) == "notAZip"
    assert not_a_zip(raw_zip([text("a.md", "x", method=0)], count=0xFFFF)) == "notAZip"


def test_refuses_an_end_record_that_counts_other_entries_than_the_directory_holds() -> None:
    assert not_a_zip(raw_zip([text("a.md", "x", method=0)], count=3)) == "notAZip"


def test_refuses_more_entries_than_the_caller_allows() -> None:
    zip = raw_zip([text(f"f{i}.md", "x", method=0) for i in range(12)])

    assert read_zip(zip, 11) == ZipReadFailed(ZipProblem.TOO_MANY_ENTRIES)
    assert not isinstance(read_zip(zip, 12), ZipReadFailed)


def test_a_name_that_is_not_utf8_reads_as_no_name() -> None:
    zip = raw_zip([RawEntry(name="x", name_bytes=bytes([0x61, 0xFF, 0xFE]), bytes=utf8("x"), method=0)])

    assert entries_of(zip)[0].name is None


async def test_stops_a_deflated_entry_that_passes_the_limit_whatever_the_zip_says_its_size_is() -> None:
    zeros = bytes(600 * 1024)
    zip = raw_zip([RawEntry(name="z.md", bytes=zeros, size=100)])  # the header lies about the size
    entry = entries_of(zip)[0]

    read = await inflate_entry(zip, entry, entry.size, budget())

    assert entry.size == 100
    assert read == InflateFailed("tooLarge")


async def test_stops_at_the_total_budget_over_all_entries() -> None:
    zip = raw_zip([RawEntry(name="z.md", bytes=bytes(100 * 1024))])
    entry = entries_of(zip)[0]

    read = await inflate_entry(zip, entry, 1 << 20, ZipBudget(0, 1000))

    assert read == InflateFailed("tooLarge")


async def test_counts_what_it_expands_against_the_budget() -> None:
    zip = await write_zip([SkillFile("a.md", utf8("hello world"))])
    entry = entries_of(zip)[0]
    counter = budget()

    await inflate_entry(zip, entry, 100, counter)
    await inflate_entry(zip, entry, 100, counter)

    assert counter.used == 22


async def test_refuses_a_stored_entry_over_the_limit() -> None:
    zip = raw_zip([text("a.md", "0123456789", method=0)])
    entry = entries_of(zip)[0]

    assert await inflate_entry(zip, entry, 5, budget()) == InflateFailed("tooLarge")


async def test_refuses_a_wrong_crc_a_size_that_is_not_the_declared_one_and_data_that_does_not_inflate() -> None:
    wrong_crc = raw_zip([text("a.md", "some text", crc=12345)])
    wrong_size = raw_zip([text("a.md", "some text", size=3)])
    garbage = raw_zip([text("a.md", "some text", data=bytes([0xFF] * 5), compressed_size=5)])
    stored_mismatch = raw_zip([text("a.md", "some text", method=0, size=3)])

    for zip in (wrong_crc, wrong_size, garbage, stored_mismatch):
        entry = entries_of(zip)[0]

        assert await inflate_entry(zip, entry, 1 << 20, budget()) == InflateFailed("corrupt")
