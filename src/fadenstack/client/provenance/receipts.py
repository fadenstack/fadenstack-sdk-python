"""The receipts of an answer: the header and the event the gateway names them in, and how they are read. TypeScript:
`@fadenstack/client` `provenance/receipts.ts`."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, ClassVar, Final, Literal, TypeAlias, cast

from pydantic import ValidationError

from fadenstack.client.provenance.contract import GenerationReceipt

__all__ = [
    "RECEIPT_EVENT",
    "RECEIPT_HEADER",
    "ReceiptNote",
    "ReferenceReceiptNote",
    "SignedReceiptNote",
    "UnsignedReceiptNote",
    "read_receipt_event",
    "read_receipt_header",
    "receipt_id_of",
]

RECEIPT_HEADER: Final = "x-faden-provenance"
"""The header the gateway names the receipts of an answer in: one id, or several comma-separated in order (an answer with
pictures has one per picture). A streamed answer's receipt comes as its last event instead."""

RECEIPT_EVENT: Final = "faden.provenance"
"""The gateway's event with an answer's signed receipt, at the end of a streamed answer."""


@dataclass(frozen=True, slots=True)
class SignedReceiptNote:
    """The signed receipt (the stream's last event). TypeScript: `ReceiptNote` with `status: "signed"`."""

    status: ClassVar[Literal["signed"]] = "signed"
    receipt: GenerationReceipt
    signature: str
    timestamp: str | None = None


@dataclass(frozen=True, slots=True)
class ReferenceReceiptNote:
    """Only the receipt's id (the `x-faden-provenance` header of an answer that was not streamed, or of pictures).
    TypeScript: `ReceiptNote` with `status: "reference"`."""

    status: ClassVar[Literal["reference"]] = "reference"
    receipt_id: str
    """TypeScript: `receiptId`."""


@dataclass(frozen=True, slots=True)
class UnsignedReceiptNote:
    """That no receipt could be signed, and why. TypeScript: `ReceiptNote` with `status: "unsigned"`."""

    status: ClassVar[Literal["unsigned"]] = "unsigned"
    reason: str


ReceiptNote: TypeAlias = SignedReceiptNote | ReferenceReceiptNote | UnsignedReceiptNote
"""What the gateway said about the provenance of an answer: its signed receipt (the stream's last event), only the receipt's
id (the `x-faden-provenance` header of an answer that was not streamed, or of pictures), or that no receipt could be signed
and why."""


def receipt_id_of(note: ReceiptNote | None) -> str | None:
    """The receipt's id, when there is one. TypeScript: `receiptIdOf`."""
    if note is None:
        return None
    if isinstance(note, SignedReceiptNote):
        return note.receipt.id
    if isinstance(note, ReferenceReceiptNote):
        return note.receipt_id
    return None


_ID: Final = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def _obj(value: object) -> dict[str, Any] | None:
    return cast("dict[str, Any]", value) if isinstance(value, dict) else None


def read_receipt_event(value: object) -> ReceiptNote | None:
    """The receipt in a `faden.provenance` event's value, or None for a value that is neither shape. TypeScript:
    `readReceiptEvent`.

    The receipt is taken as the server sent it, as TypeScript does (a cast, no check of its fields): a receipt that is
    complete becomes a `GenerationReceipt`, one that is not is kept as far as it goes."""
    v = _obj(value)
    if v is None:
        return None
    receipt = _obj(v.get("receipt"))
    if receipt is not None:
        receipt_id = receipt.get("id")
        signature = v.get("signature")
        if not isinstance(receipt_id, str) or not _ID.fullmatch(receipt_id) or not isinstance(signature, str) or not signature:
            return None
        try:
            held = GenerationReceipt.model_validate(receipt)
        except ValidationError:
            held = GenerationReceipt.model_construct(**receipt)
        timestamp = v.get("timestamp")
        return SignedReceiptNote(held, signature, timestamp if isinstance(timestamp, str) else None)
    if v.get("status") == "unsigned":
        reason = v.get("reason")
        return UnsignedReceiptNote(reason if isinstance(reason, str) and reason else "server-unavailable")
    return None


def read_receipt_header(value: str | None) -> list[ReceiptNote]:
    """The receipts an `x-faden-provenance` header names, in order; none for an empty or missing header. TypeScript:
    `readReceiptHeader`."""
    if not value:
        return []
    ids = [part.strip() for part in value.split(",")]
    return [ReferenceReceiptNote(receipt_id) for receipt_id in ids if _ID.fullmatch(receipt_id)]
