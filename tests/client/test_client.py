"""What `FadenstackClient` owns, and what it keeps of its options. TypeScript has no test of its own for these (a client is
closed by the garbage collector there); these cases are written for the port."""

from datetime import timedelta

import httpx2

from fadenstack.client.auth.tokens import AgentTokenProvider, MemoryTokenStore, StaticTokenProvider
from fadenstack.client.client import FadenstackClient
from fadenstack.client.models import ServerFeatures
from fadenstack.client.tools.tool_modes import ToolMode
from fadenstack.testing import FakeGateway

from .signed_in import login


class Watched(httpx2.AsyncBaseTransport):
    """The app's own transport, which tells whether it was closed."""

    def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
        self.inner = inner
        self.closed = False

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        self.closed = True


async def test_closes_what_it_opened_and_never_the_transport_the_app_passed_in() -> None:
    gateway = FakeGateway()
    app = Watched(gateway.transport)
    async with FadenstackClient(server_url=gateway.server_url, credentials=StaticTokenProvider("t"), transport=app) as client:
        assert (await client.get_features()).edition
        opened = client.transport.client
        assert not opened.is_closed
    assert opened.is_closed
    assert app.closed is False


async def test_for_agent_gives_the_client_and_the_sign_in_it_uses() -> None:
    gateway = FakeGateway()
    store = MemoryTokenStore()
    client, tokens = FadenstackClient.for_agent(
        server_url=gateway.server_url, agent="test-agent", store=store, transport=gateway.transport, tool_mode=ToolMode.AUTO
    )
    assert isinstance(tokens, AgentTokenProvider)
    assert client.options.credentials is tokens
    assert (client.options.agent, client.options.tool_mode, client.options.gateway_events) == ("test-agent", ToolMode.AUTO, True)
    assert client.options.timeout == timedelta(minutes=5)
    await tokens.sign_in(await login(gateway))
    assert client.agent is not None
    assert (await client.agent.get_profile()).slug == "test-agent"
    assert await store.load(AgentTokenProvider.store_key(gateway.server_url, "test-agent")) is not None
    await client.aclose()


async def test_reads_the_servers_edition_and_features() -> None:
    gateway = FakeGateway()
    client = FadenstackClient(
        server_url=gateway.server_url, credentials=StaticTokenProvider(await login(gateway)), transport=gateway.transport
    )
    features = await client.get_features()
    assert isinstance(features, ServerFeatures)
    assert (features.edition, features.features) == ("community", ["agents"])
    assert client.agent is None
