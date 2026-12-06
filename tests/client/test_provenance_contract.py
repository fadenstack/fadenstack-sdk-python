"""The provenance/v1 contract: the models and the schemas this repository keeps stay in step, and text is hashed as the server
does. TypeScript: `test/provenanceContract.test.ts`.

TypeScript checks the fields of its types at compile time (`FieldMap`, `Members`); here the models' own fields are read
(`model_fields`, `is_required()`) and the members of each `StrEnum`.
"""

import json
from enum import StrEnum
from pathlib import Path
from typing import cast

import pytest
from pydantic import BaseModel

from fadenstack.client.provenance.contract import (
    DEFAULT_PROVENANCE_POLICY,
    EDIT_KINDS,
    MARK_LAYERS,
    PLACEMENT_FAILURE,
    REASON_CODES,
    Anchors,
    DetectorInfo,
    EditKind,
    GenerationReceipt,
    LayerOutcome,
    LengthClass,
    MarkLayer,
    ModelInfo,
    OnMissing,
    PlacementReport,
    ProvenancePolicy,
    ProvenanceRecordPayload,
    ReasonCode,
    ReceiptKind,
    RecordRequest,
    SignedReceipt,
    SignedRecord,
    SystemInfo,
    VerifyFinding,
    VerifyRequest,
    VerifyResult,
    VerifyVerdict,
    WatermarkApplied,
    WatermarkStatus,
    digital_source_type,
    placement_failure,
)
from fadenstack.client.provenance.hash import bytes_sha256, normalize_text, text_sha256

from .json_schema import CONTRACT_DIR, Schema, contract_schema, contract_schema_names, validate

# The schemas the SDK's models mirror; `omitted` are fields the SDK leaves out on purpose.
MIRRORED: list[tuple[str, type[BaseModel], list[str]]] = [
    ("layer-outcome", LayerOutcome, []),
    ("watermark-status", WatermarkStatus, []),
    ("generation-receipt", GenerationReceipt, []),
    ("signed-receipt", SignedReceipt, []),
    ("provenance-record", ProvenanceRecordPayload, []),
    ("signed-record", SignedRecord, []),
    # The agent is the route's: /v1/agents/{agent}/provenance/records.
    ("record-request", RecordRequest, ["agent"]),
    ("placement-report", PlacementReport, []),
    ("provenance-policy", ProvenancePolicy, []),
    ("detector-info", DetectorInfo, []),
    ("anchors", Anchors, []),
    ("verify-request", VerifyRequest, []),
    ("verify-finding", VerifyFinding, []),
    ("verify-result", VerifyResult, []),
]

# Schemas of the server's internal routes (gateway and engine), which no SDK sends or reads.
INTERNAL = [
    "capabilities",
    "engine-info",
    "error-detail",
    "image-mark-request",
    "image-mark-result",
    "not-written-records",
    "placement-request",
    "receipt-request",
]


def fields_of(schema: Schema) -> tuple[list[str], list[str]]:
    return sorted(schema.get("required", [])), sorted(schema.get("properties", {}))


def expect_fields(schema: Schema, model: type[BaseModel], omitted: list[str] | None = None) -> None:
    omitted = omitted or []
    required, properties = fields_of(schema)
    own_required = sorted(name for name, f in model.model_fields.items() if f.is_required())
    assert own_required == [k for k in required if k not in omitted]
    assert sorted([*model.model_fields, *omitted]) == properties


def enum_of(schema: Schema, *path: str) -> list[object]:
    """The values an enum keyword allows at `property`, through `anyOf` and local `$ref`s."""
    node: Schema | None = schema
    for key in path:
        node = (node or {}).get("properties", {}).get(key) or (node or {}).get("items")

    def values(n: Schema | None) -> list[object]:
        if not n:
            return []
        if "$ref" in n:
            return values(schema.get("$defs", {}).get(n["$ref"].replace("#/$defs/", "")))
        if "items" in n:
            return values(n["items"])
        if "anyOf" in n:
            return [v for option in n["anyOf"] for v in values(option)]
        return list(n.get("enum", []))

    return sorted(values(node), key=str)


def sorted_values(values: type[StrEnum] | tuple[StrEnum, ...]) -> list[object]:
    return sorted((m.value for m in values), key=str)


def test_mirrors_each_schema_the_sdk_uses_field_by_field_and_names_the_others() -> None:
    for schema, model, omitted in MIRRORED:
        expect_fields(contract_schema(schema), model, omitted)
    assert sorted([*(m[0] for m in MIRRORED), *INTERNAL]) == contract_schema_names()


def test_mirrors_the_nested_objects_too() -> None:
    record = contract_schema("provenance-record")
    expect_fields(record["$defs"]["ModelInfo"], ModelInfo)
    expect_fields(record["$defs"]["SystemInfo"], SystemInfo)
    expect_fields(contract_schema("generation-receipt")["$defs"]["WatermarkStatus"], WatermarkStatus)


def test_has_the_schemas_edit_kinds_reason_codes_layers_and_other_values() -> None:
    assert enum_of(contract_schema("record-request"), "edit_kind") == sorted_values(EDIT_KINDS)
    assert enum_of(contract_schema("provenance-policy"), "exempt_edit_kinds") == sorted_values(EDIT_KINDS)
    assert enum_of(contract_schema("layer-outcome"), "reason") == sorted_values(REASON_CODES)
    assert enum_of(contract_schema("layer-outcome"), "layer") == sorted_values(MARK_LAYERS)
    assert enum_of(contract_schema("verify-finding"), "layer") == sorted_values(MARK_LAYERS)
    assert enum_of(contract_schema("watermark-status"), "applied") == sorted_values(WatermarkApplied)
    assert enum_of(contract_schema("generation-receipt"), "kind") == sorted_values(ReceiptKind)
    assert enum_of(contract_schema("placement-report"), "length_class") == sorted_values(LengthClass)
    assert enum_of(contract_schema("provenance-policy"), "on_missing") == sorted_values(OnMissing)
    assert enum_of(contract_schema("verify-result"), "verdict") == sorted_values(VerifyVerdict)


def test_reports_a_placement_as_written_by_default_and_a_failure_only_as_a_short_code() -> None:
    properties = contract_schema("placement-report")["properties"]
    assert properties["written"]["type"] == "boolean"
    assert properties["written"]["default"] is True
    assert properties["failure"]["anyOf"][0]["type"] == "string"
    assert properties["failure"]["anyOf"][0]["pattern"] == PLACEMENT_FAILURE.pattern


def test_gives_generated_content_its_own_source_type_and_every_other_kind_the_composite_one() -> None:
    assert digital_source_type(EditKind.GENERATED) == "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia"
    for kind in (k for k in EDIT_KINDS if k != EditKind.GENERATED):
        assert digital_source_type(kind) == "http://cv.iptc.org/newscodes/digitalsourcetype/compositeWithTrainedAlgorithmicMedia"


def _vectors(path: Path) -> list[dict[str, str]]:
    return cast("list[dict[str, str]]", json.loads(path.read_text(encoding="utf-8")))


VECTORS = _vectors(CONTRACT_DIR / "text-hash-vectors.json")
# Made with the server's own implementation: the white space Python's \s and JavaScript's \s count differently.
EDGES = _vectors(Path(__file__).parent / "fixtures" / "text-hash-edge-vectors.json")


@pytest.mark.parametrize("vector", [pytest.param(v, id=json.dumps(v["input"])) for v in [*VECTORS, *EDGES]])
async def test_hashes_the_input_as_the_server_does(vector: dict[str, str]) -> None:
    assert normalize_text(vector["input"]) == vector["normalized"]
    assert await text_sha256(vector["input"]) == vector["sha256"]


async def test_hashes_bytes_as_they_are() -> None:
    assert await bytes_sha256(b"") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert await bytes_sha256(b"abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


# Added for the port: the models write what the schemas accept (TypeScript checks it through `FakeGateway`).
def test_the_models_write_what_the_schemas_accept() -> None:
    receipt = {
        "id": "r-1",
        "kind": "text",
        "model": {"id": "m"},
        "created_at": "2026-12-06T10:00:00Z",
        "watermark": {"applied": "none", "reason": "no-watermark-greedy"},
        "output_hash": "ab",
        "hash_key_version": 1,
    }
    signed = SignedReceipt.model_validate({"receipt": receipt, "signature": "a.b.c"})
    assert validate(contract_schema("signed-receipt"), signed.model_dump(mode="json", exclude_none=True)) == []
    assert validate(contract_schema("provenance-policy"), DEFAULT_PROVENANCE_POLICY.model_dump(mode="json")) == []
    report = PlacementReport(
        tool="t",
        sink_kind="html.editor",
        media_type="text/html",
        edit_kind=EditKind.GENERATED,
        length_class=LengthClass.MEDIUM,
        layers=[
            LayerOutcome(layer=MarkLayer.WATERMARK, method="none", applied=False, reason=ReasonCode.RUNTIME_WITHOUT_WATERMARK)
        ],
    )
    assert validate(contract_schema("placement-report"), report.model_dump(mode="json", exclude_none=True)) == []
    assert validate(contract_schema("signed-receipt"), {"receipt": receipt}) == ["$: 'signature' is required"]


def test_a_placement_failure_is_a_short_code() -> None:
    assert placement_failure("TypeError") == "TypeError"
    assert placement_failure("a b/c") == "a_b_c"
    assert placement_failure("x\U0001f600") == "x__"  # each UTF-16 unit, as .NET counts them
    assert placement_failure("a" * 70) == "a" * 64
    assert placement_failure("") == "Error"
    assert placement_failure(None) == "Error"
    assert PLACEMENT_FAILURE.fullmatch(placement_failure("x\U0001f600"))
