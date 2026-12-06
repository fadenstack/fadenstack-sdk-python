"""The server backend and a host's own client, through a whole agent: what the builder announces on a client it was given, the
logger it gives, the server's errors that pass through the backend unchanged, and the public additions of the agent.
TypeScript: `test/backend.test.ts`. The backend on its own is tested in `test_backend_unit.py`.

Adaptations: the platform's error inside an error is its `__cause__`; the app's own `fetch` that refuses is the client's
transport (the fake gateway's `httpx2.MockTransport`, whose handler is replaced) that raises, a `httpx2.ConnectError` for "the
server cannot be reached" (TypeScript: a `TypeError` of `fetch`) and any other error for "the app's own refusal"; the case of a
tool source that sees the context follows the agent's `clock` as a `datetime`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2
import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.backend import AgentConnection
from fadenstack.agents.grants import STEP_UP_REQUIRED
from fadenstack.agents.stages import AgentContext
from fadenstack.agents.tools import AgentTool
from fadenstack.client import (
    BYPASS_SUPPORTS,
    FadenstackApiError,
    FadenstackAuthenticationError,
    FadenstackClient,
    FadenstackError,
    FadenstackUnreachableError,
    LogEvent,
)
from fadenstack.client.grants import GrantKind, GrantRequest
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_grants import FakeGrantsOptions

from .agent_level_support import approve
from .grant_support import WITHOUT_BYPASS
from .helpers import PAGE_CONTRACT, setup


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def host_client(gateway: FakeGateway, logger: object = None) -> FadenstackClient:
    client, _tokens = FadenstackClient.for_agent(
        server_url=gateway.server_url,
        agent="docs",
        transport=gateway.transport,
        logger=logger,  # type: ignore[arg-type]
    )
    return client


class Logger:
    def log(self, event: LogEvent) -> None:
        return None


class Opener:
    """A step-up handler: opens the page, reports how it stands."""

    async def open(self, request: object) -> bool:
        return True

    def report(self, request: object, stage: object) -> None:
        return None


class OpenerThatApproves(Opener):
    """An approval handler that is a step-up handler too (`open` and `report`)."""

    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(approved=False)


class Declines:
    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(approved=False)


class TestTheServerBackendAndAHostsOwnClient:
    def test_announces_the_bypass_flow_on_the_client_it_was_given_only_where_the_app_opens_a_second_sign_in(self) -> None:
        gateway = FakeGateway(agents=[FakeAgent(slug="docs")])
        plain = host_client(gateway)
        FadenstackAgent.create_builder().use_client(plain).use_approvals(Declines()).build()
        assert plain.transport.announced == ()

        own = host_client(gateway)
        FadenstackAgent.create_builder().use_client(own).use_step_up_handler(Opener()).build()  # type: ignore[arg-type]
        assert own.transport.announced == BYPASS_SUPPORTS

        # An approval handler that is one too (open and report) is enough.
        via_approvals = host_client(gateway)
        FadenstackAgent.create_builder().use_client(via_approvals).use_approvals(OpenerThatApproves()).build()
        assert via_approvals.transport.announced == BYPASS_SUPPORTS

    def test_gives_the_agents_logger_to_a_client_without_one_and_leaves_the_logger_a_client_has(self) -> None:
        gateway = FakeGateway(agents=[FakeAgent(slug="docs")])
        mine, theirs = Logger(), Logger()
        bare = host_client(gateway)
        FadenstackAgent.create_builder().use_client(bare).use_logging(mine).build()
        assert bare.transport.logger is mine
        logging = host_client(gateway, theirs)
        FadenstackAgent.create_builder().use_client(logging).use_logging(mine).build()
        assert logging.transport.logger is theirs

    def test_does_not_touch_the_client_when_the_build_fails(self) -> None:
        gateway = FakeGateway(agents=[FakeAgent(slug="docs")])
        client = host_client(gateway)
        with pytest.raises(Exception, match="one agent per client"):
            FadenstackAgent.create_builder().use_client(client).use_agent("other").use_step_up_handler(
                Opener()  # type: ignore[arg-type]
            ).build()
        assert client.transport.announced == ()


GRANTS_ON = FakeGrantsOptions(approvals=WITHOUT_BYPASS)


async def failure(call: Awaitable[object]) -> BaseException | None:
    try:
        await call
    except BaseException as error:
        return error
    return None


def always_raises(error: BaseException) -> Callable[[httpx2.Request], httpx2.Response]:
    """What the client's own transport answers with from now on: it raises `error` for every request."""

    def handler(_request: httpx2.Request) -> httpx2.Response:
        raise error

    return handler


class TestTheServersErrorsPassThroughTheBackendUnchanged:
    async def test_the_step_up_challenge_arrives_as_an_authentication_error_with_its_code_bypass_retries_on_it(self) -> None:
        s = await setup({"grants": GRANTS_ON, "agents": [FakeAgent(slug="docs", contract=list(PAGE_CONTRACT))]})
        await s.agent.start()
        error = await failure(s.agent.backend.create_grant(GrantRequest(kind=GrantKind.BYPASS, minutes=10), conversation_id="c1"))
        assert isinstance(error, FadenstackAuthenticationError)
        assert error.code == STEP_UP_REQUIRED

    async def test_404_on_a_grant_is_an_api_error_with_its_status_the_grant_lifecycle_reads_it(self) -> None:
        s = await setup({"grants": GRANTS_ON, "agents": [FakeAgent(slug="docs", contract=list(PAGE_CONTRACT))]})
        await s.agent.start()
        error = await failure(s.agent.backend.get_grant("g-none"))
        assert isinstance(error, FadenstackApiError)
        assert error.status == 404
        resumed = await failure(s.agent.backend.resume_grant("g-none"))
        assert isinstance(resumed, FadenstackApiError)
        assert resumed.status == 404

    async def test_an_unreachable_server_is_a_fadenstack_unreachable_error_with_the_platforms_error_inside(self) -> None:
        s = await setup({"grants": GRANTS_ON, "agents": [FakeAgent(slug="docs", contract=list(PAGE_CONTRACT))]})
        await s.agent.start()
        down = httpx2.ConnectError("fetch failed")
        s.gateway.transport.handler = always_raises(down)  # type: ignore[assignment]
        for call in [s.agent.backend.list_grants(), s.agent.backend.start_step_up(5)]:
            error = await failure(call)
            assert isinstance(error, FadenstackUnreachableError)
            assert error.__cause__ is down

    async def test_a_request_the_apps_own_transport_refuses_is_a_plain_error_with_the_apps_error_inside_not_unreachable(
        self,
    ) -> None:
        s = await setup({"grants": GRANTS_ON, "agents": [FakeAgent(slug="docs", contract=list(PAGE_CONTRACT))]})
        await s.agent.start()
        refused = RuntimeError("Access to this source ended.")
        s.gateway.transport.handler = always_raises(refused)  # type: ignore[assignment]
        for call in [s.agent.backend.list_grants(), s.agent.backend.start_step_up(5)]:
            error = await failure(call)
            assert isinstance(error, FadenstackError)
            assert not isinstance(error, FadenstackUnreachableError)
            assert error.__cause__ is refused


class TestThePublicAdditions:
    async def test_an_agent_on_a_server_is_governed_and_its_server_client_is_its_client(self) -> None:
        s = await setup()
        assert s.agent.connection == AgentConnection.GOVERNED
        assert s.agent.server_client is s.client
        assert s.agent.client is s.client

    async def test_lists_the_servers_tools_as_the_route_gives_them_and_none_from_a_server_without_the_route(self) -> None:
        listed = await setup(
            {"agents": [FakeAgent(slug="docs", server_tools=[{"name": "search", "server": "wiki", "enabled": False}])]}
        )
        tools = await listed.agent.list_server_tools()
        assert tools is not None
        assert [(t.name, t.server, t.enabled) for t in tools] == [("search", "wiki", False)]
        older = await setup()
        assert await older.agent.list_server_tools() is None

    async def test_a_tool_source_sees_the_client_the_server_client_and_the_connection_also_after_a_profile_refresh(self) -> None:
        seen: list[tuple[object, object, object]] = []

        class Source:
            async def get_tools(self, context: AgentContext) -> Sequence[AgentTool]:
                seen.append((context.client, context.server_client, context.connection))
                return []

        s = await setup({}, approve, lambda b: b.add_tool_source(Source()))
        await s.agent.start()
        assert seen == [(s.client, s.client, AgentConnection.GOVERNED)]
        s.agent.clock = lambda: datetime.now(UTC) + timedelta(seconds=120)
        await s.agent.refresh_profile()
        assert s.agent.context.client is s.client
        assert s.agent.context.connection == AgentConnection.GOVERNED
