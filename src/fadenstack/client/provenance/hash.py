"""How content is hashed for provenance, the same way by every party (the server, the gateway, both SDKs): the server keys
these hashes; it never receives the content.

Text is normalised first, so a host that reflows or re-spaces it still matches: Unicode NFC; U+0007 and U+0001 removed
(Word's cell and field marks); every run of white space replaced by one space; leading and trailing space removed. Then
UTF-8, then SHA-256, as hex. The contract's `text-hash-vectors.json` is the test.

TypeScript: `@fadenstack/client` `provenance/hash.ts`.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Final

__all__ = ["bytes_sha256", "normalize_text", "text_sha256"]

_MARKS: Final = re.compile("[\u0007\u0001]")
"""Word's cell and field marks."""

_SPACES: Final = (
    0x09,
    0x0A,
    0x0B,
    0x0C,
    0x0D,
    0x1C,
    0x1D,
    0x1E,
    0x1F,
    0x20,
    0x85,
    0xA0,
    0x1680,
    0x2000,
    0x2001,
    0x2002,
    0x2003,
    0x2004,
    0x2005,
    0x2006,
    0x2007,
    0x2008,
    0x2009,
    0x200A,
    0x2028,
    0x2029,
    0x202F,
    0x205F,
    0x3000,
)
"""White space as the reference implementation (Python's `\\s`) counts it: ASCII white space, U+001C to U+001F, U+0085,
U+00A0 and the Unicode spaces. Not U+FEFF, which JavaScript's `\\s` would take."""

_SPACE: Final = re.compile("[" + "".join(re.escape(chr(c)) for c in _SPACES) + "]+")


def normalize_text(text: str) -> str:
    """The text as it is hashed. TypeScript: `normalizeText`."""
    # After the runs became single spaces only a space can lead or trail; strip() would also take U+FEFF.
    collapsed = _SPACE.sub(" ", _MARKS.sub("", unicodedata.normalize("NFC", text)))
    if collapsed.startswith(" "):
        collapsed = collapsed[1:]
    if collapsed.endswith(" "):
        collapsed = collapsed[:-1]
    return collapsed


async def text_sha256(text: str) -> str:
    """SHA-256 of the normalised text, hex. TypeScript: `textSha256`."""
    return _sha256_hex(normalize_text(text).encode("utf-8"))


async def bytes_sha256(data: bytes) -> str:
    """SHA-256 of bytes (a picture, a file), hex. TypeScript: `bytesSha256`."""
    return _sha256_hex(data)


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
