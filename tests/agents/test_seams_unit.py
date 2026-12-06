"""The seams modules plug into: output declarations of a tool, the stage order, and the module and source protocols.
TypeScript: `test/seams.test.ts` (groups "output declarations" and "the provenance slot") and `test/toolSources.test.ts`
(the two cases that call `isChangingToolSource` and `RESERVED_TOOL_NAMES` directly).

Adaptations: a bad value is `ValueError` (PORTING.md section 5; TypeScript: `TypeError`); the reserved names are an
immutable tuple (TypeScript: a frozen array).

Not yet ported (cases that need a whole agent, `setup()` / `FadenstackAgent.createBuilder()` of `test/helpers.ts`):
- seams.test.ts, group "output declarations": "go in the app manifest as a list, with the edit kind when it is fixed".
- seams.test.ts, group "tool services" (all three cases) and group "receipts" (both cases).
- toolSources.test.ts: every case of "a tool source that changes" except `isChangingToolSource`, every case of "tools on request",
  and, for each reserved name, both generated cases (they use `addTools`, a module, `OnRequestTools` and a started agent).
"""

from __future__ import annotations

import dataclasses

import pytest

from fadenstack.agents.stages import ChangingToolSource, StageOrder, is_changing_tool_source
from fadenstack.agents.tools import RESERVED_TOOL_NAMES, AgentTool, ToolOutput, define_tool, output_edit_kind, with_tool_class
from fadenstack.client import EditKind, JsonSchema, ToolClass


def _run(args: dict[str, object], context: object) -> object:
    return "inserted"


def _edit(args: dict[str, object]) -> EditKind | None:
    return EditKind.CORRECTED if args.get("tone") == "polish" else EditKind.GENERATED


INSERT_REPLY = define_tool(
    name="insert_reply",
    tool_class=ToolClass.WRITE,
    parameters=JsonSchema(
        type="object", properties={"text": JsonSchema(type="string"), "tone": JsonSchema(type="string")}, required=["text"]
    ),
    output=ToolOutput(argument="text", media_type="text/markdown", edit=_edit),
    run=_run,
)


def test_output_declarations_are_kept_by_define_tool_and_with_tool_class_and_decide_the_edit_kind_per_call() -> None:
    assert INSERT_REPLY.output is not None
    assert INSERT_REPLY.output.argument == "text"
    assert INSERT_REPLY.output.media_type == "text/markdown"
    assert output_edit_kind(INSERT_REPLY.output, {"text": "x"}) == "generated"
    assert output_edit_kind(INSERT_REPLY.output, {"text": "x", "tone": "polish"}) == "corrected"
    stricter = with_tool_class(INSERT_REPLY, ToolClass.DESTRUCTIVE)
    assert stricter.output is INSERT_REPLY.output
    assert stricter.tool_class == ToolClass.DESTRUCTIVE


def test_output_declarations_let_a_call_say_its_argument_is_not_content_the_function_returns_none() -> None:
    def edit(args: dict[str, object]) -> EditKind | None:
        return None if args["kind"] == "select" else EditKind.GENERATED

    fill = define_tool(
        name="fill_field",
        tool_class=ToolClass.WRITE,
        output=ToolOutput(argument="value", media_type="text/plain", edit=edit),
        run=_run,
    )
    assert fill.output is not None
    assert output_edit_kind(fill.output, {"value": "DE", "kind": "select"}) is None
    assert output_edit_kind(fill.output, {"value": "Dear Ms Huber", "kind": "text"}) == "generated"


def test_output_declarations_are_refused_without_an_argument_a_media_type_or_an_edit_kind() -> None:
    with pytest.raises(ValueError, match="names no argument"):
        define_tool(name="a", output=ToolOutput(argument="", media_type="text/plain", edit=EditKind.GENERATED), run=_run)
    with pytest.raises(ValueError, match="has no media type"):
        define_tool(name="b", output=ToolOutput(argument="text", media_type="plain", edit=EditKind.GENERATED), run=_run)
    without_edit = dataclasses.replace(ToolOutput(argument="text", media_type="text/plain", edit=EditKind.GENERATED), edit=None)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="has no edit kind"):
        define_tool(name="c", output=without_edit, run=_run)


def test_the_provenance_slot_sits_between_pii_and_the_integrators_own_stages() -> None:
    assert StageOrder.PII < StageOrder.PROVENANCE
    assert StageOrder.PROVENANCE < StageOrder.CUSTOM


class _Changing:
    async def get_tools(self, context: object) -> list[AgentTool]:
        return []

    def on_changed(self, listener: object) -> object:
        return lambda: None


class _Fixed:
    async def get_tools(self, context: object) -> list[AgentTool]:
        return []


def test_is_changing_tool_source_tells_a_source_with_a_change_event() -> None:
    assert is_changing_tool_source(_Changing()) is True
    assert is_changing_tool_source(_Fixed()) is False
    assert isinstance(_Changing(), ChangingToolSource)
    assert not isinstance(_Fixed(), ChangingToolSource)


def test_the_sdk_keeps_six_names() -> None:
    assert RESERVED_TOOL_NAMES == (
        "find_tool",
        "load_skill",
        "read_skill_resource",
        "run_skill_script",
        "web_search",
        "read_result",
    )
    assert isinstance(RESERVED_TOOL_NAMES, tuple)
