"""A minimal, strict zip reader and writer: stored and deflate entries only, no ZIP64, no encryption, one disk. TypeScript:
`@fadenstack/skills` `zip.ts`. .NET: the guards are those of `Fadenstack.Skills/SkillImport.cs`.

The platform does the deflate (`zlib`, raw deflate), so there is no dependency. A zip that comes in is untrusted: this file reads
the central directory and nothing else about an entry before the caller has looked at its name, its flags and its sizes;
`inflate_entry` reads through a counter that stops at the limit whatever the zip claims.

Python adaptations: a result with `ok` is a frozen dataclass per member (`ZipReadOk`, `ZipReadFailed`, `InflateOk`,
`InflateFailed`), the budget is a `ZipBudget`, and the problems are the strings TypeScript has (`notAZip`, `tooManyEntries`,
`tooLarge`, `corrupt`). The bytes `write_zip` gives for one skill differ from TypeScript's where the deflate of the platform
differs (the zip is the same zip, read the same).
"""

from __future__ import annotations

import struct
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Literal

from fadenstack.agents.skill_authoring import SkillFile

__all__ = [
    "InflateFailed",
    "InflateOk",
    "InflateResult",
    "ZipBudget",
    "ZipEntry",
    "ZipProblem",
    "ZipRead",
    "ZipReadFailed",
    "ZipReadOk",
    "crc32",
    "inflate_entry",
    "read_zip",
    "write_zip",
]

_EOCD: Final = 0x06054B50
_CENTRAL: Final = 0x02014B50
_LOCAL: Final = 0x04034B50
_EOCD_LENGTH: Final = 22
_CENTRAL_LENGTH: Final = 46
_LOCAL_LENGTH: Final = 30
_CHUNK: Final = 64 * 1024


class ZipProblem(StrEnum):
    """Why a zip is not read. TypeScript: `ZipProblem`."""

    NOT_A_ZIP = "notAZip"
    TOO_MANY_ENTRIES = "tooManyEntries"


@dataclass(frozen=True, slots=True, kw_only=True)
class ZipEntry:
    """One entry as the central directory states it. Nothing here has been expanded."""

    name: str | None
    """The name as the zip spells it (UTF-8); None when the bytes are not valid UTF-8."""
    method: int
    flags: int
    crc: int
    compressed_size: int
    """TypeScript: `compressedSize`."""
    size: int
    is_link: bool
    """The entry says it is a link: a Unix symbolic link, or a Windows reparse point. TypeScript: `isLink`."""
    is_directory: bool
    """TypeScript: `isDirectory`."""
    data_start: int
    """Where the entry's data starts in the file. TypeScript: `dataStart`."""
    data_end: int
    """Where the entry's data ends in the file. TypeScript: `dataEnd`."""


@dataclass(frozen=True, slots=True)
class ZipReadOk:
    """A zip that was read: its entries. TypeScript: `{ ok: true; entries }`."""

    entries: tuple[ZipEntry, ...]
    ok: Literal[True] = True


@dataclass(frozen=True, slots=True)
class ZipReadFailed:
    """A zip that was not read, and why. TypeScript: `{ ok: false; problem }`."""

    problem: ZipProblem
    ok: Literal[False] = False


ZipRead = ZipReadOk | ZipReadFailed
"""The result of `read_zip`. TypeScript: `ZipRead`."""


def _fail(problem: ZipProblem) -> ZipReadFailed:
    return ZipReadFailed(problem)


def read_zip(zip: bytes, max_entries: int) -> ZipRead:
    """Reads the central directory of `zip`. Refuses what a skill's zip never is: several disks, ZIP64, encryption, a method
    other than stored and deflate, an entry whose data lies outside the file or over another entry's, and a count above
    `max_entries`. TypeScript: `readZip`."""
    if len(zip) < _EOCD_LENGTH:
        return _fail(ZipProblem.NOT_A_ZIP)
    eocd = -1
    at = len(zip) - _EOCD_LENGTH
    while at >= max(0, len(zip) - _EOCD_LENGTH - 0xFFFF):
        (signature,) = struct.unpack_from("<I", zip, at)
        (comment_length,) = struct.unpack_from("<H", zip, at + 20)
        if signature == _EOCD and at + _EOCD_LENGTH + comment_length == len(zip):
            eocd = at
            break
        at -= 1
    if eocd < 0:
        return _fail(ZipProblem.NOT_A_ZIP)
    disk, directory_disk, on_disk, count = struct.unpack_from("<HHHH", zip, eocd + 4)
    directory_size, directory_start = struct.unpack_from("<II", zip, eocd + 12)
    if disk != 0 or directory_disk != 0 or on_disk != count:
        return _fail(ZipProblem.NOT_A_ZIP)
    if count == 0xFFFF or directory_size == 0xFFFFFFFF or directory_start == 0xFFFFFFFF:
        return _fail(ZipProblem.NOT_A_ZIP)  # ZIP64
    if count > max_entries:
        return _fail(ZipProblem.TOO_MANY_ENTRIES)
    if directory_start + directory_size > eocd:
        return _fail(ZipProblem.NOT_A_ZIP)

    entries: list[ZipEntry] = []
    at = directory_start
    for _ in range(count):
        if at + _CENTRAL_LENGTH > directory_start + directory_size or struct.unpack_from("<I", zip, at)[0] != _CENTRAL:
            return _fail(ZipProblem.NOT_A_ZIP)
        made_by, _needed, flags, method = struct.unpack_from("<HHHH", zip, at + 4)
        crc, compressed_size, size = struct.unpack_from("<III", zip, at + 16)
        name_length, extra_length, comment_length, entry_disk = struct.unpack_from("<HHHH", zip, at + 28)
        (attributes,) = struct.unpack_from("<I", zip, at + 38)
        (local_offset,) = struct.unpack_from("<I", zip, at + 42)
        following = at + _CENTRAL_LENGTH + name_length + extra_length + comment_length
        if following > directory_start + directory_size or entry_disk != 0:
            return _fail(ZipProblem.NOT_A_ZIP)
        if compressed_size == 0xFFFFFFFF or size == 0xFFFFFFFF or local_offset == 0xFFFFFFFF:
            return _fail(ZipProblem.NOT_A_ZIP)  # ZIP64
        if (flags & 0x0001) != 0 or (flags & 0x0040) != 0:
            return _fail(ZipProblem.NOT_A_ZIP)  # encrypted
        if method not in (0, 8):
            return _fail(ZipProblem.NOT_A_ZIP)
        name: str | None
        try:
            name = bytes(zip[at + _CENTRAL_LENGTH : at + _CENTRAL_LENGTH + name_length]).decode("utf-8")
        except UnicodeDecodeError:
            name = None
        # The local header says where the data starts (its name and extra field may differ in length from the central one).
        if local_offset + _LOCAL_LENGTH > directory_start or struct.unpack_from("<I", zip, local_offset)[0] != _LOCAL:
            return _fail(ZipProblem.NOT_A_ZIP)
        local_name, local_extra = struct.unpack_from("<HH", zip, local_offset + 26)
        data_start = local_offset + _LOCAL_LENGTH + local_name + local_extra
        data_end = data_start + compressed_size
        if data_end > directory_start:
            return _fail(ZipProblem.NOT_A_ZIP)
        host_is_unix = (made_by >> 8) == 3
        unix_link = host_is_unix and ((attributes >> 16) & 0xF000) == 0xA000
        entries.append(
            ZipEntry(
                name=name,
                method=method,
                flags=flags,
                crc=crc,
                compressed_size=compressed_size,
                size=size,
                is_link=unix_link or (attributes & 0x400) != 0,
                is_directory=name is not None and name.endswith("/"),
                data_start=data_start,
                data_end=data_end,
            )
        )
        at = following
    # Two entries that share bytes are a zip made to confuse a reader.
    spans = sorted((e.data_start, e.data_end) for e in entries if e.compressed_size > 0)
    for i in range(1, len(spans)):
        if spans[i][0] < spans[i - 1][1]:
            return _fail(ZipProblem.NOT_A_ZIP)
    return ZipReadOk(tuple(entries))


@dataclass(slots=True)
class ZipBudget:
    """What every entry has expanded to so far (`used`), against what all may expand to (`max`)."""

    used: int
    max: int


@dataclass(frozen=True, slots=True)
class InflateOk:
    """An entry that was expanded: its bytes. TypeScript: `{ ok: true; bytes }`."""

    bytes: bytes
    ok: Literal[True] = True


@dataclass(frozen=True, slots=True)
class InflateFailed:
    """An entry that was not expanded: it is too large (`tooLarge`) or its data is not what the zip says (`corrupt`).
    TypeScript: `{ ok: false; problem }`."""

    problem: Literal["tooLarge", "corrupt"]
    ok: Literal[False] = False


InflateResult = InflateOk | InflateFailed
"""The result of `inflate_entry`. TypeScript: `InflateResult`."""


async def inflate_entry(zip: bytes, entry: ZipEntry, limit: int, budget: ZipBudget) -> InflateResult:
    """The entry's bytes: at most `limit` of them, whatever the zip claims (the stream is stopped when it passes the limit), and
    the size and the CRC it declared. `budget.used` counts what every entry has expanded to, against `budget.max`. TypeScript:
    `inflateEntry`."""
    data = zip[entry.data_start : entry.data_end]
    if entry.method == 0:
        if entry.compressed_size != entry.size:
            return InflateFailed("corrupt")
        if len(data) > limit or budget.used + len(data) > budget.max:
            return InflateFailed("tooLarge")
        budget.used += len(data)
        content = bytes(data)
    else:
        decompressor = zlib.decompressobj(-15)
        chunks: list[bytes] = []
        length = 0
        pending = bytes(data)
        try:
            while True:
                chunk = decompressor.decompress(pending, _CHUNK)
                pending = decompressor.unconsumed_tail
                length += len(chunk)
                budget.used += len(chunk)
                if length > limit or budget.used > budget.max:
                    return InflateFailed("tooLarge")
                chunks.append(chunk)
                if len(chunk) < _CHUNK and len(pending) == 0:
                    break
        except zlib.error:
            return InflateFailed("corrupt")
        if not decompressor.eof:
            return InflateFailed("corrupt")  # the stream ended before its end marker
        content = b"".join(chunks)
    if len(content) != entry.size or crc32(content) != entry.crc:
        return InflateFailed("corrupt")
    return InflateOk(content)


def crc32(data: bytes) -> int:
    """The standard CRC-32. TypeScript: `crc32`."""
    return zlib.crc32(data) & 0xFFFFFFFF


def _deflate(data: bytes) -> bytes:
    compressor = zlib.compressobj(6, zlib.DEFLATED, -15)
    return compressor.compress(data) + compressor.flush()


async def write_zip(files: Sequence[SkillFile]) -> bytes:
    """A zip of the files, in order: deflated where that is smaller, else stored; UTF-8 names; a fixed time, so the same skill
    gives the same bytes. TypeScript: `writeZip` (its files are `{ path, bytes }`, as `SkillFile` is)."""
    parts: list[bytes] = []
    central: list[bytes] = []
    offset = 0
    for file in files:
        path, content = file.path, file.bytes
        name = path.encode("utf-8")
        packed = _deflate(content) if len(content) > 0 else content
        deflated = len(content) > 0 and len(packed) < len(content)
        data = packed if deflated else content
        method = 8 if deflated else 0
        crc = crc32(content)
        local = struct.pack("<IHHHHHIIIHH", _LOCAL, 20, 0x0800, method, 0, 0x0021, crc, len(data), len(content), len(name), 0)
        header = struct.pack(
            "<IHHHHHHIIIHHHHHII",
            _CENTRAL,
            (3 << 8) | 20,
            20,
            0x0800,
            method,
            0,
            0x0021,
            crc,
            len(data),
            len(content),
            len(name),
            0,
            0,
            0,
            0,
            (0o100644 << 16) & 0xFFFFFFFF,
            offset,
        )
        local += name
        header += name
        parts.extend([local, data])
        central.append(header)
        offset += len(local) + len(data)
    end = struct.pack("<IHHHHIIH", _EOCD, 0, 0, len(files), len(files), sum(len(c) for c in central), offset, 0)
    return b"".join([*parts, *central, end])
