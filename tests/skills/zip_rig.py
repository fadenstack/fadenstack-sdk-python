"""A tiny zip builder for the tests: the package's own `write_zip` only writes honest zips, and the hostile ones (a link, a lying
header, a wrong CRC, an encrypted flag, entries that share bytes) need every field of the headers in the test's hand.

TypeScript: `packages/skills/test/zipRig.ts`. Python adaptation: the platform's `zlib` does the raw deflate and the CRC, where
TypeScript has `CompressionStream` and a table of its own.
"""

from __future__ import annotations

import struct
import zlib
from collections.abc import Sequence
from dataclasses import dataclass

__all__ = ["SYMLINK_ATTRIBUTES", "UNIX_HOST", "RawEntry", "crc", "deflate_raw", "raw_zip", "text", "utf8"]


@dataclass(slots=True, kw_only=True)
class RawEntry:
    name: str
    """The name as the zip spells it."""
    bytes: bytes | None = None
    """What the entry holds (default: empty)."""
    method: int | None = None
    """0 stored, 8 deflated (default 8)."""
    made_by: int | None = None
    """The "version made by" field (host in the high byte; 3 is Unix)."""
    attributes: int | None = None
    """The external attributes (a Unix mode sits in the high 16 bits)."""
    flags: int | None = None
    crc: int | None = None
    """Overrides of what the headers say (a lying zip)."""
    size: int | None = None
    compressed_size: int | None = None
    data: bytes | None = None
    """The bytes stored as the entry's data, instead of the (compressed) content."""
    name_bytes: bytes | None = None
    """The name as bytes (for a name that is not UTF-8)."""
    local_offset: int | None = None
    """Where the local header is said to be, instead of where it is."""


def utf8(content: str) -> bytes:
    """The text as bytes."""
    return content.encode("utf-8")


def text(
    name: str,
    content: str,
    *,
    method: int | None = None,
    made_by: int | None = None,
    attributes: int | None = None,
    flags: int | None = None,
    crc: int | None = None,
    size: int | None = None,
    compressed_size: int | None = None,
    data: bytes | None = None,
    local_offset: int | None = None,
) -> RawEntry:
    """An entry of text."""
    return RawEntry(
        name=name,
        bytes=utf8(content),
        method=method,
        made_by=made_by,
        attributes=attributes,
        flags=flags,
        crc=crc,
        size=size,
        compressed_size=compressed_size,
        data=data,
        local_offset=local_offset,
    )


def crc(content: bytes) -> int:
    return zlib.crc32(content) & 0xFFFFFFFF


def deflate_raw(content: bytes) -> bytes:
    """Raw deflate, as a zip entry holds it."""
    compressor = zlib.compressobj(6, zlib.DEFLATED, -15)
    return compressor.compress(content) + compressor.flush()


def raw_zip(entries: Sequence[RawEntry], *, comment: bytes = b"", count: int | None = None) -> bytes:
    """A zip with the fields as the entries say them. `comment`: the end record's comment. `count`: what the end record says about
    the number of entries, instead of the truth."""
    parts: list[bytes] = []
    central: list[bytes] = []
    offset = 0
    for entry in entries:
        content = entry.bytes if entry.bytes is not None else b""
        method = entry.method if entry.method is not None else 8
        data = entry.data if entry.data is not None else (deflate_raw(content) if method == 8 else content)
        name = entry.name_bytes if entry.name_bytes is not None else entry.name.encode("utf-8")
        entry_crc = entry.crc if entry.crc is not None else crc(content)
        compressed_size = entry.compressed_size if entry.compressed_size is not None else len(data)
        size = entry.size if entry.size is not None else len(content)
        flags = entry.flags if entry.flags is not None else 0x0800
        local = struct.pack(
            "<IHHHHHIIIHH", 0x04034B50, 20, flags, method, 0, 0x0021, entry_crc, compressed_size, size, len(name), 0
        )
        local += name
        header = struct.pack(
            "<IHHHHHHIIIHHHHHII",
            0x02014B50,
            entry.made_by if entry.made_by is not None else 20,
            20,
            flags,
            method,
            0,
            0x0021,
            entry_crc,
            compressed_size,
            size,
            len(name),
            0,
            0,
            0,
            0,
            (entry.attributes or 0) & 0xFFFFFFFF,
            entry.local_offset if entry.local_offset is not None else offset,
        )
        header += name
        parts.extend([local, data])
        central.append(header)
        offset += len(local) + len(data)
    end_count = count if count is not None else len(entries)
    end = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, end_count, end_count, sum(len(c) for c in central), offset, len(comment))
    return b"".join([*parts, *central, end, comment])


SYMLINK_ATTRIBUTES = (0o120777 << 16) & 0xFFFFFFFF
"""The Unix mode of a symbolic link, in the high 16 bits of the external attributes."""
UNIX_HOST = (3 << 8) | 20
"""The "made by" field of a Unix host."""
