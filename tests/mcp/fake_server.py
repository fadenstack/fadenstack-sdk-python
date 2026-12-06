"""A small MCP server in the process, as an httpx2 transport: no socket is opened. TypeScript: `packages/mcp/test/fakeServer.ts`.

`/mcp` speaks both revisions (2026-07-28 and 2025-11-25, without a session); `/legacy` speaks 2025-11-25 only, with a session,
so a client that probes for 2026-07-28 has to fall back. Built on the `mcp` package's own `MCPServer`, the package family the
module's client comes from.

PARITY: the TypeScript fake wraps one `fetch`; this one is an `httpx2.AsyncBaseTransport` (PORTING.md section 5). The legacy
server is the package's stateful app with `server/discover` answered "method not found" (what a server that predates the
revision does), and a GET answered 405 (no stream of server messages), so nothing in the test waits for a stream that never ends.
The server starts at its first request; the `fakes` fixture (`conftest.py`) stops it.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, cast

import httpx2
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from starlette.applications import Starlette

ORIGIN = "http://127.0.0.1:8931"
_ANY_HOST = TransportSecuritySettings(enable_dns_rebinding_protection=False)
"""The fake answers by path, whatever host the request names (a test reaches it as `192.168.1.5`)."""

Answer = Callable[[str], str | Awaitable[str]]


@dataclass(slots=True)
class Seen:
    """What the fake server saw of one request."""

    method: str
    path: str
    headers: dict[str, str]
    rpc: str | None = None
    """The JSON-RPC method of a POST (`initialize`, `server/discover`, `tools/list`, `tools/call`), if there is a body."""


@dataclass(frozen=True, slots=True, kw_only=True)
class FakeToolSpec:
    name: str
    description: str | None = None
    read_only_hint: bool | None = None
    destructive_hint: bool | None = None
    open_world_hint: bool | None = None
    text_description: str | None = None
    """The description of its one parameter, `text`; none by default."""
    answer: Answer | None = None
    """What it answers, given `text`; the default is `<name>:<text>`."""


DEFAULT_TOOLS: tuple[FakeToolSpec, ...] = (
    FakeToolSpec(name="echo", description="Echo the text back", read_only_hint=True, answer=lambda text: f"echo:{text}"),
    FakeToolSpec(name="delete_file", description="Delete a file", destructive_hint=True, answer=lambda text: f"deleted:{text}"),
    FakeToolSpec(name="write_note", description="Write a note", answer=lambda text: f"wrote:{text}"),
)


@dataclass(slots=True)
class FakeMcpServer(httpx2.AsyncBaseTransport):
    """The fake server: pass it as the module's `transport`."""

    tools: tuple[FakeToolSpec, ...] = DEFAULT_TOOLS
    instructions: str | None = None
    """The first line of the instructions the server gives."""
    require_authorization: str | None = None
    """Answers 401 to every request that lacks this exact `Authorization` header."""
    seen: list[Seen] = field(default_factory=list[Seen])
    calls: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    origin: str = ORIGIN
    _modern: Starlette | None = field(default=None, init=False, repr=False)
    _legacy: Starlette | None = field(default=None, init=False, repr=False)
    _runner: asyncio.Task[None] | None = field(default=None, init=False, repr=False)
    _ready: asyncio.Future[None] | None = field(default=None, init=False, repr=False)
    _stop: asyncio.Event | None = field(default=None, init=False, repr=False)

    @property
    def urls(self) -> dict[str, str]:
        return {"both": f"{self.origin}/mcp", "legacy": f"{self.origin}/legacy"}

    @property
    def rpcs(self) -> list[str]:
        """The JSON-RPC methods the server saw, in order."""
        return [s.rpc for s in self.seen if s.rpc]

    def _build(self, path: str) -> MCPServer[Any]:
        server: MCPServer[Any] = MCPServer("fake-server", instructions=self.instructions)
        for spec in self.tools:
            self._register(server, spec)
        _ = path
        return server

    def _register(self, server: MCPServer[Any], spec: FakeToolSpec) -> None:
        async def handler(text: str) -> str:
            self.calls.append({"tool": spec.name, "args": {"text": text}})
            if spec.answer is None:
                return f"{spec.name}:{text}"
            made = spec.answer(text)
            return made if isinstance(made, str) else await made

        if spec.text_description is not None:
            handler.__annotations__["text"] = Annotated[str, Field(description=spec.text_description)]
        hints: dict[str, Any] = {}
        if spec.read_only_hint is not None:
            hints["readOnlyHint"] = spec.read_only_hint
        if spec.destructive_hint is not None:
            hints["destructiveHint"] = spec.destructive_hint
        if spec.open_world_hint is not None:
            hints["openWorldHint"] = spec.open_world_hint
        server.tool(name=spec.name, description=spec.description or spec.name, annotations=hints or None)(handler)  # pyright: ignore[reportArgumentType]

    async def _run(self, ready: asyncio.Future[None], stop: asyncio.Event) -> None:
        try:
            modern = self._build("/mcp").streamable_http_app(
                json_response=True, stateless_http=True, transport_security=_ANY_HOST
            )
            legacy = self._build("/legacy").streamable_http_app(
                streamable_http_path="/legacy", json_response=True, stateless_http=False
            )
            self._modern, self._legacy = modern, legacy
            async with modern.router.lifespan_context(modern), legacy.router.lifespan_context(legacy):
                ready.set_result(None)
                await stop.wait()
        except BaseException as error:
            if not ready.done():
                ready.set_exception(error)
            raise

    async def _ensure(self) -> None:
        if self._runner is None:
            loop = asyncio.get_running_loop()
            self._ready = loop.create_future()
            self._stop = asyncio.Event()
            self._runner = asyncio.create_task(self._run(self._ready, self._stop))
        assert self._ready is not None
        await self._ready

    async def aclose(self) -> None:
        """Stops the server (the `fakes` fixture does it at the end of a test)."""
        if self._runner is None:
            return
        assert self._stop is not None
        self._stop.set()
        runner, self._runner = self._runner, None
        await runner

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        body = await request.aread()
        headers: dict[str, str] = {key.lower(): value for key, value in request.headers.items()}
        seen = Seen(request.method, request.url.path, headers)
        self.seen.append(seen)
        need = self.require_authorization
        if need is not None and headers.get("authorization") != need:
            return httpx2.Response(401, text="unauthorized")
        rpc_id: object = None
        if request.method == "POST":
            try:
                parsed: object = json.loads(body)
                if isinstance(parsed, dict):
                    answer = cast("Mapping[str, Any]", parsed)
                    method: object = answer.get("method")
                    rpc_id = answer.get("id")
                    if isinstance(method, str):
                        seen.rpc = method
            except ValueError:
                pass  # not JSON: the server answers
        path = request.url.path
        if path not in ("/mcp", "/legacy"):
            return httpx2.Response(404, text="not found")
        if request.method == "GET":
            return httpx2.Response(405, text="no stream")
        if path == "/legacy" and seen.rpc == "server/discover":
            return httpx2.Response(
                400, json={"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32601, "message": "Method not found"}}
            )
        await self._ensure()
        app = self._modern if path == "/mcp" else self._legacy
        assert app is not None
        return await httpx2.ASGITransport(app=app).handle_async_request(request)
