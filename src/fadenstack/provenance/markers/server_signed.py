"""The marker for the record the server signed. TypeScript: `@fadenstack/provenance` `markers/serverSigned.ts`."""

from __future__ import annotations

from typing import Final

from fadenstack.client import MarkLayer
from fadenstack.provenance.types import MarkOutcome, PlacedContent, ProvenanceRecord, SinkInfo

__all__ = ["SIGNED_RECORD_METHOD", "ServerSignedMarker"]

SIGNED_RECORD_METHOD: Final = "signed-record"
"""The method a placement report names the server's signed record by."""


class ServerSignedMarker:
    """Says the server signed the placement's record: the record is kept on the server, with the content's keyed hash, for the
    detector. It is no mark in the content (`carrier` false): where the content lands in a container, a host marker is needed as
    well. It runs only with a signed record (as every marker); without one the pipeline reports `signed-record` not applied,
    `server-unavailable`."""

    name: str = "server-record"
    layer: MarkLayer = MarkLayer.METADATA
    carrier: bool = False

    def supports(self, sink: SinkInfo, media_type: str) -> bool:
        return True

    def attach(self, placed: PlacedContent, record: ProvenanceRecord) -> MarkOutcome:
        return MarkOutcome(
            applied=True, method=SIGNED_RECORD_METHOD, detail="signed, time-stamped" if record.signed.timestamp else "signed"
        )
