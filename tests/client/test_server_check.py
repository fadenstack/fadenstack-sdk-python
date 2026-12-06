"""Does an address answer like a Fadenstack server (the wizard's Checking). As .NET's ServerCheckTests. TypeScript:
`test/serverCheck.test.ts`.

Adaptations: the first case asserts the request's method, address and `accept` header; TypeScript's `credentials: omit` and
`redirect: manual` are options of one `fetch` call and have no counterpart (the SDK's client keeps no cookies and follows no
redirect, which the redirect case below shows). The time limit is played by replacing the module's `timeout` with a short one
(TypeScript: fake timers), and the caller's own abort is a cancelled task.
"""

import asyncio
from collections.abc import Callable
from datetime import timedelta

import httpx2
import pytest

from fadenstack.client.auth import server_check
from fadenstack.client.auth.server_check import SERVER_CHECK_TIMEOUT, check_server
from fadenstack.client.errors import FadenstackApiError, FadenstackHttpsRequiredError, FadenstackUnreachableError

from .clock import answering, failing, json_response, text_response


def ok() -> httpx2.Response:
    return json_response(200, {"status": "ok"})


async def test_passes_on_a_200_with_a_json_object_asking_api_health() -> None:
    transport, sent = answering(ok)

    await check_server(server="https://faden.test", transport=transport)

    assert len(sent) == 1
    assert str(sent[0].url) == "https://faden.test/api/health"
    assert sent[0].method == "GET"
    assert sent[0].headers["accept"] == "application/json"
    assert "cookie" not in sent[0].headers
    assert "authorization" not in sent[0].headers


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(lambda: text_response(200, "<html>Welcome</html>"), id="a web page"),
        pytest.param(lambda: httpx2.Response(200, content=b"[1,2]"), id="a JSON array"),
        pytest.param(lambda: httpx2.Response(404, content=b"{}"), id="a 404"),
        pytest.param(lambda: httpx2.Response(500, content=b"{}"), id="a 500"),
    ],
)
async def test_is_not_fadenstack_for(answer: Callable[[], httpx2.Response]) -> None:
    transport, _ = answering(answer)

    with pytest.raises(FadenstackApiError) as raised:
        await check_server(server="https://faden.test", transport=transport)

    assert raised.value.code == "not_fadenstack"
    assert str(raised.value) == "This address does not answer like a Fadenstack server."


async def test_reports_a_redirect_as_redirect_and_does_not_follow_it() -> None:
    transport, sent = answering(lambda: httpx2.Response(302, headers={"location": "https://other.test/api/health"}))

    with pytest.raises(FadenstackApiError) as raised:
        await check_server(server="https://faden.test", transport=transport)

    assert raised.value.code == "redirect"
    assert len(sent) == 1


@pytest.mark.parametrize(
    ("server", "allow_insecure_http", "refused"),
    [
        ("http://ai.example.test", False, True),
        ("http://localhost:8000", False, False),
        ("http://ai.example.test", True, False),
    ],
)
async def test_lets_http_go_only_to_this_machine_or_with_allow_insecure_http(
    server: str, allow_insecure_http: bool, refused: bool
) -> None:
    transport, sent = answering(ok)

    run = check_server(server=server, transport=transport, allow_insecure_http=allow_insecure_http)

    if refused:
        with pytest.raises(FadenstackHttpsRequiredError):
            await run
        assert len(sent) == 0
    else:
        await run
        assert len(sent) == 1


async def test_calls_a_failing_transport_unreachable() -> None:
    with pytest.raises(FadenstackUnreachableError):
        await check_server(server="https://faden.test", transport=failing(httpx2.ConnectError("Failed to fetch")))


async def test_keeps_the_path_the_server_sits_under() -> None:
    transport, sent = answering(ok)

    await check_server(server="https://x.test/faden/", transport=transport)
    await check_server(server="https://x.test/faden", transport=transport)

    assert [str(s.url) for s in sent] == ["https://x.test/faden/api/health", "https://x.test/faden/api/health"]


def silent() -> httpx2.MockTransport:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    return httpx2.MockTransport(handler)


async def test_is_unreachable_when_nothing_answers_within_the_time(monkeypatch: pytest.MonkeyPatch) -> None:

    def short(seconds: float) -> asyncio.Timeout:
        return asyncio.timeout(0.05)

    monkeypatch.setattr(server_check, "timeout", short)

    with pytest.raises(FadenstackUnreachableError) as raised:
        await check_server(server="https://faden.test", transport=silent())

    assert timedelta(seconds=15) == SERVER_CHECK_TIMEOUT
    assert "15 s" in str(raised.value)


async def test_rethrows_the_callers_own_abort_as_it_is() -> None:
    task = asyncio.create_task(check_server(server="https://faden.test", transport=silent()))
    for _ in range(5):
        await asyncio.sleep(0)

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
