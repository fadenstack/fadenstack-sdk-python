"""The HTML attribute marker, and the reading of HTML marks. TypeScript: `@fadenstack/provenance` `markers/htmlAttribute.ts`.
.NET: `HtmlAttributeMarker`.

PARITY: TypeScript's `markOf` answers a string (the record), `null` (a visible label) or `undefined` (no mark); here a record is
a string, a visible label is `VISIBLE_LABEL` and no mark is None. The record ids of `html_record_ids` are tuples in order of
appearance, where TypeScript has `Set`s (which also keep their order). The regular expressions use the explicit white space of
JavaScript's `\\s` (`JS_SPACE`) and ASCII classes, so that a start tag is read the same way.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Final, Protocol

from fadenstack.client import MarkLayer, ReasonCode
from fadenstack.provenance.content import JS_SPACE, RECORD_ID, bare_type, decode_entities, escape_attribute
from fadenstack.provenance.markers._decode import text_of
from fadenstack.provenance.titles import MarkStringsOption, TitleTemplate, record_id_in_title, resolve_strings, title_templates
from fadenstack.provenance.types import Carriers, MarkableContent, MarkOutcome, PlacedContent, ProvenanceRecord, SinkInfo

__all__ = [
    "AI_GENERATED_ATTRIBUTE",
    "VISIBLE_LABEL",
    "HtmlAttributeMarker",
    "HtmlRecordIds",
    "NamedValue",
    "TagAttribute",
    "VisibleLabelKind",
    "html_record_ids",
    "mark_of",
    "tag_attributes",
    "wrap_html",
]

AI_GENERATED_ATTRIBUTE: Final = "data-ai-generated"
"""The attribute that names the record, on the element around content made with AI."""

_S: Final = f"[{JS_SPACE}]"
"""JavaScript's `\\s`."""
_NOT_S: Final = f"[^{JS_SPACE}"
_HTML_SPACE: Final = "[ \t\r\n\f]"

_BLOCK: Final = re.compile(
    r"<(?:p|div|ul|ol|li|table|h[1-6]|blockquote|pre|section|article|header|footer|figure|hr|dl)\b", re.I | re.A
)
"""HTML with any of these is wrapped in a `div`; anything else in a `span`."""
_ONE_PARAGRAPH: Final = re.compile(rf"({_HTML_SPACE}*)<p((?:{_HTML_SPACE}[^>]*)?)>([\s\S]*)</p>({_HTML_SPACE}*)", re.I | re.A)
"""HTML that is one paragraph: `<p ...>`, its inline content, `</p>`, white space around it. Match with `fullmatch`."""
_PARAGRAPH_END: Final = re.compile(r"</p[ \t\r\n\f>]", re.I | re.A)
_ATTRIBUTE_STEP: Final = re.compile(rf"{_S}+{_NOT_S}=/>]+(?:{_S}*={_S}*(?:\"[^\"]*\"|'[^']*'|{_NOT_S}\"'=<>`]+))?")
"""One attribute with the white space before it. TypeScript matches a whole start tag with one regex: a letter and the
name, any number of such attributes in a group, white space, an optional slash, and the closing angle bracket."""
_TAG_END: Final = re.compile(rf"{_S}*/?>")
_NAME_END: Final = re.compile(f"[{JS_SPACE}/>]")
_ATTRIBUTE: Final = re.compile(rf"({_NOT_S}=/>]+)(?:{_S}*={_S}*(?:\"([^\"]*)\"|'([^']*)'|({_NOT_S}\"'=<>`]+)))?")
_LABEL_ATTRIBUTE: Final = "data-ai-label"
"""The attribute a visible label names its record in (`VisibleLabelMarker`)."""


@dataclass(frozen=True, slots=True)
class TagAttribute:
    """An attribute of a start tag: its name in lower case, its value decoded and trimmed, and the attribute as written."""

    name: str
    value: str
    written: str


def tag_attributes(text: str) -> list[TagAttribute]:
    """The attributes in a start tag's attribute text (what follows its name)."""
    found: list[TagAttribute] = []
    for a in _ATTRIBUTE.finditer(text):
        raw = next((g for g in a.group(2, 3, 4) if g is not None), "")
        found.append(TagAttribute(name=a.group(1).lower(), value=decode_entities(raw).strip(JS_SPACE), written=a.group(0)))
    return found


class NamedValue(Protocol):
    """Anything with a name and a value: an attribute."""

    @property
    def name(self) -> str: ...

    @property
    def value(self) -> str: ...


class VisibleLabelKind:
    """The kind of `VISIBLE_LABEL`."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "VISIBLE_LABEL"


VISIBLE_LABEL: Final = VisibleLabelKind()
"""What `mark_of` answers for a visible label (`data-ai-label`), which holds no record's text. TypeScript: `null`."""


def mark_of(attributes: Iterable[NamedValue], templates: Sequence[TitleTemplate]) -> str | VisibleLabelKind | None:
    """The record whose text an element with these attributes holds: the record its `data-ai-generated` names, else the one a
    title of ours names; `VISIBLE_LABEL` for a visible label (`data-ai-label`), which holds no record's text; None for any other
    element."""
    title: str | None = None
    label = False
    for attribute in attributes:
        name, value = attribute.name, attribute.value
        if name == AI_GENERATED_ATTRIBUTE and RECORD_ID.fullmatch(value):
            return value
        if name == _LABEL_ATTRIBUTE and RECORD_ID.fullmatch(value):
            label = True
        elif name == "title" and title is None:
            title = record_id_in_title(value, templates)
    return VISIBLE_LABEL if label else title


@dataclass(frozen=True, slots=True)
class HtmlRecordIds:
    """The record ids an HTML text's marks name, each in order of appearance and once."""

    attribute: tuple[str, ...]
    title: tuple[str, ...]
    label: tuple[str, ...]


def _start_tags(html: str) -> Iterator[str]:
    """The attribute text of every start tag in `html`, in order: what TypeScript's start tag regex captures in its group.

    PARITY: TypeScript's regex backtracks from every `<a` over all the text that follows, so it is quadratic on input such as
    a million `<a `. The same tags are found here in one pass. The regex never gains a match by backtracking (a name, a
    value or a run of white space cut short leaves a character that nothing can take), so a tag is read greedily and each
    place where an attribute ends is remembered with how the tag ends from there, or that it does not.
    """
    ends: dict[int, tuple[int, int] | None] = {}
    delimiter = (-1, -1)
    position = 0
    while True:
        start = html.find("<", position)
        if start < 0 or start + 1 >= len(html):
            return
        letter = html[start + 1]
        if not ("a" <= letter <= "z" or "A" <= letter <= "Z"):
            position = start + 1
            continue
        searched, found = delimiter
        if not searched <= start + 2 <= found:
            hit = _NAME_END.search(html, start + 2)
            found = hit.start() if hit else len(html)
            delimiter = (start + 2, found)
        name_end = found
        walked: list[int] = []
        at = name_end
        outcome: tuple[int, int] | None
        while True:
            if at in ends:
                outcome = ends[at]
                break
            walked.append(at)
            step = _ATTRIBUTE_STEP.match(html, at)
            if step is not None:
                at = step.end()
                continue
            close = _TAG_END.match(html, at)
            outcome = (at, close.end()) if close else None
            break
        for mark in walked:
            ends[mark] = outcome
        if outcome is None:
            position = start + 1
        else:
            yield html[name_end : outcome[0]]
            position = outcome[1]


def html_record_ids(html: str, templates: Sequence[TitleTemplate] | None = None) -> HtmlRecordIds:
    """The record ids an HTML text's marks name: in `data-ai-generated` attributes, in titles of ours, and in the `data-ai-label`
    of a visible label."""
    known = title_templates() if templates is None else templates
    attribute: dict[str, None] = {}
    title: dict[str, None] = {}
    label: dict[str, None] = {}
    for attributes in _start_tags(html):
        for found in tag_attributes(attributes):
            name, value = found.name, found.value
            if name == AI_GENERATED_ATTRIBUTE and RECORD_ID.fullmatch(value):
                attribute[value] = None
            elif name == _LABEL_ATTRIBUTE and RECORD_ID.fullmatch(value):
                label[value] = None
            elif name == "title":
                record_id = record_id_in_title(value, known)
                if record_id:
                    title[record_id] = None
    return HtmlRecordIds(attribute=tuple(attribute), title=tuple(title), label=tuple(label))


def wrap_html(html: str, record_id: str, title: str) -> str:
    """The element a mark wraps HTML in: `<span data-ai-generated="<id>" title="<label> <id>">`, the attribute values escaped for
    `&`, `<`, `>` and `"` only. Content that is one paragraph is marked inside it, `<p ...><span ...>...</span></p>` (the form the
    lab measured in real editors); a `div` goes around several blocks; inline content gets the `span`. The .NET SDK writes the
    same."""
    attributes = f'{AI_GENERATED_ATTRIBUTE}="{escape_attribute(record_id)}" title="{escape_attribute(title)}"'
    paragraph = _ONE_PARAGRAPH.fullmatch(html)
    if paragraph and not _BLOCK.search(paragraph.group(3)) and not _PARAGRAPH_END.search(paragraph.group(3)):
        return (
            f"{paragraph.group(1)}<p{paragraph.group(2)}><span {attributes}>{paragraph.group(3)}</span></p>{paragraph.group(4)}"
        )
    tag = "div" if _BLOCK.search(html) else "span"
    return f"<{tag} {attributes}>{html}</{tag}>"


class HtmlAttributeMarker:
    """For HTML hosts (web editors, mail): wraps the HTML in one element with `data-ai-generated` (the record's id), which TinyMCE
    and CKEditor 5 keep, and a `title` -- "AI-generated" in the user's language, a space, the record's id -- which Gmail keeps
    through to the recipient (`wrap_html`). For `text/html` into a sink that carries `html-attribute` or `html-title`; a tool that
    has plain text escapes it into HTML first. After the insert it reads the host's HTML back (`SinkInfo.read_back`) and records
    which held: method `html-attribute` when the attribute did, `html-title` when only the title did."""

    name: str = "html-attribute"
    layer: MarkLayer = MarkLayer.METADATA
    carrier: bool = True

    def __init__(self, *, strings: MarkStringsOption | None = None) -> None:
        """`strings`: the title's text, in the user's language: the host's UI strings, or a function of them.
        TypeScript: `HtmlAttributeMarkerOptions`."""
        self._strings = strings

    def supports(self, sink: SinkInfo, media_type: str) -> bool:
        return (Carriers.HTML_ATTRIBUTE in sink.carries or Carriers.HTML_TITLE in sink.carries) and bare_type(
            media_type
        ) == "text/html"

    def prepare(self, content: MarkableContent, record: ProvenanceRecord) -> MarkableContent:
        html = text_of(content.content)
        title = resolve_strings(self._strings).ai_generated_title(record.id)
        return dataclasses.replace(content, content=wrap_html(html, record.id, title))

    async def attach(self, placed: PlacedContent, record: ProvenanceRecord) -> MarkOutcome:
        back = await placed.read_back()
        if back is None:
            return MarkOutcome(applied=True, method=self.name, verified=False, detail="not read back")
        html = text_of(back)
        # The host's own texts, and every built-in language's: a host may keep a title written in another language.
        held = html_record_ids(html, [*title_templates([resolve_strings(self._strings)]), *title_templates()])
        attribute = record.id in held.attribute
        title = record.id in held.title
        if attribute:
            return MarkOutcome(
                applied=True,
                method=self.name,
                verified=True,
                detail="data-ai-generated, title" if title else "data-ai-generated; title dropped",
            )
        if title:
            return MarkOutcome(applied=True, method="html-title", verified=True, detail="title; data-ai-generated dropped")
        return MarkOutcome(
            applied=False, method=self.name, reason=ReasonCode.STRIPPED_BY_HOST, detail="data-ai-generated and title dropped"
        )
