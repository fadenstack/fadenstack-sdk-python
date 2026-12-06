"""The provenance routes, receipts and checks. TypeScript: `test/provenance.test.ts`.

Adaptations: the requests are the contract's models (`RecordRequest`, `VerifyRequest`, `PlacementReport`), and a bad request is
a `ValueError` (TypeScript: a `TypeError`); an edit kind that is none is made with `model_construct`, since the model itself
refuses it; what the schemas check is the model's JSON (`model_dump`), as it goes over the wire.
"""

import base64
import json
import re

import pytest

from fadenstack.client.auth.tokens import StaticTokenProvider
from fadenstack.client.chat.types import EventUpdate, FinishUpdate, ReceiptUpdate, UserMessage
from fadenstack.client.client import FadenstackClient
from fadenstack.client.errors import FadenstackApiError
from fadenstack.client.provenance.contract import (
    EditKind,
    OnMissing,
    PlacementReport,
    ProvenancePolicy,
    ReceiptKind,
    RecordRequest,
    VerifyRequest,
    VerifyVerdict,
)
from fadenstack.client.provenance.hash import text_sha256
from fadenstack.client.provenance.receipts import (
    ReferenceReceiptNote,
    SignedReceiptNote,
    UnsignedReceiptNote,
    read_receipt_event,
    read_receipt_header,
    receipt_id_of,
)
from fadenstack.testing import FakeAgent, FakeGateway, FakeProvenanceOptions
from fadenstack.testing.fake_gateway import FakePlacement

from .json_schema import Schema, contract_schema, validate
from .signed_in import collect, login, signed_in


async def writer(provenance: FakeProvenanceOptions | None = None) -> tuple[FakeGateway, FadenstackClient]:
    gateway = FakeGateway(agents=[FakeAgent(slug="writer")], provenance=provenance)
    return gateway, await signed_in(gateway, "writer")


def agent_record_request_schema() -> Schema:
    """The record request schema as the agents' route takes it: the agent is the route's."""
    schema = contract_schema("record-request")
    del schema["properties"]["agent"]
    return schema


def written(text: str) -> list[UserMessage]:
    return [UserMessage(role="user", content=text)]


async def test_reads_the_policy_completed_with_the_contracts_defaults() -> None:
    _, client = await writer(FakeProvenanceOptions(policy=ProvenancePolicy(on_missing=OnMissing.REFUSE, short_text_tokens=120)))
    assert client.agent is not None
    policy = (await client.agent.provenance.policy()).model_dump(mode="json")
    assert policy == {
        "on_missing": "refuse",
        "short_text_tokens": 120,
        "exempt_edit_kinds": ["translated", "corrected", "formatted", "extracted"],
        "internal_technical": False,
        "visible_label": False,
        "output_log": False,
    }
    assert validate(contract_schema("provenance-policy"), policy) == []


async def test_signs_a_record_by_the_contents_hash_and_keeps_the_signed_record_as_it_came() -> None:
    gateway, client = await writer()
    assert client.agent is not None
    sha = await text_sha256("Dear Ms Huber, the pump is due for a seal check.")
    signed = await client.agent.provenance.sign_record(
        RecordRequest(content_sha256=sha, media_type="text/html", edit_kind=EditKind.GENERATED, receipt_id="r-1")
    )
    sent = next(r for r in gateway.requests if r.path == "/v1/agents/writer/provenance/records")
    assert sent.body == {"content_sha256": sha, "media_type": "text/html", "edit_kind": "generated", "receipt_id": "r-1"}
    assert validate(agent_record_request_schema(), sent.body) == []
    assert "Huber" not in json.dumps(sent.body)  # the hash only, never the content
    assert validate(contract_schema("signed-record"), signed.model_dump(mode="json")) == []
    assert signed == gateway.provenance_records[0].signed
    assert (signed.record.edit_kind, signed.record.receipt_id) == ("generated", "r-1")
    assert "trainedAlgorithmicMedia" in signed.record.digital_source_type


async def test_sends_the_hash_of_the_text_a_reader_sees_beside_the_contents_and_the_record_finds_the_copied_words() -> None:
    gateway, client = await writer()
    assert client.agent is not None
    html = "<p>Dear Ms <b>Huber</b>, the pump is due.</p>"
    plain = "Dear Ms Huber, the pump is due."
    signed = await client.agent.provenance.sign_record(
        RecordRequest(
            content_sha256=await text_sha256(html),
            text_sha256=await text_sha256(plain),
            media_type="text/html",
            edit_kind=EditKind.GENERATED,
        )
    )
    sent = next(r for r in gateway.requests if r.path == "/v1/agents/writer/provenance/records")
    assert sent.body == {
        "content_sha256": await text_sha256(html),
        "text_sha256": await text_sha256(plain),
        "media_type": "text/html",
        "edit_kind": "generated",
    }
    assert validate(agent_record_request_schema(), sent.body) == []
    assert validate(contract_schema("signed-record"), signed.model_dump(mode="json")) == []
    assert signed.record.text_hash is not None
    assert re.fullmatch(r"[0-9a-f]{64}", signed.record.text_hash)
    found = await client.agent.provenance.verify(VerifyRequest(text=plain))
    assert [found.verdict, found.findings[0].record_id] == ["ai-generated", signed.record.id]


async def test_refuses_a_request_that_is_not_a_hash_or_names_no_edit_kind_before_it_goes_out() -> None:
    gateway, client = await writer()
    assert client.agent is not None
    provenance = client.agent.provenance
    with pytest.raises(ValueError, match="content_sha256"):
        await provenance.sign_record(
            RecordRequest(content_sha256="the text itself", media_type="text/plain", edit_kind=EditKind.GENERATED)
        )
    with pytest.raises(ValueError, match="text_sha256"):
        await provenance.sign_record(
            RecordRequest(content_sha256="a" * 64, text_sha256="the text", media_type="text/html", edit_kind=EditKind.GENERATED)
        )
    made_up = RecordRequest.model_construct(content_sha256="a" * 64, media_type="text/plain", edit_kind="made-up")
    with pytest.raises(ValueError, match="Not an edit kind"):
        await provenance.sign_record(made_up)
    assert gateway.provenance_records == []


async def test_reports_a_placement_in_the_contracts_shape() -> None:
    gateway, client = await writer()
    assert client.agent is not None
    report = PlacementReport.model_validate(
        {
            "record_id": "3f2c8a8e-0000-4000-8000-000000000001",
            "tool": "fill_field",
            "sink_kind": "html.editor",
            "media_type": "text/html",
            "edit_kind": "generated",
            "length_class": "medium",
            "layers": [
                {"layer": "metadata", "method": "html-title", "applied": True},
                {"layer": "watermark", "method": "none", "applied": False, "reason": "runtime-without-watermark"},
            ],
        }
    )
    await client.agent.provenance.report_placement(report)
    assert gateway.placements == [FakePlacement(agent="writer", report=report)]
    assert validate(contract_schema("placement-report"), report.model_dump(mode="json", exclude_unset=True)) == []


async def test_says_when_the_server_has_no_provenance_module_or_its_service_is_down() -> None:
    _, without = await writer(FakeProvenanceOptions(enabled=False))
    assert without.agent is not None
    with pytest.raises(FadenstackApiError) as missing:
        await without.agent.provenance.policy()
    assert missing.value.status == 404
    _, down = await writer(FakeProvenanceOptions(down=True))
    assert down.agent is not None
    with pytest.raises(FadenstackApiError) as unavailable:
        await down.agent.provenance.policy()
    assert (unavailable.value.status, unavailable.value.code) == (503, "provenance_unavailable")


# -- the server's provenance routes ----------------------------------------------------------------------


async def test_lists_the_anchors_in_the_contracts_shape() -> None:
    _, client = await writer()
    anchors = await client.provenance.anchors()
    assert validate(contract_schema("anchors"), anchors.model_dump(mode="json")) == []
    assert "BEGIN CERTIFICATE" in anchors.signing_chains[0]


async def test_checks_content_against_the_records_keeping_nothing_an_agents_client_on_its_agents_route() -> None:
    gateway, client = await writer()
    assert client.agent is not None
    text = "The pump P-200 is due for a seal check next week."
    signed = await client.agent.provenance.sign_record(
        RecordRequest(content_sha256=await text_sha256(text), media_type="text/plain", edit_kind=EditKind.GENERATED)
    )
    found = await client.provenance.verify(VerifyRequest(text=f"  {text.replace(' ', chr(10))} "))  # reflowed: the same text
    assert validate(contract_schema("verify-result"), found.model_dump(mode="json")) == []
    assert found.verdict == VerifyVerdict.AI_GENERATED
    assert [(f.found, f.record_id) for f in found.findings] == [(True, signed.record.id)]
    assert (await client.agent.provenance.verify(VerifyRequest(text="Something a person wrote."))).verdict == "no-mark-found"
    assert [r.path for r in gateway.requests if r.path.endswith("/verify")] == [
        "/v1/agents/writer/provenance/verify",
        "/v1/agents/writer/provenance/verify",
    ]


async def test_checks_on_the_users_route_for_a_client_without_an_agent_which_refuses_an_agent_token() -> None:
    gateway = FakeGateway(agents=[FakeAgent(slug="writer")])
    token = await login(gateway)
    user = FadenstackClient(server_url=gateway.server_url, credentials=StaticTokenProvider(token), transport=gateway.transport)
    file = base64.b64encode(b"not a picture of ours").decode()
    assert (await user.provenance.verify(VerifyRequest(file=file, media_type="image/png"))).verdict == "no-mark-found"
    assert gateway.requests[-1].path == "/v1/provenance/verify"
    agent, tokens = FadenstackClient.for_agent(server_url=gateway.server_url, agent="writer", transport=gateway.transport)
    await tokens.sign_in(token)
    with_agent_token = FadenstackClient(server_url=gateway.server_url, credentials=tokens, transport=gateway.transport)
    with pytest.raises(FadenstackApiError) as refused:
        await with_agent_token.provenance.verify(VerifyRequest(text="x"))
    assert (refused.value.status, refused.value.code) == (403, "agent_token_not_allowed")
    assert (await agent.provenance.verify(VerifyRequest(text="x"))).verdict == "no-mark-found"


async def test_refuses_a_check_of_both_a_text_and_a_file_or_of_a_file_without_its_media_type_before_it_goes_out() -> None:
    gateway, client = await writer()
    with pytest.raises(ValueError, match="either a text or a file"):
        await client.provenance.verify(VerifyRequest(text="a", file="Yg=="))
    with pytest.raises(ValueError, match="either a text or a file"):
        await client.provenance.verify(VerifyRequest())
    with pytest.raises(ValueError, match="media_type"):
        await client.provenance.verify(VerifyRequest(file="Yg=="))
    assert not any(r.path.endswith("/verify") for r in gateway.requests)


# -- receipts ---------------------------------------------------------------------------------------------


async def test_come_at_the_end_of_a_streamed_answer_as_an_event_and_as_a_receipt() -> None:
    gateway, client = await writer(FakeProvenanceOptions(receipts=True))
    updates = await collect(client.chat.stream(written("Write the reply.")))
    receipt = next(u for u in updates if isinstance(u, ReceiptUpdate))
    note = receipt.receipt
    assert isinstance(note, SignedReceiptNote)
    assert (note.status, note.receipt.id, note.receipt.kind) == ("signed", gateway.receipts[0].id, ReceiptKind.TEXT)
    assert updates.index(receipt) > next(i for i, u in enumerate(updates) if isinstance(u, FinishUpdate))
    assert any(isinstance(u, EventUpdate) and u.event.name == "faden.provenance" for u in updates)
    signed = {"receipt": note.receipt.model_dump(mode="json"), "signature": note.signature}
    assert validate(contract_schema("signed-receipt"), signed) == []


async def test_are_unsigned_with_the_reason_when_the_server_could_not_sign_one() -> None:
    _, client = await writer(FakeProvenanceOptions(receipts=True, down=True))
    updates = await collect(client.chat.stream(written("Write the reply.")))
    assert next(u for u in updates if isinstance(u, ReceiptUpdate)) == ReceiptUpdate(UnsignedReceiptNote("server-unavailable"))


async def test_are_named_in_a_header_when_the_answer_is_not_streamed() -> None:
    gateway, client = await writer(FakeProvenanceOptions(receipts=True))
    answer = await client.chat.complete(written("Write the reply."))
    assert answer.receipts == [ReferenceReceiptNote(gateway.receipts[0].id)]


async def test_are_none_where_the_server_sends_none() -> None:
    _, client = await writer()
    assert not any(isinstance(u, ReceiptUpdate) for u in await collect(client.chat.stream(written("Hi"))))
    assert (await client.chat.complete(written("Hi"))).receipts == []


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
