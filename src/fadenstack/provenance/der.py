"""A small DER writer and reader: what a device-made certificate and an RFC 3161 request and answer need, and nothing more (no
dependency; .NET uses `System.Formats.Asn1` here). The reader takes definite lengths only, which is what DER is and what
time-stamp authorities send; an indefinite length (BER) reads as malformed. TypeScript: `@fadenstack/provenance` `der.ts`.

PARITY: `read_time` follows JavaScript's `Date.UTC` where it is lenient (a day that the month does not have, such as 31 February,
rolls over into the next month; a second of 60 rolls into the next minute; a four-digit year below 100 means 1900 plus it) and
fails as a `DerError` where Python's `datetime` cannot hold the result.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

__all__ = [
    "DerError",
    "DerNode",
    "DerReader",
    "Tag",
    "bit_string",
    "boolean",
    "concat",
    "equal_bytes",
    "explicit0",
    "generalized_time",
    "integer_bytes",
    "integer_number",
    "minimal",
    "name_bytes",
    "nul",
    "object_identifier",
    "octet_string",
    "oid_text",
    "read_time",
    "sequence",
    "set_",
    "small_integer",
    "tlv",
    "unsigned_integer",
    "utc_time",
    "utf8_string",
]


class Tag:
    """The universal tags the writer and the reader know."""

    BOOLEAN: Final = 0x01
    INTEGER: Final = 0x02
    BIT_STRING: Final = 0x03
    OCTET_STRING: Final = 0x04
    NULL: Final = 0x05
    OBJECT_IDENTIFIER: Final = 0x06
    UTF8_STRING: Final = 0x0C
    UTC_TIME: Final = 0x17
    GENERALIZED_TIME: Final = 0x18
    SEQUENCE: Final = 0x30
    SET: Final = 0x31
    CONTEXT0: Final = 0xA0
    """`[0]` constructed: the explicit tag of a SignedData and of an eContent."""
    CONTEXT1: Final = 0xA1
    """[1] constructed: the CRLs of a SignedData, the unsigned attributes of a SignerInfo."""
    CONTEXT3: Final = 0xA3
    """[3] constructed: the extensions of a certificate."""
    CONTEXT0_PRIMITIVE: Final = 0x80
    """[0] primitive: an implicit SubjectKeyIdentifier (a SignerInfo's sid)."""


class DerError(Exception):
    """A DER value that is not well formed (or uses a form this reader does not read)."""

    def __init__(self, message: str = "Not a DER value.") -> None:
        super().__init__(message)


def concat(*parts: bytes) -> bytes:
    return b"".join(parts)


def _length(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    body = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(body)]) + body


def tlv(tag: int, content: bytes) -> bytes:
    """A tag, the content's length and the content."""
    return bytes([tag]) + _length(len(content)) + content


def sequence(*parts: bytes) -> bytes:
    return tlv(Tag.SEQUENCE, concat(*parts))


def set_(*parts: bytes) -> bytes:
    """TypeScript: `set`."""
    return tlv(Tag.SET, concat(*parts))


def explicit0(*parts: bytes) -> bytes:
    return tlv(Tag.CONTEXT0, concat(*parts))


def octet_string(data: bytes) -> bytes:
    return tlv(Tag.OCTET_STRING, data)


def nul() -> bytes:
    return tlv(Tag.NULL, b"")


def boolean(value: bool) -> bytes:
    """TypeScript: `bool`."""
    return tlv(Tag.BOOLEAN, b"\xff" if value else b"\x00")


def utf8_string(text: str) -> bytes:
    return tlv(Tag.UTF8_STRING, text.encode("utf-8"))


def bit_string(data: bytes) -> bytes:
    """A BIT STRING of whole bytes (no unused bits)."""
    return tlv(Tag.BIT_STRING, b"\x00" + data)


def minimal(value: bytes) -> bytes:
    """An unsigned big-endian integer without its redundant leading zero bytes, at least one byte: DER refuses them, and an
    ECDSA r or s starts with one about once in 256 (.NET: `DeviceSigner.Minimal`)."""
    stripped = value.lstrip(b"\x00")
    return stripped if stripped else b"\x00"


def unsigned_integer(value: bytes) -> bytes:
    """An INTEGER from an unsigned big-endian value: the value must be minimal (a redundant leading zero is no valid DER
    integer, and raises `DerError`); a zero byte is added in front when the first bit is set, so the number stays positive."""
    if len(value) == 0 or (len(value) > 1 and value[0] == 0):
        raise DerError("A DER integer has no redundant leading zero.")
    return tlv(Tag.INTEGER, b"\x00" + value if value[0] & 0x80 else value)


def small_integer(n: int) -> bytes:
    """A small non-negative INTEGER (a version, a status)."""
    return unsigned_integer(n.to_bytes(max(1, (n.bit_length() + 7) // 8), "big"))


def object_identifier(oid: str) -> bytes:
    parts_text = oid.split(".")
    if len(parts_text) < 2 or not all(part.isascii() and part.isdigit() for part in parts_text):
        raise DerError("Not an object identifier.")
    parts = [int(part) for part in parts_text]
    body = bytearray()

    def base128(n: int) -> None:
        digits = [n & 0x7F]
        rest = n >> 7
        while rest > 0:
            digits.insert(0, (rest & 0x7F) | 0x80)
            rest >>= 7
        body.extend(digits)

    base128(parts[0] * 40 + parts[1])
    for part in parts[2:]:
        base128(part)
    return tlv(Tag.OBJECT_IDENTIFIER, bytes(body))


def _two(n: int) -> str:
    return str(n).zfill(2)


def _utc(date: datetime) -> datetime:
    return date.astimezone(UTC)


def utc_time(date: datetime) -> bytes:
    """UTCTime `YYMMDDHHMMSSZ` (years 1950 to 2049)."""
    d = _utc(date)
    text = f"{_two(d.year % 100)}{_two(d.month)}{_two(d.day)}{_two(d.hour)}{_two(d.minute)}{_two(d.second)}Z"
    return tlv(Tag.UTC_TIME, text.encode("ascii"))


def generalized_time(date: datetime) -> bytes:
    """GeneralizedTime `YYYYMMDDHHMMSSZ`, whole seconds."""
    d = _utc(date)
    text = f"{str(d.year).zfill(4)}{_two(d.month)}{_two(d.day)}{_two(d.hour)}{_two(d.minute)}{_two(d.second)}Z"
    return tlv(Tag.GENERALIZED_TIME, text.encode("ascii"))


@dataclass(frozen=True, slots=True)
class DerNode:
    """One value read: its tag, its content, and the whole encoding."""

    tag: int
    content: bytes
    raw: bytes


class DerReader:
    """Reads the values one after another from a buffer (a SEQUENCE's content, say)."""

    __slots__ = ("_at", "_bytes")

    def __init__(self, data: bytes) -> None:
        self._bytes = bytes(data)
        self._at = 0

    @property
    def has_data(self) -> bool:
        return self._at < len(self._bytes)

    def peek_tag(self) -> int:
        """The next value's tag without reading it."""
        if not self.has_data:
            raise DerError
        return self._bytes[self._at]

    def next(self) -> DerNode:
        """The next value, whatever its tag."""
        data = self._bytes
        start = self._at
        if start + 2 > len(data):
            raise DerError
        tag = data[start]
        if (tag & 0x1F) == 0x1F:
            raise DerError("High tag numbers are not read.")
        at = start + 1
        size = data[at]
        at += 1
        if size & 0x80:
            count = size & 0x7F
            if count == 0 or count > 4:
                raise DerError("Indefinite or oversized length.")
            if at + count > len(data):
                raise DerError
            size = int.from_bytes(data[at : at + count], "big")
            at += count
        if at + size > len(data):
            raise DerError
        self._at = at + size
        return DerNode(tag, data[at : at + size], data[start : at + size])

    def expect(self, tag: int) -> DerNode:
        """The next value, which must have this tag."""
        node = self.next()
        if node.tag != tag:
            raise DerError(f"Expected tag {tag}, found {node.tag}.")
        return node

    def open(self, tag: int) -> DerReader:
        """The next value as a reader of its content, which must have this tag."""
        return DerReader(self.expect(tag).content)


def integer_bytes(node: DerNode) -> bytes:
    """An INTEGER's content as an unsigned big-endian value without leading zeros (a negative one raises `DerError`)."""
    if node.tag != Tag.INTEGER or len(node.content) == 0:
        raise DerError
    if node.content[0] & 0x80:
        raise DerError("Negative integer.")
    return minimal(node.content)


def integer_number(node: DerNode) -> int:
    """An INTEGER's content as a number (status codes, versions); raises `DerError` when it does not fit 31 bits."""
    data = integer_bytes(node)
    if len(data) > 4 or (len(data) == 4 and data[0] & 0x80):
        raise DerError("Integer too large.")
    return int.from_bytes(data, "big")


_MAX_ARC_BYTES: Final = 20
"""The most content bytes of one arc: enough for the 128-bit arcs of `2.25.<uuid>`, not for an arc that makes a huge number."""


def oid_text(node: DerNode) -> str:
    """An OBJECT IDENTIFIER's content as dotted text."""
    if node.tag != Tag.OBJECT_IDENTIFIER or len(node.content) == 0:
        raise DerError
    arcs: list[int] = []
    value = 0
    length = 0
    for byte in node.content:
        length += 1
        if length > _MAX_ARC_BYTES:
            raise DerError  # no arc is this long: not an OBJECT IDENTIFIER of any certificate
        value = value * 128 + (byte & 0x7F)
        if not byte & 0x80:
            arcs.append(value)
            value = 0
            length = 0
    if not arcs:
        raise DerError  # TypeScript: `arcs.shift()` is undefined, and what follows throws
    first = arcs.pop(0)
    head = [first // 40, first % 40] if first < 80 else [2, first - 80]
    return ".".join(str(arc) for arc in [*head, *arcs])


def equal_bytes(a: bytes, b: bytes) -> bool:
    return a == b


def name_bytes(node: DerNode) -> bytes:
    """A Name's whole encoding (tag, length and content), which is what two names are compared by: byte for byte, as RFC 5280
    section 7.1 allows."""
    if node.tag != Tag.SEQUENCE:
        raise DerError("A Name is a SEQUENCE.")
    return node.raw


_UTC_TIME: Final = re.compile(r"([0-9]{2})([0-9]{2})([0-9]{2})([0-9]{2})([0-9]{2})([0-9]{2})Z")
_GENERALIZED_TIME: Final = re.compile(r"([0-9]{4})([0-9]{2})([0-9]{2})([0-9]{2})([0-9]{2})([0-9]{2})Z")


def read_time(node: DerNode) -> datetime:
    """A UTCTime (`YYMMDDHHMMSSZ`, years 1950 to 2049) or GeneralizedTime (`YYYYMMDDHHMMSSZ`) as an aware UTC datetime. Only the
    forms RFC 5280 section 4.1.2.5 allows (whole seconds, `Z`); any other raises `DerError`."""
    text = node.content.decode("latin-1")
    if node.tag == Tag.UTC_TIME:
        found = _UTC_TIME.fullmatch(text)
    elif node.tag == Tag.GENERALIZED_TIME:
        found = _GENERALIZED_TIME.fullmatch(text)
    else:
        found = None
    if found is None:
        raise DerError("Not a time.")
    year, month, day, hour, minute, second = (int(group) for group in found.groups())
    full = (1900 + year if year >= 50 else 2000 + year) if node.tag == Tag.UTC_TIME else year
    if month < 1 or month > 12 or day < 1 or day > 31 or hour > 23 or minute > 59 or second > 60:
        raise DerError("Not a time.")
    if full < 100:
        full += 1900  # JavaScript's Date.UTC: a year from 0 to 99 means 1900 plus it
    try:
        return datetime(full, month, 1, tzinfo=UTC) + timedelta(days=day - 1, hours=hour, minutes=minute, seconds=second)
    except OverflowError:
        raise DerError("Not a time.") from None
