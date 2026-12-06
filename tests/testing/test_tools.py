"""Hand-built tool calls. TypeScript has no test of `@fadenstack/testing` `tools.ts`; added for the port."""

from __future__ import annotations

from fadenstack.agents.tools import ToolCallContext, ToolServiceKey, define_tool, tool_service_key
from fadenstack.testing import tool_context, tool_services


def test_a_tool_runs_by_hand_with_the_default_ids_and_no_services() -> None:
    seen: list[ToolCallContext] = []

    def run(args: dict[str, object], context: ToolCallContext) -> str:
        seen.append(context)
        return f"page {args['page']}"

    tool = define_tool(name="read_page", run=run)
    key: ToolServiceKey[object] = tool_service_key("anything")

    assert tool.invoke({"page": 7}, tool_context()) == "page 7"  # a plain function's value, as it is
    assert (seen[0].call_id, seen[0].session_id, seen[0].turn_id) == ("call-1", "session-1", "turn-1")
    assert seen[0].services.get(key) is None
    assert seen[0].session is None


def test_services_are_found_by_their_key_and_not_by_its_name() -> None:
    key: ToolServiceKey[object] = tool_service_key("provenance")
    same_name: ToolServiceKey[object] = tool_service_key("provenance")
    service = object()

    context = tool_context(services=tool_services((key, service)), call_id="c", session_id="s", turn_id="t")

    assert context.services.get(key) is service
    assert context.services.get(same_name) is None
    assert (context.call_id, context.session_id, context.turn_id) == ("c", "s", "t")
