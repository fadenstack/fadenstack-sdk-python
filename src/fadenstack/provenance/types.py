"""The types the provenance module and its markers share: sinks, markable and placed content, the record a placement's marks come
from, outcomes, placements, classifiers, enrichers, observers and the backend. TypeScript: `@fadenstack/provenance` `types.ts`.

Python adaptations: no `signal` parameter anywhere (Python cancels the task, PORTING.md section 5); a method TypeScript lets
return a value or a promise (`write`, `read`, `prepare`, `attach`, `read_back`, `classify`, `enrich`, `observe`) may return a
value or an awaitable here, and the module awaits what is awaitable; `ContentMarker.prepare` and `ContentMarker.attach` are
optional, as in TypeScript, so they are protocols of their own (`PreparingMarker`, `AttachingMarker`) that a marker may also
satisfy; `ProvenanceBackend.policy` returns a `ProvenancePolicy` with every field set (TypeScript: `Required<ProvenancePolicy>`).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Generic, Protocol, TypeAlias, TypeVar, runtime_checkable

from fadenstack.agents.approvals import js_trim
from fadenstack.client import (
    EditKind,
    EndpointMarking,
    EndpointWatermarkStatus,
    LayerOutcome,
    MarkLayer,
    PlacementReport,
    ProvenancePolicy,
    ReasonCode,
    ReceiptNote,
    RecordRequest,
    SignedRecord,
    WatermarkStatus,
)

__all__ = [
    "AttachingMarker",
    "Carriers",
    "ContentMarker",
    "EditClassification",
    "EditClassifier",
    "EditDecision",
    "EndpointLayer",
    "EnrichmentContext",
    "ExemptReason",
    "ExtensionValue",
    "HttpHeaderSink",
    "KeyValueSink",
    "MarkOutcome",
    "MarkableContent",
    "MissingLayer",
    "ObservedPlacement",
    "PlaceRequest",
    "PlacedContent",
    "Placement",
    "PlacementObserver",
    "PreparingMarker",
    "ProvenanceBackend",
    "ProvenanceRecord",
    "RecordEnricher",
    "SidecarSink",
    "SinkInfo",
    "with_host_value",
]

T = TypeVar("T")


class Carriers(StrEnum):
    """What a host keeps besides the content, as the built-in markers name it in `SinkInfo.carries`. A marker of your own may
    name its own (`crm-field`)."""

    HTML_ATTRIBUTE = "html-attribute"
    """HTML the content is wrapped in, with `data-ai-generated` (TinyMCE and CKEditor 5 keep it) and a `title` (Gmail keeps it,
    through to the recipient): `HtmlAttributeMarker` writes both on one element. TypeScript: `htmlAttribute`."""
    HTML_TITLE = "html-title"
    """The same, for a host known to keep only the `title`: `HtmlAttributeMarker` still writes both. TypeScript: `htmlTitle`."""
    FRONT_MATTER = "front-matter"
    """The YAML front matter of a whole Markdown file. TypeScript: `frontMatter`."""
    KEY_VALUE = "key-value"
    """One string the host keeps with the content, such as a hidden field: `SinkInfo.key_value`. TypeScript: `keyValue`."""
    SIDECAR = "sidecar"
    """A file beside the file: `SinkInfo.sidecar`."""
    HTTP_HEADER = "http-header"
    """A response header, for content served over HTTP: `SinkInfo.http`. TypeScript: `httpHeader`."""
    UNICODE_TEXT = "unicode-text"
    """Invisible characters in plain text that the host keeps (opt-in: `UnicodeTextMarker`). TypeScript: `unicodeText`."""
    BYTES = "bytes"
    """A picture's or file's bytes placed as they are, so their own metadata stays (`ImageProvenanceGuard`)."""


class KeyValueSink(Protocol):
    """A place to keep strings for the content: a hidden CRM field, a ticket's custom field, an object's metadata. A host with
    one field may keep whatever was written last (`KeyValueMarker` writes the record's id last)."""

    def write(self, key: str, value: str) -> Awaitable[None] | None: ...

    def read(self, key: str) -> str | Awaitable[str | None] | None: ...


class SidecarSink(Protocol):
    """Files beside the file the content went into, for `SidecarMarker`. A sink may also have `read(name)`, which returns the
    file's text (or None), or an awaitable of it: it is optional in TypeScript."""

    @property
    def file_name(self) -> str:
        """The name of the file the content was written to (the name only), which names the sidecar:
        `<name>.provenance.json`. TypeScript: `fileName`."""
        ...

    def write(self, name: str, text: str) -> Awaitable[None] | None: ...


class HttpHeaderSink(Protocol):
    """A response being served, for `HttpHeaderMarker`. A sink may also have `get_header(name)`, which returns the header's
    value (a string, a number, a sequence of strings, or None): it is optional in TypeScript, where Node's `ServerResponse`
    fits."""

    def set_header(self, name: str, value: str) -> object:
        """TypeScript: `setHeader`."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class SinkInfo:
    """A place content lands, described once by the integrator: what it is, and what it can carry besides the content. Never
    the name of a document, a mailbox or a user: the kind is reported to the server."""

    kind: str
    """What the place is: `html.editor`, `crm.note`, `nextcloud.file`, `word.range`."""
    carries: Sequence[str]
    """What it keeps besides the content: `Carriers` values, or your own markers' names for theirs. Empty: nothing."""
    container: bool = False
    """Whether the content lands inside structured content (a document, an editor's HTML, a file), so it needs signed metadata
    of its own besides the watermark. Free-form text (a chat message, a plain field) is not a container. Default false."""
    key_value: KeyValueSink | None = None
    """TypeScript: `keyValue`."""
    sidecar: SidecarSink | None = None
    http: HttpHeaderSink | None = None
    read_back: Callable[[], str | bytes | Awaitable[str | bytes | None] | None] | None = None
    """What the host holds after the insert -- the editor's HTML, the file's text or bytes -- so markers can check their mark
    held. Without it a mark is reported as written, not seen. TypeScript: `readBack`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class MarkableContent:
    """Content on its way into a host: markers may change it in `prepare` (wrap it, add front matter)."""

    content: str | bytes
    media_type: str
    """TypeScript: `mediaType`."""
    sink: SinkInfo
    host_values: Mapping[str, str] | None = None
    """What markers prepared for the host's insert of this one placement, by key: what the insert writes together with the
    content -- Word's bookmark name (`OfficeMarks.ANCHOR_VALUE`), so the bookmark is in the insert's own undo entry. A marker
    sets them in `prepare` (`with_host_value`); the insert and `attach` read them. Ids and names only, never content: they stay
    on the device. TypeScript: `hostValues`."""


def with_host_value(content: MarkableContent, key: str, value: str) -> MarkableContent:
    """`content` with one more value for the host's insert (see `MarkableContent.host_values`): what a marker's `prepare`
    returns. TypeScript: `withHostValue`. PARITY: a blank key is a bad value: `ValueError` (TypeScript: `TypeError`)."""
    if not isinstance(key, str):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError("A host value needs a key.")
    if not js_trim(key):
        raise ValueError("A host value needs a key.")
    values = dict(content.host_values or {})
    values[key] = value
    return dataclasses.replace(content, host_values=MappingProxyType(values))


@dataclass(frozen=True, slots=True)
class EndpointLayer:
    """What a standalone agent knows of its endpoint's text watermark: the connection's status, and what the answer the content
    came from said about its marking. Absent with a server, whose receipt says it. .NET: `EndpointLayer`."""

    connection: EndpointWatermarkStatus
    server: str
    """The kind of server, lower case, for the layer's method (`endpoint-ollama`); `unknown` when it is not known."""
    answer: EndpointMarking | None = None


async def _nothing_read() -> str | bytes | None:
    return None


@dataclass(frozen=True, slots=True, kw_only=True)
class PlacedContent(MarkableContent):
    """Content the host has taken."""

    result: object = None
    """What the host's insert returned."""
    short_text: bool = False
    """Text under the policy's short-text threshold: no watermark is expected. TypeScript: `shortText`."""
    read_back: Callable[[], Awaitable[str | bytes | None]] = field(default=_nothing_read)
    """`await placed.read_back()`: what the host holds now (`SinkInfo.read_back`), read once per placement; None when it cannot
    be read. TypeScript: `readBack()`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class MarkOutcome:
    """What a marker says about its mark."""

    applied: bool
    method: str
    """How: `html-attribute`, `front-matter`, `crm-field`, ..."""
    reason: ReasonCode | None = None
    """Why not, when it did not hold."""
    verified: bool | None = None
    """For an applied mark: true when it was read back from the host after the insert and is there, false when the host cannot
    be read back. Leave it out when there is nothing to read back (a mark kept by the server). A marker reports a mark as
    verified only after reading it back."""
    detail: str | None = None
    """For the transcript only, never content: which parts held (`title; data-ai-generated dropped`)."""


ExtensionValue: TypeAlias = str | int | float | bool
"""A fact an enricher adds to a record: short, and never personal."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ProvenanceRecord:
    """The record a placement's marks come from: one per placement, signed by the server. Marks carry its `id`; a marker with
    room writes `signed`, the record as the server signed it, which checks against its signature. Nothing in it names the user,
    the prompt or the document. Without a signed record no marker runs: no mark carries an id the server does not know."""

    id: str
    """The server's id for the record (a UUID)."""
    signed: SignedRecord
    """The record and its JWS, as the server signed them."""
    edit_kind: EditKind
    """TypeScript: `editKind`."""
    digital_source_type: str
    """The IPTC digital source type: made by a model, or changed by one. TypeScript: `digitalSourceType`."""
    media_type: str
    """TypeScript: `mediaType`."""
    created_at: str
    """ISO 8601. TypeScript: `createdAt`."""
    model: str | None = None
    receipt: ReceiptNote | None = None
    """What the server said made the content."""
    endpoint: EndpointLayer | None = None
    """Without a server: the person's endpoint and its answer, as far as their text watermark goes."""
    receipt_id: str | None = None
    """TypeScript: `receiptId`."""
    watermark: WatermarkStatus | None = None
    """What the receipt says about the watermark, when there is a signed receipt."""
    extensions: Mapping[str, ExtensionValue] = field(default_factory=lambda: MappingProxyType({}))
    """What record enrichers added, under their namespaces (`com.example.matter`)."""


@dataclass(kw_only=True)
class PlaceRequest:
    """What a tool hands to `place()`."""

    content: str | bytes
    """The content: text, or a picture's or a file's bytes (a `data:` URL for a picture is read as its bytes)."""
    media_type: str
    """TypeScript: `mediaType`."""
    sink: SinkInfo
    edit_kind: EditKind | None = None
    """The edit kind, over the tool's declared one. TypeScript: `editKind`."""
    original: str | None = None
    """The content this replaces, for an edit classifier: read on the device, never sent."""
    receipt_id: str | None = None
    """The receipt of what made the content, when it is not the turn's answer: a picture's own receipt. TypeScript:
    `receiptId`."""


class ExemptReason(StrEnum):
    """Why content needs no mark at all (no record, no marks): the policy marks the agent's output internal and technical, the
    edit kind is exempt, the media type is code or data, or the text is a label -- all recorded and reported as exempt.
    `not-content`: the tool's declared output says this call writes nothing for people to read (its `edit` function returned
    None); such a placement is neither recorded nor reported."""

    INTERNAL_TECHNICAL = "internal-technical"
    EDIT_KIND = "edit-kind"
    CODE = "code"
    LABEL = "label"
    NOT_CONTENT = "not-content"


@dataclass(frozen=True, slots=True)
class MissingLayer:
    layer: MarkLayer
    method: str
    """The method that did not hold (`html-attribute`, `model`), or what was missing (`host`, `signed-record`)."""
    reason: ReasonCode | None = None
    """None when it could not be told why."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Placement(Generic[T]):
    """Where `place()` put content, and which layers held."""

    result: T
    """What the host's insert returned."""
    record_id: str | None
    """The signed record's id; None for exempt content and when the server could not sign. TypeScript: `recordId`."""
    signed: bool
    """Whether the server signed the record."""
    exempt: bool
    """Recorded as exempt (`exempt_because`): nothing was marked."""
    reason: ReasonCode | None
    """The reason code the report gives an exempt placement: `exempt-edit` (none for `not-content`, which is not reported)."""
    exempt_because: ExemptReason | None
    """Why it is exempt. TypeScript: `exemptBecause`."""
    edit_kind: EditKind
    """The placement's edit kind; `generated`, and of no meaning, for `not-content`. TypeScript: `editKind`."""
    layers: Sequence[LayerOutcome]
    missing: Sequence[MissingLayer]
    """The layers the content needs that did not hold, and why."""
    marking_off: bool = False
    """Placed without the mark because the server the person signed in to adds none: it answered 503 `provenance_off`, its
    provenance module is not switched on. The app was told (`provenance_off`). 0.3.4. TypeScript: `markingOff`."""
    unsigned: bool = False
    """Placed without the mark: the person's own AI, and this device could not sign the record or keep it (a locked key, a full
    disk). The app was told (`provenance_unsigned`). With a server the content is refused instead. 0.3.4."""


@dataclass(frozen=True, slots=True, kw_only=True)
class EditClassification:
    """What an edit classifier is shown."""

    tool: str
    declared: EditKind
    """The kind the tool declared, or `generated`."""
    media_type: str
    """TypeScript: `mediaType`."""
    content: str | bytes
    original: str | None = None
    """What the content replaces, when the tool said."""


@dataclass(frozen=True, slots=True, kw_only=True)
class EditDecision:
    kind: EditKind
    reason: str | None = None
    """Why: required to lower the kind to an exempt one, and recorded (on the device only)."""


class EditClassifier(Protocol):
    """Decides the edit kind for a domain (`corrected` or `rewritten` for a legal text). It may change the kind; it lowers it to
    an exempt one only with a reason, which is recorded. None keeps the tool's."""

    def classify(self, input: EditClassification) -> EditDecision | Awaitable[EditDecision | None] | None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class EnrichmentContext:
    """What a record enricher is told about a placement: never the content."""

    tool: str
    sink_kind: str
    """TypeScript: `sinkKind`."""
    media_type: str
    """TypeScript: `mediaType`."""
    edit_kind: EditKind
    """TypeScript: `editKind`."""


class RecordEnricher(Protocol):
    """Adds the integrator's own non-personal facts to a placement's record (a matter number, a ticket category) under their
    namespace. Values that look personal (a mail address, a phone number, an IBAN) are dropped and the drop is recorded. The
    facts stay on the device and in the marks that have room for them (a sidecar file); the server's signed record has its
    fixed fields."""

    @property
    def namespace(self) -> str:
        """Reverse DNS: `com.example`. Its keys are stored as `com.example.<key>`."""
        ...

    def enrich(
        self, context: EnrichmentContext
    ) -> Mapping[str, ExtensionValue] | Awaitable[Mapping[str, ExtensionValue] | None] | None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ObservedPlacement:
    """A placement as observers see it."""

    report: PlacementReport
    """The report the server got (or would have got)."""
    call_id: str | None
    """TypeScript: `callId`."""
    signed: bool
    exempt: bool
    exempt_because: ExemptReason | None
    """TypeScript: `exemptBecause`."""
    missing: Sequence[MissingLayer]


class PlacementObserver(Protocol):
    """Sees every placement (an integrator's own audit, telemetry). It cannot change one; its errors are ignored."""

    def observe(self, placement: ObservedPlacement) -> Awaitable[None] | None: ...


class ProvenanceBackend(Protocol):
    """The server calls the pipeline makes: replaceable for tests, or for an organisation's own signing service."""

    async def policy(self) -> ProvenancePolicy:
        """The marking policy, with every field set (TypeScript: `Required<ProvenancePolicy>`)."""
        ...

    async def sign_record(self, request: RecordRequest) -> SignedRecord:
        """TypeScript: `signRecord`."""
        ...

    async def report_placement(self, report: PlacementReport) -> None:
        """TypeScript: `reportPlacement`."""
        ...


@runtime_checkable
class ContentMarker(Protocol):
    """Marks content in a host. `prepare` may change the content before it lands (wrap HTML in a marked element); `attach` marks
    what landed (a field, a tag, a part) and says whether the mark held. A marker writes the record's id and what the record
    holds -- never content, a user, a prompt or a document's name. A marker may also say `carrier = False` (default true): it
    puts no mark in or beside the content, as `ServerSignedMarker` does not; it only says what the server did, so it does not
    make the content carry its layer."""

    @property
    def name(self) -> str: ...

    @property
    def layer(self) -> MarkLayer: ...

    def supports(self, sink: SinkInfo, media_type: str) -> bool: ...


@runtime_checkable
class PreparingMarker(Protocol):
    """A marker with `prepare`: the part of TypeScript's `ContentMarker` that is optional there."""

    def prepare(self, content: MarkableContent, record: ProvenanceRecord) -> MarkableContent | Awaitable[MarkableContent]: ...


@runtime_checkable
class AttachingMarker(Protocol):
    """A marker with `attach`: the part of TypeScript's `ContentMarker` that is optional there."""

    def attach(self, placed: PlacedContent, record: ProvenanceRecord) -> MarkOutcome | Awaitable[MarkOutcome]: ...
