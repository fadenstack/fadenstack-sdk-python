"""Added for the port: the backend seam and `ServerBackend`, directly. TypeScript tests them through a whole agent
(`test/backend.test.ts`, which needs `setup()` from `test/helpers.ts`, not ported yet): the governed backend passes the
server's errors through unchanged, refuses a route without a request while the organisation has the agent off, and lets the
profile, the events and the manifest through.
"""

from collections.abc import Sequence
from typing import Any, cast

import pytest

from fadenstack.agents.backend import TURNED_OFF_TEXT, AgentConnection, ServerBackend, ServerTransportRules
from fadenstack.client import (
    BYPASS_SUPPORTS,
    AgentClientEvent,
    AnswerScope,
    ErrorCodes,
    FadenstackApiError,
    FadenstackClient,
    FadenstackError,
    HostToolCheck,
    LogEvent,
)
from fadenstack.client.models import SessionStatsEvent
from fadenstack.testing import FakeAgent, FakeGateway

from ..client.signed_in import signed_in


class Switch:
    def __init__(self, off: bool = False) -> None:
        self.off = off
        self.marked = 0

    @property
    def turned_off(self) -> bool:
        return self.off

    def mark_turned_off(self) -> None:
        self.off = True
        self.marked += 1


class Recorder:
    """Stands in for the client's agent resource: every call comes back as its name and arguments."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def __getattr__(self, name: str) -> Any:
        async def call(*args: Any, **kwargs: Any) -> Any:
            self.calls.append((name, args, kwargs))
            return (name, args, kwargs)

        return call


class StubClient:
    def __init__(self, agent: Recorder | None) -> None:
        self.agent = agent
        self.chat = object()


def stub(agent: Recorder | None = None) -> tuple[ServerBackend, Recorder]:
    recorder = agent if agent is not None else Recorder()
    return ServerBackend(cast("FadenstackClient", StubClient(recorder))), recorder


def test_the_text_for_a_turned_off_agent() -> None:
    assert TURNED_OFF_TEXT == "Your organisation turned this agent off."


def test_the_connections_have_the_wire_values() -> None:
    assert [c.value for c in AgentConnection] == ["governed", "standalone"]


async def test_a_server_backend_is_governed_and_hands_out_its_client_and_chat() -> None:
    client = StubClient(Recorder())
    backend = ServerBackend(cast("FadenstackClient", client))
    assert backend.connection == AgentConnection.GOVERNED
    assert backend.server_client is client
    assert backend.chat is client.chat
    assert backend.accepts_events is True
    assert ServerBackend(cast("FadenstackClient", StubClient(None))).accepts_events is False


async def test_a_route_gives_back_what_the_call_gave_and_passes_its_errors_on_unchanged() -> None:
    backend, _ = stub()

    async def fine() -> int:
        return 7

    boom = FadenstackError("boom")

    async def broken() -> int:
        raise boom

    assert await backend.route(fine) == 7
    with pytest.raises(FadenstackError) as caught:
        await backend.route(broken)
    assert caught.value is boom


async def test_while_the_agent_is_off_a_route_is_refused_without_a_request() -> None:
    backend, _ = stub()
    switch = Switch(off=True)
    backend.attach(switch)
    asked = 0

    async def call() -> int:
        nonlocal asked
        asked += 1
        return 1

    with pytest.raises(FadenstackApiError) as caught:
        await backend.route(call)
    assert asked == 0
    assert (caught.value.status, caught.value.code, caught.value.type) == (403, ErrorCodes.AGENT_DISABLED, "permission_error")
    assert caught.value.message == TURNED_OFF_TEXT
    assert await backend.route(call, True) == 1  # the profile, the events and the manifest are still asked
    assert asked == 1


async def test_an_agent_disabled_answer_turns_the_agent_off_for_everything_else() -> None:
    backend, _ = stub()
    switch = Switch()
    backend.attach(switch)
    disabled = FadenstackApiError(403, "off", code=ErrorCodes.AGENT_DISABLED, type="permission_error")

    async def refused() -> int:
        raise disabled

    with pytest.raises(FadenstackApiError) as caught:
        await backend.route(refused)
    assert caught.value is disabled
    assert switch.marked == 1
    assert switch.turned_off


async def test_other_errors_and_a_refusal_of_a_route_that_works_while_off_do_not_turn_the_agent_off() -> None:
    backend, _ = stub()
    switch = Switch()
    backend.attach(switch)

    async def forbidden() -> int:
        raise FadenstackApiError(403, "no", code="agent_not_granted")

    async def disabled() -> int:
        raise FadenstackApiError(403, "off", code=ErrorCodes.AGENT_DISABLED)

    with pytest.raises(FadenstackApiError):
        await backend.route(forbidden)
    with pytest.raises(FadenstackApiError):
        await backend.route(disabled, True)
    assert switch.marked == 0


async def test_without_an_agent_attached_an_agent_disabled_answer_is_only_passed_on() -> None:
    backend, _ = stub()

    async def disabled() -> int:
        raise FadenstackApiError(403, "off", code=ErrorCodes.AGENT_DISABLED)

    with pytest.raises(FadenstackApiError):
        await backend.route(disabled)


async def test_every_method_asks_the_agent_resource_with_its_arguments() -> None:
    backend, rec = stub()
    events: Sequence[AgentClientEvent] = [SessionStatsEvent(turns=1)]
    check = cast("HostToolCheck", object())
    request, extension = object(), object()
    await backend.get_profile()
    await backend.report(events)
    await backend.report_manifest(cast("Any", "manifest"))
    await backend.set_user_language("de")
    await backend.list_skills(query="q", limit=3)
    await backend.list_tools()
    await backend.answer_approval("a1", True, AnswerScope.CHAT, "sha")
    await backend.check_host_tool(check)
    await backend.create_grant(cast("Any", request), conversation_id="c", step_up_proof="p")
    await backend.report_grant("g", ["x", "y"])
    await backend.get_grant("g")
    await backend.extend_grant("g", cast("Any", extension))
    await backend.revoke_grant("g")
    await backend.pause_grant("g")
    await backend.resume_grant("g")
    await backend.list_grants()
    await backend.start_step_up(5, "1.0")
    await backend.poll_step_up("code")
    assert rec.calls == [
        ("get_profile", (), {}),
        ("report", (events,), {}),
        ("report_manifest", ("manifest",), {}),
        ("set_user_language", ("de",), {}),
        ("list_skills", (), {"query": "q", "limit": 3}),
        ("list_tools", (), {}),
        ("answer_approval", ("a1", True, AnswerScope.CHAT, "sha"), {}),
        ("check_host_tool", (check,), {}),
        ("create_grant", (request,), {"conversation_id": "c", "step_up_proof": "p"}),
        ("report_grant", ("g", ["x", "y"]), {}),
        ("get_grant", ("g",), {}),
        ("extend_grant", ("g", extension), {}),
        ("revoke_grant", ("g",), {}),
        ("pause_grant", ("g",), {}),
        ("resume_grant", ("g",), {}),
        ("list_grants", (), {}),
        ("start_step_up", (5, "1.0"), {}),
        ("poll_step_up", ("code",), {}),
    ]


async def test_while_off_only_the_profile_the_events_the_manifest_and_the_step_up_are_asked() -> None:
    backend, rec = stub()
    backend.attach(Switch(off=True))
    await backend.get_profile()
    await backend.report([])
    await backend.report_manifest(cast("Any", "m"))
    await backend.start_step_up()
    await backend.poll_step_up("c")
    assert [c[0] for c in rec.calls] == ["get_profile", "report", "report_manifest", "start_step_up", "poll_step_up"]
    for refused in (
        backend.set_user_language(None),
        backend.list_skills(),
        backend.list_tools(),
        backend.answer_approval("a", True, AnswerScope.ONCE),
        backend.check_host_tool(cast("HostToolCheck", object())),
        backend.create_grant(cast("Any", object())),
        backend.report_grant("g", []),
        backend.get_grant("g"),
        backend.extend_grant("g", cast("Any", object())),
        backend.revoke_grant("g"),
        backend.pause_grant("g"),
        backend.resume_grant("g"),
        backend.list_grants(),
    ):
        with pytest.raises(FadenstackApiError, match="turned this agent off"):
            await refused
    assert len(rec.calls) == 5


async def test_a_client_without_an_agent_fails_a_call_with_a_type_error() -> None:
    backend = ServerBackend(cast("FadenstackClient", StubClient(None)))
    with pytest.raises(TypeError, match="no agent"):
        await backend.get_profile()


def test_the_transport_rules_give_the_client_the_logger_and_announce_bypass_only_when_asked() -> None:
    gateway = FakeGateway()
    seen: list[LogEvent] = []

    class Logger:
        def log(self, event: LogEvent) -> None:
            seen.append(event)

    client = FadenstackClient(server_url=gateway.server_url, agent="a", transport=gateway.transport)
    backend = ServerBackend(client)
    backend.apply_transport_rules(ServerTransportRules(logger=None, announces_bypass=False))
    assert client.transport.logger is None
    assert client.transport.announced == ()
    logger = Logger()
    backend.apply_transport_rules(ServerTransportRules(logger=logger, announces_bypass=True))
    assert client.transport.logger is logger
    assert client.transport.announced == BYPASS_SUPPORTS


def test_a_client_that_has_a_logger_keeps_it() -> None:
    gateway = FakeGateway()

    class Own:
        def log(self, event: LogEvent) -> None:
            return None

    class Other:
        def log(self, event: LogEvent) -> None:
            return None

    own = Own()
    client = FadenstackClient(server_url=gateway.server_url, agent="a", transport=gateway.transport, logger=own)
    ServerBackend(client).apply_transport_rules(ServerTransportRules(logger=Other(), announces_bypass=False))
    assert client.transport.logger is own


async def test_against_the_fake_gateway_a_turned_off_agent_still_gives_its_profile_and_refuses_the_rest() -> None:
    gateway = FakeGateway(agents=[FakeAgent(slug="excel", name="Excel")])
    client = await signed_in(gateway, "excel")
    backend = ServerBackend(client)
    switch = Switch()
    backend.attach(switch)
    assert (await backend.get_profile()).slug == "excel"
    assert backend.accepts_events is True
    assert (await backend.list_skills()).available is not None

    gateway.turn_off()
    assert (await backend.get_profile()).slug == "excel"
    sent = len(gateway.requests)
    with pytest.raises(FadenstackApiError) as caught:
        await backend.list_grants()
    assert caught.value.is_agent_disabled
    assert switch.turned_off  # the server's own answer turned the switch
    after = len(gateway.requests)
    assert after == sent + 1
    with pytest.raises(FadenstackApiError):
        await backend.list_grants()
    assert len(gateway.requests) == after  # refused here, without a request
    await backend.report([SessionStatsEvent(turns=1)])  # the events still go
    assert len(gateway.requests) == after + 1
