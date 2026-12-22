"""A Fadenstack server in a box, for tests and demos: the backend's sign-in and agent tokens, and the gateway's agent routes
(profile, chat completions with events, events, approvals), with a scripted model. It checks what the real server checks --
tokens, grants, the host tool contract, event fields -- so an SDK bug shows here before it shows against a server.

TypeScript: `@fadenstack/testing` `fakeGateway.ts`. Where TypeScript has `fetch`, the fake has `transport` (an
`httpx2.MockTransport` over `handle`). Times are aware UTC `datetime`s (TypeScript: ms since the epoch) and durations
`timedelta`s (`accessTtlSeconds` is `access_ttl`, `delayMs` is `delay`). Option objects are keyword arguments, and the nested
shapes of a reply or an agent are `TypedDict`s with the wire's keys in `snake_case`. A fake model's `messages` are the
request's own JSON (dicts), where TypeScript types them as `ChatMessage`.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import re
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal, Required, TypedDict, cast
from urllib.parse import parse_qsl, unquote

import httpx2

from fadenstack.client.auth.pairing import PairingClient
from fadenstack.client.chat.types import JsonSchema, ToolDefinition
from fadenstack.client.provenance.contract import (
    DEFAULT_PROVENANCE_POLICY,
    MARK_LAYERS,
    PLACEMENT_FAILURE,
    PROVENANCE_CONTRACT,
    REASON_CODES,
    EditKind,
    GenerationReceipt,
    PlacementReport,
    ProvenancePolicy,
    SignedRecord,
    WatermarkStatus,
    digital_source_type,
    is_edit_kind,
)
from fadenstack.client.provenance.hash import bytes_sha256, text_sha256
from fadenstack.client.provenance.receipts import RECEIPT_HEADER
from fadenstack.client.tools.tool_modes import ToolClass, decide_tool, parse_tool_class, parse_tool_mode
from fadenstack.testing.fake_grants import FakeGrants, FakeGrantsOptions

__all__ = [
    "CapturedRequest",
    "FakeAgent",
    "FakeApprovalAnswer",
    "FakeBuiltinSkills",
    "FakeContractEntry",
    "FakeCreatedAgent",
    "FakeGateway",
    "FakeListener",
    "FakeLocalSkills",
    "FakeManifest",
    "FakeModel",
    "FakeModelRequest",
    "FakePairing",
    "FakePairingOptions",
    "FakePlacement",
    "FakeProvenanceOptions",
    "FakeReply",
    "FakeServerTool",
    "FakeSignIn",
    "FakeSignedRecord",
    "FakeSkill",
    "FakeToolRule",
    "FakeUser",
    "last_tool_results",
    "last_user_text",
]

Wire = dict[str, Any]

_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_UNSET: Final = object()
_ID_PATTERN: Final = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_SLUG: Final = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
_TOOL_NAME: Final = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_LANGUAGE_TAG: Final = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8}){0,3}")
_ROUTE: Final = re.compile(
    r"/v1/agents/([^/]+)/(profile|user|skills|tools|chat/completions|images/generations|events|manifest|approvals/([^/]+)"
    r"|provenance/(policy|records|placements|verify)|grants((?:/[^/]+){0,2}))"
)
_ARGUMENTS_SHA256_FEATURE: Final = "client_events.arguments_sha256"
"""The feature that lets a client send `arguments_sha256`."""

# The fields the real gateway accepts per event type (`extra=forbid`): anything else is a 422.
_EVENT_FIELDS: Final[dict[str, tuple[str, ...]]] = {
    "tool.executed": ("tool", "source", "server", "duration_ms", "outcome"),
    "approval.decided": ("tool", "decision", "wait_ms", "scope", "grant_id"),
    "local_mcp.attached": ("label", "command", "url", "tools"),
    "local_mcp.plain_http": ("source", "state"),
    "session.stats": ("turns", "compactions", "retention_sessions", "retention_days"),
}
_EVENT_COMMON: Final = ("type", "occurred_at", "conversation_id")

# The agent SDKs' own tools as core 0.7.1 knows them (`tool_classes.SDK_TOOLS`, core b8d54846): `find_tool`, `load_skill` and
# `read_skill_resource` read; `web_search` read and open-world (it asks below Auto); `run_skill_script` no class. An admin's
# rule or the contract still decides the class, after which `web_search` keeps its open-world mark.
_SDK_TOOLS: Final[dict[str, tuple[ToolClass, bool]]] = {
    "find_tool": (ToolClass.READ, False),
    "read_result": (ToolClass.READ, False),  # sdk 0.3.1-rc.4: an earlier result of the chat read back; core 0.7.2 takes the name
    "load_skill": (ToolClass.READ, False),
    "read_skill_resource": (ToolClass.READ, False),
    "web_search": (ToolClass.READ, True),
    "run_skill_script": (ToolClass.UNKNOWN, False),
}

_FAKE_CERTIFICATE: Final = "-----BEGIN CERTIFICATE-----\nZmFrZSBjZXJ0aWZpY2F0ZQ==\n-----END CERTIFICATE-----\n"
"""Not a certificate: what the fake's anchors list in place of one."""


# -- what a test gives the fake ---------------------------------------------------------------------------


@dataclass(slots=True)
class FakeUser:
    """A user the fake server knows."""

    email: str
    password: str
    id: str | None = None
    agents: list[str] | None = None
    """The agents granted to the user (slugs); all of them when not given."""
    developer_mode: bool = False
    creates_agents: bool = False
    """Has `agents:create`: may create agents (`POST /api/agents`), which they then maintain."""
    language: str | None = None
    """The language the user picked for every client (`user.language` in the profile); `PATCH .../user` changes it."""


class FakeContractEntry(TypedDict, total=False):
    """One entry of the host tool contract, as the server keeps it."""

    name: Required[str]
    risk: Literal["read", "write", "destructive"]
    approval: str
    target_type: str
    target_argument: str


class FakeLocalSkills(TypedDict, total=False):
    mode: str
    developer_mode: bool


class FakeBuiltinSkills(TypedDict, total=False):
    mode: str


class FakeSkill(TypedDict, total=False):
    slug: Required[str]
    name: str
    description: str
    activation: str


class FakeServerTool(TypedDict, total=False):
    name: Required[str]
    server: str
    description: str
    allowed: bool
    enabled: bool


@dataclass(slots=True)
class FakeAgent:
    """An agent the fake server serves."""

    slug: str
    name: str | None = None
    id: str | None = None
    version: int | None = None
    model: str | None = None
    contract: list[FakeContractEntry] | None = None
    """The host tool contract, as the server keeps it. Empty: no restriction."""
    ui: dict[str, Any] | None = None
    local_mcp_mode: Literal["disable", "allow"] | None = None
    local_mcp_plain_http: Literal["allow", "deny"] | None = None
    """The profile's `local_mcp.plain_http` (core 0.7.1rc19); not sent at all unless set, as an older server."""
    local_skills: FakeLocalSkills | None = None
    """The profile's `local_skills`, as the wire carries it (core 0.7.1); `mode` is left out when absent. Not sent at all
    unless set, as an older server."""
    builtin_skills: FakeBuiltinSkills | None = None
    """The profile's `builtin_skills` (sdk 0.3.1); `mode` is left out when absent. Not sent at all unless set, as an older
    server."""
    ceiling: Literal["off", "read_only", "ask", "auto"] | None = None
    """A tool-mode ceiling, as an administrator's rules set it."""
    default_level: str | None = None
    """The agent version's default level (`tool_modes.default`; `ask` unless set). Any string, as a later server may send."""
    max_level: str | None = None
    """The agent version's highest level (`tool_modes.max`; not sent unless set, as an older server). Any string."""
    required_client_modules: list[str] | None = None
    local_retention: object = _UNSET
    """The profile's `local_retention`, as the wire carries it (any JSON: a test may send an invalid one); not sent when left
    out."""
    vision: bool | None = None
    """Whether its model sees pictures (`vision` in the profile); not said by default, as an older server."""
    context_length: int | None = None
    """The profile's `context_length` (core 0.7.2: the model's window in tokens, the smallest over its instances); not sent at
    all unless set, as an older server. The SDK's history budget follows it (sdk 0.3.1-rc.4). .NET test kit:
    `Gateway.ContextLength`."""
    thinks_when_off: bool | None = None
    """The profile's `thinks_when_off` (the model reasons even when told not to); not sent unless set. .NET test kit:
    `Gateway.ThinksWhenOff`."""
    images: bool | None = None
    """The profile's `images` (whether the server has an image model for the agent's tools); false unless set, as core 0.7.1
    says it always. The images route answers as core 0.7.1 does whatever this says: 403, `invalid_request_error`,
    `images_disabled`."""
    skills: list[FakeSkill] | None = None
    """The skills its users can pick (`GET .../skills`; the profile says `skills: true`). Without it the server has no skills
    module: the route answers `available: false`."""
    server_tools: list[FakeServerTool] | None = None
    """The organisation's MCP tools the server lists for this agent (`GET /v1/agents/{agent}/tools`: names, servers, whether
    allowed and switched on). Without it the route answers 404, as a server from before the list does."""
    provenance_policy: ProvenancePolicy | None = None
    """Its marking policy, over the server's (`provenance.policy`): `GET .../provenance/policy` answers with both."""


@dataclass(frozen=True, slots=True)
class FakeProvenanceOptions:
    """The server's provenance module, as the agents' routes show it: the policy, signed records, placement reports, the
    anchors and the detector. On by default; receipts on chat answers only when `receipts` is on."""

    enabled: bool = True
    """False: a server without the module, whose provenance routes answer 404."""
    down: bool = False
    """The module's service is not running: its routes answer 503 and streamed answers end with an unsigned receipt."""
    receipts: bool = False
    """Chat answers carry receipts: a streamed one ends with a `faden.provenance` event, one that was not streamed names its
    receipt in `x-faden-provenance`. Off by default, so a turn's events are only the model's."""
    policy: ProvenancePolicy | None = None
    """The server's policy; the contract's defaults where it says nothing."""
    watermark: WatermarkStatus | None = None
    """What receipts say about the watermark (default: none, the runtime does not watermark)."""


@dataclass(slots=True)
class FakeModelRequest:
    """One model call, as the fake model sees it."""

    agent: str
    messages: list[dict[str, Any]]
    tools: list[ToolDefinition]
    stream: bool
    tool_mode: str | None
    conversation_id: str | None
    turn_id: str | None
    body: dict[str, Any]


class FakeToolCall(TypedDict, total=False):
    name: Required[str]
    arguments: dict[str, Any] | str
    id: str


class FakeBadRequest(TypedDict, total=False):
    code: Required[str]
    message: str
    param: str


class FakeRefusal(TypedDict, total=False):
    stage: Required[Literal["input", "output"]]
    message: Required[str]
    decision_id: str
    category: str


class FakeArgumentsEvent(TypedDict, total=False):
    """What core 0.7.1 rc22 adds to the event of a call it holds: `arguments` (the call's text, cut at 8000 characters),
    `arguments_truncated` (only when it was cut) and `arguments_sha256` (of the whole text). An older gateway sends none."""

    arguments: str
    arguments_truncated: Literal[True]
    arguments_sha256: str


class FakeGatewayToolApproval(TypedDict, total=False):
    """It waits for the client's answer. `rule` (whether an admin's rule asks), `tool_class` and `open_world` (the gateway
    holds the tool open-world, from 0.7.1) are sent when given, as a current gateway sends them; without them the event is an
    older gateway's."""

    message: str
    timeout: timedelta
    rule: bool
    tool_class: str
    open_world: bool
    arguments_event: FakeArgumentsEvent


class FakeGatewayTool(TypedDict, total=False):
    """A tool the gateway runs itself before the answer: start and end events, the round to keep. With `approval`, it first
    waits for the client's answer (`faden.approval_required`)."""

    name: Required[str]
    call_id: str
    """The call's id (default `gw-<n>`), for a test that has a grant cover it."""
    arguments: dict[str, Any]
    result: str
    approval: FakeGatewayToolApproval


class FakeDeniedTool(TypedDict, total=False):
    name: Required[str]
    message: Required[str]
    call_id: str


class FakeUsage(TypedDict):
    prompt: int
    completion: int


class FakeStreamError(TypedDict, total=False):
    message: Required[str]
    code: str


class FakeRateLimit(TypedDict, total=False):
    retry_after: timedelta
    code: str
    message: str


class FakeReceiptOptions(TypedDict, total=False):
    unsigned: bool
    watermark: WatermarkStatus


@dataclass(slots=True)
class FakeReply:
    """What the fake model answers. Parts are sent in this order: events, gateway tool, reasoning, text, tool calls."""

    text: str | None = None
    reasoning: str | None = None
    tool_calls: list[FakeToolCall] | None = None
    events: list[dict[str, Any]] | None = None
    """Raw gateway events (`event: faden`) sent first, e.g. citations or a PII notice."""
    bad_request: FakeBadRequest | None = None
    """The gateway refuses the request as malformed: a 400 `invalid_request_error` with this code (core 0.7.1 rc23:
    `picture_type_not_allowed`, `picture_missing`, `embeds_not_allowed`)."""
    refuse: FakeRefusal | None = None
    """The gateway refuses: the prompt (422) or the answer (`faden.governance`, finish `content_filter`)."""
    gateway_tool: FakeGatewayTool | None = None
    denied_tool: FakeDeniedTool | None = None
    """A client tool the gateway refuses (`faden.tool_denied`), e.g. by a tool rule."""
    usage: FakeUsage | None = None
    stream_error: FakeStreamError | None = None
    """A stream error after the text (the answer broke off)."""
    finish: str | None = None
    """The finish reason, in place of the one its parts give (`tool_calls` or `stop`): `length` for a model out of tokens."""
    rate_limit: FakeRateLimit | None = None
    """A rate limit (429) instead of an answer."""
    delay: timedelta | None = None
    """Time between chunks."""
    receipt: Literal[False] | FakeReceiptOptions | None = None
    """This answer's receipt, when the server sends receipts (`provenance.receipts`): False sends none, `unsigned` one the
    server could not sign, `watermark` what it says about the watermark."""


FakeModel = Callable[[FakeModelRequest], FakeReply | Awaitable[FakeReply]]
"""What answers a model call."""


@dataclass(frozen=True, slots=True)
class FakeToolRule:
    """An admin's tool rule, as the gateway applies it: the first whose pattern (`*` for any characters) matches."""

    pattern: str
    action: Literal["deny", "approval_required"]
    message: str


@dataclass(frozen=True, slots=True)
class FakePairingOptions:
    """How the fake server pairs."""

    unsupported: Literal[404, 405] | None = None
    """An older server: the status the pairing routes answer (404 or 405)."""
    interval: int = 5
    """Seconds between polls the server asks for."""
    expires_in: int = 600
    """Seconds a code lives."""
    slow_down: tuple[int, ...] | None = None
    """The polls (counted from 1, per pairing) the server answers `slow_down`."""
    page_origin: str | None = None
    """Names this origin for the console page instead of the server's own: a hostile or misconfigured server."""
    start_limit: int | None = None
    """The starts one address may make before the server answers 429 (default: no limit)."""
    ignore_agents: bool = False
    """An older 0.7.1 candidate: the start ignores `agents` (only the first agent is stored and redeemable, the answer has no
    `agents`)."""


@dataclass(frozen=True, slots=True)
class FakePairing:
    """A pairing the fake server started, for assertions."""

    pairing_code: str
    """The secret the app polls with; a test checks it never reaches a log or a page."""
    user_code: str
    agent: str
    agents: tuple[str, ...]
    """Every agent the pairing names, the first included."""
    redeemed: tuple[str, ...]
    """The agents whose tokens were collected."""
    device_label: str | None
    client: PairingClient
    state: Literal["pending", "approved", "denied", "consumed"]
    polls: int
    """How often the app polled."""


@dataclass(frozen=True, slots=True)
class FakeSignedRecord:
    """A record the fake server signed, with the agent and the request it was signed for."""

    agent: str
    request: dict[str, Any]
    signed: SignedRecord


@dataclass(frozen=True, slots=True)
class CapturedRequest:
    """A request the fake server got."""

    method: str
    path: str
    headers: dict[str, str]
    body: object


@dataclass(frozen=True, slots=True)
class FakeSignIn:
    """A device signed in, for assertions."""

    device_id: str
    agent: str
    user_id: str
    label: str | None
    revoked: bool


@dataclass(frozen=True, slots=True)
class FakeCreatedAgent:
    """An agent created through the API, by whom, with the body sent."""

    slug: str
    by: str
    body: dict[str, Any]


@dataclass(frozen=True, slots=True)
class FakeApprovalAnswer:
    """An answer to a gateway approval."""

    approval_id: str
    approved: bool
    arguments_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class FakeManifest:
    """A manifest an app sent (`PUT /v1/agents/{agent}/manifest`), as sent."""

    agent: str
    manifest: dict[str, Any]


@dataclass(frozen=True, slots=True)
class FakePlacement:
    """A placement report a client sent."""

    agent: str
    report: PlacementReport


@dataclass(frozen=True, slots=True)
class FakeListener:
    """The fake served over HTTP on this machine."""

    url: str
    close: Callable[[], Awaitable[None]]


@dataclass(slots=True)
class _PairingRow:
    pairing_code: str
    user_code: str
    agent: str
    agents: list[str]
    device_label: str | None
    client: PairingClient
    expires_at: datetime
    state: Literal["pending", "approved", "denied", "consumed"] = "pending"
    polls: int = 0
    redeemed: list[str] = field(default_factory=list[str])
    user_id: str | None = None
    approved_agents: list[str] | None = None
    """The agents the approval covers (set at approval)."""


@dataclass(slots=True)
class _SignIn:
    device_id: str
    user_id: str
    agent: str
    label: str | None
    access: str = ""
    access_expires: datetime = _EPOCH
    refresh: str = ""
    refresh_expires: datetime = _EPOCH
    revoked: bool = False
    spent: set[str] = field(default_factory=set[str])
    """Refresh tokens already used: a replay ends the sign-in."""


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    """`Date.toISOString()`: UTC, milliseconds, a `Z`."""
    utc = moment.astimezone(UTC)
    return f"{utc.year:04d}-{utc:%m-%dT%H:%M:%S}.{utc.microsecond // 1000:03d}Z"


class FakeGateway:
    """A Fadenstack server in a box, for tests and demos: the backend's sign-in and agent tokens, and the gateway's agent routes
    (profile, chat completions with events, events, approvals), with a scripted model. It checks what the real server checks
    -- tokens, grants, the host tool contract, event fields -- so an SDK bug shows here before it shows against a server.

    `transport` is an `httpx2.MockTransport` over `handle`: give it to the client (TypeScript: `fetch`)."""

    def __init__(  # noqa: PLR0915 -- one place for what a test can set
        self,
        *,
        features: Sequence[str] = (),
        agents: Sequence[FakeAgent] | None = None,
        users: Sequence[FakeUser] | None = None,
        model: FakeModel | None = None,
        server_url: str = "https://faden.test",
        access_ttl: timedelta | None = None,
        refresh_ttl: timedelta | None = None,
        chunk_size: int = 6,
        now: Callable[[], datetime] = _now,
        models: Sequence[str] | None = None,
        tool_rules: Sequence[FakeToolRule] = (),
        provenance: FakeProvenanceOptions | None = None,
        grants: FakeGrantsOptions | bool = False,
        principal: bool = False,
        pairing: FakePairingOptions | bool = False,
    ) -> None:
        """
        `features`: more features the profile lists (`approvals.idempotent`, ...), after the ones the fake always has.
        `server_url`: the URL the in-process transport answers for (default `https://faden.test`). `access_ttl` and
        `refresh_ttl`: how long tokens live (5 minutes and a day). `chunk_size`: characters per streamed text chunk.
        `models`: the chat models `GET /v1/models` lists for a signed-in user (default `["fake-model"]`). `tool_rules`: the
        tenant's tool rules. As the gateway does: a tool a deny rule covers is not offered; a call of the client's own tool
        that a rule says needs approval is marked (`faden.approval_required` without an approval id, `rule: true`), and such
        a tool is not offered to a client that does not read events. `grants`: grants held by the server
        (`approval_scopes.grant`): the routes under `/v1/agents/{agent}/grants` and the second sign-in, for the first agent;
        `gateway.grants` is the server's side of them. Off by default: an older server. `principal`: the profile names the
        signed-in user and device, as a 0.7 server does. On with `grants`. `pairing`: sign-in by pairing (RFC 8628:
        `POST /api/agent-tokens/pairings`, `.../pairings/token`), as core 0.7.1 serves it. Off by default: an older server
        answers 404; `FakePairingOptions(unsupported=405)` is core 0.7.0, whose route of the same path takes another method.
        `gateway.pairings` is the server's side; `approve_pairing` is the person in the console.
        """
        self._features = tuple(features)
        self._models = list(models) if models is not None else ["fake-model"]
        self._tool_rules = tuple(tool_rules)
        self._provenance = provenance
        self._principal = principal
        self._pairing_options: FakePairingOptions | None = (
            FakePairingOptions() if pairing is True else pairing if isinstance(pairing, FakePairingOptions) else None
        )
        self._access_ttl = access_ttl if access_ttl is not None else timedelta(seconds=300)
        self._refresh_ttl = refresh_ttl if refresh_ttl is not None else timedelta(seconds=86_400)
        self._chunk_size = chunk_size
        self._clock = now
        self.server_url: str = server_url.rstrip("/")
        self.requests: list[CapturedRequest] = []
        """Every request, in order."""
        self.model_calls: list[FakeModelRequest] = []
        """Every model call."""
        self._off = False
        self.off_at = 0
        """How many requests were recorded when the switch was turned (`turn_off`)."""
        self.reported: list[dict[str, Any]] = []
        """The events clients reported, as sent."""
        self.manifests: list[FakeManifest] = []
        """The manifests apps sent (`PUT /v1/agents/{agent}/manifest`), as sent."""
        self.held_tools: list[str] = []
        """Tools the gateway held back from requests because the contract does not list them."""
        self.created_agents: list[FakeCreatedAgent] = []
        """Agents created through the API, by whom, with the body sent."""
        self.approvals: list[FakeApprovalAnswer] = []
        """Answers to gateway approvals."""
        self.provenance_records: list[FakeSignedRecord] = []
        """The records the server signed for placements, in order."""
        self.placements: list[FakePlacement] = []
        """The placement reports clients sent, as sent."""
        self.receipts: list[GenerationReceipt] = []
        """The receipts chat answers carried, in order."""
        self._provenance_down = provenance.down if provenance is not None else False
        self._provenance_off = False
        self._provenance_policy_down = False
        listed = list(agents) if agents is not None else [FakeAgent(slug="test-agent")]
        self._agents: dict[str, FakeAgent] = {}
        for i, a in enumerate(listed):
            self._agents[a.slug] = replace(
                a,
                name=a.name if a.name is not None else a.slug,
                id=a.id if a.id is not None else f"agent-{i + 1}",
                version=a.version if a.version is not None else 1,
            )
        given = list(users) if users is not None else [FakeUser(email="user@example.com", password="secret")]  # noqa: S106 -- the fake's own user
        self._users: list[FakeUser] = [replace(u, id=u.id if u.id is not None else f"user-{i + 1}") for i, u in enumerate(given)]
        self._sign_ins: list[_SignIn] = []
        self._pairings: list[_PairingRow] = []
        self._pairing_starts = 0
        self._logins: dict[str, str] = {}
        self._pending_approvals: dict[str, Callable[[bool], None]] = {}
        self._model: FakeModel = model if model is not None else (lambda _r: FakeReply(text="Hello from the fake gateway."))
        self._counter = 0
        self.grants: FakeGrants | None = None
        """The server's grants, when `grants` is on."""
        if grants:
            first = self._agents[listed[0].slug]
            assert first.id is not None  # noqa: S101 -- filled in above
            assert first.version is not None  # noqa: S101
            self.grants = FakeGrants(first.id, first.version, grants if isinstance(grants, FakeGrantsOptions) else None)
        self.transport: httpx2.MockTransport = httpx2.MockTransport(self.handle)
        """An in-process transport that answers for `server_url` (TypeScript: `fetch`)."""

    # -- what a test may change or read -----------------------------------------------------------------

    def device_of(self, agent: str) -> dict[str, Any] | None:
        """The `device` block of the latest manifest an agent sent (`os`, `app_version`, `plugins`, `mcp_programs`), as sent;
        None when it sent none. Checked like core 0.7.1 does (limits, lowercase hex): a block that does not fit is a 400."""
        for item in reversed(self.manifests):
            if item.agent == agent:
                return _as_dict(item.manifest.get("device"))
        return None

    def update_agent(self, slug: str, **change: object) -> None:
        """Changes what an agent is served as from now on (its ceiling, its contract...), as a new version or an admin would."""
        agent = self._agents.get(slug)
        if agent is None:
            raise LookupError(f"No agent {slug}.")
        for name, value in change.items():
            if not hasattr(agent, name):
                raise TypeError(f"An agent has no field {name}.")
            setattr(agent, name, value)

    def accept_approvals(self, *ids: str) -> None:
        """Makes the approval ids answerable (200) although no gateway tool waits on them, as a test that sends the events
        itself needs."""
        for approval_id in ids:
            self._pending_approvals[approval_id] = lambda _approved: None

    def set_model(self, model: FakeModel) -> None:
        """Replaces the model."""
        self._model = model

    def set_provenance_down(self, down: bool) -> None:
        """Stops or starts the provenance module's service (`provenance.down`)."""
        self._provenance_down = down

    def set_provenance_policy_down(self, down: bool) -> None:
        """Only the provenance policy route fails (503): records are still signed. TypeScript: `setProvenancePolicyDown`."""
        self._provenance_policy_down = down

    def set_provenance_off(self, off: bool) -> None:
        """Switches marking off as an administrator does: the provenance routes answer 503 `provenance_off`, as the gateway does.
        TypeScript: `setProvenanceOff`."""
        self._provenance_off = off

    def revoke(self, device_id: str | None = None) -> None:
        """Ends every sign-in (or one device's), as revoking a grant does."""
        for s in self._sign_ins:
            if not device_id or s.device_id == device_id:
                s.revoked = True

    def expire_access_tokens(self) -> None:
        """Makes every access token expire now, so the next request refreshes."""
        for s in self._sign_ins:
            s.access_expires = _EPOCH

    @property
    def sign_ins(self) -> list[FakeSignIn]:
        """The devices signed in, for assertions."""
        return [FakeSignIn(s.device_id, s.agent, s.user_id, s.label, s.revoked) for s in self._sign_ins]

    @property
    def pairings(self) -> list[FakePairing]:
        """The pairings started, in order (see the `pairing` option)."""
        return [
            FakePairing(
                p.pairing_code,
                p.user_code,
                p.agent,
                tuple(p.agents),
                tuple(p.redeemed),
                p.device_label,
                p.client,
                p.state,
                p.polls,
            )
            for p in self._pairings
        ]

    def approve_pairing(self, email: str | None = None, user_code: str | None = None, refuse: Sequence[str] = ()) -> None:
        """The person approves the newest pending pairing (or the one with `user_code`) in the console, as `email`. One
        approval covers every agent the pairing names except those in `refuse` (agents the person may not use)."""
        wanted = email if email is not None else self._users[0].email
        user = next((u for u in self._users if u.email == wanted), None)
        if user is None:
            raise LookupError(f"No user {wanted}.")
        row = self._pending_pairing(user_code)
        row.state = "approved"
        row.user_id = user.id
        row.approved_agents = [a for a in row.agents if a not in refuse]

    def deny_pairing(self, user_code: str | None = None) -> None:
        """The person denies the newest pending pairing (or the one with `user_code`)."""
        self._pending_pairing(user_code).state = "denied"

    def expire_pairings(self) -> None:
        """Every pending pairing's code runs out now."""
        for p in self._pairings:
            p.expires_at = _EPOCH

    def _pending_pairing(self, user_code: str | None) -> _PairingRow:
        for p in reversed(self._pairings):
            if p.state == "pending" and (user_code is None or p.user_code == user_code):
                return p
        raise LookupError("No pending pairing.")

    def language_of(self, email: str) -> str | None:
        """The language a user picked for every client, as the server keeps it."""
        return next((u.language for u in self._users if u.email == email), None)

    def turn_off(self) -> FakeGateway:
        """The off-switch (core 0.7.1): every agent route but the profile, the events, the manifest and `DELETE` of a grant
        answers 403 `agent_disabled`, the profile says `enabled: false`, and the grants end with `revoked_by:
        agent_turned_off`. Someone the agent does not let in still hears the refusal of the sign-in first. .NET: the test
        gateway's `TurnOff()`."""
        self._off = True
        self.off_at = len(self.requests)
        if self.grants is not None:
            self.grants.end_all("agent_turned_off")
        return self

    def turn_on(self) -> FakeGateway:
        """The agent is turned on again: the routes answer, the profile says `enabled: true`."""
        self._off = False
        return self

    @property
    def is_off(self) -> bool:
        """Whether the agent is turned off."""
        return self._off

    def refused_while_off(self, from_: int = 0) -> list[CapturedRequest]:
        """The requests to agent routes the off-switch refuses, recorded since `from_` requests."""
        out: list[CapturedRequest] = []
        for r in self.requests[from_:]:
            match = re.fullmatch(r"/v1/agents/[^/]+/(.*)", r.path)
            if match is not None and self._refuses_while_off(r.method, match.group(1)):
                out.append(r)
        return out

    @staticmethod
    def _refuses_while_off(method: str, route: str) -> bool:
        if (
            (method == "GET" and route == "profile")
            or (method == "POST" and route == "events")
            or (method == "PUT" and route == "manifest")
        ):
            return False
        return not (method == "DELETE" and route.startswith("grants/"))

    # -- the transport ----------------------------------------------------------------------------------

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        """Answers one request."""
        await request.aread()
        path = _path_of(request)
        text = "" if request.method in ("GET", "HEAD") else request.content.decode("utf-8", errors="replace")
        body: object = text
        content_type = request.headers.get("content-type", "")
        if "json" in content_type and text:
            try:
                body = json.loads(text)
            except ValueError:
                return _json(400, {"detail": "Invalid JSON."})
        elif "form" in content_type:
            body = dict(parse_qsl(text, keep_blank_values=True))
        self.requests.append(CapturedRequest(request.method, path, dict(request.headers.items()), body))
        try:
            return await self._route(request, path, body)
        except Exception as error:  # the fake answers what a broken server would: a 500 with the reason
            return _json(500, {"detail": f"Fake gateway: {error}"})

    async def listen(self, port: int = 0, host: str = "127.0.0.1") -> FakeListener:
        """Serves the fake over HTTP on this machine (for a browser or another process)."""

        async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                head = await reader.readuntil(b"\r\n\r\n")
                lines = head.decode("latin-1").split("\r\n")
                method, target, _ = lines[0].split(" ", 2)
                headers = httpx2.Headers([(k, v.strip()) for k, v in (line.split(":", 1) for line in lines[1:] if ":" in line)])
                length = int(headers.get("content-length", "0") or "0")
                content = await reader.readexactly(length) if length else b""
                request = httpx2.Request(method, f"http://{host}{target}", headers=headers, content=content or None)
                response = await self.handle(request)
                out = [f"HTTP/1.1 {response.status_code} {response.reason_phrase}"]
                out += [f"{k}: {v}" for k, v in response.headers.items() if k not in ("content-length", "transfer-encoding")]
                out += ["transfer-encoding: chunked", "connection: close", "", ""]
                writer.write("\r\n".join(out).encode("latin-1"))
                async for chunk in _chunks([response.content] if response.is_stream_consumed else response.aiter_raw()):
                    if chunk:
                        writer.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
                        await writer.drain()
                writer.write(b"0\r\n\r\n")
                await writer.drain()
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                writer.close()

        server = await asyncio.start_server(serve, host, port)
        actual = server.sockets[0].getsockname()[1] if server.sockets else port

        async def close() -> None:
            server.close()
            await server.wait_closed()

        return FakeListener(f"http://{host}:{actual}", close)

    # -- routes -----------------------------------------------------------------------------------------

    async def _route(self, request: httpx2.Request, path: str, body: object) -> httpx2.Response:
        method = request.method
        if method == "POST" and path == "/api/auth/jwt/login":
            return self._login(body)
        if method == "POST" and path == "/api/agent-tokens":
            return self._issue(request, body)
        if method == "POST" and path == "/api/agents":
            return self._create_agent(request, body)
        if method == "POST" and path == "/api/agent-tokens/refresh":
            return self._refresh(body)
        if path == "/api/agent-tokens/revoke":
            return self._revoke_tokens(body) if method == "POST" else _json(405, {"detail": "Method Not Allowed"})
        if path in ("/api/agent-tokens/pairings", "/api/agent-tokens/pairings/token"):
            return self._pairing_route(request, path, body)
        if path in ("/api/agent-tokens/step-ups", "/api/agent-tokens/step-ups/token"):
            return self._step_up(request, path, body)
        if method == "GET" and path == "/api/health":
            return _json(200, {"status": "ok"})
        if method == "GET" and path == "/v1/features":
            return _json(200, {"edition": "community", "features": ["agents"]})
        if method == "GET" and path == "/v1/models":
            if (_bearer(request) or "") not in self._logins:
                return _openai_error(401, "The token is not valid.", "invalid_token", "authentication_error")
            return _json(200, {"object": "list", "data": [{"id": m, "object": "model"} for m in self._models]})
        if path in ("/v1/provenance/anchors", "/v1/provenance/verify"):
            return await self._provenance_route(request, path, body)
        match = _ROUTE.fullmatch(path)
        if match is None:
            return _json(404, {"detail": "Not Found"})
        agent = unquote(match.group(1))
        auth = self._authorize(request, agent)
        if isinstance(auth, httpx2.Response):
            return auth
        route = match.group(2)
        if self._off and self._refuses_while_off(method, route):
            return _openai_error(403, "Your organisation turned this agent off.", "agent_disabled", "permission_error")
        if method == "GET" and route == "profile":
            return _json(200, self._profile(agent, auth, request.headers.get("x-faden-client-supports")))
        if method == "GET" and route == "skills":
            return _json(200, self._skills(agent, request.url))
        if method == "GET" and route == "tools":
            return self._server_tools(agent)
        if method == "PATCH" and route == "user":
            return self._user_settings(auth, body)
        if method == "POST" and route == "chat/completions":
            return await self._chat(request, agent, body)
        # Core 0.7.1 refuses every picture before it reaches a model (EU AI Act, Article 5).
        if method == "POST" and route == "images/generations":
            return _openai_error(
                403, "Image generation is turned off in this version.", "images_disabled", "invalid_request_error"
            )
        if method == "POST" and route == "events":
            return self._events(body)
        if method == "PUT" and route == "manifest":
            return self._manifest(agent, body)
        if method == "POST" and route.startswith("approvals/"):
            return self._approve(unquote(match.group(3)), body)
        if route.startswith("provenance/"):
            return await self._agent_provenance(method, agent, match.group(4), body)
        if route.startswith("grants") and self.grants is not None and agent == next(iter(self._agents)):
            answer = self.grants.handle(method, match.group(5) or "", _fields(body), request.headers, auth.device_id)
            return _json(answer.status, answer.body, answer.headers)
        return _json(405, {"detail": "Method Not Allowed"})

    # -- pairing ----------------------------------------------------------------------------------------

    def _revoke_tokens(self, body: object) -> httpx2.Response:
        """`POST /api/agent-tokens/revoke`: ends the sign-in the refresh token belongs to; 204 whatever it names, as core does."""
        token = str(_fields(body).get("refresh_token") or "")
        for s in self._sign_ins:
            if s.refresh == token or token in s.spent:
                s.revoked = True
        return httpx2.Response(204)

    def _pairing_route(self, request: httpx2.Request, path: str, body: object) -> httpx2.Response:
        options = self._pairing_options
        if options is None:
            return _json(404, {"detail": "Not Found"})
        if options.unsupported:
            return _json(options.unsupported, {"detail": "Not Found" if options.unsupported == 404 else "Method Not Allowed"})
        if request.method != "POST":
            return _json(405, {"detail": "Method Not Allowed"})
        b = _fields(body)
        no_store = {"cache-control": "no-store"}
        if path.endswith("/token"):
            return self._pairing_token(options, b, no_store)
        client = _fields(b.get("client"))
        if (
            not isinstance(b.get("agent"), str)
            or not b["agent"]
            or any(not isinstance(client.get(k), str) for k in ("name", "version", "os"))
        ):
            return _json(422, {"detail": [{"msg": "agent and client (name, version, os) are required"}]})
        self._pairing_starts += 1
        if options.start_limit is not None and self._pairing_starts > options.start_limit:
            return _json(
                429,
                {
                    "detail": {
                        "code": "too_many_requests",
                        "message": "Too many sign-in requests from this address; try again later.",
                    }
                },
                {"retry-after": "60"},
            )
        agents = [str(b["agent"])]
        if "agents" in b and not options.ignore_agents:
            sent = _as_list(b["agents"])
            if (
                sent is None
                or not sent
                or len(sent) > 8
                or any(not isinstance(a, str) or not a for a in sent)
                or sent[0] != b["agent"]
                or len(set(sent)) != len(sent)
            ):
                return _json(422, {"detail": [{"msg": "agents: at most 8 slugs, the first being agent, no repeats"}]})
            agents = [str(a) for a in sent]
        n = self._next()
        user_code = f"ABCD-{str(1000 + int(n))[-4:]}"
        label = b.get("device_label")
        row = _PairingRow(
            pairing_code=f"pairing-secret-{n}",
            user_code=user_code,
            agent=str(b["agent"]),
            agents=agents,
            device_label=label if isinstance(label, str) else None,
            client=PairingClient(str(client["name"]), str(client["version"]), str(client["os"])),
            expires_at=self._clock() + timedelta(seconds=options.expires_in),
        )
        self._pairings.append(row)
        page = f"{options.page_origin or self.server_url}/pair"
        answer: Wire = {
            "pairing_code": row.pairing_code,
            "user_code": user_code,
            "verification_uri": page,
            "verification_uri_complete": f"{page}#code={user_code}",
            "expires_in": options.expires_in,
            "interval": options.interval,
        }
        if not options.ignore_agents:
            answer["agents"] = agents
        return _json(201, answer, no_store)

    def _pairing_token(self, options: FakePairingOptions, b: Wire, no_store: dict[str, str]) -> httpx2.Response:
        def error(code: str, **extra: object) -> httpx2.Response:
            return _json(400, {"error": code, "error_description": code, **extra}, no_store)

        row = next((p for p in self._pairings if p.pairing_code == b.get("pairing_code")), None)
        if row is None or row.state == "consumed":
            return error("invalid_grant")
        wanted = b["agent"] if isinstance(b.get("agent"), str) and b["agent"] else row.agent
        if wanted not in row.agents:
            return error("invalid_grant")
        if row.expires_at <= self._clock():
            return error("expired_token")
        row.polls += 1
        if row.state == "denied":
            return error("access_denied")
        if row.state == "approved":
            assert row.approved_agents is not None  # noqa: S101 -- set at approval
            assert row.user_id is not None  # noqa: S101
            if wanted not in row.approved_agents or wanted in row.redeemed:
                return error("invalid_grant")
            agent = self._agents.get(wanted)
            sign_in = _SignIn(
                device_id=f"device-{self._next()}",
                user_id=row.user_id,
                agent=agent.slug if agent is not None else wanted,
                label=row.device_label,
            )
            self._sign_ins.append(sign_in)
            row.redeemed.append(wanted)
            if all(a in row.redeemed for a in row.approved_agents):
                row.state = "consumed"
            return _json(201, self._tokens(sign_in, (agent.id if agent is not None else None) or ""), no_store)
        if options.slow_down is not None and row.polls in options.slow_down:
            return error("slow_down", interval=options.interval + 5)
        return error("authorization_pending")

    def _server_tools(self, slug: str) -> httpx2.Response:
        """`GET /v1/agents/{agent}/tools`: the organisation's MCP tools, or 404 as a server from before the list."""
        agent = self._agents.get(slug)
        tools = agent.server_tools if agent is not None else None
        if tools is None:
            return _json(404, {"detail": "Not Found"})
        return _json(
            200,
            {
                "tools": [
                    {
                        "name": t["name"],
                        "server": t.get("server", ""),
                        "description": t.get("description", ""),
                        "allowed": t.get("allowed", True),
                        "enabled": t.get("enabled", True),
                    }
                    for t in tools
                ]
            },
        )

    def _step_up(self, request: httpx2.Request, path: str, body: object) -> httpx2.Response:
        """The second sign-in for Bypass (`/api/agent-tokens/step-ups`): started by a signed-in app, polled with the code."""
        if self.grants is None:
            return _json(404, {"detail": "Not Found"})
        if request.method != "POST":
            return _json(405, {"detail": "Method Not Allowed"})
        b = _fields(body)
        if path.endswith("/token"):
            answer = self.grants.poll_step_up(b)
            return _json(answer.status, answer.body, answer.headers)
        token = _bearer(request)
        now = self._clock()
        if not any(s.access == token and not s.revoked and s.access_expires > now for s in self._sign_ins):
            return _json(401, {"detail": "Unauthorized"})
        origin = f"{request.url.scheme}://{request.url.netloc.decode('ascii')}"
        answer = self.grants.start_step_up(b, origin)
        return _json(answer.status, answer.body, answer.headers)

    # -- provenance -------------------------------------------------------------------------------------

    def _provenance_unavailable(self) -> httpx2.Response | None:
        """A provenance route's answer when the module is missing (404) or down (503), else None."""
        if self._provenance is not None and not self._provenance.enabled:
            return _json(404, {"detail": "Not Found"})
        if self._provenance_off:
            return _openai_error(503, "Content provenance is not switched on here.", "provenance_off", "provenance_unavailable")
        if self._provenance_down:
            return _openai_error(503, "The provenance service is not available.", "provenance_unavailable", "server_error")
        return None

    async def _agent_provenance(self, method: str, agent: str, route: str, body: object) -> httpx2.Response:
        """`.../provenance/policy`, `records` and `placements`, checked as the gateway checks them (no extra fields)."""
        unavailable = self._provenance_unavailable()
        if unavailable is not None:
            return unavailable
        if method == "GET" and route == "policy" and self._provenance_policy_down:
            return _openai_error(503, "The provenance service is not available.", "provenance_unavailable", "server_error")
        if method == "GET" and route == "policy":
            policy: Wire = DEFAULT_PROVENANCE_POLICY.model_dump(mode="json")
            if self._provenance is not None and self._provenance.policy is not None:
                policy.update(self._provenance.policy.model_dump(mode="json", exclude_unset=True))
            own = self._agents[agent].provenance_policy
            if own is not None:
                policy.update(own.model_dump(mode="json", exclude_unset=True))
            return _json(200, policy)
        if method == "POST" and route == "records":
            return await self._sign_record(agent, body)
        if method == "POST" and route == "verify":
            return await self._verify(body)
        if method == "POST" and route == "placements":
            problem = _placement_problem(body)
            if problem:
                return _json(422, {"detail": [{"msg": problem}]})
            self.placements.append(FakePlacement(agent, PlacementReport.model_validate(body)))
            return _json(202, {"stored": True})
        return _json(405, {"detail": "Method Not Allowed"})

    async def _sign_record(self, agent: str, body: object) -> httpx2.Response:
        b = _fields(body)
        allowed = ("content_sha256", "text_sha256", "media_type", "edit_kind", "receipt_id", "model")
        extra = [k for k in b if k not in allowed]
        text_sha = b.get("text_sha256")
        problem = (
            f"extra fields not permitted: {', '.join(extra)}"
            if extra
            else "content_sha256 is a SHA-256 in hex"
            if not isinstance(b.get("content_sha256"), str) or not _HEX64.fullmatch(b["content_sha256"])
            else "text_sha256 is a SHA-256 in hex"
            if text_sha is not None and (not isinstance(text_sha, str) or not _HEX64.fullmatch(text_sha))
            else "media_type is required"
            if not isinstance(b.get("media_type"), str) or not b["media_type"]
            else "edit_kind is not an edit kind"
            if not is_edit_kind(b.get("edit_kind"))
            else "receipt_id and model are strings"
            if any(b.get(k) is not None and not isinstance(b.get(k), str) for k in ("receipt_id", "model"))
            else None
        )
        if problem:
            return _json(422, {"detail": [{"msg": problem}]})
        model = b.get("model")
        receipt_id = b.get("receipt_id")
        record: Wire = {
            "contract": PROVENANCE_CONTRACT,
            "id": str(uuid.uuid4()),
            "digital_source_type": digital_source_type(EditKind(b["edit_kind"])),
            "edit_kind": b["edit_kind"],
            "system": {"name": "Fadenstack", "version": "fake"},
            "provider": "Example organisation",
            "model": {"id": model, "version": None} if isinstance(model, str) else None,
            "created_at": _iso(self._clock()),
            "receipt_id": receipt_id if isinstance(receipt_id, str) else None,
            "media_type": b["media_type"],
            "content_hash": await _keyed_hash(b["content_sha256"]),
            "hash_key_version": 1,
            "text_hash": await _keyed_hash(text_sha) if isinstance(text_sha, str) else None,
        }
        signed: Wire = {"record": record, "signature": _fake_jws(record), "timestamp": None}
        self.provenance_records.append(FakeSignedRecord(agent, b, SignedRecord.model_validate(signed)))
        return _json(200, signed)

    async def _provenance_route(self, request: httpx2.Request, path: str, body: object) -> httpx2.Response:
        """`GET /v1/provenance/anchors` (anyone) and `POST /v1/provenance/verify` (a signed-in user; an agent token is refused
        there, as the gateway refuses it outside its agent's routes)."""
        unavailable = self._provenance_unavailable()
        if unavailable is not None:
            return unavailable
        if path == "/v1/provenance/anchors" and request.method == "GET":
            return _json(
                200,
                {
                    "contract": PROVENANCE_CONTRACT,
                    "signing_chains": [_FAKE_CERTIFICATE],
                    "trust_anchors": [_FAKE_CERTIFICATE],
                    "detector": {"id": "fadenstack-provenance/fake", "methods": ["record"]},
                },
            )
        if path != "/v1/provenance/verify" or request.method != "POST":
            return _json(405, {"detail": "Method Not Allowed"})
        token = _bearer(request) or ""
        now = self._clock()
        if any(s.access == token and not s.revoked and s.access_expires > now for s in self._sign_ins):
            return _openai_error(
                403,
                "Agent tokens are accepted only on their agent's routes (/v1/agents/{agent}/...).",
                "agent_token_not_allowed",
                "permission_error",
            )
        if token not in self._logins:
            return _openai_error(401, "The token is not valid.", "invalid_token", "authentication_error")
        return await self._verify(body)

    async def _verify(self, body: object) -> httpx2.Response:
        """The detector, as both verify routes run it: the content's hash looked up among the records signed here, as the
        content's or as the text a reader sees of HTML and Markdown."""
        b = _fields(body)
        text = b.get("text") if isinstance(b.get("text"), str) else None
        file = base64.b64decode(b["file"], validate=True) if isinstance(b.get("file"), str) else None
        if (text is None) == (file is None):
            return _openai_error(
                400, "Send either text or file, not both and not neither.", "validation_error", "invalid_request_error"
            )
        sha = await text_sha256(text) if text is not None else await bytes_sha256(file or b"")
        keyed = await _keyed_hash(sha)
        found = next(
            (r for r in self.provenance_records if keyed in (r.signed.record.content_hash, r.signed.record.text_hash)), None
        )
        return _json(
            200,
            {
                "contract": PROVENANCE_CONTRACT,
                "verdict": "ai-generated" if found is not None else "no-mark-found",
                "findings": [
                    {
                        "layer": "metadata",
                        "method": "record",
                        "found": found is not None,
                        "detail": "A signed record of this installation matches the content."
                        if found is not None
                        else "No record matches the content.",
                        "record_id": found.signed.record.id if found is not None else None,
                        "receipt_id": found.signed.record.receipt_id if found is not None else None,
                        "score": None,
                    }
                ],
                "content_hash": sha,
                "detector": "fadenstack-provenance/fake",
                "checked_at": _iso(self._clock()),
                "signature": None,
            },
        )

    def _receipt(self, reply: FakeReply, agent: FakeAgent) -> tuple[Wire, str | None] | None:
        """The receipt an answer ends with, when the server sends receipts: the event's value (`faden.provenance`) and the
        receipt's id, or None for none. A refused or broken-off answer gets none."""
        options = self._provenance
        if options is None or not options.receipts or not options.enabled or reply.receipt is False:
            return None
        if reply.refuse or reply.stream_error or (not reply.text and not reply.tool_calls):
            return None
        sent = reply.receipt
        if self._provenance_down or self._provenance_off or (sent is not None and sent.get("unsigned")):
            return {"receipt": None, "status": "unsigned", "reason": "server-unavailable"}, None
        receipt_id = str(uuid.uuid4())
        watermark = (
            sent["watermark"]
            if sent is not None and "watermark" in sent
            else options.watermark
            if options.watermark is not None
            else WatermarkStatus.model_validate({"applied": "none", "reason": "runtime-without-watermark"})
        )
        receipt: Wire = {
            "contract": PROVENANCE_CONTRACT,
            "id": receipt_id,
            "kind": "text",
            "model": {"id": agent.model or "fake-model", "version": None},
            "created_at": _iso(self._clock()),
            "watermark": watermark.model_dump(mode="json", exclude_unset=True),
            "output_hash": receipt_id.replace("-", "").ljust(64, "0"),
            "hash_key_version": 1,
        }
        self.receipts.append(GenerationReceipt.model_validate(receipt))
        return {"receipt": receipt, "signature": _fake_jws(receipt)}, receipt_id

    # -- sign-in ----------------------------------------------------------------------------------------

    def _login(self, body: object) -> httpx2.Response:
        form = _fields(body)
        user = next((u for u in self._users if u.email == form.get("username") and u.password == form.get("password")), None)
        if user is None:
            return _json(400, {"detail": "LOGIN_BAD_CREDENTIALS"})
        assert user.id is not None  # noqa: S101 -- filled in above
        token = f"login.{user.id}.{self._next()}"
        self._logins[token] = user.id
        return _json(200, {"access_token": token, "token_type": "bearer"})

    def _issue(self, request: httpx2.Request, body: object) -> httpx2.Response:
        user_id = self._logins.get(_bearer(request) or "")
        if user_id is None:
            return _json(401, {"detail": "Unauthorized"})
        b = _fields(body)
        agent = self._agents.get(str(b.get("agent") if b.get("agent") is not None else ""))
        if agent is None:
            return _json(404, {"detail": "Agent not found"})
        user = next(u for u in self._users if u.id == user_id)
        if user.agents is not None and agent.slug not in user.agents:
            return _json(
                403, {"detail": {"code": "no_grant", "message": "Neither the user nor a team of theirs is granted the agent."}}
            )
        label = b.get("device_label") if isinstance(b.get("device_label"), str) else None
        if label is not None and len(label) > 200:
            return _json(422, {"detail": [{"msg": "device_label is too long"}]})
        sign_in = _SignIn(device_id=f"device-{self._next()}", user_id=user_id, agent=agent.slug, label=label)
        self._sign_ins.append(sign_in)
        return _json(201, self._tokens(sign_in, agent.id or ""))

    def _create_agent(self, request: httpx2.Request, body: object) -> httpx2.Response:
        """A new agent as a draft its creator maintains (and so may use), for someone with agents:create."""
        user_id = self._logins.get(_bearer(request) or "")
        if user_id is None:
            return _json(401, {"detail": "Unauthorized"})
        user = next(u for u in self._users if u.id == user_id)
        if not user.creates_agents:
            return _json(403, {"detail": "Permission denied: agents:create"})
        b = _fields(body)
        slug = str(b.get("slug") if b.get("slug") is not None else "")
        if not _SLUG.fullmatch(slug) or not b.get("name"):
            return _json(422, {"detail": [{"msg": "slug and name are required"}]})
        if slug in self._agents:
            return _json(409, {"detail": f"An agent '{slug}' exists."})
        version = _fields(b.get("version"))
        contract = version.get("host_tool_contract")
        ui = version.get("ui")
        alias = version.get("model_alias")
        agent = FakeAgent(
            slug=slug,
            name=str(b["name"]),
            id=f"agent-{len(self._agents) + 1}",
            version=1,
            contract=_contract_of(contract if contract is not None else []),
            ui=_as_dict(ui) or {},
            model=alias if isinstance(alias, str) else None,
        )
        self._agents[slug] = agent
        if user.agents is not None:
            user.agents.append(slug)
        self.created_agents.append(FakeCreatedAgent(slug, user.email, b))
        return _json(
            201,
            {"id": agent.id, "slug": slug, "name": agent.name, "status": "draft", "published_version": None, "latest_version": 1},
        )

    def _refresh(self, body: object) -> httpx2.Response:
        token = str(_fields(body).get("refresh_token") or "")
        sign_in = next((s for s in self._sign_ins if s.refresh == token or token in s.spent), None)
        if sign_in is None or sign_in.revoked:
            return _json(401, {"detail": {"code": "invalid_refresh_token", "message": "Sign in again."}})
        if token in sign_in.spent:
            sign_in.revoked = True  # a replayed refresh token ends the whole sign-in
            return _json(
                401,
                {
                    "detail": {
                        "code": "refresh_token_reused",
                        "message": "This sign-in was ended: its refresh token was used twice.",
                    }
                },
            )
        if sign_in.refresh_expires <= self._clock():
            return _json(401, {"detail": {"code": "expired", "message": "The sign-in expired."}})
        sign_in.spent.add(token)
        return _json(200, self._tokens(sign_in, self._agents[sign_in.agent].id or ""))

    def _tokens(self, sign_in: _SignIn, agent_id: str) -> Wire:
        sign_in.access = f"access.{sign_in.device_id}.{self._next()}"
        sign_in.refresh = f"refresh.{sign_in.device_id}.{self._next()}"
        sign_in.access_expires = self._clock() + self._access_ttl
        sign_in.refresh_expires = self._clock() + self._refresh_ttl
        return {
            "access_token": sign_in.access,
            "token_type": "bearer",
            "expires_in": _whole(self._access_ttl.total_seconds()),
            "refresh_token": sign_in.refresh,
            "refresh_expires_in": _whole(self._refresh_ttl.total_seconds()),
            "device_id": sign_in.device_id,
            "agent_id": agent_id,
            "agent": sign_in.agent,
            # As core 0.7.1 answers: who signed in.
            "user": self._user_of(sign_in),
        }

    def _user_of(self, sign_in: _SignIn) -> Wire | None:
        user = next((u for u in self._users if u.id == sign_in.user_id), None)
        return {"id": user.id, "email": user.email, "display_name": user.email.split("@")[0]} if user is not None else None

    def _authorize(self, request: httpx2.Request, agent: str) -> _SignIn | httpx2.Response:
        token = _bearer(request)
        if not token:
            return _openai_error(401, "Missing Authorization header.", "missing_authorization", "invalid_request_error")
        sign_in = next((s for s in self._sign_ins if s.access == token), None)
        if sign_in is None or sign_in.revoked or sign_in.access_expires <= self._clock():
            return _openai_error(401, "The token is not valid.", "invalid_token", "authentication_error")
        if sign_in.agent != agent:
            return _openai_error(403, "This token is for another agent.", "agent_mismatch", "permission_error")
        return sign_in

    def _profile(self, slug: str, sign_in: _SignIn, supports: str | None) -> Wire:
        if self.grants is not None:
            self.grants.note_device(sign_in.device_id)
        agent = self._agents[slug]
        user = next(u for u in self._users if u.id == sign_in.user_id)
        profile: Wire = {
            "object": "agent.profile",
            "id": agent.id,
            "slug": agent.slug,
            "name": agent.name,
            "version": agent.version,
            "draft": False,
            "model": agent.model or "fake-model",
        }
        if agent.vision is not None:
            profile["vision"] = agent.vision
        if agent.context_length is not None:
            profile["context_length"] = agent.context_length
        if agent.thinks_when_off is not None:
            profile["thinks_when_off"] = agent.thinks_when_off
        profile["images"] = agent.images is True
        profile["enabled"] = not self._off
        profile["skills"] = agent.skills is not None
        profile["instructions_sha256"] = "0" * 64
        profile["host_tool_contract"] = [dict(c) for c in agent.contract] if agent.contract is not None else []
        profile["server_tools"] = None
        profile["knowledge"] = []
        local_mcp: Wire = {"mode": agent.local_mcp_mode or "disable", "developer_mode": user.developer_mode}
        if agent.local_mcp_plain_http is not None:
            local_mcp["plain_http"] = agent.local_mcp_plain_http
        profile["local_mcp"] = local_mcp
        if agent.local_skills is not None:
            local: Wire = {}
            if "mode" in agent.local_skills:
                local["mode"] = agent.local_skills["mode"]
            local["developer_mode"] = agent.local_skills.get("developer_mode", False)
            profile["local_skills"] = local
        if agent.builtin_skills is not None:
            profile["builtin_skills"] = {"mode": agent.builtin_skills["mode"]} if "mode" in agent.builtin_skills else {}
        tool_modes: Wire = {"default": agent.default_level or "ask", "ceiling": agent.ceiling}
        if agent.max_level is not None:
            tool_modes["max"] = agent.max_level
        tool_modes["open_world_enforced"] = False
        profile["tool_modes"] = tool_modes
        profile["ui"] = agent.ui if agent.ui is not None else {}
        profile["extensions"] = {}
        profile["required_client_modules"] = list(agent.required_client_modules or [])
        if agent.local_retention is not _UNSET:
            profile["local_retention"] = agent.local_retention
        profile["edition"] = "community"
        profile["features"] = [*(["agents", "approval_scopes.grant"] if self.grants is not None else ["agents"]), *self._features]
        profile["user"] = {"language": user.language}
        if self.grants is not None or self._principal:
            profile["principal"] = {
                "tenant_id": "tenant-1",
                "user_id": user.id,
                "agent_id": agent.id,
                "device_id": sign_in.device_id,
            }
        if self.grants is not None and slug == next(iter(self._agents)):
            profile["approvals"] = self.grants.profile_approvals(supports)
        return profile

    def _skills(self, slug: str, url: httpx2.URL) -> Wire:
        """`GET /v1/agents/{agent}/skills`: the agent's skills, `q` matching name, slug or description; `limit` at most 100."""
        skills = self._agents[slug].skills
        if skills is None:
            return {"object": "list", "available": False, "data": []}
        q = url.params.get("q", "").lower()
        try:
            limit = min(100, max(1, int(float(url.params.get("limit", "50")))))
        except ValueError:
            limit = 50
        data = [
            {
                "id": f"skill-{s['slug']}",
                "slug": s["slug"],
                "name": s.get("name", s["slug"]),
                "description": s.get("description", ""),
                "activation": s.get("activation", "manual"),
            }
            for s in skills
            if not q or any(q in t.lower() for t in (s["slug"], s.get("name", ""), s.get("description", "")))
        ][:limit]
        return {"object": "list", "available": True, "data": data}

    def _user_settings(self, sign_in: _SignIn, body: object) -> httpx2.Response:
        """`PATCH /v1/agents/{agent}/user`: a language tag, or null to forget it; a body without it changes nothing."""
        b = _as_dict(body)
        language = b.get("language") if b is not None else None
        if (
            b is None
            or any(k != "language" for k in b)
            or (language is not None and (not isinstance(language, str) or not _LANGUAGE_TAG.fullmatch(language)))
        ):
            return _openai_error(
                400,
                "language must be a language tag such as de, de-AT or zh-Hans, or null.",
                "invalid_language",
                "invalid_request_error",
            )
        user = next(u for u in self._users if u.id == sign_in.user_id)
        if "language" in b:
            user.language = language
        return _json(200, {"object": "agent.user", "language": user.language})

    # -- chat -------------------------------------------------------------------------------------------

    async def _chat(self, request: httpx2.Request, slug: str, body: object) -> httpx2.Response:
        b = _fields(body)
        if not isinstance(b.get("messages"), list) or not isinstance(b.get("model"), str):
            return _openai_error(400, "model and messages are required.", "invalid_request", "invalid_request_error")
        agent = self._agents[slug]
        tools: list[ToolDefinition] = []
        for t in _as_list(b.get("tools")) or []:
            fn = _fields(_fields(t).get("function"))
            description = fn.get("description")
            parameters = fn.get("parameters")
            tools.append(
                ToolDefinition(
                    name=str(fn.get("name") if fn.get("name") is not None else ""),
                    description=description if isinstance(description, str) else None,
                    parameters=JsonSchema.model_validate(parameters) if parameters else None,
                )
            )
        # As the gateway does: tools outside the contract are held back -- the model never sees them -- and named. The SDKs'
        # own tools follow the profile instead (core b8d54846): one its feature allows is never held back by the contract, one
        # it forbids is held back with or without a contract.
        contract = agent.contract or []
        held = [
            t
            for t in tools
            if (
                not _sdk_tool_allowed(agent, t.name)
                if t.name in _SDK_TOOLS
                else bool(contract) and not any(c["name"] == t.name for c in contract)
            )
        ]
        if held:
            self.held_tools.extend(t.name for t in held)
        events = "x-faden-events" in request.headers
        # A tool a rule refuses is not offered, nor one a rule asks about to a client that cannot be told.
        refused = [t for t in tools if t not in held and self._refused_at_offer(t.name, events)]
        offered = [t for t in tools if t not in held and t not in refused]
        leading: list[Wire] = []
        for t in refused:
            rule = self._rule(t.name)
            assert rule is not None  # noqa: S101 -- it was refused by one
            leading.append(_tool_denied("", t.name, rule.message, self._decision()))
        tool_mode = request.headers.get("x-faden-tool-mode")

        def screen(calls: list[Wire]) -> list[Wire]:
            return [*leading, *self._screen(agent, tool_mode, calls)] if events else []

        model_request = FakeModelRequest(
            agent=slug,
            messages=b["messages"],
            tools=offered,
            stream=b.get("stream") is True,
            tool_mode=tool_mode,
            conversation_id=request.headers.get("x-faden-conversation-id"),
            turn_id=request.headers.get("x-faden-turn-id"),
            body=b,
        )
        self.model_calls.append(model_request)
        answer = self._model(model_request)
        reply = await answer if inspect.isawaitable(answer) else answer
        assert isinstance(reply, FakeReply)  # noqa: S101 -- the model's contract
        if reply.rate_limit is not None:
            limit = reply.rate_limit
            headers: dict[str, str] = {}
            if "retry_after" in limit:
                headers["retry-after"] = str(_whole(limit["retry_after"].total_seconds()))
            return _openai_error(
                429, limit.get("message", "Too many requests."), limit.get("code", "rate_limit_rpm"), "rate_limit_error", headers
            )
        if reply.bad_request is not None:
            bad = reply.bad_request
            return _json(
                400,
                {
                    "error": {
                        "message": bad.get("message", "The request was refused."),
                        "type": "invalid_request_error",
                        "param": bad.get("param"),
                        "code": bad["code"],
                    }
                },
            )
        if reply.refuse is not None and reply.refuse["stage"] == "input":
            governance = self._governance("prompt_blocked", "input", reply.refuse)
            return _json(
                422,
                {
                    "error": {
                        "message": reply.refuse["message"],
                        "type": "governance_error",
                        "param": None,
                        "code": "policy_blocked",
                    },
                    "faden": {"governance": governance},
                },
            )
        receipt = self._receipt(reply, agent)
        response = (
            self._stream(reply, events, screen, receipt[0] if receipt is not None else None)
            if model_request.stream
            else self._whole(reply, events, screen)
        )
        if held:
            response.headers["x-faden-held-tools"] = ",".join(sorted(t.name for t in held))
        # As the gateway does: an answer that was not streamed names its receipt in a header.
        if not model_request.stream and receipt is not None and receipt[1] is not None:
            response.headers[RECEIPT_HEADER] = receipt[1]
        return response

    def _manifest(self, agent: str, body: object) -> httpx2.Response:
        """What the app brings, checked as the gateway checks it, and kept in `manifests`."""
        m = _fields(body)
        app = _fields(m.get("app"))
        listed = m.get("tools")
        tools = [_fields(t) for t in _as_list(listed) or []]
        names = [str(t.get("name") if t.get("name") is not None else "") for t in tools]
        problem = (
            "app.name is required"
            if not app.get("name")
            else "a tool name is not valid"
            if any(not _TOOL_NAME.fullmatch(n) for n in names)
            else "tool names must be unique"
            if len(set(names)) != len(names)
            else "a tool class is not valid"
            if any(t.get("class") not in ("read", "write", "destructive", "unknown", None) for t in tools)
            else _device_problem(m.get("device"))
        )
        if problem:
            return _openai_error(400, problem, "invalid_manifest", "invalid_request_error")
        key = json.dumps(m)
        is_new = not any(x.agent == agent and json.dumps(x.manifest) == key for x in self.manifests)
        self.manifests.append(FakeManifest(agent, m))
        return _json(200, {"sha256": f"fake-{len(self.manifests)}", "new": is_new})

    def _governance(self, outcome: str, stage: str, refuse: FakeRefusal) -> Wire:
        return {
            "outcome": outcome,
            "stage": stage,
            "category": refuse.get("category", "policy"),
            "message": refuse["message"],
            "decision_id": refuse.get("decision_id", f"decision-{self._next()}"),
            "request_id": f"request-{self._next()}",
        }

    def _refused_at_offer(self, name: str, events: bool) -> bool:
        """Whether a rule keeps `name` from being offered at all."""
        rule = self._rule(name)
        return rule is not None and (rule.action == "deny" or not events)

    def _rule(self, name: str) -> FakeToolRule | None:
        return next((r for r in self._tool_rules if _glob_match(r.pattern, name)), None)

    def _screen(self, agent: FakeAgent, mode_header: str | None, calls: list[Wire]) -> list[Wire]:
        """What the gateway says about the client's own calls as it hands them over: a call a rule refuses or the mode hides is
        `faden.tool_denied`; one a rule or the mode asks about is `faden.approval_required` without an approval id, with the
        class the gateway holds (the contract's risk; else an SDK tool's own class; else unknown), whether a rule asks, and
        web_search's open-world mark."""
        mode = parse_tool_mode(mode_header) or parse_tool_mode("ask")
        assert mode is not None  # noqa: S101 -- "ask" is a mode
        out: list[Wire] = []
        for call in calls:
            name = call["function"]["name"]
            rule = self._rule(name)
            risk = next((c.get("risk") for c in agent.contract or [] if c["name"] == name), None)
            tool_class = parse_tool_class(risk) if risk else _SDK_TOOLS[name][0] if name in _SDK_TOOLS else ToolClass.UNKNOWN
            open_world = name in _SDK_TOOLS and _SDK_TOOLS[name][1]
            decision = decide_tool(mode, tool_class, None, open_world)
            if (rule is not None and rule.action == "deny") or decision == "hidden":
                message = rule.message if rule is not None and rule.action == "deny" else f"The tool mode is {mode.value}."
                out.append(_tool_denied(call["id"], name, message, self._decision()))
            elif rule is not None and rule.action == "approval_required":
                value: Wire = {
                    "toolCallId": call["id"],
                    "toolCallName": name,
                    "message": rule.message,
                    "decisionId": self._decision(),
                    "toolClass": tool_class.value,
                    "rule": True,
                }
                if open_world:
                    value["openWorld"] = True
                out.append({"type": "CUSTOM", "name": "faden.approval_required", "value": value})
            elif decision == "ask":
                message = (
                    f"What '{name}' is given leaves the organisation; the tool mode is {mode.value}."
                    if open_world
                    else f"'{name}' is {tool_class.value}; the tool mode is {mode.value}."
                )
                value = {
                    "toolCallId": call["id"],
                    "toolCallName": name,
                    "message": message,
                    "decisionId": None,
                    "toolClass": tool_class.value,
                    "rule": False,
                }
                if open_world:
                    value["openWorld"] = True
                out.append({"type": "CUSTOM", "name": "faden.approval_required", "value": value})
        return out

    def _decision(self) -> str:
        return f"decision-{self._next()}"

    def _whole(self, reply: FakeReply, events: bool, screen: Callable[[list[Wire]], list[Wire]]) -> httpx2.Response:
        message: Wire = {"role": "assistant", "content": reply.text}
        if reply.reasoning:
            message["reasoning_content"] = reply.reasoning
        calls = self._calls(reply)
        if calls:
            message["tool_calls"] = calls
        out: Wire = {
            "id": f"chatcmpl-{self._next()}",
            "object": "chat.completion",
            "model": "fake-model",
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": "content_filter" if reply.refuse else reply.finish or ("tool_calls" if calls else "stop"),
                }
            ],
            "usage": _usage(reply),
        }
        faden: Wire = {}
        every = [*(reply.events or []), *screen(calls)]
        if events and every:
            faden["events"] = every
        if reply.refuse is not None and reply.refuse["stage"] == "output":
            faden["governance"] = self._governance("response_blocked", "output", reply.refuse)
        if faden:
            out["faden"] = faden
        return _json(200, out)

    def _stream(
        self,
        reply: FakeReply,
        events: bool,
        screen: Callable[[list[Wire]], list[Wire]],
        receipt: Wire | None,
    ) -> httpx2.Response:
        stream_id = f"chatcmpl-{self._next()}"
        size = self._chunk_size

        def chunk(delta: Wire, finish: str | None = None) -> str:
            payload = {
                "id": stream_id,
                "object": "chat.completion.chunk",
                "model": "fake-model",
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
            return f"data: {_dump(payload)}\n\n"

        def faden(event: Wire) -> str:
            return f"event: faden\ndata: {_dump(event)}\n\n" if events else ""

        async def body() -> AsyncGenerator[bytes]:
            async def send(text: str) -> bytes:
                if reply.delay:
                    await asyncio.sleep(reply.delay.total_seconds())
                return text.encode("utf-8")

            for event in reply.events or []:
                if text := faden(event):
                    yield await send(text)
            if reply.gateway_tool is not None:
                async for piece in self._gateway_tool(reply.gateway_tool, faden):
                    if piece:
                        yield await send(piece)
            if reply.denied_tool is not None:
                denied = reply.denied_tool
                text = faden(
                    {
                        "type": "CUSTOM",
                        "name": "faden.tool_denied",
                        "value": {
                            "toolCallId": denied.get("call_id", ""),
                            "toolCallName": denied["name"],
                            "message": denied["message"],
                            "decisionId": f"decision-{self._next()}",
                        },
                    }
                )
                if text:
                    yield await send(text)
            yield await send(chunk({"role": "assistant", "content": ""}))
            if reply.reasoning:
                for i in range(0, len(reply.reasoning), size):
                    yield await send(chunk({"reasoning_content": reply.reasoning[i : i + size]}))
            if reply.text:
                for i in range(0, len(reply.text), size):
                    yield await send(chunk({"content": reply.text[i : i + size]}))
            if reply.refuse is not None and reply.refuse["stage"] == "output":
                text = faden(
                    {
                        "type": "CUSTOM",
                        "name": "faden.governance",
                        "value": self._governance("response_blocked", "output", reply.refuse),
                    }
                )
                if text:
                    yield await send(text)
                yield await send(chunk({}, "content_filter"))
            elif reply.stream_error is not None:
                error = reply.stream_error
                payload = {"error": {"message": error["message"], "code": error.get("code", "upstream_error")}}
                yield await send(f"data: {_dump(payload)}\n\n")
            else:
                calls = self._calls(reply)
                for event in screen(calls):
                    if text := faden(event):
                        yield await send(text)
                for index, call in enumerate(calls):
                    # Split each call over two chunks, as models stream them.
                    args = call["function"]["arguments"]
                    half = len(args) // 2
                    first = {
                        "index": index,
                        "id": call["id"],
                        "type": "function",
                        "function": {"name": call["function"]["name"], "arguments": args[:half]},
                    }
                    yield chunk({"tool_calls": [first]}).encode("utf-8")
                    yield chunk({"tool_calls": [{"index": index, "function": {"arguments": args[half:]}}]}).encode("utf-8")
                yield await send(chunk({}, reply.finish or ("tool_calls" if calls else "stop")))
            usage: Wire = {
                "id": stream_id,
                "object": "chat.completion.chunk",
                "model": "fake-model",
                "choices": [],
                "usage": _usage(reply),
            }
            yield await send(f"data: {_dump(usage)}\n\n")
            # The receipt comes last, as the stream closes, before [DONE].
            if receipt is not None and (text := faden({"type": "CUSTOM", "name": "faden.provenance", "value": receipt})):
                yield await send(text)
            yield await send("data: [DONE]\n\n")

        return httpx2.Response(200, headers={"content-type": "text/event-stream", "cache-control": "no-cache"}, content=body())

    async def _gateway_tool(self, tool: FakeGatewayTool, faden: Callable[[Wire], str]) -> AsyncGenerator[str]:
        call_id = tool.get("call_id") or f"gw-{self._next()}"
        approval = tool.get("approval")
        if approval is not None:
            approval_id = f"approval-{self._next()}"
            timeout = approval.get("timeout", timedelta(seconds=300))
            answered: asyncio.Future[bool] = asyncio.get_running_loop().create_future()

            def answer(approved: bool) -> None:
                if not answered.done():
                    answered.set_result(approved)

            self._pending_approvals[approval_id] = answer
            value: Wire = {
                "approvalId": approval_id,
                "toolCallId": call_id,
                "toolCallName": tool["name"],
                "message": approval.get("message", f"Run {tool['name']}?"),
                "timeoutS": _whole(timeout.total_seconds()),
            }
            if "tool_class" in approval:
                value["toolClass"] = approval["tool_class"]
            if "rule" in approval:
                value["rule"] = approval["rule"]
            if "open_world" in approval:
                value["openWorld"] = approval["open_world"]
            sent = approval.get("arguments_event", {})
            for key, name in (
                ("arguments", "arguments"),
                ("arguments_truncated", "argumentsTruncated"),
                ("arguments_sha256", "argumentsSha256"),
            ):
                if key in sent:
                    value[name] = sent[key]  # type: ignore[literal-required]
            yield faden({"type": "CUSTOM", "name": "faden.approval_required", "value": value})
            try:
                approved = await asyncio.wait_for(answered, timeout.total_seconds())
            except TimeoutError:
                approved = False
            self._pending_approvals.pop(approval_id, None)
            if not approved:
                yield faden(
                    {
                        "type": "CUSTOM",
                        "name": "faden.tool_denied",
                        "value": {
                            "toolCallId": call_id,
                            "toolCallName": tool["name"],
                            "message": "The user declined it.",
                            "decisionId": None,
                        },
                    }
                )
                return
        yield faden({"type": "TOOL_CALL_START", "toolCallId": call_id, "toolCallName": tool["name"], "kind": "system"})
        yield faden(
            {"type": "TOOL_CALL_END", "toolCallId": call_id, "toolCallName": tool["name"], "durationMs": 12, "error": False}
        )
        yield faden(
            {
                "type": "CUSTOM",
                "name": "faden.gateway_round",
                "value": {
                    "messages": [
                        {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": call_id,
                                    "type": "function",
                                    "function": {"name": tool["name"], "arguments": _dump(tool.get("arguments", {}))},
                                }
                            ],
                        },
                        {"role": "tool", "tool_call_id": call_id, "content": tool.get("result", "done")},
                    ]
                },
            }
        )

    def _events(self, body: object) -> httpx2.Response:
        listed = _as_list(_fields(body).get("events"))
        if listed is None or len(listed) < 1 or len(listed) > 100:
            return _json(422, {"detail": [{"msg": "events must hold 1 to 100 events"}]})
        for item in listed:
            event = _fields(item)
            kind = str(event.get("type"))
            # `arguments_sha256` is taken only where the profile lists the feature (core is asked to list it): else the whole
            # batch is refused.
            base = _EVENT_FIELDS.get(kind)
            allowed = (
                (*base, "arguments_sha256")
                if base is not None and kind in ("tool.executed", "approval.decided") and self._lists(_ARGUMENTS_SHA256_FEATURE)
                else base
            )
            if allowed is None:
                return _json(422, {"detail": [{"msg": f"unknown event type {kind}"}]})
            extra = [k for k in event if k not in allowed and k not in _EVENT_COMMON]
            if extra:
                return _json(422, {"detail": [{"msg": f"extra fields not permitted: {', '.join(extra)}"}]})
            conversation = event.get("conversation_id")
            if conversation is not None and not _ID_PATTERN.fullmatch(str(conversation)):
                return _json(422, {"detail": [{"msg": "conversation_id does not match the pattern"}]})
        self.reported.extend(_fields(e) for e in listed)
        return _json(202, {"accepted": len(listed)})

    def _approve(self, approval_id: str, body: object) -> httpx2.Response:
        answer = _fields(body)
        approved = answer.get("approved") is True
        digest = answer.get("arguments_sha256", _UNSET)
        if digest is not _UNSET and (
            not self._lists(_ARGUMENTS_SHA256_FEATURE) or not isinstance(digest, str) or not _HEX64.fullmatch(digest)
        ):
            return _json(422, {"detail": [{"msg": "extra fields not permitted: arguments_sha256"}]})
        pending = self._pending_approvals.get(approval_id)
        if pending is None:
            return _json(404, {"detail": "No such approval."})
        self.approvals.append(FakeApprovalAnswer(approval_id, approved, digest if isinstance(digest, str) else None))
        pending(approved)
        return _json(200, {"status": "approved" if approved else "rejected"})

    def _calls(self, reply: FakeReply) -> list[Wire]:
        return [
            {
                "id": given if (given := c.get("id")) is not None else f"call_{self._next()}",  # TypeScript `??`: "" stays
                "type": "function",
                "function": {
                    "name": c["name"],
                    "arguments": text if isinstance(text := c.get("arguments"), str) else _dump(c.get("arguments", {})),
                },
            }
            for c in reply.tool_calls or []
        ]

    def _lists(self, feature: str) -> bool:
        """Whether the profile lists `feature` (the ones the fake always has and the options add)."""
        return feature in self._features

    def _next(self) -> str:
        self._counter += 1
        return str(self._counter)


# -- helpers ----------------------------------------------------------------------------------------------


def _path_of(request: httpx2.Request) -> str:
    """The request's path as sent (percent-encoded), without its query."""
    return request.url.raw_path.split(b"?", 1)[0].decode("ascii")


def _contract_of(value: object) -> list[FakeContractEntry]:
    """A host tool contract as the server keeps it, from what an app sent (a list of objects)."""
    return [c for c in value if isinstance(c, dict)] if isinstance(value, list) else []  # type: ignore[misc]


async def _chunks(pieces: list[bytes] | AsyncIterator[bytes]) -> AsyncGenerator[bytes]:
    if isinstance(pieces, list):
        for piece in pieces:
            yield piece
    else:
        async for piece in pieces:
            yield piece


def _fields(body: object) -> Wire:
    return cast("Wire", body) if isinstance(body, dict) else {}


def _as_dict(value: object) -> Wire | None:
    return cast("Wire", value) if isinstance(value, dict) else None


def _as_list(value: object) -> list[Any] | None:
    return cast("list[Any]", value) if isinstance(value, list) else None


def _whole(seconds: float) -> int | float:
    return int(seconds) if float(seconds).is_integer() else seconds


def _dump(value: object) -> str:
    """`JSON.stringify`."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _bearer(request: httpx2.Request) -> str | None:
    header = request.headers.get("authorization", "")
    return header[7:] if header.lower().startswith("bearer ") else None


def _json(status: int, body: object, headers: Mapping[str, str] | None = None) -> httpx2.Response:
    return httpx2.Response(
        status,
        content=_dump(body).encode("utf-8"),
        headers={"content-type": "application/json", **(headers or {})},
    )


def _openai_error(status: int, message: str, code: str, type_: str, headers: Mapping[str, str] | None = None) -> httpx2.Response:
    return _json(status, {"error": {"message": message, "type": type_, "param": None, "code": code}}, headers)


def _usage(reply: FakeReply) -> dict[str, int]:
    prompt = reply.usage["prompt"] if reply.usage is not None else 10
    completion = reply.usage["completion"] if reply.usage is not None else max(1, -(-len(reply.text or "") // 4))
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}


def last_user_text(request: FakeModelRequest) -> str:
    """The last user message's text (attachments and all), for a fake model's rules."""
    for message in reversed(request.messages):
        if message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, str):
                return content
            return "".join(str(_fields(p).get("text", "")) for p in _as_list(content) or [])
    return ""


def last_tool_results(request: FakeModelRequest) -> dict[str, str]:
    """The results of the tools the model called last, by tool call id (empty before any tool ran)."""
    results: dict[str, str] = {}
    for message in reversed(request.messages):
        if message.get("role") != "tool":
            break
        results[message["tool_call_id"]] = message["content"]
    return results


def _tool_denied(call_id: str, name: str, message: str, decision_id: str) -> Wire:
    return {
        "type": "CUSTOM",
        "name": "faden.tool_denied",
        "value": {"toolCallId": call_id, "toolCallName": name, "message": message, "decisionId": decision_id},
    }


def _sdk_tool_allowed(agent: FakeAgent, name: str) -> bool:
    """Whether the profile lets the agent use one of the SDKs' own tools (core's `sdk_tools_allowed`): `find_tool` always; the
    skill tools where the agent allows local skills (or its developer mode); `web_search` where it allows local MCP servers,
    until core has a switch of its own; `run_skill_script` never. The fake reads the agent's settings only: a user's own
    developer mode, which the real gateway also counts for local MCP, is not seen here."""
    if name in ("find_tool", "read_result"):
        return True
    if name in ("load_skill", "read_skill_resource"):
        local = agent.local_skills
        return local is not None and (local.get("mode") == "allow" or local.get("developer_mode") is True)
    if name == "web_search":
        return agent.local_mcp_mode == "allow"
    return False


def _placement_problem(body: object) -> str | None:
    """What is wrong with a placement report for the server (it forbids extra fields), or None."""
    b = _fields(body)
    names = ("record_id", "tool", "sink_kind", "media_type", "edit_kind", "length_class", "layers", "written", "failure")
    extra = [k for k in b if k not in names]
    if extra:
        return f"extra fields not permitted: {', '.join(extra)}"
    # record_id is optional: exempt content, an unsigned record and unmarked content have none; written is true by default.
    missing = [k for k in names if k not in ("record_id", "written", "failure") and b.get(k) is None]
    if missing:
        return f"required: {', '.join(missing)}"
    if any(not isinstance(b.get(k), str) or not b[k] for k in ("tool", "sink_kind", "media_type")):
        return "names are strings"
    record_id = b.get("record_id")
    if record_id is not None and (not isinstance(record_id, str) or len(record_id) > 128):
        return "record_id is a string of 128 characters at most"
    if not is_edit_kind(b.get("edit_kind")):
        return "edit_kind is not an edit kind"
    if b.get("length_class") not in ("short", "medium", "long"):
        return "length_class is short, medium or long"
    written = b.get("written")
    if written is not None and not isinstance(written, bool):
        return "written is true or false"
    if ("failure" in b) != (written is False):
        return "failure comes with written false, and only then"
    failure = b.get("failure")
    if "failure" in b and (not isinstance(failure, str) or not PLACEMENT_FAILURE.fullmatch(failure)):
        return "failure is a short code of letters, digits and _.:-"
    layers = _as_list(b.get("layers"))
    if layers is None:
        return "layers is a list"
    if len(layers) > 32:
        return "32 layers at most"
    for item in layers:
        layer = _fields(item)
        extra_layer = [k for k in layer if k not in ("layer", "method", "applied", "reason", "verified")]
        if extra_layer:
            return f"extra fields not permitted in a layer: {', '.join(extra_layer)}"
        if layer.get("layer") not in MARK_LAYERS:
            return "a layer is metadata, watermark, fingerprint or label"
        if not isinstance(layer.get("method"), str) or not isinstance(layer.get("applied"), bool):
            return "a layer has a method and applied"
        if len(layer["method"]) > 64:
            return "a layer's method is 64 characters at most"
        reason = layer.get("reason")
        if reason is not None and reason not in REASON_CODES:
            return f"not a reason code: {reason}"
        verified = layer.get("verified")
        if verified is not None and not isinstance(verified, bool):
            return "a layer's verified is true, false or absent"
    return None


async def _keyed_hash(content_sha256: str) -> str:
    """The fake's keyed hash of a content hash: what the server keeps instead of the content's own hash."""
    return await text_sha256(f"fake-hash-key:{content_sha256}")


def _fake_jws(payload: object) -> str:
    """A JWS in the server's shape (ES256 header, the canonical JSON payload) with a signature nobody can check."""
    header = {"alg": "ES256", "typ": "faden-provenance+jws", "kid": "fake-1"}
    return ".".join(_base64_url(part) for part in (_canonical(header), _canonical(payload), "fake signature"))


def _canonical(value: object) -> str:
    """JSON with sorted keys and no spaces, as the server signs it."""
    if isinstance(value, list):
        return f"[{','.join(_canonical(v) for v in cast('list[object]', value))}]"
    if isinstance(value, dict):
        entries = sorted(cast("Wire", value).items(), key=lambda kv: kv[0])
        return "{" + ",".join(f"{_dump(k)}:{_canonical(v)}" for k, v in entries) + "}"
    return _dump(value)


def _base64_url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def _glob_match(pattern: str, name: str) -> bool:
    """A tool rule's pattern: `*` stands for any characters, everything else for itself (fnmatch, as the gateway)."""
    return re.fullmatch(".*".join(re.escape(part) for part in pattern.split("*")), name, re.DOTALL) is not None


def _device_problem(device: object) -> str | None:
    """The manifest's `device` block as core 0.7.1 checks it (the 16 Nov contract, item 2): `os` up to 100 characters,
    `app_version` up to 50, up to 100 plugins and 100 MCP programs, `name` up to 128, `version` up to 50, `program` up to 255,
    `sha256` required (64 lowercase hex). A block that does not fit is a 400 `invalid_manifest`. No block, or a `null` one, is
    fine."""
    if device is None:
        return None
    d = _as_dict(device)
    if d is None:
        return "device must be an object"

    def text(value: object, maximum: int) -> bool:
        return value is None or (isinstance(value, str) and len(value) <= maximum)

    if "os" in d and not text(d["os"], 100):
        return "device.os is not valid"
    if "app_version" in d and not text(d["app_version"], 50):
        return "device.app_version is not valid"

    def entries(value: object) -> list[Wire] | None:
        if value is None:
            return []
        items = _as_list(value)
        if items is not None and len(items) <= 100 and all(isinstance(e, dict) for e in items):
            return [cast("Wire", e) for e in items]
        return None

    plugins = entries(d.get("plugins"))
    if plugins is None:
        return "device.plugins is not valid"
    programs = entries(d.get("mcp_programs"))
    if programs is None:
        return "device.mcp_programs is not valid"

    def hexed(value: object) -> bool:
        return isinstance(value, str) and _HEX64.fullmatch(value) is not None

    if any(
        not isinstance(p.get("name"), str) or len(p["name"]) > 128 or not text(p.get("version"), 50) or not hexed(p.get("sha256"))
        for p in plugins
    ):
        return "a device plugin is not valid"
    if any(
        not isinstance(p.get("name"), str)
        or len(p["name"]) > 128
        or not isinstance(p.get("program"), str)
        or len(p["program"]) > 255
        or not hexed(p.get("sha256"))
        for p in programs
    ):
        return "a device MCP program is not valid"
    return None
