"""Sign-in by pairing (.NET PairingTests): the code, the polling rules, the saved sign-in, and signing out. TypeScript:
`test/pairing.test.ts`.

The case `signs a person in: approved in the console, the app chats with the tokens it got` is played twice: with the client
(under its TypeScript name), and with `FadenstackTransport` in the client's place (`..._through_the_transport`).

Adaptations: a pairing is cancelled by cancelling the task (TypeScript: an `AbortSignal`, and the overload that takes one in
place of the options has no counterpart, so its call is left out of `sends agents (the first included) only for several
agents, and none for one`); `export` gives a `PairingExport` whose plain data are `to_json` and `from_json` (TypeScript: the
object itself, round-tripped through `JSON.stringify`); a network failure is `httpx2.ConnectError`; durations are `timedelta`s,
compared in ms as TypeScript compares them.
"""

import asyncio
import dataclasses
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest

from fadenstack.client.auth.pairing import (
    AgentPairing,
    FadenstackPairingAgentError,
    FadenstackPairingDeniedError,
    FadenstackPairingExpiredError,
    FadenstackPairingUnsupportedError,
    PairingClient,
    PairingExport,
    PairingProgress,
    PairingStart,
    PairingState,
)
from fadenstack.client.auth.tokens import AgentTokenProvider, MemoryTokenStore, SignedInUser, TokenSet
from fadenstack.client.client import FadenstackClient
from fadenstack.client.errors import (
    FadenstackError,
    FadenstackHttpsRequiredError,
    FadenstackPairingPageElsewhereError,
    FadenstackRateLimitedError,
    FadenstackSignInRequiredError,
)
from fadenstack.client.http.transport import FadenstackTransport
from fadenstack.client.logging import LogEvent
from fadenstack.testing import FakeAgent, FakeGateway, FakeModelRequest, FakePairingOptions, FakeReply

from .clock import Clock, answering, body_of, json_response, ms


async def no_delay(wait: timedelta) -> None:
    await asyncio.sleep(0)


PAIRING = "PAIRING-SECRET-9f3a"
AGENT = "docs-assistant"
SERVER = "https://faden.test"
APP = PairingClient(name="Browser assistant", version="1.2.3", os="Chrome 140")
SECRETS = re.compile(r"SECRET|BDWP|anna@|10\.0\.0\.1")


def start_answer(interval: int = 5) -> dict[str, Any]:
    return {
        "pairing_code": PAIRING,
        "user_code": "BDWP-HTQX",
        "verification_uri": f"{SERVER}/pair",
        "verification_uri_complete": f"{SERVER}/pair#code=BDWP-HTQX",
        "expires_in": 600,
        "interval": interval,
    }


def tokens(with_user: bool = True) -> dict[str, Any]:
    return {
        "access_token": "access-SECRET-1",
        "token_type": "bearer",
        "expires_in": 600,
        "refresh_token": "refresh-SECRET-1",
        "refresh_expires_in": 86_400,
        "device_id": "device-1",
        "agent_id": "a-1",
        "agent": AGENT,
        "user": {"id": "aaaaaaaa-1111", "email": "anna@example.com", "display_name": "Anna Weber"} if with_user else None,
    }


def pending(error: str) -> httpx2.Response:
    return json_response(400, {"error": error, "error_description": error})


Poll = Callable[[], httpx2.Response]


class Rig:
    """A scripted server: the start answers, the polls come from a queue (a function may raise as a network error), the clock
    moves with the waits."""

    def __init__(self) -> None:
        self.clock = Clock()
        self.waits: list[int] = []
        self.requests: list[tuple[str, dict[str, Any], httpx2.Headers]] = []
        self.polls: list[Poll] = []
        self.store = MemoryTokenStore()
        self.start_status = 201
        self.start_body: dict[str, Any] = start_answer()
        self.transport = httpx2.MockTransport(self.handle)

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content or b"{}")
        self.requests.append((request.url.path, body, request.headers))
        if request.url.path.endswith("/pairings"):
            return json_response(self.start_status, self.start_body)
        if not self.polls:
            raise RuntimeError("no more scripted polls")
        return self.polls.pop(0)()

    async def delay(self, wait: timedelta) -> None:
        self.waits.append(ms(wait))
        self.clock.tick(ms(wait))
        await asyncio.sleep(0)

    def pairing(self) -> AgentPairing:
        return AgentPairing(api_url=SERVER, store=self.store, transport=self.transport, now=self.clock.now, delay=self.delay)

    def poll(self, *answers: Poll) -> "Rig":
        self.polls.extend(answers)
        return self

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [b for p, b, _ in self.requests if p.endswith("/token")]

    @property
    def poll_count(self) -> int:
        return len(self.bodies)


def down() -> httpx2.Response:
    raise httpx2.ConnectError("connection refused to 10.0.0.1")


def approved() -> httpx2.Response:
    return json_response(201, tokens())


def waiting(state: str) -> Poll:
    return lambda: pending(state)


# -- start ---------------------------------------------------------------------------------------------


async def test_sends_the_agent_the_device_and_the_app_and_returns_what_to_show() -> None:
    rig = Rig()
    start = await rig.pairing().start(AGENT, "Browser on PC-7", APP)
    path, body, headers = rig.requests[0]
    assert len(rig.requests) == 1
    assert "authorization" not in headers
    assert body == {
        "agent": AGENT,
        "device_label": "Browser on PC-7",
        "client": {"name": "Browser assistant", "version": "1.2.3", "os": "Chrome 140"},
    }
    assert path.endswith("/api/agent-tokens/pairings")
    assert start.user_code == "BDWP-HTQX"
    assert str(start.verification_uri) == f"{SERVER}/pair"
    assert str(start.verification_uri_complete) == f"{SERVER}/pair#code=BDWP-HTQX"
    assert start.expires_at == rig.clock.now() + timedelta(milliseconds=600_000)
    assert ms(start.interval) == 5000


async def test_builds_the_link_itself_when_the_server_sends_only_the_page_with_the_code_in_the_fragment() -> None:
    rig = Rig()
    rig.start_body = {k: v for k, v in start_answer().items() if k != "verification_uri_complete"}
    start = await rig.pairing().start(AGENT, "PC", APP)
    assert str(start.verification_uri_complete) == f"{SERVER}/pair#code=BDWP-HTQX"


async def test_opens_only_the_servers_own_origin_a_page_elsewhere_with_a_sign_in_in_it_or_not_a_web_address_is_refused() -> None:
    pages = [
        "https://evil.example/pair",
        "https://faden.test:8443/pair",
        "http://faden.test/pair",
        "https://user:pw@faden.test/pair",
        "javascript:alert(1)",
    ]
    for page in pages:
        rig = Rig()
        rig.start_body = {**start_answer(), "verification_uri": page, "verification_uri_complete": f"{page}#code=BDWP-HTQX"}
        with pytest.raises(FadenstackError, match=r"another address than its own|not a web address"):
            await rig.pairing().start(AGENT, "PC", APP)
        if page != "javascript:alert(1)":
            with pytest.raises(FadenstackPairingPageElsewhereError):
                await rig.pairing().start(AGENT, "PC", APP)
    rig = Rig()
    # relative: the server's own
    rig.start_body = {**start_answer(), "verification_uri": "/pair", "verification_uri_complete": "/pair#code=BDWP-HTQX"}
    assert str((await rig.pairing().start(AGENT, "PC", APP)).verification_uri) == f"{SERVER}/pair"


async def test_keeps_the_pairing_code_out_of_the_start_object_its_text_and_json() -> None:
    rig = Rig().poll(approved)
    pairing = rig.pairing()
    start = await pairing.start(AGENT, "PC", APP)
    await pairing.wait(start)
    assert PAIRING not in str(start)
    assert PAIRING not in repr(start)
    assert PAIRING not in json.dumps(start.to_json())
    assert PAIRING not in "|".join(str(getattr(start, f.name)) for f in dataclasses.fields(start))
    assert "pairing" not in "|".join(f.name for f in dataclasses.fields(start))
    # what the poll sends is the code, in the body only
    assert rig.bodies == [{"pairing_code": PAIRING}]


async def test_reads_404_and_405_as_a_server_that_is_too_old() -> None:
    for status in (404, 405):
        rig = Rig()
        rig.start_status = status
        with pytest.raises(FadenstackPairingUnsupportedError):
            await rig.pairing().start(AGENT, "PC", APP)


async def test_types_the_other_failures_429_an_answer_nobody_can_read() -> None:
    limited = Rig()
    limited.start_status = 429
    limited.start_body = {"detail": {"code": "too_many_requests", "message": "Later."}}
    with pytest.raises(FadenstackRateLimitedError):
        await limited.pairing().start(AGENT, "PC", APP)
    odd = Rig()
    odd.start_body = {"pairing_code": "", "user_code": "X"}
    with pytest.raises(FadenstackError, match="not understood"):
        await odd.pairing().start(AGENT, "PC", APP)


def test_refuses_plain_http_to_another_machine() -> None:
    with pytest.raises(FadenstackHttpsRequiredError):
        AgentPairing(api_url="http://faden.example")
    AgentPairing(api_url="http://localhost:8000")
    AgentPairing(api_url="http://faden.example", allow_insecure_http=True)


# -- wait ----------------------------------------------------------------------------------------------


async def test_polls_until_approval_then_saves_the_tokens_and_who_signed_in_where_a_provider_finds_them() -> None:
    rig = Rig().poll(waiting("authorization_pending"), waiting("authorization_pending"), approved)
    pairing = rig.pairing()
    progress: list[PairingProgress] = []
    result = await pairing.wait(await pairing.start(AGENT, "PC", APP), on_progress=progress.append)
    user = SignedInUser(id="aaaaaaaa-1111", email="anna@example.com", display_name="Anna Weber")
    assert (result.agent_slug, result.device_id, result.signed_in_user) == (AGENT, "device-1", user)
    assert rig.waits == [5000, 5000, 5000]
    assert [p.state for p in progress] == [PairingState.WAITING] * 3
    assert ms(progress[0].time_left) == 600_000
    provider = AgentTokenProvider(api_url=SERVER, agent=AGENT, store=rig.store, now=rig.clock.now)
    assert provider.signed_in_user is None  # not loaded yet
    assert await provider.is_signed_in() is True
    assert await provider.get_access_token() == "access-SECRET-1"
    assert await provider.get_signed_in_user() == result.signed_in_user
    assert provider.signed_in_user is not None
    assert provider.signed_in_user.email == "anna@example.com"


async def test_the_server_may_leave_out_the_user() -> None:
    rig = Rig().poll(lambda: json_response(201, tokens(False)))
    pairing = rig.pairing()
    result = await pairing.wait(await pairing.start(AGENT, "PC", APP))
    assert result.signed_in_user is None


async def test_slow_down_adds_five_seconds_for_every_later_poll() -> None:
    rig = Rig().poll(
        waiting("authorization_pending"),
        waiting("slow_down"),
        waiting("authorization_pending"),
        waiting("slow_down"),
        approved,
    )
    progress: list[PairingProgress] = []
    pairing = rig.pairing()
    await pairing.wait(await pairing.start(AGENT, "PC", APP), on_progress=progress.append)
    assert rig.waits == [5000, 5000, 10_000, 10_000, 15_000]
    assert [p.state for p in progress] == ["waiting", "waiting", "slowed_down", "waiting", "slowed_down"]
    assert ms(progress[-1].interval) == 15_000


async def test_a_429_on_a_poll_is_slow_down_too_and_a_longer_retry_after_wins() -> None:
    rig = Rig().poll(lambda: json_response(429, {"detail": "slow"}, {"retry-after": "40"}), approved)
    pairing = rig.pairing()
    await pairing.wait(await pairing.start(AGENT, "PC", APP))
    assert rig.waits == [5000, 40_000]


async def test_backs_off_5_10_20_30_30_seconds_when_the_server_cannot_be_reached_and_recovers() -> None:
    rig = Rig().poll(down, down, down, down, down, approved)
    progress: list[PairingProgress] = []
    pairing = rig.pairing()
    result = await pairing.wait(await pairing.start(AGENT, "PC", APP), on_progress=progress.append)
    assert rig.waits == [5000, 5000, 10_000, 20_000, 30_000, 30_000]
    assert len([p for p in progress if p.state == "retrying"]) == 5
    assert result.agent_slug == AGENT


async def test_retries_a_server_error_like_a_network_error_and_the_backoff_starts_over_after_an_answer() -> None:
    rig = Rig().poll(
        lambda: json_response(503, "busy"),
        lambda: json_response(502, "bad"),
        waiting("authorization_pending"),
        lambda: json_response(500, "boom"),
        approved,
    )
    pairing = rig.pairing()
    await pairing.wait(await pairing.start(AGENT, "PC", APP))
    assert rig.waits == [5000, 5000, 10_000, 5000, 5000]


async def test_does_not_outlive_the_pairing_when_the_network_stays_down() -> None:
    rig = Rig()
    rig.polls.extend([down] * 100)
    pairing = rig.pairing()
    with pytest.raises(FadenstackPairingExpiredError):
        await pairing.wait(await pairing.start(AGENT, "PC", APP))
    assert rig.clock.now() >= Clock().now() + timedelta(milliseconds=600_000)


async def test_an_expired_code_one_the_server_no_longer_knows_and_a_clock_past_the_expiry_all_say_expired() -> None:
    for error in ("expired_token", "invalid_grant"):
        rig = Rig().poll(waiting(error))
        pairing = rig.pairing()
        with pytest.raises(FadenstackPairingExpiredError):
            await pairing.wait(await pairing.start(AGENT, "PC", APP))
    rig = Rig()
    pairing = rig.pairing()
    start = await pairing.start(AGENT, "PC", APP)
    rig.clock.tick(700_000)
    with pytest.raises(FadenstackPairingExpiredError):
        await pairing.wait(start)
    assert rig.poll_count == 0  # without asking


async def test_a_denial_throws_denied_and_saves_nothing() -> None:
    rig = Rig().poll(waiting("access_denied"))
    pairing = rig.pairing()
    with pytest.raises(FadenstackPairingDeniedError):
        await pairing.wait(await pairing.start(AGENT, "PC", APP))
    assert await rig.store.load(AgentTokenProvider.store_key(SERVER, AGENT)) is None


async def test_a_server_that_loses_the_routes_is_reported_as_unsupported() -> None:
    for status in (404, 405):
        rig = Rig().poll(lambda status=status: json_response(status, {"detail": "x"}))
        pairing = rig.pairing()
        with pytest.raises(FadenstackPairingUnsupportedError):
            await pairing.wait(await pairing.start(AGENT, "PC", APP))


async def test_cancelling_stops_the_wait_and_is_not_mistaken_for_a_network_error_mid_poll_too() -> None:
    rig = Rig()
    pairing = rig.pairing()
    start = await pairing.start(AGENT, "PC", APP)
    running: list[asyncio.Task[Any]] = []

    def cancel_mid_poll() -> httpx2.Response:
        running[0].cancel()
        return pending("authorization_pending")

    rig.polls.append(cancel_mid_poll)
    running.append(asyncio.create_task(pairing.wait(start)))
    with pytest.raises(asyncio.CancelledError):
        await running[0]
    assert rig.poll_count == 1

    async def silent(request: httpx2.Request) -> httpx2.Response:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    slow = AgentPairing(api_url=SERVER, transport=httpx2.MockTransport(silent), delay=no_delay)
    starter, _ = answering(lambda: json_response(201, start_answer()))
    fresh = await AgentPairing(api_url=SERVER, transport=starter).start(AGENT, "PC", APP)
    again = asyncio.create_task(slow.wait(fresh))
    for _ in range(5):
        await asyncio.sleep(0)
    again.cancel()
    with pytest.raises(asyncio.CancelledError):
        await again


async def test_keeps_the_code_the_tokens_and_the_person_out_of_what_it_logs_and_reports() -> None:
    events: list[LogEvent] = []

    class Logger:
        def log(self, event: LogEvent) -> None:
            events.append(event)

    rig = Rig().poll(down, waiting("slow_down"), waiting("authorization_pending"), approved)

    async def delay(wait: timedelta) -> None:
        rig.waits.append(ms(wait))
        rig.clock.tick(ms(wait))
        await asyncio.sleep(0)

    pairing = AgentPairing(
        api_url=SERVER, store=rig.store, transport=rig.transport, now=rig.clock.now, logger=Logger(), delay=delay
    )
    start = await pairing.start(AGENT, "PC", APP)
    seen: list[str] = []
    await pairing.wait(start, on_progress=lambda p: seen.append(repr(p)))
    assert SECRETS.search("|".join(seen)) is None
    assert [(e.event_id, e.message) for e in events] == [
        (1030, "Pairing for agent docs-assistant started; it is valid for 600 s"),
        (1032, "Pairing for agent docs-assistant: the server could not be reached (network); trying again in 5 s"),
        (1031, "Pairing for agent docs-assistant: the server asked to slow down (10 s)"),
        (1033, "Pairing for agent docs-assistant ended: signed in"),
    ]
    assert all(e.category == "Fadenstack.Client" for e in events)
    assert SECRETS.search(repr(events)) is None


# -- against the fake server -----------------------------------------------------------------------------


def options(**extra: Any) -> dict[str, Any]:
    return {"pairing": True, "principal": True, "agents": [FakeAgent(slug="docs")], **extra}


async def pair(gateway: FakeGateway) -> tuple[AgentPairing, MemoryTokenStore, PairingStart]:
    store = MemoryTokenStore()
    pairing = AgentPairing(api_url=gateway.server_url, store=store, transport=gateway.transport, delay=no_delay)
    return pairing, store, await pairing.start("docs", "Browser on PC", APP)


def hello(request: FakeModelRequest) -> FakeReply:
    return FakeReply(text="Hello.")


async def test_signs_a_person_in_approved_in_the_console_the_app_chats_with_the_tokens_it_got() -> None:
    gateway = FakeGateway(**options(model=hello))
    pairing, store, start = await pair(gateway)
    assert len(gateway.pairings) == 1
    first = gateway.pairings[0]
    assert (first.agent, first.device_label, first.client, first.state) == ("docs", "Browser on PC", APP, "pending")
    waiting_task = asyncio.create_task(pairing.wait(start))
    gateway.approve_pairing("user@example.com")
    result = await waiting_task
    assert result.signed_in_user is not None
    assert result.signed_in_user.email == "user@example.com"
    assert [(s.agent, s.label, s.user_id) for s in gateway.sign_ins] == [("docs", "Browser on PC", "user-1")]
    provider = AgentTokenProvider(api_url=gateway.server_url, agent="docs", store=store, transport=gateway.transport)
    client = FadenstackClient(server_url=gateway.server_url, agent="docs", credentials=provider, transport=gateway.transport)
    assert client.agent is not None
    assert (await client.agent.get_profile()).slug == "docs"
    # the pairing is consumed
    assert gateway.pairings[0].state == "consumed"


async def test_signs_a_person_in_approved_in_the_console_the_app_reads_its_profile_with_its_tokens_through_the_transport() -> (
    None
):
    gateway = FakeGateway(**options(model=hello))
    pairing, store, start = await pair(gateway)
    assert len(gateway.pairings) == 1
    first = gateway.pairings[0]
    assert (first.agent, first.device_label, first.client, first.state) == ("docs", "Browser on PC", APP, "pending")
    waiting_task = asyncio.create_task(pairing.wait(start))
    gateway.approve_pairing("user@example.com")
    result = await waiting_task
    assert result.signed_in_user is not None
    assert result.signed_in_user.email == "user@example.com"
    assert [(s.agent, s.label, s.user_id) for s in gateway.sign_ins] == [("docs", "Browser on PC", "user-1")]
    provider = AgentTokenProvider(api_url=gateway.server_url, agent="docs", store=store, transport=gateway.transport)
    transport = FadenstackTransport(server_url=gateway.server_url, credentials=provider, transport=gateway.transport)
    profile = await transport.get(transport.gateway("v1/agents/docs/profile"))
    assert isinstance(profile, dict)
    assert profile["slug"] == "docs"  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    # the pairing is consumed
    assert gateway.pairings[0].state == "consumed"


async def test_a_provider_that_already_said_not_signed_in_sees_the_pairings_sign_in_once_it_is_saved() -> None:
    gateway = FakeGateway(**options())
    pairing, store, start = await pair(gateway)
    provider = AgentTokenProvider(api_url=gateway.server_url, agent="docs", store=store, transport=gateway.transport)
    assert await provider.is_signed_in() is False
    waiting_task = asyncio.create_task(pairing.wait(start))
    gateway.approve_pairing("user@example.com")
    await waiting_task
    # The app keeps its one provider (the browser extension built a new agent to get around this before).
    assert await provider.is_signed_in() is True
    assert await provider.get_access_token()


async def test_a_denial_and_an_expiry_end_the_wait() -> None:
    gateway = FakeGateway(**options())
    a_pairing, _, a_start = await pair(gateway)
    denied = asyncio.create_task(a_pairing.wait(a_start))
    gateway.deny_pairing()
    with pytest.raises(FadenstackPairingDeniedError):
        await denied
    b_pairing, _, b_start = await pair(gateway)
    expired = asyncio.create_task(b_pairing.wait(b_start))
    gateway.expire_pairings()
    with pytest.raises(FadenstackPairingExpiredError):
        await expired


async def test_an_older_server_404_and_core_070s_405_is_too_old_the_default_fake_is_one() -> None:
    for pairing in (False, FakePairingOptions(unsupported=404), FakePairingOptions(unsupported=405)):
        gateway = FakeGateway(agents=[FakeAgent(slug="docs")], pairing=pairing)
        p = AgentPairing(api_url=gateway.server_url, transport=gateway.transport)
        with pytest.raises(FadenstackPairingUnsupportedError):
            await p.start("docs", "PC", APP)


async def test_refuses_a_server_whose_page_lies_on_another_origin_and_a_limit_is_a_rate_limit_error() -> None:
    hostile = FakeGateway(**options(pairing=FakePairingOptions(page_origin="https://evil.example")))
    with pytest.raises(FadenstackError, match="another address than its own"):
        await AgentPairing(api_url=hostile.server_url, transport=hostile.transport).start("docs", "PC", APP)
    limited = FakeGateway(**options(pairing=FakePairingOptions(start_limit=1)))
    p = AgentPairing(api_url=limited.server_url, transport=limited.transport)
    await p.start("docs", "PC", APP)
    with pytest.raises(FadenstackRateLimitedError):
        await p.start("docs", "PC", APP)


async def test_slow_down_from_the_fake_server_stretches_the_waits() -> None:
    gateway = FakeGateway(**options(pairing=FakePairingOptions(slow_down=(2,))))
    waits: list[int] = []

    async def delay(wait: timedelta) -> None:
        waits.append(ms(wait))
        if len(waits) == 3:
            gateway.approve_pairing()
        await asyncio.sleep(0)

    pairing = AgentPairing(api_url=gateway.server_url, store=MemoryTokenStore(), transport=gateway.transport, delay=delay)
    await pairing.wait(await pairing.start("docs", "PC", APP))
    assert waits == [5000, 5000, 10_000]


# -- several agents --------------------------------------------------------------------------------------


def slugs(n: int) -> list[str]:
    return [f"agent-{i + 1}" for i in range(n)]


def office(**extra: Any) -> dict[str, Any]:
    return {
        "pairing": True,
        "principal": True,
        "agents": [FakeAgent(slug="word"), FakeAgent(slug="excel"), FakeAgent(slug="outlook")],
        **extra,
    }


def make(gateway: FakeGateway) -> tuple[MemoryTokenStore, AgentPairing]:
    store = MemoryTokenStore()
    return store, AgentPairing(api_url=gateway.server_url, store=store, transport=gateway.transport, delay=no_delay)


def provider(gateway: FakeGateway, store: MemoryTokenStore, agent: str) -> AgentTokenProvider:
    return AgentTokenProvider(api_url=gateway.server_url, agent=agent, store=store, transport=gateway.transport)


async def test_refuses_more_than_8_agents_a_repeat_or_an_empty_name_before_any_request() -> None:
    rig = Rig()
    pairing = rig.pairing()
    with pytest.raises(ValueError, match="at most 8 agents"):  # TypeScript: a RangeError
        await pairing.start("agent-1", "PC", APP, agents=[*slugs(8)[1:], "agent-9"])
    for bad in (["b", "b"], ["agent-1"], [""]):
        with pytest.raises(ValueError, match=r"needs a name|named only once"):
            await pairing.start("agent-1", "PC", APP, agents=bad)
    assert len(rig.requests) == 0
    # exactly 8 in all is fine
    await pairing.start("agent-1", "PC", APP, agents=slugs(8)[1:])
    assert len(rig.requests) == 1
    assert rig.requests[0][1]["agents"] == slugs(8)


async def test_sends_agents_the_first_included_only_for_several_agents_and_none_for_one() -> None:
    rig = Rig()
    await rig.pairing().start(AGENT, "PC", APP)
    await rig.pairing().start(AGENT, "PC", APP, agents=[])
    for _, body, _ in rig.requests:
        assert list(body) == ["agent", "device_label", "client"]
    await rig.pairing().start(AGENT, "PC", APP, agents=["b", "c"])
    assert rig.requests[2][1]["agent"] == AGENT
    assert rig.requests[2][1]["agents"] == [AGENT, "b", "c"]


async def test_sends_the_agent_on_the_token_request_only_for_an_agent_other_than_the_first() -> None:
    rig = Rig()
    rig.start_body = {**start_answer(), "agents": [AGENT, "b"]}
    rig.poll(approved, lambda: json_response(201, {**tokens(), "agent": "b"}))
    pairing = rig.pairing()
    start = await pairing.start(AGENT, "PC", APP, agents=["b"])
    assert start.agents == (AGENT, "b")
    await pairing.wait(start)
    await pairing.redeem(start, "b")
    assert rig.bodies == [{"pairing_code": PAIRING}, {"pairing_code": PAIRING, "agent": "b"}]


async def test_wait_with_an_agent_waits_for_the_approval_and_returns_that_agents_tokens_saved_for_that_agent() -> None:
    gateway = FakeGateway(**office())
    store, pairing = make(gateway)
    start = await pairing.start("word", "Office on PC", APP, agents=["excel", "outlook"])
    assert start.agents == ("word", "excel", "outlook")
    assert start.ignored_agents == ()
    assert gateway.pairings[0].agents == ("word", "excel", "outlook")
    waiting_task = asyncio.create_task(pairing.wait(start, agent="excel"))
    gateway.approve_pairing("user@example.com")
    assert (await waiting_task).agent_slug == "excel"
    assert await provider(gateway, store, "excel").is_signed_in() is True
    assert await provider(gateway, store, "word").is_signed_in() is False
    assert [s.agent for s in gateway.sign_ins] == ["excel"]


async def test_redeem_collects_each_other_agent_once_after_one_approval_the_pairing_is_consumed_after_the_last() -> None:
    gateway = FakeGateway(**office())
    store, pairing = make(gateway)
    start = await pairing.start("word", "Office on PC", APP, agents=["excel", "outlook"])
    waiting_task = asyncio.create_task(pairing.wait(start))
    gateway.approve_pairing("user@example.com")
    assert (await waiting_task).agent_slug == "word"
    assert gateway.pairings[0].state == "approved"
    assert (await pairing.redeem(start, "excel")).agent_slug == "excel"
    assert gateway.pairings[0].state == "approved"
    assert (await pairing.redeem(start, "outlook")).agent_slug == "outlook"
    assert gateway.pairings[0].state == "consumed"
    for agent in ("word", "excel", "outlook"):
        assert await provider(gateway, store, agent).is_signed_in() is True
    assert [(s.agent, s.user_id, s.label) for s in gateway.sign_ins] == [
        (a, "user-1", "Office on PC") for a in ("word", "excel", "outlook")
    ]
    # each sign-in is its own device
    got = [await provider(gateway, store, a).get_access_token() for a in ("word", "excel", "outlook")]
    assert len(set(got)) == 3


async def test_redeeming_an_agent_twice_or_one_the_person_did_not_get_is_a_typed_error_not_approved_or_already_redeemed() -> None:
    gateway = FakeGateway(**office())
    _, pairing = make(gateway)
    start = await pairing.start("word", "PC", APP, agents=["excel", "outlook"])
    gateway.approve_pairing("user@example.com", None, ["outlook"])
    await pairing.redeem(start, "excel")
    with pytest.raises(FadenstackPairingAgentError, match="did not approve it, or it was collected already") as again:
        await pairing.redeem(start, "excel")
    assert (again.value.agent, again.value.reason) == ("excel", "not_approved_or_redeemed")
    with pytest.raises(FadenstackPairingAgentError) as refused:
        await pairing.redeem(start, "outlook")
    assert (refused.value.agent, refused.value.reason) == ("outlook", "not_approved_or_redeemed")
    assert [s.agent for s in gateway.sign_ins] == ["excel"]


async def test_an_agent_the_pairing_does_not_name_is_refused_by_the_server_as_invalid_grant_not_issued() -> None:
    gateway = FakeGateway(**office())
    _, pairing = make(gateway)
    start = await pairing.start("word", "PC", APP, agents=["excel"])
    gateway.approve_pairing()
    object.__setattr__(start, "agents", ("word", "excel", "outlook"))  # claims more than the server stored
    with pytest.raises(FadenstackPairingAgentError) as refused:
        await pairing.redeem(start, "outlook")
    assert refused.value.reason == "not_approved_or_redeemed"
    assert gateway.sign_ins == []


async def test_redeeming_before_the_approval_says_pending_a_denial_and_an_expiry_keep_their_errors() -> None:
    gateway = FakeGateway(**office())
    _, pairing = make(gateway)
    start = await pairing.start("word", "PC", APP, agents=["excel"])
    with pytest.raises(FadenstackPairingAgentError) as early:
        await pairing.redeem(start, "excel")
    assert early.value.reason == "pending"
    gateway.deny_pairing()
    with pytest.raises(FadenstackPairingDeniedError):
        await pairing.redeem(start, "excel")
    other = await pairing.start("word", "PC", APP, agents=["excel"])
    gateway.expire_pairings()
    with pytest.raises(FadenstackPairingExpiredError):
        await pairing.redeem(other, "excel")


async def test_a_server_that_ignores_agents_stores_only_the_first_the_others_are_named_as_left_and_refused_locally() -> None:
    gateway = FakeGateway(**office(pairing=FakePairingOptions(ignore_agents=True)))
    store, pairing = make(gateway)
    start = await pairing.start("word", "PC", APP, agents=["excel", "outlook"])
    assert start.agents == ()
    assert start.ignored_agents == ("excel", "outlook")
    assert gateway.pairings[0].agents == ("word",)
    waiting_task = asyncio.create_task(pairing.wait(start))
    gateway.approve_pairing()
    result = await waiting_task
    assert result.agent_slug == "word"
    assert result.ignored_agents == ("excel", "outlook")
    assert await provider(gateway, store, "word").is_signed_in() is True
    before = gateway.pairings[0].polls
    with pytest.raises(FadenstackPairingAgentError) as refused:
        await pairing.redeem(start, "excel")
    assert (refused.value.agent, refused.value.reason) == ("excel", "not_offered")
    with pytest.raises(FadenstackPairingAgentError) as other:
        await pairing.wait(start, agent="outlook")
    assert other.value.reason == "not_offered"
    assert gateway.pairings[0].polls == before  # nothing was sent


async def test_a_single_agent_against_the_fake_server_still_works_with_no_agents_on_the_wire() -> None:
    gateway = FakeGateway(**office())
    _, pairing = make(gateway)
    start = await pairing.start("word", "PC", APP)
    assert start.agents == ("word",)
    waiting_task = asyncio.create_task(pairing.wait(start))
    gateway.approve_pairing()
    assert (await waiting_task).agent_slug == "word"
    final = gateway.pairings[0]
    assert (final.agents, final.redeemed, final.state) == (("word",), ("word",), "consumed")


# -- signing out -----------------------------------------------------------------------------------------


async def signed_in(
    revoke: Callable[[httpx2.Request], httpx2.Response],
) -> tuple[AgentTokenProvider, MemoryTokenStore, list[httpx2.Request]]:
    calls: list[httpx2.Request] = []
    store = MemoryTokenStore()
    now = datetime.now(UTC)
    token_set = TokenSet(
        access_token="access-SECRET-1",
        access_expires_at=now + timedelta(seconds=600),
        refresh_token="refresh-SECRET-1",
        refresh_expires_at=now + timedelta(seconds=86_400),
        device_id="d",
        agent_id="a",
        agent=AGENT,
        user=SignedInUser(id="u", email="anna@example.com"),
    )
    await store.save(AgentTokenProvider.store_key(SERVER, AGENT), token_set)

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return revoke(request)

    provider_ = AgentTokenProvider(api_url=SERVER, agent=AGENT, store=store, transport=httpx2.MockTransport(handler))
    assert await provider_.is_signed_in() is True
    return provider_, store, calls


async def test_revokes_the_refresh_token_on_the_server_and_deletes_the_tokens() -> None:
    provider_, store, calls = await signed_in(lambda _r: httpx2.Response(204))
    user = await provider_.get_signed_in_user()
    assert user is not None
    assert user.email == "anna@example.com"
    await provider_.sign_out()
    assert len(calls) == 1
    assert str(calls[0].url) == f"{SERVER}/api/agent-tokens/revoke"
    assert body_of(calls[0]) == {"refresh_token": "refresh-SECRET-1"}
    assert "authorization" not in calls[0].headers
    assert await store.load(AgentTokenProvider.store_key(SERVER, AGENT)) is None
    assert provider_.signed_in_user is None
    assert await provider_.is_signed_in() is False
    with pytest.raises(FadenstackSignInRequiredError):
        await provider_.get_access_token()


@pytest.mark.parametrize("how", ["network", "refused"])
async def test_deletes_the_tokens_even_when_the_revoke_fails(how: str) -> None:
    def fail(_request: httpx2.Request) -> httpx2.Response:
        if how == "network":
            raise httpx2.ConnectError("unreachable")
        return httpx2.Response(500, content=b"boom")

    provider_, store, calls = await signed_in(fail)
    await provider_.sign_out()
    assert len(calls) == 1
    assert await store.load(AgentTokenProvider.store_key(SERVER, AGENT)) is None
    assert await provider_.is_signed_in() is False


async def test_without_a_sign_in_does_nothing_and_asks_nobody() -> None:
    calls: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(204)

    provider_ = AgentTokenProvider(api_url=SERVER, agent=AGENT, transport=httpx2.MockTransport(handler))
    await provider_.sign_out()
    assert calls == []


async def test_ends_the_sign_in_at_the_fake_server() -> None:
    gateway = FakeGateway(agents=[FakeAgent(slug="docs")], pairing=True)
    store = MemoryTokenStore()
    pairing = AgentPairing(api_url=gateway.server_url, store=store, transport=gateway.transport, delay=no_delay)
    waiting_task = asyncio.create_task(pairing.wait(await pairing.start("docs", "PC", APP)))
    gateway.approve_pairing()
    await waiting_task
    provider_ = AgentTokenProvider(api_url=gateway.server_url, agent="docs", store=store, transport=gateway.transport)
    assert gateway.sign_ins[0].revoked is False
    await provider_.sign_out()
    assert gateway.sign_ins[0].revoked is True


async def test_a_renewal_keeps_who_signed_in() -> None:
    clock = Clock()
    gateway = FakeGateway(agents=[FakeAgent(slug="docs")], pairing=True, now=clock.now)
    store = MemoryTokenStore()
    pairing = AgentPairing(api_url=gateway.server_url, store=store, transport=gateway.transport, now=clock.now, delay=no_delay)
    waiting_task = asyncio.create_task(pairing.wait(await pairing.start("docs", "PC", APP)))
    gateway.approve_pairing()
    await waiting_task

    async def nobody(request: httpx2.Request) -> httpx2.Response:
        """A server answer for the renewal that names nobody."""
        response = await gateway.handle(request)
        if not str(request.url).endswith("/refresh"):
            return response
        body = json.loads(response.content)
        del body["user"]
        return json_response(200, body)

    provider_ = AgentTokenProvider(
        api_url=gateway.server_url, agent="docs", store=store, now=clock.now, transport=httpx2.MockTransport(nobody)
    )
    clock.tick(700_000)  # the access token ran out
    await provider_.get_access_token()
    loaded = await store.load(AgentTokenProvider.store_key(gateway.server_url, "docs"))
    assert loaded is not None
    assert loaded.user is not None
    assert loaded.user.email == "user@example.com"


async def test_a_token_answers_user_without_an_e_mail_is_none_and_a_stored_set_without_a_user_still_loads() -> None:
    rig = Rig().poll(lambda: json_response(201, {**tokens(), "user": {"id": "x"}}))
    pairing = rig.pairing()
    result = await pairing.wait(await pairing.start(AGENT, "PC", APP))
    assert result.signed_in_user is None
    loaded = await rig.store.load(AgentTokenProvider.store_key(SERVER, AGENT))
    assert loaded is not None
    assert loaded.user is None


# -- the first agent refused ------------------------------------------------------------------------------

AGENTS = ["word-assistant", "excel-assistant", "outlook-assistant"]


def several() -> Rig:
    rig = Rig()
    rig.start_body = {**start_answer(), "agents": AGENTS}
    return rig


def key(agent: str) -> str:
    return AgentTokenProvider.store_key(SERVER, agent)


async def test_a_first_agent_refused_while_another_was_approved_is_reported_refused_not_expired() -> None:
    # The person approved only the second and third agents. The server answers invalid_grant for the first, as it would for a
    # code it does not know; another agent of the pairing tells the two apart.
    rig = several().poll(waiting("invalid_grant"), approved)
    pairing = rig.pairing()
    start = await pairing.start(AGENTS[0], "PC", APP, agents=AGENTS[1:])

    with pytest.raises(FadenstackPairingAgentError) as raised:
        await pairing.wait(start)

    assert raised.value.agent == AGENTS[0]
    assert raised.value.reason == "not_approved_or_redeemed"
    assert await rig.store.load(key(AGENTS[0])) is None
    assert await rig.store.load(key(AGENTS[1])) is not None  # the approved agent that told them apart is signed in
    assert rig.requests[-1][1]["agent"] == AGENTS[1]
    assert start.agents_left == (AGENTS[0], AGENTS[2])


async def test_the_first_agent_and_every_other_answering_invalid_grant_is_a_code_the_server_does_not_know() -> None:
    rig = several().poll(waiting("invalid_grant"), waiting("invalid_grant"), waiting("invalid_grant"))
    pairing = rig.pairing()
    start = await pairing.start(AGENTS[0], "PC", APP, agents=AGENTS[1:])

    with pytest.raises(FadenstackPairingExpiredError):
        await pairing.wait(start)

    assert start.agents_left == tuple(AGENTS)
    for agent in AGENTS:
        assert await rig.store.load(key(agent)) is None


async def test_another_agent_waited_for_and_not_approved_is_reported_for_that_agent_not_as_expired() -> None:
    rig = several().poll(waiting("invalid_grant"))
    pairing = rig.pairing()
    start = await pairing.start(AGENTS[0], "PC", APP, agents=AGENTS[1:])

    with pytest.raises(FadenstackPairingAgentError) as raised:
        await pairing.wait(start, agent=AGENTS[2])

    assert raised.value.agent == AGENTS[2]


async def test_an_older_server_that_stored_one_agent_reads_invalid_grant_as_before_and_asks_no_other_agent() -> None:
    rig = Rig().poll(waiting("invalid_grant"))
    pairing = rig.pairing()
    start = await pairing.start(AGENTS[0], "PC", APP, agents=AGENTS[1:])

    with pytest.raises(FadenstackPairingExpiredError):
        await pairing.wait(start)
    assert rig.poll_count == 1
    assert start.agents_left == tuple(AGENTS)  # the ones the server ignored are still to be signed in


# -- export and resume (a panel that was closed) ------------------------------------------------------------------


async def test_writes_the_pairing_out_with_its_code_and_makes_it_again_and_a_resumed_wait_signs_in() -> None:
    rig = Rig().poll(approved)
    first = rig.pairing()
    start = await first.start(AGENT, "PC", APP)
    saved = first.export(start)
    assert saved.pairing_code == PAIRING
    assert saved.user_code == "BDWP-HTQX"
    assert saved.expires_at == start.expires_at
    plain = json.loads(json.dumps(saved.to_json()))  # plain data, fit for session storage
    assert PairingExport.from_json(plain) == saved
    # another AgentPairing (a new panel, a new process) makes the same pairing and waits on it
    second = rig.pairing()
    again = second.resume(PairingExport.from_json(plain))
    assert again.user_code == start.user_code
    assert str(again.verification_uri_complete) == str(start.verification_uri_complete)
    assert again.agents == start.agents
    assert again.expires_at == start.expires_at
    assert again.interval == start.interval
    result = await second.wait(again)
    assert result.agent_slug == AGENT
    assert rig.bodies == [{"pairing_code": PAIRING}]


async def test_keeps_the_code_out_of_the_resumed_objects_text_and_json_like_start() -> None:
    rig = Rig()
    pairing = rig.pairing()
    again = pairing.resume(pairing.export(await pairing.start(AGENT, "PC", APP)))
    assert PAIRING not in str(again)
    assert PAIRING not in json.dumps(again.to_json())
    assert PAIRING not in "|".join(str(getattr(again, f.name)) for f in dataclasses.fields(again))
    assert PAIRING not in repr(pairing.export(again))  # an export's own text keeps the secret out, too


async def test_round_trips_several_agents_and_the_ones_an_older_server_ignored() -> None:
    rig = Rig()
    rig.start_body = {**start_answer(), "agents": [AGENT, "b"]}
    pairing = rig.pairing()
    start = await pairing.start(AGENT, "PC", APP, agents=["b", "c"])
    again = pairing.resume(pairing.export(start))
    assert again.agents == (AGENT, "b")
    assert again.ignored_agents == ("c",)
    assert again.agents_left == start.agents_left


async def test_refuses_to_export_what_start_did_not_return_and_to_resume_what_is_not_an_export() -> None:
    rig = Rig()
    pairing = rig.pairing()
    made = PairingStart(
        agent="a",
        agents=(),
        ignored_agents=(),
        user_code="X",
        verification_uri=httpx2.URL(f"{SERVER}/pair"),
        verification_uri_complete=httpx2.URL(f"{SERVER}/pair#code=X"),
        expires_at=rig.clock.now(),
        interval=timedelta(seconds=5),
    )
    with pytest.raises(TypeError):
        pairing.export(made)
    saved = pairing.export(await pairing.start(AGENT, "PC", APP)).to_json()
    for broken in (
        None,
        "x",
        {**saved, "pairing_code": ""},
        {**saved, "user_code": 3},
        {**saved, "expires_at": "soon"},
        {**saved, "interval_s": 0},
        {**saved, "agents": [1]},
        {**saved, "ignored_agents": "b"},
    ):
        with pytest.raises(ValueError, match="The saved pairing is not readable"):
            pairing.resume(PairingExport.from_json(broken))


async def test_reads_the_saved_pages_as_untrusted_a_page_on_another_origin_is_refused() -> None:
    rig = Rig()
    pairing = rig.pairing()
    saved = pairing.export(await pairing.start(AGENT, "PC", APP))
    with pytest.raises(FadenstackPairingPageElsewhereError):
        pairing.resume(dataclasses.replace(saved, verification_uri="https://evil.example/pair"))
    with pytest.raises(FadenstackPairingPageElsewhereError):
        pairing.resume(dataclasses.replace(saved, verification_uri_complete="https://evil.example/pair#code=X"))


async def test_resumes_a_pairing_that_has_expired_and_its_wait_ends_as_expired() -> None:
    rig = Rig()
    pairing = rig.pairing()
    saved = pairing.export(await pairing.start(AGENT, "PC", APP))
    rig.clock.at = saved.expires_at + timedelta(milliseconds=1)
    with pytest.raises(FadenstackPairingExpiredError):
        await pairing.wait(pairing.resume(saved))
    assert rig.poll_count == 0
