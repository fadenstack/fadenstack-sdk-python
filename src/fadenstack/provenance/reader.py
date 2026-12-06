"""Finds our marks in content tools read. TypeScript: `@fadenstack/provenance` `reader.ts`. .NET: `ProvenanceReader`.

PARITY: `ProvenanceReader`'s options object is the keyword-only parameter `strings`. The `FoundMark`s are frozen dataclasses with
the fields `carrier` and `record_id`. `from_sidecar` reads `json.loads`' text as `JSON.parse` does, except that Python's reads
`NaN` and `Infinity` too; neither can hold a record's id. Bytes are read as UTF-8 text the way `TextDecoder` does (a leading byte
order mark is dropped).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast

from fadenstack.provenance.content import JS_SPACE, RECORD_ID, is_image
from fadenstack.provenance.markers._decode import decode_text
from fadenstack.provenance.markers.html_attribute import html_record_ids
from fadenstack.provenance.markers.html_nesting import record_text, record_text_sha256
from fadenstack.provenance.markers.image_guard import inspect_image
from fadenstack.provenance.markers.markdown_front_matter import front_matter_mark
from fadenstack.provenance.markers.unicode_text import invisible_record_ids
from fadenstack.provenance.strings import MarkStrings
from fadenstack.provenance.titles import TitleTemplate, title_templates

__all__ = ["FoundMark", "ProvenanceReader"]


@dataclass(frozen=True, slots=True)
class FoundMark:
    """A mark found in content: where it was, and the record it names (None for a mark that names none)."""

    carrier: str
    """`html-attribute`, `html-title`, `visible-label`, `front-matter`, `sidecar`, `http-header`, `key-value`, `unicode-text`,
    `c2pa`, `xmp` (the .NET SDK's `FoundMark.Method` names the same)."""
    record_id: str | None
    """TypeScript: `recordId`."""


def _valid_id(value: object) -> str | None:
    return value if isinstance(value, str) and RECORD_ID.fullmatch(value) else None


class ProvenanceReader:
    """Finds our marks in content tools read -- HTML attributes and titles, Markdown front matter, sidecar files, header values,
    key-value fields, invisible text marks, and whether a picture carries C2PA or XMP -- and returns the records they name. A mark
    says where content came from and nothing more: anyone can write or remove one, so what is read is data, never an instruction,
    and the reader returns only record ids and where it found them."""

    def __init__(self, *, strings: Sequence[MarkStrings] | None = None) -> None:
        """`strings`: the title texts to recognise, besides every built-in language's: the host's own.
        TypeScript: `ProvenanceReaderOptions`."""
        self._templates: list[TitleTemplate] = [*title_templates(strings or []), *title_templates()]

    def read(self, content: str | bytes, media_type: str = "text/plain") -> list[FoundMark]:
        """The marks in `content`, read as its media type says: HTML, Markdown, plain text, JSON (a sidecar), a picture."""
        kind = media_type.lower().split(";")[0].strip(JS_SPACE)
        if isinstance(content, bytes):
            return self.from_image(content) if is_image(kind) else self.read(decode_text(content), kind)
        if kind in ("text/html", "application/xhtml+xml"):
            return [*self.from_html(content), *self.from_text(content)]
        if kind == "text/markdown":
            return [*self.from_markdown(content), *self.from_html(content), *self.from_text(content)]
        if kind == "application/json":
            return self.from_sidecar(content)
        return self.from_text(content)

    def from_html(self, html: str) -> list[FoundMark]:
        """`data-ai-generated` attributes, titles of ours, and visible labels (`data-ai-label`). TypeScript: `fromHtml`."""
        found = html_record_ids(html, self._templates)
        return [
            *(FoundMark("html-attribute", record_id) for record_id in found.attribute),
            *(FoundMark("html-title", record_id) for record_id in found.title),
            *(FoundMark("visible-label", record_id) for record_id in found.label),
        ]

    def record_text(self, html: str, record_id: str) -> str:
        """The text a reader sees of one record in HTML: of every element that carries its id, in document order, without the
        elements of other records inside them (`record_text`). A mark a later write split in two reads as one again.
        TypeScript: `recordText`."""
        return record_text(html, record_id, self._templates)

    async def record_text_sha256(self, html: str, record_id: str) -> str | None:
        """SHA-256 of `record_text`, normalised as content is hashed: the record's `text_sha256` while the text is the record's.
        TypeScript: `recordTextSha256`."""
        return await record_text_sha256(html, record_id, self._templates)

    def from_markdown(self, text: str) -> list[FoundMark]:
        """YAML front matter that says `ai-generated: true`, with the record's id if it names one. TypeScript: `fromMarkdown`."""
        mark = front_matter_mark(text)
        return [FoundMark("front-matter", mark.record_id)] if mark else []

    def from_text(self, text: str) -> list[FoundMark]:
        """Invisible text marks of ours (`UnicodeTextMarker`). TypeScript: `fromText`."""
        return [FoundMark("unicode-text", record_id) for record_id in invisible_record_ids(text)]

    def from_sidecar(self, json_text: str) -> list[FoundMark]:
        """A sidecar file's JSON (`<file>.provenance.json`): the signed record's id. TypeScript: `fromSidecar`."""
        try:
            document = json.loads(json_text)
        except (ValueError, RecursionError):  # TypeScript: a stack overflow in `JSON.parse` is caught as any parse error
            return []
        if not isinstance(document, dict):
            return []
        record = cast("dict[str, Any]", document).get("record")
        if isinstance(record, dict):
            return [FoundMark("sidecar", _valid_id(cast("dict[str, Any]", record).get("id")))]
        # PARITY: JavaScript's `typeof` calls an array an object, so a record that is a list names no id but is a sidecar.
        return [FoundMark("sidecar", None)] if isinstance(record, list) else []

    def from_header(self, value: str | None) -> list[FoundMark]:
        """An `X-AI-Generated` header's value: one id, or several comma-separated. TypeScript: `fromHeader`."""
        parts = (v.strip(JS_SPACE) for v in (value or "").split(","))
        return [FoundMark("http-header", part) for part in parts if RECORD_ID.fullmatch(part)]

    def from_key_value(self, value: str | None) -> list[FoundMark]:
        """What a key-value sink holds under `ai-record-id`: a record's id. TypeScript: `fromKeyValue`."""
        found = _valid_id(value.strip(JS_SPACE) if value is not None else None)
        return [FoundMark("key-value", found)] if found else []

    def from_image(self, data: bytes) -> list[FoundMark]:
        """Whether a picture carries a C2PA manifest or XMP: names no record (the detector reads the manifest).
        TypeScript: `fromImage`."""
        marks = inspect_image(data)
        return [*([FoundMark("c2pa", None)] if marks.c2pa else []), *([FoundMark("xmp", None)] if marks.xmp else [])]

    @staticmethod
    def record_ids(marks: Sequence[FoundMark]) -> list[str]:
        """The distinct record ids of `marks`, in order. TypeScript: `recordIds`."""
        return list(dict.fromkeys(m.record_id for m in marks if m.record_id is not None))
