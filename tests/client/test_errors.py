"""The error helpers. TypeScript covers them across its tests (`signInErrors.test.ts`, `agentDisabled.test.ts`, the
picture tests); these are the same rules, checked in one place."""

import asyncio
from datetime import timedelta

import httpx2

from fadenstack.client import (
    ErrorCodes,
    FadenstackApiError,
    FadenstackBadCredentialsError,
    FadenstackError,
    FadenstackRateLimitedError,
    PictureRefusal,
    is_agent_disabled,
    is_cancelled_error,
    is_images_disabled,
    picture_refusal_of,
)
from fadenstack.client.errors import host_transport_error, is_network_failure


def caused_by(inner: BaseException, depth: int) -> BaseException:
    error = inner
    for n in range(depth):
        outer = FadenstackError(f"wrapper {n}")
        outer.__cause__ = error
        error = outer
    return error


def test_a_picture_refusal_is_found_through_its_causes() -> None:
    assert picture_refusal_of(FadenstackApiError(400, "x", code=ErrorCodes.PICTURE_TYPE_NOT_ALLOWED)) == PictureRefusal.TYPE
    assert picture_refusal_of(caused_by(FadenstackApiError(400, "x", code=ErrorCodes.PICTURE_MISSING), 3)) == "missing"
    assert picture_refusal_of(FadenstackApiError(400, "x", code=ErrorCodes.EMBEDS_NOT_ALLOWED)) == PictureRefusal.EMBEDS
    assert picture_refusal_of(FadenstackApiError(403, "x", code=ErrorCodes.PII_PICTURES_REFUSED)) == "notChecked"


def test_only_the_right_status_counts_and_the_walk_stops_at_eight() -> None:
    assert picture_refusal_of(FadenstackApiError(403, "x", code=ErrorCodes.PICTURE_MISSING)) is None
    assert picture_refusal_of(caused_by(FadenstackApiError(400, "x", code=ErrorCodes.PICTURE_MISSING), 7)) is not None
    assert picture_refusal_of(caused_by(FadenstackApiError(400, "x", code=ErrorCodes.PICTURE_MISSING), 8)) is None
    assert picture_refusal_of(None) is None


def test_agent_disabled_and_images_disabled_are_403s_with_their_codes() -> None:
    off = FadenstackApiError(403, "off", code=ErrorCodes.AGENT_DISABLED, type="permission_error")
    assert off.is_agent_disabled
    assert is_agent_disabled(caused_by(off, 2))
    assert not FadenstackApiError(400, "x", code=ErrorCodes.AGENT_DISABLED).is_agent_disabled
    assert is_images_disabled(FadenstackApiError(403, "x", code=ErrorCodes.IMAGES_DISABLED))
    assert not is_images_disabled(FadenstackApiError(403, "x", code="something_else"))


def test_the_rate_limit_carries_its_wait() -> None:
    error = FadenstackRateLimitedError(429, "slow down", "tokens_per_minute", timedelta(seconds=30))
    assert (error.status, error.code, error.type, error.retry_after) == (
        429,
        "tokens_per_minute",
        "rate_limit_error",
        timedelta(seconds=30),
    )


def test_bad_credentials_has_the_sentence_and_code_of_the_other_sdks() -> None:
    error = FadenstackBadCredentialsError()
    assert (error.status, error.code, error.message) == (400, "LOGIN_BAD_CREDENTIALS", "The e-mail or password is not right.")


def test_network_failures_and_the_apps_own_errors_are_told_apart() -> None:
    assert is_network_failure(httpx2.ConnectError("refused"))
    assert is_network_failure(httpx2.ReadTimeout("slow"))
    assert not is_network_failure(PermissionError("the app's guard"))
    wrapped = host_transport_error(PermissionError("blocked by policy"))
    assert wrapped.message == "The request failed in the app's own transport: blocked by policy"
    assert isinstance(wrapped.__cause__, PermissionError)
    assert not wrapped.from_endpoint
    assert wrapped.endpoint_message is None


def test_a_cancellation_is_not_a_failure() -> None:
    assert is_cancelled_error(asyncio.CancelledError())
    assert not is_cancelled_error(FadenstackError("x"))
