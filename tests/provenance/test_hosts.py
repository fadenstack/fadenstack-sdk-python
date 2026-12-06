"""The integration levels, pictures, the optional layers and a marker that fails, through whole agents on the fake gateway.
TypeScript: `@fadenstack/provenance` `hosts.test.ts`.

Not yet ported: none.
Not portable: none.
"""

from __future__ import annotations

import base64
import dataclasses
from collections.abc import Mapping
from typing import cast

from fadenstack.agents import AgentTool, ToolCallContext, ToolOutput, define_tool
from fadenstack.client import EditKind, JsonSchema, LayerOutcome, MarkLayer, ProvenancePolicy, ReasonCode, ToolClass
from fadenstack.client.provenance import OnMissing
from fadenstack.client.provenance.contract import WatermarkApplied, WatermarkStatus
from fadenstack.provenance import (
    FoundMark,
    KeyValueSink,
    MarkableContent,
    MarkOutcome,
    MissingLayer,
    PlacedContent,
    Placement,
    PlaceRequest,
    ProvenanceEntryTypes,
    ProvenanceReader,
    ProvenanceRecord,
    SinkInfo,
    UnicodeTextMarker,
    provenance_of,
)
from fadenstack.testing import FakeProvenanceOptions

from .helpers import LONG, Run, marked_picture, run


async def _run(
    tools: list[AgentTool],
    tool: str,
    args: dict[str, object],
    *,
    provenance: FakeProvenanceOptions | None = None,
    policy: ProvenancePolicy | None = None,
    module: dict[str, object] | None = None,
) -> Run:
    """The TypeScript `run(tools, { tool, args }, { gateway: { provenance }, agent: { provenancePolicy }, module })`."""
    return await run(tools, tool, args, provenance=provenance, policy=policy, module=module)


def _placing(sink: SinkInfo, request: Mapping[str, object], seen: list[Placement[object]], kept: dict[str, object]) -> AgentTool:
    """A tool that places its `text` (or a picture) into `sink` and keeps the placement."""

    async def place(args: dict[str, object], context: ToolCallContext) -> str:
        base = PlaceRequest(content=cast("str", args["text"]), media_type="text/plain", sink=sink)

        def insert(marked: MarkableContent) -> None:
            kept["content"] = marked.content

        seen.append(await provenance_of(context).place(dataclasses.replace(base, **dict(request)), insert))
        return "ok"

    return define_tool(
        name="place_it",
        tool_class=ToolClass.WRITE,
        parameters=JsonSchema(type="object", properties={"text": JsonSchema(type="string")}, required=["text"]),
        output=ToolOutput(
            argument="text", media_type=cast("str", request.get("media_type", "text/plain")), edit=EditKind.GENERATED
        ),
        run=place,
    )


def _layer(layer: MarkLayer, method: str, *, applied: bool, **more: object) -> LayerOutcome:
    return LayerOutcome.model_validate({"layer": layer, "method": method, "applied": applied, **more})


async def test_integration_level_0_a_sink_that_carries_nothing_still_gets_a_record_free_text_needs_only_the_watermark() -> None:
    seen: list[Placement[object]] = []
    terminal = SinkInfo(kind="terminal", carries=[])
    r = await _run(
        [_placing(terminal, {}, seen, {})],
        "place_it",
        {"text": LONG},
        provenance=FakeProvenanceOptions(
            receipts=True, watermark=WatermarkStatus(applied=WatermarkApplied.MODEL, algorithm="gumbel")
        ),
    )
    await r.session.send("Print it.")
    assert seen[0].signed is True
    assert list(seen[0].missing) == []
    assert list(seen[0].layers) == [
        _layer(MarkLayer.METADATA, "signed-record", applied=True),
        _layer(MarkLayer.METADATA, "host", applied=False, reason=ReasonCode.SINK_CANNOT_CARRY),
        _layer(MarkLayer.WATERMARK, "vllm-gumbel", applied=True),
    ]
    assert len(r.gateway.provenance_records) == 1


async def test_integration_level_1_a_field_in_a_crm_keeps_the_records_id_and_it_reads_back() -> None:
    notes: dict[str, dict[str, str]] = {"note-7": {}}

    class CrmField:
        def write(self, key: str, value: str) -> None:
            notes["note-7"][key] = value

        def read(self, key: str) -> str | None:
            return notes["note-7"].get(key)

    crm_field: KeyValueSink = CrmField()
    seen: list[Placement[object]] = []
    kept: dict[str, object] = {}
    sink = SinkInfo(kind="crm.note", container=True, carries=["key-value"], key_value=crm_field)
    r = await _run([_placing(sink, {}, seen, kept)], "place_it", {"text": LONG})
    await r.session.send("Add the note.")
    assert kept["content"] == LONG  # the text itself is not changed
    assert notes["note-7"] == {"ai-generated": "true", "ai-record-id": seen[0].record_id}
    assert _layer(MarkLayer.METADATA, "key-value", applied=True, verified=True) in seen[0].layers
    assert ProvenanceReader().from_key_value(notes["note-7"]["ai-record-id"])[0].record_id == seen[0].record_id


async def test_integration_level_3_a_marker_of_the_integrators_own_for_a_host_nothing_else_fits() -> None:
    annotations: list[str] = []

    class CadMarker:
        name = "cad-annotation"
        layer = MarkLayer.METADATA

        def supports(self, sink: SinkInfo, media_type: str) -> bool:
            return "cad-annotation" in sink.carries

        def attach(self, placed: PlacedContent, record: ProvenanceRecord) -> MarkOutcome:
            annotations.append(f"AI:{record.id}")
            return MarkOutcome(applied=True, method="cad-annotation", verified=False)

    seen: list[Placement[object]] = []
    sink = SinkInfo(kind="cad.drawing", container=True, carries=["cad-annotation"])
    r = await _run([_placing(sink, {}, seen, {})], "place_it", {"text": LONG}, module={"markers": [CadMarker()]})
    await r.session.send("Annotate.")
    assert annotations == [f"AI:{seen[0].record_id}"]
    assert _layer(MarkLayer.METADATA, "cad-annotation", applied=True, verified=False) in seen[0].layers


_SLIDE = SinkInfo(kind="slide", carries=[])


async def test_pictures_are_placed_as_the_same_bytes_checked_for_their_c2pa_and_signed_by_their_own_receipt() -> None:
    seen: list[Placement[object]] = []
    kept: dict[str, object] = {}
    data = marked_picture()

    async def add_image(args: dict[str, object], context: ToolCallContext) -> str:
        def insert(m: MarkableContent) -> None:
            kept["content"] = m.content

        request = PlaceRequest(content=data, media_type="image/png", sink=_SLIDE, receipt_id="picture-receipt-1")
        seen.append(await provenance_of(context).place(request, insert))
        return "ok"

    tool = define_tool(name="add_image", tool_class=ToolClass.WRITE, run=add_image)
    r = await _run([tool], "add_image", {})
    await r.session.send("Add the picture.")
    assert kept["content"] == data
    request_sent = r.gateway.provenance_records[0].request
    assert request_sent["media_type"] == "image/png"
    assert request_sent["receipt_id"] == "picture-receipt-1"
    assert request_sent.get("model") is None  # the agent's model writes its text, not its pictures
    assert list(seen[0].layers) == [
        _layer(MarkLayer.METADATA, "signed-record", applied=True),
        _layer(MarkLayer.METADATA, "c2pa", applied=True, verified=False),
        _layer(MarkLayer.WATERMARK, "trustmark", applied=True),
    ]
    assert list(seen[0].missing) == []


async def test_pictures_that_lost_their_c2pa_are_recorded_as_stripped_by_the_host_and_refused_with_refuse() -> None:
    def tool(seen: list[Placement[object]]) -> AgentTool:
        async def add_image(args: dict[str, object], context: ToolCallContext) -> str:
            request = PlaceRequest(content=marked_picture(False, False), media_type="image/png", sink=_SLIDE)
            seen.append(await provenance_of(context).place(request, lambda _marked: None))
            return "ok"

        return define_tool(name="add_image", tool_class=ToolClass.WRITE, run=add_image)

    seen: list[Placement[object]] = []
    recorded = await _run([tool(seen)], "add_image", {})
    await recorded.session.send("Add it.")
    assert list(seen[0].missing) == [
        MissingLayer(MarkLayer.METADATA, "c2pa", ReasonCode.STRIPPED_BY_HOST),
        MissingLayer(MarkLayer.WATERMARK, "trustmark", None),
    ]
    refused = await _run([tool([])], "add_image", {}, policy=ProvenancePolicy(on_missing=OnMissing.REFUSE))
    await refused.session.send("Add it.")
    assert refused.tool_result() == (
        "Error: Not written: this agent only places content it can mark as AI-generated, and here "
        "the picture lost its signed metadata before it was placed; the picture carries no watermark of this installation."
    )


async def test_pictures_can_come_as_a_data_url() -> None:
    seen: list[Placement[object]] = []
    url = f"data:image/png;base64,{base64.b64encode(marked_picture()).decode('ascii')}"
    r = await _run([_placing(_SLIDE, {"media_type": "image/png", "content": url}, seen, {})], "place_it", {"text": "x"})
    await r.session.send("Add it.")
    assert _layer(MarkLayer.METADATA, "c2pa", applied=True, verified=False) in seen[0].layers


class _NoField:
    def write(self, key: str, value: str) -> None:
        return None

    def read(self, key: str) -> str | None:
        return None


async def test_optional_layers_adds_the_visible_label_while_the_policy_asks_for_one_in_the_users_language() -> None:
    seen: list[Placement[object]] = []
    kept: dict[str, object] = {}
    sink = SinkInfo(kind="crm.note", carries=["key-value"], key_value=_NoField())
    r = await _run([_placing(sink, {}, seen, kept)], "place_it", {"text": LONG}, policy=ProvenancePolicy(visible_label=True))
    await r.session.send("Add the note.")
    assert str(kept["content"]) == f"AI-generated\n\n{LONG}"
    assert _layer(MarkLayer.LABEL, "visible-label", applied=True, verified=False) in seen[0].layers


async def test_optional_layers_writes_invisible_text_marks_only_where_the_integrator_adds_the_marker() -> None:
    seen: list[Placement[object]] = []
    kept: dict[str, object] = {}
    sink = SinkInfo(kind="chat.message", carries=["unicode-text"], read_back=lambda: str(kept["content"]))
    r = await _run([_placing(sink, {}, seen, kept)], "place_it", {"text": LONG}, module={"markers": [UnicodeTextMarker()]})
    await r.session.send("Post it.")
    assert ProvenanceReader().from_text(str(kept["content"])) == [FoundMark("unicode-text", seen[0].record_id)]
    assert _layer(MarkLayer.METADATA, "unicode-text", applied=True, verified=True) in seen[0].layers
    without = await _run([_placing(sink, {}, [], kept)], "place_it", {"text": LONG})
    await without.session.send("Post it.")
    assert kept["content"] == LONG


async def test_a_marker_that_fails_is_recorded_and_the_content_is_placed_in_development_too() -> None:
    class Broken:
        name = "broken"
        layer = MarkLayer.METADATA

        def supports(self, sink: SinkInfo, media_type: str) -> bool:
            return True

        def attach(self, placed: PlacedContent, record: ProvenanceRecord) -> MarkOutcome:
            raise RuntimeError("the host's API is down")

    for development in (False, True):
        seen: list[Placement[object]] = []
        r = await _run(
            [_placing(SinkInfo(kind="crm.note", carries=[]), {}, seen, {})],
            "place_it",
            {"text": LONG},
            module={"markers": [Broken()], "development": development},
        )
        await r.session.send("Go")
        assert r.tool_result() == "ok"
        assert _layer(MarkLayer.METADATA, "broken", applied=False) in seen[0].layers
        layers = cast("list[dict[str, object]]", r.entries(ProvenanceEntryTypes.PLACED)[0].data["layers"])
        assert any(
            layer["method"] == "broken" and layer["applied"] is False and layer["detail"] == "failed: RuntimeError"
            for layer in layers
        )
        assert len(r.gateway.placements) == 1
