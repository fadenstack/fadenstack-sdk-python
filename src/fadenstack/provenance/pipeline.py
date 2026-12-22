"""The marking pipeline: places content and marks it. TypeScript: `@fadenstack/provenance` `pipeline.ts`. .NET:
`Fadenstack.Provenance` (`PlacementPipeline`).

PARITY: no `signal` parameter anywhere (Python cancels the task, PORTING.md section 5): the sign call's 15 s and the report's
10 s are `asyncio.timeout`, and a cancelled task is never swallowed (only `Exception` is). A marker's `prepare`, `attach` and
`supports`, a sink's `read_back`, an `Insert`, a classifier, an enricher and an observer may return a value or an awaitable;
the pipeline awaits what is awaitable. A marker without `prepare` or `attach` simply has none of them (`getattr`). What
TypeScript's `PlaceContext.declaredEditKind` says with `undefined` (no declaration) and `null` (the declaration says this call
writes no content) is `declared_edit_kind` and `declares_no_content`. A bad request is `ValueError` where a value is bad and
`TypeError` where its kind is wrong (PORTING.md section 5; TypeScript: `TypeError` for both), and a string that is not a
`data:` URL for a picture is `ValueError`. Lengths (`facts`' 200, a classifier's reason's 200) count code points, where
TypeScript counts UTF-16 units; a fact's value as text follows JavaScript's `String(value)` for the scalar kinds.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Final, NoReturn, TypeVar

from fadenstack.agents.approvals import js_trim
from fadenstack.client import (
    MARK_LAYERS,
    EditKind,
    FadenstackApiError,
    FadenstackError,
    GovernanceNotice,
    LayerOutcome,
    LengthClass,
    MarkLayer,
    PlacementReport,
    ProvenancePolicy,
    ReasonCode,
    ReceiptNote,
    RecordRequest,
    SignedRecord,
    bytes_sha256,
    digital_source_type,
    is_edit_kind,
    placement_failure,
    receipt_id_of,
    text_sha256,
)
from fadenstack.client.provenance import OnMissing
from fadenstack.client.provenance.receipts import ReferenceReceiptNote, SignedReceiptNote
from fadenstack.provenance.backend import ServerBackend
from fadenstack.provenance.content import (
    data_url_bytes,
    is_code,
    is_image,
    is_label,
    is_record_id,
    length_class,
    settle,
    tokens_of,
)
from fadenstack.provenance.markers.image_guard import inspect_image
from fadenstack.provenance.markers.server_signed import SIGNED_RECORD_METHOD, ServerSignedMarker
from fadenstack.provenance.markers.watermark_status import watermark_of
from fadenstack.provenance.personal_data import PersonalDataKind, find_personal_data
from fadenstack.provenance.policy import ResolvedPolicy, resolved_policy
from fadenstack.provenance.reader_text import reader_text_sha256
from fadenstack.provenance.types import (
    ContentMarker,
    EditClassification,
    EditClassifier,
    EndpointLayer,
    EnrichmentContext,
    ExemptReason,
    ExtensionValue,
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
    SinkInfo,
)

__all__ = [
    "Insert",
    "PipelineSettings",
    "PlaceContext",
    "ProvenanceEntryTypes",
    "ProvenanceRefusedError",
    "ProvenanceUnmarkedError",
    "marking_switched_off",
    "place_content",
    "refusal_message",
]

T = TypeVar("T")


class ProvenanceEntryTypes:
    """The transcript entries the provenance module writes: ids, kinds and layers, never content."""

    PLACED: Final = "provenance.placed"
    """Content went through `place()`: where, which layers held, why the others did not."""
    REFUSED: Final = "provenance.refused"
    """`place()` refused, as the policy says (`on_missing: refuse`), because a layer the content needs was not possible."""
    UNMARKED: Final = "provenance.unmarked"
    """A tool declared content for people (`output`) and did not place it through `place()`."""


class ProvenanceRefusedError(FadenstackError):
    """`place()` refused, as the policy says: a layer the content needs is not possible. Nothing was placed."""

    def __init__(self, message: str, missing: Sequence[MissingLayer]) -> None:
        super().__init__(message)
        self.missing: Sequence[MissingLayer] = tuple(missing)


class ProvenanceUnmarkedError(FadenstackError):
    """In development: a tool declared content for people and did not place it through `place()`."""


Insert = Callable[[MarkableContent], Awaitable[T] | T]
"""The host's own insert: puts the (marked) content where it goes, and returns what the tool needs back."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PipelineSettings:
    """What the pipeline is made of: the module's options, settled."""

    markers: Sequence[ContentMarker]
    """The markers, the built-ins first: a label marker among them is always used."""
    policy_labels: Sequence[ContentMarker] = ()
    """The label marker used while the policy asks for a visible label and `markers` has none. TypeScript: `policyLabels`."""
    classifier: EditClassifier | None = None
    enrichers: Sequence[RecordEnricher] = ()
    observers: Sequence[PlacementObserver] = ()
    tokenizer: Callable[[str], int] | None = None
    development: bool = False
    """Declared content a tool did not place fails the call (`ProvenanceUnmarkedError`) rather than only being recorded."""


@dataclass(kw_only=True)
class PlaceContext:
    """What one placement knows of its call."""

    tool: str
    policy: Callable[[], Awaitable[ProvenancePolicy]]
    backend: ProvenanceBackend
    policy_unread: Callable[[], bool] | None = None
    """After `policy()`: the rule could not be read and none was kept, so the contract's defaults are in use (056). TypeScript:
    `policyUnread`."""
    own_ai: bool = False
    """The person's own AI, signing on this device (no server, the module's device backend): content the device cannot sign, or
    whose record it cannot keep (a locked key, a full disk), goes as it is, with the app told (`provenance_unsigned`), not
    refused. 0.3.4. TypeScript: `ownAi`."""
    call_id: str | None = None
    """TypeScript: `callId`."""
    argument: str | None = None
    """The argument the tool's `output` declares."""
    declared_edit_kind: EditKind | None = None
    """The kind the tool's `output` declares for this call. TypeScript: `declaredEditKind`."""
    declares_no_content: bool = False
    """The declaration says this call writes no content (TypeScript: `declaredEditKind` `null`)."""
    receipt: ReceiptNote | None = None
    """The receipt of the answer that made the call."""
    endpoint: EndpointLayer | None = None
    """Without a server: the person's endpoint's text watermark and what its answer said."""
    model: str | None = None
    """The agent's model, where no receipt names one."""
    record: Callable[[str, Mapping[str, object]], Awaitable[None]] | None = None
    """Writes the module's transcript entries."""
    notice: Callable[[GovernanceNotice], Awaitable[None]] | None = None
    """Raises a notice for the user."""
    report_failed: Callable[[BaseException], None] | None = None
    """A placement report that could not be sent. TypeScript: `reportFailed`."""


_SIGN_TIMEOUT: Final = 15.0
_REPORT_TIMEOUT: Final = 10.0
_NAMESPACE: Final = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*(\.[a-z0-9]+(-[a-z0-9]+)*)+", re.ASCII)
"""A reverse domain name of the integrator's own: `com.example`. Match with `fullmatch`."""
_RESERVED: Final = ("c2pa", "stds", "iptc", "org.iptc", "com.fadenstack", "fadenstack", "provenance")
"""Namespaces of the record's own vocabulary, which no enricher may write into."""
_FACT_NAME: Final = re.compile(r"[A-Za-z0-9_.-]{1,64}", re.ASCII)


class _Methods:
    """The methods of the outcomes the pipeline reports itself."""

    EXEMPT: Final = "record"
    """Exempt content: no record made."""
    HOST: Final = "host"
    """A container no host marker fits."""
    LABEL: Final = "visible-label"
    C2PA: Final = "c2pa"


@dataclass(frozen=True, slots=True, kw_only=True)
class _Outcome:
    """A layer outcome with its detail, and whether it can count for its layer (the server's record is no mark in the content)."""

    layer: MarkLayer
    method: str
    applied: bool
    reason: ReasonCode | None = None
    verified: bool | None = None
    detail: str | None = None
    counts: bool = True
    """False for an outcome that cannot make its layer held: the server's record."""


@dataclass(frozen=True, slots=True, kw_only=True)
class _Classified:
    """The classifier's decision, as the transcript keeps it: on the device only."""

    from_: EditKind
    to: EditKind
    reason: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class _Base:
    """What every placement knows before it is marked."""

    tool: str
    argument: str | None
    sink: SinkInfo
    media_type: str
    edit_kind: EditKind
    classified: _Classified | None
    length: LengthClass
    receipt_id: str | None
    facts: Mapping[str, ExtensionValue]
    dropped: Sequence[str]


@dataclass(frozen=True, slots=True, kw_only=True)
class _Done:
    """What a placement ends with, to record and report."""

    base: _Base
    layers: Sequence[_Outcome]
    missing: Sequence[MissingLayer]
    signed: SignedRecord | None
    exempt_because: ExemptReason | None
    failure: str | None = None
    """The insert failed after the record was signed: its error's name (`PlacementReport.failure`)."""
    marking_off: bool = False
    """Placed without the mark: the server the person signed in to adds none (`provenance_off`)."""
    unsigned: bool = False
    """Placed without the mark: the person's own AI, and this device could not sign the record or keep it."""


@dataclass(slots=True)
class _Needs:
    metadata: bool
    watermark: bool
    label: bool

    def of(self, layer: MarkLayer) -> bool:
        return getattr(self, layer.value)  # type: ignore[no-any-return]


_COUNTED_LAYERS: Final = (MarkLayer.METADATA, MarkLayer.WATERMARK, MarkLayer.LABEL)


@dataclass(slots=True)
class _FailedInsert:
    error: BaseException
    detail: str
    failure: str


async def place_content(  # noqa: PLR0915 - one flow, as TypeScript's
    settings: PipelineSettings, request: PlaceRequest, insert: Insert[T], ctx: PlaceContext
) -> Placement[T]:
    """Places content and marks it, in this order: the policy; the edit kind (the request's, else the tool's declared
    output's, else `generated`, then the classifier); content exempt from marking (`internal-technical`, an exempt `edit-kind`,
    `code`, a `label`) is put in as it is, with no record, and recorded as exempt. Other content: the markers that fit the sink;
    the layers it needs (signed metadata in a container or for a picture, the watermark for text from the short-text threshold
    and for pictures, the label while the policy asks for one) are checked as far as they can be before anything is signed; the
    server signs a record by the content's hash; the markers prepare the content (only with a signed record: no mark carries
    an id the server does not know); the host inserts it; the markers attach their marks and say whether they held; the
    placement is recorded and reported -- which layers held, and why the others did not. Content the record cannot be signed for
    is not placed, whatever the policy says: the refusal is recorded and told to the user (`provenance_refused`), and nothing is
    reported (0.3.4); except where the server the person signed in to adds no marks (`provenance_off`, placed as it is and said
    so) and on the person's own AI (`provenance_unsigned`, the same). With the policy's `on_missing:
    refuse`, content a needed layer is not possible for is not placed, nothing is signed or reported, and the refusal is
    recorded and told to the user; when a needed layer's markers fail to prepare the content, the record is signed already, so
    that refusal is also reported as not written, as a failed insert is. An insert that fails after the record was signed is
    reported as not written (`written: false`, its error's name as `failure`) with every layer not applied, so the server's
    placements match its records, and its error is raised on. A call whose declared output says it writes no content
    (`declares_no_content`, no `edit_kind` in the request) is put in as it is: not marked, not reported. TypeScript:
    `placeContent`."""
    _check_request(request)
    sink = request.sink
    media_type = request.media_type
    content = request.content
    if is_image(media_type) and isinstance(content, str):
        data = data_url_bytes(content)
        if not data:
            raise ValueError("A picture is placed as its bytes, or a data: URL of them.")
        content = data
    if request.edit_kind is None and ctx.declares_no_content:
        unmarked = await settle(insert(MarkableContent(content=content, media_type=media_type, sink=sink)))
        return Placement(
            result=unmarked,
            record_id=None,
            signed=False,
            exempt=True,
            reason=None,
            exempt_because=ExemptReason.NOT_CONTENT,
            edit_kind=EditKind.GENERATED,
            layers=(),
            missing=(),
        )
    text = content if isinstance(content, str) else None
    policy = resolved_policy(await ctx.policy())
    declared = request.edit_kind or ctx.declared_edit_kind or EditKind.GENERATED
    edit_kind, classified = await _classify(
        settings.classifier,
        policy,
        EditClassification(tool=ctx.tool, declared=declared, media_type=media_type, content=content, original=request.original),
    )
    tokens = tokens_of(text, settings.tokenizer) if text is not None else 0
    short_text = text is not None and tokens < policy.short_text_tokens
    # A picture has its own receipt, from the answer that made it; the chat answer's receipt is the text's.
    receipt: ReceiptNote | None
    if request.receipt_id:
        receipt = ReferenceReceiptNote(receipt_id=request.receipt_id)
    else:
        receipt = None if is_image(media_type) else ctx.receipt
    receipt_id = receipt_id_of(receipt)
    facts, dropped = await _enrich(
        settings.enrichers, EnrichmentContext(tool=ctx.tool, sink_kind=sink.kind, media_type=media_type, edit_kind=edit_kind)
    )
    base = _Base(
        tool=ctx.tool,
        argument=ctx.argument,
        sink=sink,
        media_type=media_type,
        edit_kind=edit_kind,
        classified=classified,
        length=length_class(content, tokens, _as_policy(policy)),
        receipt_id=receipt_id,
        facts=facts,
        dropped=dropped,
    )

    exempt_because = _exempt_reason(edit_kind, media_type, text, policy)
    if exempt_because is not None:
        result = await settle(insert(MarkableContent(content=content, media_type=media_type, sink=sink)))
        layers = [
            _Outcome(
                layer=MarkLayer.METADATA,
                method=_Methods.EXEMPT,
                applied=False,
                reason=ReasonCode.EXEMPT_EDIT,
                detail=exempt_because.value,
            )
        ]
        return await _finish(
            settings, ctx, result, _Done(base=base, layers=layers, missing=(), signed=None, exempt_because=exempt_because)
        )
    # The organisation's rule could not be read, and none was kept for this server: the defaults apply, never in silence (056).
    if ctx.policy_unread is not None and ctx.policy_unread() and ctx.notice is not None:
        await ctx.notice(
            GovernanceNotice(
                outcome="provenance_policy_unread", stage="tool", category="provenance", message=_POLICY_UNREAD_MESSAGE
            )
        )

    own = [m for m in settings.markers if _supports(m, sink, media_type)]
    labels = (
        [m for m in settings.policy_labels if _supports(m, sink, media_type)]
        if policy.visible_label and not any(m.layer == MarkLayer.LABEL for m in own)
        else []
    )
    markers = sorted([*own, *labels], key=lambda m: MARK_LAYERS.index(MarkLayer(m.layer)))
    host_markers = [m for m in markers if m.layer == MarkLayer.METADATA and _carrier(m)]
    needs = _Needs(
        metadata=is_image(media_type) or sink.container,
        watermark=is_image(media_type) or (text is not None and not short_text),
        label=policy.visible_label and text is not None,
    )
    # A picture has no endpoint watermark layer.
    endpoint = None if is_image(media_type) else ctx.endpoint
    watermark = watermark_of(receipt, media_type, short_text, endpoint)

    # What the content needs, checked before anything is signed or placed.
    before: list[MissingLayer] = []
    if needs.metadata:
        if is_image(media_type) and not (isinstance(content, bytes) and inspect_image(content).c2pa):
            before.append(MissingLayer(MarkLayer.METADATA, _Methods.C2PA, ReasonCode.STRIPPED_BY_HOST))
        elif not host_markers:
            before.append(MissingLayer(MarkLayer.METADATA, _Methods.HOST, ReasonCode.SINK_CANNOT_CARRY))
    if needs.watermark and not watermark.applied:
        before.append(MissingLayer(MarkLayer.WATERMARK, watermark.method, watermark.reason))
    if needs.label and not any(m.layer == MarkLayer.LABEL for m in markers):
        before.append(MissingLayer(MarkLayer.LABEL, _Methods.LABEL, ReasonCode.SINK_CANNOT_CARRY))
    if policy.on_missing == OnMissing.REFUSE and before:
        await _refuse(ctx, base, before)

    # The signed record is required whatever `on_missing` says (0.3.4): without it no mark can name a record, and nobody could
    # check the content later. With a server, content it cannot be made for is refused, and the app is told why
    # (`provenance_refused`). `on_missing` still decides for the layers that depend on the model or the place (the watermark, a
    # carrier, the label). ASVS 5.0 V2.3 (business logic): the rule holds for every caller; only the signed-in server's own
    # answer that it adds no marks, or the person's own device that cannot sign, lets content go without one, and says so.
    signing = await _sign(ctx, content, media_type, edit_kind, receipt, receipt_id)
    marking_off = signing is _Signing.MARKING_OFF
    unsigned = signing is _Signing.UNSIGNED
    signed = signing if isinstance(signing, SignedRecord) else None
    if marking_off:
        # The server the person signed in to adds no AI marks: its provenance module is not switched on (a recorded setting).
        # The content is placed without the mark, and the app is told, so it can say so.
        if ctx.notice is not None:
            await ctx.notice(
                GovernanceNotice(outcome="provenance_off", stage="tool", category="provenance", message=_MARKING_OFF_MESSAGE)
            )
    elif unsigned:
        # The person's own AI: this device could not sign the record or keep it. The content is placed without the mark, and the
        # app is told, so the person can say where they use it that it is AI-generated. The next placement tries the key again.
        if ctx.notice is not None:
            await ctx.notice(
                GovernanceNotice(outcome="provenance_unsigned", stage="tool", category="provenance", message=_UNSIGNED_MESSAGE)
            )
    elif signed is None:
        lost_record = [MissingLayer(MarkLayer.METADATA, SIGNED_RECORD_METHOD, ReasonCode.SERVER_UNAVAILABLE)]
        if needs.label and not any(m.layer == MarkLayer.LABEL for m in before):
            lost_record.append(MissingLayer(MarkLayer.LABEL, _Methods.LABEL, ReasonCode.SERVER_UNAVAILABLE))
        await _refuse(ctx, base, lost_record)

    record: ProvenanceRecord | None = None
    if signed is not None:
        record = ProvenanceRecord(
            id=signed.record.id,
            signed=signed,
            edit_kind=edit_kind,
            digital_source_type=digital_source_type(edit_kind),
            media_type=media_type,
            created_at=signed.record.created_at,
            model=signed.record.model.id if signed.record.model is not None else None,
            receipt=receipt,
            endpoint=endpoint,
            receipt_id=receipt_id,
            watermark=receipt.receipt.watermark if isinstance(receipt, SignedReceiptNote) else None,
            extensions=MappingProxyType(dict(facts)),
        )

    failures: dict[int, str] = {}
    failed_insert: _FailedInsert | None = None
    marked = MarkableContent(content=content, media_type=media_type, sink=sink)
    if record is not None:
        for index, marker in enumerate(markers):
            prepare = getattr(marker, "prepare", None)
            if prepare is None:
                continue
            try:
                marked = await settle(prepare(marked, record))
            except Exception as error:
                failures[index] = _error_name(error)
        # With `on_missing: refuse`, content a required layer failed to prepare for is refused before anything reaches the
        # host (the same refusal and text as for a layer known to be impossible). The record is signed by now, so the refusal
        # is reported as a placement with nothing applied, as a failed insert is: the server never holds a signed record
        # without its outcome. TypeScript and .NET do the same from 0.3.2 (.NET's failure: `ProvenanceRefusedException`).
        if policy.on_missing == OnMissing.REFUSE:
            lost = _unprepared_layers(markers, failures, needs)
            if lost:
                refused = await _refusal(ctx, base, lost)
                failed_insert = _FailedInsert(
                    error=refused, detail="not placed: refused", failure=placement_failure(type(refused).__name__)
                )
    result: T | None = None
    if failed_insert is None:
        try:
            result = await settle(insert(marked))
        except Exception as error:
            # Without a record nothing was signed to leave behind; with one, the placement is reported as nothing applied.
            if record is None:
                raise
            failed_insert = _FailedInsert(
                error=error, detail=f"insert failed: {_error_name(error)}", failure=placement_failure(type(error).__name__)
            )
        except asyncio.CancelledError as error:
            # The turn was cancelled in the host's insert: with a record the placement is reported as nothing applied
            # (TypeScript does the same on its abort), and the cancel goes on.
            if record is None:
                raise
            failed_insert = _FailedInsert(
                error=error, detail=f"insert failed: {_error_name(error)}", failure=placement_failure(type(error).__name__)
            )
    outcomes: list[_Outcome] = []
    if record is not None and failed_insert is not None:
        # Every marker's layer, not applied, by the method it reports; the watermark by its own method, as below.
        for marker in (m for m in markers if m.layer != MarkLayer.WATERMARK):
            counts = not (marker.layer == MarkLayer.METADATA and not _carrier(marker))
            method = SIGNED_RECORD_METHOD if isinstance(marker, ServerSignedMarker) else marker.name
            outcomes.append(
                _Outcome(layer=MarkLayer(marker.layer), method=method, applied=False, detail=failed_insert.detail, counts=counts)
            )
    elif record is not None:
        read_back = _read_back_of(sink)
        placed = PlacedContent(
            content=marked.content,
            media_type=marked.media_type,
            sink=marked.sink,
            host_values=marked.host_values,
            result=result,
            short_text=short_text,
            read_back=read_back,
        )
        for index, marker in enumerate(markers):
            layer = MarkLayer(marker.layer)
            counts = not (layer == MarkLayer.METADATA and not _carrier(marker))
            attach = getattr(marker, "attach", None)
            if index in failures:
                outcomes.append(_failed(layer, marker.name, failures[index], counts))
            elif attach is not None:
                try:
                    outcomes.append(_to_outcome(layer, await settle(attach(placed, record)), counts))
                except Exception as error:
                    outcomes.append(_failed(layer, marker.name, _error_name(error), counts))
            elif getattr(marker, "prepare", None) is not None:
                outcomes.append(
                    _Outcome(layer=layer, method=marker.name, applied=True, verified=False, detail="not read back", counts=counts)
                )

    # What the pipeline knows itself: no record, no host marker, the watermark when no marker said.
    if record is None and (marking_off or unsigned):
        outcomes.append(
            _Outcome(
                layer=MarkLayer.METADATA,
                method=SIGNED_RECORD_METHOD,
                applied=False,
                detail=_MARKING_OFF_DETAIL if marking_off else _UNSIGNED_DETAIL,
            )
        )
    elif record is None:
        outcomes.append(
            _Outcome(layer=MarkLayer.METADATA, method=SIGNED_RECORD_METHOD, applied=False, reason=ReasonCode.SERVER_UNAVAILABLE)
        )
    elif not host_markers:
        outcomes.append(
            _Outcome(layer=MarkLayer.METADATA, method=_Methods.HOST, applied=False, reason=ReasonCode.SINK_CANNOT_CARRY)
        )
    if (text is not None or is_image(media_type)) and not any(o.layer == MarkLayer.WATERMARK for o in outcomes):
        if failed_insert is not None:
            outcomes.append(
                _Outcome(layer=MarkLayer.WATERMARK, method=watermark.method, applied=False, detail=failed_insert.detail)
            )
        else:
            outcomes.append(_to_outcome(MarkLayer.WATERMARK, watermark, True))
    for layer in _COUNTED_LAYERS:
        lost_before = next((m for m in before if m.layer == layer), None)
        if needs.of(layer) and lost_before is not None and not any(o.layer == layer and o.counts for o in outcomes):
            outcomes.append(_Outcome(layer=layer, method=lost_before.method, applied=False, reason=lost_before.reason))
    if record is None and needs.label and not any(o.layer == MarkLayer.LABEL for o in outcomes):
        if marking_off or unsigned:
            outcomes.append(
                _Outcome(
                    layer=MarkLayer.LABEL,
                    method=_Methods.LABEL,
                    applied=False,
                    detail=_MARKING_OFF_DETAIL if marking_off else _UNSIGNED_DETAIL,
                )
            )
        else:
            outcomes.append(
                _Outcome(layer=MarkLayer.LABEL, method=_Methods.LABEL, applied=False, reason=ReasonCode.SERVER_UNAVAILABLE)
            )
    sorted_outcomes = _sort_by_layer(outcomes)

    missing: list[MissingLayer] = []
    for layer in _COUNTED_LAYERS:
        if not needs.of(layer):
            continue
        of_layer = [o for o in sorted_outcomes if o.layer == layer and o.counts]
        if any(o.applied for o in of_layer):
            continue
        lost = next((o for o in of_layer if o.reason), of_layer[0] if of_layer else None)
        known = next((m for m in before if m.layer == layer), None)
        if lost is not None:
            missing.append(MissingLayer(layer, lost.method, lost.reason))
        else:
            missing.append(known if known is not None else MissingLayer(layer, "none", None))
    done = _Done(
        base=base,
        layers=sorted_outcomes,
        missing=missing,
        signed=signed,
        exempt_because=None,
        marking_off=marking_off,
        unsigned=unsigned,
    )
    if failed_insert is not None:
        with contextlib.suppress(Exception):  # the insert's error is the one to tell
            await _finish(
                settings,
                ctx,
                None,
                _Done(
                    base=base,
                    layers=sorted_outcomes,
                    missing=missing,
                    signed=signed,
                    exempt_because=None,
                    failure=failed_insert.failure,
                ),
            )
        raise failed_insert.error
    return await _finish(settings, ctx, result, done)


def _unprepared_layers(markers: Sequence[ContentMarker], failures: Mapping[int, str], needs: _Needs) -> list[MissingLayer]:
    """The layers the content needs whose every marker failed to prepare: nothing of them would reach the host."""
    lost: list[MissingLayer] = []
    for layer in _COUNTED_LAYERS:
        if not needs.of(layer):
            continue
        group = [i for i, m in enumerate(markers) if MarkLayer(m.layer) == layer and (layer != MarkLayer.METADATA or _carrier(m))]
        failed = [i for i in group if i in failures]
        if failed and len(failed) == len(group):
            lost.append(MissingLayer(layer, markers[failed[0]].name, None))
    return lost


def _as_policy(policy: ResolvedPolicy) -> ProvenancePolicy:
    return ProvenancePolicy(
        on_missing=policy.on_missing,
        short_text_tokens=policy.short_text_tokens,
        exempt_edit_kinds=policy.exempt_edit_kinds,
        internal_technical=policy.internal_technical,
        visible_label=policy.visible_label,
        output_log=policy.output_log,
    )


def _carrier(marker: ContentMarker) -> bool:
    return getattr(marker, "carrier", True) is not False


def _failed(layer: MarkLayer, method: str, name: str, counts: bool) -> _Outcome:
    return _Outcome(layer=layer, method=method, applied=False, detail=f"failed: {name}", counts=counts)


def _read_back_of(sink: SinkInfo) -> Callable[[], Awaitable[str | bytes | None]]:
    cache: list[str | bytes | None] = []

    async def read_back() -> str | bytes | None:
        if not cache:
            cache.append(await _read_sink(sink))
        return cache[0]

    return read_back


def _layer_fields(o: _Outcome) -> dict[str, object]:
    fields: dict[str, object] = {"layer": o.layer, "method": o.method, "applied": o.applied}
    if o.reason:
        fields["reason"] = o.reason
    if o.verified is not None:
        fields["verified"] = o.verified
    return fields


async def _finish(settings: PipelineSettings, ctx: PlaceContext, result: T | None, done: _Done) -> Placement[T]:
    """Reports the placement, writes its transcript entry, tells the observers; a report that fails never fails it."""
    base = done.base
    record_id = done.signed.record.id if done.signed is not None else None
    layers = [LayerOutcome.model_validate(_layer_fields(o)) for o in done.layers]
    fields: dict[str, object] = {
        "tool": base.tool,
        "sink_kind": base.sink.kind,
        "media_type": base.media_type,
        "edit_kind": base.edit_kind,
        "length_class": base.length,
        "layers": layers[:32],
    }
    if record_id:
        fields["record_id"] = record_id
    if done.failure is not None:
        # Only then: a server that does not know the fields yet takes every other report as before.
        fields["written"] = False
        fields["failure"] = done.failure
    report = PlacementReport.model_validate(fields)
    # With marking switched off on the server there is nothing it takes a report for.
    reported = not done.marking_off
    if reported:
        try:
            async with asyncio.timeout(_REPORT_TIMEOUT):
                await ctx.backend.report_placement(report)
        except Exception as error:
            reported = False
            if ctx.report_failed is not None:
                ctx.report_failed(error)
    exempt = done.exempt_because is not None
    if ctx.record is not None:
        await ctx.record(
            ProvenanceEntryTypes.PLACED,
            {
                "call_id": ctx.call_id,
                "tool": base.tool,
                "argument": base.argument,
                "record_id": record_id,
                "signed": done.signed is not None,
                "receipt_id": base.receipt_id,
                "sink_kind": base.sink.kind,
                "media_type": base.media_type,
                "edit_kind": base.edit_kind,
                "length_class": base.length,
                "exempt": exempt,
                "exempt_because": done.exempt_because,
                **({"marking_off": True} if done.marking_off else {}),
                **({"unsigned": True} if done.unsigned else {}),
                "classified": (
                    {"from": base.classified.from_, "to": base.classified.to, "reason": base.classified.reason}
                    if base.classified is not None
                    else None
                ),
                "layers": [
                    {
                        "layer": o.layer,
                        "method": o.method,
                        "applied": o.applied,
                        "reason": o.reason,
                        "verified": o.verified,
                        "detail": o.detail,
                    }
                    for o in done.layers
                ],
                "missing": [{"layer": m.layer, "method": m.method, "reason": m.reason} for m in done.missing],
                "reported": reported,
                "facts": dict(base.facts) if base.facts else None,
                "dropped_facts": list(base.dropped) if base.dropped else None,
            },
        )
    observed = ObservedPlacement(
        report=report.model_copy(deep=True),
        call_id=ctx.call_id,
        signed=done.signed is not None,
        exempt=exempt,
        exempt_because=done.exempt_because,
        missing=tuple(done.missing),
    )
    for observer in settings.observers:
        with contextlib.suppress(Exception):  # an observer only watches
            await settle(observer.observe(observed))
    return Placement(
        result=result,  # type: ignore[arg-type]  # None only for a failed insert, whose placement is never returned
        record_id=record_id,
        signed=done.signed is not None,
        exempt=exempt,
        reason=ReasonCode.EXEMPT_EDIT if exempt else None,
        exempt_because=done.exempt_because,
        edit_kind=base.edit_kind,
        layers=tuple(layers),
        missing=tuple(done.missing),
        marking_off=done.marking_off,
        unsigned=done.unsigned,
    )


async def _refuse(ctx: PlaceContext, base: _Base, missing: Sequence[MissingLayer]) -> NoReturn:
    """Records the refusal, tells the user, and raises it with why in words the model can pass on. Nothing is reported."""
    raise await _refusal(ctx, base, missing)


async def _refusal(ctx: PlaceContext, base: _Base, missing: Sequence[MissingLayer]) -> ProvenanceRefusedError:
    """Records the refusal and tells the user; returns the error, with why in words the model can pass on, for the caller to
    raise."""
    message = refusal_message(missing)
    if ctx.record is not None:
        await ctx.record(
            ProvenanceEntryTypes.REFUSED,
            {
                "call_id": ctx.call_id,
                "tool": base.tool,
                "argument": base.argument,
                "sink_kind": base.sink.kind,
                "media_type": base.media_type,
                "edit_kind": base.edit_kind,
                "length_class": base.length,
                "missing": [{"layer": m.layer, "method": m.method, "reason": m.reason} for m in missing],
            },
        )
    if ctx.notice is not None:
        await ctx.notice(GovernanceNotice(outcome="provenance_refused", stage="tool", category="provenance", message=message))
    return ProvenanceRefusedError(message, missing)


def refusal_message(missing: Sequence[MissingLayer]) -> str:
    """Why content was not placed, for the model and the user (the .NET SDK says the same). TypeScript: `refusalMessage`."""
    why = list(dict.fromkeys(_reason_text(m) for m in missing))
    return f"Not written: this agent only places content it can mark as AI-generated, and here {'; '.join(why)}."


def _reason_text(m: MissingLayer) -> str:
    if m.layer == MarkLayer.WATERMARK:
        if m.method == "trustmark":
            return "the picture carries no watermark of this installation"
        match m.reason:
            case None:
                return "it is not known whether the text carries the model's watermark"
            case ReasonCode.NO_WATERMARK_REMOTE_MODEL:
                return "the text comes from a remote model without a watermark"
            case ReasonCode.NO_WATERMARK_GREEDY:
                return "the text was generated without a watermark (greedy decoding)"
            case ReasonCode.RUNTIME_WITHOUT_WATERMARK:
                return "the model's runtime does not watermark text"
            case ReasonCode.SERVER_UNAVAILABLE:
                return "the answer's receipt could not be signed"
            case _:
                return "the text carries no watermark"
    match m.reason:
        case ReasonCode.SERVER_UNAVAILABLE:
            return "the provenance service could not sign a record of it"
        case ReasonCode.SINK_CANNOT_CARRY:
            return (
                "this place cannot show a visible label"
                if m.layer == MarkLayer.LABEL
                else "this place cannot carry a machine-readable mark"
            )
        case ReasonCode.STRIPPED_BY_HOST:
            return "the picture lost its signed metadata before it was placed"
        case _:
            return "it could not be marked"


def _exempt_reason(edit_kind: EditKind, media_type: str, text: str | None, policy: ResolvedPolicy) -> ExemptReason | None:
    """Why content needs no mark at all, in this order; None when it needs marking."""
    if policy.internal_technical:
        return ExemptReason.INTERNAL_TECHNICAL
    if edit_kind in policy.exempt_edit_kinds:
        return ExemptReason.EDIT_KIND
    if is_code(media_type):
        return ExemptReason.CODE
    if text is not None and is_label(text, media_type):
        return ExemptReason.LABEL
    return None


class _Signing(Enum):
    """What `_sign` gives when there is no record: why the content may go without one."""

    MARKING_OFF = "marking-off"
    """The server the person signed in to says marking is switched off there."""
    UNSIGNED = "unsigned"
    """The person's own AI's device could not sign the record or keep it."""


_MARKING_OFF_MESSAGE: Final = "Placed without an AI mark: the organisation's server adds no AI marks."
"""What the app is told when content goes without its mark because the server adds none (`provenance_off`)."""
_MARKING_OFF_DETAIL: Final = "marking switched off on the server"
_UNSIGNED_MESSAGE: Final = "Placed without an AI mark: this device could not sign it."
"""What the app is told on the person's own AI when this device could not sign the record or keep it (`provenance_unsigned`)."""
_UNSIGNED_DETAIL: Final = "this device could not sign the record"
_POLICY_UNREAD_MESSAGE: Final = "The organisation's marking rule could not be read: placed only with its signed record."
"""What the app is told when the marking rule could not be read and none was kept (`provenance_policy_unread`)."""


def marking_switched_off(backend: ProvenanceBackend, error: BaseException) -> bool:
    """Whether the server the person signed in to (the module's `ServerBackend`) answered that it adds no AI marks: 503 with the
    code `provenance_off`, exactly, which the gateway gives while its provenance module is not switched on (a recorded setting).
    Any other fault, a 404 too, and any answer of a host's own backend, is not. TypeScript: `markingSwitchedOff` (internal)."""
    return (
        isinstance(backend, ServerBackend)
        and isinstance(error, FadenstackApiError)
        and error.status == 503
        and error.code == "provenance_off"
    )


async def _sign(  # noqa: PLR0917 - as TypeScript's
    ctx: PlaceContext,
    content: str | bytes,
    media_type: str,
    edit_kind: EditKind,
    receipt: ReceiptNote | None,
    receipt_id: str | None,
) -> SignedRecord | _Signing | None:
    """The server's signed record of the placement, by the content's hash only -- and for HTML and Markdown the hash of the
    text a reader sees, so the words copied out of the host find it; None when it did not sign one, `MARKING_OFF` when the
    server says marking is switched off there, and `UNSIGNED` when the person's own AI's device could not sign it."""
    sha = await text_sha256(content) if isinstance(content, str) else await bytes_sha256(content)
    text_sha = await reader_text_sha256(content, media_type) if isinstance(content, str) else None
    # The agent's model writes its text, not its pictures.
    if isinstance(receipt, SignedReceiptNote) and receipt.receipt.model.id:
        model: str | None = receipt.receipt.model.id
    else:
        model = None if is_image(media_type) else ctx.model
    request = RecordRequest(
        content_sha256=sha,
        media_type=media_type,
        edit_kind=edit_kind,
        **({"text_sha256": text_sha} if text_sha else {}),
        **({"receipt_id": receipt_id} if receipt_id is not None else {}),
        **({"model": model} if model else {}),
    )
    try:
        async with asyncio.timeout(_SIGN_TIMEOUT):
            signed = await ctx.backend.sign_record(request)
        # Marks carry the id: one that is not the server's kind of id is no record to carry.
        if is_record_id(getattr(getattr(signed, "record", None), "id", None)):
            return signed
        return _Signing.UNSIGNED if ctx.own_ai else None
    except Exception as error:
        if marking_switched_off(ctx.backend, error):
            return _Signing.MARKING_OFF
        return _Signing.UNSIGNED if ctx.own_ai else None


def _to_outcome(layer: MarkLayer, outcome: MarkOutcome, counts: bool) -> _Outcome:
    """The outcome as reported, with what only the transcript keeps."""
    return _Outcome(
        layer=layer,
        method=outcome.method,
        applied=outcome.applied,
        reason=outcome.reason if not outcome.applied and outcome.reason else None,
        verified=outcome.verified if outcome.applied and outcome.verified is not None else None,
        detail=outcome.detail if outcome.detail else None,
        counts=counts,
    )


def _sort_by_layer(outcomes: Sequence[_Outcome]) -> list[_Outcome]:
    return [o for _, o in sorted(enumerate(outcomes), key=lambda pair: (MARK_LAYERS.index(pair[1].layer), pair[0]))]


async def _classify(
    classifier: EditClassifier | None, policy: ResolvedPolicy, given: EditClassification
) -> tuple[EditKind, _Classified | None]:
    """The classifier's decision, as the transcript keeps it: on the device only."""
    declared = given.declared
    if classifier is None or not isinstance(given.content, str):
        return declared, None
    try:
        decision = await settle(classifier.classify(given))
    except Exception:
        return declared, _Classified(from_=declared, to=declared, reason="the classifier failed")
    if decision is None or not is_edit_kind(decision.kind) or decision.kind == declared:
        return declared, None
    reason = js_trim(decision.reason)[:200] if decision.reason is not None else ""
    reason_or_none = reason or None
    # Lowering to an exempt kind needs a reason; without one the tool's kind stands.
    lowers = decision.kind in policy.exempt_edit_kinds and declared not in policy.exempt_edit_kinds
    if lowers and not reason_or_none:
        return declared, _Classified(from_=declared, to=declared, reason=f"{decision.kind.value} without a reason: not taken")
    return decision.kind, _Classified(from_=declared, to=decision.kind, reason=reason_or_none)


_PERSONAL: Final = {
    PersonalDataKind.EMAIL: "e-mail address",
    PersonalDataKind.PHONE: "phone number",
    PersonalDataKind.IBAN: "IBAN",
    PersonalDataKind.IP_ADDRESS: "IP address",
    PersonalDataKind.KNOWN: "a known value",
}


def _js_string(value: ExtensionValue) -> str:
    """JavaScript's `String(value)` for a string, a boolean or a finite number."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e21:
        return str(int(value))
    return str(value)


async def _enrich(enrichers: Sequence[RecordEnricher], context: EnrichmentContext) -> tuple[dict[str, ExtensionValue], list[str]]:
    """The enrichers' facts under their namespaces (`com.example.matter`); what is outside, malformed, too long or looks
    personal is dropped and said why, as the .NET SDK says it."""
    facts: dict[str, ExtensionValue] = {}
    dropped: list[str] = []
    for enricher in enrichers:
        namespace = getattr(enricher, "namespace", None)
        space = js_trim(namespace) if isinstance(namespace, str) else ""
        if _NAMESPACE.fullmatch(space) is None or any(space == r or space.startswith(f"{r}.") for r in _RESERVED):
            dropped.append(f"{space}: not a namespace of the integrator's own")
            continue
        try:
            given = await settle(enricher.enrich(context))
        except Exception as error:
            dropped.append(f"{space}: failed ({_error_name(error)})")
            continue
        for key, value in (given or {}).items():
            name = f"{space}.{key}"
            scalar = isinstance(value, (str, bool)) or (
                isinstance(value, (int, float)) and math.isfinite(value)  # pyright: ignore[reportUnnecessaryIsInstance]
            )
            text = _js_string(value) if scalar else ""
            found = find_personal_data(text)[0] if scalar and find_personal_data(text) else None
            if _FACT_NAME.fullmatch(key) is None:
                dropped.append(f"{name}: outside {space}")
            elif not scalar or len(text) == 0 or len(text) > 200:
                dropped.append(f"{name}: empty or longer than 200 characters")
            elif found is not None:
                dropped.append(f"{name}: looks like personal data ({_PERSONAL[found.kind]})")
            else:
                facts[name] = value
    return facts, dropped


def _error_name(error: BaseException) -> str:
    return type(error).__name__


def _supports(marker: ContentMarker, sink: SinkInfo, media_type: str) -> bool:
    try:
        return bool(marker.supports(sink, media_type))
    except Exception:
        return False


async def _read_sink(sink: SinkInfo) -> str | bytes | None:
    if sink.read_back is None:
        return None
    try:
        return await settle(sink.read_back())
    except Exception:
        return None


def _check_request(request: PlaceRequest) -> None:
    if not isinstance(request.content, (str, bytes)):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError("Content is text or bytes.")
    if not isinstance(request.media_type, str):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError("Content needs its media type.")
    if not js_trim(request.media_type):
        raise ValueError("Content needs its media type.")
    sink = request.sink
    if not isinstance(sink.kind, str) or not isinstance(sink.carries, (list, tuple)):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError("A sink needs a kind and what it carries (carries: [] for nothing).")
    if not js_trim(sink.kind):
        raise ValueError("A sink needs a kind and what it carries (carries: [] for nothing).")
    if request.edit_kind is not None and not is_edit_kind(request.edit_kind):
        raise ValueError(f"Not an edit kind: '{request.edit_kind}'.")
