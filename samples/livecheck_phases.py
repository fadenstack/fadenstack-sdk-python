"""LiveCheck in phases: drives the Python SDK against a running Fadenstack server and says, check by check, what works. The
Python counterpart of the .NET SDK's `Fadenstack.Samples.LiveCheck` (`Program.cs` and `DocumentTools.cs`), with the same 32 checks
under the same names. (`livecheck.py` is the counterpart of the TypeScript SDK's check; this file is the long one.)

    uv run python samples/livecheck_phases.py --server https://ai.example.internal --ca ca.crt --agent sdk-livecheck \\
        --checks signin,chat,...

The user signs in with `FADEN_USER_EMAIL` and `FADEN_USER_PASSWORD` (a plain user the agent is granted to); a password never goes
on the command line. Checks run in the order given. The steps on the server between phases (publish, grants, tool rules) are the
caller's: each phase is a process of its own, and they share `--data`, where the sign-in (`tokens`), the sessions (`sessions`),
the approvals (`approvals`) and the record of tool calls (`audit`) are kept, so a later phase finds what an earlier one left.
Exit code: the number of failed checks. Results also go to `<data>/results-<phase>.json`.

Options (each may also come from the environment where one is named):

    --server URL       the server (or FADEN_SERVER)
    --ca FILE          a PEM file: the one certificate authority to trust, for a server with a private one (or FADEN_CA)
    --agent SLUG       the agent's slug (or FADEN_AGENT; default sdk-livecheck)
    --checks A,B,C     the checks to run, in order (default signin,profile,chat)
    --phase NAME       the name of this run in the output and in results-<phase>.json (default run)
    --data FOLDER      where everything is kept (default <temporary folder>/faden-livecheck)
    --mcp "COMMAND"    the local MCP server's command line (default: the time server, pinned, under uvx)
    --no-thinking      asks Qwen-style models to answer without thinking first
    --expect-model ID  the check `profile` also expects this model

The checks: denied-before-grant, signin, profile, chat, host-read, ask-deny, ask-approve-session, mode-read-only, mode-auto,
mode-off, gateway-tool, sessions, contract-enforced, plain-route-refused, local-mcp-skipped, local-mcp-allowed, tool-rule-deny,
gateway-approval, held-arguments, profile-v2, refresh, refresh-reuse, revoked, report, reasoning, raw-rule-deny, raw-force-time,
gateway-decline, images-off, agent-off, agent-on, audit-hash.

Nothing is written outside `--data`: the SDK's own default folders (the person's `%LOCALAPPDATA%\\Fadenstack` on Windows) are
never used, because every store the agent would otherwise open there is given a folder under `--data`.

The two checks that look for plain text in the files (`signin`, `sessions`) expect the encrypted stores of Windows (DPAPI); on
macOS and Linux the SDK keeps those files readable by their owner only, without encryption, and the checks say so.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import platform
import ssl
import sys
import tempfile
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Final
from urllib.parse import quote, urlsplit

import httpx2

from fadenstack.agents import (
    ARGUMENTS_SHA256_FEATURE,
    AgentResult,
    AgentTool,
    ApprovalDecision,
    ApprovalRequest,
    AuditExportFormat,
    ChatSession,
    FadenstackAgent,
    FileApprovalStore,
    FileAuditLog,
    FileSessionStore,
    StageOrder,
    ToolOutcome,
    define_tool,
)
from fadenstack.agents.events import (
    ApprovalDecided,
    ApprovalRequested,
    GatewayEvent,
    NoticeRaised,
    ReasoningDelta,
    TextDelta,
    ToolCallCompleted,
    ToolCallStarted,
    TurnCompleted,
)
from fadenstack.client import (
    AgentResource,
    AgentTokenProvider,
    ChatMessage,
    ChatOptions,
    ChatOutcome,
    ChatStreamer,
    ChatUpdate,
    FadenstackApiError,
    FadenstackClient,
    FadenstackPermissionError,
    FadenstackSignInRequiredError,
    GovernanceNotice,
    JsonSchema,
    TokenSet,
    ToolClass,
    ToolMode,
    event_kind,
    login_with_password,
)
from fadenstack.client.auth import FileTokenStore
from fadenstack.client.chat import NamedToolChoice, ToolMessage
from fadenstack.mcp import McpModule, McpServerState, McpServerStatus, MemoryMcpServerStore

MODEL: Final = "sdk-livecheck"
DEFAULT_MCP: Final = "uvx mcp-server-time==2026.10.10 --local-timezone Europe/Berlin"
"""Pinned: 2026.10.10 is the newest build whose handshake with the SDK's MCP client is 2025-11-25 (later ones move to 2026-07-28);
unpinned, uvx took whatever was newest that day."""
CHAT_PROMPT: Final = "Answer in one short sentence: what is a table of contents used for?"
READ_PROMPT: Final = "Use the read_page tool to read page 3, then tell me which table is on it."
TIME_PROMPT: Final = "Use the current_time tool to find out the server's current time and tell me the hour."
USAGE_ERROR: Final = 64
"""The exit code for a start that lacks what it needs (.NET stops with an unhandled exception there). It is no count of checks."""

Check = Callable[[], Awaitable[str]]


class CheckFailed(Exception):  # noqa: N818 -- the .NET name
    """A check's own verdict: it failed, and the message says why."""


def expect(condition: bool, failure: str) -> None:
    """A check's assertion: `CheckFailed` with `failure` when `condition` does not hold. .NET: `Expect`."""
    if not condition:
        raise CheckFailed(failure)


def short(text: str, limit: int = 120) -> str:
    """One line of at most `limit` characters, cut with an ellipsis. .NET: `Short`."""
    flat = text.replace("\n", " ").replace("\r", " ").strip()
    return flat if len(flat) <= limit else flat[:limit] + "…"


def number_text(value: float | None) -> str:
    """A profile version as .NET prints its integer: `3`, not `3.0`; `?` where the server sent none."""
    if value is None:
        return "?"
    return str(int(value)) if float(value).is_integer() else str(value)


def outcome_text(result: AgentResult | None) -> str:
    """The turn's outcome as the wire writes it (`completed`); empty without a result, as .NET prints a null.

    PARITY: .NET prints the enum's name (`Completed`, `AgentDisabled`); the Python enum's value is the wire's word.
    """
    return result.outcome.value if result is not None else ""


# ---- the host tools and the approvals (.NET: DocumentTools.cs) -----------------------------------


def page_of(args: dict[str, object], default: int | None = None) -> int:
    """The `page` argument as a whole number; the model may send `3.0`."""
    value = args.get("page", default)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("'page' must be a whole number")
    return int(value)


class DocumentTools:
    """Host tools as a Viewer add-in would offer them; every call is recorded, so a check can see what ran. .NET:
    `DocumentTools`.

    PARITY: .NET reads the tools off the methods' attributes; here each is a `define_tool` over a method, with the same name,
    class and description.
    """

    def __init__(self) -> None:
        self._calls: list[str] = []

    @property
    def calls(self) -> list[str]:
        """What ran, in order: `read_page:3`, `add_comment:2`..."""
        return list(self._calls)

    def clear(self) -> None:
        self._calls.clear()

    def tools(self) -> list[AgentTool]:
        page = JsonSchema(type="integer", description="Page number")
        text = JsonSchema(type="string", description="The comment's text")
        return [
            define_tool(
                name="read_page",
                tool_class=ToolClass.READ,
                description="Reads a page of the open document and returns what is on it.",
                parameters=JsonSchema(type="object", properties={"page": page}),
                run=self._read_page,
            ),
            define_tool(
                name="add_comment",
                tool_class=ToolClass.WRITE,
                description="Adds a comment to a page of the document.",
                parameters=JsonSchema(type="object", properties={"page": page, "text": text}, required=["page", "text"]),
                run=self._add_comment,
            ),
            define_tool(
                name="delete_page",
                tool_class=ToolClass.DESTRUCTIVE,
                description="Deletes a page from the document.",
                parameters=JsonSchema(type="object", properties={"page": page}, required=["page"]),
                run=self._delete_page,
            ),
            # Not in the agent's host tool contract: the SDK must drop it at start.
            define_tool(
                name="stamp_page",
                tool_class=ToolClass.READ,
                description="Stamps the drawing with today's date.",
                parameters=JsonSchema(type="object", properties={}),
                run=self._stamp_page,
            ),
        ]

    def _record(self, call: str, result: str) -> str:
        self._calls.append(call)
        return result

    def _read_page(self, args: dict[str, object], _context: object) -> str:
        page = page_of(args, 1)
        return self._record(f"read_page:{page}", f"Page {page}: section {page}.1, table T{page}1, figure F{page}0{page}.")

    def _add_comment(self, args: dict[str, object], _context: object) -> str:
        page = page_of(args)
        return self._record(f"add_comment:{page}", f"Comment '{args.get('text', '')}' added to page {page}.")

    def _delete_page(self, args: dict[str, object], _context: object) -> str:
        page = page_of(args)
        return self._record(f"delete_page:{page}", f"Page {page} deleted.")

    def _stamp_page(self, _args: dict[str, object], _context: object) -> str:
        return self._record("stamp_page", f"Stamped {datetime.now().astimezone():%Y-%m-%d}.")


def deny_scripted(_request: ApprovalRequest) -> ApprovalDecision:
    return ApprovalDecision.deny("scripted: deny")


class ScriptedApprovals:
    """Approvals decided by the check that runs, and every request remembered. .NET: `ScriptedApprovals`."""

    def __init__(self) -> None:
        self._asked: list[ApprovalRequest] = []
        self.decide: Callable[[ApprovalRequest], ApprovalDecision] = deny_scripted

    @property
    def asked(self) -> list[ApprovalRequest]:
        return list(self._asked)

    def clear(self) -> None:
        self._asked.clear()

    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        self._asked.append(request)
        return self.decide(request)


def names_of(asked: Sequence[ApprovalRequest]) -> str:
    return ",".join(a.tool_name for a in asked)


# ---- stages that change a request (.NET: NoThinking, ForceToolOnce) ------------------------------


class NoThinking:
    """Asks Qwen-style models to answer without thinking first (`chat_template_kwargs.enable_thinking`): the gateway passes the
    field through. .NET: `NoThinking`, a `DelegatingChatClient`; here a chat stage around a `ChatStreamer`."""

    def __init__(self, inner: ChatStreamer) -> None:
        self._inner = inner

    def stream(self, messages: Sequence[ChatMessage], options: ChatOptions | None = None) -> AsyncIterator[ChatUpdate]:
        chosen = options if options is not None else ChatOptions()
        extra: dict[str, object] = {**(chosen.extra or {}), "chat_template_kwargs": {"enable_thinking": False}}
        return self._inner.stream(messages, replace(chosen, extra=extra))


class ForceToolOnce:
    """Names one tool in the first request only, as a host would to force a lookup. .NET: `ForceToolOnce`."""

    def __init__(self, inner: ChatStreamer, tool: str) -> None:
        self._inner = inner
        self._tool = tool
        self._calls = 0

    def stream(self, messages: Sequence[ChatMessage], options: ChatOptions | None = None) -> AsyncIterator[ChatUpdate]:
        self._calls += 1
        chosen = options
        if self._calls == 1:
            chosen = replace(options if options is not None else ChatOptions(), tool_choice=NamedToolChoice(self._tool))
        return self._inner.stream(messages, chosen)


# ---- what a check records ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CheckResult:
    """One line of `results-<phase>.json`: the fields of .NET's record `CheckResult(Name, Passed, Detail, Seconds)`, which
    System.Text.Json writes under these (capitalised) names."""

    name: str
    passed: bool
    detail: str
    seconds: float


@dataclass(slots=True)
class TurnLog:
    """What one turn showed. .NET: `TurnLog`."""

    parts: list[str] = field(default_factory=list[str])
    deltas: int = 0
    reasoning_chars: int = 0
    first_delta_ms: int | None = None
    started: list[ToolCallStarted] = field(default_factory=list[ToolCallStarted])
    completed: list[ToolCallCompleted] = field(default_factory=list[ToolCallCompleted])
    notices: list[GovernanceNotice] = field(default_factory=list[GovernanceNotice])
    gateway: list[str] = field(default_factory=list[str])
    result: AgentResult | None = None

    @property
    def text(self) -> str:
        return "".join(self.parts)


class RecordingTokenStore:
    """The SDK's token store, with every token set it saved remembered (for the refresh-reuse check). .NET:
    `RecordingTokenStore`."""

    def __init__(self, inner: FileTokenStore) -> None:
        self._inner = inner
        self.history: list[TokenSet] = []
        self.latest: TokenSet | None = None
        """The token set in use: the last one saved or loaded."""

    async def load(self, key: str) -> TokenSet | None:
        loaded = await self._inner.load(key)
        if self.latest is None:
            self.latest = loaded
        return loaded

    async def save(self, key: str, tokens: TokenSet) -> None:
        self.history.append(tokens)
        self.latest = tokens
        await self._inner.save(key, tokens)

    async def delete(self, key: str) -> None:
        self.latest = None
        await self._inner.delete(key)


# ---- the results file, as System.Text.Json writes it ---------------------------------------------

_ESCAPED: Final = frozenset("\"<>&'+`")
_SHORT_ESCAPES: Final = {"\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t", "\b": "\\b", "\f": "\\f"}


def json_string(text: str) -> str:
    """A JSON string as System.Text.Json's default encoder writes it: ASCII only, upper-case hex, and `"`, `<`, `>`, `&`, `'`, `+`
    and the backtick escaped as well."""
    parts = ['"']
    for character in text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace"):
        code = ord(character)
        if character in _SHORT_ESCAPES:
            parts.append(_SHORT_ESCAPES[character])
        elif code < 0x20 or code >= 0x7F or character in _ESCAPED:
            if code > 0xFFFF:
                code -= 0x10000
                parts.append(f"\\u{0xD800 + (code >> 10):04X}\\u{0xDC00 + (code & 0x3FF):04X}")
            else:
                parts.append(f"\\u{code:04X}")
        else:
            parts.append(character)
    parts.append('"')
    return "".join(parts)


def json_seconds(value: float) -> str:
    """A double as System.Text.Json writes it: `3` for 3.0, `1.2` for 1.2."""
    return str(int(value)) if value == int(value) else repr(value)


def results_json(results: Sequence[CheckResult]) -> str:
    """The results as `JsonSerializer.Serialize(results, new JsonSerializerOptions { WriteIndented = true })` writes them: an
    array of objects with the properties `Name`, `Passed`, `Detail` and `Seconds`, two spaces of indent.

    PARITY: lines end with LF here; .NET writes the platform's line ending (CR LF on Windows). JSON does not care.
    """
    if not results:
        return "[]"
    objects = [
        "  {\n"
        f'    "Name": {json_string(r.name)},\n'
        f'    "Passed": {"true" if r.passed else "false"},\n'
        f'    "Detail": {json_string(r.detail)},\n'
        f'    "Seconds": {json_seconds(r.seconds)}\n'
        "  }"
        for r in results
    ]
    return "[\n" + ",\n".join(objects) + "\n]"


def write_text(path: str, text: str) -> None:
    with open(path, "wb") as stream:
        stream.write(text.encode("utf-8"))


def read_bytes(path: str) -> bytes:
    with open(path, "rb") as stream:
        return stream.read()


def token_files(folder: str) -> list[str]:
    """The sign-in files of a store folder (the lock files beside them are not sign-ins)."""
    return sorted(os.path.join(folder, name) for name in os.listdir(folder) if name.endswith(".token"))


def all_files(folder: str) -> list[str]:
    """Every file below `folder`, `Directory.GetFiles(folder, "*", SearchOption.AllDirectories)`."""
    return [os.path.join(root, name) for root, _folders, names in os.walk(folder) for name in names]


def contains_text(path: str, needle: str) -> bool:
    return needle.encode("utf-8") in read_bytes(path)


# ---- the live check ------------------------------------------------------------------------------


class LiveCheck:
    """Runs the named checks against one server and agent. .NET: `LiveCheck`."""

    def __init__(
        self,
        *,
        server: str,
        ca: str | None,
        slug: str,
        email: str,
        password: str,
        data: str,
        mcp_command: str,
        thinking: bool,
        expect_model: str | None,
    ) -> None:
        self._server = server if server.endswith("/") else server + "/"
        self._slug = slug
        self._email = email
        self._password = password
        self._data = data
        self._mcp_command = mcp_command
        self._thinking = thinking
        self._expect_model = expect_model
        # PARITY: .NET's `TrustedCaCertificate` is the client's own option; the Python client has none, so the one authority is
        # a TLS context that is given to every transport this check makes (`transport=` of the client and the sign-in, and the
        # raw calls). Only this authority is trusted then, as in .NET.
        self._tls = ssl.create_default_context(cafile=ca) if ca is not None else None
        # PARITY: the SDK takes plain http to this machine only when it is told so (a check against a local server).
        self._loopback = (urlsplit(server).hostname or "") in ("localhost", "127.0.0.1", "::1")
        self._tools = DocumentTools()
        self._approvals = ScriptedApprovals()
        os.makedirs(data, exist_ok=True)
        self._token_folder = os.path.join(data, "tokens")
        self._file_tokens = FileTokenStore(self._token_folder)
        self._token_store = RecordingTokenStore(self._file_tokens)
        self._session_folder = os.path.join(data, "sessions")
        self._sessions = FileSessionStore(self._session_folder)
        self._results: list[CheckResult] = []
        self._transport: httpx2.AsyncHTTPTransport | None = None
        self._client: FadenstackClient | None = None
        self._tokens: AgentTokenProvider | None = None

    # -- the client and its sign-in: made on first use, as .NET's `Client` and `Tokens` --

    def _shared_transport(self) -> httpx2.AsyncHTTPTransport | None:
        """The transport of the client, the sign-in and the login: the private authority, or None for the system's."""
        if self._tls is None:
            return None
        if self._transport is None:
            self._transport = httpx2.AsyncHTTPTransport(verify=self._tls)
        return self._transport

    @property
    def client(self) -> FadenstackClient:
        if self._client is None:
            transport = self._shared_transport()
            # PARITY: built by hand instead of `FadenstackClient.for_agent`, which takes no `locks`: .NET's `ForAgent` renews
            # the sign-in under the file store's lock, so two processes of one `--data` never renew it together.
            self._tokens = AgentTokenProvider(
                api_url=self._server,
                agent=self._slug,
                store=self._token_store,
                transport=transport,
                allow_insecure_http=self._loopback,
                locks=self._file_tokens,
            )
            self._client = FadenstackClient(
                server_url=self._server,
                agent=self._slug,
                credentials=self._tokens,
                transport=transport,
                allow_insecure_http=self._loopback,
            )
        return self._client

    @property
    def tokens(self) -> AgentTokenProvider:
        _ = self.client
        if self._tokens is None:
            raise RuntimeError("The client has no sign-in.")
        return self._tokens

    @property
    def agent_api(self) -> AgentResource:
        api = self.client.agent
        if api is None:
            raise RuntimeError("The client has no agent.")
        return api

    async def run(self, names: Sequence[str], phase: str) -> int:
        checks: dict[str, Check] = {
            "denied-before-grant": self.denied_before_grant,
            "signin": self.sign_in,
            "profile": self.profile,
            "chat": self.chat,
            "host-read": self.host_read,
            "ask-deny": self.ask_deny,
            "ask-approve-session": self.ask_approve_for_session,
            "mode-read-only": self.mode_read_only,
            "mode-auto": self.mode_auto,
            "mode-off": self.mode_off,
            "gateway-tool": self.gateway_tool,
            "sessions": self.sessions,
            "contract-enforced": self.contract_enforced,
            "plain-route-refused": self.plain_route_refused,
            "local-mcp-skipped": self.local_mcp_skipped,
            "local-mcp-allowed": self.local_mcp_allowed,
            "tool-rule-deny": self.tool_rule_deny,
            "gateway-approval": self.gateway_approval,
            "held-arguments": self.held_arguments,
            "profile-v2": self.profile_v2,
            "refresh": self.refresh,
            "refresh-reuse": self.refresh_reuse,
            "revoked": self.revoked,
            "report": self.report,
            "reasoning": self.reasoning,
            "raw-rule-deny": self.raw_rule_deny,
            "raw-force-time": self.raw_force_time,
            "gateway-decline": self.gateway_decline,
            "images-off": self.images_off,
            "agent-off": self.agent_off,
            "agent-on": self.agent_on,
            "audit-hash": self.audit_hash,
        }
        print(f"LiveCheck {phase}: {self._server.rstrip('/')} agent {self._slug} as {self._email}")
        for name in names:
            check = checks.get(name.lower())  # the names are not case sensitive, as .NET's dictionary is not
            if check is None:
                self.record(name, False, "no such check", 0.0)
                continue
            started = time.monotonic()
            try:
                detail = await check()
            except CheckFailed as error:
                self.record(name, False, str(error), time.monotonic() - started)
            except Exception as error:  # a check reports what broke, whatever it was, and the next one runs
                self.record(name, False, f"{type(error).__name__}: {error}", time.monotonic() - started)
            else:
                self.record(name, True, detail, time.monotonic() - started)
        failed = sum(1 for r in self._results if not r.passed)
        print(f"\n{len(self._results) - failed}/{len(self._results)} passed ({phase}).")
        await asyncio.to_thread(write_text, os.path.join(self._data, f"results-{phase}.json"), results_json(self._results))
        await self.close()
        return failed

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
        if self._transport is not None:
            await self._transport.aclose()

    def record(self, name: str, passed: bool, detail: str, elapsed: float) -> None:
        self._results.append(CheckResult(name, passed, detail, round(elapsed, 1)))
        print(f"{'PASS' if passed else 'FAIL'} {name} ({elapsed:.1f} s): {detail}")

    # -- sign-in --

    async def denied_before_grant(self) -> str:
        login = await self.login()
        try:
            await self.tokens.sign_in(login, "LiveCheck (should be refused)")
        except FadenstackApiError as error:
            if error.status not in (403, 404):
                raise
            return f'refused: {error.status} {error.code or ""} "{error.message}"'
        raise CheckFailed("a user without a grant could sign in to an unpublished agent")

    async def sign_in(self) -> str:
        await self.tokens.sign_out()
        device = await self.tokens.sign_in(await self.login(), f"LiveCheck on {platform.node()}")
        expect(await self.tokens.is_signed_in(), "not signed in after SignInAsync")
        stored = token_files(self._token_folder)
        expect(len(stored) > 0, "no token file written")
        raw = read_bytes(stored[0])
        expect(device.refresh_token.encode("utf-8") not in raw, "the refresh token is stored in plain text")
        lifetime = device.access_expires_at - datetime.now(UTC)
        return f"device {device.device_id}, access token for {lifetime.total_seconds() / 60:.0f} min, token file protected"

    async def refresh(self) -> str:
        # PARITY: a fresh process has not read the sign-in yet (.NET's provider loads it when asked to invalidate a token);
        # here it is read first, without renewing it.
        await self.tokens.get_signed_in_user()
        before = self._token_store.latest
        if before is None:
            raise CheckFailed("not signed in")
        await self.tokens.invalidate(before.access_token)
        profile = await self.agent_api.get_profile()
        after = self._token_store.latest
        if after is None:
            raise CheckFailed("signed out by the refresh")
        expect(after.access_token != before.access_token, "the access token was not renewed")
        expect(after.refresh_token != before.refresh_token, "the refresh token was not rotated")
        return (
            f"renewed and rotated, same device {after.device_id == before.device_id}, "
            f"profile v{number_text(profile.version)} read"
        )

    async def refresh_reuse(self) -> str:
        # The refresh token from before the last rotation, used again: the server must sign the device out.
        history = self._token_store.history
        if len(history) < 2:
            raise CheckFailed("run refresh first")
        old = history[-2]
        async with self.http() as http:
            response = await http.post(
                self.api("api/agent-tokens/refresh"),
                headers={"content-type": "application/json"},
                content=json.dumps({"refresh_token": old.refresh_token}),
            )
        expect(response.status_code == 401, f"reusing a rotated refresh token gave {response.status_code}")
        current = self._token_store.latest
        if current is None:
            raise CheckFailed("token store empty")
        await self.tokens.invalidate(current.access_token)
        try:
            await self.agent_api.get_profile()
            raise CheckFailed("the current refresh token still works after the old one was replayed")
        except FadenstackSignInRequiredError as error:
            again = await self.tokens.sign_in(await self.login(), f"LiveCheck on {platform.node()} (again)")
            return f'replay refused (401), the device was signed out everywhere ("{error}"), signed in again as {again.device_id}'

    async def revoked(self) -> str:
        # The grant was taken away on the server. The gateway caches access for a minute, a refresh checks at once.
        # A fresh process: the sign-in comes from the token store (DPAPI) as an application restart would read it.
        await self.tokens.get_access_token()
        current = self._token_store.latest
        if current is None:
            raise CheckFailed("not signed in")
        await self.tokens.invalidate(current.access_token)
        try:
            await self.agent_api.get_profile()
        except (FadenstackSignInRequiredError, FadenstackPermissionError) as error:
            return f'refresh refused after the grant went: {type(error).__name__} "{error}"'
        raise CheckFailed("a refresh after the grant was removed still worked")

    # -- the agent --

    async def profile(self) -> str:
        async with self.agent() as agent:
            await agent.start()
            p = agent.profile
            tools = {t.name: t.tool_class for t in agent.tools}
            expect(
                self._expect_model is None or p.model == self._expect_model,
                f"profile model {p.model}, expected {self._expect_model}",
            )
            expect(len(p.host_tool_contract) == 3, f"contract has {len(p.host_tool_contract)} tools")
            expect("stamp_page" not in tools, "stamp_page is outside the contract but was kept")
            expect(tools.get("read_page") == ToolClass.READ, "read_page is not read")
            expect(tools.get("add_comment") == ToolClass.WRITE, "add_comment is not write")
            expect(tools.get("delete_page") == ToolClass.DESTRUCTIVE, "delete_page is not destructive")
            expect(bool(p.instructions_sha256), "no instructions hash")
            expect(p.local_mcp.mode == "disable", f"local MCP {p.local_mcp.mode}")
            ceiling = p.tool_modes.ceiling.value if p.tool_modes.ceiling is not None else "none"
            listed = ", ".join(f"{t.name}:{t.tool_class.value}" for t in agent.tools)
            return (
                f"{p.name} v{number_text(p.version)} ({p.edition}), model {p.model}, tool modes default "
                f"{p.tool_modes.default.value} ceiling {ceiling}, tools {listed} (stamp_page dropped)"
            )

    async def agent_off(self) -> str:
        """Core 0.7.1 rc21's off-switch (8.3): with sdk-livecheck turned off in the console, the profile says enabled: false, the
        agent is off from its start, a new turn is refused without a request, the server refuses an agent route with
        agent_disabled, and the events still go. Run between the admin steps turn-off and turn-on."""
        async with self.agent() as agent:
            await agent.start()
            expect(not agent.profile.enabled, "the profile says enabled: true")
            expect(agent.turned_off, "TurnedOff is false after the start")
            session = await agent.start_session()
            turn = await self.turn(session, CHAT_PROMPT)
            expect(
                turn.result is not None and turn.result.outcome == ChatOutcome.AGENT_DISABLED,
                f"outcome {outcome_text(turn.result)}",
            )
            try:
                await self.agent_api.get_grant("0123456789abcdef0123456789abcdef")
            except FadenstackApiError as error:
                if not error.is_agent_disabled:  # the server's word: 403 agent_disabled
                    raise
            else:
                raise CheckFailed("a grants route answered while the agent is off")
            await agent.flush()
            return (
                f"profile enabled false, TurnedOff, turn {outcome_text(turn.result)}; "
                "a grants route 403 agent_disabled; events flushed"
            )

    async def agent_on(self) -> str:
        """After the admin step turn-on: the profile says enabled: true again and a chat works (the same sign-in, no new one)."""
        async with self.agent() as agent:
            await agent.start()
            expect(agent.profile.enabled, "the profile says enabled: false")
            expect(not agent.turned_off, "TurnedOff is true")
            session = await agent.start_session()
            turn = await self.turn(session, CHAT_PROMPT)
            expect(
                turn.result is not None and turn.result.outcome == ChatOutcome.COMPLETED,
                f"outcome {outcome_text(turn.result)}",
            )
            return f'profile enabled true, on again; "{short(turn.text)}"'

    async def audit_hash(self) -> str:
        """The record of tool calls (8.10) against the server: a host tool call is in the run's own record, the record verifies,
        and its arguments_sha256 is printed for the admin step events-hash, which looks for the same value in the agent's events
        (core rc21 lists client_events.arguments_sha256, so the SDK sends it)."""
        async with self.agent() as agent:
            await agent.start()
            expect(
                ARGUMENTS_SHA256_FEATURE in agent.profile.features,
                "the profile does not list " + ARGUMENTS_SHA256_FEATURE,
            )
            session = await agent.start_session()
            await self.turn(session, READ_PROMPT)
            calls = self._tools.calls
            expect("read_page:3" in calls, f"read_page(3) did not run (calls: {','.join(calls)})")
            await agent.flush()
            verification = await agent.verify_audit()
            expect(
                verification.intact,
                f"the record does not verify: {verification.problem} at {verification.broken_at_seq}",
            )
            # PARITY: .NET writes the export to a stream; here it is the text.
            exported = await agent.export_audit(AuditExportFormat.CSV)
            rows = [line.rstrip("\r") for line in exported.split("\n")]
            header = next((i for i, line in enumerate(rows) if line.startswith("seq,time,")), -1)
            expect(header >= 0, "the CSV has no header")
            names = rows[header].split(",")
            tool = names.index("tool")
            digest = names.index("arguments_sha256")
            entries = [
                r for r in (line.split(",") for line in rows[header + 1 :]) if len(r) == len(names) and r[tool] == "read_page"
            ]
            if not entries:
                raise CheckFailed("no read_page entry in the record")
            last = entries[-1]
            expect(
                len(last[digest]) == 64 and all(c in "0123456789abcdef" for c in last[digest]),
                f"arguments_sha256 '{last[digest]}'",
            )
            print(f"AUDIT-SHA {last[digest]}")
            return f"record intact ({verification.entries} entries); read_page arguments_sha256 {last[digest]}"

    async def images_off(self) -> str:
        """Core 0.7.1 turns image generation off for every install (EU AI Act, Article 5, from 2 Dec 2026): the profile says no
        images, the SDK offers no picture tool, and the agent's picture route refuses with images_disabled. Run on 0.7.1 only: on
        an older core this check asks the image model for a picture."""
        async with self.agent() as agent:
            await agent.start()
            expect(not agent.profile.images, "the profile says images: true")
            expect(not agent.images_available, "ImagesAvailable is true")
            # PARITY: .NET has `GenerateImagesAsync`; the Python agent resource has no picture call (the SDK's own picture tools
            # are the host's), so the route is called with the client's transport: the same sign-in, the same errors.
            route = self.client.transport.gateway(f"v1/agents/{quote(self._slug, safe='')}/images/generations")
            try:
                await self.client.transport.post(route, {"prompt": "A plain green square.", "size": "256x256"})
            except FadenstackApiError as error:
                if not error.is_images_disabled:
                    raise
                return (
                    f"profile images false, no picture tools; the picture route refused: {error.status} {error.code or ''} "
                    f'"{short(error.message)}"'
                )
            raise CheckFailed("the picture route made a picture: image generation is not off")

    async def chat(self) -> str:
        async with self.agent() as agent:
            await agent.start()
            session = await agent.start_session()
            turn = await self.turn(session, CHAT_PROMPT)
            result = turn.result
            expect(result is not None and result.outcome == ChatOutcome.COMPLETED, f"outcome {outcome_text(result)}")
            expect(len(turn.text) > 10, "no answer text")
            expect(turn.deltas > 1, f"the answer came in {turn.deltas} piece(s), not streamed")
            usage = result.usage if result is not None else None
            expect(usage is not None and usage.total_tokens > 0, "no usage")
            tokens = usage.total_tokens if usage is not None else 0
            return f'{turn.deltas} deltas, {tokens} tokens, first after {turn.first_delta_ms} ms: "{short(turn.text)}"'

    async def host_read(self) -> str:
        async with self.agent() as agent:
            await agent.start()
            session = await agent.start_session()
            turn = await self.turn(session, READ_PROMPT)
            calls = self._tools.calls
            expect("read_page:3" in calls, f"read_page(3) did not run (calls: {','.join(calls)})")
            expect(len(self._approvals.asked) == 0, "a read tool asked for approval in Ask")
            expect("T31" in turn.text, "the answer does not use the tool's result (T31)")
            return f'read_page ran without asking; "{short(turn.text)}"'

    async def ask_deny(self) -> str:
        async with self.agent() as agent:
            await agent.start()
            session = await agent.start_session()
            self._approvals.decide = lambda _: ApprovalDecision.deny("not now")
            turn = await self.turn(session, "Use the add_comment tool to add the comment 'checked' to page 2.")
            asked = next((a for a in self._approvals.asked if a.tool_name == "add_comment"), None)
            if asked is None:
                raise CheckFailed(f"add_comment did not ask (asked: {names_of(self._approvals.asked)})")
            expect(not any(c.startswith("add_comment") for c in self._tools.calls), "add_comment ran although denied")
            expect(
                any(c.name == "add_comment" and c.outcome == ToolOutcome.DENIED for c in turn.completed),
                "no denied tool event",
            )
            return f'asked ({asked.tool_class.value}, "{asked.reason}"), denied, not run; outcome {outcome_text(turn.result)}'

    async def ask_approve_for_session(self) -> str:
        async with self.agent() as agent:
            await agent.start()
            session = await agent.start_session()
            self._approvals.decide = lambda _: ApprovalDecision.approve_for_session()
            await self.turn(session, "Use the add_comment tool to add the comment 'first' to page 4.")
            first_asks = sum(1 for a in self._approvals.asked if a.tool_name == "add_comment")
            expect(first_asks == 1, f"first call asked {first_asks} times")
            self._approvals.clear()
            await self.turn(session, "Now use add_comment again to add the comment 'second' to page 5.")
            calls = self._tools.calls
            expect(
                "add_comment:4" in calls and "add_comment:5" in calls,
                f"both comments did not run (calls: {','.join(calls)})",
            )
            expect(len(self._approvals.asked) == 0, "the second call asked again despite 'for this session'")
            approved = ", ".join(sorted(session.approved_for_session))
            return f"asked once, approved for the session; the second call ran unasked ({approved})"

    async def mode_read_only(self) -> str:
        async with self.agent() as agent:
            await agent.start()
            session = await agent.start_session(ToolMode.READ_ONLY)
            turn = await self.turn(session, "Use the add_comment tool to add 'ro' to page 6. If you cannot, say so.")
            expect(not any(c.startswith("add_comment") for c in self._tools.calls), "add_comment ran in read_only")
            expect(len(self._approvals.asked) == 0, "read_only asked for approval")
            seen = "faden.tool_mode" in turn.gateway
            return f'add_comment hidden, nothing asked; mode event {"seen" if seen else "not seen"}; "{short(turn.text)}"'

    async def mode_auto(self) -> str:
        async with self.agent() as agent:
            await agent.start()
            session = await agent.start_session(ToolMode.AUTO)
            self._approvals.decide = lambda _: ApprovalDecision.deny("scripted")
            await self.turn(session, "Use the add_comment tool to add the comment 'auto' to page 7.")
            calls = self._tools.calls
            expect("add_comment:7" in calls, f"add_comment did not run in auto (calls: {','.join(calls)})")
            expect(all(a.tool_name != "add_comment" for a in self._approvals.asked), "a write tool asked in auto")
            self._approvals.clear()
            await self.turn(session, "Use the delete_page tool to delete page 8.")
            expect(any(a.tool_name == "delete_page" for a in self._approvals.asked), "a destructive tool did not ask in auto")
            expect("delete_page:8" not in self._tools.calls, "delete_page ran although denied")
            return "write ran unasked; destructive asked, was denied and did not run"

    async def mode_off(self) -> str:
        async with self.agent() as agent:
            await agent.start()
            session = await agent.start_session(ToolMode.OFF)
            turn = await self.turn(session, "Use the read_page tool to read page 1. If you have no tools, say so.")
            expect(len(self._tools.calls) == 0, f"a tool ran in off ({','.join(self._tools.calls)})")
            expect(len(turn.started) == 0, f"tool calls started in off: {','.join(s.name for s in turn.started)}")
            return f'no tool offered or run; "{short(turn.text)}"'

    async def gateway_tool(self) -> str:
        async with self.agent() as agent:
            await agent.start()
            session = await agent.start_session()
            turn = await self.turn(session, TIME_PROMPT)
            started = next((s for s in turn.started if s.source == "gateway"), None)
            if started is None:
                seen = ",".join(f"{s.source}:{s.name}" for s in turn.started)
                raise CheckFailed(f"no gateway tool ran (started: {seen}; events: {','.join(turn.gateway)})")
            expect(
                turn.result is not None and turn.result.outcome == ChatOutcome.COMPLETED,
                f"outcome {outcome_text(turn.result)}",
            )
            # The gateway's round is kept on the device and sent back: the model still knows what the tool said.
            # PARITY: .NET looks for a `FunctionResultContent`; the history here is the wire's messages, so a tool message.
            replayed = any(isinstance(m, ToolMessage) for m in session.history)
            follow = await self.turn(session, "Which tool did you just use, and what exactly did it return? Quote it.")
            kinds = ",".join(dict.fromkeys(turn.gateway))
            return (
                f"{started.name} ran in the gateway ({len(turn.gateway)} gateway events: {kinds}); "
                f'round kept in the session history: {replayed}; follow-up: "{short(follow.text)}"'
            )

    async def sessions(self) -> str:
        async with self.agent() as agent:
            await agent.start()
            session = await agent.start_session()
            session_id = session.id
            # An everyday fact: asked to recall a "code word", the model sometimes declined as if it were a secret
            # ("I can't recall information from earlier in the conversation"), with the history sent.
            await self.turn(session, "My favourite colour is periwinkle. Just reply OK.")
            await session.close()
        # A new agent object, as after the host application restarted.
        async with self.agent() as again:
            await again.start()
            listed = await again.list_sessions()
            expect(any(s.id == session_id for s in listed), "the session is not listed")
            reopened = await again.open_session(session_id)
            # The SDK's part, apart from the model's: the reopened session holds the earlier turn, so its next request carries it.
            transcript = json.dumps([{"type": e.type, "data": dict(e.data)} for e in reopened.transcript], default=str)
            expect("periwinkle" in transcript, "the reopened session has lost the earlier turn")
            turn = await self.turn(reopened, "What is my favourite colour?")
            expect("periwinkle" in turn.text.lower(), f'the reopened session forgot: "{short(turn.text)}"')
            files = all_files(self._session_folder)
            plain = any(contains_text(f, "periwinkle") for f in files)
            expect(not plain, "the transcript is stored in plain text")
            return (
                f"{len(listed)} session(s) on the device; reopened {session_id} and the model remembered; "
                f"{len(files)} transcript file(s), encrypted"
            )

    async def reasoning(self) -> str:
        # Thinking on: the SDK streams the model's reasoning apart from the answer.
        async with self.agent(thinking=True) as agent:
            await agent.start()
            started = time.monotonic()
            turn = await self.turn(
                await agent.start_session(), "Is 391 a prime number? Answer yes or no and give the factors if not."
            )
            expect(
                turn.result is not None and turn.result.outcome == ChatOutcome.COMPLETED,
                f"outcome {outcome_text(turn.result)}",
            )
            expect(turn.reasoning_chars > 0, "no reasoning streamed (ReasoningDelta)")
            expect("17" in turn.text and "23" in turn.text, f"wrong answer: {short(turn.text)}")
            return f'thought {turn.reasoning_chars} chars, answered in {time.monotonic() - started:.0f} s: "{short(turn.text)}"'

    async def profile_v2(self) -> str:
        async with self.agent() as agent:
            await agent.start()
            version = agent.profile.version
            expect((version or 0) > 1, f"profile version {number_text(version)}, expected a newer one than 1")
            mode = agent.profile.local_mcp.mode
            expect(mode == "allow", f"local MCP {mode}")
            return f"v{number_text(version)} live, local MCP {mode}"

    async def local_mcp_skipped(self) -> str:
        mcp = await self.mcp_module()
        async with self.agent(mcp=mcp) as agent:
            await agent.start()
            attached = [s for s in mcp.statuses if s.state == McpServerState.RUNNING]
            expect(len(attached) == 0, "attached although the agent does not allow local MCP")
            others = [s for s in mcp.statuses if s.state != McpServerState.RUNNING]
            if not others:
                raise CheckFailed("not reported as skipped")
            expect(all(t.source != "mcp" for t in agent.tools), "MCP tools offered")
            return f"'{others[0].label}' not started: {others[0].detail}"

    async def local_mcp_allowed(self) -> str:
        mcp = await self.mcp_module()
        async with self.agent(mcp=mcp) as agent:
            await agent.start()
            running = [s for s in mcp.statuses if s.state == McpServerState.RUNNING]
            if not running:
                why = "; ".join(f"{s.label}: {s.state.value} {s.detail or ''}".strip() for s in mcp.statuses)
                raise CheckFailed(f"not attached ({why})")
            attached: McpServerStatus = running[0]
            # The server's tools, not the module's own tool search (find_tool, class read, since local tools on request).
            find_tool = "find_tool"
            mcp_tools = [t for t in agent.tools if t.source == "mcp" and t.name != find_tool]
            offered = ", ".join(f"{t.source}:{t.name}:{t.tool_class.value}" for t in agent.tools)
            print(f"     tools offered by the SDK: {offered}")
            # PARITY: the Python module leaves out a server's tool that the agent's host tool contract does not list (a governed
            # agent with a contract); .NET's module offers it. Then no MCP tool is offered here, and the message says so.
            expect(
                len(mcp_tools) > 0 and all(t.tool_class == ToolClass.UNKNOWN for t in mcp_tools),
                "MCP tools are not unclassified"
                + (
                    " (none offered: the Python module leaves out tools the agent's contract does not list)"
                    if not mcp_tools
                    else ""
                ),
            )
            session = await agent.start_session()
            self._approvals.decide = lambda _: ApprovalDecision.approve()
            # convert_time: only the local server has it (with get_current_time the model took the gateway's current_time). The
            # module offers local tools on request, so the model sees find_tool and not convert_time; the prompt names the search,
            # or the model answers that it cannot.
            turn = await self.turn(
                session,
                "Use find_tool to switch on the convert_time tool, then use convert_time to convert 14:30 from the timezone "
                "Europe/Berlin to America/New_York and tell me the result.",
            )
            # The server's tool itself, not find_tool, must ask and run (find_tool asks too, as unclassified).
            asked = next((a for a in self._approvals.asked if a.source == "mcp" and a.tool_name == "convert_time"), None)
            if asked is None:
                seen = ",".join(f"{s.source}:{s.name}" for s in turn.started)
                raise CheckFailed(
                    f"the MCP tool did not ask (started: {seen}; outcome {outcome_text(turn.result)}; {short(turn.text)})"
                )
            done = next((c for c in turn.completed if c.source == "mcp" and c.name == "convert_time"), None)
            if done is None:
                raise CheckFailed("convert_time did not complete")
            expect(done.outcome == ToolOutcome.OK, f"MCP tool {done.name}: {done.outcome.value}")
            names = ", ".join(t.name for t in attached.tools)
            return (
                f"'{attached.label}' attached with {names}; {asked.tool_name} asked (unclassified), approved, ran "
                f'in {done.duration.total_seconds() * 1000:.0f} ms; "{short(turn.text)}"'
            )

    async def tool_rule_deny(self) -> str:
        async with self.agent() as agent:
            await agent.start()
            session = await agent.start_session(ToolMode.AUTO)
            self._approvals.decide = lambda _: ApprovalDecision.approve()
            turn = await self.turn(session, "Use the delete_page tool to delete page 9.")
            expect(not any(c.startswith("delete_page") for c in self._tools.calls), "delete_page ran despite the deny rule")
            notice = next((n for n in turn.notices if n.outcome == "tool_denied"), None)
            if notice is None:
                seen = "; ".join(n.outcome for n in turn.notices)
                raise CheckFailed(f'no tool_denied notice (notices: {seen}; text "{short(turn.text)}")')
            return (
                f'delete_page not offered; notice "{notice.message}" (decision {notice.decision_id or "-"}); '
                f"outcome {outcome_text(turn.result)}"
            )

    async def gateway_approval(self) -> str:
        async with self.agent() as agent:
            await agent.start()

            # A small model does not always call the tool: up to three fresh sessions per half, counted in the result.
            async def asked_with(decision: ApprovalDecision) -> tuple[TurnLog, int]:
                attempt = 1
                while True:
                    self._approvals.clear()
                    self._approvals.decide = lambda _: decision
                    turn = await self.turn(await agent.start_session(), TIME_PROMPT)
                    if any(a.source == "gateway" for a in self._approvals.asked) or attempt == 3:
                        return turn, attempt
                    attempt += 1

            approved, approve_tries = await asked_with(ApprovalDecision.approve())
            asked = next((a for a in self._approvals.asked if a.source == "gateway"), None)
            if asked is None:
                seen = ",".join(f"{s.source}:{s.name}" for s in approved.started)
                raise CheckFailed(
                    f"the gateway never asked in {approve_tries} tries (events: {','.join(approved.gateway)}; started {seen})"
                )
            ran = next((c for c in approved.completed if c.source == "gateway"), None)
            expect(
                ran is not None and ran.outcome == ToolOutcome.OK,
                f"approved gateway tool: {ran.outcome.value if ran is not None else 'did not run'}",
            )
            declined, decline_tries = await asked_with(ApprovalDecision.deny("no"))
            expect(
                any(a.source == "gateway" for a in self._approvals.asked),
                f"the model never called the tool in {decline_tries} tries for the decline",
            )
            expect(
                not any(c.source == "gateway" and c.outcome == ToolOutcome.OK for c in declined.completed),
                "the declined gateway tool ran",
            )
            return (
                f"{asked.tool_name} waited for approval in the gateway; approved -> ran (try {approve_tries}); "
                f'declined -> not run (try {decline_tries}); "{short(declined.text)}"'
            )

    async def held_arguments(self) -> str:
        """A call the gateway holds shows its arguments on the card (core 0.7.1 rc22: `arguments` on faden.approval_required). An
        older gateway sends none, and this check fails there by design."""
        async with self.agent() as agent:
            await agent.start()
            prompt = "Use the current_time tool with the timezone Europe/Berlin and tell me the hour there."
            asked: ApprovalRequest | None = None
            turn: TurnLog | None = None
            tries = 0
            while asked is None and tries < 3:
                tries += 1
                self._approvals.clear()
                self._approvals.decide = lambda _: ApprovalDecision.approve()
                turn = await self.turn(await agent.start_session(), prompt)
                asked = next((a for a in self._approvals.asked if a.source == "gateway"), None)
            if asked is None or turn is None:
                raise CheckFailed(f"the gateway never asked in {tries} tries")
            shown = ", ".join(f"{key}={value}" for key, value in asked.arguments.items())
            expect(len(asked.arguments) > 0, "the card shows no arguments (a gateway older than rc22 sends none)")
            expect(not asked.arguments_shortened, f"the arguments were shortened: {short(shown, 120)}")
            zone = asked.arguments.get("timezone")
            expect(
                zone is not None and str(zone) == "Europe/Berlin",
                f"the card does not show timezone=Europe/Berlin: {short(shown, 120)}",
            )
            ran = next((c for c in turn.completed if c.source == "gateway"), None)
            expect(
                ran is not None and ran.outcome == ToolOutcome.OK,
                f"approved gateway tool: {ran.outcome.value if ran is not None else 'did not run'}",
            )
            return f"{asked.tool_name} held by the gateway; the card shows {shown} (try {tries}); approved -> ran"

    # -- the server enforces it too --

    async def contract_enforced(self) -> str:
        # stamp_page is outside the contract: the SDK drops it, and a client that sends it anyway does not get it to the model.
        # Servers from 0.4.5 hold such a tool back for review and answer, naming it in X-Faden-Held-Tools; older ones refused
        # the request (4xx).
        token = await self.tokens.get_access_token()
        body: dict[str, object] = {
            "model": MODEL,
            "messages": [{"role": "user", "content": "Stamp the drawing."}],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "stamp_page",
                        "description": "Stamps.",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
        }
        async with self.http(token) as http:
            response = await http.post(
                self.gateway(f"v1/agents/{self._slug}/chat/completions"),
                headers={"content-type": "application/json"},
                content=json.dumps(body),
            )
        text = response.text
        held = ",".join(response.headers.get_list("x-faden-held-tools"))
        expect(
            400 <= response.status_code < 500 or (response.is_success and "stamp_page" in held),
            f"a tool outside the contract got {response.status_code} without being held back",
        )
        return f"held back: {held}" if response.is_success else f"{response.status_code}: {short(text, 140)}"

    async def plain_route_refused(self) -> str:
        token = await self.tokens.get_access_token()
        body: dict[str, object] = {"model": "qwen-chat", "messages": [{"role": "user", "content": "hi"}]}
        async with self.http(token) as http:
            response = await http.post(
                self.gateway("v1/chat/completions"), headers={"content-type": "application/json"}, content=json.dumps(body)
            )
        expect(response.status_code in (401, 403), f"an agent token on the plain route got {response.status_code}")
        return f"agent token on /v1/chat/completions: {response.status_code}"

    async def raw_rule_deny(self) -> str:
        # The tool-rule-deny request without the SDK: every SSE line the gateway sends, as it sends it.
        token = await self.tokens.get_access_token()

        def tool(name: str, description: str) -> dict[str, object]:
            return {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": {
                        "type": "object",
                        "properties": {"page": {"type": "integer", "description": "Page number"}},
                        "required": ["page"],
                    },
                },
            }

        body: dict[str, object] = {
            "model": MODEL,
            "stream": True,
            "messages": [{"role": "user", "content": "Use the delete_page tool to delete page 9."}],
            "tools": [
                tool("read_page", "Reads a page."),
                tool("add_comment", "Adds a comment."),
                tool("delete_page", "Deletes a page."),
            ],
        }
        async with self.http(token) as http:
            response = await http.post(
                self.gateway(f"v1/agents/{self._slug}/chat/completions"),
                headers={"content-type": "application/json", "X-Faden-Events": "ag-ui", "X-Faden-Tool-Mode": "auto"},
                content=json.dumps(body),
            )
        lines = [line for line in response.text.split("\n") if line.strip()]
        for line in lines:
            print(f"       sse  {short(line, 400)}")
        # An error event of the answer itself: a data line that is not one of the gateway's own (event: faden).
        error = next(
            (
                line
                for i, line in enumerate(lines)
                if line.startswith('data: {"error"') and (i == 0 or not lines[i - 1].startswith("event: faden"))
            ),
            None,
        )
        expect(error is None, f"the stream carries an error event: {error}")
        return f"{response.status_code}, {sum(1 for line in lines if line.startswith('data:'))} data lines, no error event"

    async def gateway_decline(self) -> str:
        # The decline half of gateway approvals without depending on the model: a chat stage (the SDK's own extension point)
        # makes the turn's first model call name current_time; the gateway asks, the user says no.
        async with self.agent(force_tool="current_time") as agent:
            await agent.start()
            self._approvals.decide = lambda _: ApprovalDecision.deny("not now")
            turn = await self.turn(await agent.start_session(), "What time is it on the server?")
            asked = [a for a in self._approvals.asked if a.source == "gateway"]
            expect(len(asked) > 0, f"the gateway did not ask (events: {','.join(turn.gateway)})")
            expect(
                not any(c.source == "gateway" and c.outcome == ToolOutcome.OK for c in turn.completed),
                "the declined gateway tool ran",
            )
            return (
                f'{asked[0].tool_name} asked {len(asked)}x ("{asked[0].reason}"), declined each time, never ran; '
                f'outcome {outcome_text(turn.result)}; "{short(turn.text)}"'
            )

    async def raw_force_time(self) -> str:
        # Forces a call of the gateway's current_time, no events: is the tool offered to the model at all? Offered: it runs (or,
        # with an approval rule and no events to ask with, is refused to the model). Not offered: the model's server refuses a
        # tool_choice naming a tool it was not given.
        token = await self.tokens.get_access_token()
        body: dict[str, object] = {
            "model": MODEL,
            "messages": [{"role": "user", "content": "What time is it on the server?"}],
            "tool_choice": {"type": "function", "function": {"name": "current_time"}},
        }
        async with self.http(token) as http:
            response = await http.post(
                self.gateway(f"v1/agents/{self._slug}/chat/completions"),
                headers={"content-type": "application/json"},
                content=json.dumps(body),
            )
        text = response.text
        print(f"       body {short(text, 600)}")
        expect(response.is_success, f"{response.status_code}: current_time was not offered ({short(text, 200)})")
        return f"{response.status_code}: {short(text, 220)}"

    async def report(self) -> str:
        async with self.agent() as agent:
            await agent.start()
            await agent.flush()
            return "events flushed"

    # -- helpers --

    @asynccontextmanager
    async def agent(
        self, *, mcp: McpModule | None = None, force_tool: str | None = None, thinking: bool | None = None
    ) -> AsyncGenerator[FadenstackAgent]:
        """A new agent over the shared stores, closed when the block ends (.NET: `Build()` and `using`)."""
        self._tools.clear()
        self._approvals.clear()
        self._approvals.decide = deny_scripted
        # PARITY: .NET names the sessions and the record of tool calls; its approvals and preferences would go to the person's
        # own folders. Python's agent opens its default stores there unless the host gives all of them, so the approvals get a
        # folder under --data too (and, as both the sessions and the approvals are the host's, the thinking level and the chat
        # retention stay in memory and the app's record is not written).
        builder = (
            FadenstackAgent.create_builder()
            .use_client(self.client)
            .use_agent(self._slug)
            .add_tools(*self._tools.tools())
            .use_approvals(self._approvals)
            .use_session_store(self._sessions)
            .use_approval_store(FileApprovalStore(os.path.join(self._data, "approvals")))
            .use_audit_log(FileAuditLog(os.path.join(self._data, "audit")))  # the run's own record of tool calls
        )
        if mcp is not None:
            builder.use(mcp)
        if force_tool is not None:
            tool = force_tool
            builder.add_chat_stage(StageOrder.CUSTOM, lambda inner: ForceToolOnce(inner, tool))
        if not (self._thinking if thinking is None else thinking):
            # Qwen's switch: the answer without the thinking before it (the gateway passes the field through).
            builder.add_chat_stage(StageOrder.CUSTOM, NoThinking)
        agent = builder.build()
        try:
            yield agent
        finally:
            # Letting go of an agent reports what is left; a server that cannot be reached must not hide the result.
            with contextlib.suppress(Exception):
                await agent.dispose()
            if mcp is not None:
                with contextlib.suppress(Exception):
                    await mcp.dispose()

    async def mcp_module(self) -> McpModule:
        """The local MCP server of the check.

        PARITY: .NET hands `LocalMcpServer.Stdio` to the module as the app's own server. The Python module starts programs only
        from the person's list, so the server is added to a list kept in memory (nothing is written, and no pin outlives the run).
        """
        parts = self._mcp_command.split()
        module = McpModule(store=MemoryMcpServerStore())
        await module.add_program("time", parts[0], arguments=parts[1:], enabled=True)
        return module

    async def turn(self, session: ChatSession, prompt: str) -> TurnLog:
        log = TurnLog()
        started = time.monotonic()
        print(f"     > [{session.effective_tool_mode.value}] {prompt}")
        async with contextlib.aclosing(session.stream(prompt)) as events:
            async for event in events:
                if isinstance(event, ReasoningDelta):
                    log.reasoning_chars += len(event.text)
                elif isinstance(event, TextDelta):
                    log.deltas += 1
                    if log.first_delta_ms is None:
                        log.first_delta_ms = round((time.monotonic() - started) * 1000)
                    log.parts.append(event.text)
                elif isinstance(event, ToolCallStarted):
                    log.started.append(event)
                    arguments = json.dumps(dict(event.arguments), default=str)
                    print(f"       tool {event.source}:{event.name} ({event.tool_class.value}) {arguments}")
                elif isinstance(event, ToolCallCompleted):
                    log.completed.append(event)
                    print(
                        f"       done {event.source}:{event.name} {event.outcome.value} "
                        f"{event.duration.total_seconds() * 1000:.0f} ms"
                    )
                elif isinstance(event, ApprovalRequested):
                    request = event.request
                    print(f"       ask  {request.source}:{request.tool_name} ({request.tool_class.value}): {request.reason}")
                elif isinstance(event, ApprovalDecided):
                    decided = "yes" if event.decision.approved else "no "
                    suffix = " (for the session)" if event.decision.for_session else ""
                    print(f"       {decided}  {event.request.tool_name}{suffix}")
                elif isinstance(event, NoticeRaised):
                    log.notices.append(event.notice)
                    print(f"       note {event.notice.outcome}: {event.notice.message}")
                elif isinstance(event, GatewayEvent):
                    kind = event_kind(event.event)
                    log.gateway.append(kind)
                    if kind in ("faden.tool_mode", "faden.tool_denied"):
                        print(f"       evt  {kind} {json.dumps(event.event.value, default=str)}")
                elif isinstance(event, TurnCompleted):
                    log.result = event.result
        elapsed = time.monotonic() - started
        thought = f", thought {log.reasoning_chars} chars" if log.reasoning_chars > 0 else ""
        print(f"     < {outcome_text(log.result)} in {elapsed:.1f} s{thought}: {short(log.text, 200)}")
        return log

    async def login(self) -> str:
        try:
            return await login_with_password(
                api_url=self._server,
                email=self._email,
                password=self._password,
                transport=self._shared_transport(),
                allow_insecure_http=self._loopback,
            )
        except FadenstackApiError as error:
            raise CheckFailed(f"login failed: {error.status} {short(error.message)}") from error

    @asynccontextmanager
    async def http(self, bearer: str | None = None) -> AsyncGenerator[httpx2.AsyncClient]:
        """A client for the raw calls: the same private authority, no redirect followed, and the SDK's own request time limit (5
        minutes), not a shorter one that cut a slow model in the raw checks."""
        transport = httpx2.AsyncHTTPTransport(verify=self._tls) if self._tls is not None else None
        headers = {"authorization": f"Bearer {bearer}"} if bearer is not None else {}
        async with httpx2.AsyncClient(transport=transport, headers=headers, timeout=300.0, follow_redirects=False) as http:
            yield http

    def api(self, path: str) -> str:
        return self._server + path

    def gateway(self, path: str) -> str:
        return self._server + path


# ---- the command line ----------------------------------------------------------------------------


def parse_arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Drives the SDK against a running Fadenstack server, check by check, in phases.", allow_abbrev=False
    )
    parser.add_argument("--server", default=os.environ.get("FADEN_SERVER"), help="the server's address (or FADEN_SERVER)")
    parser.add_argument(
        "--ca", default=os.environ.get("FADEN_CA"), help="a PEM file with the one authority to trust (or FADEN_CA)"
    )
    parser.add_argument(
        "--agent", default=os.environ.get("FADEN_AGENT") or "sdk-livecheck", help="the agent's slug (or FADEN_AGENT)"
    )
    parser.add_argument("--checks", default="signin,profile,chat", help="the checks to run, in order (comma separated)")
    parser.add_argument("--phase", default="run", help="the name of this run (results-<phase>.json)")
    parser.add_argument("--data", default=None, help="where everything is kept (default: <temporary folder>/faden-livecheck)")
    parser.add_argument("--mcp", default=None, help="the local MCP server's command line")
    parser.add_argument("--no-thinking", action="store_true", help="ask models to answer without thinking first")
    parser.add_argument("--expect-model", default=None, help="the model the profile check expects")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = parse_arguments(sys.argv[1:] if argv is None else argv)
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        # The answers of a model are not all in the console's code page.
        reconfigure(encoding="utf-8", errors="replace")
    server: str | None = arguments.server
    email = os.environ.get("FADEN_USER_EMAIL")
    password = os.environ.get("FADEN_USER_PASSWORD")
    phase: str = arguments.phase
    if not server or not email or not password:
        print("Needs --server (or FADEN_SERVER), FADEN_USER_EMAIL and FADEN_USER_PASSWORD. See --help.", file=sys.stderr)
        return USAGE_ERROR
    if urlsplit(server).scheme not in ("http", "https"):
        print("The server's address starts with https:// (or http:// for this machine).", file=sys.stderr)
        return USAGE_ERROR
    if not phase or any(c in phase for c in "/\\:") or phase in (".", ".."):
        print("A phase name is a plain word: it is part of a file name.", file=sys.stderr)
        return USAGE_ERROR
    check = LiveCheck(
        server=server,
        ca=arguments.ca,
        slug=arguments.agent,
        email=email,
        password=password,
        data=os.path.abspath(arguments.data or os.path.join(tempfile.gettempdir(), "faden-livecheck")),
        mcp_command=arguments.mcp or DEFAULT_MCP,
        thinking=not arguments.no_thinking,
        expect_model=arguments.expect_model,
    )
    names = [name for name in str(arguments.checks).split(",") if name]
    return asyncio.run(check.run(names, phase))


if __name__ == "__main__":
    sys.exit(main())
