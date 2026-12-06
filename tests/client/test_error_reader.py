"""How a failed response becomes a typed error. TypeScript: `http/errorReader.ts`, which has no test file of its own (the
client tests reach it through the transport); these cases are written for the port."""

from datetime import UTC, datetime, timedelta

import httpx2
import pytest

from fadenstack.client.errors import (
    FadenstackApiError,
    FadenstackAuthenticationError,
    FadenstackPermissionError,
    FadenstackRateLimitedError,
)
from fadenstack.client.http.error_reader import ParsedError, parse_error, retry_after, to_api_error


def test_reads_the_openai_shape_the_detail_shapes_and_the_fallback() -> None:
    body = '{"error":{"message":"No.","code":"c","type":"t","param":"p"},"faden":{"governance":{}}}'
    assert parse_error(body, "fb") == ParsedError("No.", "c", "t", "p", {"governance": {}})
    assert parse_error('{"detail":"Not Found"}', "fb") == ParsedError("Not Found")
    assert parse_error('{"detail":{"message":"m","code":"c"}}', "fb") == ParsedError("m", "c")
    assert parse_error('{"detail":[{"msg":"a"},{"msg":""},{"msg":"b"},3]}', "fb") == ParsedError("a; b", "validation_error")
    assert parse_error('{"detail":[]}', "fb") == ParsedError("fb", "validation_error")
    assert parse_error("", "fb") == ParsedError("fb")
    assert parse_error("[1]", "fb") == ParsedError("fb")
    assert parse_error('{"error":{}}', "fb") == ParsedError("fb")
    assert parse_error('{"error":{"message":""}}', "fb") == ParsedError("")
    assert parse_error("<html>", "fb") == ParsedError("<html>")
    assert parse_error("x" * 400, "fb").message == "x" * 300 + "..."


def test_the_status_picks_the_error_class() -> None:
    def error(status: int, headers: dict[str, str] | None = None) -> FadenstackApiError:
        response = httpx2.Response(status, headers=headers)
        return to_api_error(response, '{"error":{"message":"m","code":"c","type":"t"}}')

    assert type(error(401)) is FadenstackAuthenticationError
    assert error(401).type == "authentication_error"
    assert type(error(403)) is FadenstackPermissionError
    limited = error(429, {"retry-after": "7"})
    assert isinstance(limited, FadenstackRateLimitedError)
    assert limited.retry_after == timedelta(seconds=7)
    assert limited.code == "c"
    other = error(500)
    assert type(other) is FadenstackApiError
    assert (other.status, other.code, other.type, str(other)) == (500, "c", "t", "m")


def test_the_fallback_message_is_the_status_and_its_text() -> None:
    assert str(to_api_error(httpx2.Response(404), "")) == "404 Not Found"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("5", timedelta(seconds=5)),
        ("-3", timedelta(0)),
        ("1.5", timedelta(seconds=1.5)),
        ("Wed, 21 Oct 2026 07:28:30 GMT", timedelta(seconds=30)),
        ("Wed, 21 Oct 2026 07:27:00 GMT", timedelta(0)),
        ("soon", None),
        ("", None),
    ],
)
def test_retry_after_is_seconds_or_an_http_date(value: str, expected: timedelta | None) -> None:
    now = datetime(2026, 10, 21, 7, 28, 0, tzinfo=UTC)
    assert retry_after(httpx2.Headers({"retry-after": value}), now) == expected
    assert retry_after(httpx2.Headers(), now) is None
