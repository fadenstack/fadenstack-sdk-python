"""The organisation's MCP tools the server lists for the signed-in user (.NET AgentToolsTests). TypeScript:
`test/serverTools.test.ts`.

Not yet ported (they need `FadenstackClient`, `StaticTokenProvider`, `AgentResource.list_tools`, `FakeGateway`):
`lists the tools with whether each is allowed and switched on, from GET /v1/agents/{agent}/tools`,
`answers an empty list for a server with no tools, and null for one that cannot list them`,
`an unknown agent is still an error`, `a forbidden user is an error, not an empty list`, and
`works against the fake server: listed when the agent has them, 404 as null when it does not`.
"""

import pytest

from fadenstack.client.server_tools import AgentToolInfo, to_agent_tool_list


def test_never_throws_on_what_a_server_wrote_an_entry_without_a_name_is_left_out_anything_but_true_reads_as_no() -> None:
    assert to_agent_tool_list(
        {
            "tools": [
                None,
                3,
                {},
                {"name": ""},
                {"name": "a", "allowed": "yes", "enabled": 1, "server": 5, "description": None},
                {"name": "b", "allowed": True},
            ]
        }
    ) == [
        AgentToolInfo(name="a", server="", description="", allowed=False, enabled=False),
        AgentToolInfo(name="b", server="", description="", allowed=True, enabled=False),
    ]


@pytest.mark.parametrize("wire", [None, 7, "x", [], {}, {"tools": "x"}, {"tools": {}}])
def test_an_answer_that_is_not_a_list_of_tools_is_an_empty_list(wire: object) -> None:
    assert to_agent_tool_list(wire) == []
