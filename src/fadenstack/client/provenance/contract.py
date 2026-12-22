"""The provenance contract, version 1 (`provenance/v1`): what an SDK exchanges with the server about content made with AI --
the receipts of generations, the signed records of placements, the placement reports, the policy and the anchors that check
the signatures.

The models keep the server's field names (snake_case). Records and receipts are signed as they are, so they are passed on
and written unchanged; a mark that holds a signed record still checks against its signature. A copy of the contract's JSON
Schemas is in this repository's `contracts/provenance/v1/`, and a test keeps these models and the schemas in step. Nothing
here carries content, a user, a prompt or a document name.

TypeScript: `@fadenstack/client` `provenance/contract.ts`.

A field TypeScript marks optional (`x?: T`) is `None` by default here; dump a model for the wire with
`model_dump(mode="json", exclude_none=True)` so that a field that was not set is left out, as TypeScript leaves it out.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

__all__ = [
    "COMPOSITE_WITH_TRAINED_ALGORITHMIC_MEDIA",
    "DEFAULT_EXEMPT_EDIT_KINDS",
    "DEFAULT_PROVENANCE_POLICY",
    "EDIT_KINDS",
    "MARKED_EDIT_KINDS",
    "MARK_LAYERS",
    "PLACEMENT_FAILURE",
    "PROVENANCE_CONTRACT",
    "REASON_CODES",
    "TRAINED_ALGORITHMIC_MEDIA",
    "Anchors",
    "DetectorInfo",
    "EditKind",
    "GenerationReceipt",
    "LayerOutcome",
    "LengthClass",
    "MarkLayer",
    "ModelInfo",
    "OnMissing",
    "PlacementReport",
    "ProvenancePolicy",
    "ProvenanceRecordPayload",
    "ReasonCode",
    "ReceiptKind",
    "RecordRequest",
    "SignedReceipt",
    "SignedRecord",
    "SystemInfo",
    "VerifyFinding",
    "VerifyRequest",
    "VerifyResult",
    "VerifyVerdict",
    "WatermarkApplied",
    "WatermarkStatus",
    "digital_source_type",
    "is_edit_kind",
    "is_reason_code",
    "placement_failure",
]

PROVENANCE_CONTRACT: Final = "provenance/v1"


class _Wire(BaseModel):
    """What the contract's JSON objects are: unknown fields are kept."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)


class EditKind(StrEnum):
    """What an edit did to the content it placed (12 §6.1). TypeScript: the string union `EditKind` (same values)."""

    GENERATED = "generated"
    REWRITTEN = "rewritten"
    SUMMARISED = "summarised"
    TRANSLATED = "translated"
    CORRECTED = "corrected"
    FORMATTED = "formatted"
    EXTRACTED = "extracted"


EDIT_KINDS: Final[tuple[EditKind, ...]] = tuple(EditKind)
"""What an edit did to the content it placed (12 §6.1)."""

MARKED_EDIT_KINDS: Final[tuple[EditKind, ...]] = (EditKind.GENERATED, EditKind.REWRITTEN, EditKind.SUMMARISED)
"""Marked by default: new content, and content a model changed in style, structure or meaning."""

DEFAULT_EXEMPT_EDIT_KINDS: Final[tuple[EditKind, ...]] = (
    EditKind.TRANSLATED,
    EditKind.CORRECTED,
    EditKind.FORMATTED,
    EditKind.EXTRACTED,
)
"""Exempt by default: translations, corrections, formatting and extracts (Art. 50 guidelines, paras 65 and 90)."""


class ReasonCode(StrEnum):
    """Why a layer was not applied. TypeScript: the string union `ReasonCode` (same values)."""

    SINK_CANNOT_CARRY = "sink-cannot-carry"
    STRIPPED_BY_HOST = "stripped-by-host"
    SHORT_TEXT = "short-text"
    EXEMPT_EDIT = "exempt-edit"
    NO_WATERMARK_REMOTE_MODEL = "no-watermark-remote-model"
    NO_WATERMARK_GREEDY = "no-watermark-greedy"
    RUNTIME_WITHOUT_WATERMARK = "runtime-without-watermark"
    SERVER_UNAVAILABLE = "server-unavailable"


REASON_CODES: Final[tuple[ReasonCode, ...]] = tuple(ReasonCode)
"""Why a layer was not applied."""


class MarkLayer(StrEnum):
    """The kinds of mark, in the order a placement applies them. TypeScript: the string union `MarkLayer` (same values)."""

    METADATA = "metadata"
    WATERMARK = "watermark"
    FINGERPRINT = "fingerprint"
    LABEL = "label"


MARK_LAYERS: Final[tuple[MarkLayer, ...]] = tuple(MarkLayer)
"""The kinds of mark, in the order a placement applies them."""


class LengthClass(StrEnum):
    """How long placed content is, as reported. TypeScript: the string union `LengthClass` (same values)."""

    SHORT = "short"
    MEDIUM = "medium"
    LONG = "long"


TRAINED_ALGORITHMIC_MEDIA: Final = "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia"
"""IPTC digital source type: content a model made."""

COMPOSITE_WITH_TRAINED_ALGORITHMIC_MEDIA: Final = (
    "http://cv.iptc.org/newscodes/digitalsourcetype/compositeWithTrainedAlgorithmicMedia"
)
"""IPTC digital source type: existing content a model changed."""


def digital_source_type(edit_kind: EditKind) -> str:
    """The IPTC source type an edit kind stands for: new content (`generated`), or content a model changed.
    TypeScript: `digitalSourceType`."""
    return TRAINED_ALGORITHMIC_MEDIA if edit_kind == EditKind.GENERATED else COMPOSITE_WITH_TRAINED_ALGORITHMIC_MEDIA


def is_edit_kind(value: object) -> bool:
    """Whether `value` is the name of an edit kind. TypeScript: `isEditKind` (a type guard; a text here is not the member)."""
    return isinstance(value, str) and value in EDIT_KINDS


def is_reason_code(value: object) -> bool:
    """Whether `value` is the name of a reason code. TypeScript: `isReasonCode` (a type guard; a text here is not the member)."""
    return isinstance(value, str) and value in REASON_CODES


class LayerOutcome(_Wire):
    """One layer of one mark: applied, or not and why."""

    layer: MarkLayer
    method: str
    """How: `c2pa`, `trustmark-Q`, `vllm-gumbel`, `html-attribute`, `front-matter`, ..."""
    applied: bool
    reason: ReasonCode | None = None
    verified: bool | None = None
    """For an applied layer: read back from the host after placing (true), or not readable there (false). Absent when nothing
    was read back to try (the server's record, a watermark)."""


class WatermarkApplied(StrEnum):
    """Whose watermark a generation carries, if any. TypeScript: the union of `WatermarkStatus.applied` (same values)."""

    MODEL = "model"
    ENGINE = "engine"
    UPSTREAM = "upstream"
    NONE = "none"


class WatermarkStatus(_Wire):
    """Whether a generation carries a watermark, whose, and if not, why."""

    applied: WatermarkApplied
    algorithm: str | None = None
    vendor: str | None = None
    """The remote provider whose own mark it is, for `upstream`."""
    reason: ReasonCode | None = None
    key_version: int | None = None
    """The watermark key's version, for a model's watermark."""
    context_width: int | None = None
    """The runtime's context width, for a model's watermark."""
    tokenizer: str | None = None
    """The model repository whose tokenizer generation used, for a model's watermark."""


class ModelInfo(_Wire):
    """The model that generated the content."""

    id: str
    version: str | None = None


class SystemInfo(_Wire):
    """The AI system that made or placed the content."""

    name: str
    version: str


class ReceiptKind(StrEnum):
    """What a generation made. TypeScript: the union of `GenerationReceipt.kind` (same values)."""

    TEXT = "text"
    IMAGE = "image"


class GenerationReceipt(_Wire):
    """One generation, signed by the server: a model wrote a text or made a picture."""

    contract: Literal["provenance/v1"] | None = None
    id: str
    kind: ReceiptKind
    model: ModelInfo
    created_at: str
    watermark: WatermarkStatus
    output_hash: str
    """HMAC-SHA-256 of the output, hex, with the hash key version below."""
    hash_key_version: int


class SignedReceipt(_Wire):
    """A receipt with its JWS and, where a time-stamp authority answered, its RFC 3161 token (base64 DER)."""

    receipt: GenerationReceipt
    signature: str
    timestamp: str | None = None


class ProvenanceRecordPayload(_Wire):
    """One placement of generated content as the server signs it (the contract's `ProvenanceRecord`): the payload of the
    record's JWS. `fadenstack.provenance` hands markers its own `ProvenanceRecord`, which carries this one signed."""

    contract: Literal["provenance/v1"] | None = None
    id: str
    digital_source_type: str
    edit_kind: EditKind
    system: SystemInfo
    provider: str
    """The organisation running the server."""
    model: ModelInfo | None = None
    created_at: str
    receipt_id: str | None = None
    media_type: str
    content_hash: str
    """HMAC-SHA-256 of the placed content, hex."""
    hash_key_version: int
    text_hash: str | None = None
    """For HTML and Markdown: HMAC-SHA-256 of the plain text a reader sees, under the same key version."""


class SignedRecord(_Wire):
    """A provenance record with its JWS and, where a time-stamp authority answered, its token."""

    record: ProvenanceRecordPayload
    signature: str
    timestamp: str | None = None


class RecordRequest(_Wire):
    """A placement to record and sign, by the content's hash only (`text_sha256`, `bytes_sha256`): never the content. The
    agent is the route's (`POST /v1/agents/{agent}/provenance/records`)."""

    content_sha256: str
    text_sha256: str | None = None
    """For HTML and Markdown: SHA-256 of the plain text a reader sees, normalised as `content_sha256` is
    (`fadenstack.provenance`'s `reader_text_sha256`), so the words someone copies out of the host find the record."""
    media_type: str
    edit_kind: EditKind
    receipt_id: str | None = None
    model: str | None = None


class PlacementReport(_Wire):
    """What an SDK reports after placing content: where, how much, which layers held. Never the content."""

    record_id: str | None = None
    """The signed record's id; absent (or null) for a placement without one: exempt content, a record the server could not
    sign, content a tool put in without `place()`."""
    tool: str
    sink_kind: str
    """`word.range`, `html.editor`, `nextcloud.file`, ..."""
    media_type: str
    edit_kind: EditKind
    length_class: LengthClass
    layers: list[LayerOutcome]
    written: bool | None = None
    """False only for an insert that failed after the record was signed: the server marks the record "not written". Left
    out otherwise (true, the default), so a server that does not know the field yet still takes the report."""
    failure: str | None = None
    """Only with `written` false: the error's name as a short code (`placement_failure`), never its message or content."""


PLACEMENT_FAILURE: Final = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
"""What a `failure` may be: a name of letters, digits and `_.:-`, at most 64 of them. Match with `fullmatch`."""

_FAILURE_ALLOWED: Final = re.compile(r"[A-Za-z0-9_.:-]")


def placement_failure(name: str | None) -> str:
    """An error's name as a placement's `failure`: every other character as `_` (each UTF-16 unit, as .NET counts them), cut
    to 64, `Error` when nothing is left. A name says what failed without anything of what was written. TypeScript:
    `placementFailure`."""
    units = "".join(c if _FAILURE_ALLOWED.fullmatch(c) else ("__" if ord(c) > 0xFFFF else "_") for c in (name or ""))
    return units[:64] or "Error"


class OnMissing(StrEnum):
    """What a placement does when a layer the content needs is not possible. TypeScript: the union of
    `ProvenancePolicy.on_missing` (same values)."""

    RECORD = "record"
    REFUSE = "refuse"


class ProvenancePolicy(_Wire):
    """The marking policy in an agent's profile. Local options may only tighten it. Immutable, as TypeScript freezes its
    default: a tighter policy is a new one (`policy.model_copy(update=...)`), so no host can change the default for every
    agent in the process."""

    model_config = ConfigDict(frozen=True)

    on_missing: OnMissing | None = None
    """What a placement does when a layer the content needs is not possible (the watermark, a carrier for the mark, the label):
    record it (default), or refuse. The signed record is not one of them: content it cannot be made for is refused either way
    (0.3.4)."""
    short_text_tokens: int | None = None
    """Text shorter than this (in tokens) needs no watermark; its other layers are still needed. (TypeScript's comment says
    "is exempt", but its pipeline, as this one, only drops the watermark for it.)"""
    exempt_edit_kinds: tuple[EditKind, ...] | None = None
    internal_technical: bool | None = None
    """The internal technical output switch (guidelines para 87), per agent."""
    visible_label: bool | None = None
    """Whether placements add a visible label too."""
    output_log: bool | None = None


DEFAULT_PROVENANCE_POLICY: Final = ProvenancePolicy(
    on_missing=OnMissing.RECORD,
    short_text_tokens=200,
    exempt_edit_kinds=tuple(DEFAULT_EXEMPT_EDIT_KINDS),
    internal_technical=False,
    visible_label=False,
    output_log=False,
)
"""The policy where the server says nothing: record, 200 tokens, translations, corrections, formats, extracts exempt.
Immutable, as in TypeScript."""


class DetectorInfo(_Wire):
    """The detection solution's identifier and what it checks."""

    id: str
    methods: list[str]


class Anchors(_Wire):
    """What anyone needs to check this installation's signatures offline (`GET /v1/provenance/anchors`)."""

    contract: Literal["provenance/v1"] | None = None
    signing_chains: list[str]
    """Every signing certificate chain this installation used, PEM."""
    trust_anchors: list[str]
    """The CA certificates those chains end in, PEM."""
    detector: DetectorInfo


class VerifyRequest(_Wire):
    """Content to check (`POST /v1/provenance/verify`): text or a file's bytes (base64). Nothing submitted is kept."""

    text: str | None = None
    file: str | None = None
    media_type: str | None = None
    signed: bool | None = None
    """Return the result signed, to download."""


class VerifyFinding(_Wire):
    """What one detection mechanism found."""

    layer: MarkLayer
    method: str
    found: bool
    detail: str
    record_id: str | None = None
    receipt_id: str | None = None
    score: float | None = None
    """The mechanism's own measure, e.g. a p-value."""


class VerifyVerdict(StrEnum):
    """What a detection found. TypeScript: the union of `VerifyResult.verdict` (same values)."""

    AI_GENERATED = "ai-generated"
    NO_MARK_FOUND = "no-mark-found"
    INCONCLUSIVE = "inconclusive"


class VerifyResult(_Wire):
    """A detection result: the verdict, the layers it rests on, signed on request."""

    contract: Literal["provenance/v1"] | None = None
    verdict: VerifyVerdict
    findings: list[VerifyFinding]
    content_hash: str
    """SHA-256 of what was submitted, hex."""
    detector: str
    checked_at: str
    signature: str | None = None
