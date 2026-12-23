"""The client's agent: its profile, skills, language and reported events; and the tool modes. TypeScript:
`test/agentResource.test.ts`.

Adaptations: the profile is read into snake_case fields and enums (`host_tool_contract`, `tool_modes.open_world_enforced`);
an event is a dataclass (`ToolExecutedEvent`, ...) with a `timedelta` where TypeScript has milliseconds; the client that
answers 404 for the skills route wraps the fake's transport.
"""

from datetime import UTC, datetime, timedelta

import httpx2
import pytest

from fadenstack.client.client import FadenstackClient
from fadenstack.client.errors import FadenstackApiError, FadenstackError
from fadenstack.client.models import (
    ApprovalDecidedEvent,
    ApprovalDecision,
    ApprovalScope,
    SessionStatsEvent,
    SkillOption,
    ToolContractEntry,
    ToolExecutedEvent,
    ToolOutcome,
    ToolSource,
    to_wire_event,
)
from fadenstack.client.tools.tool_modes import (
    ToolClass,
    ToolMode,
    decide_tool,
    effective_tool_class,
    narrowest_mode,
)
from fadenstack.testing import FakeAgent, FakeGateway

from .clock import json_response
from .signed_in import login, signed_in


async def client(gateway: FakeGateway) -> FadenstackClient:
    return await signed_in(gateway, "excel")


async def test_reads_the_profile_in_snake_case() -> None:
    gateway = FakeGateway(
        agents=[
            FakeAgent(
                slug="excel",
                name="Excel assistant",
                contract=[{"name": "write_cells", "risk": "write"}],
                ceiling="ask",
                ui={"greeting": "Hi", "suggestions": ["Sum it"]},
            )
        ]
    )
    c = await client(gateway)
    assert c.agent is not None
    profile = await c.agent.get_profile()
    assert profile.slug == "excel"
    assert profile.name == "Excel assistant"
    assert profile.host_tool_contract == [ToolContractEntry(name="write_cells", risk="write")]
    assert profile.tool_modes.default == ToolMode.ASK
    assert profile.tool_modes.ceiling == ToolMode.ASK
    assert profile.tool_modes.open_world_enforced is False
    assert (profile.local_mcp.mode, profile.local_mcp.developer_mode) == ("disable", False)
    assert profile.ui["greeting"] == "Hi"
    assert profile.ui["suggestions"] == ["Sum it"]
    assert profile.user.language is None


async def test_says_whether_the_model_sees_pictures_and_whether_skills_can_be_picked() -> None:
    gateway = FakeGateway(agents=[FakeAgent(slug="excel", vision=True, skills=[])])
    c = await client(gateway)
    assert c.agent is not None
    profile = await c.agent.get_profile()
    assert (profile.vision, profile.images, profile.skills) == (True, False, True)
    older = FakeGateway(agents=[FakeAgent(slug="excel")])
    oc = await client(older)
    assert oc.agent is not None
    profile = await oc.agent.get_profile()
    assert (profile.vision, profile.skills) == (None, False)


async def test_lists_the_skills_the_user_can_pick_narrowed_on_the_server() -> None:
    gateway = FakeGateway(
        agents=[
            FakeAgent(
                slug="excel",
                skills=[
                    {"slug": "pivot", "name": "Pivot tables", "description": "Builds one"},
                    {"slug": "chart", "description": "Draws a chart"},
                ],
            )
        ]
    )
    c = await client(gateway)
    assert c.agent is not None
    listed = await c.agent.list_skills()
    assert listed.available is True
    assert listed.skills == [
        SkillOption(id="skill-pivot", slug="pivot", name="Pivot tables", description="Builds one", activation="manual"),
        SkillOption(id="skill-chart", slug="chart", name="chart", description="Draws a chart", activation="manual"),
    ]
    assert [s.slug for s in (await c.agent.list_skills(query="  draws ", limit=500)).skills] == ["chart"]
    request = gateway.requests[-1]
    assert request.path == "/v1/agents/excel/skills"
    assert len((await c.agent.list_skills(limit=0)).skills) == 1


async def test_offers_no_skills_on_a_server_without_them_or_one_too_old_for_the_route() -> None:
    without = FakeGateway(agents=[FakeAgent(slug="excel")])
    wc = await client(without)
    assert wc.agent is not None
    listed = await wc.agent.list_skills()
    assert (listed.available, listed.skills) == (False, [])

    old = FakeGateway(agents=[FakeAgent(slug="excel")])

    async def handler(request: httpx2.Request) -> httpx2.Response:
        if "/skills" in str(request.url):
            return json_response(404, {"detail": "Not Found"})
        return await old.handle(request)

    old_client, tokens = FadenstackClient.for_agent(
        server_url=old.server_url, agent="excel", transport=httpx2.MockTransport(handler)
    )
    await tokens.sign_in(await login(old))
    assert old_client.agent is not None
    listed = await old_client.agent.list_skills()
    assert (listed.available, listed.skills) == (False, [])


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b"", "The server sent no answer to GET /v1/agents/excel/profile."),
        (b"null", "The server sent no answer to GET /v1/agents/excel/profile."),
        (b"[]", "The server's answer to GET /v1/agents/excel/profile is not a profile."),
        (b'"excel"', "The server's answer to GET /v1/agents/excel/profile is not a profile."),
    ],
)
async def test_an_empty_profile_answer_is_the_servers_error_never_a_blank_profile(body: bytes, expected: str) -> None:
    gateway = FakeGateway(agents=[FakeAgent(slug="excel")])

    async def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/profile"):
            return httpx2.Response(200, content=body, headers={"content-type": "application/json"})
        return await gateway.handle(request)

    c, tokens = FadenstackClient.for_agent(server_url=gateway.server_url, agent="excel", transport=httpx2.MockTransport(handler))
    await tokens.sign_in(await login(gateway))
    assert c.agent is not None
    with pytest.raises(FadenstackError) as raised:
        await c.agent.get_profile()
    assert str(raised.value) == expected
    assert not isinstance(raised.value, FadenstackApiError)


async def test_an_empty_profile_object_still_reads() -> None:
    gateway = FakeGateway(agents=[FakeAgent(slug="excel")])

    async def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/profile"):
            return json_response(200, {})
        return await gateway.handle(request)

    c, tokens = FadenstackClient.for_agent(server_url=gateway.server_url, agent="excel", transport=httpx2.MockTransport(handler))
    await tokens.sign_in(await login(gateway))
    assert c.agent is not None
    assert (await c.agent.get_profile()).slug == ""


async def test_keeps_the_users_language_for_all_their_clients_and_forgets_it() -> None:
    gateway = FakeGateway(agents=[FakeAgent(slug="excel")])
    c = await client(gateway)
    assert c.agent is not None
    assert await c.agent.set_user_language("de-AT") == "de-AT"
    assert (await c.agent.get_profile()).user.language == "de-AT"
    assert gateway.language_of("user@example.com") == "de-AT"
    assert await c.agent.set_user_language(None) is None
    assert (await c.agent.get_profile()).user.language is None
    with pytest.raises(FadenstackApiError, match="language tag"):
        await c.agent.set_user_language("Deutsch")


async def test_reports_events_in_the_fields_the_server_accepts_and_nothing_else() -> None:
    gateway = FakeGateway(agents=[FakeAgent(slug="excel")])
    c = await client(gateway)
    assert c.agent is not None
    await c.agent.report(
        [
            ToolExecutedEvent(
                tool="read_range",
                source=ToolSource.HOST,
                duration=timedelta(milliseconds=12.6),
                outcome=ToolOutcome.OK,
                conversation_id="abc123",
            ),
            ApprovalDecidedEvent(tool="write_cells", decision=ApprovalDecision.APPROVED, wait=timedelta(milliseconds=2000)),
            ApprovalDecidedEvent(tool="delete_rows", decision=ApprovalDecision.APPROVED, scope=ApprovalScope.BYPASS),
            SessionStatsEvent(turns=3),
        ]
    )
    assert [e["type"] for e in gateway.reported] == ["tool.executed", "approval.decided", "approval.decided", "session.stats"]
    third = dict(gateway.reported[2])
    assert isinstance(third.pop("occurred_at"), str)
    assert third == {"type": "approval.decided", "tool": "delete_rows", "decision": "approved", "scope": "bypass"}
    first = gateway.reported[0]
    assert (first["duration_ms"], first["conversation_id"], first["source"]) == (13, "abc123", "host")


def test_leaves_out_fields_that_are_not_set() -> None:
    wire = to_wire_event(
        ToolExecutedEvent(
            tool="t", duration=timedelta(milliseconds=1), outcome=ToolOutcome.OK, occurred_at=datetime(1970, 1, 1, tzinfo=UTC)
        )
    )
    assert wire == {
        "type": "tool.executed",
        "tool": "t",
        "duration_ms": 1,
        "outcome": "ok",
        "occurred_at": "1970-01-01T00:00:00.000Z",
    }


# -- tool modes ------------------------------------------------------------------------------------------


def test_follows_the_table() -> None:
    table = [
        " ".join(str(decide_tool(mode, c)) for c in (ToolClass.READ, ToolClass.WRITE, ToolClass.DESTRUCTIVE, ToolClass.UNKNOWN))
        for mode in (ToolMode.OFF, ToolMode.READ_ONLY, ToolMode.ASK, ToolMode.AUTO)
    ]
    assert table == [
        "hidden hidden hidden hidden",
        "run hidden hidden hidden",
        "run ask ask ask",
        "run run ask ask",
    ]


def test_never_widens_past_a_ceiling_and_takes_the_stricter_class() -> None:
    assert narrowest_mode(ToolMode.AUTO, ToolMode.ASK) == ToolMode.ASK
    assert narrowest_mode(ToolMode.READ_ONLY, ToolMode.AUTO) == ToolMode.READ_ONLY
    assert narrowest_mode(ToolMode.AUTO, None) == ToolMode.AUTO
    assert effective_tool_class(ToolClass.READ, ToolClass.WRITE) == ToolClass.WRITE
    assert effective_tool_class(ToolClass.DESTRUCTIVE, ToolClass.READ) == ToolClass.DESTRUCTIVE
    assert effective_tool_class(ToolClass.UNKNOWN, ToolClass.READ) == ToolClass.READ
    assert effective_tool_class(ToolClass.WRITE, None) == ToolClass.WRITE
