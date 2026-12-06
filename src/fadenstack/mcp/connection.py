"""One live client of one MCP server over Streamable HTTP, or over the standard input and output of a program this SDK started.
TypeScript: `@fadenstack/mcp` `connection.ts` (the HTTP side). .NET: `McpClientTransport`, `McpHttp` and `McpStart`
(`Fadenstack.Mcp`).

Python adaptations:

- The client is the `mcp` package's (`mcp.client.client.Client`, the optional extra `mcp`), speaking 2026-07-28 (no `initialize`,
  no session) and falling back to 2025-11-25: `mode="auto"`. It uses `httpx2`, as the SDK does. The SDK builds its own
  `httpx2.AsyncClient` around the app's `transport` (never the app's cookies, no timeout of its own, no redirect followed by
  the HTTP library: the `mcp` package follows only a redirect to the same origin that keeps the method) and the person's
  headers; `transport` is TypeScript's `fetch`.
- The `mcp` package hides an HTTP status behind a JSON-RPC error. The transport is wrapped so that the status of the last
  response is known, which is what TypeScript reads from `error.data.status` (`mcp_failure_of` reads it from `status`).
- The package's client is an async context manager whose task group must be left by the task that entered it, so the
  connection runs it in a task of its own and the calls (from any task) go to the client.
- A time limit is the event loop's (`asyncio.timeout`); there is no `signal`: cancelling the task that waits is the stop.
- A program (`McpConnection.open_program`) is started by `start.McpStdioLaunch.connect`, which is the `mcp` package's stdio
  client; leaving the client's context stops the program and what it started (see `start.py`). A failure to start carries no
  text of the program's: only the kind (`McpConnectFailure.PROGRAM_NOT_FOUND`, `NOT_STARTED`, `TIMEOUT`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any, Final, cast

import httpx2
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import Implementation, Tool

from fadenstack.mcp.address_log import install_address_filter, watch_address
from fadenstack.mcp.errors import McpConfigError, McpConfigProblem, McpConnectError, McpConnectFailure
from fadenstack.mcp.hints import McpToolHints
from fadenstack.mcp.start import McpStdioLaunch
from fadenstack.mcp.text import clean_result, clean_schema, fence, first_line, one_line
from mcp import MCPError

__all__ = ["MAX_INDEX_CHARS", "ListedTool", "McpConnection"]

CLIENT_NAME: Final = "fadenstack-agent"
"""The name this client gives the server (`clientInfo`)."""

MAX_INDEX_CHARS: Final = 80
"""The most a server's instructions put in an index line."""

_REQUEST_TIMEOUT: Final = timedelta(seconds=60)
"""How long listing the tools may take (the MCP client's own default for a request)."""
_CONNECTION_CLOSED: Final = -32000


@dataclass(frozen=True, slots=True, kw_only=True)
class ListedTool:
    """A tool a server brought, as the module keeps it."""

    name: str
    """The name the server knows it by."""
    description: str
    input_schema: dict[str, Any]
    """TypeScript: `inputSchema`."""
    hints: McpToolHints


class _ServerAnswered(Exception):  # noqa: N818 - a cause that carries a status, not an error of its own
    """The cause of a failure the server's HTTP status explains. `status` is what `mcp_failure_of` reads."""

    def __init__(self, status: int) -> None:
        super().__init__(f"The server answered with HTTP status {status}.")
        self.status = status


class _Watched(httpx2.AsyncBaseTransport):
    """The app's transport, or the default one, that notes the status of the last response and does not close a transport it
    does not own."""

    def __init__(self, inner: httpx2.AsyncBaseTransport, *, owned: bool) -> None:
        self._inner = inner
        self._owned = owned
        self.status: int | None = None

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.status = None
        response = await self._inner.handle_async_request(request)
        self.status = response.status_code
        return response

    async def aclose(self) -> None:
        if self._owned:
            await self._inner.aclose()


def _leaf(error: BaseException) -> BaseException:
    """The error an `ExceptionGroup` of the client's task groups wraps (the first, as the others are its echoes)."""
    current: BaseException = error
    while True:
        inner = cast("tuple[BaseException, ...]", getattr(current, "exceptions", ())) if _is_group(current) else ()
        if not inner:
            return current
        current = inner[0]


def _is_group(error: BaseException) -> bool:
    return isinstance(error, BaseExceptionGroup)


def _failure_of(error: BaseException, status: int | None) -> tuple[McpConnectFailure, BaseException]:
    """What kind of failure an error of the client is, and what to keep as its cause, without passing on any text (it can carry an
    address). TypeScript: `failureOf`. A status of the last response (the `mcp` package hides it) says more than the error."""
    leaf = _leaf(error)
    if isinstance(leaf, (TimeoutError, httpx2.TimeoutException)):
        return McpConnectFailure.TIMEOUT, leaf
    if status is not None and status >= 400:
        cause = _ServerAnswered(status)
        if status in (401, 403):
            return McpConnectFailure.UNAUTHORIZED, cause
        if status < 500 and status != 429:
            return McpConnectFailure.PROTOCOL, cause
        return McpConnectFailure.UNREACHABLE, cause
    if isinstance(leaf, MCPError) and leaf.code != _CONNECTION_CLOSED:
        return McpConnectFailure.PROTOCOL, leaf
    return McpConnectFailure.UNREACHABLE, leaf


class McpConnection:
    """One live client of one server over Streamable HTTP or over a program's standard input and output. It speaks 2026-07-28
    (no `initialize`, no session) and falls back to 2025-11-25. Capabilities are none: the server is never asked for the model
    (no sampling), no folders (no roots), and cannot ask the person a question (no elicitation)."""

    def __init__(
        self,
        label: str,
        *,
        client: Client,
        runner: asyncio.Task[None],
        stop: asyncio.Event,
        watch: _Watched | None,
        http: httpx2.AsyncClient | None,
        release: Callable[[], None],
    ) -> None:
        self.label: str = label
        self.protocol_version: str | None = client.protocol_version
        """The revision the connection runs on: `2026-07-28`, or `2025-11-25` and older. TypeScript: `protocolVersion`."""
        self.instructions: str | None = first_line(client.instructions, MAX_INDEX_CHARS)
        """The first line of the server's instructions (cleaned, at most 80 characters), or None."""
        self._client = client
        self._runner = runner
        self._stop = stop
        self._watch = watch
        self._http = http
        self._release = release
        self._closed = False

    @staticmethod
    async def open(
        *,
        label: str,
        url: httpx2.URL,
        headers: dict[str, str],
        transport: httpx2.AsyncBaseTransport | None,
        timeout: timedelta,  # noqa: ASYNC109 - the connect limit, as TypeScript's `timeoutMs`
        version: str,
    ) -> McpConnection:
        """Connects and negotiates. Raises `McpConnectError`; its message and fields carry neither the address nor a header.
        `transport` is TypeScript's `fetch`."""
        watch = _Watched(transport if transport is not None else httpx2.AsyncHTTPTransport(), owned=transport is None)
        try:
            http = httpx2.AsyncClient(
                transport=watch,
                headers=headers,
                follow_redirects=False,
                timeout=None,
                cookies=httpx2.Cookies(CookieJar(DefaultCookiePolicy(allowed_domains=[]))),
            )
        except (UnicodeError, ValueError, TypeError):
            http = None  # a header the HTTP library cannot send; the error it raised holds the value, so it is not kept
        if http is None:
            await watch.aclose()
            raise McpConfigError(f"A header of '{label}' cannot be sent.", McpConfigProblem.VALUE_INVALID)
        install_address_filter()
        release = watch_address(url)
        loop = asyncio.get_running_loop()
        ready: asyncio.Future[Client] = loop.create_future()
        ready.add_done_callback(lambda done: done.cancelled() or done.exception())  # an error nobody waits for is not a warning
        stop = asyncio.Event()

        async def run() -> None:
            try:
                async with Client(
                    streamable_http_client(str(url), http_client=http),
                    mode="auto",
                    client_info=Implementation(name=CLIENT_NAME, version=version),
                ) as client:
                    if not ready.done():
                        ready.set_result(client)
                    await stop.wait()
            except asyncio.CancelledError:
                if not ready.done():
                    ready.cancel()
                raise
            except BaseException as error:
                if not ready.done():
                    ready.set_exception(error)

        runner = asyncio.create_task(run(), name=f"mcp-{label}")
        failure: McpConnectError | None = None
        client: Client | None = None
        try:
            async with asyncio.timeout(timeout.total_seconds()):
                client = await ready
        except BaseException as error:
            status = watch.status
            await _end(runner, stop, http, release)
            if isinstance(error, asyncio.CancelledError):
                raise  # the caller stopped it
            reason, cause = _failure_of(error, status)
            failure = McpConnectError(label, reason, cause=cause)
        if failure is not None or client is None:
            # outside the handler: the error that was handled stays out of its context
            raise failure if failure is not None else McpConnectError(label, McpConnectFailure.STOPPED)
        return McpConnection(label, client=client, runner=runner, stop=stop, watch=watch, http=http, release=release)

    @staticmethod
    async def open_program(
        *,
        label: str,
        launch: McpStdioLaunch,
        timeout: timedelta,  # noqa: ASYNC109 - the connect limit, as `open`'s
        version: str,
    ) -> McpConnection:
        """Starts the program and negotiates. Raises `McpConnectError` (`PROGRAM_NOT_FOUND`, `NOT_STARTED`, `TIMEOUT`,
        `STOPPED`); its message and fields carry neither an argument, an environment value nor a path. If the attempt fails or is
        cancelled, the program and what it started are stopped before this returns."""
        loop = asyncio.get_running_loop()
        ready: asyncio.Future[Client] = loop.create_future()
        ready.add_done_callback(lambda done: done.cancelled() or done.exception())
        stop = asyncio.Event()

        async def run() -> None:
            try:
                async with Client(
                    launch.connect(), mode="auto", client_info=Implementation(name=CLIENT_NAME, version=version)
                ) as client:
                    if not ready.done():
                        ready.set_result(client)
                    await stop.wait()
            except asyncio.CancelledError:
                if not ready.done():
                    ready.cancel()
                raise
            except BaseException as error:
                if not ready.done():
                    ready.set_exception(error)

        runner = asyncio.create_task(run(), name=f"mcp-{label}")
        failure: McpConnectError | None = None
        client: Client | None = None
        try:
            async with asyncio.timeout(timeout.total_seconds()):
                client = await ready
        except BaseException as error:
            await _end(runner, stop, None, _nothing)
            if isinstance(error, asyncio.CancelledError):
                raise  # the caller stopped it
            reason = _program_failure_of(error)
            failure = McpConnectError(label, reason, cause=_leaf(error) if reason == McpConnectFailure.TIMEOUT else None)
        if failure is not None or client is None:
            raise failure if failure is not None else McpConnectError(label, McpConnectFailure.STOPPED)
        return McpConnection(label, client=client, runner=runner, stop=stop, watch=None, http=None, release=_nothing)

    @property
    def ended(self) -> bool:
        """Whether the client's task is over (closed here, or ended by itself)."""
        return self._closed or self._runner.done()

    async def list_tools(self) -> list[ListedTool]:
        """The server's tools, from one `tools/list` request, as TypeScript's single `listTools` call is. Raises
        `McpConnectError` when the server stopped answering."""
        failure: McpConnectError | None = None
        try:
            async with asyncio.timeout(_REQUEST_TIMEOUT.total_seconds()):
                page = await self._client.list_tools()
            return [_listed(t) for t in page.tools]
        except Exception as error:
            if self._watch is None:
                failure = McpConnectError(self.label, _program_failure_of(error), cause=None)
            else:
                reason, cause = _failure_of(error, self._watch.status)
                failure = McpConnectError(self.label, reason, cause=cause)
        raise failure  # outside the handler: the error that was handled stays out of its context

    async def call(self, tool: str, args: dict[str, Any], *, timeout: timedelta) -> str:  # noqa: ASYNC109 - the call's limit
        """Calls a tool; the result as text for the model, fenced as untrusted data. A server's error is text too
        ("Error: ..."). Cancelling the task that waits stops the call."""
        try:
            async with asyncio.timeout(timeout.total_seconds()):
                result = await self._client.call_tool(tool, args)
        except TimeoutError:
            seconds = math.ceil(timeout.total_seconds())
            name = one_line(self.label, 40)
            return f"Error: the MCP server {name} did not answer within {seconds} seconds; the call was cancelled."
        except Exception as error:
            leaf = _leaf(error)
            status = self._watch.status if self._watch is not None else None
            if isinstance(leaf, MCPError) and leaf.code != _CONNECTION_CLOSED and not (status is not None and status >= 400):
                return fence(self.label, tool, f"Error: {one_line(leaf.message, 300)}")  # the server's own answer
            return f"Error: the MCP server {one_line(self.label, 40)} stopped answering."
        return fence(self.label, tool, _describe(result.content, result.structured_content, result.is_error))

    async def close(self) -> None:
        """Ends the session (an HTTP DELETE where the server keeps one) and releases the client. Never raises."""
        if self._closed:
            return
        self._closed = True
        await _end(self._runner, self._stop, self._http, self._release)


def _nothing() -> None:
    """The release of a connection that watches no address."""


def _program_failure_of(error: BaseException) -> McpConnectFailure:
    """What kind of failure an error of starting a program is, without passing on any text (it can carry a path)."""
    leaf = _leaf(error)
    if isinstance(leaf, (TimeoutError, httpx2.TimeoutException)):
        return McpConnectFailure.TIMEOUT
    if isinstance(leaf, FileNotFoundError):
        return McpConnectFailure.PROGRAM_NOT_FOUND
    return McpConnectFailure.NOT_STARTED


async def _end(
    runner: asyncio.Task[None], stop: asyncio.Event, http: httpx2.AsyncClient | None, release: Callable[[], None]
) -> None:
    """Lets the client's task leave its context (which ends the session), and closes the HTTP client. Never raises; but when the
    task that waits is cancelled, the cleanup is done first and the cancellation is passed on."""
    release()
    stop.set()
    try:
        with contextlib.suppress(Exception):  # the runner's own error, or the 5 seconds: the task is stopped below
            async with asyncio.timeout(5):
                await asyncio.shield(runner)
    finally:
        try:
            if not runner.done():
                runner.cancel()
                await asyncio.wait({runner})  # not `await runner`: that could swallow the caller's own cancellation
        finally:
            with contextlib.suppress(Exception):
                if http is not None:
                    await http.aclose()


def _listed(tool: Tool) -> ListedTool:
    annotations = tool.annotations
    title = annotations.title if annotations is not None and isinstance(annotations.title, str) else tool.title
    hints = McpToolHints(
        title=one_line(title, 120) if isinstance(title, str) else None,
        read_only_hint=annotations.read_only_hint if annotations is not None else None,
        destructive_hint=annotations.destructive_hint if annotations is not None else None,
        idempotent_hint=annotations.idempotent_hint if annotations is not None else None,
        open_world_hint=annotations.open_world_hint if annotations is not None else None,
    )
    description = clean_result(tool.description or "").strip()
    return ListedTool(
        name=tool.name,
        description=description if len(description) <= 1024 else description[:1023] + "\u2026",
        # The parameters' words too, not only the tool's.
        input_schema=cast("dict[str, Any]", clean_schema(tool.input_schema or {"type": "object", "properties": {}})),
        hints=hints,
    )


def _describe(content: list[Any], structured: object | None, is_error: bool) -> str:
    """A result's text for the model: text parts, an embedded text resource, a note for what is left out, the structured
    content when that is all there is."""
    parts: list[str] = []
    for block in content:
        kind = getattr(block, "type", None)
        if kind == "text":
            parts.append(str(getattr(block, "text", None) or ""))
        elif kind == "image":
            parts.append("[A picture from the server was left out.]")
        elif kind == "audio":
            parts.append("[Audio from the server was left out.]")
        elif kind == "resource":
            text = getattr(getattr(block, "resource", None), "text", None)
            parts.append(text if isinstance(text, str) else "[A file from the server was left out.]")
        elif kind == "resource_link":
            parts.append(
                f"[A link from the server: {one_line(str(getattr(block, 'name', None) or getattr(block, 'uri', '')), 200)}]"
            )
        else:
            parts.append("[Content of a kind this app does not read was left out.]")
    if not parts and structured is not None:
        parts.append(json.dumps(structured, separators=(",", ":"), ensure_ascii=False))
    text = "\n".join(parts)
    return f"Error: {text}" if is_error else text
