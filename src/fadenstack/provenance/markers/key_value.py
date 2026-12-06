"""The key-value marker. TypeScript: `@fadenstack/provenance` `markers/keyValue.ts`."""

from __future__ import annotations

from typing import Final

from fadenstack.client import MarkLayer, ReasonCode
from fadenstack.provenance.content import JS_SPACE, settle
from fadenstack.provenance.markers.markdown_front_matter import FRONT_MATTER_KEYS
from fadenstack.provenance.types import Carriers, MarkOutcome, PlacedContent, ProvenanceRecord, SinkInfo

__all__ = ["KEY_VALUE_KEYS", "KeyValueMarker"]

KEY_VALUE_KEYS: Final = FRONT_MATTER_KEYS
"""The two keys a key-value sink keeps: `ai-generated` (`true`) and `ai-record-id` (the record's id), as in front matter."""


class KeyValueMarker:
    """For a host that can keep strings with the content (a hidden CRM field, a ticket's custom field, an object's metadata): the
    integrator passes a `KeyValueSink`, and after the insert this writes `ai-generated` = `true`, then `ai-record-id` = the
    record's id -- the same two keys as front matter -- and reads the id back. A host with a single field keeps the last write,
    the id. The server keeps the signed record; the id finds it."""

    name: str = "key-value"
    layer: MarkLayer = MarkLayer.METADATA
    carrier: bool = True

    def supports(self, sink: SinkInfo, media_type: str) -> bool:
        return Carriers.KEY_VALUE in sink.carries and sink.key_value is not None

    async def attach(self, placed: PlacedContent, record: ProvenanceRecord) -> MarkOutcome:
        sink = placed.sink.key_value
        if sink is None:
            raise TypeError("The sink has no key-value field.")
        await settle(sink.write(KEY_VALUE_KEYS.ai_generated, "true"))
        await settle(sink.write(KEY_VALUE_KEYS.record, record.id))
        back = await settle(sink.read(KEY_VALUE_KEYS.record))
        if back is not None and back.strip(JS_SPACE) == record.id:
            return MarkOutcome(applied=True, method=self.name, verified=True)
        return MarkOutcome(
            applied=False, method=self.name, reason=ReasonCode.STRIPPED_BY_HOST, detail="the host did not keep the value"
        )
