"""The provenance module on a whole agent over a fake gateway: placing content, arguments that are not content, exempt content,
the policy, the check after a tool, and the extension points. TypeScript: `packages/provenance/test/module.test.ts`.

Not portable: a failed insert that throws something that is no error (a string): Python raises only exceptions, so the case
"`Error` for a throw that is no error" of the failure-code test has no counterpart. `Object.isFrozen(report)`: the observer's
report is a deep copy here (a pydantic model is not frozen), and the test says so with an identity check. The local-policy
warning goes to the `fadenstack.provenance` logger instead of `console.warn` (the test reads the log).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from typing import Any, cast

import pytest

from fadenstack.agents import AgentTool, ToolCallContext, ToolOutput, define_tool
from fadenstack.client import (
    ChatOutcome,
    EditKind,
    FadenstackApiError,
    FadenstackError,
    JsonSchema,
    MarkLayer,
    ProvenancePolicy,
    ReasonCode,
    ToolClass,
    VerifyRequest,
    text_sha256,
)
from fadenstack.client.provenance import OnMissing
from fadenstack.client.provenance.contract import WatermarkApplied, WatermarkStatus
from fadenstack.provenance import (
    EditDecision,
    HtmlAttributeMarker,
    MarkableContent,
    MarkOutcome,
    MemoryBackend,
    ObservedPlacement,
    PlacedContent,
    Placement,
    PlaceRequest,
    ProvenanceEntryTypes,
    ProvenanceReader,
    ProvenanceRecord,
    SinkInfo,
    mark_strings_for,
    provenance_of,
    similarity_classifier,
)
from fadenstack.provenance import module as module_file
from fadenstack.provenance.reader_text import MAX_READER_TEXT_LENGTH
from fadenstack.testing import FakeProvenanceOptions
from fadenstack.testing.fake_gateway import FakeModelRequest, FakeReply

from ..client.json_schema import contract_schema, validate
from .helpers import LONG, Editor, run

_TEXT = JsonSchema(type="object", properties={"text": JsonSchema(type="string")}, required=["text"])


def _dump(model: Any) -> dict[str, Any]:
    return cast("dict[str, Any]", model.model_dump(mode="json", exclude_none=True))


def _layers(placement: Placement[Any]) -> list[dict[str, Any]]:
    return [_dump(layer) for layer in placement.layers]


def _missing(placement: Placement[Any]) -> list[dict[str, Any]]:
    return [{"layer": str(m.layer), "method": m.method, "reason": str(m.reason) if m.reason else None} for m in placement.missing]


def _fill_field(editor: Editor, request: dict[str, Any] | None = None, seen: list[Placement[str]] | None = None) -> AgentTool:
    """A tool that fills a web editor through `place()`, as the Chrome agent's fill_field does."""

    async def invoke(args: dict[str, object], context: ToolCallContext) -> str:
        base = PlaceRequest(content=str(args["text"]), media_type="text/html", sink=editor.sink)
        placement = await provenance_of(context).place(
            dataclasses.replace(base, **(request or {})), lambda marked: editor.insert(str(marked.content))
        )
        if seen is not None:
            seen.append(placement)
        return f"Inserted ({placement.record_id})."

    return define_tool(
        name="fill_field",
        tool_class=ToolClass.WRITE,
        parameters=_TEXT,
        output=ToolOutput(argument="text", media_type="text/html", edit=EditKind.GENERATED),
        run=invoke,
    )


_PLACEMENT_SCHEMA = contract_schema("placement-report")


def _record_request_schema() -> dict[str, Any]:
    schema = contract_schema("record-request")
    del schema["properties"]["agent"]
    return schema


_WATERMARKED = FakeProvenanceOptions(receipts=True, watermark=WatermarkStatus(applied=WatermarkApplied.MODEL, algorithm="gumbel"))
_WATERMARK_NOT_EXPECTED = {"layer": "watermark", "method": "model", "applied": False, "reason": "runtime-without-watermark"}


# -- placing content ---------------------------------------------------------------------------------


async def test_placing_content_signs_a_record_by_the_hash_marks_the_editors_html_and_reports() -> None:
    editor = Editor()
    seen: list[Placement[str]] = []
    r = await run([_fill_field(editor, None, seen)], "fill_field", {"text": f"<p>{LONG}</p>"})
    await r.session.send("Write the reply.")
    placement = seen[0]
    signed = r.gateway.provenance_records[0]
    assert placement.record_id == signed.signed.record.id
    assert placement.signed is True
    assert placement.exempt is False
    assert placement.edit_kind == EditKind.GENERATED
    # The server got the content's hash, never the content.
    assert signed.request == {
        "content_sha256": await text_sha256(f"<p>{LONG}</p>"),
        "text_sha256": await text_sha256(LONG),
        "media_type": "text/html",
        "edit_kind": "generated",
        "receipt_id": r.gateway.receipts[0].id,
        "model": "fake-model",
    }
    assert validate(_record_request_schema(), signed.request) == []
    sent = json.dumps([q.body for q in r.gateway.requests if "/provenance/" in q.path], default=str)
    assert "delivery" not in sent
    # The editor holds the content in a marked element; the mark held.
    record_id = placement.record_id
    assert record_id is not None
    found = [(m.carrier, m.record_id) for m in ProvenanceReader().from_html(editor.html)]
    assert found == [("html-attribute", record_id), ("html-title", record_id)]
    # One paragraph is marked inside it.
    assert editor.html.startswith(f'<p><span data-ai-generated="{record_id}" title="AI-generated {record_id}">The delivery')
    assert editor.html.endswith("</span></p>")
    assert _layers(placement) == [
        {"layer": "metadata", "method": "signed-record", "applied": True},
        {"layer": "metadata", "method": "html-attribute", "applied": True, "verified": True},
        _WATERMARK_NOT_EXPECTED,
    ]
    assert _missing(placement) == [{"layer": "watermark", "method": "model", "reason": "runtime-without-watermark"}]
    # Reported, in the contract's shape, and in the transcript under the turn.
    report = _dump(r.gateway.placements[0].report)
    assert validate(_PLACEMENT_SCHEMA, report) == []
    assert report == {
        "record_id": record_id,
        "tool": "fill_field",
        "sink_kind": "html.editor",
        "media_type": "text/html",
        "edit_kind": "generated",
        "length_class": "medium",
        "layers": _layers(placement),
    }
    entry = r.entries(ProvenanceEntryTypes.PLACED)[0]
    for key, value in {
        "tool": "fill_field",
        "argument": "text",
        "record_id": record_id,
        "signed": True,
        "exempt": False,
        "exempt_because": None,
        "reported": True,
        "receipt_id": r.gateway.receipts[0].id,
        "length_class": "medium",
    }.items():
        assert entry.data[key] == value
    layer = cast("list[dict[str, object]]", entry.data["layers"])[1]
    assert layer == {
        "layer": "metadata",
        "method": "html-attribute",
        "applied": True,
        "reason": None,
        "verified": True,
        "detail": "data-ai-generated, title",
    }
    assert "delivery" not in json.dumps(entry.data, default=str)
    assert r.tool_result() == f"Inserted ({record_id})."


async def test_placing_content_records_what_a_host_keeps_gmail_drops_data_attributes_and_keeps_the_title() -> None:
    editor = Editor(True)
    seen: list[Placement[str]] = []
    r = await run([_fill_field(editor, None, seen)], "fill_field", {"text": LONG})
    await r.session.send("Write the reply.")
    assert "data-ai-generated" not in editor.html
    assert {"layer": "metadata", "method": "html-title", "applied": True, "verified": True} in _layers(seen[0])
    assert _missing(seen[0]) == [{"layer": "watermark", "method": "model", "reason": "runtime-without-watermark"}]


async def test_placing_content_writes_the_title_in_the_users_language_from_the_modules_own_texts() -> None:
    editor = Editor()
    r = await run([_fill_field(editor)], "fill_field", {"text": LONG}, module={"strings": mark_strings_for("de")})
    await r.session.send("Antwort schreiben.")
    record_id = r.gateway.provenance_records[0].signed.record.id
    assert f'title="KI-generiert {record_id}"' in editor.html
    assert [m.carrier for m in ProvenanceReader().from_html(editor.html)] == ["html-attribute", "html-title"]


async def test_placing_content_records_the_watermark_the_receipt_names() -> None:
    editor = Editor()
    seen: list[Placement[str]] = []
    r = await run([_fill_field(editor, None, seen)], "fill_field", {"text": LONG}, provenance=_WATERMARKED)
    await r.session.send("Write the reply.")
    assert {"layer": "watermark", "method": "vllm-gumbel", "applied": True} in _layers(seen[0])
    assert _missing(seen[0]) == []


async def test_placing_content_gives_a_tool_call_the_receipt_of_the_answer_it_came_from_never_an_earlier_one() -> None:
    editor = Editor()
    seen: list[Placement[str]] = []
    calls = 0

    def model(_request: FakeModelRequest) -> FakeReply:
        nonlocal calls
        calls += 1
        if calls == 1:
            return FakeReply(text="First.", tool_calls=[{"name": "fill_field", "arguments": {"text": LONG}}])
        if calls == 2:
            return FakeReply(text="", tool_calls=[{"name": "fill_field", "arguments": {"text": f"{LONG} Again."}}], receipt=False)
        return FakeReply(text="Done.")

    r = await run([_fill_field(editor, None, seen)], "fill_field", {"text": LONG}, provenance=_WATERMARKED, model=model)
    await r.session.send("Write it twice.")
    receipts = [s.request.get("receipt_id") for s in r.gateway.provenance_records]
    assert receipts == [r.gateway.receipts[0].id, None]
    assert {"layer": "watermark", "method": "model", "applied": False} in _layers(seen[1])


async def test_html_longer_than_the_reader_reads_is_recorded_by_its_content_and_placed_with_its_record() -> None:
    # Compliance's blind review (22 Dec): markup longer than the reader reads has no text hash; it is still recorded by its
    # content, signed, and placed with its record.
    html = f"<p>{LONG}</p><!--{'x' * MAX_READER_TEXT_LENGTH}-->"
    editor = Editor()
    r = await run([_fill_field(editor)], "fill_field", {"text": html})
    await r.session.send("Write the reply.")
    signed = r.gateway.provenance_records[0]
    request = signed.request
    assert [request["content_sha256"], request["media_type"], request["edit_kind"]] == [
        await text_sha256(html),
        "text/html",
        "generated",
    ]
    assert "text_sha256" not in request
    record_id = signed.signed.record.id
    report = _dump(r.gateway.placements[0].report)
    assert report["record_id"] == record_id
    assert {"layer": "metadata", "method": "signed-record", "applied": True} in report["layers"]
    assert f'data-ai-generated="{record_id}"' in editor.html


async def test_placing_content_finds_a_record_of_html_or_markdown_by_the_words_a_reader_copies() -> None:
    html = f"<p>Dear Ms <b>Huber</b>,</p><p>{LONG}</p>"
    markdown = f"# Reply\n\nDear Ms **Huber**,\n\n{LONG}"
    copied = f"Dear Ms Huber, {LONG}"

    def write(media_type: str) -> AgentTool:
        async def invoke(args: dict[str, object], context: ToolCallContext) -> str:
            await provenance_of(context).place(
                PlaceRequest(content=str(args["text"]), media_type=media_type, sink=SinkInfo(kind="test.field", carries=[])),
                lambda _marked: "ok",
            )
            return "ok"

        return define_tool(
            name="write_text",
            tool_class=ToolClass.WRITE,
            parameters=_TEXT,
            output=ToolOutput(argument="text", media_type=media_type, edit=EditKind.GENERATED),
            run=invoke,
        )

    editor = Editor()
    in_editor = await run([_fill_field(editor)], "fill_field", {"text": html})
    await in_editor.session.send("Write it.")
    assert in_editor.gateway.provenance_records[0].request["text_sha256"] == await text_sha256(copied)
    agent = in_editor.agent.client.agent
    assert agent is not None
    found = await agent.provenance.verify(VerifyRequest(text=copied))
    assert [found.verdict, found.findings[0].record_id] == [
        "ai-generated",
        in_editor.gateway.provenance_records[0].signed.record.id,
    ]

    md = await run([write("text/markdown")], "write_text", {"text": markdown})
    await md.session.send("Write it.")
    assert md.gateway.provenance_records[0].request["text_sha256"] == await text_sha256(f"Reply {copied}")

    plain = await run([write("text/plain")], "write_text", {"text": copied})
    await plain.session.send("Write it.")
    assert "text_sha256" not in plain.gateway.provenance_records[0].request


class RangeError(Exception):
    """An error with a name of its own, as TypeScript's `RangeError`."""


async def test_placing_content_reports_a_placement_whose_insert_failed_after_the_record_was_signed_and_fails_the_call() -> None:
    def failing(_marked: MarkableContent) -> None:
        raise RangeError("The field is gone.")

    async def invoke(args: dict[str, object], context: ToolCallContext) -> str:
        await provenance_of(context).place(
            PlaceRequest(content=str(args["text"]), media_type="text/html", sink=Editor().sink), failing
        )
        return "inserted"

    tool = define_tool(
        name="fill_field",
        tool_class=ToolClass.WRITE,
        parameters=_TEXT,
        output=ToolOutput(argument="text", media_type="text/html", edit=EditKind.GENERATED),
        run=invoke,
    )
    r = await run([tool], "fill_field", {"text": f"<p>{LONG}</p>"})
    await r.session.send("Write it.")
    assert "The field is gone" in r.tool_result()
    record_id = r.gateway.provenance_records[0].signed.record.id
    report = _dump(r.gateway.placements[0].report)
    assert validate(_PLACEMENT_SCHEMA, report) == []
    assert report["record_id"] == record_id
    # Not written: the engine marks the record so. The error's name only, never its message.
    assert [report["written"], report["failure"]] == [False, "RangeError"]
    assert "gone" not in json.dumps(report)
    assert report["layers"] == [
        {"layer": "metadata", "method": "signed-record", "applied": False},
        {"layer": "metadata", "method": "html-attribute", "applied": False},
        {"layer": "watermark", "method": "model", "applied": False},
    ]
    entry = r.entries(ProvenanceEntryTypes.PLACED)[0].data
    assert entry["record_id"] == record_id
    assert entry["reported"] is True
    assert [layer["detail"] for layer in cast("list[dict[str, str]]", entry["layers"])] == ["insert failed: RangeError"] * 3
    assert r.entries(ProvenanceEntryTypes.UNMARKED) == []


async def test_placing_content_names_a_failed_inserts_error_by_a_short_code_underscore_for_other_characters() -> None:
    named = type("Host error: field gone!", (Exception,), {})

    def failing(_marked: MarkableContent) -> None:
        raise named("Field 'Huber' is gone.")

    async def invoke(args: dict[str, object], context: ToolCallContext) -> str:
        await provenance_of(context).place(
            PlaceRequest(content=str(args["text"]), media_type="text/html", sink=Editor().sink), failing
        )
        return "inserted"

    tool = define_tool(
        name="fill_field",
        tool_class=ToolClass.WRITE,
        parameters=_TEXT,
        output=ToolOutput(argument="text", media_type="text/html", edit=EditKind.GENERATED),
        run=invoke,
    )
    r = await run([tool], "fill_field", {"text": f"<p>{LONG}</p>"})
    await r.session.send("Write it.")
    report = _dump(r.gateway.placements[0].report)
    assert validate(_PLACEMENT_SCHEMA, report) == []
    assert "Huber" not in json.dumps(report)
    assert [report["written"], report["failure"]] == [False, "Host_error:_field_gone_"]


# -- arguments that are not content --------------------------------------------------------------------


def _fill_form(editor: Editor, seen: list[Placement[str]] | None = None) -> AgentTool:
    """A form tool: a text field's value is content, a drop-down option or a check box is not."""

    async def invoke(args: dict[str, object], context: ToolCallContext) -> str:
        placement = await provenance_of(context).place(
            PlaceRequest(content=str(args["value"]), media_type="text/html", sink=editor.sink),
            lambda m: editor.insert(str(m.content)),
        )
        if seen is not None:
            seen.append(placement)
        return "set"

    return define_tool(
        name="fill_form",
        tool_class=ToolClass.WRITE,
        parameters=JsonSchema(type="object", properties={"value": JsonSchema(type="string"), "kind": JsonSchema(type="string")}),
        output=ToolOutput(
            argument="value", media_type="text/html", edit=lambda a: EditKind.GENERATED if a.get("kind") == "text" else None
        ),
        run=invoke,
    )


async def test_arguments_that_are_not_content_put_a_value_the_declaration_says_is_no_content_in_as_it_is() -> None:
    editor = Editor()
    seen: list[Placement[str]] = []
    r = await run([_fill_form(editor, seen)], "fill_form", {"value": LONG, "kind": "option"}, module={"development": True})
    await r.session.send("Pick it.")
    assert r.tool_result() == "set"
    assert editor.html == LONG
    assert seen[0].exempt is True
    assert seen[0].exempt_because == "not-content"
    assert seen[0].signed is False
    assert seen[0].record_id is None
    assert list(seen[0].layers) == []
    assert list(seen[0].missing) == []
    assert r.gateway.provenance_records == []
    assert r.gateway.placements == []
    assert [*r.entries(ProvenanceEntryTypes.PLACED), *r.entries(ProvenanceEntryTypes.UNMARKED)] == []


async def test_arguments_that_are_not_content_marks_the_same_tools_content_and_a_requests_own_kind_makes_it_content() -> None:
    editor = Editor()
    text = await run([_fill_form(editor)], "fill_form", {"value": LONG, "kind": "text"})
    await text.session.send("Fill it.")
    assert "data-ai-generated" in editor.html
    said = Editor()
    seen: list[Placement[str]] = []

    async def invoke(args: dict[str, object], context: ToolCallContext) -> str:
        seen.append(
            await provenance_of(context).place(
                PlaceRequest(content=str(args["value"]), media_type="text/html", sink=said.sink, edit_kind=EditKind.REWRITTEN),
                lambda m: said.insert(str(m.content)),
            )
        )
        return "set"

    tool = define_tool(
        name="fill_form",
        tool_class=ToolClass.WRITE,
        parameters=JsonSchema(type="object", properties={"value": JsonSchema(type="string"), "kind": JsonSchema(type="string")}),
        output=ToolOutput(argument="value", media_type="text/html", edit=lambda _a: None),
        run=invoke,
    )
    r = await run([tool], "fill_form", {"value": LONG, "kind": "option"})
    await r.session.send("Fill it.")
    assert seen[0].signed is True
    assert seen[0].exempt is False
    assert seen[0].edit_kind == EditKind.REWRITTEN


async def test_arguments_that_are_not_content_does_not_record_a_call_as_unmarked_when_it_writes_no_content() -> None:
    tool = define_tool(
        name="tick",
        tool_class=ToolClass.WRITE,
        parameters=JsonSchema(type="object", properties={"value": JsonSchema(type="string"), "kind": JsonSchema(type="string")}),
        output=ToolOutput(
            argument="value", media_type="text/plain", edit=lambda a: None if a.get("kind") == "checkbox" else EditKind.GENERATED
        ),
        run=lambda _args, _context: "ticked",
    )
    r = await run([tool], "tick", {"value": LONG, "kind": "checkbox"}, module={"development": True})
    await r.session.send("Tick it.")
    assert r.tool_result() == "ticked"
    assert r.entries(ProvenanceEntryTypes.UNMARKED) == []
    assert r.gateway.placements == []


# -- exempt content ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "request_fields", "text", "media_type", "because"),
    [
        ("a translation", {"edit_kind": EditKind.TRANSLATED}, LONG, "text/html", "edit-kind"),
        ("code", {}, f'{{"total": 42, "items": ["{LONG}"]}}', "application/json", "code"),
        ("a label", {}, "Approved", "text/html", "label"),
    ],
)
async def test_exempt_content_is_placed_as_it_is_with_no_record_and_recorded_as_exempt(
    name: str, request_fields: dict[str, Any], text: str, media_type: str, because: str
) -> None:
    del name
    editor = Editor()
    seen: list[Placement[str]] = []
    r = await run([_fill_field(editor, {**request_fields, "media_type": media_type}, seen)], "fill_field", {"text": text})
    await r.session.send("Go")
    assert editor.html == text
    assert r.gateway.provenance_records == []
    assert seen[0].exempt is True
    assert seen[0].signed is False
    assert seen[0].record_id is None
    assert seen[0].reason == ReasonCode.EXEMPT_EDIT
    assert seen[0].exempt_because == because
    assert list(seen[0].missing) == []
    report = _dump(r.gateway.placements[0].report)
    assert "record_id" not in report
    assert report["layers"] == [{"layer": "metadata", "method": "record", "applied": False, "reason": "exempt-edit"}]
    assert validate(_PLACEMENT_SCHEMA, report) == []
    data = r.entries(ProvenanceEntryTypes.PLACED)[0].data
    assert data["exempt"] is True
    assert data["exempt_because"] == because
    assert data["record_id"] is None


async def test_exempt_content_short_text_is_not_exempt_it_gets_a_record_and_its_marks() -> None:
    editor = Editor()
    seen: list[Placement[str]] = []
    r = await run([_fill_field(editor, None, seen)], "fill_field", {"text": "Thanks, see you on Friday."})
    await r.session.send("Go")
    assert len(r.gateway.provenance_records) == 1
    assert "data-ai-generated" in editor.html
    assert seen[0].exempt is False
    assert seen[0].signed is True
    assert list(seen[0].missing) == []
    assert {"layer": "watermark", "method": "model", "applied": False, "reason": "short-text"} in _layers(seen[0])
    assert r.gateway.placements[0].report.length_class == "short"


async def test_exempt_content_follows_the_agents_policy_a_lower_threshold_expects_the_watermark_sooner() -> None:
    editor = Editor()
    seen: list[Placement[str]] = []
    r = await run(
        [_fill_field(editor, None, seen)],
        "fill_field",
        {"text": "Thanks, see you on Friday."},
        policy=ProvenancePolicy(short_text_tokens=2),
    )
    await r.session.send("Go")
    assert _missing(seen[0]) == [{"layer": "watermark", "method": "model", "reason": "runtime-without-watermark"}]


# -- the policy ----------------------------------------------------------------------------------------

_NOWHERE = SinkInfo(kind="crm.note", container=True, carries=[])


def _add_note(media_type: str, sink: SinkInfo, inserted: list[object], seen: list[object] | None = None) -> AgentTool:
    async def invoke(args: dict[str, object], context: ToolCallContext) -> str:
        placement = await provenance_of(context).place(
            PlaceRequest(content=str(args["text"]), media_type=media_type, sink=sink),
            lambda m: inserted.append(m.content),
        )
        if seen is not None:
            seen.append(placement)
        return "ok"

    return define_tool(
        name="add_note",
        tool_class=ToolClass.WRITE,
        parameters=_TEXT,
        output=ToolOutput(argument="text", media_type=media_type, edit=EditKind.GENERATED),
        run=invoke,
    )


async def test_the_policy_records_a_layer_that_is_not_possible_by_default_and_places_the_content() -> None:
    inserted: list[object] = []
    r = await run([_add_note("text/plain", _NOWHERE, inserted)], "add_note", {"text": LONG})
    await r.session.send("Note it.")
    assert inserted == [LONG]
    layers = [_dump(layer) for layer in r.gateway.placements[0].report.layers]
    assert {"layer": "metadata", "method": "host", "applied": False, "reason": "sink-cannot-carry"} in layers


async def test_the_policy_refuses_with_refuse_telling_the_model_and_the_user_why_and_places_signs_and_reports_nothing() -> None:
    inserted: list[object] = []
    r = await run(
        [_add_note("text/plain", _NOWHERE, inserted)],
        "add_note",
        {"text": LONG},
        policy=ProvenancePolicy(on_missing=OnMissing.REFUSE),
    )
    result = await r.session.send("Note it.")
    assert inserted == []
    assert r.tool_result() == (
        "Error: Not written: this agent only places content it can mark as AI-generated, and here "
        "this place cannot carry a machine-readable mark; the model's runtime does not watermark text."
    )
    data = r.entries(ProvenanceEntryTypes.REFUSED)[0].data
    assert data["tool"] == "add_note"
    assert data["argument"] == "text"
    assert data["missing"] == [
        {"layer": "metadata", "method": "host", "reason": "sink-cannot-carry"},
        {"layer": "watermark", "method": "model", "reason": "runtime-without-watermark"},
    ]
    assert any(n.outcome == "provenance_refused" and n.stage == "tool" and n.category == "provenance" for n in result.notices)
    assert r.gateway.provenance_records == []  # refused before anything was signed
    assert r.gateway.placements == []
    assert r.entries(ProvenanceEntryTypes.PLACED) == []


async def test_the_policy_refuses_when_the_server_cannot_sign_a_record_whatever_on_missing_says_and_tells_the_app() -> None:
    # 0.3.4: the signed record is required; on_missing decides only for the other layers.
    editor = Editor()
    seen: list[Placement[str]] = []
    recorded = await run([_fill_field(editor, None, seen)], "fill_field", {"text": LONG}, provenance=_WATERMARKED)
    recorded.gateway.set_provenance_down(True)
    result = await recorded.session.send("Write it.")  # the policy says "record" (the default)
    assert seen == []
    assert LONG not in editor.html  # nothing unmarked was written
    assert recorded.tool_result() == (
        "Error: Not written: this agent only places content it can mark as AI-generated, and here "
        "the provenance service could not sign a record of it."
    )
    refusal = recorded.entries(ProvenanceEntryTypes.REFUSED)[0].data
    assert refusal["tool"] == "fill_field"
    assert refusal["missing"] == [{"layer": "metadata", "method": "signed-record", "reason": "server-unavailable"}]
    assert any(n.outcome == "provenance_refused" and n.stage == "tool" and n.category == "provenance" for n in result.notices)
    assert recorded.entries(ProvenanceEntryTypes.PLACED) == []
    assert recorded.gateway.placements == []
    refused = await run(
        [_fill_field(Editor())],
        "fill_field",
        {"text": LONG},
        policy=ProvenancePolicy(on_missing=OnMissing.REFUSE),
        provenance=_WATERMARKED,
    )
    await refused.session.send("While the server is up: the policy is known.")  # placed
    refused.gateway.set_provenance_down(True)
    await refused.session.send("Write it.")
    # The unsigned receipt is known first: refused before a record is asked for.
    assert "the answer's receipt could not be signed" in refused.tool_result()
    assert len([q for q in refused.gateway.requests if q.path.endswith("/provenance/records")]) == 1  # the first turn's


async def test_the_policy_refuses_with_refuse_when_only_the_record_cannot_be_signed() -> None:
    inserted: list[object] = []

    class Down(MemoryBackend):
        async def sign_record(self, request: Any) -> Any:
            raise RuntimeError("the signer is down")

    # Receipts are signed, records are not: a signer that fails.
    backend = Down(ProvenancePolicy(on_missing=OnMissing.REFUSE))
    r = await run(
        [_add_note("text/html", Editor().sink, inserted)],
        "add_note",
        {"text": LONG},
        provenance=_WATERMARKED,
        module={"backend": backend},
    )
    await r.session.send("Note it.")
    assert inserted == []
    assert r.tool_result() == (
        "Error: Not written: this agent only places content it can mark as AI-generated, and here "
        "the provenance service could not sign a record of it."
    )
    assert backend.reports == []
    assert r.entries(ProvenanceEntryTypes.REFUSED)[0].data["missing"] == [
        {"layer": "metadata", "method": "signed-record", "reason": "server-unavailable"}
    ]


async def test_the_policy_places_without_the_mark_when_the_signed_in_server_has_marking_switched_off() -> None:
    editor = Editor()
    seen: list[Placement[str]] = []
    r = await run([_fill_field(editor, None, seen)], "fill_field", {"text": LONG}, provenance=_WATERMARKED)
    r.gateway.set_provenance_off(True)
    result = await r.session.send("Write it.")
    assert editor.html == LONG  # placed as it is: no record, no mark
    assert (seen[0].marking_off, seen[0].unsigned, seen[0].signed, seen[0].record_id) == (True, False, False, None)
    assert {"layer": "metadata", "method": "signed-record", "applied": False} in _layers(seen[0])
    assert any(n.outcome == "provenance_off" and n.stage == "tool" and n.category == "provenance" for n in result.notices)
    assert not any(n.outcome == "provenance_refused" for n in result.notices)
    assert r.entries(ProvenanceEntryTypes.REFUSED) == []
    data = r.entries(ProvenanceEntryTypes.PLACED)[0].data
    assert (data["record_id"], data["signed"], data["marking_off"], data["reported"]) == (None, False, True, False)
    assert "unsigned" not in data
    assert r.gateway.placements == []
    # With marking switched off there is nothing the server takes a report for: none is sent.
    assert [q for q in r.gateway.requests if q.path.endswith("/provenance/placements")] == []


async def test_the_policy_takes_provenance_off_only_from_the_server_the_person_signed_in_to() -> None:
    # The same answer from a host's own backend is refused.
    class Off(MemoryBackend):
        async def sign_record(self, request: Any) -> Any:
            raise FadenstackApiError(503, "Content provenance is not switched on here.", code="provenance_off")

    editor = Editor()
    r = await run([_fill_field(editor)], "fill_field", {"text": LONG}, module={"backend": Off()})
    result = await r.session.send("Write it.")
    assert LONG not in editor.html
    assert any(n.outcome == "provenance_refused" for n in result.notices)
    assert not any(n.outcome == "provenance_off" for n in result.notices)


async def test_the_policy_can_be_tightened_locally_never_loosened(caplog: pytest.LogCaptureFixture) -> None:
    module_file._WARNED.clear()
    caplog.set_level(logging.WARNING, logger="fadenstack.provenance")

    async def invoke(args: dict[str, object], context: ToolCallContext) -> str:
        policy = await provenance_of(context).policy()
        return json.dumps(_dump(policy)) + str(args["text"])

    tool = define_tool(name="add_note", tool_class=ToolClass.WRITE, parameters=_TEXT, run=invoke)
    r = await run(
        [tool],
        "add_note",
        {"text": ""},
        policy=ProvenancePolicy(short_text_tokens=100),
        module={
            "policy": ProvenancePolicy(
                on_missing=OnMissing.REFUSE, short_text_tokens=500, exempt_edit_kinds=(EditKind.TRANSLATED, EditKind.SUMMARISED)
            )
        },
    )
    await r.session.send("Go")
    parsed = json.loads(r.tool_result())
    assert parsed["on_missing"] == "refuse"
    assert parsed["short_text_tokens"] == 100
    assert parsed["exempt_edit_kinds"] == ["translated"]
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "short_text_tokens 500" in text
    assert "summarised" in text


# -- the check after a tool ----------------------------------------------------------------------------


def _sloppy() -> AgentTool:
    return define_tool(
        name="insert_text",
        tool_class=ToolClass.WRITE,
        parameters=_TEXT,
        output=ToolOutput(argument="text", media_type="text/markdown", edit=EditKind.GENERATED),
        run=lambda _args, _context: "inserted, without place()",
    )


async def test_the_check_after_a_tool_records_declared_content_that_did_not_go_through_place_and_reports_it() -> None:
    r = await run([_sloppy()], "insert_text", {"text": LONG})
    await r.session.send("Go")
    assert r.tool_result() == "inserted, without place()"
    data = r.entries(ProvenanceEntryTypes.UNMARKED)[0].data
    assert data["tool"] == "insert_text"
    assert data["argument"] == "text"
    assert data["edit_kind"] == "generated"
    assert data["media_type"] == "text/markdown"
    assert data["length_class"] == "medium"
    assert data["reported"] is True
    report = _dump(r.gateway.placements[0].report)
    assert report == {
        "tool": "insert_text",
        "sink_kind": "unmarked",
        "media_type": "text/markdown",
        "edit_kind": "generated",
        "length_class": "medium",
        "layers": [],
    }
    assert validate(_PLACEMENT_SCHEMA, report) == []


async def test_the_check_after_a_tool_fails_the_call_in_development() -> None:
    r = await run([_sloppy()], "insert_text", {"text": LONG}, module={"development": True})
    await r.session.send("Go")
    assert r.tool_result().startswith(
        "Error: 'insert_text' declares content for people in 'text' and did not place it through place()"
    )


async def test_the_check_after_a_tool_leaves_exempt_kinds_labels_and_tools_without_content_alone() -> None:
    translate = define_tool(
        name="translate",
        tool_class=ToolClass.WRITE,
        parameters=_TEXT,
        output=ToolOutput(argument="text", media_type="text/plain", edit=EditKind.TRANSLATED),
        run=lambda _args, _context: "ok",
    )
    r = await run([translate], "translate", {"text": LONG}, module={"development": True})
    await r.session.send("Go")
    assert r.tool_result() == "ok"
    assert r.entries(ProvenanceEntryTypes.UNMARKED) == []
    label = await run([_sloppy()], "insert_text", {"text": "Approved"}, module={"development": True})
    await label.session.send("Go")
    assert label.tool_result() == "inserted, without place()"


# -- extension points ----------------------------------------------------------------------------------


async def test_extension_points_lets_a_classifier_lower_the_kind_with_a_reason_recorded_on_the_device_only() -> None:
    editor = Editor()
    seen: list[Placement[str]] = []
    polished = LONG.replace("arrives on Friday", "arrives on Friday morning")

    async def invoke(args: dict[str, object], context: ToolCallContext) -> str:
        seen.append(
            await provenance_of(context).place(
                PlaceRequest(content=str(args["text"]), media_type="text/html", sink=editor.sink, original=LONG),
                lambda m: editor.insert(str(m.content)),
            )
        )
        return "ok"

    tool = define_tool(
        name="improve",
        tool_class=ToolClass.WRITE,
        parameters=_TEXT,
        output=ToolOutput(argument="text", media_type="text/html", edit=EditKind.REWRITTEN),
        run=invoke,
    )
    r = await run([tool], "improve", {"text": polished}, module={"classifier": similarity_classifier()})
    await r.session.send("Improve it.")
    assert seen[0].edit_kind == EditKind.CORRECTED
    assert seen[0].exempt is True
    assert seen[0].reason == ReasonCode.EXEMPT_EDIT
    assert seen[0].exempt_because == "edit-kind"
    entry = r.entries(ProvenanceEntryTypes.PLACED)[0].data
    assert entry["edit_kind"] == "corrected"
    classified = cast("dict[str, Any]", entry["classified"])
    assert (classified["from"], classified["to"]) == ("rewritten", "corrected")
    assert str(classified["reason"]).startswith("small change: ")
    assert "small change" not in json.dumps([_dump(p.report) for p in r.gateway.placements])


async def test_extension_points_ignores_a_classifier_that_lowers_the_kind_to_an_exempt_one_without_a_reason() -> None:
    class Lowers:
        def classify(self, _input: object) -> EditDecision:
            return EditDecision(kind=EditKind.CORRECTED)

    editor = Editor()
    seen: list[Placement[str]] = []
    r = await run([_fill_field(editor, None, seen)], "fill_field", {"text": LONG}, module={"classifier": Lowers()})
    await r.session.send("Go")
    assert seen[0].edit_kind == EditKind.GENERATED
    assert seen[0].exempt is False
    assert r.entries(ProvenanceEntryTypes.PLACED)[0].data["classified"] == {
        "from": "generated",
        "to": "generated",
        "reason": "corrected without a reason: not taken",
    }


async def test_extension_points_adds_an_enrichers_facts_under_its_namespace_and_drops_what_looks_personal() -> None:
    files: dict[str, str] = {}

    class Sidecar:
        file_name = "Summary.md"

        def write(self, name: str, text: str) -> None:
            files[name] = text

        def read(self, name: str) -> str | None:
            return files.get(name)

    class Facts:
        namespace = "com.example"

        def enrich(self, _context: object) -> dict[str, object]:
            return {"matter": "M-2026-118", "owner": "erika@example.com", "urgent": True}

    class Reserved:
        namespace = "c2pa"

        def enrich(self, _context: object) -> dict[str, object]:
            return {"actions": "none"}

    async def invoke(args: dict[str, object], context: ToolCallContext) -> str:
        sink = SinkInfo(kind="file", container=True, carries=["sidecar"], sidecar=Sidecar())
        await provenance_of(context).place(
            PlaceRequest(content=str(args["text"]), media_type="text/markdown", sink=sink),
            lambda m: files.__setitem__("Summary.md", str(m.content)),
        )
        return "saved"

    tool = define_tool(
        name="save_file",
        tool_class=ToolClass.WRITE,
        parameters=_TEXT,
        output=ToolOutput(argument="text", media_type="text/markdown", edit=EditKind.SUMMARISED),
        run=invoke,
    )
    r = await run([tool], "save_file", {"text": LONG}, module={"enrichers": [Facts(), Reserved()]})
    await r.session.send("Summarise it.")
    signed = r.gateway.provenance_records[0].signed
    sidecar = json.loads(files["Summary.md.provenance.json"])
    assert sidecar == {
        "contract": "provenance/v1",
        "record": signed.record.model_dump(mode="json", exclude_unset=True),
        "signature": signed.signature,
        "facts": {"com.example.matter": "M-2026-118", "com.example.urgent": True},
    }
    assert "erika" not in json.dumps(sidecar)
    data = r.entries(ProvenanceEntryTypes.PLACED)[0].data
    assert data["facts"] == {"com.example.matter": "M-2026-118", "com.example.urgent": True}
    assert data["dropped_facts"] == [
        "com.example.owner: looks like personal data (e-mail address)",
        "c2pa: not a namespace of the integrator's own",
    ]
    assert ProvenanceReader().from_sidecar(files["Summary.md.provenance.json"])[0].record_id == signed.record.id
    assert "M-2026-118" not in json.dumps([_dump(p.report) for p in r.gateway.placements])  # facts stay on the device


async def test_extension_points_tells_observers_about_every_placement_and_a_failing_observer_changes_nothing() -> None:
    observed: list[ObservedPlacement] = []

    class Watches:
        def observe(self, placement: ObservedPlacement) -> None:
            observed.append(placement)

    class Broken:
        def observe(self, _placement: ObservedPlacement) -> None:
            raise RuntimeError("broken")

    editor = Editor()
    r = await run([_fill_field(editor)], "fill_field", {"text": LONG}, module={"observers": [Watches(), Broken()]})
    await r.session.send("Go")
    assert len(observed) == 1
    assert _dump(observed[0].report) == _dump(r.gateway.placements[0].report)
    assert observed[0].report is not r.gateway.placements[0].report  # a copy, as TypeScript's frozen one
    assert r.tool_result().startswith("Inserted")


async def test_extension_points_satisfies_an_agent_that_requires_the_module() -> None:
    r = await run([_fill_field(Editor())], "fill_field", {"text": LONG}, agent={"required_client_modules": ["provenance"]})
    result = await r.session.send("Go")
    assert result.outcome == ChatOutcome.COMPLETED
    with pytest.raises(FadenstackError, match=r"needs the module\(s\) provenance"):
        await run([], "x", {}, agent={"required_client_modules": ["provenance"]}, without_module=True)


# -- marking that fails before the host's insert, and a cancel inside it ----------------------------------


class _UnpreparableHtml(HtmlAttributeMarker):
    """An HTML marker whose mark cannot be made: its `prepare` fails."""

    def prepare(self, content: MarkableContent, record: Any) -> MarkableContent:
        raise RuntimeError("no mark today")


async def test_with_refuse_a_layer_whose_only_marker_failed_to_prepare_is_refused_before_the_insert() -> None:
    editor = Editor()
    r = await run(
        [_fill_field(editor)],
        "fill_field",
        {"text": LONG},
        policy=ProvenancePolicy(on_missing=OnMissing.REFUSE),
        provenance=_WATERMARKED,
        module={"markers": [_UnpreparableHtml()]},
    )
    await r.session.send("Write it.")
    assert editor.html == ""  # nothing unmarked reached the host
    assert r.tool_result() == (
        "Error: Not written: this agent only places content it can mark as AI-generated, and here it could not be marked."
    )
    assert r.entries(ProvenanceEntryTypes.REFUSED)[0].data["missing"] == [
        {"layer": "metadata", "method": "html-attribute", "reason": None}
    ]
    # The record was signed before the markers prepared the content, so the placement is reported as not written, as a failed
    # insert is: the server holds no signed record without its outcome.
    [placement] = r.gateway.placements
    report = _dump(placement.report)
    assert [report["written"], report["failure"]] == [False, "ProvenanceRefusedError"]
    layers = cast("list[dict[str, object]]", r.entries(ProvenanceEntryTypes.PLACED)[0].data["layers"])
    assert layers
    assert all(layer["applied"] is False for layer in layers)
    assert {layer["detail"] for layer in layers if layer.get("detail")} == {"not placed: refused"}


async def test_without_refuse_a_marker_that_failed_to_prepare_is_placed_and_reported_missing() -> None:
    editor = Editor()
    seen: list[Placement[str]] = []
    r = await run(
        [_fill_field(editor, None, seen)],
        "fill_field",
        {"text": LONG},
        provenance=_WATERMARKED,
        module={"markers": [_UnpreparableHtml()]},
    )
    await r.session.send("Write it.")
    assert editor.html == LONG
    assert {"layer": "metadata", "method": "html-attribute", "reason": None} in _missing(seen[0])


class _SecondMark:
    """A second metadata marker for HTML, whose mark is made."""

    name = "second-mark"
    layer = MarkLayer.METADATA

    def supports(self, sink: SinkInfo, media_type: str) -> bool:
        return media_type == "text/html"

    def prepare(self, content: MarkableContent, record: ProvenanceRecord) -> MarkableContent:
        return dataclasses.replace(content, content=f'<div data-second-mark="{record.id}">{content.content!s}</div>')

    def attach(self, placed: PlacedContent, record: ProvenanceRecord) -> MarkOutcome:
        return MarkOutcome(applied=True, method=self.name, verified=False)


async def test_with_refuse_a_layer_is_placed_when_another_of_its_markers_prepared_the_content() -> None:
    editor = Editor()
    seen: list[Placement[str]] = []
    r = await run(
        [_fill_field(editor, None, seen)],
        "fill_field",
        {"text": LONG},
        policy=ProvenancePolicy(on_missing=OnMissing.REFUSE),
        provenance=_WATERMARKED,
        module={"markers": [_UnpreparableHtml(), _SecondMark()]},
    )
    await r.session.send("Write it.")
    assert LONG in editor.html
    assert "data-second-mark" in editor.html
    assert r.entries(ProvenanceEntryTypes.REFUSED) == []
    assert _missing(seen[0]) == []
    assert _dump(r.gateway.placements[0].report).get("written") is None


async def test_a_cancel_inside_the_insert_is_reported_as_not_written_and_goes_on() -> None:
    def cancelled(_marked: MarkableContent) -> None:
        raise asyncio.CancelledError

    async def invoke(args: dict[str, object], context: ToolCallContext) -> str:
        await provenance_of(context).place(
            PlaceRequest(content=str(args["text"]), media_type="text/html", sink=Editor().sink), cancelled
        )
        return "inserted"

    tool = define_tool(
        name="fill_field",
        tool_class=ToolClass.WRITE,
        parameters=_TEXT,
        output=ToolOutput(argument="text", media_type="text/html", edit=EditKind.GENERATED),
        run=invoke,
    )
    r = await run([tool], "fill_field", {"text": f"<p>{LONG}</p>"})
    with pytest.raises(asyncio.CancelledError):
        await r.session.send("Write it.")
    report = _dump(r.gateway.placements[0].report)
    assert [report["written"], report["failure"]] == [False, "CancelledError"]
    layers = cast("list[dict[str, str]]", r.entries(ProvenanceEntryTypes.PLACED)[0].data["layers"])
    assert [layer["detail"] for layer in layers] == ["insert failed: CancelledError"] * 3
