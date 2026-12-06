"""Sign-in, and the tokens' renewal. TypeScript: `test/auth.test.ts`.

Added for the port, on `FadenstackTransport` beside the client: the group `tokens` as `test_*_through_the_transport` (the client's
own are the same cases without that ending), and the plain-http refusals of the provider and the login.

Adaptations: `never sends the browser's cookies` plays a server that sets a cookie on every answer, and checks that no later
request carries one (TypeScript checks `credentials: "omit"` on each `fetch`, which `httpx2` has no counterpart of).
"""

import asyncio
from dataclasses import dataclass
from datetime import timedelta

import httpx2
import pytest

from fadenstack.client.auth.tokens import (
    AgentTokenProvider,
    MemoryTokenStore,
    TokenStore,
    login_with_password,
)
from fadenstack.client.client import FadenstackClient
from fadenstack.client.errors import (
    FadenstackApiError,
    FadenstackError,
    FadenstackHttpsRequiredError,
    FadenstackPermissionError,
    FadenstackSignInRequiredError,
    FadenstackUnreachableError,
)
from fadenstack.client.http.transport import FadenstackTransport
from fadenstack.client.resources.agent_setup import create_agent, list_models
from fadenstack.testing import FakeGateway, FakeUser
from fadenstack.testing.fake_gateway import FakeCreatedAgent

from .clock import Clock, answering, failing, text_response

REFRESH = "/api/agent-tokens/refresh"


@dataclass
class Setup:
    gateway: FakeGateway
    tokens: AgentTokenProvider
    store: TokenStore
    clock: Clock
    client: FadenstackClient


def setup(**options: object) -> Setup:
    """A gateway and a provider on one clock the test moves."""
    clock = Clock()
    gateway = FakeGateway(now=clock.now, **options)  # type: ignore[arg-type]
    store = MemoryTokenStore()
    tokens = AgentTokenProvider(
        api_url=gateway.server_url, agent="test-agent", store=store, transport=gateway.transport, now=clock.now
    )
    client = FadenstackClient(server_url=gateway.server_url, agent="test-agent", credentials=tokens, transport=gateway.transport)
    return Setup(gateway, tokens, store, clock, client)


async def login(gateway: FakeGateway, email: str = "user@example.com", password: str = "secret") -> str:  # noqa: S107
    return await login_with_password(api_url=gateway.server_url, email=email, password=password, transport=gateway.transport)


async def test_logs_in_with_a_password_and_signs_in_to_the_agent_with_a_device_label() -> None:
    s = setup()
    token_set = await s.tokens.sign_in(await login(s.gateway), "Chrome on PC-7")
    assert token_set.device_id.startswith("device-")
    assert await s.tokens.is_signed_in() is True
    assert (s.gateway.sign_ins[0].agent, s.gateway.sign_ins[0].label) == ("test-agent", "Chrome on PC-7")


async def test_says_plainly_when_the_password_is_wrong() -> None:
    s = setup()
    with pytest.raises(FadenstackApiError) as raised:
        await login(s.gateway, password="nope")
    assert str(raised.value) == "The e-mail or password is not right."


async def test_tells_no_answer_at_all_apart_from_a_refusal() -> None:
    offline = failing(httpx2.ConnectError("Failed to fetch"))
    with pytest.raises(FadenstackUnreachableError) as raised:
        await login_with_password(api_url="https://faden.example.com", email="u@x", password="p", transport=offline)
    assert isinstance(raised.value.__cause__, httpx2.ConnectError)


async def test_says_when_the_address_answers_with_a_web_page_instead_of_the_api() -> None:
    page, _ = answering(lambda: text_response(200, "<!doctype html><title>Console</title>"))
    with pytest.raises(FadenstackApiError) as raised:
        await login_with_password(api_url="https://faden.example.com/admin", email="u@x", password="p", transport=page)
    assert raised.value.code == "not_fadenstack"


async def test_says_there_is_no_such_agent_404_apart_from_no_access_403() -> None:
    s = setup()
    token = await login(s.gateway)
    other = AgentTokenProvider(
        api_url=s.gateway.server_url, agent="no-such-agent", store=MemoryTokenStore(), transport=s.gateway.transport
    )
    with pytest.raises(FadenstackApiError) as raised:
        await other.sign_in(token)
    assert not isinstance(raised.value, FadenstackPermissionError)
    assert raised.value.status == 404
    assert await s.tokens.is_signed_in() is False


async def test_creates_the_agent_from_the_apps_definition_for_someone_with_agents_create_then_signs_in_to_it() -> None:
    s = setup(
        agents=[],
        users=[
            FakeUser(email="admin@example.com", password="p", creates_agents=True, agents=[]),
            FakeUser(email="u@x", password="p"),
        ],
    )
    gateway = s.gateway
    definition = {
        "slug": "test-agent",
        "name": "Test agent",
        "version": {"host_tool_contract": [{"name": "read_page", "risk": "read"}]},
    }

    user = await login(gateway, "u@x", "p")
    with pytest.raises(FadenstackPermissionError):
        await create_agent(api_url=gateway.server_url, login_token=user, definition=definition, transport=gateway.transport)

    admin = await login(gateway, "admin@example.com", "p")
    assert await list_models(server_url=gateway.server_url, login_token=admin, transport=gateway.transport) == ["fake-model"]
    created = await create_agent(
        api_url=gateway.server_url, login_token=admin, definition=definition, transport=gateway.transport
    )
    assert (created.slug, created.status) == ("test-agent", "draft")
    assert gateway.created_agents == [FakeCreatedAgent(slug="test-agent", by="admin@example.com", body=definition)]
    await s.tokens.sign_in(admin)
    assert await s.tokens.is_signed_in() is True
    with pytest.raises(FadenstackApiError) as again:
        await create_agent(api_url=gateway.server_url, login_token=admin, definition=definition, transport=gateway.transport)
    assert again.value.status == 409


async def test_never_sends_the_browsers_cookies_a_console_session_must_not_act_instead_of_the_apps_user() -> None:
    gateway = FakeGateway(users=[FakeUser(email="user@example.com", password="secret", creates_agents=True)])
    seen: list[tuple[str, str | None]] = []

    async def console(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.url.path, request.headers.get("cookie")))
        response = await gateway.handle(request)
        response.headers["set-cookie"] = "console=session; Path=/"  # a console session the answer tries to start
        return response

    transport = httpx2.MockTransport(console)
    client, tokens = FadenstackClient.for_agent(server_url=gateway.server_url, agent="test-agent", transport=transport)
    token = await login_with_password(
        api_url=gateway.server_url, email="user@example.com", password="secret", transport=transport
    )
    await list_models(server_url=gateway.server_url, login_token=token, transport=transport)
    await create_agent(
        api_url=gateway.server_url, login_token=token, definition={"slug": "other-agent", "name": "Other"}, transport=transport
    )
    await tokens.sign_in(token)
    assert client.agent is not None
    await client.agent.get_profile()
    await client.agent.get_profile()
    assert [path for path, _ in seen] == [
        "/api/auth/jwt/login",
        "/v1/models",
        "/api/agents",
        "/api/agent-tokens",
        "/v1/agents/test-agent/profile",
        "/v1/agents/test-agent/profile",
    ]
    assert all(cookie is None for _, cookie in seen)


async def test_is_refused_without_a_grant() -> None:
    s = setup(users=[FakeUser(email="u@x", password="p", agents=[])])
    token = await login(s.gateway, "u@x", "p")
    with pytest.raises(FadenstackPermissionError):
        await s.tokens.sign_in(token)


async def test_requires_a_sign_in_before_the_first_request() -> None:
    s = setup()
    assert s.client.agent is not None
    with pytest.raises(FadenstackSignInRequiredError):
        await s.client.agent.get_profile()


# -- tokens ------------------------------------------------------------------------------------------------


async def signed_in_client(**options: object) -> Setup:
    s = setup(**options)
    await s.tokens.sign_in(await login(s.gateway))
    return s


async def client_profile(s: Setup) -> str:
    assert s.client.agent is not None
    return (await s.client.agent.get_profile()).slug


async def test_renews_the_access_token_before_it_expires_with_one_refresh_for_every_caller() -> None:
    s = await signed_in_client(access_ttl=timedelta(seconds=60))
    s.clock.tick(45_000)  # within 30 s of the end
    await asyncio.gather(client_profile(s), client_profile(s), client_profile(s))
    assert refreshes(s) == 1


@pytest.mark.parametrize(("ttl", "before", "after"), [(300, 260_000, 275_000), (120, 80_000, 95_000)])
async def test_refreshes_from_expires_in_and_assumes_no_lifetime(ttl: int, before: int, after: int) -> None:
    s = await signed_in_client(access_ttl=timedelta(seconds=ttl))
    s.clock.tick(before)  # more than 30 s before the end
    await client_profile(s)
    assert refreshes(s) == 0
    s.clock.tick(after - before)  # within 30 s of the end
    await client_profile(s)
    assert refreshes(s) == 1


async def test_retries_once_with_a_fresh_token_when_the_server_refuses_the_token_401() -> None:
    s = await signed_in_client()
    s.gateway.expire_access_tokens()
    assert await client_profile(s) == "test-agent"
    assert refreshes(s) == 1


async def test_ends_the_sign_in_on_this_device_when_the_server_revoked_it() -> None:
    s = await signed_in_client()
    s.gateway.revoke()
    s.gateway.expire_access_tokens()
    with pytest.raises(FadenstackSignInRequiredError):
        await client_profile(s)
    assert await s.tokens.is_signed_in() is False
    assert await s.store.load(AgentTokenProvider.store_key(s.gateway.server_url, "test-agent")) is None


async def test_asks_for_a_new_sign_in_once_the_refresh_token_expired() -> None:
    s = await signed_in_client(access_ttl=timedelta(seconds=60), refresh_ttl=timedelta(seconds=120))
    s.clock.tick(121_000)
    with pytest.raises(FadenstackSignInRequiredError):
        await client_profile(s)


# -- tokens: the same rules, through the transport instead of the client ---------------------------------


async def signed_in(**options: object) -> tuple[Setup, FadenstackTransport]:
    s = setup(**options)
    await s.tokens.sign_in(await login(s.gateway))
    transport = FadenstackTransport(server_url=s.gateway.server_url, credentials=s.tokens, transport=s.gateway.transport)
    return s, transport


async def profile(transport: FadenstackTransport) -> dict[str, object]:
    found = await transport.get(transport.gateway("v1/agents/test-agent/profile"))
    assert isinstance(found, dict)
    return found  # pyright: ignore[reportUnknownVariableType]


def refreshes(s: Setup) -> int:
    return len([r for r in s.gateway.requests if r.path == REFRESH])


async def test_renews_the_access_token_before_it_expires_with_one_refresh_for_every_caller_through_the_transport() -> None:
    s, transport = await signed_in(access_ttl=timedelta(seconds=60))
    s.clock.tick(45_000)  # within 30 s of the end
    await asyncio.gather(profile(transport), profile(transport), profile(transport))
    assert refreshes(s) == 1


@pytest.mark.parametrize(("ttl", "before", "after"), [(300, 260_000, 275_000), (120, 80_000, 95_000)])
async def test_refreshes_from_expires_in_and_assumes_no_lifetime_through_the_transport(ttl: int, before: int, after: int) -> None:
    s, transport = await signed_in(access_ttl=timedelta(seconds=ttl))
    s.clock.tick(before)  # more than 30 s before the end
    await profile(transport)
    assert refreshes(s) == 0
    s.clock.tick(after - before)  # within 30 s of the end
    await profile(transport)
    assert refreshes(s) == 1


async def test_retries_once_with_a_fresh_token_when_the_server_refuses_the_token_401_through_the_transport() -> None:
    s, transport = await signed_in()
    s.gateway.expire_access_tokens()
    assert (await profile(transport))["slug"] == "test-agent"
    assert refreshes(s) == 1


async def test_ends_the_sign_in_on_this_device_when_the_server_revoked_it_through_the_transport() -> None:
    s, transport = await signed_in()
    s.gateway.revoke()
    s.gateway.expire_access_tokens()
    with pytest.raises(FadenstackSignInRequiredError):
        await profile(transport)
    assert await s.tokens.is_signed_in() is False
    assert await s.store.load(AgentTokenProvider.store_key(s.gateway.server_url, "test-agent")) is None


async def test_asks_for_a_new_sign_in_once_the_refresh_token_expired_through_the_transport() -> None:
    s, transport = await signed_in(access_ttl=timedelta(seconds=60), refresh_ttl=timedelta(seconds=120))
    s.clock.tick(121_000)
    with pytest.raises(FadenstackSignInRequiredError):
        await profile(transport)


async def test_keeps_the_sign_in_in_its_store_for_the_next_run() -> None:
    s, _ = await signed_in()
    again = AgentTokenProvider(
        api_url=s.gateway.server_url, agent="test-agent", store=s.store, transport=s.gateway.transport, now=s.clock.now
    )
    assert await again.is_signed_in() is True
    assert (await again.get_access_token()).startswith("access.")


async def test_requires_a_sign_in_before_the_first_request_through_the_transport() -> None:
    s = setup()
    transport = FadenstackTransport(server_url=s.gateway.server_url, credentials=s.tokens, transport=s.gateway.transport)
    with pytest.raises(FadenstackSignInRequiredError):
        await profile(transport)


# -- plain http ----------------------------------------------------------------------------------------


def never() -> httpx2.MockTransport:
    return failing(RuntimeError("nothing may be sent"))


async def test_sends_no_password_login_or_token_to_another_machine_over_plain_http() -> None:
    sent: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        raise RuntimeError("nothing may be sent")

    transport = httpx2.MockTransport(handler)
    with pytest.raises(FadenstackHttpsRequiredError, match="https"):
        AgentTokenProvider(api_url="http://faden.lan", agent="a", transport=transport)
    with pytest.raises(FadenstackHttpsRequiredError, match="https"):
        await login_with_password(api_url="http://faden.lan", email="user@example.com", password="secret", transport=transport)
    with pytest.raises(FadenstackHttpsRequiredError, match="https"):
        await list_models(server_url="http://faden.lan", login_token="t", transport=transport)
    with pytest.raises(FadenstackHttpsRequiredError, match="https"):
        await create_agent(
            api_url="http://faden.lan",
            login_token="t",
            definition={"slug": "a", "name": "A"},
            transport=transport,
        )
    assert sent == []


async def test_allows_plain_http_to_this_machine_or_to_another_when_the_app_says_so() -> None:
    for url in ["http://localhost:8000", "http://127.0.0.1:8000", "http://[::1]:8000"]:
        AgentTokenProvider(api_url=url, agent="a")
    AgentTokenProvider(api_url="http://faden.lan", agent="a", allow_insecure_http=True)
    # It reaches the transport: the fake's own error, a plain FadenstackError since it is not a network failure (sdk 0.3.1).
    with pytest.raises(FadenstackError, match="nothing may be sent"):
        await login_with_password(
            api_url="http://faden.lan", email="user@example.com", password="secret", transport=never(), allow_insecure_http=True
        )
