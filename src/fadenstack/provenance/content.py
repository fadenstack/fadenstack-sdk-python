"""What content is, for marking: record ids, media types, code and labels, token counts, HTML escapes. TypeScript:
`@fadenstack/provenance` `content.ts`.

PARITY: `tokens_of` counts UTF-16 code units, as the gateway estimates (the short-text threshold must fall in the same place in
every SDK); the other lengths here (`is_label`'s 40 and 8) count code points (PORTING.md section 4). The two differ only outside
the Basic Multilingual Plane. `RECORD_ID` is matched with `fullmatch` (TypeScript's `^...$`). A `&#xD800;`-style reference to a
surrogate stays as it is written in `decode_entities`, where TypeScript yields a lone surrogate that Python cannot encode.
"""

from __future__ import annotations

import base64
import binascii
import inspect
import re
from collections.abc import Awaitable, Callable
from typing import Final, TypeVar

from fadenstack.client import LengthClass, ProvenancePolicy, normalize_text
from fadenstack.provenance.linear_scan import replace_tags
from fadenstack.provenance.policy import resolved_policy

__all__ = [
    "CODE_TYPES",
    "JS_SPACE",
    "RECORD_ID",
    "RECORD_ID_IN_TEXT",
    "bare_type",
    "data_url_bytes",
    "decode_entities",
    "escape_attribute",
    "escape_html",
    "index_of_ascii",
    "is_cjk",
    "is_code",
    "is_image",
    "is_label",
    "is_record_id",
    "length_class",
    "newline_of",
    "settle",
    "tokens_of",
]

T = TypeVar("T")

JS_SPACE: Final = "\t\n\u000b\u000c\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"  # noqa: E501
"""What JavaScript's `\\s` and `trim` count as white space (Python's differs a little). For character classes."""

RECORD_ID: Final = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE | re.ASCII)
"""A record id as the server issues them and marks carry them: a UUID. Match with `fullmatch`."""

RECORD_ID_IN_TEXT: Final = RECORD_ID
"""The same, inside other text: use `finditer`, `findall` or `sub`."""


async def settle(value: T | Awaitable[T]) -> T:
    """What TypeScript's `await` does to a value that may or may not be a promise: awaits it when it is awaitable. Not in
    TypeScript's exports."""
    if inspect.isawaitable(value):
        return await value
    return value


def is_record_id(value: object) -> bool:
    """Whether `value` is a record id: a UUID. TypeScript: `isRecordId` (a type guard)."""
    return isinstance(value, str) and RECORD_ID.fullmatch(value) is not None


def bare_type(media_type: str) -> str:
    """The media type without parameters, in lower case: `text/html; charset=utf-8` is `text/html`."""
    return media_type.split(";", maxsplit=1)[0].strip(JS_SPACE).lower()


def is_image(media_type: str) -> bool:
    return bare_type(media_type).startswith("image/")


CODE_TYPES: Final = frozenset(
    {
        "application/json",
        "application/xml",
        "text/xml",
        "application/javascript",
        "text/javascript",
        "application/x-yaml",
        "application/yaml",
        "text/yaml",
        "application/toml",
        "application/sql",
        "text/css",
        "application/x-sh",
        "application/x-powershell",
    }
)


def is_code(media_type: str) -> bool:
    """Code and data formats (source code, scripts, JSON, XML, YAML, SQL, CSS): outside what must be marked, as the
    guidelines on Art. 50 say (para 68). Recorded as exempt. `text/x-*` (but `text/x-markdown`), `+json`, `+xml` (but
    XHTML), and the formats in `CODE_TYPES`; a picture never is (`image/svg+xml`)."""
    kind = bare_type(media_type)
    if kind.startswith("image/"):
        return False
    return (
        (kind.startswith("text/x-") and kind != "text/x-markdown")
        or kind.endswith("+json")
        or (kind.endswith("+xml") and kind != "application/xhtml+xml")
        or kind in CODE_TYPES
    )


def is_cjk(code: int) -> bool:
    """Hiragana and katakana, CJK ideographs (and extension A), Hangul syllables, compatibility ideographs."""
    return (
        0x3040 <= code <= 0x30FF
        or 0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xAC00 <= code <= 0xD7AF
        or 0xF900 <= code <= 0xFAFF
    )


def tokens_of(text: str, tokenizer: Callable[[str], int] | None = None) -> int:
    """About how many tokens a text is, as the gateway estimates: one per CJK character and one per four other characters
    (UTF-16 code units, rounded up); the integrator's tokenizer instead, when given."""
    if tokenizer is not None:
        return tokenizer(text)
    cjk = 0
    units = 0
    for char in text:
        code = ord(char)
        units += 2 if code > 0xFFFF else 1
        if is_cjk(code):
            cjk += 1
    return cjk + -(-(units - cjk) // 4)


_SENTENCE_MARKS: Final = re.compile("[.!?;\u3002\uff01\uff1f]")


def is_label(text: str, media_type: str = "text/plain") -> bool:
    """A label (guidelines para 68: single words, captions, UI and data labels), which needs no mark: after the
    normalisation of hashing (HTML without its tags), empty, or without any sentence mark
    (`. ! ? ; \u3002 \uff01 \uff1f`) and at most
    three words and 40 characters -- at most 8 characters for text with CJK characters. "Approved", "Q3 revenue",
    `<b>Approved</b>`. Anything that reads as a sentence is marked."""
    kind = bare_type(media_type)
    normal = normalize_text(replace_tags(text, " ") if kind in ("text/html", "application/xhtml+xml") else text)
    if len(normal) == 0:
        return True
    if _SENTENCE_MARKS.search(normal):
        return False
    if any(is_cjk(ord(char)) for char in normal):
        return len(normal) <= 8
    return len(normal) <= 40 and len(normal.split(" ")) <= 3


def length_class(content: str | bytes, tokens: int, policy: ProvenancePolicy) -> LengthClass:
    """Text: short under the policy's threshold, medium under five times it, long above. Bytes (pictures, files): long.
    TypeScript: `lengthClass`."""
    if not isinstance(content, str):
        return LengthClass.LONG
    threshold = resolved_policy(policy).short_text_tokens
    if tokens < threshold:
        return LengthClass.SHORT
    return LengthClass.MEDIUM if tokens < 5 * threshold else LengthClass.LONG


_DATA_URL: Final = re.compile(rf"data:[^;,]+;base64,([A-Za-z0-9+/={JS_SPACE}]+)", re.ASCII)
_SPACES: Final = re.compile(f"[{JS_SPACE}]")


def data_url_bytes(value: str) -> bytes | None:
    """A `data:` URL's bytes, or None for anything else. Base64 that cannot be decoded is `ValueError` (TypeScript: `atob`
    throws)."""
    match = _DATA_URL.fullmatch(value.strip(JS_SPACE))
    if match is None:
        return None
    text = _SPACES.sub("", match.group(1))
    if len(text) % 4 == 0:
        text = text.removesuffix("==") if text.endswith("==") else text.removesuffix("=")
    if "=" in text or len(text) % 4 == 1:
        raise ValueError("The string to be decoded is not correctly encoded.")
    try:
        return base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
    except binascii.Error:
        raise ValueError("The string to be decoded is not correctly encoded.") from None


def escape_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def escape_attribute(text: str) -> str:
    """Text for an attribute's value in double quotes: `&`, `<`, `>` and `"` escaped, nothing else."""
    return escape_html(text).replace('"', "&quot;")


_ENTITY: Final = re.compile(r"&(#x[0-9a-f]+|#[0-9]+|amp|lt|gt|quot|apos|nbsp);", re.IGNORECASE | re.ASCII)
_NAMED: Final = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'", "nbsp": "\u00a0"}


def _safe_code_point(code: int, fallback: str) -> str:
    return chr(code) if 0 <= code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF else fallback


def _entity(found: re.Match[str]) -> str:
    whole = found.group(0)
    name = found.group(1).lower()
    if name.startswith("#x"):
        digits = name[2:].lstrip("0")
        # More digits than any code point has stay as written (JavaScript's `parseInt` gives Infinity there); Python would
        # also refuse to turn thousands of digits into a number.
        return whole if len(digits) > 6 else _safe_code_point(int(digits or "0", 16), whole)
    if name.startswith("#"):
        digits = name[1:].lstrip("0")
        return whole if len(digits) > 7 else _safe_code_point(int(digits or "0"), whole)
    return _NAMED.get(name, whole)


def decode_entities(text: str) -> str:
    """The common entities back, in an attribute's value."""
    return _ENTITY.sub(_entity, text)


def index_of_ascii(data: bytes, needle: str, start: int = 0) -> int:
    """Where `needle` (ASCII) first occurs in `data`, or -1."""
    return data.find(needle.encode("ascii"), start)


def newline_of(text: str) -> str:
    """The newline a text uses: CRLF when it has any, else LF."""
    return "\r\n" if "\r\n" in text else "\n"
