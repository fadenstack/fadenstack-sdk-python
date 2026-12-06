"""The provenance routes, receipts and checks. TypeScript: `test/provenance.test.ts`.

Not yet ported (they need `FakeGateway`, `FadenstackClient`, `AgentResource.provenance`, the server's provenance routes and the
chat client): the group `the agent's provenance routes` (all five cases), the group `the server's provenance routes` (all
three cases), and in `receipts` the cases `come at the end of a streamed answer, as an event and as a receipt`, `are
unsigned, with the reason, when the server could not sign one`, `are named in a header when the answer is not streamed` and
`are none where the server sends none`. The checks of those cases against the schemas use `json_schema.validate`, ported with
the helper.
"""

from fadenstack.client.provenance.receipts import (
    ReferenceReceiptNote,
    SignedReceiptNote,
    UnsignedReceiptNote,
    read_receipt_event,
    read_receipt_header,
    receipt_id_of,
)


def test_are_read_strictly_a_headers_ids_in_order_an_event_of_either_shape_nothing_else() -> None:
    assert read_receipt_header(" r-1, r-2 ,,bad id,") == [ReferenceReceiptNote("r-1"), ReferenceReceiptNote("r-2")]
    assert read_receipt_header(None) == []
    signed = read_receipt_event({"receipt": {"id": "r-3"}, "signature": "a.b.c"})
    assert isinstance(signed, SignedReceiptNote)
    assert signed.status == "signed"
    assert signed.signature == "a.b.c"
    assert signed.receipt.id == "r-3"
    assert read_receipt_event({"receipt": {"id": "r-3"}}) is None  # a receipt without its signature is not one
    assert read_receipt_event({"receipt": None, "status": "unsigned"}) == UnsignedReceiptNote("server-unavailable")
    assert read_receipt_event("r-4") is None
    assert receipt_id_of(ReferenceReceiptNote("r-5")) == "r-5"
    assert receipt_id_of(UnsignedReceiptNote("server-unavailable")) is None
