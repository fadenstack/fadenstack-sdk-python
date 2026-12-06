"""The visible label marker. TypeScript: `@fadenstack/provenance` `markers/visibleLabel.ts`. .NET: `VisibleLabelMarker`.

PARITY: `icon` is an image's URL or SVG markup that starts with `<svg`, as in TypeScript, which writes an `<img>` for a URL. The
.NET SDK's `iconHtml` is markup that goes in as it is.
"""

from __future__ import annotations

import dataclasses
from typing import Final

from fadenstack.client import MarkLayer, ReasonCode
from fadenstack.provenance.content import JS_SPACE, bare_type, escape_attribute, escape_html, newline_of
from fadenstack.provenance.markers._decode import text_of
from fadenstack.provenance.markers.markdown_front_matter import with_line_after_front_matter
from fadenstack.provenance.titles import MarkStringsOption, resolve_strings
from fadenstack.provenance.types import MarkableContent, MarkOutcome, PlacedContent, ProvenanceRecord, SinkInfo

__all__ = ["AI_LABEL_ATTRIBUTE", "VisibleLabelMarker"]

AI_LABEL_ATTRIBUTE: Final = "data-ai-label"
"""The attribute an HTML label carries the record's id in."""


class VisibleLabelMarker:
    """A visible "AI-generated" label on content, where the deployer chose one (the policy's `visible_label`, or added by the
    integrator as a marker): before HTML `<p data-ai-label="<record id>">label</p>`, before Markdown `*label*` and a blank line
    (after its front matter), before plain text the label and a blank line. A complement to the machine-readable marks, never in
    their place. Off by default."""

    name: str = "visible-label"
    layer: MarkLayer = MarkLayer.LABEL
    carrier: bool = True

    def __init__(self, *, strings: MarkStringsOption | None = None, icon: str | None = None) -> None:
        """`strings`: the label's text, in the user's language: the host's UI strings, or a function of them. `icon`: for HTML, an
        icon before the label -- an image's URL, or SVG markup the deployer chose (such as the EU's "AI" icon). None by default.
        TypeScript: `VisibleLabelMarkerOptions`."""
        self._strings = strings
        self._icon = icon

    def supports(self, sink: SinkInfo, media_type: str) -> bool:
        return bare_type(media_type) in ("text/html", "text/markdown", "text/plain")

    def prepare(self, content: MarkableContent, record: ProvenanceRecord) -> MarkableContent:
        label = resolve_strings(self._strings).ai_generated
        text = text_of(content.content)
        newline = newline_of(text)
        kind = bare_type(content.media_type)
        if kind == "text/html":
            icon = ""
            if self._icon:
                trimmed = self._icon.strip(JS_SPACE)
                icon = (
                    trimmed
                    if trimmed.startswith("<svg")
                    else f'<img src="{escape_attribute(self._icon)}" alt="" width="16" height="16"> '
                )
            marked = f'<p {AI_LABEL_ATTRIBUTE}="{escape_attribute(record.id)}">{icon}{escape_html(label)}</p>{text}'
            return dataclasses.replace(content, content=marked)
        if kind == "text/markdown":
            return dataclasses.replace(content, content=with_line_after_front_matter(text, f"*{label}*"))
        return dataclasses.replace(content, content=f"{label}{newline}{newline}{text}")

    async def attach(self, placed: PlacedContent, record: ProvenanceRecord) -> MarkOutcome:
        back = await placed.read_back()
        if back is None:
            return MarkOutcome(applied=True, method=self.name, verified=False, detail="not read back")
        text = text_of(back)
        label = resolve_strings(self._strings).ai_generated
        if label in text or escape_html(label) in text:
            return MarkOutcome(applied=True, method=self.name, verified=True)
        return MarkOutcome(applied=False, method=self.name, reason=ReasonCode.STRIPPED_BY_HOST)
