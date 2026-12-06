"""The transport's own rules. TypeScript has no test file of its own for `http/transport.ts` (the client tests reach it through
`FadenstackClient`); these cases are written for the port: the bearer token and its one retry, the refusals of a redirect and of
plain http, the typed errors of a failed request, the limit, the stream, and the helpers."""

import asyncio
from collections.abc import AsyncGenerator
from datetime import timedelta

import httpx2
import pytest

from fadenstack.client.auth.tokens import StaticTokenProvider
from fadenstack.client.errors import (
    FadenstackApiError,
    FadenstackAuthenticationError,
    FadenstackError,
    FadenstackHttpsRequiredError,
    FadenstackPermissionError,
    FadenstackUnreachableError,
)
from fadenstack.client.http.transport import (
    CLIENT_SUPPORTS_HEADER,
    FadenstackTransport,
    RequestSpec,
    form_body,
    is_loopback,
    is_step_up_challenge,
    json_request,
    redirect_error,
    require_secure_url,
)
from fadenstack.client.logging import LogEvent

from .clock import answering, failing, json_response


class Rotating:
    """A provider whose token changes when it is told the last one was refused."""

    def __init__(self) -> None:
        self.n = 0
        self.rejected: list[str] = []

    async def get_access_token(self) -> str:
        return f"token-{self.n}"

    async def invalidate(self, rejected_token: str) -> None:
        self.rejected.append(rejected_token)
        self.n += 1


async def test_sends_the_bearer_token_and_the_json_headers() -> None:
    transport_, sent = answering(lambda: json_response(200, {"ok": True}))
    transport = FadenstackTransport(server_url="https://faden.test", credentials=StaticTokenProvider("T"), transport=transport_)

    assert await transport.post(transport.gateway("/v1/x"), {"a": 1}) == {"ok": True}

    assert str(sent[0].url) == "https://faden.test/v1/x"
    assert sent[0].headers["authorization"] == "Bearer T"
    assert sent[0].headers["accept"] == "application/json"
    assert sent[0].headers["content-type"] == "application/json"
    assert sent[0].content == b'{"a":1}'


async def test_a_request_that_brings_its_own_authorization_keeps_it() -> None:
    transport_, sent = answering(lambda: json_response(200, {}))
    transport = FadenstackTransport(server_url="https://faden.test", credentials=StaticTokenProvider("T"), transport=transport_)

    await transport.request(lambda: RequestSpec("GET", transport.api("api/x"), {"Authorization": "Bearer mine"}))

    assert sent[0].headers["authorization"] == "Bearer mine"


async def test_retries_once_with_a_fresh_token_after_a_401_and_not_again() -> None:
    seen: list[str] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.headers["authorization"])
        return httpx2.Response(401)

    provider = Rotating()
    transport = FadenstackTransport(server_url="https://faden.test", credentials=provider, transport=httpx2.MockTransport(answer))

    response, _ = await transport.request(lambda: json_request("GET", transport.gateway("v1/x")))

    assert response.status_code == 401
    assert seen == ["Bearer token-0", "Bearer token-1"]
    assert provider.rejected == ["token-0"]


async def test_a_step_up_challenge_is_not_a_bad_token_no_refresh_and_no_second_request() -> None:
    seen: list[int] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(1)
        return httpx2.Response(
            401, headers={"www-authenticate": 'Bearer error="insufficient_user_authentication", max_age="300"'}
        )

    provider = Rotating()
    transport = FadenstackTransport(server_url="https://faden.test", credentials=provider, transport=httpx2.MockTransport(answer))

    response, _ = await transport.request(lambda: json_request("POST", transport.gateway("v1/x"), {}))

    assert response.status_code == 401
    assert (len(seen), provider.rejected) == (1, [])


async def test_json_types_the_errors_and_reads_an_empty_answer_as_none() -> None:
    answers = iter(
        [
            httpx2.Response(200),
            httpx2.Response(403, json={"error": {"message": "No."}}),
            httpx2.Response(401, json={"detail": "Nope"}),
        ]
    )
    transport_, _ = answering(lambda: next(answers))
    transport = FadenstackTransport(server_url="https://faden.test", transport=transport_)

    assert await transport.get(transport.gateway("v1/x")) is None
    with pytest.raises(FadenstackPermissionError, match=r"No\."):
        await transport.get(transport.gateway("v1/x"))
    with pytest.raises(FadenstackAuthenticationError):
        await transport.delete(transport.gateway("v1/x"))


async def test_refuses_a_redirect_in_a_request_and_in_a_stream() -> None:
    transport_, sent = answering(
        lambda: httpx2.Response(308, headers={"location": "https://user:pw@other.test:8443/p/q?token=SECRET#f"})
    )
    transport = FadenstackTransport(server_url="https://faden.test", transport=transport_)

    for call in (
        transport.get(transport.gateway("v1/x")),
        transport.open(lambda: json_request("POST", transport.gateway("v1/x"), {"a": 1})),
    ):
        with pytest.raises(FadenstackApiError) as raised:
            await call
        assert (raised.value.status, raised.value.code) == (308, "redirect")
        assert "to https://other.test:8443/p/q." in str(raised.value)
        assert "SECRET" not in str(raised.value)
        assert "pw" not in str(raised.value)
    assert len(sent) == 2


def test_names_no_address_when_the_redirect_gives_none_or_a_bad_one() -> None:
    url = httpx2.URL("https://faden.test/x")
    assert "another address" in str(redirect_error(httpx2.Response(302), url))
    assert "another address" in str(redirect_error(httpx2.Response(302, headers={"location": "::::"}), url))
    assert redirect_error(httpx2.Response(200), url) is None
    assert redirect_error(httpx2.Response(299), url) is None
    assert redirect_error(httpx2.Response(400), url) is None
    relative = redirect_error(httpx2.Response(301, headers={"location": "/elsewhere?x=1"}), url)
    assert relative is not None
    assert "to https://faden.test/elsewhere." in str(relative)


async def test_an_unreachable_server_and_an_error_of_the_apps_own_transport_are_told_apart_and_logged_without_the_route_id() -> (
    None
):
    events: list[LogEvent] = []

    class Logger:
        def log(self, event: LogEvent) -> None:
            events.append(event)

    down = ConnectionError("not an httpx2 error")
    for transport_, unreachable in ((failing(httpx2.ConnectTimeout("slow")), True), (failing(down), False)):
        transport = FadenstackTransport(server_url="https://faden.test", transport=transport_, logger=Logger())
        with pytest.raises(FadenstackError) as raised:
            await transport.get(transport.gateway("v1/sessions/1234-secret/messages"))
        assert isinstance(raised.value, FadenstackUnreachableError) is unreachable
        assert raised.value.__cause__ is not None
    assert [(e.event_name, e.fields["Route"], e.fields["Attempt"]) for e in events] == [
        ("RequestFailed", "/v1/sessions/{id}/messages", 1)
    ] * 2
    assert [e.fields["ErrorType"] for e in events] == ["ConnectTimeout", "ConnectionError"]


async def test_logs_every_request_with_its_status_and_never_a_token() -> None:
    events: list[LogEvent] = []

    class Logger:
        def log(self, event: LogEvent) -> None:
            events.append(event)

    transport_, _ = answering(lambda: json_response(200, {}))
    transport = FadenstackTransport(
        server_url="https://faden.test", credentials=StaticTokenProvider("TOKEN-1"), transport=transport_
    )
    transport.use_logger(Logger())
    transport.use_logger(Logger())  # the first logger stays
    await transport.get(transport.gateway("v1/x"))

    assert [e.event_id for e in events] == [1000]
    assert events[0].fields["Status"] == 200
    assert "TOKEN-1" not in repr(events)
    assert transport.logger is not None


async def test_gives_up_after_the_limit_and_says_so() -> None:
    async def silent(request: httpx2.Request) -> httpx2.Response:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    transport = FadenstackTransport(
        server_url="https://faden.test", transport=httpx2.MockTransport(silent), timeout=timedelta(milliseconds=50)
    )

    with pytest.raises(FadenstackError, match="did not answer within") as raised:
        await transport.get(transport.gateway("v1/x"))
    assert not isinstance(raised.value, FadenstackUnreachableError)
    with pytest.raises(FadenstackError, match="did not answer within"):
        await transport.open(lambda: json_request("GET", transport.gateway("v1/x")))


async def test_open_returns_at_the_headers_and_the_caller_reads_the_stream() -> None:
    gate = asyncio.Event()

    async def body() -> AsyncGenerator[bytes]:
        yield b"data: one\n\n"
        await gate.wait()
        yield b"data: two\n\n"

    transport = FadenstackTransport(
        server_url="https://faden.test",
        transport=httpx2.MockTransport(
            lambda _r: httpx2.Response(200, content=body(), headers={"content-type": "text/event-stream"})  # pyright: ignore[reportArgumentType]
        ),
    )

    response = await transport.open(lambda: json_request("GET", transport.gateway("v1/x")))
    reader = response.aiter_text()
    assert await anext(reader) == "data: one\n\n"
    gate.set()
    assert await anext(reader) == "data: two\n\n"
    await response.aclose()
    await transport.aclose()


async def test_announces_nothing_until_told_to_and_then_on_every_request() -> None:
    transport_, sent = answering(lambda: json_response(200, {}))
    transport = FadenstackTransport(server_url="https://faden.test", transport=transport_)
    await transport.get(transport.gateway("v1/features"))
    transport.announce("a.b", "c_d")
    transport.announce("a.b")
    await transport.get(transport.gateway("v1/features"))
    await transport.request(lambda: RequestSpec("GET", transport.api("api/x"), {CLIENT_SUPPORTS_HEADER: "mine"}))

    assert [r.headers.get(CLIENT_SUPPORTS_HEADER) for r in sent] == [None, "a.b, c_d", "mine"]
    assert transport.announced == ("a.b", "c_d")


def test_builds_its_urls_under_the_server_and_the_api() -> None:
    transport = FadenstackTransport(server_url="https://x.test/faden", api_url="https://api.test/base/")
    assert str(transport.server_url) == "https://x.test/faden/"
    assert str(transport.gateway("///v1/models")) == "https://x.test/faden/v1/models"
    assert str(transport.api("api/agent-tokens")) == "https://api.test/base/api/agent-tokens"
    assert transport.timeout == timedelta(minutes=5)
    assert transport.stream_idle_timeout == timedelta(minutes=5)


@pytest.mark.parametrize("idle", [timedelta(0), timedelta(seconds=-1)])
def test_a_stream_idle_timeout_must_be_positive_or_none(idle: timedelta) -> None:
    with pytest.raises(ValueError, match="positive"):
        FadenstackTransport(server_url="https://faden.test", stream_idle_timeout=idle)
    assert FadenstackTransport(server_url="https://faden.test", stream_idle_timeout=None).stream_idle_timeout is None


def test_the_feature_names_are_lower_case_words() -> None:
    transport = FadenstackTransport(server_url="https://faden.test")
    for bad in ("Not a name, really", "a\r\nX-Injected: 1", "", "1a", "A"):
        with pytest.raises(ValueError, match="is not a feature name"):
            transport.announce(bad)


@pytest.mark.parametrize(
    ("url", "loopback"),
    [
        ("http://localhost:8000", True),
        ("http://LOCALHOST", True),
        ("http://127.0.0.1", True),
        ("http://127.1.2.3:80", True),
        ("http://[::1]:8000", True),
        ("http://127.0.0.1.example.com", False),
        ("http://128.0.0.1", False),
        ("http://faden.lan", False),
        ("https://faden.test", False),
    ],
)
def test_knows_this_machine(url: str, loopback: bool) -> None:
    assert is_loopback(httpx2.URL(url)) is loopback


def test_requires_a_secure_address_for_credentials() -> None:
    assert str(require_secure_url("https://faden.test", "server")) == "https://faden.test"
    assert str(require_secure_url("http://localhost:8000", "server")) == "http://localhost:8000"
    assert str(require_secure_url("http://faden.lan", "server", True)) == "http://faden.lan"
    with pytest.raises(FadenstackHttpsRequiredError, match=r"\(server\)"):
        require_secure_url("http://faden.lan", "server")
    for bad in ("/relative", "faden.test", "https://", "ftp://faden.test"):
        with pytest.raises(ValueError, match=r"is not a URL|must be an http\(s\) URL"):
            require_secure_url(bad, "server", True)


def test_reads_a_step_up_challenge_only_in_www_authenticate() -> None:
    def challenge(value: str | None) -> bool:
        return is_step_up_challenge(httpx2.Response(401, headers={"www-authenticate": value} if value else {}))

    assert challenge('Bearer error="insufficient_user_authentication", max_age="300"')
    assert challenge("Bearer error=insufficient_user_authentication")
    assert not challenge('Bearer error="invalid_token"')
    assert not challenge(None)


def test_writes_form_fields_as_a_browser_does() -> None:
    assert form_body({"username": "a b@c.d", "password": "x*y~z&=%"}) == "username=a+b%40c.d&password=x*y%7Ez%26%3D%25"


def test_a_json_request_has_a_body_only_when_it_is_given_one() -> None:
    url = httpx2.URL("https://faden.test/x")
    assert json_request("GET", url) == RequestSpec("GET", url, {"accept": "application/json"})
    assert json_request("POST", url, None).body == "null"
    assert json_request("POST", url, {"é": [1, "ü"]}).body == '{"é":[1,"ü"]}'
