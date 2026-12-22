"""Marks AI-generated content where agents place it, and reads the marks back. TypeScript: `@fadenstack/provenance`. .NET:
`Fadenstack.Provenance`.

The package exports what the TypeScript package's `index.ts` exports, under the Python names (PORTING.md section 3). Where
TypeScript does what a browser does (IndexedDB, WebCrypto), the device's key and records are the .NET SDK's files, so a Python
app and a .NET app on one device share them (see `fadenstack.provenance.device_signer` and `local_backend`).
"""

from __future__ import annotations

from fadenstack.provenance.backend import (
    MemoryBackend,
    ServerBackend,
)
from fadenstack.provenance.content import (
    is_code,
    is_label,
    is_record_id,
    tokens_of,
)
from fadenstack.provenance.device_signer import (
    DeviceSigner,
    canonical_json,
)
from fadenstack.provenance.edit_kind import (
    edit_similarity,
    similarity_classifier,
    suggest_edit_kind,
)
from fadenstack.provenance.kept_policies import (
    FileKeptPolicies,
    KeptPolicies,
    MemoryKeptPolicies,
    policy_server_key,
)
from fadenstack.provenance.local_backend import (
    AUTHORITY_TIME,
    DEFAULT_TIMESTAMP_AUTHORITY,
    DEVICE_CLOCK_TIME,
    KeptRecord,
    LocalProvenanceBackend,
    LocalProvenanceContext,
    LocalProvenanceOptions,
)
from fadenstack.provenance.markers.html_attribute import (
    AI_GENERATED_ATTRIBUTE,
    HtmlAttributeMarker,
    html_record_ids,
    wrap_html,
)
from fadenstack.provenance.markers.html_nesting import (
    MODEL_EDITOR_SELECTORS,
    keeps_own_model,
    record_text,
    record_text_sha256,
    split_marks_at,
    split_marks_in_html,
    unnest_marks,
)
from fadenstack.provenance.markers.http_header import (
    AI_GENERATED_HEADER,
    HttpHeaderMarker,
)
from fadenstack.provenance.markers.image_guard import (
    ImageMarks,
    ImageProvenanceGuard,
    inspect_image,
)
from fadenstack.provenance.markers.key_value import (
    KEY_VALUE_KEYS,
    KeyValueMarker,
)
from fadenstack.provenance.markers.markdown_front_matter import (
    FRONT_MATTER_KEYS,
    MarkdownFrontMatterMarker,
    front_matter_mark,
    with_front_matter,
)
from fadenstack.provenance.markers.server_signed import (
    SIGNED_RECORD_METHOD,
    ServerSignedMarker,
)
from fadenstack.provenance.markers.sidecar import (
    SidecarMarker,
    sidecar_document,
    sidecar_name,
)
from fadenstack.provenance.markers.unicode_text import (
    UnicodeTextMarker,
    invisible_mark,
    invisible_record_ids,
)
from fadenstack.provenance.markers.visible_label import (
    AI_LABEL_ATTRIBUTE,
    VisibleLabelMarker,
)
from fadenstack.provenance.markers.watermark_status import (
    WatermarkStatus,
    watermark_of,
)
from fadenstack.provenance.module import (
    PROVENANCE,
    PROVENANCE_MODULE,
    Provenance,
    built_in_markers,
    provenance_module,
    provenance_of,
)
from fadenstack.provenance.office import (
    OfficeAnchorSpan,
    OfficeAnchorSplit,
    OfficeMarks,
    OfficeRecord,
    OfficeSpan,
    is_office_anchor,
    office_anchor_base,
    office_anchor_name,
    office_anchor_part,
    office_custom_xml_part,
    office_document_property_value,
    office_record_of_anchor,
    office_record_spans,
    office_shape_records,
    office_shape_records_after_write,
    read_office_custom_xml_part,
    split_office_anchors,
)
from fadenstack.provenance.personal_data import (
    PersonalDataFinding,
    find_personal_data,
)
from fadenstack.provenance.pipeline import (
    Insert,
    ProvenanceEntryTypes,
    ProvenanceRefusedError,
    ProvenanceUnmarkedError,
    refusal_message,
)
from fadenstack.provenance.policy import (
    tighten_policy,
)
from fadenstack.provenance.reader import (
    FoundMark,
    ProvenanceReader,
)
from fadenstack.provenance.reader_text import (
    decode_html_entities,
    has_reader_text,
    html_text,
    markdown_text,
    reader_text,
    reader_text_sha256,
)
from fadenstack.provenance.rfc3161 import (
    Rfc3161,
)
from fadenstack.provenance.strings import (
    MarkStrings,
    built_in_mark_strings,
    mark_strings_for,
)
from fadenstack.provenance.test_kit import (
    FIXTURE,
    MarkerCheckResult,
    MemorySink,
    WrittenMarks,
    check_marker,
    memory_sink,
)
from fadenstack.provenance.timestamp_roots import (
    DIGICERT_TIMESTAMP_ROOTS,
)
from fadenstack.provenance.titles import (
    MarkStringsOption,
)
from fadenstack.provenance.types import (
    Carriers,
    ContentMarker,
    EditClassification,
    EditClassifier,
    EditDecision,
    EndpointLayer,
    EnrichmentContext,
    ExemptReason,
    ExtensionValue,
    HttpHeaderSink,
    KeyValueSink,
    MarkableContent,
    MarkOutcome,
    MissingLayer,
    ObservedPlacement,
    PlacedContent,
    Placement,
    PlacementObserver,
    PlaceRequest,
    ProvenanceBackend,
    ProvenanceRecord,
    RecordEnricher,
    SidecarSink,
    SinkInfo,
    with_host_value,
)

__all__ = [
    "AI_GENERATED_ATTRIBUTE",
    "AI_GENERATED_HEADER",
    "AI_LABEL_ATTRIBUTE",
    "AUTHORITY_TIME",
    "DEFAULT_TIMESTAMP_AUTHORITY",
    "DEVICE_CLOCK_TIME",
    "DIGICERT_TIMESTAMP_ROOTS",
    "FIXTURE",
    "FRONT_MATTER_KEYS",
    "KEY_VALUE_KEYS",
    "MODEL_EDITOR_SELECTORS",
    "PROVENANCE",
    "PROVENANCE_MODULE",
    "SIGNED_RECORD_METHOD",
    "Carriers",
    "ContentMarker",
    "DeviceSigner",
    "EditClassification",
    "EditClassifier",
    "EditDecision",
    "EndpointLayer",
    "EnrichmentContext",
    "ExemptReason",
    "ExtensionValue",
    "FileKeptPolicies",
    "FoundMark",
    "HtmlAttributeMarker",
    "HttpHeaderMarker",
    "HttpHeaderSink",
    "ImageMarks",
    "ImageProvenanceGuard",
    "Insert",
    "KeptPolicies",
    "KeptRecord",
    "KeyValueMarker",
    "KeyValueSink",
    "LocalProvenanceBackend",
    "LocalProvenanceContext",
    "LocalProvenanceOptions",
    "MarkOutcome",
    "MarkStrings",
    "MarkStringsOption",
    "MarkableContent",
    "MarkdownFrontMatterMarker",
    "MarkerCheckResult",
    "MemoryBackend",
    "MemoryKeptPolicies",
    "MemorySink",
    "MissingLayer",
    "ObservedPlacement",
    "OfficeAnchorSpan",
    "OfficeAnchorSplit",
    "OfficeMarks",
    "OfficeRecord",
    "OfficeSpan",
    "PersonalDataFinding",
    "PlaceRequest",
    "PlacedContent",
    "Placement",
    "PlacementObserver",
    "Provenance",
    "ProvenanceBackend",
    "ProvenanceEntryTypes",
    "ProvenanceReader",
    "ProvenanceRecord",
    "ProvenanceRefusedError",
    "ProvenanceUnmarkedError",
    "RecordEnricher",
    "Rfc3161",
    "ServerBackend",
    "ServerSignedMarker",
    "SidecarMarker",
    "SidecarSink",
    "SinkInfo",
    "UnicodeTextMarker",
    "VisibleLabelMarker",
    "WatermarkStatus",
    "WrittenMarks",
    "built_in_mark_strings",
    "built_in_markers",
    "canonical_json",
    "check_marker",
    "decode_html_entities",
    "edit_similarity",
    "find_personal_data",
    "front_matter_mark",
    "has_reader_text",
    "html_record_ids",
    "html_text",
    "inspect_image",
    "invisible_mark",
    "invisible_record_ids",
    "is_code",
    "is_label",
    "is_office_anchor",
    "is_record_id",
    "keeps_own_model",
    "mark_strings_for",
    "markdown_text",
    "memory_sink",
    "office_anchor_base",
    "office_anchor_name",
    "office_anchor_part",
    "office_custom_xml_part",
    "office_document_property_value",
    "office_record_of_anchor",
    "office_record_spans",
    "office_shape_records",
    "office_shape_records_after_write",
    "policy_server_key",
    "provenance_module",
    "provenance_of",
    "read_office_custom_xml_part",
    "reader_text",
    "reader_text_sha256",
    "record_text",
    "record_text_sha256",
    "refusal_message",
    "sidecar_document",
    "sidecar_name",
    "similarity_classifier",
    "split_marks_at",
    "split_marks_in_html",
    "split_office_anchors",
    "suggest_edit_kind",
    "tighten_policy",
    "tokens_of",
    "unnest_marks",
    "watermark_of",
    "with_front_matter",
    "with_host_value",
    "wrap_html",
]
