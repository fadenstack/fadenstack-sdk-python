"""Creating an agent on the server and listing the models it may use, before there is an agent to sign in to. TypeScript:
`@fadenstack/client` `resources/agentSetup.ts`.

TypeScript's `fetch` option is `transport` here (PORTING.md section 5); the SDK sends with its own `httpx2.AsyncClient` around
it (no cookies, no redirect followed), and there is no `signal`: Python cancels the task. The options objects are the
keyword-only parameters of the two functions. An address that is not one is a `ValueError` (TypeScript: a `TypeError`), and
the message names the Python parameter.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

import httpx2

from fadenstack.client.errors import FadenstackUnreachableError, host_transport_error, is_network_failure
from fadenstack.client.http.error_reader import to_api_error
from fadenstack.client.http.transport import (
    BodyTooLargeError,
    open_http_client,
    redirect_error,
    require_secure_url,
    send_capped,
)

__all__ = ["AgentDefinition", "CreatedAgent", "create_agent", "list_models"]


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentDefinition:
    """An agent definition as `POST /api/agents` takes it -- what an app ships in its `contracts/*.json`. `create_agent` also
    takes such a file's parsed JSON as it is (a mapping), which can say what this value cannot, such as a `null`
    description."""

    slug: str
    name: str
    description: str | None = None
    """Left out of the request when None."""
    version: Mapping[str, object] | None = None
    """Left out of the request when None."""

    def to_wire(self) -> dict[str, object]:
        """The definition as the request writes it, without the fields that are not set."""
        wire: dict[str, object] = {"slug": self.slug, "name": self.name}
        if self.description is not None:
            wire["description"] = self.description
        if self.version is not None:
            wire["version"] = dict(self.version)
        return wire


@dataclass(frozen=True, slots=True)
class CreatedAgent:
    """The agent as the server made it."""

    id: str
    slug: str
    name: str
    status: str


def js_string(value: object) -> str:
    """JavaScript's `String(value ?? "")` for a JSON value. Not in TypeScript's exports, where it is a builtin."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    if isinstance(value, list):
        return ",".join(js_string(v) for v in cast("list[object]", value))
    if isinstance(value, dict):
        return "[object Object]"
    return str(value)


def _directory(base: httpx2.URL) -> httpx2.URL:
    return base if base.path.endswith("/") else base.copy_with(path=f"{base.path}/")


async def _send(
    method: str, url: httpx2.URL, headers: dict[str, str], content: str | None, transport: httpx2.AsyncBaseTransport | None
) -> tuple[httpx2.Response, str]:
    """One request with the app's transport (or httpx2's own), redirects refused, the answer read whole."""
    try:
        async with open_http_client(transport) as client:
            response, answer = await send_capped(client, method, url, headers=headers, content=content)
    except BodyTooLargeError:
        raise
    except Exception as error:
        if not is_network_failure(error):
            raise host_transport_error(error) from error
        raise FadenstackUnreachableError(f"Fadenstack could not be reached: {error}", cause=error) from error
    redirected = redirect_error(response, url)
    if redirected is not None:
        raise redirected
    text = answer.decode("utf-8", errors="replace")
    if not response.is_success:
        raise to_api_error(response, text)
    return response, text


async def list_models(
    *,
    server_url: str | httpx2.URL,
    login_token: str,
    transport: httpx2.AsyncBaseTransport | None = None,
    allow_insecure_http: bool = False,
) -> list[str]:
    """The chat models the server offers the user (`GET /v1/models`), for someone about to create an agent: the apps leave the
    model to the agent, so one created without a model cannot answer. `login_token`: the user's login token: the plain routes
    take it. `allow_insecure_http`: allow `http://` to another machine (a development server); off: the login token goes
    over https only. TypeScript: `listModels` (`ListModelsOptions`)."""
    base = require_secure_url(server_url, "server_url", allow_insecure_http)
    url = _directory(base).join("v1/models")
    _, text = await _send("GET", url, {"accept": "application/json", "authorization": f"Bearer {login_token}"}, None, transport)
    parsed: object = json.loads(text)
    data = cast("dict[str, Any]", parsed).get("data") if isinstance(parsed, dict) else None
    models = cast("list[Any]", data) if isinstance(data, list) else []
    ids = [js_string(cast("dict[str, Any]", m).get("id")) if isinstance(m, dict) else "" for m in models]
    return [i for i in ids if i]


async def create_agent(
    *,
    api_url: str | httpx2.URL,
    login_token: str,
    definition: AgentDefinition | Mapping[str, object],
    transport: httpx2.AsyncBaseTransport | None = None,
    allow_insecure_http: bool = False,
) -> CreatedAgent:
    """Creates the agent on the server from the app's own definition, as a draft its creator maintains -- and so may use at
    once. Publishing it and granting it to others stays in the console. For an app that finds the server without its agent
    and is signed in by someone with `agents:create` (otherwise 403). `login_token`: the user's login token
    (`login_with_password`): creating takes `agents:create`, which an agent token never has. `allow_insecure_http`: allow
    `http://` to another machine (a development server); off: the login token goes over https only. TypeScript:
    `createAgent` (`CreateAgentOptions`)."""
    base = require_secure_url(api_url, "api_url", allow_insecure_http)
    url = _directory(base).join("api/agents")
    wire = definition.to_wire() if isinstance(definition, AgentDefinition) else dict(definition)
    headers = {"content-type": "application/json", "accept": "application/json", "authorization": f"Bearer {login_token}"}
    _, text = await _send("POST", url, headers, json.dumps(wire, separators=(",", ":"), ensure_ascii=False), transport)
    parsed: object = json.loads(text)
    body = cast("dict[str, Any]", parsed) if isinstance(parsed, dict) else {}
    return CreatedAgent(
        id=js_string(body.get("id")),
        slug=js_string(body.get("slug")),
        name=js_string(body.get("name")),
        status=js_string(body.get("status")),
    )
