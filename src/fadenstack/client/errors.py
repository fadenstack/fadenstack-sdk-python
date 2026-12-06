"""The SDK's errors. TypeScript: `@fadenstack/client` `errors.ts`. .NET: `Fadenstack.Client/Errors.cs`."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from enum import StrEnum
from typing import Final

import httpx2

__all__ = [
    "ErrorCodes",
    "FadenstackApiError",
    "FadenstackAuthenticationError",
    "FadenstackBadCredentialsError",
    "FadenstackError",
    "FadenstackHttpsRequiredError",
    "FadenstackPairingPageElsewhereError",
    "FadenstackPermissionError",
    "FadenstackRateLimitedError",
    "FadenstackSignInRequiredError",
    "FadenstackStreamError",
    "FadenstackUnreachableError",
    "PictureRefusal",
    "host_transport_error",
    "is_agent_disabled",
    "is_cancelled_error",
    "is_images_disabled",
    "is_network_failure",
    "picture_refusal_of",
]

_CAUSE_DEPTH: Final = 8


class FadenstackError(Exception):
    """Something went wrong reaching Fadenstack, or the server refused the request. TypeScript: `FadenstackError`."""

    def __init__(self, message: str, *, cause: BaseException | None = None) -> None:
        super().__init__(message)
        self.message = message
        if cause is not None:
            self.__cause__ = cause
        self.from_endpoint: bool = False
        """The error came from the person's own AI endpoint (standalone mode), not from a Fadenstack server. Its `message`
        is then the SDK's own sentence with the status and a checked code only. Set by the SDK. TypeScript:
        `fromEndpoint`. .NET: `FromEndpoint`."""
        self.endpoint_message: str | None = None
        """What the endpoint itself said about the error (cut to 300 characters, control characters removed), or None. It
        can echo what was sent -- the model's raw arguments, what the person wrote -- so it is kept out of `message`, the
        SDK never logs or shows it, and a host that logs it decides that itself (OWASP ASVS 5.0 V16.2, V16.5.1). Set by
        the SDK. TypeScript: `endpointMessage`. .NET: `EndpointMessage`."""


class FadenstackUnreachableError(FadenstackError):
    """No answer at all: the address is wrong, the server is down, or the certificate is not trusted. The cause is the
    transport's error. TypeScript: `FadenstackUnreachableError`."""


def is_network_failure(error: BaseException | None) -> bool:
    """Whether a failed request is the transport's word that nothing answered: a connection, read, write or protocol
    failure, or a timeout (`httpx2.TransportError`). Anything else came from the app's own transport (a guard of its own
    that refused the request, say), and the person is not told the server is down. TypeScript: `isNetworkFailure` (a
    `fetch` `TypeError`). .NET: only an `HttpRequestException` is unreachable."""
    return isinstance(error, httpx2.TransportError)


def host_transport_error(error: BaseException) -> FadenstackError:
    """A failed request that is not a network failure: a plain `FadenstackError` whose cause is the app's error.
    TypeScript: `hostFetchError` ("the app's own fetch")."""
    return FadenstackError(f"The request failed in the app's own transport: {error}", cause=error)


class ErrorCodes:
    """Error codes the server sends that an app may act on (`FadenstackApiError.code`). TypeScript: `ErrorCodes`.
    .NET: `ErrorCodes`."""

    IMAGES_DISABLED: Final = "images_disabled"
    """403, error type `invalid_request_error`: image generation is turned off in this version, and
    `AgentProfile.images` is false. It is not temporary: do not retry."""
    AGENT_DISABLED: Final = "agent_disabled"
    """403, error type `permission_error`: the organisation turned this agent off (core 0.7.1). Every agent route but the
    profile, the events and the manifest answers it until the agent is turned on again; do not retry."""
    PICTURE_TYPE_NOT_ALLOWED: Final = "picture_type_not_allowed"
    """400 (core 0.7.1 rc23): a picture part whose first bytes are not a PNG, JPEG, WebP or GIF; `param` is the part's
    place in the messages."""
    PICTURE_MISSING: Final = "picture_missing"
    """400 (core 0.7.1 rc23): a picture part without data."""
    EMBEDS_NOT_ALLOWED: Final = "embeds_not_allowed"
    """400 (core 0.7.1 rc23): an `image_embeds` or `audio_embeds` part."""
    PII_PICTURES_REFUSED: Final = "pii_pictures_refused"
    """403 (core 0.7.2): with personal-data checks on, the organisation refuses pictures, which are not checked (an
    administrator's setting); nothing was sent."""
    CONTEXT_LENGTH_EXCEEDED: Final = "context_length_exceeded"
    """400 (core 0.7.2, and OpenAI's own code): the request is longer than the model's context."""


class FadenstackApiError(FadenstackError):
    """The server answered with an error: its status, and the OpenAI-shaped error's fields. TypeScript:
    `FadenstackApiError`. .NET: `FadenstackApiException`."""

    def __init__(
        self,
        status: int,
        message: str,
        *,
        code: str | None = None,
        type: str | None = None,
        param: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        """The error code, e.g. `agent_not_granted`, `bypass_step_up_required`; `redirect` when the server redirected a
        request."""
        self.type = type
        self.param = param

    @property
    def is_images_disabled(self) -> bool:
        """The server refused a picture because image generation is off in this version (core 0.7.1, EU AI Act Article
        5): a 403 whose code is `ErrorCodes.IMAGES_DISABLED`. Other 403s are not."""
        return self.status == 403 and self.code == ErrorCodes.IMAGES_DISABLED

    @property
    def is_agent_disabled(self) -> bool:
        """The organisation turned this agent off (core 0.7.1, the off-switch): a 403 whose code is
        `ErrorCodes.AGENT_DISABLED`. It is not temporary and not worth a retry. Other 403s are not."""
        return self.status == 403 and self.code == ErrorCodes.AGENT_DISABLED


class PictureRefusal(StrEnum):
    """Why the gateway refused a picture. TypeScript: the string union `PictureRefusal` (same values)."""

    TYPE = "type"
    """`picture_type_not_allowed`."""
    MISSING = "missing"
    """`picture_missing`."""
    EMBEDS = "embeds"
    """`embeds_not_allowed`."""
    NOT_CHECKED = "notChecked"
    """`pii_pictures_refused`, a 403 of core 0.7.2: the organisation does not send pictures unchecked for personal data."""


def _causes(error: BaseException | None) -> list[BaseException]:
    """`error` and the errors it was caused by, at most eight deep (as TypeScript walks `cause`)."""
    chain: list[BaseException] = []
    current = error
    while current is not None and len(chain) < _CAUSE_DEPTH:
        chain.append(current)
        current = current.__cause__
    return chain


def picture_refusal_of(error: BaseException | None) -> PictureRefusal | None:
    """Whether `error` (or an error it was caused by) is the gateway's refusal of a picture part, and which. TypeScript:
    `pictureRefusalOf`. .NET: `FadenstackApiException.PictureRefusal`."""
    for e in _causes(error):
        if not isinstance(e, FadenstackApiError):
            continue
        if e.status == 403 and e.code == ErrorCodes.PII_PICTURES_REFUSED:
            return PictureRefusal.NOT_CHECKED
        if e.status != 400:
            continue
        if e.code == ErrorCodes.PICTURE_TYPE_NOT_ALLOWED:
            return PictureRefusal.TYPE
        if e.code == ErrorCodes.PICTURE_MISSING:
            return PictureRefusal.MISSING
        if e.code == ErrorCodes.EMBEDS_NOT_ALLOWED:
            return PictureRefusal.EMBEDS
    return None


def is_images_disabled(error: BaseException | None) -> bool:
    """Whether `error` (or an error it was caused by) is the server's refusal of pictures: a 403 `images_disabled`.
    TypeScript: `isImagesDisabled`."""
    return any(isinstance(e, FadenstackApiError) and e.is_images_disabled for e in _causes(error))


def is_agent_disabled(error: BaseException | None) -> bool:
    """Whether `error` (or an error it was caused by) is the server's word that the organisation turned the agent off: a
    403 `agent_disabled`. TypeScript: `isAgentDisabled`."""
    return any(isinstance(e, FadenstackApiError) and e.is_agent_disabled for e in _causes(error))


class FadenstackAuthenticationError(FadenstackApiError):
    """401: no or a bad token. For an agent: sign in again."""


class FadenstackPermissionError(FadenstackApiError):
    """403: the user may not do this (no grant, the agent is retired, ...)."""


class FadenstackRateLimitedError(FadenstackApiError):
    """429: a limit applied. `code` says which; `retry_after` says when to try again, if the server said. TypeScript:
    `retryAfterMs` (milliseconds)."""

    def __init__(self, status: int, message: str, code: str | None, retry_after: timedelta | None) -> None:
        super().__init__(status, message, code=code, type="rate_limit_error")
        self.retry_after = retry_after


class FadenstackStreamError(FadenstackError):
    """An answer that had started broke off; the server said so before it ended."""

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


class FadenstackPairingPageElsewhereError(FadenstackError):
    """The server named a sign-in page on another address than its own (a proxy passing on another `Host` or
    `X-Forwarded-Proto`); it was not used. .NET: `FadenstackPairingPageElsewhereException`."""


class FadenstackHttpsRequiredError(ValueError):
    """Plain http where https is required (OWASP ASVS 5.0 V12 transport). A `ValueError`, as a bad argument is in Python.
    TypeScript: a `TypeError`. .NET: an `ArgumentException`."""


class FadenstackBadCredentialsError(FadenstackApiError):
    """The e-mail or password was refused (`LOGIN_BAD_CREDENTIALS`). .NET: `FadenstackBadCredentialsException`."""

    def __init__(self) -> None:
        super().__init__(400, "The e-mail or password is not right.", code="LOGIN_BAD_CREDENTIALS")


class FadenstackSignInRequiredError(FadenstackError):
    """The agent's sign-in is gone (never made, expired, or revoked): sign in again."""


def is_cancelled_error(error: BaseException | None) -> bool:
    """Whether `error` is a cancellation (the task was cancelled), not a failure. TypeScript: `isAbortError` (an aborted
    signal); Python cancels tasks instead of passing signals."""
    return isinstance(error, asyncio.CancelledError)
