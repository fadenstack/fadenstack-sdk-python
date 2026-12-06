"""What TypeScript's `new TextDecoder().decode(...)` does to bytes, for the markers that read a host's text. Not in
TypeScript's exports.

PARITY: `TextDecoder` reads UTF-8, replaces what is not valid with U+FFFD, and takes a leading byte order mark off (it is
not asked to keep it). `decode_text` does the same, so that a text a host keeps as bytes reads as it does in TypeScript.
"""

from __future__ import annotations

__all__ = ["decode_text", "text_of"]


def decode_text(data: bytes) -> str:
    """The text of UTF-8 `data`, as `new TextDecoder().decode(data)`: a leading byte order mark is dropped, bytes that are not
    UTF-8 become U+FFFD."""
    return data.decode("utf-8-sig", errors="replace")


def text_of(value: str | bytes) -> str:
    """`value` as text: a string as it is, bytes decoded."""
    return value if isinstance(value, str) else decode_text(value)
