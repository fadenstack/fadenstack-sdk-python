"""The mark on copy: what the person copies out of the chat goes through the placement pipeline as the tool `copy`.
TypeScript: `packages/provenance/test/copy.test.ts`.

PARITY: the standalone case gives the device backend a temporary folder and a signer whose key lives in memory (TypeScript gives
it a fake IndexedDB); no time-stamp authority is asked.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fadenstack.agents import AgentTool, define_tool
from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.answer_copy import AnswerCopy, MarkedCopy
from fadenstack.agents.approval_store import MemoryApprovalStore
from fadenstack.agents.definition import AgentDefinition
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.client import JsonSchema, ProvenancePolicy, ToolClass, text_sha256
from fadenstack.client.endpoints.endpoint import EndpointDialect, ModelEndpoint
from fadenstack.client.provenance import OnMissing
from fadenstack.provenance import (
    DeviceSigner,
    LocalProvenanceOptions,
    ProvenanceEntryTypes,
    ProvenanceReader,
    provenance_module,
)
from fadenstack.testing.open_ai_fake import OpenAiFake

from ..client.json_schema import contract_schema, validate
from .helpers import LONG, Run, run

_NOOP: AgentTool = define_tool(
    name="noop",
    tool_class=ToolClass.WRITE,
    parameters=JsonSchema(type="object", properties={}),
    run=lambda _args, _context: "ok",
)
_PLACEMENT_SCHEMA = contract_schema("placement-report")


async def _answered(**options: Any) -> tuple[Run, str]:
    r = await run([_NOOP], "noop", {}, **options)
    await r.session.send("Answer the customer.")
    turns = [e.turn_id for e in r.session.transcript if e.turn_id]
    return r, str(turns[-1])


async def test_the_mark_on_copy_is_one_placement_with_the_sink_clipboard_linked_to_the_turns_receipt() -> None:
    r, turn = await _answered()
    html = f"<p>{LONG}</p>"

    copied = await r.agent.mark_copy(AnswerCopy(text=LONG, html=html, chat=r.session.id, turn=turn))

    assert copied.marked is True
    assert copied.refused is False
    assert copied.text == LONG
    record_id = r.gateway.provenance_records[0].signed.record.id
    assert copied.record_id == record_id
    assert copied.html is not None
    assert copied.html.startswith(f'<p><span data-ai-generated="{record_id}" title="AI-generated {record_id}">The delivery')
    assert [(m.carrier, m.record_id) for m in ProvenanceReader().from_html(copied.html)] == [
        ("html-attribute", record_id),
        ("html-title", record_id),
    ]

    assert len(r.gateway.provenance_records) == 1
    assert r.gateway.provenance_records[0].request == {
        "content_sha256": await text_sha256(html),
        "text_sha256": await text_sha256(LONG),
        "media_type": "text/html",
        "edit_kind": "generated",
        "receipt_id": r.gateway.receipts[-1].id,
        "model": "fake-model",
    }
    report = r.gateway.placements[0].report.model_dump(mode="json", exclude_none=True)
    assert validate(_PLACEMENT_SCHEMA, report) == []
    assert report["record_id"] == record_id
    assert (report["tool"], report["sink_kind"], report["media_type"], report["edit_kind"]) == (
        "copy",
        "clipboard",
        "text/html",
        "generated",
    )
    assert "delivery" not in json.dumps(report)  # never content
    entry = r.entries(ProvenanceEntryTypes.PLACED)[0]
    assert (entry.data["tool"], entry.data["sink_kind"], entry.data["record_id"], entry.data["exempt"]) == (
        "copy",
        "clipboard",
        record_id,
        False,
    )
    assert entry.data["receipt_id"] == r.gateway.receipts[-1].id
    assert entry.turn_id == turn
    assert "delivery" not in json.dumps(entry.data, default=str)


async def test_the_mark_on_copy_comes_back_as_it_is_without_the_module() -> None:
    r, _turn = await _answered(without_module=True)
    copied = await r.agent.mark_copy(AnswerCopy(text="Hello", html="<p>Hello</p>"))
    assert (copied.text, copied.html, copied.marked) == ("Hello", "<p>Hello</p>", False)
    assert r.gateway.provenance_records == []


async def test_the_mark_on_copy_copies_code_as_it_is_and_records_it_as_exempt_with_no_record() -> None:
    r, turn = await _answered()
    copied = await r.agent.mark_copy(
        AnswerCopy(text="var x = 1;", html="<pre><code>var x = 1;</code></pre>", chat=r.session.id, turn=turn, code=True)
    )
    assert (copied.text, copied.html, copied.marked, copied.exempt_because) == (
        "var x = 1;",
        "<pre><code>var x = 1;</code></pre>",
        False,
        "code",
    )
    assert copied.record_id is None
    assert r.gateway.provenance_records == []
    data = r.entries(ProvenanceEntryTypes.PLACED)[0].data
    assert (data["tool"], data["exempt"], data["exempt_because"]) == ("copy", True, "code")


async def test_the_mark_on_copy_signs_text_without_html_and_leaves_it_as_it_is() -> None:
    r, turn = await _answered()
    copied = await r.agent.mark_copy(AnswerCopy(text=LONG, chat=r.session.id, turn=turn))
    assert copied.text == LONG
    assert copied.marked is False
    assert copied.record_id == r.gateway.provenance_records[0].signed.record.id
    assert copied.html is None
    assert r.gateway.provenance_records[0].request["media_type"] == "text/markdown"


async def test_the_mark_on_copy_copies_nothing_under_the_policy_refuse_when_it_cannot_be_marked_and_says_so() -> None:
    r, turn = await _answered(policy=ProvenancePolicy(on_missing=OnMissing.REFUSE))
    await r.agent.mark_copy(
        AnswerCopy(text="x", code=True, chat=r.session.id, turn=turn)
    )  # the policy is read while the server answers
    r.gateway.set_provenance_down(True)
    copied = await r.agent.mark_copy(AnswerCopy(text="Hello there.", html="<p>Hello there.</p>", chat=r.session.id, turn=turn))
    assert (copied.text, copied.html, copied.marked, copied.refused) == ("Hello there.", None, False, True)
    assert len(r.entries(ProvenanceEntryTypes.REFUSED)) == 1
    assert len(r.entries(ProvenanceEntryTypes.PLACED)) == 1  # the code only
    assert [p.report.media_type for p in r.gateway.placements] == ["text/x-code"]  # nothing of the refused copy is reported


async def test_the_mark_on_copy_refuses_a_copy_the_server_cannot_sign_a_record_of_under_the_default_policy_too() -> None:
    # 0.3.4: the signed record is required whatever on_missing says.
    r, turn = await _answered()
    await r.agent.mark_copy(AnswerCopy(text="x", code=True, chat=r.session.id, turn=turn))
    r.gateway.set_provenance_down(True)
    copied = await r.agent.mark_copy(AnswerCopy(text="Hello there.", html="<p>Hello there.</p>", chat=r.session.id, turn=turn))
    assert copied == MarkedCopy(text="Hello there.", marked=False, refused=True)
    # code is exempt: it needs no record, and is copied as it is
    code = await r.agent.mark_copy(AnswerCopy(text="x = 1", code=True, chat=r.session.id, turn=turn))
    assert (code.marked, code.exempt_because) == (False, "code")


async def test_the_mark_on_copy_copies_without_the_mark_when_the_server_has_marking_switched_off_and_says_so() -> None:
    r, turn = await _answered()
    r.gateway.set_provenance_off(True)
    copied = await r.agent.mark_copy(AnswerCopy(text="Hello there.", html="<p>Hello there.</p>", chat=r.session.id, turn=turn))
    assert copied == MarkedCopy(text="Hello there.", html="<p>Hello there.</p>", marked=False, marking_off=True)


async def test_the_mark_on_copy_signs_a_csv_file_by_its_hash_leaves_it_as_it_is_and_refuses_it_without_a_record() -> None:
    r, turn = await _answered()
    csv = "\ufeffName,Amount,Note\r\nAlpha,1,the first row of the table\r\nBeta,2,the second row of the table\r\n"
    saved = await r.agent.mark_copy(AnswerCopy(text=csv, file=True, media_type="text/csv", chat=r.session.id, turn=turn))
    record = r.gateway.provenance_records[-1]
    assert saved == MarkedCopy(text=csv, marked=False, record_id=record.signed.record.id)
    assert record.request["content_sha256"] == await text_sha256(csv)
    assert (record.request["media_type"], record.request["edit_kind"]) == ("text/csv", "generated")
    report = r.gateway.placements[-1].report
    assert (report.tool, report.sink_kind, report.media_type) == ("copy", "file", "text/csv")
    r.gateway.set_provenance_down(True)
    refused = await r.agent.mark_copy(AnswerCopy(text=csv, file=True, media_type="text/csv", chat=r.session.id, turn=turn))
    assert refused == MarkedCopy(text=csv, marked=False, refused=True)


async def test_the_mark_on_copy_marks_a_saved_markdown_export_in_its_front_matter_sink_file() -> None:
    r, turn = await _answered()
    copied = await r.agent.mark_copy(AnswerCopy(text=f"# Chat\n\n{LONG}\n", chat=r.session.id, turn=turn, file=True))
    record_id = r.gateway.provenance_records[0].signed.record.id
    assert copied.marked is True
    assert copied.text.startswith(f'---\nai-generated: true\nai-record-id: "{record_id}"\n---\n')
    assert LONG in copied.text
    report = r.gateway.placements[0].report
    assert (report.tool, report.sink_kind, report.media_type) == ("copy", "file", "text/markdown")


async def test_the_mark_on_copy_is_signed_by_the_device_on_an_agent_without_a_server(tmp_path: Path) -> None:
    fake = OpenAiFake()
    fake.answers.append(OpenAiFake.text("Done."))
    agent = (
        FadenstackAgent.create_builder()
        .use_endpoint(
            ModelEndpoint(
                base_url="http://localhost:11434/v1", model="qwen3:14b", dialect=EndpointDialect.OLLAMA, transport=fake.transport
            )
        )
        .use_local_profile(AgentDefinition.from_json(json.dumps({"slug": "docs-assistant", "name": "Docs", "version": {}})))
        .use_session_store(MemorySessionStore())
        .use_approval_store(MemoryApprovalStore())
        .use(
            provenance_module(
                local_backend=LocalProvenanceOptions(
                    timestamp_authority=None, folder=str(tmp_path), signer=DeviceSigner.ephemeral()
                )
            )
        )
        .build()
    )
    copied = await agent.mark_copy(AnswerCopy(text="Hello there.", html="<p>Hello there.</p>"))
    assert copied.marked is True
    assert copied.html is not None
    assert f'data-ai-generated="{copied.record_id}"' in copied.html
    assert copied.text == "Hello there."
