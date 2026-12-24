"""Requests to a person's own endpoint, under the transport rules, and the typed errors an endpoint's answer becomes.
TypeScript: `@fadenstack/client` `endpoints/endpointTransport.ts`. .NET: `EndpointTransport`.

TypeScript's `fetch` option is `ModelEndpoint.transport` here (PORTING.md section 5): the SDK builds its own
`httpx2.AsyncClient` around it, so timeouts, redirects and headers stay the SDK's, and closes it with `aclose` (a transport the
app gave stays open). There is no `signal`: Python cancels the task. Sizes are counted in characters (code points here;
TypeScript counts UTF-16 units). TypeScript's list of Node's TLS error codes has no counterpart: `ssl.SSLCertVerificationError`
says the certificate is not trusted. A browser's opaque redirect (status 0, no headers) has no counterpart in `httpx2`: only a
3xx is a redirect here.
"""

from __future__ import annotations

import asyncio
import codecs
import json
import math
import ssl
import time
import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import TYPE_CHECKING, Final, NoReturn, Self, cast

import httpx2

from fadenstack.client.endpoints.endpoint import EndpointDialect, KeyHeader, ModelEndpoint
from fadenstack.client.endpoints.endpoint_errors import (
    EndpointContextLengthError,
    EndpointKeyRejectedError,
    EndpointModelNotFoundError,
    EndpointNotCompatibleError,
    EndpointOriginRefusedError,
    EndpointPlainHttpRefusedError,
    EndpointUnreachableError,
    PlainHttpRefusal,
    ServerCertificateError,
)
from fadenstack.client.endpoints.endpoint_text import clean_endpoint_text, safe_endpoint_code
from fadenstack.client.endpoints.endpoint_url import endpoint_base, endpoint_origin
from fadenstack.client.endpoints.host_scope import AddressScope, host_scope
from fadenstack.client.errors import (
    FadenstackApiError,
    FadenstackError,
    FadenstackRateLimitedError,
    host_transport_error,
    is_network_failure,
)
from fadenstack.client.http.error_reader import parse_error, retry_after
from fadenstack.client.http.route_template import route_template
from fadenstack.client.logging import ClientLog, FadenstackLogger, write_log

if TYPE_CHECKING:
    from types import TracebackType

    from fadenstack.client.auth.tokens import TokenProvider

__all__ = [
    "ENDPOINT_MAX_BODY_CHARS",
    "EndpointRequest",
    "EndpointTransport",
    "ParsedEndpointError",
    "check_plain_http",
    "parse_endpoint_error",
    "text_of",
    "to_endpoint_error",
]

ENDPOINT_MAX_BODY_CHARS: Final = 32 * 1024 * 1024
"""The longest answer body read whole (not streamed), in characters."""

_MAX_REDIRECTS: Final = 3
_CAUSE_DEPTH: Final = 8
_MODEL_NOT_FOUND_WORDS: Final = ("not found", "does not exist", "not exist", "unknown model", "no such model")
_CONTEXT_WORDS: Final = (
    "context_length_exceeded",
    "context length",
    "context size",
    "maximum context",
    "context window",
    "exceed_context_size",
)


@dataclass(frozen=True, slots=True)
class EndpointRequest:
    """A request, built afresh for each attempt (a redirect or a retry needs a new body)."""

    method: str
    headers: Mapping[str, str] | None = None
    body: str | None = None


@dataclass(frozen=True, slots=True)
class ParsedEndpointError:
    """The message and code of an error body (TypeScript: the inline type `{ message: string; code?: string }`)."""

    message: str
    code: str | None = None


class _Borrowed(httpx2.AsyncBaseTransport):
    """An app's transport the SDK uses but does not own: closing the client leaves it open."""

    def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        return None


class EndpointTransport:
    """Requests to a person's own endpoint, under the transport rules (D3; OWASP ASVS 5.0 V12 secure communication, V13
    configuration and secrets):

    - https, or plain http to this device; plain http to a private network only with the endpoint's opt-in; a key over plain
      http only to this computer (`localhost`, `127.0.0.1`, `[::1]`; owner, 14 Nov), so a request that would carry one anywhere
      else is refused before anything is sent (`check_plain_http`);
    - no redirect followed on the HTTP library's own: a redirect to the same origin is followed here (at most three, body and
      key sent again), any other is refused, so the key and the body never leave the origin they were meant for;
    - errors as typed errors (`to_endpoint_error`): a refused key, a refused origin, no such model, the context length, not
      compatible, unreachable, the certificate, the rate limit (a `FadenstackRateLimitedError`).

    Close it (`aclose`, or `async with`) when done; a transport the app gave the endpoint stays open. .NET:
    `EndpointTransport`."""

    def __init__(self, endpoint: ModelEndpoint) -> None:
        self.endpoint = endpoint
        self.base: httpx2.URL = endpoint_base(endpoint.base_url)
        """The base, with one trailing slash."""
        self.timeout: timedelta = endpoint.timeout
        """TypeScript: `timeoutMs`."""
        self.stream_idle_timeout: timedelta | None = endpoint.stream_idle_timeout
        """TypeScript: `streamIdleTimeoutMs`."""
        if self.stream_idle_timeout is not None and not self.stream_idle_timeout > timedelta(0):
            # The sentence is TypeScript's, with the option's Python name and None for Infinity.
            raise ValueError("stream_idle_timeout must be positive, or None.")
        self._logger: FadenstackLogger | None = endpoint.logger
        self._client: httpx2.AsyncClient | None = None

    @property
    def dialect(self) -> EndpointDialect:
        return self.endpoint.dialect if self.endpoint.dialect is not None else EndpointDialect.OPEN_AI_COMPATIBLE

    @property
    def client(self) -> httpx2.AsyncClient:
        """The `httpx2.AsyncClient` the SDK sends with, made on first use: no redirect followed, no timeout of its own, and a
        jar that keeps no cookie (never the app's cookies)."""
        if self._client is None:
            given = self.endpoint.transport
            self._client = httpx2.AsyncClient(
                transport=_Borrowed(given) if given is not None else None,
                follow_redirects=False,
                timeout=None,
                cookies=httpx2.Cookies(CookieJar(DefaultCookiePolicy(allowed_domains=[]))),
            )
        return self._client

    async def aclose(self) -> None:
        """Closes the connections this transport opened (not the app's own transport)."""
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None) -> None:
        await self.aclose()

    async def request(self, url: httpx2.URL, build: Callable[[httpx2.URL], EndpointRequest]) -> tuple[httpx2.Response, str]:
        """Sends a request and reads the whole answer (capped); the time limit covers the body too."""
        limit = asyncio.timeout(self.timeout.total_seconds())
        try:
            async with limit:
                response = await self._send(url, build)
                text = await text_of(response)
        except TimeoutError:
            if limit.expired():
                raise self._timed_out() from None
            raise
        return response, text

    async def open(self, url: httpx2.URL, build: Callable[[httpx2.URL], EndpointRequest]) -> httpx2.Response:
        """Like `request`, but returns once the headers are in: the body is a stream the caller reads (and closes with
        `aclose`). The time limit covers only the wait for the headers."""
        limit = asyncio.timeout(self.timeout.total_seconds())
        try:
            async with limit:
                return await self._send(url, build)
        except TimeoutError:
            if limit.expired():
                raise self._timed_out() from None
            raise

    def _timed_out(self) -> EndpointUnreachableError:
        return EndpointUnreachableError(f"The endpoint did not answer within {math.floor(self.timeout.total_seconds() + 0.5)} s.")

    async def _send(self, url: httpx2.URL, build: Callable[[httpx2.URL], EndpointRequest]) -> httpx2.Response:
        """Sends the request `build` makes for a URL: first for `url`, then for each same-origin redirect. A 401 is tried once
        more when the key provider gives a different key."""
        origin = endpoint_origin(self.base)
        provider: TokenProvider | None = self.endpoint.key
        rejected: str | None = None
        attempt = 0
        redirects = 0
        while True:
            if endpoint_origin(url) != origin:
                raise ValueError("A request to an endpoint stays at the endpoint's own origin.")
            await check_plain_http(url, self.endpoint)
            spec = build(url)
            key = await provider.get_access_token() if provider is not None else None
            headers = httpx2.Headers(dict(spec.headers) if spec.headers is not None else None)
            if key is not None:
                if self.dialect.key_header == KeyHeader.API_KEY:
                    headers["api-key"] = key
                else:
                    headers["authorization"] = f"Bearer {key}"
            route = route_template(url)
            started = time.perf_counter()
            try:
                # Never the app's cookies, and no redirect followed on the library's own.
                request = self.client.build_request(
                    spec.method, url, headers=headers, content=spec.body.encode("utf-8") if spec.body is not None else None
                )
                response = await self.client.send(request, stream=True)
            except Exception as error:
                write_log(
                    self._logger,
                    ClientLog.REQUEST_FAILED,
                    {
                        "Method": spec.method,
                        "Route": route,
                        "ErrorType": type(error).__name__,
                        "DurationMs": round((time.perf_counter() - started) * 1000),
                        "Attempt": attempt + 1,
                    },
                )
                if is_network_failure(error):
                    raise _unreachable(error) from error
                raise host_transport_error(error) from error
            write_log(
                self._logger,
                ClientLog.REQUEST,
                {
                    "Method": spec.method,
                    "Route": route,
                    "Status": response.status_code,
                    "DurationMs": round((time.perf_counter() - started) * 1000),
                    "Attempt": attempt + 1,
                },
            )
            if response.status_code == 401 and key is not None and rejected is None and provider is not None:
                # An Entra token may have expired; an API key gives itself again, and then one try is the end of it.
                await response.aclose()
                rejected = key
                await provider.invalidate(key)
                if await provider.get_access_token() != key:
                    attempt += 1
                    continue
                raise EndpointKeyRejectedError(401, "The endpoint refused the key (401).")
            if 300 <= response.status_code <= 399:
                status = response.status_code
                location = response.headers.get("location")
                await response.aclose()
                to = _try_url(location, url) if location else None
                if to is None or endpoint_origin(to) != origin:
                    raise _redirected(status, to)
                redirects += 1
                if redirects > _MAX_REDIRECTS:
                    raise _redirected(status, to)
                url = to
                attempt += 1
                continue
            return response


def _try_url(location: str, base: httpx2.URL) -> httpx2.URL | None:
    try:
        return base.join(location)
    except httpx2.InvalidURL:
        return None


def _redirected(status: int, to: httpx2.URL | None) -> FadenstackApiError:
    """A redirect that is not followed: another origin, too many, or none named."""
    where = "another address"
    if to is not None:
        path = to.raw_path.split(b"?", 1)[0].decode("ascii")
        where = f"{to.scheme}://{to.netloc.decode('ascii')}{path}"  # no user info, no query
    return FadenstackApiError(
        status,
        f"The endpoint redirected the request to {where}. "
        "Requests to an endpoint never leave its own origin: check the endpoint's address (https, the right path).",
        code="redirect",
    )


async def check_plain_http(url: httpx2.URL, endpoint: ModelEndpoint) -> None:
    """D3: plain http only to this device, or to a private network after the endpoint's opt-in. A key goes over plain http only
    to this computer (F03, owner, 14 Nov: "must be secure"; ASVS 5.0 V12): the host must be written `localhost`, `127.0.0.1` or
    `::1`, so not `*.localhost`, not `127.0.0.2`, not `::ffff:127.0.0.1`, not a LAN address, opt-in or not. The machine
    policy's `plainHttp: forbidden` (F09) forbids even that. Otherwise decided by where the host points (`host_scope`: a name
    by the addresses it resolves to, through `ModelEndpoint.resolve`). Raises `EndpointPlainHttpRefusedError`, before anything
    is sent.
    """
    if url.scheme != "http":
        return
    # PARITY: a key's host is decided by its spelling, as in TypeScript; .NET resolves the name, requires every address to be
    # loopback and connects only to the address it checked. Ported: TypeScript's rule, which is the stricter one for a name.
    if endpoint.key is not None:
        if endpoint.plain_http_forbidden:
            raise EndpointPlainHttpRefusedError(
                PlainHttpRefusal.FORBIDDEN_BY_POLICY,
                "This computer's policy forbids plain http, so a key does not travel unencrypted even to this computer: "
                "use https.",
            )
        name = url.host.lower()
        if name.startswith("[") and name.endswith("]"):
            name = name[1:-1]
        if name in ("localhost", "127.0.0.1", "::1"):
            return
        raise EndpointPlainHttpRefusedError(
            PlainHttpRefusal.KEY_OVER_PLAIN_HTTP,
            "A key travels over plain http only to this computer: use the endpoint's https address, or leave the key out.",
        )
    scope = await host_scope(url.host, endpoint.resolve)
    if scope == AddressScope.LOOPBACK:
        return
    if scope == AddressScope.PRIVATE:
        if endpoint.plain_http_forbidden:
            raise EndpointPlainHttpRefusedError(
                PlainHttpRefusal.FORBIDDEN_BY_POLICY,
                "This computer's policy forbids plain http in the local network: use the endpoint's https address.",
            )
        if endpoint.allow_plain_http_in_lan:
            return
        raise EndpointPlainHttpRefusedError(
            PlainHttpRefusal.NO_OPT_IN,
            "Plain http to another computer in the local network needs the person's opt-in for this endpoint; https is better.",
        )
    raise EndpointPlainHttpRefusedError(
        PlainHttpRefusal.NOT_LOCAL,
        "Plain http goes only to this computer or, with an opt-in, to the local network: use the endpoint's https address.",
    )


def _is_certificate_error(error: BaseException) -> bool:
    """Whether the TLS layer said the certificate is not trusted: an unknown CA, a name that does not match, expired."""
    return isinstance(error, ssl.SSLCertVerificationError) or (
        isinstance(error, ssl.SSLError) and "CERTIFICATE_VERIFY_FAILED" in str(error)
    )


def _unreachable(error: BaseException) -> FadenstackError:
    """A request that got no answer: unreachable, or (where the platform says so) a certificate that is not trusted."""
    inner: BaseException | None = error
    for _ in range(_CAUSE_DEPTH):
        if inner is None:
            break
        if _is_certificate_error(inner):
            return ServerCertificateError(
                "The endpoint's certificate is not trusted (an unknown CA, a name that does not match, or expired).", cause=error
            )
        inner = inner.__cause__ or inner.__context__
    return EndpointUnreachableError(f"The endpoint could not be reached: {error}", cause=error)


async def text_of(response: httpx2.Response) -> str:
    """An answer's body as text, at most `ENDPOINT_MAX_BODY_CHARS` long. Closes the answer."""
    decoder = codecs.getincrementaldecoder("utf-8-sig")(errors="replace")
    text = ""
    try:
        async for chunk in response.aiter_bytes():
            text += decoder.decode(chunk, final=False)
            if len(text) > ENDPOINT_MAX_BODY_CHARS:
                raise FadenstackError("The endpoint's answer was larger than the SDK accepts.")
        return text + decoder.decode(b"", final=True)
    finally:
        await response.aclose()


def to_endpoint_error(response: httpx2.Response, body: str, key_sent: bool) -> FadenstackError:
    """The typed error for an error answer (review R2: the 429 stays a `FadenstackRateLimitedError`)."""
    message = parse_endpoint_error(body, "").message
    error = _classify_endpoint_error(response, body, key_sent)
    error.from_endpoint = True
    error.endpoint_message = clean_endpoint_text(message)
    if response.status_code == 404 and isinstance(error, EndpointNotCompatibleError) and _has_open_ai_error_object(body):
        OPEN_AI_ERROR_404S.add(error)
    return error


OPEN_AI_ERROR_404S: Final[weakref.WeakSet[BaseException]] = weakref.WeakSet()
"""The 404s whose body was an OpenAI error object (`{"error": {"message": ...}}`): a server with the chat API that refused the
request, such as OpenRouter for a model it retired ("... was deprecated on ..."). The connection check reads it after /models
answered as an OpenAI list, and names the model as not there. Not part of the package's names. TypeScript: `openAiError404s`."""


def _has_open_ai_error_object(body: str) -> bool:
    try:
        root: object = json.loads(body)
    except ValueError:
        return False
    if not isinstance(root, dict):
        return False
    error = cast("dict[str, object]", root).get("error")
    return isinstance(error, dict) and isinstance(cast("dict[str, object]", error).get("message"), str)


def _classify_endpoint_error(response: httpx2.Response, body: str, key_sent: bool) -> FadenstackError:
    """The endpoint's own words decide the kind (a context or model error), but never go into the message: they can echo what was
    sent (Ollama's "error parsing tool call: raw='{...}'"), and a message reaches logs and screens (sdk 0.3.1-rc.4; ASVS 5.0
    V16)."""
    status = response.status_code
    parsed = parse_endpoint_error(body, "")
    raw_code = parsed.code
    code = safe_endpoint_code(raw_code)
    said = f"{parsed.message} {raw_code or ''}".lower()
    detail = "" if code is None else f": {code}"
    if status == 401:
        return EndpointKeyRejectedError(
            status, ("The endpoint refused the key (401)" if key_sent else "The endpoint needs a key (401)") + detail, code
        )
    if status == 403:
        if not key_sent or "origin" in said or "cors" in said:
            return EndpointOriginRefusedError(status, f"The endpoint refused this origin (403){detail}", code)
        return EndpointKeyRejectedError(status, f"The endpoint refused the key (403){detail}", code)
    if status == 429:
        return FadenstackRateLimitedError(
            status, f"The endpoint's rate limit applied (429){detail}", code, retry_after(response.headers)
        )
    if _is_context_length(said):
        return EndpointContextLengthError(status, f"The request is longer than the model's context ({status}){detail}", code)
    if _is_model_not_found(said, raw_code):
        return EndpointModelNotFoundError(status, f"The endpoint does not have that model ({status}){detail}", code)
    if status in (404, 405):
        return EndpointNotCompatibleError(
            status, f"No OpenAI-compatible chat API at this address ({status}): check the base, which includes /v1{detail}", code
        )
    return FadenstackApiError(status, f"The endpoint answered {status}{detail}", code=code)


def _is_context_length(said: str) -> bool:
    return any(word in said for word in _CONTEXT_WORDS)


def _is_model_not_found(said: str, code: str | None) -> bool:
    return code == "model_not_found" or ("model" in said and any(word in said for word in _MODEL_NOT_FOUND_WORDS))


def _no_constant(name: str) -> NoReturn:
    raise ValueError(name)  # JSON has no NaN or Infinity


def _code_text(value: object) -> str | None:
    """An error's `code` as text: a string as it is, a number as its digits (OpenRouter sends `502`); anything else is no
    code."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return str(int(value)) if float(value).is_integer() else str(value)


def _str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def parse_endpoint_error(body: str, fallback: str) -> ParsedEndpointError:
    """The message and code of an error body: OpenAI's `{"error": {...}}`, Ollama's `{"error": "..."}`, vLLM's
    `{"object": "error"}`, a `detail`. The message is cut at 300 characters."""
    try:
        root: object = json.loads("{}" if body.strip() == "" else body, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        root = None  # not JSON: the status says it
    if isinstance(root, dict):
        top = cast("dict[str, object]", root)
        error = top.get("error")
        if isinstance(error, str):
            return ParsedEndpointError(_truncate(error))
        if isinstance(error, dict):
            e = cast("dict[str, object]", error)
            code = _code_text(e.get("code"))
            kind = _str(e.get("type"))
            message = _str(e.get("message"))
            return ParsedEndpointError(_truncate(fallback if message is None else message), code if code is not None else kind)
        if top.get("object") == "error":
            message = _str(top.get("message"))
            return ParsedEndpointError(_truncate(fallback if message is None else message), _str(top.get("type")))
    parsed = parse_error(body, fallback)
    return ParsedEndpointError(_truncate(parsed.message), parsed.code)


def _truncate(text: str) -> str:
    return text if len(text) <= 300 else f"{text[:300]}..."
