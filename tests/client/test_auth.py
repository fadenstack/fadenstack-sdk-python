"""Sign-in, and the tokens' renewal. TypeScript: `test/auth.test.ts`.

Not yet ported (they need `FadenstackClient`, `createAgent` and `listModels`): in `sign-in`, `creates the agent from the app's
definition for someone with agents:create, then signs in to it`, `never sends the browser's cookies: a console session must not
act instead of the app's user` and `requires a sign-in before the first request`; the whole group `tokens` (every case reads
the agent's profile through the client), and in `plain http` the case `sends no password, login or token to another machine
over plain http` (it also tries `createAgent` and `listModels`).

Added for the port, on `FadenstackTransport` in the client's place: the group `tokens` as `test_*_through_the_transport`, and
the plain-http refusals of the provider and the login.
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
from fadenstack.client.errors import (
    FadenstackApiError,
    FadenstackError,
    FadenstackHttpsRequiredError,
    FadenstackPermissionError,
    FadenstackSignInRequiredError,
    FadenstackUnreachableError,
)
from fadenstack.client.http.transport import FadenstackTransport
from fadenstack.testing import FakeGateway, FakeUser

from .clock import Clock, answering, failing, text_response

REFRESH = "/api/agent-tokens/refresh"


@dataclass
class Setup:
    gateway: FakeGateway
    tokens: AgentTokenProvider
    store: TokenStore
    clock: Clock


def setup(**options: object) -> Setup:
    """A gateway and a provider on one clock the test moves."""
    clock = Clock()
    gateway = FakeGateway(now=clock.now, **options)  # type: ignore[arg-type]
    store = MemoryTokenStore()
    tokens = AgentTokenProvider(
        api_url=gateway.server_url, agent="test-agent", store=store, transport=gateway.transport, now=clock.now
    )
    return Setup(gateway, tokens, store, clock)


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


async def test_is_refused_without_a_grant() -> None:
    s = setup(users=[FakeUser(email="u@x", password="p", agents=[])])
    token = await login(s.gateway, "u@x", "p")
    with pytest.raises(FadenstackPermissionError):
        await s.tokens.sign_in(token)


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


async def test_sends_no_password_or_login_to_another_machine_over_plain_http() -> None:
    sent: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        raise RuntimeError("nothing may be sent")

    transport = httpx2.MockTransport(handler)
    with pytest.raises(FadenstackHttpsRequiredError, match="https"):
        AgentTokenProvider(api_url="http://faden.lan", agent="a", transport=transport)
    with pytest.raises(FadenstackHttpsRequiredError, match="https"):
        await login_with_password(api_url="http://faden.lan", email="user@example.com", password="secret", transport=transport)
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
