"""The Markdown front matter marker. TypeScript: `@fadenstack/provenance` `markers/markdownFrontMatter.ts`.

PARITY: `front_matter_mark` takes one quote off each end of a value, as TypeScript does (`replace(/^["']|["']$/g, "")`); the .NET
SDK's `FrontMatter.Value` trims every quote character from both ends. The two differ for a value in two pairs of quotes, such
as `""<record id>""`, which names the record in .NET and none here.
"""

from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass
from typing import Final

from fadenstack.client import MarkLayer, ReasonCode
from fadenstack.provenance.content import JS_SPACE, RECORD_ID, bare_type, newline_of
from fadenstack.provenance.markers._decode import text_of
from fadenstack.provenance.types import Carriers, MarkableContent, MarkOutcome, PlacedContent, ProvenanceRecord, SinkInfo

__all__ = [
    "FRONT_MATTER_KEYS",
    "FrontMatterKeys",
    "FrontMatterMark",
    "MarkdownFrontMatterMarker",
    "front_matter_mark",
    "with_front_matter",
    "with_line_after_front_matter",
]


@dataclass(frozen=True, slots=True)
class FrontMatterKeys:
    """The two keys of a mark in YAML front matter."""

    ai_generated: str
    """TypeScript: `aiGenerated`."""
    record: str


FRONT_MATTER_KEYS: Final = FrontMatterKeys(ai_generated="ai-generated", record="ai-record-id")
"""The keys of a mark in YAML front matter and in a key-value sink (`KeyValueMarker`): `ai-generated: true` and
`ai-record-id: "<record id>"`. The .NET SDK and the host agents write the same."""

_BOM: Final = "\ufeff"


@dataclass(frozen=True, slots=True)
class _FrontMatter:
    lines: list[str]
    """The lines between the opening `---` and the closing line."""
    close: str
    """The closing line (`---` or `...`) with its line break, exactly as it was."""
    rest: str
    """Everything after the closing line, exactly as it was."""


def _front_matter_of(text: str) -> _FrontMatter | None:
    """YAML front matter at the very start of a Markdown text (after a BOM): `---`, the lines, `---` or `...`; else None."""
    first = text.find("\n")
    if first < 0 or text[:first].removesuffix("\r") != "---":
        return None
    lines: list[str] = []
    at = first + 1
    while at < len(text):
        end = text.find("\n", at)
        following = len(text) if end < 0 else end + 1
        line = text[at : len(text) if end < 0 else end].removesuffix("\r")
        if line in ("---", "..."):
            return _FrontMatter(lines, text[at:following], text[following:])
        lines.append(line)
        at = following
    return None  # never closed: not front matter


def _is_key(line: str, key: str) -> bool:
    return line.startswith(f"{key}:")


def with_front_matter(text: str, record_id: str) -> str:
    """`text` with `ai-generated: true` and `ai-record-id: "<id>"` in its front matter: added after the fields of front matter it
    already has (an earlier mark of ours is replaced; the other fields, the closing line and the body stay byte for byte), or new
    front matter and a blank line before it. The text's own line breaks (CRLF when it has any)."""
    newline = newline_of(text)
    bom = _BOM if text.startswith(_BOM) else ""
    body = text[len(bom) :]
    ours = [f"{FRONT_MATTER_KEYS.ai_generated}: true", f'{FRONT_MATTER_KEYS.record}: "{record_id}"']
    existing = _front_matter_of(body)
    if existing is not None:
        kept = [
            line
            for line in existing.lines
            if not _is_key(line, FRONT_MATTER_KEYS.ai_generated) and not _is_key(line, FRONT_MATTER_KEYS.record)
        ]
        return f"{bom}---{newline}{newline.join([*kept, *ours])}{newline}{existing.close}{existing.rest}"
    return f"{bom}---{newline}{newline.join(ours)}{newline}---{newline}{newline}{body}"


def with_line_after_front_matter(text: str, line: str) -> str:
    """`text` with `line` and a blank line first: after its front matter, which must stay at the very start."""
    newline = newline_of(text)
    fm = _front_matter_of(text[1:] if text.startswith(_BOM) else text)
    if fm is None:
        return f"{line}{newline}{newline}{text}"
    head = text[: len(text) - len(fm.rest)]
    return f"{head}{line}{newline}{newline}{fm.rest.lstrip(chr(13) + chr(10))}"


@dataclass(frozen=True, slots=True)
class FrontMatterMark:
    """What a Markdown text's front matter says."""

    ai_generated: bool
    """TypeScript: `aiGenerated`."""
    record_id: str | None
    """The record's id, if the front matter names a valid one. TypeScript: `recordId`."""


_QUOTES: Final = re.compile(r"""^["']|["']\Z""")


def front_matter_mark(text: str) -> FrontMatterMark | None:
    """What a Markdown text's front matter says: whether it is AI-generated, and the record's id if it names a valid one."""
    fm = _front_matter_of(text[1:] if text.startswith(_BOM) else text)
    if fm is None:
        return None

    def value(key: str) -> str | None:
        found = next((line for line in fm.lines if _is_key(line, key)), None)
        if found is None:
            return None
        return _QUOTES.sub("", found[len(key) + 1 :].strip(JS_SPACE))

    flag = value(FRONT_MATTER_KEYS.ai_generated)
    if flag is None or flag.lower() != "true":
        return None
    raw = value(FRONT_MATTER_KEYS.record)
    record_id = raw.strip(JS_SPACE) if raw is not None else None
    return FrontMatterMark(ai_generated=True, record_id=record_id if record_id and RECORD_ID.fullmatch(record_id) else None)


class MarkdownFrontMatterMarker:
    """For whole Markdown files the agent writes: `ai-generated: true` and `ai-record-id` in YAML front matter, merged into front
    matter the file already has (`with_front_matter`). Nextcloud Text shows it as a metadata box and keeps it; it travels with a
    download. The sink carries `front-matter` for a whole file, never for a snippet inserted into one."""

    name: str = "front-matter"
    layer: MarkLayer = MarkLayer.METADATA
    carrier: bool = True

    def supports(self, sink: SinkInfo, media_type: str) -> bool:
        return Carriers.FRONT_MATTER in sink.carries and bare_type(media_type) == "text/markdown"

    def prepare(self, content: MarkableContent, record: ProvenanceRecord) -> MarkableContent:
        return dataclasses.replace(content, content=with_front_matter(text_of(content.content), record.id))

    async def attach(self, placed: PlacedContent, record: ProvenanceRecord) -> MarkOutcome:
        back = await placed.read_back()
        if back is None:
            return MarkOutcome(applied=True, method=self.name, verified=False, detail="not read back")
        mark = front_matter_mark(text_of(back))
        if mark is not None and mark.record_id == record.id:
            return MarkOutcome(applied=True, method=self.name, verified=True)
        return MarkOutcome(applied=False, method=self.name, reason=ReasonCode.STRIPPED_BY_HOST)
