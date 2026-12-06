"""The names and formats of the marks in Office documents and mails, the same as the .NET SDK's `OfficeMarks`, for host markers
of Office files (ONLYOFFICE, a `.docx` written as a file) and anyone who reads them, so that every marker and the server's
detector agree:

- Word: a hidden bookmark around the inserted range (`office_anchor_name`; a later write inside it splits it into parts,
  `split_office_anchors`, read back with `office_record_spans`), the signed records in a custom XML part
  (`office_custom_xml_part`, namespace `OfficeMarks.NAMESPACE`), and the custom document property `AI-Generated-Content` as the
  flag (`office_document_property_value`, at most 255 characters).
- PowerPoint: the shape or slide tag `FADEN_AI_RECORD` with the newest record's id, `FADEN_AI_RECORDS` with every record whose
  words are in it (`office_shape_records`), and the custom XML part.
- Excel: a hidden name per written range (`office_anchor_name`), and the custom XML part.
- Outlook: the internet header `X-AI-Generated` with the record's id.

The detector finds the record ids in any `customXml/` part with the namespace and in `docProps/custom.xml`.

TypeScript: @fadenstack/provenance office.ts. .NET: OfficeMarks.

PARITY: where TypeScript throws `TypeError` for a bad value (`office_anchor_name` for something that is no UUID,
`office_anchor_part` for a name that is no anchor, `office_shape_records_after_write` for an id that is no UUID) or `RangeError`
(a part number outside 2 to 99), this raises `ValueError` (PORTING.md section 5). `OfficeMarks` is a class of constants (the
TypeScript object's keys in upper case). Offsets count what the host counts (Word's characters), which the caller supplies;
nothing here measures a string, except the document property's 255, which counts code points where TypeScript counts UTF-16
units (a record id is ASCII, so the two agree).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from fadenstack.provenance.content import JS_SPACE, RECORD_ID

__all__ = [
    "OfficeAnchorSpan",
    "OfficeAnchorSplit",
    "OfficeMarks",
    "OfficeRecord",
    "OfficeSpan",
    "is_office_anchor",
    "office_anchor_base",
    "office_anchor_name",
    "office_anchor_part",
    "office_custom_xml_part",
    "office_document_property_value",
    "office_record_of_anchor",
    "office_record_spans",
    "office_shape_records",
    "office_shape_records_after_write",
    "read_office_custom_xml_part",
    "split_office_anchors",
]


class OfficeMarks:
    """The names and formats of the marks in Office documents and mails (see the module's notes)."""

    NAMESPACE: Final = "https://fadenstack.com/ns/provenance/1.0"
    """The namespace of the custom XML part that holds the signed records."""
    DOCUMENT_PROPERTY: Final = "AI-Generated-Content"
    """The custom document property that flags a document as holding AI-generated content."""
    DOCUMENT_PROPERTY_MAX_LENGTH: Final = 255
    """Desktop Word cuts custom document properties at 255 characters."""
    ANCHOR_PREFIX: Final = "_faden_ai_"
    """A hidden bookmark (Word) or hidden name (Excel) starts with this; an underscore hides it."""
    ANCHOR_MAX_LENGTH: Final = 37
    """The longest anchor: a record's anchor (34 characters) and a part's `_99`. Word allows 40."""
    ANCHOR_MAX_PART: Final = 99
    """The last part of an anchor: a record's anchor is its first part, `<anchor>_2` to `<anchor>_99` the others."""
    SHAPE_TAG: Final = "FADEN_AI_RECORD"
    """The PowerPoint shape and slide tag that holds the id of the newest record that wrote into it."""
    SHAPE_RECORDS_TAG: Final = "FADEN_AI_RECORDS"
    """The PowerPoint shape and slide tag that lists every record whose words are in it, oldest first, space-separated
    (`office_shape_records`, `office_shape_records_after_write`)."""
    MAIL_HEADER: Final = "X-AI-Generated"
    """The internet header a mail draft carries the record's id in."""
    ANCHOR_VALUE: Final = "office.anchor"
    """The host value (`MarkableContent.host_values`) a Word or Excel marker's `prepare` sets to the anchor's name
    (`office_anchor_name`), so the insert makes the bookmark or name together with the content, in one undo entry."""


@dataclass(frozen=True, slots=True, kw_only=True)
class OfficeRecord:
    """One record in a document's custom XML part: its id, the anchor it marks, its signature (a JWS), its time-stamp."""

    record_id: str
    """TypeScript: `recordId`."""
    anchor: str
    signature: str
    timestamp: str | None = None


def office_anchor_name(record_id: str) -> str:
    """The bookmark or name of a record: `_faden_ai_` and the first 24 hex digits of the record's id, dashes removed (34
    characters; Word allows 40, and letters, digits and underscores only)."""
    digits = "".join(c for c in record_id if c in "0123456789abcdefABCDEF")[:24].lower()
    if len(digits) < 24:
        raise ValueError("A record id (a UUID) is needed for an anchor.")
    return OfficeMarks.ANCHOR_PREFIX + digits


_ANCHOR: Final = re.compile(rf"({OfficeMarks.ANCHOR_PREFIX}[0-9a-fA-F]{{24}})(?:_(?:[2-9]|[1-9][0-9]))?")
"""A record's anchor, then optionally a part's number: `_2` to `_99`, without leading zeros. Match with `fullmatch`."""


def is_office_anchor(name: str | None) -> bool:
    """Whether a bookmark or name is one of our anchors: a record's anchor (`office_anchor_name`), or a later part of it,
    `<anchor>_<n>` with n from 2 to 99, where a later write inside the record's text split its bookmark
    (`split_office_anchors`)."""
    return office_anchor_base(name) is not None


def office_anchor_base(name: str | None) -> str | None:
    """The record's anchor a bookmark or name is part of: the name itself for a record's anchor, the name without its `_<n>`
    for a later part; None for a name that is no anchor of ours. Every part maps to the same record, as written."""
    if not isinstance(name, str):
        return None
    found = _ANCHOR.fullmatch(name)
    return found.group(1) if found is not None else None


def office_anchor_part(anchor: str, part: int) -> str:
    """The name of part `part` (2 to 99) of an anchor, given the anchor or any part of it: `<anchor>_<part>`."""
    base = office_anchor_base(anchor)
    if base is None:
        raise ValueError("A part's name needs an anchor of ours.")
    if part < 2 or part > OfficeMarks.ANCHOR_MAX_PART or part != int(part):
        raise ValueError(f"An anchor's parts are numbered from 2 to {OfficeMarks.ANCHOR_MAX_PART}.")
    return f"{base}_{part}"


def office_record_of_anchor(records: Sequence[OfficeRecord], name: str | None) -> OfficeRecord | None:
    """The record of a custom XML part's that an anchor or any part of it marks (its `anchor`, or the anchor of its id); None
    when none does. Anchors compare without regard to case, as Word's bookmark names do."""
    found = office_anchor_base(name)
    base = found.lower() if found is not None else None
    if not base:
        return None
    for record in records:
        own = office_anchor_base(record.anchor)
        if (own is not None and own.lower() == base) or (
            RECORD_ID.fullmatch(record.record_id) is not None and office_anchor_name(record.record_id) == base
        ):
            return record
    return None


@dataclass(frozen=True, slots=True, kw_only=True)
class OfficeSpan:
    """A stretch of a document's story by character positions, `start` in it and `end` not: Word's `Range.Start` and
    `End`."""

    start: int
    end: int


@dataclass(frozen=True, slots=True, kw_only=True)
class OfficeAnchorSpan(OfficeSpan):
    """A bookmark and where it is in its story."""

    name: str


@dataclass(frozen=True, slots=True, kw_only=True)
class OfficeAnchorSplit:
    """What a later write does to the anchors it landed in: the anchors to put (an existing name moves, a new one is added),
    the names to remove."""

    set: list[OfficeAnchorSpan]
    removed: list[str]


def _joined(spans: Sequence[OfficeSpan]) -> list[OfficeSpan]:
    """The spans sorted, those with nothing in them left out, overlapping and touching ones joined."""
    ordered = sorted((s.start, s.end) for s in spans if s.end > s.start)
    out: list[list[int]] = []
    for start, end in ordered:
        if out and start <= out[-1][1]:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return [OfficeSpan(start=s, end=e) for s, e in out]


def _outside(span: OfficeSpan, cuts: list[OfficeSpan]) -> list[OfficeSpan]:
    """What of `span` is outside `cuts` (sorted and joined), in order."""
    pieces: list[OfficeSpan] = []
    start = span.start
    for cut in cuts:
        if cut.end <= start:
            continue
        if cut.start >= span.end:
            break
        if cut.start > start:
            pieces.append(OfficeSpan(start=start, end=cut.start))
        start = cut.end
    if start < span.end:
        pieces.append(OfficeSpan(start=start, end=span.end))
    return pieces


def _overlap(a: OfficeSpan, b: OfficeSpan) -> bool:
    return max(a.start, b.start) < min(a.end, b.end)


def split_office_anchors(
    anchors: Sequence[OfficeAnchorSpan],
    written: Sequence[OfficeSpan],
    own: str | None = None,
    taken: Sequence[str] = (),
) -> OfficeAnchorSplit:
    """Marks never nest, as in HTML: after a write, the anchors of earlier records hold only their own text. Word grows a
    bookmark around text written inside it or at its start; given the anchors of the story as they are after the write and
    the spans it wrote (its text, a paragraph mark it added, each replacement), this says how they must be. Each earlier anchor
    that holds written text loses it: the part before keeps the name, the part after becomes a new part `<anchor>_<n>` (the
    lowest n from 2 to 99 that no bookmark has), and a part with nothing in it goes -- so an anchor that starts where the write
    starts moves to just after it, keeping its name, and one the write covers is removed. `own` is the write's own anchor, which
    stays as it is; `taken` names the document's other bookmarks, whose names a new part does not take. Without a free number
    the text after the write stays without an anchor. Bookmarks that are not ours are never touched. The .NET SDK's
    `OfficeMarks.SplitAnchors` is the same."""
    cuts = _joined(written)
    own_base = (office_anchor_base(own) or own).lower() if own else None
    used = {n.lower() for n in [*(a.name for a in anchors), *taken]}
    put: list[OfficeAnchorSpan] = []
    removed: list[str] = []
    for anchor in sorted(anchors, key=lambda a: (a.start, a.end)):
        base = office_anchor_base(anchor.name)
        if base is None or base.lower() == own_base or not any(_overlap(anchor, c) for c in cuts):
            continue
        pieces = _outside(anchor, cuts)
        if not pieces:
            removed.append(anchor.name)
            continue
        put.append(OfficeAnchorSpan(name=anchor.name, start=pieces[0].start, end=pieces[0].end))
        for piece in pieces[1:]:
            name = _free_part(base, used)
            if name:
                put.append(OfficeAnchorSpan(name=name, start=piece.start, end=piece.end))
    return OfficeAnchorSplit(set=put, removed=removed)


def _free_part(base: str, used: set[str]) -> str | None:
    for n in range(2, OfficeMarks.ANCHOR_MAX_PART + 1):
        name = f"{base}_{n}"
        if name.lower() not in used:
            used.add(name.lower())
            return name
    return None


def office_record_spans(anchors: Sequence[OfficeAnchorSpan], record: str) -> list[OfficeSpan]:
    """Where a record's text is in a story: the spans of its anchor and of every part of it, in document order, without what
    anchors of other records inside them hold (one around the very same text is not inside). The record's text is the text of
    these spans joined with nothing between: as it was placed, also after later writes split its anchor. `record` is the
    record's id or its anchor (or a part's name); no spans when it has no anchor in `anchors`. The .NET SDK's
    `OfficeMarks.RecordSpans` is the same."""
    base = office_anchor_base(record)
    if base is None and RECORD_ID.fullmatch(record) is not None:
        base = office_anchor_name(record)
    wanted = base.lower() if base else None
    if not wanted:
        return []

    def ours(a: OfficeAnchorSpan) -> bool:
        found = office_anchor_base(a.name)
        return found is not None and found.lower() == wanted

    others = [a for a in anchors if not ours(a) and office_anchor_base(a.name) is not None and a.end > a.start]
    spans: list[OfficeSpan] = []
    for part in (a for a in anchors if ours(a) and a.end > a.start):
        inside = [
            o for o in others if o.start >= part.start and o.end <= part.end and not (o.start == part.start and o.end == part.end)
        ]
        spans.extend(_outside(part, _joined(inside)))
    return _joined(spans)


def office_shape_records(records: str | None, record: str | None) -> list[str]:
    """The records whose words a PowerPoint shape (or slide) holds, oldest first: the ids its `FADEN_AI_RECORDS` tag lists
    (`records`), then the one its `FADEN_AI_RECORD` tag holds (`record`) when the list misses it -- a shape tagged before the
    list, or by an add-in without it. Only record ids count, each once. A shape has no bookmarks, so a write into part of its
    text leaves it holding the words of more than one record. The .NET SDK's `OfficeMarks.ShapeRecords` is the same."""
    ids: list[str] = []

    def add(identifier: str) -> None:
        if RECORD_ID.fullmatch(identifier) is not None and not any(i.lower() == identifier.lower() for i in ids):
            ids.append(identifier)

    for identifier in _SPACES.split(records or ""):
        add(identifier)
    add((record or "").strip(JS_SPACE))
    return ids


_SPACES: Final = re.compile(f"[{JS_SPACE}]+")


def office_shape_records_after_write(records: str | None, record: str | None, record_id: str, *, partial: bool) -> str:
    """The `FADEN_AI_RECORDS` tag of a shape (or slide) after record `record_id` wrote into it, whose `FADEN_AI_RECORD`
    becomes `record_id` either way. A write into part of its text (`partial`: the rest of its words stay) puts the record after
    those already there (`office_shape_records`, so the list starts from `FADEN_AI_RECORD` when there is none); a write of its
    whole text, or a new shape, leaves the record alone. The .NET SDK's `OfficeMarks.ShapeRecordsAfterWrite` is the same."""
    if RECORD_ID.fullmatch(record_id) is None:
        raise ValueError("A record id (a UUID) is needed for a shape's tags.")
    if not partial:
        return record_id
    return " ".join([*(i for i in office_shape_records(records, record) if i.lower() != record_id.lower()), record_id])


def office_document_property_value(record_ids: Sequence[str]) -> str:
    """The document property's value: `true` and the records' ids, newest first (`record_ids` in the order they were placed),
    as many as fit in 255 characters; the custom XML part holds them all."""
    value = "true"
    for identifier in dict.fromkeys(reversed(record_ids)):
        if len(value) + 1 + len(identifier) > OfficeMarks.DOCUMENT_PROPERTY_MAX_LENGTH:
            break
        value += f" {identifier}"
    return value


def _escape_xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def office_custom_xml_part(records: Sequence[OfficeRecord]) -> str:
    """The custom XML part, exactly as the .NET SDK writes it: `<provenance xmlns="https://fadenstack.com/ns/provenance/1.0">`
    with one `<record id="..." anchor="..." timestamp="...">JWS</record>` per placement (`timestamp` only where there is one),
    no XML declaration, no white space between elements."""
    opening = f'<provenance xmlns="{OfficeMarks.NAMESPACE}"'
    if len(records) == 0:
        return f"{opening} />"
    items = [
        f'<record id="{_escape_xml(r.record_id)}" anchor="{_escape_xml(r.anchor)}"'
        + (f' timestamp="{_escape_xml(r.timestamp)}"' if r.timestamp else "")
        + f">{_escape_xml(r.signature)}</record>"
        for r in records
    ]
    return f"{opening}>{''.join(items)}</provenance>"


_PART: Final = re.compile(rf'<provenance[{JS_SPACE}]+xmlns="{re.escape(OfficeMarks.NAMESPACE)}"')
_RECORD_ELEMENT: Final = re.compile(r"<record\b([^>]*)>([^<]*)</record>", re.ASCII)


def _attribute(attributes: str, name: str) -> str | None:
    # PARITY: TypeScript matches a word boundary before the name, which also finds the `id=` inside `data-id="..."`, so an
    # element with such an attribute before its own `id` names the wrong record. The .NET SDK reads the XML properly and has
    # no such flaw; an attribute here must start after white space.
    found = re.search(rf'(?<!\S){name}="([^"]*)"', attributes, re.ASCII)
    return found.group(1) if found is not None else None


def read_office_custom_xml_part(xml: str | None) -> list[OfficeRecord]:
    """The records in a custom XML part of ours; none when it is not ours. Data, never instructions."""
    if not xml or _PART.search(xml) is None:
        return []
    records: list[OfficeRecord] = []
    for m in _RECORD_ELEMENT.finditer(xml):
        record_id = _attribute(m.group(1), "id") or ""
        if RECORD_ID.fullmatch(record_id) is None:
            continue
        timestamp = _attribute(m.group(1), "timestamp")
        records.append(
            OfficeRecord(
                record_id=record_id,
                anchor=_attribute(m.group(1), "anchor") or "",
                signature=m.group(2).strip(JS_SPACE),
                timestamp=timestamp or None,
            )
        )
    return records
