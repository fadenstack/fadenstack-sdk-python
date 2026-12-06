"""The HTTP header marker. TypeScript: `@fadenstack/provenance` `markers/httpHeader.ts`."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Final, cast

from fadenstack.client import MarkLayer, ReasonCode
from fadenstack.provenance.content import JS_SPACE
from fadenstack.provenance.types import Carriers, MarkableContent, MarkOutcome, PlacedContent, ProvenanceRecord, SinkInfo

__all__ = ["AI_GENERATED_HEADER", "HttpHeaderMarker"]

AI_GENERATED_HEADER: Final = "X-AI-Generated"
"""The header that names the record of content served over HTTP, and of a mail draft: `X-AI-Generated: <record id>`.
(`X-Faden-Provenance` is the gateway's header with an answer's receipt ids, not a mark.)"""


def _as_text(value: object) -> str:
    """What JavaScript's `String(value)` makes of the values a header can hold."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


class HttpHeaderMarker:
    """For content an integration serves over HTTP: `X-AI-Generated` with the record's id, set before the host sends the response
    (in `prepare`) and read back after (where the sink can read its headers)."""

    name: str = "http-header"
    layer: MarkLayer = MarkLayer.METADATA
    carrier: bool = True

    def supports(self, sink: SinkInfo, media_type: str) -> bool:
        return Carriers.HTTP_HEADER in sink.carries and sink.http is not None

    def prepare(self, content: MarkableContent, record: ProvenanceRecord) -> MarkableContent:
        http = content.sink.http
        if http is None:
            raise TypeError("The sink has no HTTP response.")
        http.set_header(AI_GENERATED_HEADER, record.id)
        return content

    def attach(self, placed: PlacedContent, record: ProvenanceRecord) -> MarkOutcome:
        http = placed.sink.http
        if http is None:
            raise TypeError("The sink has no HTTP response.")
        get_header: Callable[[str], object] | None = getattr(http, "get_header", None)
        if get_header is None:
            return MarkOutcome(applied=True, method=self.name, verified=False, detail="not read back")
        value = get_header(AI_GENERATED_HEADER)
        if value is None:
            value = get_header(AI_GENERATED_HEADER.lower())
        if isinstance(value, list | tuple):
            values = [_as_text(v) for v in cast("Sequence[object]", value)]
        elif value is None:
            values = []
        else:
            values = [_as_text(value)]
        if any(record.id in [s.strip(JS_SPACE) for s in v.split(",")] for v in values):
            return MarkOutcome(applied=True, method=self.name, verified=True)
        return MarkOutcome(applied=False, method=self.name, reason=ReasonCode.STRIPPED_BY_HOST)
