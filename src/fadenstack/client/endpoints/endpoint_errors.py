"""The errors of a person's own AI endpoint (standalone mode). TypeScript: `@fadenstack/client`
`endpoints/endpointErrors.ts`."""

from __future__ import annotations

from enum import StrEnum

from fadenstack.client.errors import FadenstackApiError, FadenstackError, FadenstackUnreachableError

__all__ = [
    "EndpointContextLengthError",
    "EndpointKeyRejectedError",
    "EndpointModelNotFoundError",
    "EndpointNotCompatibleError",
    "EndpointOriginRefusedError",
    "EndpointPlainHttpRefusedError",
    "EndpointUnreachableError",
    "PlainHttpRefusal",
    "ServerCertificateError",
]


class EndpointKeyRejectedError(FadenstackApiError):
    """The endpoint refused the key (401, or 403 with a key): a wrong, expired or revoked key."""

    def __init__(self, status: int, message: str, code: str | None = None) -> None:
        super().__init__(status, message, code=code, type="authentication_error")


class EndpointOriginRefusedError(FadenstackApiError):
    """The endpoint refused the request's origin (403): a local server that admits only some origins (Ollama's
    `OLLAMA_ORIGINS`)."""

    def __init__(self, status: int, message: str, code: str | None = None) -> None:
        super().__init__(status, message, code=code, type="permission_error")


class EndpointNotCompatibleError(FadenstackApiError):
    """What answered is not an OpenAI-compatible chat endpoint at that address: no such route (404 without a model error),
    or an answer in another shape. Usually a wrong base (it includes `/v1`)."""

    def __init__(self, status: int, message: str, code: str | None = None) -> None:
        super().__init__(status, message, code=code, type="not_compatible")


class EndpointModelNotFoundError(FadenstackApiError):
    """The endpoint does not have the model asked for (Ollama: not pulled; a cloud: not deployed or not allowed)."""

    def __init__(self, status: int, message: str, code: str | None = None) -> None:
        super().__init__(status, message, code=code, type="model_not_found")


class EndpointContextLengthError(FadenstackApiError):
    """The request was longer than the model's context: fewer turns, shorter instructions, or a model with a longer
    context."""

    def __init__(self, status: int, message: str, code: str | None = None) -> None:
        super().__init__(status, message, code=code, type="context_length_exceeded")


class EndpointUnreachableError(FadenstackUnreachableError):
    """Nothing answered at the endpoint's address (refused, not found, or no answer in time)."""


class ServerCertificateError(FadenstackError):
    """The server's certificate is not trusted (an unknown CA, a name that does not match, expired). Only where the
    platform says so (Node gives the TLS error code); a browser cannot tell, so there the endpoint is just unreachable. A CA
    of one's own is trusted through the platform's settings or the machine policy, never by a click."""


class PlainHttpRefusal(StrEnum):
    """Why a plain-http address is refused (D3; OWASP ASVS 5.0 V12). TypeScript: the string union `PlainHttpRefusal` (same
    values)."""

    NOT_LOCAL = "notLocal"
    """The address is outside this device and outside a private network."""
    NO_OPT_IN = "noOptIn"
    """A private-network address, without the person's opt-in for this endpoint."""
    KEY_OVER_PLAIN_HTTP = "keyOverPlainHttp"
    """A key would travel unencrypted."""
    FORBIDDEN_BY_POLICY = "forbiddenByPolicy"
    """The machine policy forbids plain http in the local network (F09)."""


class EndpointPlainHttpRefusedError(FadenstackError):
    """The SDK would not send this request over plain http (nothing was sent)."""

    def __init__(self, reason: PlainHttpRefusal, message: str) -> None:
        super().__init__(message)
        self.reason = reason
