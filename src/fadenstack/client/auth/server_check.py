"""Whether an address answers like a Fadenstack server, before a pairing is started on it. TypeScript: `@fadenstack/client`
`auth/serverCheck.ts`. .NET: `ServerCheck.CheckAsync`.

TypeScript's `fetch` option is `transport` (PORTING.md section 5); the caller's `signal` is gone (Python cancels the task, and
the cancellation is not caught).
"""

from __future__ import annotations

import json
from asyncio import timeout
from datetime import timedelta
from typing import Final, NoReturn

import httpx2

from fadenstack.client.errors import (
    FadenstackApiError,
    FadenstackUnreachableError,
    host_transport_error,
    is_network_failure,
)
from fadenstack.client.http.transport import (
    BodyTooLargeError,
    open_http_client,
    redirect_error,
    require_secure_url,
    send_capped,
)

__all__ = ["SERVER_CHECK_TIMEOUT", "check_server"]

SERVER_CHECK_TIMEOUT: Final = timedelta(seconds=15)
"""How long the server may take. .NET: `ServerCheck.Timeout`. TypeScript: `SERVER_CHECK_TIMEOUT_MS`
(15 000 ms)."""


async def check_server(
    *,
    server: str | httpx2.URL,
    transport: httpx2.AsyncBaseTransport | None = None,
    allow_insecure_http: bool = False,
) -> None:
    """Whether an address answers like a Fadenstack server, before a pairing is started on it (the
    wizard's "Checking"): `GET {server}/api/health`, 200 and a JSON object within 15 s. It shows only that something answers
    like the platform: the anonymous health answer says nothing more on purpose, and "server too old" is found at the
    pairing's start.

    `server` is the server's address (where `/api` is); a path it sits under is kept. `allow_insecure_http` allows plain
    http to another machine (a machine policy's http server, a development server).

    Typed failures: plain http to another machine (`FadenstackHttpsRequiredError`, nothing sent; OWASP ASVS 5.0 V12), no
    answer (`FadenstackUnreachableError`), and an answer that is not the platform's, a redirect too (`FadenstackApiError` with
    code `not_fadenstack` or `redirect`). .NET: `ServerCheck.CheckAsync`. TypeScript: `checkServer`.
    """
    base = require_secure_url(server, "server", allow_insecure_http)
    url = (base if base.path.endswith("/") else base.copy_with(path=f"{base.path}/")).join("api/health")
    limit = timeout(SERVER_CHECK_TIMEOUT.total_seconds())
    try:
        async with limit:
            try:
                async with open_http_client(transport) as client:
                    response, answer = await send_capped(client, "GET", url, headers={"accept": "application/json"})
                text = answer.decode("utf-8", errors="replace")
            except BodyTooLargeError:
                raise
            except Exception as error:
                if not is_network_failure(error):
                    raise host_transport_error(error) from error
                raise FadenstackUnreachableError(f"The server could not be reached: {error}", cause=error) from error
    except TimeoutError as error:
        if not limit.expired():
            raise
        raise FadenstackUnreachableError(
            f"The server did not answer within {round(SERVER_CHECK_TIMEOUT.total_seconds())} s.", cause=error
        ) from error
    redirected = redirect_error(response, url)
    if redirected is not None:
        raise redirected
    if not response.is_success or not _is_json_object(text):
        raise FadenstackApiError(
            response.status_code, "This address does not answer like a Fadenstack server.", code="not_fadenstack"
        )


def _no_constant(name: str) -> NoReturn:
    raise ValueError(name)  # JSON has no NaN or Infinity


def _is_json_object(text: str) -> bool:
    try:
        return isinstance(json.loads(text, parse_constant=_no_constant), dict)
    except ValueError:
        return False
