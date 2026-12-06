"""Checks a marker of your own before you ship it. TypeScript: `@fadenstack/provenance` `testKit.ts`.

`check_marker` runs a marker through `place_content` with a backend in memory and checks what it did; `memory_sink` is a sink that
keeps everything in memory. Python adaptations: `MarkerCheckOptions` and `MemorySinkOptions` are the keyword-only parameters of
`check_marker` and `memory_sink`; a `MemorySink` is the sink and what it wrote (TypeScript keeps the writes in a `WeakMap` by
sink). No `signal`: the placement is stopped after 30 seconds, as TypeScript's is.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final, cast

from fadenstack.client import (
    GenerationReceipt,
    MarkLayer,
    ProvenancePolicy,
    ReasonCode,
    WatermarkStatus,
)
from fadenstack.client.provenance.contract import ModelInfo, ReceiptKind, WatermarkApplied
from fadenstack.client.provenance.receipts import SignedReceiptNote
from fadenstack.provenance.backend import MemoryBackend
from fadenstack.provenance.content import JS_SPACE, escape_html, settle
from fadenstack.provenance.personal_data import find_personal_data
from fadenstack.provenance.pipeline import PipelineSettings, PlaceContext, place_content
from fadenstack.provenance.reader import FoundMark, ProvenanceReader
from fadenstack.provenance.types import (
    Carriers,
    ContentMarker,
    MarkableContent,
    MarkOutcome,
    Placement,
    PlaceRequest,
    SinkInfo,
)

__all__ = [
    "FIXTURE",
    "MarkerCheckResult",
    "MemorySink",
    "WrittenMarks",
    "check_marker",
    "memory_sink",
]


@dataclass(slots=True)
class WrittenMarks:
    """What a marker wrote, as the test kit's sink kept it."""

    content: str | bytes | None = None
    """The content as the host got it, after the markers' `prepare`."""
    key_values: dict[str, str] = field(default_factory=dict[str, str])
    """TypeScript: `keyValues`."""
    files: dict[str, str] = field(default_factory=dict[str, str])
    headers: dict[str, str] = field(default_factory=dict[str, str])


class _KeyValues:
    def __init__(self, written: WrittenMarks) -> None:
        self._written = written

    def write(self, key: str, value: str) -> None:
        self._written.key_values[key] = value

    def read(self, key: str) -> str | None:
        return self._written.key_values.get(key)


class _Sidecar:
    def __init__(self, written: WrittenMarks) -> None:
        self._written = written

    @property
    def file_name(self) -> str:
        return "Reply.md"

    def write(self, name: str, text: str) -> None:
        self._written.files[name] = text

    def read(self, name: str) -> str | None:
        return self._written.files.get(name)


class _Headers:
    def __init__(self, written: WrittenMarks) -> None:
        self._written = written

    def set_header(self, name: str, value: str) -> object:
        self._written.headers[name.lower()] = value
        return None

    def get_header(self, name: str) -> str | None:
        return self._written.headers.get(name.lower())


@dataclass(frozen=True, slots=True, kw_only=True)
class _MemorySinkInfo(SinkInfo):
    """A `SinkInfo` that remembers what was written to it, so the test kit sees the writes."""

    written: WrittenMarks | None = None


@dataclass(frozen=True, slots=True)
class MemorySink:
    """A sink of `memory_sink` and its writes."""

    sink: SinkInfo
    written: WrittenMarks


def memory_sink(
    *,
    kind: str | None = None,
    carries: Sequence[str] | None = None,
    read_back: Callable[[WrittenMarks], str | bytes | None] | None = None,
) -> MemorySink:
    """A sink that keeps everything in memory -- the content, key-value fields, sidecar files, headers -- all readable back.

    `kind`: default `test.sink`. `carries`: what it carries; every built-in carrier by default. `read_back`: what the host holds
    after the insert; by default the content as it was given. TypeScript: `memorySink(options)`."""
    written = WrittenMarks()
    sink = _MemorySinkInfo(
        kind=kind if kind is not None else "test.sink",
        container=True,
        carries=list(carries) if carries is not None else [c.value for c in Carriers],
        key_value=_KeyValues(written),
        sidecar=_Sidecar(written),
        http=_Headers(written),
        read_back=(lambda: read_back(written)) if read_back is not None else (lambda: written.content),
        written=written,
    )
    return MemorySink(sink=sink, written=written)


@dataclass(frozen=True, slots=True)
class _Fixture:
    name: str
    email: str
    prompt: str
    html: str


FIXTURE: Final = _Fixture(
    name="Erika Mustermann",
    email="erika.mustermann@example.com",
    prompt="Write a reply to Erika about the late delivery",
    html="<p>Dear Erika Mustermann,</p><p>thank you for your message. The delivery for order 4711 arrives on Friday; "
    "if anything is missing, write to erika.mustermann@example.com or call +49 30 1234567. Payments go to "
    "DE89 3704 0044 0532 0130 00.</p><p>Kind regards</p>",
)
"""The test kit's content: a reply with personal data in it, which no mark may copy."""


@dataclass(frozen=True, slots=True)
class MarkerCheckResult:
    """What `check_marker` found."""

    ok: bool
    """True when the marker applied its mark, it reads back, and it holds no personal data."""
    problems: list[str]
    outcome: MarkOutcome | None
    placement: Placement[object] | None
    record_id: str | None
    """TypeScript: `recordId`."""
    written: WrittenMarks
    found: list[FoundMark]


_PIPELINE_METHODS: Final = frozenset({"host", "signed-record", "record"})
"""The methods of the outcomes the pipeline reports itself, which are no marker's."""


async def check_marker(  # noqa: PLR0915 - the TypeScript function's options are its parameters
    marker: ContentMarker,
    *,
    sink: SinkInfo | None = None,
    carries: Sequence[str] | None = None,
    content: str | bytes | None = None,
    media_type: str | None = None,
    personal_data: Sequence[str] | None = None,
    insert: Callable[[MarkableContent], object] | None = None,
    read: Callable[[WrittenMarks], Sequence[FoundMark] | Awaitable[Sequence[FoundMark]]] | None = None,
) -> MarkerCheckResult:
    """Runs a marker through `place_content` with a backend in memory, and checks what it did: that it applied its mark, that
    the mark reads back with the record's id (by `ProvenanceReader`, or `read` for a host only you can read), and that nothing it
    wrote -- added to the content, into fields, files or headers -- holds personal data. A marker that raises fails the check.
    TypeScript: `checkMarker(marker, options)`.

    `sink`: where the content goes: a `memory_sink`'s (whose writes the kit reads), or your host's own (then `read` reads
    the marks); by default a memory sink carrying `carries`, or every built-in carrier. `content`: by default
    `FIXTURE.html`, which has personal data a mark must not copy. `media_type`: `text/html` by default. `personal_data`:
    values no mark may hold, besides mail addresses, phone numbers and IBANs; `FIXTURE`'s by default. `insert`: the host's
    insert; by default the memory sink keeps the content. `read`: reads the marks back for a host the kit's reader cannot
    read (your marker's own place): their record ids."""
    used_sink = sink if sink is not None else memory_sink(carries=carries).sink
    written = getattr(used_sink, "written", None)
    if not isinstance(written, WrittenMarks):
        written = WrittenMarks()
    used_content: str | bytes = content if content is not None else FIXTURE.html
    used_type = media_type if media_type is not None else "text/html"
    problems: list[str] = []
    if not marker.supports(used_sink, used_type):
        problems.append(f"'{marker.name}' does not support the sink '{used_sink.kind}' for {used_type}.")
    # Every text is marked here, however short, and the label marker runs as it would with the policy's label on.
    backend = MemoryBackend(
        ProvenancePolicy(short_text_tokens=0, visible_label=True)
        if marker.layer == MarkLayer.LABEL
        else ProvenancePolicy(short_text_tokens=0)
    )
    records: list[str] = []
    entries: list[Mapping[str, object]] = []
    placement: Placement[object] | None = None

    def keep_content(marked: MarkableContent) -> object:
        written.content = marked.content
        return insert(marked) if insert is not None else None

    async def record(_type: str, data: Mapping[str, object]) -> None:
        records.append(json.dumps(data, ensure_ascii=False, default=str))
        entries.append(data)

    receipt = SignedReceiptNote(
        receipt=GenerationReceipt(
            id="00000000-0000-4000-8000-000000000001",
            kind=ReceiptKind.TEXT,
            model=ModelInfo(id="test-model"),
            created_at=datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            watermark=WatermarkStatus(applied=WatermarkApplied.MODEL, algorithm="gumbel"),
            output_hash="0" * 64,
            hash_key_version=1,
        ),
        signature="a.b.c",
    )
    try:
        async with asyncio.timeout(30):
            placement = await place_content(
                PipelineSettings(markers=[marker], development=True),
                PlaceRequest(content=used_content, media_type=used_type, sink=used_sink),
                keep_content,
                PlaceContext(
                    tool="test_tool", call_id="call-1", receipt=receipt, policy=backend.policy, backend=backend, record=record
                ),
            )
    except Exception as error:
        problems.append(f"place() failed: {error}")
    # The marker's own outcome, not what the pipeline adds (the server's record, a host that carries nothing, the watermark).
    layers = cast("list[Mapping[str, object]]", entries[0].get("layers", []) if entries else [])
    own: Mapping[str, object] | None = None
    for entry in layers:
        if (
            entry["layer"] == marker.layer
            and entry["method"] not in _PIPELINE_METHODS
            and not (entry["layer"] == MarkLayer.WATERMARK and marker.layer != MarkLayer.WATERMARK)
        ):
            own = entry
            break
    outcome: MarkOutcome | None = None
    if own is not None:
        reason = own.get("reason")
        verified = own.get("verified")
        outcome = MarkOutcome(
            applied=bool(own["applied"]),
            method=str(own["method"]),
            reason=ReasonCode(str(reason)) if reason else None,
            verified=bool(verified) if verified is not None else None,
        )
    own_detail = own.get("detail") if own is not None else None
    if placement is not None and placement.exempt:
        problems.append(f"The content needs no mark ({placement.exempt_because}): give the kit longer content.")
    elif isinstance(own_detail, str) and own_detail.startswith("failed:"):
        problems.append(f"'{marker.name}' {own_detail}.")
    elif placement is not None and outcome is None:
        problems.append(f"'{marker.name}' reported nothing.")
    elif outcome is not None and not outcome.applied:
        problems.append(f"'{marker.name}' did not apply its mark ({outcome.reason or 'no reason'}).")

    record_id = placement.record_id if placement is not None else None
    reader = ProvenanceReader()
    if read is not None:
        found = list(await settle(read(written)))
    else:
        found: list[FoundMark] = []
        if written.content is not None:
            found.extend(reader.read(written.content, _media_type_of(written.content, used_type)))
        for value in written.key_values.values():
            found.extend(reader.from_key_value(value))
        for value in written.files.values():
            found.extend(reader.from_sidecar(value))
        for value in written.headers.values():
            found.extend(reader.from_header(value))
    if record_id and marker.layer == MarkLayer.METADATA and not any(m.record_id == record_id for m in found):
        hint = "" if read is not None else "; pass `read` for a host only you can read"
        problems.append(f"The record's id did not read back from what '{marker.name}' wrote{hint}.")

    known = list(personal_data) if personal_data is not None else [FIXTURE.name, FIXTURE.email, FIXTURE.prompt]
    for where, text in _added_texts(used_content, written):
        problems.extend(
            f"'{marker.name}' wrote personal data ({finding.kind.value}) into {where}."
            for finding in find_personal_data(text, known)
        )
    for entry_text in records:
        problems.extend(
            f"The placement's record holds personal data ({finding.kind.value})."
            for finding in find_personal_data(entry_text, known)
        )
    return MarkerCheckResult(
        ok=not problems,
        problems=problems,
        outcome=outcome,
        placement=placement,
        record_id=record_id,
        written=written,
        found=found,
    )


def _added_texts(original: str | bytes, written: WrittenMarks) -> list[tuple[str, str]]:
    """What the marker added, by where it went: the content without the original in it, and every field, file and header."""
    texts: list[tuple[str, str]] = []
    marked = written.content
    if isinstance(marked, str) and isinstance(original, str):
        escaped = escape_html(original)
        variants = [original, re.sub(r"\r?\n", "<br>", escaped), escaped]
        variant = next((v for v in variants if v in marked), None)
        # Content changed beyond wrapping: its attributes and comments are what a mark could have added.
        texts.append(
            ("the content", marked.replace(variant, " ", 1) if variant is not None else _attributes_and_comments(marked))
        )
    texts.extend((f"the field '{key}'", value) for key, value in written.key_values.items())
    texts.extend((f"the file '{name}'", text) for name, text in written.files.items())
    texts.extend((f"the header '{name}'", value) for name, value in written.headers.items())
    return texts


_ATTRIBUTES_AND_COMMENTS: Final = re.compile(rf"=[{JS_SPACE}]*(\"[^\"]*\"|'[^']*')|<!--(.*?)-->", re.DOTALL)


def _attributes_and_comments(html: str) -> str:
    return " ".join(m.group(1) or m.group(2) or "" for m in _ATTRIBUTES_AND_COMMENTS.finditer(html))


def _media_type_of(content: str | bytes, fallback: str) -> str:
    return "text/html" if isinstance(content, str) and content.lstrip(JS_SPACE).startswith("<") else fallback
