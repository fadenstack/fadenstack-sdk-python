"""The connection to a Fadenstack server. TypeScript: `@fadenstack/client` `client.ts`. .NET: `Fadenstack.FadenstackClient`.

TypeScript's `fetch` option is `transport` here (PORTING.md section 5). The client owns what it opens -- the connections its
`FadenstackTransport` made, closed by `aclose` (or `async with`) -- and never closes a transport the app passed in. Durations
are `timedelta` values (TypeScript: `timeoutMs`, `streamIdleTimeoutMs`). The options object is the keyword-only parameters of
`FadenstackClient` and `FadenstackClient.for_agent`; `FadenstackClient.options` keeps what was given.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any, NamedTuple, Self, cast

import httpx2

from fadenstack.client.auth.tokens import AgentTokenProvider, TokenProvider, TokenStore
from fadenstack.client.chat.chat_client import ChatClientSettings, FadenstackChatClient
from fadenstack.client.http.transport import FadenstackTransport
from fadenstack.client.logging import FadenstackLogger
from fadenstack.client.models import ServerFeatures
from fadenstack.client.resources.agent import AgentResource
from fadenstack.client.resources.provenance import ProvenanceResource
from fadenstack.client.tools.tool_modes import ToolMode

if TYPE_CHECKING:
    from types import TracebackType

__all__ = ["FadenstackClient", "FadenstackClientOptions", "ForAgentResult"]

_FIVE_MINUTES = timedelta(minutes=5)


@dataclass(frozen=True, slots=True, kw_only=True)
class FadenstackClientOptions:
    """How a `FadenstackClient` reaches its server, and as whom: what it was made with (`FadenstackClient.options`)."""

    server_url: str | httpx2.URL
    """The Fadenstack server, e.g. `https://ai.example.internal`."""
    api_url: str | httpx2.URL | None = None
    """The backend (sign-in, agent tokens), when it is not at `server_url`."""
    agent: str | None = None
    """The agent this client works for (its slug or id): chat goes to `/v1/agents/{agent}/...`. One agent per client. Without
    one, the client uses the plain `/v1` routes with an API token."""
    credentials: TokenProvider | None = None
    """Where access tokens come from: an API token, or an agent sign-in (`AgentTokenProvider`)."""
    model: str | None = None
    """The model for the plain routes; an agent's model is the agent's, whatever this says."""
    tool_mode: ToolMode = ToolMode.ASK
    """The tool mode sent with each request (`X-Faden-Tool-Mode`) unless a request says otherwise. TypeScript: `toolMode`."""
    gateway_events: bool = True
    """Ask the gateway for its events (`X-Faden-Events: ag-ui`): tool rounds, approvals, notices. TypeScript:
    `gatewayEvents`."""
    allow_insecure_http: bool = False
    """Allow `http://`. Off: agents use TLS. Only for a development server on this machine. TypeScript: `allowInsecureHttp`."""
    transport: httpx2.AsyncBaseTransport | None = None
    """The app's own transport (TypeScript: `fetch`); the client never closes it."""
    timeout: timedelta = _FIVE_MINUTES
    """How long one request may take (default 5 min); for a stream it is the wait for the headers. TypeScript: `timeoutMs`."""
    stream_idle_timeout: timedelta | None = _FIVE_MINUTES
    """How long a streamed answer may send nothing at all before it is given up (default 5 min; None turns it off).
    TypeScript: `streamIdleTimeoutMs` (`Infinity`)."""
    logger: FadenstackLogger | None = None
    """Where the client logs: method, route, status and time of each request, never content or a token."""


class ForAgentResult(NamedTuple):
    """What `FadenstackClient.for_agent` makes: the client, and the sign-in it uses. TypeScript: `{ client, tokens }`."""

    client: FadenstackClient
    tokens: AgentTokenProvider


class FadenstackClient:
    """The connection to a Fadenstack server. With an agent it is that agent's client -- one agent per client -- and `chat`
    calls the agent's endpoint; without one it uses the plain `/v1` routes with an API token. Close it (`aclose`, or `async
    with`) when the app is done: that closes the connections it opened, never a transport the app passed in. .NET:
    `Fadenstack.FadenstackClient`."""

    def __init__(
        self,
        *,
        server_url: str | httpx2.URL,
        api_url: str | httpx2.URL | None = None,
        agent: str | None = None,
        credentials: TokenProvider | None = None,
        model: str | None = None,
        tool_mode: ToolMode = ToolMode.ASK,
        gateway_events: bool = True,
        allow_insecure_http: bool = False,
        transport: httpx2.AsyncBaseTransport | None = None,
        timeout: timedelta = _FIVE_MINUTES,
        stream_idle_timeout: timedelta | None = _FIVE_MINUTES,
        logger: FadenstackLogger | None = None,
    ) -> None:
        self.options = FadenstackClientOptions(
            server_url=server_url,
            api_url=api_url,
            agent=agent,
            credentials=credentials,
            model=model,
            tool_mode=tool_mode,
            gateway_events=gateway_events,
            allow_insecure_http=allow_insecure_http,
            transport=transport,
            timeout=timeout,
            stream_idle_timeout=stream_idle_timeout,
            logger=logger,
        )
        self.transport = FadenstackTransport(
            server_url=server_url,
            api_url=api_url,
            credentials=credentials,
            allow_insecure_http=allow_insecure_http,
            transport=transport,
            timeout=timeout,
            stream_idle_timeout=stream_idle_timeout,
            logger=logger,
        )
        """Authenticated requests, for modules that add their own resources."""
        self.chat = FadenstackChatClient(
            self.transport, ChatClientSettings(tool_mode=tool_mode, gateway_events=gateway_events, agent=agent, model=model)
        )
        """The gateway's chat completions."""
        self.agent: AgentResource | None = AgentResource(self.transport, agent) if agent else None
        """The client's agent (profile, events, approvals); None without an agent."""
        self.provenance = ProvenanceResource(self.transport, agent or None)
        """The server's provenance routes: the anchors that check its signatures, and its detector (the agent's route, with an
        agent)."""

    async def aclose(self) -> None:
        """Closes the connections this client opened (never a transport the app passed in)."""
        await self.transport.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None) -> None:
        await self.aclose()

    async def get_features(self) -> ServerFeatures:
        """The server's edition and features (`GET /v1/features`). TypeScript: `getFeatures`."""
        answer = await self.transport.get(self.transport.gateway("v1/features"))
        fields = cast("dict[str, Any]", answer) if isinstance(answer, dict) else {}
        features = fields.get("features")
        edition = fields.get("edition")
        return ServerFeatures(
            edition=edition if isinstance(edition, str) else "",
            features=[f for f in cast("list[object]", features) if isinstance(f, str)] if isinstance(features, list) else [],
        )

    @staticmethod
    def for_agent(
        *,
        server_url: str | httpx2.URL,
        agent: str,
        store: TokenStore | None = None,
        api_url: str | httpx2.URL | None = None,
        model: str | None = None,
        tool_mode: ToolMode = ToolMode.ASK,
        gateway_events: bool = True,
        allow_insecure_http: bool = False,
        transport: httpx2.AsyncBaseTransport | None = None,
        timeout: timedelta = _FIVE_MINUTES,
        stream_idle_timeout: timedelta | None = _FIVE_MINUTES,
        logger: FadenstackLogger | None = None,
    ) -> ForAgentResult:
        """A client for `agent`, with its sign-in kept in `store` (in memory by default). Sign in once with
        `tokens.sign_in(login_token)`. TypeScript: `forAgent`."""
        tokens = AgentTokenProvider(
            api_url=api_url if api_url is not None else server_url,
            agent=agent,
            store=store,
            transport=transport,
            # The same rule for the sign-in as for the client: a development server over http only where the app allows it.
            allow_insecure_http=allow_insecure_http,
            logger=logger,
        )
        client = FadenstackClient(
            server_url=server_url,
            api_url=api_url,
            agent=agent,
            credentials=tokens,
            model=model,
            tool_mode=tool_mode,
            gateway_events=gateway_events,
            allow_insecure_http=allow_insecure_http,
            transport=transport,
            timeout=timeout,
            stream_idle_timeout=stream_idle_timeout,
            logger=logger,
        )
        return ForAgentResult(client, tokens)
