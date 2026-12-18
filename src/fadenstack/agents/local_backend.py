"""The standalone backend: no server at all. The profile comes from the app's agent definition (F03) and
the endpoint check; there are no events, no grants, no Bypass, no step-up and no server checks; the user's language stays on
the device. The data goes under the standalone principal, apart from any governed person's. TypeScript: `@fadenstack/agents`
`localBackend.ts`. .NET: `Fadenstack.Agents/LocalAgentBackend.cs` (`LocalAgentBackend`, `LocalProfileOptions`).

The `signal` parameters of TypeScript have no counterpart: Python cancels the task.

PARITY: where TypeScript keeps the person's language in memory for the run (a browser has no data folder), this keeps it where
.NET does, in the file `language` of the standalone person's folder (`users/standalone/language`), shared with a .NET app on the
same device. An app that passes a `LocalLanguageStore` in `LocalProfileOptions.language_store` keeps it there instead, as in
TypeScript. A file that holds more than a language tag (more than 35 characters, or a character a tag does not have) reads as no
language, as TypeScript reads a store; .NET reads any text of up to 35 characters.

PARITY: the model's residency (`ui.model_residency`) is decided by the addresses the endpoint's host name resolves to, as .NET
decides it (`NetworkAddress.OfHostAsync`); TypeScript, which cannot resolve a name in a browser, goes by how the name is written.
The endpoint's own resolver (`ModelEndpoint.resolve`) is used, so a test never reaches real DNS.

PARITY: a call a standalone agent has no server for raises `RuntimeError` (TypeScript: `Error`; .NET:
`InvalidOperationException`).
"""

from __future__ import annotations

import inspect
import os
import unicodedata
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Protocol

import httpx2

from fadenstack.agents.backend import AgentConnection
from fadenstack.client import (
    AgentClientEvent,
    AgentGrant,
    AgentPrincipal,
    AgentProfile,
    AgentToolInfo,
    AnswerScope,
    AppManifest,
    ChatStreamer,
    EndpointCheck,
    EndpointDialect,
    EndpointReport,
    EndpointServer,
    EndpointWatermarkStatus,
    FadenstackClient,
    GrantExtension,
    GrantList,
    GrantReport,
    GrantRequest,
    HostToolCheck,
    HostToolDecision,
    ModelEndpoint,
    SkillList,
    StepUpPoll,
    StepUpStarted,
    TextWatermarks,
    ToolMode,
    bytes_sha256,
)
from fadenstack.client.endpoints.endpoint import ThinkingSwitch
from fadenstack.client.endpoints.host_scope import AddressScope, host_scope
from fadenstack.client.models import (
    LocalMcpSettings,
    LocalSkillsSettings,
    PlainHttpMode,
    ToolModeSettings,
    UserSettings,
)
from fadenstack.client.resources.agent import HostToolDecisionKind, ManifestReportResult
from fadenstack.client.storage import paths
from fadenstack.client.tools.tool_modes import ToolClass
from fadenstack.secrets.secret_protection import write_owner_only

if TYPE_CHECKING:
    from fadenstack.agents.definition import AgentDefinition

__all__ = [
    "STANDALONE_ID",
    "LocalBackend",
    "LocalBackendSettings",
    "LocalLanguageStore",
    "LocalProfileOptions",
]

STANDALONE_ID: Final = "standalone"
"""The standalone principal's tenant and user: its data lives in stores of its own, apart from any governed person's
(`user_store_name`)."""


class LocalLanguageStore(Protocol):
    """Where a standalone agent keeps the language its person picked, beyond the run. Without one the language is kept in the
    file `language` of the standalone person's folder, as .NET keeps it (see the module docstring)."""

    def read(self) -> Awaitable[str | None] | str | None:
        """The language kept (a BCP 47 tag), or None for none. A failing read counts as none."""
        ...

    def write(self, language: str | None) -> Awaitable[None] | None:
        """Keeps the language, or forgets it (None)."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalProfileOptions:
    """What the person set for a standalone agent; the machine policy narrows it (F09). .NET:
    `LocalProfileOptions`."""

    local_mcp: bool = False
    """Whether the person allows local MCP servers for this agent (off by default). TypeScript: `localMcp`."""
    local_skills: bool = True
    """Whether local skills are on (on by default: the person's own device, their own skills). TypeScript: `localSkills`."""
    vision: bool | None = None
    """Whether the model sees pictures, when the person says so; else the endpoint check's word, else unknown."""
    language_store: LocalLanguageStore | None = None
    """Where the person's language is kept beyond the run; without one it is kept in the standalone person's folder (see
    `LocalLanguageStore`). Not in .NET. TypeScript: `languageStore`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalBackendSettings:
    """What `LocalBackend` is made of."""

    definition: AgentDefinition
    chat: ChatStreamer
    """The model: the endpoint's `DirectChatClient`, or a host's own streamer."""
    endpoint: ModelEndpoint | None = None
    """The endpoint the agent talks to; None for a host's own streamer."""
    report: EndpointReport | None = None
    options: LocalProfileOptions | None = None


_LANGUAGE_LENGTH: Final = 35
_LANGUAGE_FILE: Final = "language"


def _is_language(text: str) -> bool:
    """A BCP 47 tag as the SDKs keep one: letters, digits and hyphens, 1 to 35 characters."""
    return 1 <= len(text) <= _LANGUAGE_LENGTH and all(c == "-" or unicodedata.category(c)[0] in ("L", "N") for c in text)


_JS_WHITESPACE: Final = "".join(
    chr(code)
    for code in (
        0x09,
        0x0A,
        0x0B,
        0x0C,
        0x0D,
        0x20,
        0xA0,
        0x1680,
        0x2000,
        0x2001,
        0x2002,
        0x2003,
        0x2004,
        0x2005,
        0x2006,
        0x2007,
        0x2008,
        0x2009,
        0x200A,
        0x2028,
        0x2029,
        0x202F,
        0x205F,
        0x3000,
        0xFEFF,
    )
)
"""What JavaScript's `trim` takes off a text."""


def _reasoning_ui(dialect: EndpointDialect | None, report: EndpointReport | None) -> dict[str, object] | None:
    """What the endpoint's dialect says about the thinking menu, for the profile's `ui.reasoning`: no level where the dialect
    sends no thinking switch (F7); a note on Off where the check found the model thinks anyway (F10); only Auto and Off where the
    model takes no level (`effort_levels`: False). None: nothing to say, or a host's own streamer (no dialect)."""
    if dialect is None:
        return None
    if dialect.thinking == ThinkingSwitch.NONE:
        return {"offered": False}
    no_levels = dialect.thinking == ThinkingSwitch.REASONING_EFFORT and (
        dialect.effort_levels is False or (report is not None and report.effort_levels is False)
    )
    ui: dict[str, object] = {}
    if dialect.thinks_when_off is True or (report is not None and report.thinks_when_off is True):
        # Off sends the lowest level where the model has levels; with none it cannot stop.
        ui["thinks_when_off"] = "lowest" if dialect.thinking == ThinkingSwitch.REASONING_EFFORT and not no_levels else "always"
    if no_levels:
        ui["effort_levels"] = False
    return ui or None


def _no_server(what: str) -> RuntimeError:
    return RuntimeError(f"This agent runs on the person's own endpoint, without a Fadenstack server: it has no {what}.")


class LocalBackend:
    """The standalone backend: no server at all. The profile comes from the app's agent
    definition (F03) and the endpoint check; there are no events, no grants, no Bypass, no step-up and no server checks; the
    user's language stays on the device. The data goes under the standalone principal, apart from any governed person's. .NET:
    `LocalAgentBackend`."""

    def __init__(self, settings: LocalBackendSettings) -> None:
        self._settings = settings
        self._principal = AgentPrincipal(STANDALONE_ID, STANDALONE_ID, settings.definition.slug, None)
        self._language: str | None = None
        self._language_read = False

    @property
    def connection(self) -> AgentConnection:
        return AgentConnection.STANDALONE

    @property
    def server_client(self) -> FadenstackClient | None:
        return None

    @property
    def chat(self) -> ChatStreamer:
        return self._settings.chat

    @property
    def endpoint_url(self) -> httpx2.URL | None:
        """The endpoint's base, when the agent talks to one (not for a host's own streamer). TypeScript: `endpointUrl`."""
        endpoint = self._settings.endpoint
        return None if endpoint is None else httpx2.URL(str(endpoint.base_url))

    @property
    def dialect_name(self) -> str | None:
        """The name of the endpoint's dialect (`ollama`, `vllm`, `openai-compatible` where none was given); None for a host's
        own streamer. TypeScript: `dialectName`."""
        endpoint = self._settings.endpoint
        if endpoint is None:
            return None
        return (endpoint.dialect if endpoint.dialect is not None else EndpointDialect.OPEN_AI_COMPATIBLE).name

    @property
    def server(self) -> EndpointServer:
        """The kind of server: the check's word, else by the endpoint's host and dialect; unknown for a host's own streamer."""
        report = self._settings.report
        if report is not None and report.server != EndpointServer.UNKNOWN:
            return report.server
        endpoint = self._settings.endpoint
        return EndpointCheck.server_of(endpoint) if endpoint is not None else EndpointServer.UNKNOWN

    @property
    def watermark(self) -> EndpointWatermarkStatus:
        """Whether the connection marks text (F03 item 8): the check's word when the app gave its report, else the sourced table
        by the endpoint's host and dialect; unknown for a host's own streamer."""
        report = self._settings.report
        if report is not None:
            return report.watermark
        endpoint = self._settings.endpoint
        if endpoint is not None:
            return EndpointCheck.watermark_of(endpoint)
        return TextWatermarks.for_(EndpointServer.UNKNOWN, None, False, None)

    @property
    def accepts_events(self) -> bool:
        return False

    async def get_profile(self) -> AgentProfile:
        definition = self._settings.definition
        endpoint = self._settings.endpoint
        report = self._settings.report
        options = self._settings.options
        # Whether the model runs in this network: the desktop's screen pictures read it. A host's own streamer: unknown, so
        # external (fail closed). A name is resolved as .NET resolves it (see the module docstring).
        if endpoint is None:
            residency = "external"
        else:
            url = self.endpoint_url
            scope = await host_scope(url.host if url is not None else "", endpoint.resolve)
            residency = "external" if scope == AddressScope.PUBLIC else "private"
        ui: dict[str, object] = {**(definition.ui or {}), "model_residency": residency}
        dialect = None
        if endpoint is not None:
            dialect = endpoint.dialect if endpoint.dialect is not None else EndpointDialect.OPEN_AI_COMPATIBLE
        thinking = _reasoning_ui(dialect, report)
        if thinking is not None:
            own = ui.get("reasoning")
            ui["reasoning"] = {**(own if isinstance(own, dict) else {}), **thinking}  # pyright: ignore[reportUnknownVariableType]
        vision = options.vision if options is not None and options.vision is not None else (report.vision if report else None)
        return AgentProfile(
            principal=AgentPrincipal(
                self._principal.tenant_id, self._principal.user_id, self._principal.agent_id, self._principal.device_id
            ),
            id=definition.slug,
            slug=definition.slug,
            name=definition.name,
            version=None,
            draft=False,
            model=endpoint.model if endpoint is not None and endpoint.model else ((report.model if report else None) or None),
            vision=vision,
            # The window the check measured (the person's setting, else the server's running one): the history budget follows it
            # (rc.4).
            context_length=report.context_length if report is not None and (report.context_length or 0) > 0 else None,
            # A model that reasons anyway gets the reasoning reserve (rc.4).
            thinks_when_off=report.thinks_when_off if report is not None else None,
            images=False,  # pictures in standalone wait for D17 (owner, 14 Nov)
            enabled=True,
            skills=False,  # no server list; local skills come with F04
            instructions_sha256=await bytes_sha256(definition.instructions.encode("utf-8")),
            host_tool_contract=list(definition.host_tool_contract),
            server_tools=None,
            knowledge=[],
            # Standalone: the person decides per server; this computer's policy can still forbid it (the agent narrows the
            # profile).
            local_mcp=LocalMcpSettings(
                mode="allow" if options is not None and options.local_mcp else "disable",
                developer_mode=False,
                plain_http=PlainHttpMode.ALLOW,
            ),
            local_skills=LocalSkillsSettings(
                mode="disable" if options is not None and not options.local_skills else "allow", developer_mode=False
            ),
            # Ask to start, Auto at most: no local Bypass (D4 later).
            tool_modes=ToolModeSettings(
                default=ToolMode.ASK, ceiling=ToolMode.AUTO, max=ToolMode.AUTO, open_world_enforced=False
            ),
            # No `approvals` block: no grants, so no Bypass and no grant card.
            approvals=None,
            ui=ui,
            extensions={},
            required_client_modules=[],
            edition=STANDALONE_ID,
            features=[],  # no grants, no Bypass, no dispatch check
            user=UserSettings(language=await self._read_language()),
        )

    # ---- the user's language: on the device, in the host's store when it gave one ----

    async def _read_language(self) -> str | None:
        store = self._settings.options.language_store if self._settings.options is not None else None
        if store is None:
            try:
                return self._read_file()  # read each time, as .NET does: another app on the device may have changed it
            except OSError:
                return None  # an unreadable file is no language
        if self._language_read:
            return self._language
        kept: str | None = None
        try:
            value = store.read()
            if inspect.isawaitable(value):
                value = await value
            text = value.strip(_JS_WHITESPACE) if isinstance(value, str) else ""
            kept = text if _is_language(text) else None
        except Exception:
            kept = None  # an unreadable store is no language, as an unreadable file is in .NET
        self._language = kept
        self._language_read = True
        return kept

    @staticmethod
    def _read_file() -> str | None:
        path = os.path.join(paths.user_folder(STANDALONE_ID), _LANGUAGE_FILE)
        if not os.path.isfile(path):
            return None
        try:
            with open(path, encoding="utf-8") as stream:
                text = stream.read().strip(_JS_WHITESPACE)
        except UnicodeDecodeError:
            return None
        return text if _is_language(text) else None

    @staticmethod
    def _write_file(language: str | None) -> None:
        if language is None:
            path = os.path.join(paths.user_folder(STANDALONE_ID), _LANGUAGE_FILE)
            if os.path.isfile(path):
                os.remove(path)
            return
        paths.user(STANDALONE_ID)  # the folder, made owner-only
        write_owner_only(os.path.join(paths.user_folder(STANDALONE_ID), _LANGUAGE_FILE), language.encode("utf-8"))

    async def set_user_language(self, language: str | None) -> str | None:
        """Keeps the language the person picked (a BCP 47 tag; None forgets it), on the device. Raises `ValueError` for text that
        is no tag. TypeScript: `setUserLanguage`."""
        tag = language.strip(_JS_WHITESPACE) if language is not None else ""
        if len(tag) > 0 and not _is_language(tag):
            raise ValueError("A language is a BCP 47 tag, such as de or zh-Hans.")
        kept = tag if len(tag) > 0 else None
        store = self._settings.options.language_store if self._settings.options is not None else None
        if store is not None:
            result = store.write(kept)
            if inspect.isawaitable(result):
                await result
        else:
            self._write_file(kept)
        self._language = kept
        self._language_read = True
        return kept

    # ---- what a server does and standalone has not ----

    async def report(self, events: Sequence[AgentClientEvent]) -> None:
        return None

    async def report_manifest(self, manifest: AppManifest) -> ManifestReportResult:
        return ManifestReportResult(sha256="", is_new=False)

    async def list_skills(self, *, query: str | None = None, limit: int | None = None) -> SkillList:
        return SkillList(available=False, skills=[])

    async def list_tools(self) -> list[AgentToolInfo] | None:
        return []

    async def answer_approval(
        self, approval_id: str, approved: bool, scope: AnswerScope, arguments_sha256: str | None = None
    ) -> None:
        raise _no_server("a gateway approval")

    async def check_host_tool(self, check: HostToolCheck) -> HostToolDecision:
        """Never a blanket allow: without a server there is no central word, and the local class and floor decide."""
        return HostToolDecision(
            decision=HostToolDecisionKind.DENY,
            tool_class=ToolClass.UNKNOWN,
            effective_tool_mode=ToolMode.OFF,
            required_by_rule=False,
            message="There is no server to check host tools with.",
            profile_stamp="",
            arguments_stamp="",
            decision_stamp="",
            principal=AgentPrincipal(
                self._principal.tenant_id, self._principal.user_id, self._principal.agent_id, self._principal.device_id
            ),
        )

    async def create_grant(
        self, request: GrantRequest, *, conversation_id: str | None = None, step_up_proof: str | None = None
    ) -> AgentGrant:
        raise _no_server("grants")

    async def report_grant(self, id: str, calls: Sequence[str]) -> GrantReport:
        raise _no_server("grants")

    async def get_grant(self, id: str) -> AgentGrant:
        raise _no_server("grants")

    async def extend_grant(self, id: str, extension: GrantExtension) -> AgentGrant:
        raise _no_server("grants")

    async def revoke_grant(self, id: str) -> AgentGrant:
        raise _no_server("grants")

    async def pause_grant(self, id: str) -> AgentGrant:
        raise _no_server("grants")

    async def resume_grant(self, id: str) -> AgentGrant:
        raise _no_server("grants")

    async def list_grants(self) -> GrantList:
        raise _no_server("grants")

    async def start_step_up(self, longest_minutes: int | None = None, client_version: str | None = None) -> StepUpStarted:
        raise _no_server("a second sign-in")

    async def poll_step_up(self, step_up_code: str) -> StepUpPoll:
        raise _no_server("a second sign-in")
