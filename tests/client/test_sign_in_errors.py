"""The password sign-in's typed errors, as .NET's SignInErrorTests. TypeScript:
`test/signInErrors.test.ts`. A certificate error is .NET only: a browser does not say.

Adaptations: a network failure is an `httpx2.TransportError` (TypeScript: a `TypeError` of `fetch`, "from another realm" or a
`DOMException` timeout or abort), so the last case of the group plays three kinds of it; `FadenstackHttpsRequiredError` is a
`ValueError` (TypeScript: a `TypeError`), as `errors.py` says.

Added for the port, on `FadenstackTransport` beside the client: the two cases of the transport's refusals.
"""

import httpx2
import pytest

from fadenstack.client.auth.tokens import login_with_password
from fadenstack.client.client import FadenstackClient
from fadenstack.client.endpoints.endpoint_errors import EndpointUnreachableError
from fadenstack.client.errors import (
    FadenstackApiError,
    FadenstackBadCredentialsError,
    FadenstackError,
    FadenstackHttpsRequiredError,
    FadenstackUnreachableError,
)
from fadenstack.client.http.transport import FadenstackTransport

from .clock import answering, failing, json_response, text_response

API = "https://faden.test"


async def test_gives_the_login_token_and_sends_the_form_once() -> None:
    transport, sent = answering(lambda: json_response(200, {"access_token": "login-jwt", "token_type": "bearer"}))

    token = await login_with_password(api_url=API, email="ana@example.test", password="s3cret", transport=transport)

    assert token == "login-jwt"
    assert len(sent) == 1
    assert str(sent[0].url) == "https://faden.test/api/auth/jwt/login"
    assert sent[0].content == b"username=ana%40example.test&password=s3cret"


async def test_makes_a_wrong_password_its_own_error_and_never_says_the_password() -> None:
    transport, _ = answering(lambda: json_response(400, {"detail": "LOGIN_BAD_CREDENTIALS"}))

    with pytest.raises(FadenstackBadCredentialsError) as raised:
        await login_with_password(api_url=API, email="ana@example.test", password="wrong-pw", transport=transport)

    error = raised.value
    assert isinstance(error, FadenstackApiError)  # what was thrown before, so existing catches keep working
    assert error.code == "LOGIN_BAD_CREDENTIALS"
    assert error.status == 400
    assert str(error) == "The e-mail or password is not right."
    assert "wrong-pw" not in str(error)
    assert type(error).__name__ == "FadenstackBadCredentialsError"


async def test_calls_a_web_page_where_the_api_should_be_not_fadenstack() -> None:
    transport, _ = answering(lambda: text_response(200, "<html>Welcome</html>"))

    with pytest.raises(FadenstackApiError) as raised:
        await login_with_password(api_url=API, email="a@b.test", password="p", transport=transport)

    assert raised.value.code == "not_fadenstack"


@pytest.mark.parametrize(
    ("api_url", "allow_insecure_http", "refused"),
    [
        ("http://ai.example.test", False, True),
        ("http://localhost:8000", False, False),
        ("http://ai.example.test", True, False),
    ],
)
async def test_sends_a_password_only_over_https_or_to_this_machine(
    api_url: str, allow_insecure_http: bool, refused: bool
) -> None:
    transport, sent = answering(lambda: json_response(200, {"access_token": "t"}))

    run = login_with_password(
        api_url=api_url, email="a@b.test", password="p", transport=transport, allow_insecure_http=allow_insecure_http
    )

    if refused:
        with pytest.raises(FadenstackHttpsRequiredError) as raised:
            await run
        assert isinstance(raised.value, ValueError)  # still a bad argument for the callers that catch that
        assert type(raised.value).__name__ == "FadenstackHttpsRequiredError"
        assert len(sent) == 0
    else:
        assert await run == "t"


async def test_never_takes_the_password_along_on_a_redirect() -> None:
    transport, sent = answering(lambda: httpx2.Response(307, headers={"location": "https://evil.example/api/auth/jwt/login"}))

    with pytest.raises(FadenstackApiError) as raised:
        await login_with_password(api_url=API, email="a@b.test", password="p", transport=transport)

    assert raised.value.code == "redirect"
    assert len(sent) == 1


async def test_calls_nothing_answering_unreachable() -> None:
    with pytest.raises(FadenstackUnreachableError):
        await login_with_password(api_url=API, email="a", password="p", transport=failing(httpx2.ConnectError("Failed to fetch")))


async def test_an_error_of_the_apps_own_transport_is_a_plain_fadenstack_error_with_it_inside_not_unreachable_sdk_031() -> None:
    refused = RuntimeError("Access to this source ended.")

    with pytest.raises(FadenstackError) as raised:
        await login_with_password(api_url=API, email="a", password="p", transport=failing(refused))

    assert not isinstance(raised.value, FadenstackUnreachableError)
    assert raised.value.__cause__ is refused


@pytest.mark.parametrize(
    "down",
    [httpx2.ConnectError("Failed to fetch"), httpx2.ReadTimeout("The operation timed out."), httpx2.WriteError("Aborted.")],
)
async def test_a_network_failure_of_any_kind_and_a_transports_own_timeout_or_abort_are_still_unreachable(down: Exception) -> None:
    with pytest.raises(FadenstackUnreachableError):
        await login_with_password(api_url=API, email="a", password="p", transport=failing(down))


def test_an_endpoints_unreachable_is_also_the_servers_kind() -> None:
    assert isinstance(EndpointUnreachableError("x"), FadenstackUnreachableError)


def test_the_client_transport_refuses_plain_http_with_the_typed_error_still_a_bad_argument() -> None:
    with pytest.raises(FadenstackHttpsRequiredError) as raised:
        FadenstackClient(server_url="http://ai.example.test", agent="a")
    assert isinstance(raised.value, ValueError)


@pytest.mark.parametrize("server_url", ["not a url", "ftp://faden.test"])
def test_a_url_that_does_not_parse_or_another_scheme_stays_a_plain_bad_argument(server_url: str) -> None:
    with pytest.raises(ValueError, match=r"is not a URL|must be an http\(s\) URL") as raised:
        FadenstackClient(server_url=server_url, agent="a")
    assert not isinstance(raised.value, FadenstackHttpsRequiredError)


# -- added for the port: the transport's refusals --------------------------------------------------------


def test_the_transport_refuses_plain_http_with_the_typed_error_still_a_bad_argument() -> None:
    with pytest.raises(FadenstackHttpsRequiredError) as raised:
        FadenstackTransport(server_url="http://ai.example.test")
    assert isinstance(raised.value, ValueError)


@pytest.mark.parametrize("server_url", ["not a url", "ftp://faden.test"])
def test_a_url_that_does_not_parse_or_another_scheme_stays_a_plain_value_error(server_url: str) -> None:
    with pytest.raises(ValueError, match=r"is not a URL|must be an http\(s\) URL") as raised:
        FadenstackTransport(server_url=server_url)
    assert not isinstance(raised.value, FadenstackHttpsRequiredError)
