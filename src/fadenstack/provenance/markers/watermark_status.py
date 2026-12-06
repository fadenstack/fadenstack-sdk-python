"""Whether the content carries a watermark, from what the server said made it. TypeScript: `@fadenstack/provenance`
`markers/watermarkStatus.ts`. .NET: `WatermarkStatus`."""

from __future__ import annotations

from fadenstack.client import (
    MarkLayer,
    ReasonCode,
    ReceiptNote,
    TextWatermark,
    is_reason_code,
    receipt_id_of,
)
from fadenstack.client.provenance.contract import WatermarkApplied
from fadenstack.client.provenance.receipts import ReferenceReceiptNote, SignedReceiptNote, UnsignedReceiptNote
from fadenstack.provenance.content import bare_type, is_image
from fadenstack.provenance.types import EndpointLayer, MarkOutcome, PlacedContent, ProvenanceRecord, SinkInfo

__all__ = ["WatermarkStatus", "watermark_of"]


def watermark_of(
    receipt: ReceiptNote | None, media_type: str, short_text: bool, endpoint: EndpointLayer | None = None
) -> MarkOutcome:
    """Whether the content carries a watermark, from what the server said made it: text is watermarked by the model as it is
    written (from `short_text_tokens` on), a picture by the server before it leaves. Nothing on the device can watermark or
    detect one, so this only reports, and never says `verified`. The methods: `vllm-<algorithm>` (a local model's runtime),
    `upstream-<vendor>` (a remote provider's own mark), the engine's algorithm, `trustmark` (a picture); `model` when the text
    carries none."""
    if is_image(media_type):
        # The gateway marks every picture it makes before it leaves, or refuses it: a picture with its receipt has one.
        if receipt_id_of(receipt) is not None:
            return MarkOutcome(applied=True, method="trustmark", detail="picture with a receipt")
        return MarkOutcome(applied=False, method="trustmark", detail="no receipt")
    if short_text:
        return MarkOutcome(applied=False, method="endpoint" if endpoint else "model", reason=ReasonCode.SHORT_TEXT)
    if endpoint:
        return _of_endpoint(endpoint)
    if receipt is None:
        return MarkOutcome(applied=False, method="model", detail="no receipt")
    if isinstance(receipt, UnsignedReceiptNote):
        reason = ReasonCode(receipt.reason) if is_reason_code(receipt.reason) else ReasonCode.SERVER_UNAVAILABLE
        return MarkOutcome(applied=False, method="model", reason=reason, detail="unsigned answer")
    if isinstance(receipt, ReferenceReceiptNote):
        return MarkOutcome(applied=False, method="model", detail="receipt without its details")
    assert isinstance(receipt, SignedReceiptNote)  # noqa: S101
    watermark = receipt.receipt.watermark
    if watermark.applied == WatermarkApplied.MODEL:
        return MarkOutcome(applied=True, method=f"vllm-{watermark.algorithm if watermark.algorithm is not None else 'gumbel'}")
    if watermark.applied == WatermarkApplied.ENGINE:
        return MarkOutcome(applied=True, method=watermark.algorithm if watermark.algorithm is not None else "engine")
    if watermark.applied == WatermarkApplied.UPSTREAM:
        return MarkOutcome(applied=True, method=f"upstream-{watermark.vendor if watermark.vendor is not None else 'vendor'}")
    return MarkOutcome(applied=False, method="model", reason=watermark.reason)


def _of_endpoint(endpoint: EndpointLayer) -> MarkOutcome:
    """Without a server: the person's endpoint's watermark, which the agent relies on and never claims. Applied only where the
    provider marks by default or the server said so for this answer (`x-watermark`); not possible where the runtime has none or
    the sampling was deterministic; otherwise not claimed, with why. .NET: `WatermarkStatus.OfEndpoint`."""
    method = f"endpoint-{endpoint.server}"
    answer = endpoint.answer
    if answer is not None and answer.deterministic:
        return MarkOutcome(applied=False, method=method, reason=ReasonCode.NO_WATERMARK_GREEDY, detail="deterministic sampling")
    if answer is not None and answer.confirmed is True:
        return MarkOutcome(applied=True, method=method, detail="the endpoint said this answer is watermarked")
    status = endpoint.connection.status
    if status == TextWatermark.MARKS and (answer is None or answer.confirmed is not False):
        return MarkOutcome(applied=True, method=method, detail="relied on: the provider marks text by default")
    if status == TextWatermark.NEVER:
        return MarkOutcome(applied=False, method=method, reason=ReasonCode.RUNTIME_WITHOUT_WATERMARK)
    if answer is not None and answer.confirmed is False:
        return MarkOutcome(
            applied=False,
            method=method,
            reason=ReasonCode.NO_WATERMARK_REMOTE_MODEL,
            detail="the endpoint said this answer is not watermarked",
        )
    if status == TextWatermark.IF_OPERATOR_CONFIGURED:
        return MarkOutcome(applied=False, method=method, detail="not claimed: only if the server's operator configured it")
    if status == TextWatermark.IF_ACCOUNT_ENABLED:
        return MarkOutcome(applied=False, method=method, detail="not claimed: only if the account turned it on")
    return MarkOutcome(applied=False, method=method, detail="not claimed: not known for this endpoint")


class WatermarkStatus:
    """Records whether the content carries a watermark, from the receipt (`watermark_of`); it never watermarks itself."""

    name: str = "watermark-status"
    layer: MarkLayer = MarkLayer.WATERMARK
    carrier: bool = True

    def supports(self, sink: SinkInfo, media_type: str) -> bool:
        kind = bare_type(media_type)
        return is_image(kind) or kind.startswith("text/") or kind == "application/xhtml+xml"

    def attach(self, placed: PlacedContent, record: ProvenanceRecord) -> MarkOutcome:
        return watermark_of(record.receipt, placed.media_type, placed.short_text, record.endpoint)
