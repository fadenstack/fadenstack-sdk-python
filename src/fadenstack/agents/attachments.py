"""Context the user attached to a message: a selection, a page, a range, a slide, a picture. It is sent with the message
and kept with it in the local transcript, so later turns still see what the question was about. TypeScript:
`@fadenstack/agents` `attachments.ts`. .NET: `Fadenstack.Agents/MessageAttachment.cs`, `PictureData.cs`.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol

__all__ = [
    "CheckedPicture",
    "MessageAttachment",
    "PictureProblem",
    "PictureType",
    "RefusedPicture",
    "attachment_data",
    "check_picture",
    "is_picture",
    "picture_type_of",
]

# What JavaScript's `\s` takes for white space (U+FEFF is in; Python's `\s` also takes U+0085 and U+001C to U+001F).
_SPACE = r"\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_SPACES = re.compile(rf"[{_SPACE}]+")
_JS_WHITESPACE = (
    "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_DATA_URL = re.compile(r"data:([^,]*?)(;base64)?,(.*)", re.IGNORECASE | re.DOTALL)
_HEX2 = re.compile(r"[0-9a-fA-F]{2}")


@dataclass(frozen=True, slots=True)
class MessageAttachment:
    """Context the user attached to a message: a selection, a page, a range, a slide, a picture. It is sent with the message
    and kept with it in the local transcript, so later turns still see what the question was about. TypeScript:
    `MessageAttachment`. .NET: `MessageAttachment`."""

    title: str
    """What the user sees on the chip: "Selection", "example.com/pricing", "Sheet1!A1:D20"."""
    content: str
    """The text the model gets (Markdown by default). For a picture (`media_type` `image/...`), its `data:` URL: the model
    sees it, for a model that sees pictures."""
    source: str | None = None
    """Where it comes from: a context provider's id (`page`, `excel`)."""
    kind: str | None = None
    """What it is: `selection`, `page`, `range`, `slide`, `document`."""
    reference: str | None = None
    """An id the agent's context tools can read again, e.g. for the part after a truncated page."""
    media_type: str | None = None
    """TypeScript: `mediaType`."""


class _HasMediaType(Protocol):
    @property
    def media_type(self) -> str | None: ...


def is_picture(a: _HasMediaType) -> bool:
    """A picture: its content is a `data:` URL the model sees, not text. TypeScript: `isPicture`."""
    return (a.media_type or "").startswith("image/")


class PictureType(StrEnum):
    """The picture types a gateway accepts (core 0.7.1 rc23): PNG, JPEG, WebP and GIF, judged by the data's first bytes.
    TypeScript: the union `PictureType` (same values)."""

    PNG = "image/png"
    JPEG = "image/jpeg"
    WEBP = "image/webp"
    GIF = "image/gif"


class PictureProblem(StrEnum):
    """Why a picture did not pass `check_picture`. TypeScript: the union `"missing" | "type"` (same values). .NET:
    `PictureProblem`."""

    MISSING = "missing"
    """There is no data in it."""
    TYPE = "type"
    """The data's first bytes are not a PNG, JPEG, WebP or GIF."""


@dataclass(frozen=True, slots=True)
class CheckedPicture:
    """A picture that passed `check_picture`: its real type and its data URL with that type in it. TypeScript:
    `CheckedPicture`."""

    media_type: PictureType
    """The type the bytes show, not the type the data URL claimed. TypeScript: `mediaType`."""
    data_url: str
    """`data:<media_type>;base64,...`. TypeScript: `dataUrl`."""
    ok: Literal[True] = True


@dataclass(frozen=True, slots=True)
class RefusedPicture:
    """A picture that did not pass: `missing` (no data), or `type` (not a PNG, JPEG, WebP or GIF). TypeScript:
    `RefusedPicture`."""

    reason: PictureProblem
    ok: Literal[False] = False


def picture_type_of(data: bytes) -> PictureType | None:
    """What type the first bytes of a picture show: PNG (89 50 4E 47 0D 0A 1A 0A), JPEG (FF D8 FF), GIF ("GIF87a" or
    "GIF89a") or WebP ("RIFF" at 0-3 and "WEBP" at 8-11); None for anything else. The same judgement the gateway makes
    (`picture_type_not_allowed`). TypeScript: `pictureTypeOf`. .NET: `PictureData.TypeOf`."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return PictureType.PNG
    if data.startswith(b"\xff\xd8\xff"):
        return PictureType.JPEG
    if data.startswith(b"GIF8") and len(data) > 5 and data[4] in (0x37, 0x39) and data[5] == 0x61:
        return PictureType.GIF
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return PictureType.WEBP
    return None


def check_picture(data_url: str) -> CheckedPicture | RefusedPicture:
    """Checks a picture's `data:` URL before anything is sent, by the data's first bytes and not by what the URL claims: no
    data is `missing`, anything but a PNG, JPEG, WebP or GIF is `type`. A picture that passes comes back with the type its
    bytes show, and its URL says that type (base64). OWASP ASVS 5.0 V5 (file handling: the content decides the type, not
    the declared one). TypeScript: `checkPicture`. .NET: `PictureData.Check`."""
    trimmed = data_url.strip(_JS_WHITESPACE)
    match = _DATA_URL.fullmatch(trimmed)
    if match is None:
        return RefusedPicture(PictureProblem.TYPE if trimmed else PictureProblem.MISSING)
    payload = match.group(3)
    if len(payload) == 0:
        return RefusedPicture(PictureProblem.MISSING)
    try:
        if match.group(2):
            encoded = _SPACES.sub("", payload)
            data = _decode_base64(encoded[:24])  # 18 bytes are plenty for every signature
        else:
            data = _percent_decode(payload)
            encoded = base64.b64encode(data).decode("ascii")
    except (ValueError, TypeError):
        return RefusedPicture(PictureProblem.TYPE)
    if len(data) == 0:
        return RefusedPicture(PictureProblem.MISSING)
    media_type = picture_type_of(data)
    if media_type is None:
        return RefusedPicture(PictureProblem.TYPE)
    return CheckedPicture(media_type=media_type, data_url=f"data:{media_type.value};base64,{encoded}")


def _decode_base64(text: str) -> bytes:
    whole = text[: len(text) - (len(text) % 4)]  # whole groups of four only
    try:
        return base64.b64decode(whole.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError) as error:
        raise ValueError("Not base64.") from error


def _percent_decode(text: str) -> bytes:
    out = bytearray()
    i = 0
    while i < len(text):
        c = ord(text[i])
        if c == 0x25 and _HEX2.fullmatch(text[i + 1 : i + 3]):
            out.append(int(text[i + 1 : i + 3], 16))
            i += 2
        elif c < 0x100:
            out.append(c)
        else:
            raise ValueError("Not a byte.")
        i += 1
    return bytes(out)


def attachment_data(a: MessageAttachment) -> dict[str, object]:
    """The attachment as the transcript keeps it (snake_case, as in every SDK). TypeScript: `attachmentData`."""
    data: dict[str, object] = {
        "title": a.title,
        "content": a.content,
        "media_type": a.media_type if a.media_type is not None else "text/markdown",
    }
    if a.source is not None:
        data["source"] = a.source
    if a.kind is not None:
        data["kind"] = a.kind
    if a.reference is not None:
        data["reference"] = a.reference
    return data
