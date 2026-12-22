"""Authenticated requests to a Fadenstack server, with the client's tokens and typed errors. TypeScript:
`@fadenstack/client` `http/transport.ts`. .NET: `Fadenstack.Client/Http/FadenstackTransport.cs`.

TypeScript's `fetch` option is `transport: httpx2.AsyncBaseTransport | None` here (PORTING.md section 5): the SDK builds its
own `httpx2.AsyncClient` around it, so timeouts, redirects and headers stay the SDK's, and never closes a transport the
app gave it. TypeScript's `signal` parameters are gone: Python cancels the task. Timeouts are `timedelta`s.
"""

from __future__ import annotations

import asyncio
import errno
import json
import re
import time
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import TYPE_CHECKING, Final, Self
from urllib.parse import quote, quote_plus

import httpx2

from fadenstack.client.errors import (
    FadenstackApiError,
    FadenstackError,
    FadenstackHttpsRequiredError,
    FadenstackUnreachableError,
    host_transport_error,
    is_network_failure,
)
from fadenstack.client.http.error_reader import to_api_error
from fadenstack.client.http.route_template import route_template
from fadenstack.client.logging import ClientLog, FadenstackLogger, write_log

if TYPE_CHECKING:
    from types import TracebackType

    from fadenstack.client.auth.tokens import TokenProvider

__all__ = [
    "BYPASS_SUPPORTS",
    "CLIENT_SUPPORTS_HEADER",
    "NO_BODY",
    "SERVER_MAX_BODY_BYTES",
    "FadenstackTransport",
    "RequestSpec",
    "absolute_url",
    "encode_uri_component",
    "form_body",
    "is_loopback",
    "is_step_up_challenge",
    "json_request",
    "open_http_client",
    "read_capped",
    "redirect_error",
    "require_secure_url",
    "send_capped",
]

# The longest answer body from the Fadenstack server read whole (not streamed), in bytes as they arrive (after any transfer
# decompression). TypeScript: `SERVER_MAX_BODY_BYTES`. .NET: `BoundedBody.MaxBytes`.
SERVER_MAX_BODY_BYTES: Final = 32 * 1024 * 1024

_BODY_TOO_LARGE: Final = "The server's answer was larger than the SDK accepts."

CLIENT_SUPPORTS_HEADER: Final = "X-Faden-Client-Supports"
"""The header a client announces what it can do beyond the agent API it was written for."""

BYPASS_SUPPORTS: Final[tuple[str, ...]] = ("tool_mode.bypass", "bypass.step_up")
"""What an agent announces once it has the whole flow of the server's Bypass: the confirmation, the grant, the marker,
the report at the end of each turn (`tool_mode.bypass`) and the second sign-in in the browser before it is switched on
(`bypass.step_up`). The server offers Bypass only to a client that names both, so announce them only together with that
flow (`FadenstackTransport.announce`; the agents package does it when the app gives a step-up handler). Immutable, as
TypeScript freezes it."""

_FEATURE: Final = re.compile(r"^[a-z][a-z0-9_.]*$")
_STEP_UP: Final = re.compile(r'\berror\s*=\s*"?insufficient_user_authentication\b', re.IGNORECASE)
_LOOPBACK_V4: Final = re.compile(r"^127(\.[0-9]{1,3}){3}$")
_DEFAULT_TIMEOUT: Final = timedelta(minutes=5)


class _NoBody:
    """The marker of a request without a body (TypeScript: `undefined`; `None` is JSON `null` here)."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "NO_BODY"


NO_BODY: Final = _NoBody()
"""No body (TypeScript: `undefined`). `None` is a body of JSON `null`."""


@dataclass(frozen=True, slots=True)
class RequestSpec:
    """A request, built afresh for each attempt (a retry needs a new body). `body` is text, or form fields."""

    method: str
    url: httpx2.URL
    headers: Mapping[str, str] | None = None
    body: str | Mapping[str, str] | None = None


class _Borrowed(httpx2.AsyncBaseTransport):
    """An app's transport the SDK uses but does not own: closing the client leaves it open."""

    def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        return None


@asynccontextmanager
async def open_http_client(transport: httpx2.AsyncBaseTransport | None) -> AsyncGenerator[httpx2.AsyncClient]:
    """An `httpx2.AsyncClient` for one piece of work, around the app's transport if it gave one: no redirect followed (see
    `redirect_error`), no cookie jar kept between calls, no timeout of its own (the caller's own limit applies). Not in
    TypeScript, where `fetch` is global."""
    client = httpx2.AsyncClient(
        transport=_Borrowed(transport) if transport is not None else None, follow_redirects=False, timeout=None
    )
    try:
        yield client
    finally:
        await client.aclose()


class BodyTooLargeError(FadenstackError):
    """A body past the limit. Still a plain `FadenstackError` to a caller; the class lets an inner `except` pass it on."""

    def __init__(self) -> None:
        super().__init__(_BODY_TOO_LARGE)


async def read_capped(response: httpx2.Response, max_bytes: int = SERVER_MAX_BODY_BYTES) -> bytes:
    """The body of an answer whose headers are in (sent with `stream=True`), at most `max_bytes` long. A declared
    `Content-Length` over the limit fails before a byte is read; otherwise the bytes are counted while reading, and the body is
    dropped as soon as the limit is passed: it raises a `FadenstackError`, and the caller closes the answer (`aclose`)."""
    declared = response.headers.get("content-length", "").strip()
    if declared.isascii() and declared.isdigit() and int(declared) > max_bytes:
        raise BodyTooLargeError
    received = bytearray()
    async for chunk in response.aiter_bytes():
        received.extend(chunk)
        if len(received) > max_bytes:
            raise BodyTooLargeError
    return bytes(received)


async def send_capped(
    client: httpx2.AsyncClient,
    method: str,
    url: httpx2.URL | str,
    *,
    headers: Mapping[str, str] | None = None,
    content: str | None = None,
    max_bytes: int = SERVER_MAX_BODY_BYTES,
) -> tuple[httpx2.Response, bytes]:
    """One request whose whole answer is read, within `max_bytes` (`read_capped`); the answer is closed. Not in TypeScript,
    where each caller reads the body with `readBodyText`."""
    request = client.build_request(method, url, headers=headers, content=content)
    response = await client.send(request, stream=True)
    try:
        body = await read_capped(response, max_bytes)
    finally:
        await response.aclose()
    return response, body


def form_body(fields: Mapping[str, str]) -> str:
    """Form fields as `URLSearchParams.toString()` writes them (a space is `+`; `*` stays, `~` is `%7E`)."""
    return "&".join(f"{_form_text(name)}={_form_text(value)}" for name, value in fields.items())


def encode_uri_component(text: str) -> str:
    """`encodeURIComponent`: everything but letters, digits and `-_.!~*'()` is percent-encoded (UTF-8). Not in TypeScript's
    exports, where it is global; for a name that goes into a route."""
    return quote(text, safe="-_.!~*'()")


def _form_text(text: str) -> str:
    return quote_plus(text, safe="*").replace("~", "%7E")


class FadenstackTransport:
    """Authenticated requests to a Fadenstack server, with the client's tokens and typed errors. Public, so modules add
    resources without copying the plumbing. Close it (`aclose`, or `async with`) when the app is done; a transport the app
    gave it stays open. TypeScript: `FadenstackTransport`."""

    def __init__(
        self,
        *,
        server_url: str | httpx2.URL,
        api_url: str | httpx2.URL | None = None,
        credentials: TokenProvider | None = None,
        allow_insecure_http: bool = False,
        transport: httpx2.AsyncBaseTransport | None = None,
        timeout: timedelta = _DEFAULT_TIMEOUT,
        stream_idle_timeout: timedelta | None = _DEFAULT_TIMEOUT,
        logger: FadenstackLogger | None = None,
    ) -> None:
        """
        `server_url`: the Fadenstack server. The gateway's `/v1` routes are under it; so is the backend's `/api`, unless
        `api_url` says otherwise. `credentials`: where access tokens come from: an API token, or an agent sign-in
        (`AgentTokenProvider`). `allow_insecure_http`: allow `http://`; off: agents use TLS; only for a development
        server on this machine. `transport`: the transport to use (TypeScript: `fetch`); httpx2's own by default.
        `timeout`: how long one request may take (default 5 min); for a stream it is the wait for the headers.
        `stream_idle_timeout`: how long a streamed answer may send nothing at all before it is given up (default 5 min,
        since a reasoning model may think a long time; `None` turns it off, as TypeScript's `Infinity`). Any byte counts, a
        keep-alive comment too. `logger`: where the client logs (method, route, status, time; never a body, a header or a
        token). None by default.
        """
        self._logger = logger
        self.server_url: httpx2.URL = _with_slash(_require_url(server_url, "server_url", allow_insecure_http))
        self.api_url: httpx2.URL = _with_slash(
            _require_url(api_url if api_url is not None else self.server_url, "api_url", allow_insecure_http)
        )
        self._credentials = credentials
        self._supports: dict[str, None] = {}
        self.timeout = timeout
        self.stream_idle_timeout = stream_idle_timeout
        """How long a streamed answer may send nothing before it is given up; None: never. TypeScript:
        `streamIdleTimeoutMs`."""
        if stream_idle_timeout is not None and not stream_idle_timeout > timedelta(0):
            # The sentence is TypeScript's, with the option's Python name and None for Infinity.
            raise ValueError("stream_idle_timeout must be positive, or None.")
        self.transport = transport
        """The app's own transport, if it gave one (TypeScript: `fetch`)."""
        self._client: httpx2.AsyncClient | None = None

    # -- the connection ---------------------------------------------------------------------------------

    @property
    def client(self) -> httpx2.AsyncClient:
        """The `httpx2.AsyncClient` the SDK sends with, made on first use: no redirect followed, no timeout of its own."""
        if self._client is None:
            self._client = httpx2.AsyncClient(
                transport=_Borrowed(self.transport) if self.transport is not None else None,
                follow_redirects=False,
                timeout=None,
                cookies=httpx2.Cookies(CookieJar(DefaultCookiePolicy(allowed_domains=[]))),  # a jar that keeps nothing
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

    def announce(self, *features: str) -> None:
        """Names what this client can do (`X-Faden-Client-Supports`, on every request from now on): the server offers new
        levels and fields only to clients that name them. Nothing is announced unless this is called."""
        for feature in features:
            if not _FEATURE.fullmatch(feature):
                raise ValueError(f"'{feature}' is not a feature name.")
            self._supports[feature] = None

    @property
    def logger(self) -> FadenstackLogger | None:
        """Where the client logs, if the host gave a logger."""
        return self._logger

    def use_logger(self, logger: FadenstackLogger) -> None:
        """Takes `logger` as the client's logger unless it already has one (the agent builder's `use_logging` reaches a client
        made elsewhere)."""
        if self._logger is None:
            self._logger = logger

    @property
    def announced(self) -> tuple[str, ...]:
        """What this client announces, in the order given."""
        return tuple(self._supports)

    def gateway(self, relative: str) -> httpx2.URL:
        """A gateway route: `gateway("v1/sessions")`."""
        return self.server_url.join(relative.lstrip("/"))

    def api(self, relative: str) -> httpx2.URL:
        """A backend route: `api("api/agent-tokens")`."""
        return self.api_url.join(relative.lstrip("/"))

    # -- requests ---------------------------------------------------------------------------------------

    async def request(self, build: Callable[[], RequestSpec]) -> tuple[httpx2.Response, str]:
        """Sends a request with the bearer token and reads the whole answer. A 401 gets one retry with a fresh token, except a
        step-up challenge. Errors are not thrown here: the caller reads the status (a refusal can be an answer)."""
        limit = self._within_timeout()
        try:
            async with limit:
                response = await self._send(build)
                try:
                    body = await read_capped(response)
                finally:
                    await response.aclose()
        except TimeoutError:
            if limit.expired():
                raise self._timed_out() from None
            raise
        return response, body.decode("utf-8", errors="replace")

    async def open(self, build: Callable[[], RequestSpec]) -> httpx2.Response:
        """Like `request`, but returns once the headers are in: the body is a stream the caller reads (and closes with
        `aclose`)."""
        limit = self._within_timeout()
        try:
            async with limit:
                return await self._send(build)
        except TimeoutError:
            if limit.expired():
                raise self._timed_out() from None
            raise

    async def json(self, method: str, url: httpx2.URL, body: object = NO_BODY) -> object:
        """JSON in, JSON out; errors as typed exceptions. Nothing in the answer is None."""
        response, text = await self.request(lambda: json_request(method, url, body))
        if not response.is_success:
            raise to_api_error(response, text)
        return None if text.strip() == "" else json.loads(text)

    async def get(self, url: httpx2.URL) -> object:
        return await self.json("GET", url)

    async def post(self, url: httpx2.URL, body: object = NO_BODY) -> object:
        return await self.json("POST", url, body)

    async def patch(self, url: httpx2.URL, body: object = NO_BODY) -> object:
        return await self.json("PATCH", url, body)

    async def delete(self, url: httpx2.URL) -> None:
        await self.json("DELETE", url)

    def _within_timeout(self) -> asyncio.Timeout:
        return asyncio.timeout(self.timeout.total_seconds())

    def _timed_out(self) -> FadenstackError:
        return FadenstackError(f"Fadenstack did not answer within {round(self.timeout.total_seconds())} s.")

    async def _send(self, build: Callable[[], RequestSpec]) -> httpx2.Response:
        attempt = 0
        while True:
            spec = build()
            headers = httpx2.Headers(dict(spec.headers) if spec.headers is not None else None)
            if self._supports and CLIENT_SUPPORTS_HEADER not in headers:
                headers[CLIENT_SUPPORTS_HEADER] = ", ".join(self._supports)
            token: str | None = None
            if self._credentials is not None and "authorization" not in headers:
                token = await self._credentials.get_access_token()
                headers["authorization"] = f"Bearer {token}"
            started = time.perf_counter()
            try:
                # Never the app's cookies, none kept between calls: a console session for the same server would act instead
                # of the app's user. No redirect followed: see redirect_error.
                content = _content(spec.body, headers)
                request = self.client.build_request(spec.method, spec.url, headers=headers, content=content)
                response = await self.client.send(request, stream=True)
            except Exception as error:
                write_log(
                    self._logger,
                    ClientLog.REQUEST_FAILED,
                    {
                        "Method": spec.method,
                        "Route": route_template(spec.url),
                        "ErrorType": type(error).__name__,
                        "DurationMs": round((time.perf_counter() - started) * 1000),
                        "Attempt": attempt + 1,
                    },
                )
                if not is_network_failure(error):
                    raise host_transport_error(error) from error
                raise FadenstackUnreachableError(f"Fadenstack could not be reached: {_describe(error)}", cause=error) from error
            write_log(
                self._logger,
                ClientLog.REQUEST,
                {
                    "Method": spec.method,
                    "Route": route_template(spec.url),
                    "Status": response.status_code,
                    "DurationMs": round((time.perf_counter() - started) * 1000),
                    "Attempt": attempt + 1,
                },
            )
            # A step-up challenge (RFC 9470: a fresh sign-in is needed, `bypass_step_up_required`) is not a bad token: no
            # refresh and no second request -- it goes to the caller, who starts the second sign-in.
            if response.status_code == 401 and token is not None and attempt == 0 and not is_step_up_challenge(response):
                await response.aclose()
                assert self._credentials is not None  # noqa: S101 -- a token came from it
                await self._credentials.invalidate(token)
                attempt += 1
                continue
            redirected = redirect_error(response, spec.url)
            if redirected is not None:
                await response.aclose()
                raise redirected
            return response


def _content(body: str | Mapping[str, str] | None, headers: httpx2.Headers) -> bytes | None:
    """The body as bytes; form fields also name their content type (as `fetch` does for `URLSearchParams`)."""
    if body is None:
        return None
    if isinstance(body, str):
        return body.encode("utf-8")
    headers.setdefault("content-type", "application/x-www-form-urlencoded;charset=UTF-8")
    return form_body(body).encode("ascii")


def json_request(method: str, url: httpx2.URL, body: object = NO_BODY) -> RequestSpec:
    """A request with a JSON body (none when `body` is `NO_BODY`), asking for JSON. TypeScript: `jsonRequest`."""
    if body is NO_BODY:
        return RequestSpec(method, url, {"accept": "application/json"})
    return RequestSpec(
        method,
        url,
        {"accept": "application/json", "content-type": "application/json"},
        json.dumps(body, separators=(",", ":"), ensure_ascii=False),
    )


def redirect_error(response: httpx2.Response, requested: httpx2.URL) -> FadenstackApiError | None:
    """A redirect is refused, never followed: every request of the SDK goes without following redirects, because a 307 or
    308 would send its body again -- chat text, a refresh token, a password, a pairing code -- to wherever it points, and a
    Fadenstack server does not redirect them. The error names where it pointed. None when the answer is no redirect. OWASP
    ASVS 5.0 V12. .NET: `FadenstackTransport.Redirected`.

    TypeScript also treats a browser's opaque redirect (type `opaqueredirect`, status 0, no headers) as one; httpx2 has no
    such response, so only a 3xx is."""
    if response.status_code < 300 or response.status_code > 399:
        return None
    where = "another address"
    location = response.headers.get("location")
    if location:
        try:
            to = requested.join(location)
            path = to.raw_path.split(b"?", 1)[0].decode("ascii")
            where = f"{to.scheme}://{to.netloc.decode('ascii')}{path}"  # no user info, no query
        except (httpx2.InvalidURL, UnicodeDecodeError):
            pass  # not an address: say so without it
    return FadenstackApiError(
        response.status_code,
        f"The server redirected the request to {where}. Fadenstack does not follow redirects: check the server address (https, "
        "the right path).",
        code="redirect",
    )


def is_step_up_challenge(response: httpx2.Response) -> bool:
    """A 401 that asks for a fresher sign-in (RFC 9470 `insufficient_user_authentication`), not for a new token."""
    return _STEP_UP.search(response.headers.get("www-authenticate", "")) is not None


def absolute_url(value: str | httpx2.URL, name: str) -> httpx2.URL:
    """`new URL(value)` of TypeScript: an absolute address, or a `ValueError` that names `name` (TypeScript: a
    `TypeError`). Not in TypeScript's exports, where `URL` is global."""
    try:
        url = httpx2.URL(str(value))
    except httpx2.InvalidURL:
        raise ValueError(f"{name} is not a URL: {value}") from None
    if not url.scheme or (url.scheme in ("http", "https") and not url.host):
        raise ValueError(f"{name} is not a URL: {value}")
    return url


def _require_url(value: str | httpx2.URL, name: str, allow_insecure_http: bool) -> httpx2.URL:
    url = absolute_url(value, name)
    if url.scheme == "http" and not allow_insecure_http:
        raise FadenstackHttpsRequiredError(
            f"Fadenstack is reached over https. Set allow_insecure_http only for a development server ({name})."
        )
    if url.scheme not in ("http", "https"):
        raise ValueError(f"{name} must be an http(s) URL.")
    return url


def is_loopback(url: httpx2.URL) -> bool:
    """Whether `url` is this machine: localhost, 127.0.0.0/8 or ::1."""
    host = url.host.lower()
    return host in ("localhost", "[::1]", "::1") or _LOOPBACK_V4.fullmatch(host) is not None


def require_secure_url(value: str | httpx2.URL, name: str, allow_insecure_http: bool = False) -> httpx2.URL:
    """`value` as an address credentials may go to: https, http to this machine, or any http with `allow_insecure_http` (a
    development server). Sign-ins, logins and agent setup check it before they send anything."""
    url = absolute_url(value, name)
    return _require_url(url, name, allow_insecure_http or is_loopback(url))


def _with_slash(url: httpx2.URL) -> httpx2.URL:
    return url if url.path.endswith("/") else url.copy_with(path=f"{url.path}/")


def _describe(error: BaseException) -> str:
    cause = error.__cause__ or error.__context__
    code = errno.errorcode.get(cause.errno, "") if isinstance(cause, OSError) and cause.errno else ""
    return f"{error} ({code})" if code else str(error)
