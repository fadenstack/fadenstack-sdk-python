"""The sidecar marker. TypeScript: `@fadenstack/provenance` `markers/sidecar.ts`.

PARITY: a sidecar sink whose `file_name` is empty or has a folder in it is a bad value: `ValueError` (TypeScript throws a
`TypeError`; PORTING.md section 5). The message is the same. The signed record is written as the server sent it
(`model_dump(mode="json", exclude_unset=True)`), as TypeScript writes the object it got.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any, Final, cast

from fadenstack.client import PROVENANCE_CONTRACT, MarkLayer, ReasonCode
from fadenstack.provenance.content import settle
from fadenstack.provenance.types import Carriers, MarkOutcome, PlacedContent, ProvenanceRecord, SinkInfo

__all__ = ["SidecarMarker", "sidecar_document", "sidecar_name"]


def sidecar_name(file_name: str) -> str:
    """The sidecar of `file_name`: `<file_name>.provenance.json`."""
    return f"{file_name}.provenance.json"


def sidecar_document(record: ProvenanceRecord) -> dict[str, Any]:
    """What a sidecar file holds, as compact JSON: the contract, the signed record as the server signed it (`record`, `signature`,
    `timestamp`), and the integrator's facts where there are any. The .NET SDK writes the same."""
    document: dict[str, Any] = {
        "contract": PROVENANCE_CONTRACT,
        "record": record.signed.record.model_dump(mode="json", exclude_unset=True),
        "signature": record.signed.signature,
    }
    if record.signed.timestamp:
        document["timestamp"] = record.signed.timestamp
    if len(record.extensions) > 0:
        document["facts"] = dict(record.extensions)
    return document


_FOLDER_MARKS: Final = ("\\", "/")


class SidecarMarker:
    """For files the agent writes where nothing else fits (a text file, a format with no metadata of its own): the signed record
    in `<file>.provenance.json` beside the file (`sidecar_document`), written after the file and read back where the sink can be
    read. The sidecar holds no content and no name but its own."""

    name: str = "sidecar"
    layer: MarkLayer = MarkLayer.METADATA
    carrier: bool = True

    def supports(self, sink: SinkInfo, media_type: str) -> bool:
        return Carriers.SIDECAR in sink.carries and sink.sidecar is not None

    async def attach(self, placed: PlacedContent, record: ProvenanceRecord) -> MarkOutcome:
        sink = placed.sink.sidecar
        if sink is None:
            raise TypeError("The sink has no sidecar.")
        if not sink.file_name or any(mark in sink.file_name for mark in _FOLDER_MARKS):
            raise ValueError("A sidecar's fileName is a file's name, without a folder.")
        name = sidecar_name(sink.file_name)
        await settle(sink.write(name, json.dumps(sidecar_document(record), separators=(",", ":"), ensure_ascii=False)))
        read: Callable[[str], str | Awaitable[str | None] | None] | None = getattr(sink, "read", None)
        if read is None:
            return MarkOutcome(applied=True, method=self.name, verified=False, detail="not read back")
        back = await settle(read(name))
        try:
            document = json.loads(back) if back else None
            held = cast("dict[str, Any]", document).get("record") if isinstance(document, dict) else None
            if isinstance(held, dict) and cast("dict[str, Any]", held).get("id") == record.id:
                return MarkOutcome(applied=True, method=self.name, verified=True)
        except ValueError:
            pass  # not JSON any more: the host changed it
        return MarkOutcome(applied=False, method=self.name, reason=ReasonCode.STRIPPED_BY_HOST)
