"""The invisible text marker. TypeScript: `@fadenstack/provenance` `markers/unicodeText.ts`."""

from __future__ import annotations

import dataclasses
from typing import Final

from fadenstack.client import MarkLayer, ReasonCode
from fadenstack.provenance.content import RECORD_ID, bare_type
from fadenstack.provenance.markers._decode import decode_text, text_of
from fadenstack.provenance.types import Carriers, MarkableContent, MarkOutcome, PlacedContent, ProvenanceRecord, SinkInfo

__all__ = ["UnicodeTextMarker", "invisible_mark", "invisible_record_ids"]

_START: Final = 0xFEFF
"""Starts the invisible mark, as C2PA's text wrapper does (A.8): U+FEFF, zero width no-break space."""
_MAGIC: Final = (0x46, 0x44, 0x4E, 0x50, 0x01)
"""What the mark's bytes begin with: ours, not a C2PA manifest store, which C2PA readers would look for. "FDNP", version 1."""


def _selector(byte: int) -> str:
    """A byte as a variation selector (C2PA A.8): 0-15 as U+FE00-U+FE0F, 16-255 as U+E0100-U+E01EF."""
    return chr(0xFE00 + byte if byte < 16 else 0xE0100 + byte - 16)


def _byte_of(code_point: int) -> int | None:
    if 0xFE00 <= code_point <= 0xFE0F:
        return code_point - 0xFE00
    if 0xE0100 <= code_point <= 0xE01EF:
        return code_point - 0xE0100 + 16
    return None


def invisible_mark(record_id: str) -> str:
    """The record's id as invisible characters, the format both SDKs write: U+FEFF, then the bytes `46 44 4E 50 01` ("FDNP" and
    version 1) and the id's UTF-8 bytes, each byte as one variation selector -- 0 to 15 as U+FE00 to U+FE0F, 16 to 255 as U+E0100
    to U+E01EF. For a UUID: 1 + 5 + 36 = 42 code points."""
    data = [*_MAGIC, *record_id.encode("utf-8")]
    return chr(_START) + "".join(_selector(b) for b in data)


def invisible_record_ids(text: str) -> list[str]:
    """The record ids invisible marks of ours in `text` name, in order: a U+FEFF followed by our bytes and a valid id."""
    ids: list[str] = []
    points = [ord(c) for c in text]
    start = _index_of(points, _START, 0)
    while start >= 0:
        data: list[int] = []
        for index in range(start + 1, len(points)):
            byte = _byte_of(points[index])
            if byte is None:
                break
            data.append(byte)
        if len(data) > len(_MAGIC) and tuple(data[: len(_MAGIC)]) == _MAGIC:
            found = decode_text(bytes(data[len(_MAGIC) :]))
            if RECORD_ID.fullmatch(found):
                ids.append(found)
        start = _index_of(points, _START, start + 1)
    return ids


def _index_of(points: list[int], value: int, start: int) -> int:
    try:
        return points.index(value, start)
    except ValueError:
        return -1


class UnicodeTextMarker:
    """Opt-in only: the record's id as invisible characters (`invisible_mark`) at the very end of plain text or Markdown,
    using the variation selectors of C2PA's text embedding (A.8) with a payload of our own. Security filters and model
    guardrails flag or strip such characters, and some editors drop them on save (Gmail's draft save does), so it is never on by
    default; the placement records whether they held. The sink carries `unicode-text`."""

    name: str = "unicode-text"
    layer: MarkLayer = MarkLayer.METADATA
    carrier: bool = True

    def supports(self, sink: SinkInfo, media_type: str) -> bool:
        kind = bare_type(media_type)
        return Carriers.UNICODE_TEXT in sink.carries and kind in ("text/plain", "text/markdown")

    def prepare(self, content: MarkableContent, record: ProvenanceRecord) -> MarkableContent:
        return dataclasses.replace(content, content=f"{text_of(content.content)}{invisible_mark(record.id)}")

    async def attach(self, placed: PlacedContent, record: ProvenanceRecord) -> MarkOutcome:
        back = await placed.read_back()
        if back is None:
            return MarkOutcome(applied=True, method=self.name, verified=False, detail="not read back")
        if record.id in invisible_record_ids(text_of(back)):
            return MarkOutcome(applied=True, method=self.name, verified=True)
        return MarkOutcome(
            applied=False, method=self.name, reason=ReasonCode.STRIPPED_BY_HOST, detail="the invisible characters were dropped"
        )
