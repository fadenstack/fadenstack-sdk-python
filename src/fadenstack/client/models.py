"""The agent's profile, the skills a user can pick, and the events the SDK reports; how each is read from the server's
snake_case JSON, or written to it. TypeScript: `@fadenstack/client` `models.ts`. .NET: `AgentProfile`, `ApprovalSettings`,
`ClientEvent`.

The readers never raise on what a server wrote: what is missing or unknown narrows, and never widens. Durations are
`timedelta` (TypeScript: `durationMs`, `waitMs`) and points in time aware `datetime` values (TypeScript: `occurredAt`).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, ClassVar, Final, Literal, TypeAlias, TypeVar, cast

from fadenstack.client.grants import GrantClass, GrantTargetType
from fadenstack.client.storage.paths import governed_user_id, server_user_id
from fadenstack.client.tools.tool_modes import ToolMode, parse_tool_mode

__all__ = [
    "GOVERNED_USER_MARKER",
    "AgentClientEvent",
    "AgentPrincipal",
    "AgentProfile",
    "AnswerScope",
    "ApprovalDecidedEvent",
    "ApprovalDecision",
    "ApprovalLevel",
    "ApprovalScope",
    "ApprovalSettings",
    "BuiltinSkillsSettings",
    "BypassSettings",
    "LocalMcpAttachedEvent",
    "LocalMcpPlainHttpEvent",
    "LocalMcpSettings",
    "LocalRetention",
    "LocalSkillsSettings",
    "PlainHttpMode",
    "PlainHttpState",
    "ServerFeatures",
    "SessionStatsEvent",
    "SkillList",
    "SkillOption",
    "StandingApproval",
    "StepUpSettings",
    "ToolContractEntry",
    "ToolExecutedEvent",
    "ToolModeSettings",
    "ToolOutcome",
    "ToolSource",
    "UserSettings",
    "to_agent_principal",
    "to_agent_profile",
    "to_local_retention",
    "to_skill_list",
    "to_wire_event",
]

ApprovalLevel: TypeAlias = ToolMode
"""New levels are projected without making legacy clients advertise Bypass support."""


class AnswerScope(StrEnum):
    """How long an answer to an approval stands. TypeScript: the string union `AnswerScope` (same values)."""

    ONCE = "once"
    CHAT = "chat"
    ALWAYS = "always"


class StandingApproval(StrEnum):
    """What may stand after an approval. TypeScript: the string union `StandingApproval` (same values)."""

    CHAT = "chat"
    TIME = "time"
    GRANT = "grant"
    ALWAYS = "always"


@dataclass(frozen=True, slots=True)
class StepUpSettings:
    """The second sign-in Bypass needs."""

    required: Literal[True]
    max_age: int
    """TypeScript: `maxAge`."""
    start: str


@dataclass(frozen=True, slots=True)
class BypassSettings:
    """What the server offers of Bypass."""

    allowed: bool
    longest_minutes: int
    """TypeScript: `longestMinutes`."""
    evidence: str
    step_up: StepUpSettings
    """TypeScript: `stepUp`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalSettings:
    """What the agent's approval card may offer."""

    standing: list[StandingApproval] | None
    """None means any supported standing choice; an empty list means once only."""
    longest_grant_minutes: int
    """TypeScript: `longestGrantMinutes`."""
    grant_classes: list[GrantClass]
    """TypeScript: `grantClasses`."""
    bypass: BypassSettings | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolModeSettings:
    """The tool modes the server sets for the agent."""

    default: ToolMode
    ceiling: ToolMode | None
    open_world_enforced: bool
    """TypeScript: `openWorldEnforced`."""
    max: ApprovalLevel | None = None


@dataclass(frozen=True, slots=True)
class AgentPrincipal:
    """Who the server says is signed in. TypeScript: `AgentPrincipal`."""

    tenant_id: str
    user_id: str
    agent_id: str
    device_id: str | None


@dataclass(frozen=True, slots=True)
class UserSettings:
    """What every client of a user shares (`user` in the profile; `AgentResource.set_user_language` changes it)."""

    language: str | None
    """The language the user picked, in any client or the console (a BCP 47 tag); None: each client follows its host."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolContractEntry:
    """One tool of an agent's host tool contract."""

    name: str
    risk: str | None = None
    """`read`, `write` or `destructive`: the tool's class. Absent: unknown."""
    schema_sha256: str | None = None
    """TypeScript: `schemaSha256`."""
    approval: str | None = None
    target_type: GrantTargetType | None = None
    """The reviewed target mapping used by server-held work grants. TypeScript: `targetType`."""
    target_argument: str | None = None
    """TypeScript: `targetArgument`."""


class PlainHttpMode(StrEnum):
    """Whether plain http to local MCP servers on the local network is allowed. TypeScript: the union of
    `localMcp.plainHttp` (same values)."""

    ALLOW = "allow"
    DENY = "deny"


@dataclass(frozen=True, slots=True)
class LocalMcpSettings:
    """Local MCP servers (`local_mcp`). `plain_http` (core 0.7.1rc19): plain http to MCP servers on the local
    network is `allow`ed or `deny` (the default); absent or anything else reads as `deny`, and developer mode does not
    override it. .NET: `LocalMcpSettings.PlainHttp`."""

    mode: str
    developer_mode: bool
    plain_http: PlainHttpMode


@dataclass(frozen=True, slots=True)
class LocalSkillsSettings:
    """Whether the agent may load skills kept on this device (`local_skills`, core 0.7.1): `disable` unless the administrator
    allowed them. Absent from a server that does not say (read as `disable`). .NET: `AgentProfile.LocalSkills`."""

    mode: str
    developer_mode: bool


@dataclass(frozen=True, slots=True)
class BuiltinSkillsSettings:
    """Whether the agent may use the skills its app ships with (`builtin_skills`, sdk 0.3.1; the owner's decision O-6):
    `allow`, or absent (a server that does not say), means on; `disable` or anything else means off. The agent sets it to
    `disable` where the machine policy forbids built-in skills. .NET: `AgentProfile.BuiltinSkills`."""

    mode: str


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalRetention:
    """The limits on local sessions a server sets; a limit it leaves out, or states invalidly, is absent (none). .NET:
    `LocalRetention`."""

    max_age_days: int | None = None
    """TypeScript: `maxAgeDays`."""
    max_sessions: int | None = None
    """TypeScript: `maxSessions`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentProfile:
    """What the SDK caches about its agent (`GET /v1/agents/{agent}/profile`): never its instructions."""

    principal: AgentPrincipal | None = None
    """Authenticated identity returned by newer gateways; absent on older servers. Never inferred from JWT text."""
    id: str
    slug: str
    name: str
    version: float | None
    draft: bool
    """A maintainer's draft, not the published version."""
    model: str | None
    vision: bool | None
    """Whether the agent's model sees pictures; None: the server does not say (an older one)."""
    context_length: int | None = None
    """The model's context window in tokens (core 0.7.2's `context_length`, the smallest over its instances; in standalone
    mode the endpoint check's), or None when nobody knows it. The history budget follows it (sdk 0.3.1-rc.4). TypeScript:
    `contextLength`. .NET: `AgentProfile.ContextLength`."""
    thinks_when_off: bool | None = None
    """The model reasons even when told not to (standalone: the endpoint check's `thinks_when_off`, gpt-oss for one), or None
    when nobody knows. The answer's reserve in the history budget is then the one for reasoning, 8,192 tokens (sdk
    0.3.1-rc.4). TypeScript: `thinksWhenOff`. .NET: `AgentProfile.ThinksWhenOff`."""
    images: bool
    """Whether the agent's tools can make pictures: an image model is set up."""
    enabled: bool
    """Whether the organisation has the agent turned on (the profile's `enabled`, core 0.7.1). True when the key is missing,
    as from an older server. False: every other agent route is refused (`ErrorCodes.AGENT_DISABLED`);
    `FadenstackAgent.turned_off` says it for the app. .NET: `AgentProfile.Enabled`."""
    skills: bool
    """Whether the user can pick skills for a message (`AgentResource.list_skills`): the server runs the skills module."""
    instructions_sha256: str | None
    """TypeScript: `instructionsSha256`."""
    host_tool_contract: list[ToolContractEntry]
    """The tools the host application may offer; any other tool is refused. Empty: no restriction. TypeScript:
    `hostToolContract`."""
    server_tools: list[str] | None
    """The gateway's own tools the model may be offered; None: what a chat gets. TypeScript: `serverTools`."""
    knowledge: list[str]
    local_mcp: LocalMcpSettings
    """TypeScript: `localMcp`."""
    local_skills: LocalSkillsSettings | None = None
    """TypeScript: `localSkills`."""
    builtin_skills: BuiltinSkillsSettings | None = None
    """TypeScript: `builtinSkills`."""
    tool_modes: ToolModeSettings
    """TypeScript: `toolModes`."""
    approvals: ApprovalSettings | None = None
    """Absent on pre-0.7 servers. Never infer grants from the feature name alone."""
    ui: dict[str, Any]
    """What the SDKs show: `greeting`, `suggestions`."""
    extensions: dict[str, Any]
    required_client_modules: list[str]
    """SDK modules the agent needs (e.g. `pii.local`, from an extension); the SDK refuses to run without them. TypeScript:
    `requiredClientModules`."""
    edition: str
    features: list[str]
    user: UserSettings
    """The signed-in user's own settings, shared by all their clients and the console."""
    local_retention: LocalRetention | None = None
    """How long and how many sessions the server lets a device keep (`local_retention`); absent when it sets none.
    TypeScript: `localRetention`."""


def to_local_retention(value: object) -> LocalRetention | None:
    """Reads `local_retention`: only positive whole numbers count; None when no limit is left. TypeScript:
    `toLocalRetention`."""
    r = _obj(value)

    def limit(name: str) -> int | None:
        n = _integer(r.get(name))
        return n if n is not None and 0 < n <= 2_147_483_647 else None

    max_age_days = limit("max_age_days")
    max_sessions = limit("max_sessions")
    if max_age_days is None and max_sessions is None:
        return None
    return LocalRetention(max_age_days=max_age_days, max_sessions=max_sessions)


GOVERNED_USER_MARKER: Final = "governed:"
"""What a governed server's user id gets in front when the person would share the standalone person's stores: the tenant and
the user are both `standalone`, the standalone principal's own pair (the person's own AI keeps its chats, keys and skills
under it). `user_store_name` of `fadenstack.agents` keeps an id with this start apart from every other name."""


def to_agent_principal(value: object, server: str | None = None) -> AgentPrincipal | None:
    """Verified response fields only. Missing identity remains unavailable. With `server`, the server's address (`server_url`),
    the user id is the one the SDK keeps for that server's person (`paths.server_user_id`): two servers that give the same user
    id never share the person's folder, chats, approvals or keys (OWASP ASVS 5.0 V8.2.2). TypeScript: `toAgentPrincipal`."""
    p = _obj(value)
    tenant_id = _str(p.get("tenant_id"))
    user = _str(p.get("user_id"))
    agent_id = _str(p.get("agent_id"))
    if not tenant_id or not user or not agent_id:
        return None
    # An id that already starts with the marker gets it once more (sdk 0.3.1-rc.4): a server id literally `governed:standalone`
    # would otherwise make the same store names as the governed `standalone` person. .NET: `FadenstackPaths.GovernedUserId`.
    # PARITY: TypeScript marks only the pair tenant `standalone`, user `standalone`: its store names carry the tenant. The
    # device's folders here are .NET's, `users/<user>/` without the tenant, so a user a server names `standalone` (any case) in
    # any tenant is marked, as .NET marks it; otherwise it would get the person's own AI's folder (ASVS 5.0 V8.2.2).
    user_id = server_user_id(server, user) if server is not None else governed_user_id(user)
    return AgentPrincipal(tenant_id, user_id, agent_id, _str(p.get("device_id")))


@dataclass(frozen=True, slots=True)
class SkillOption:
    """A skill the user can pick for a message (`AgentResource.list_skills`); never its instructions."""

    id: str
    slug: str
    """What a message names it by (`ChatOptions.skills`)."""
    name: str
    description: str
    activation: str
    """`always` (in every chat anyway), `auto` (when the question matches), `manual` (only when picked)."""


@dataclass(frozen=True, slots=True)
class SkillList:
    """The skills a user can pick, and whether the server offers skills at all."""

    available: bool
    skills: list[SkillOption]


def to_skill_list(json: object) -> SkillList:
    """`GET /v1/agents/{agent}/skills` from its snake_case JSON. TypeScript: `toSkillList`."""
    p = _obj(json)
    data = p.get("data")
    skills: list[SkillOption] = []
    for e in cast("list[Any]", data) if isinstance(data, list) else []:
        s = _obj(e)
        option = SkillOption(
            id=_text(s.get("id"), ""),
            slug=_text(s.get("slug"), ""),
            name=_text(s.get("name"), _text(s.get("slug"), "")),
            description=_text(s.get("description"), ""),
            activation=_text(s.get("activation"), "auto"),
        )
        if option.slug:
            skills.append(option)
    return SkillList(available=p.get("available") is not False, skills=skills)


@dataclass(frozen=True, slots=True)
class ServerFeatures:
    """`GET /v1/features`: the server's edition and features."""

    edition: str
    features: list[str]


def _obj(v: object) -> dict[str, Any]:
    return cast("dict[str, Any]", v) if isinstance(v, dict) else {}


def _str(v: object) -> str | None:
    return v if isinstance(v, str) else None


def _text(v: object, default: str) -> str:
    """TypeScript's `str(v) ?? default`: an empty text stays empty."""
    return v if isinstance(v, str) else default


def _strings(v: object) -> list[str]:
    return [x for x in cast("list[object]", v) if isinstance(x, str)] if isinstance(v, list) else []


def _number(v: object) -> int | float | None:
    """A JSON number, as JavaScript has it: a whole one is an `int`, `True` is none."""
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    return int(v) if isinstance(v, float) and math.isfinite(v) and v.is_integer() else v


def _integer(v: object) -> int | None:
    """JavaScript's `Number.isInteger` of a JSON number."""
    n = _number(v)
    return n if isinstance(n, int) else None


def _safe_integer(v: object) -> int | None:
    """JavaScript's `Number.isSafeInteger` of a JSON number."""
    n = _integer(v)
    return n if n is not None and abs(n) <= 2**53 - 1 else None


_TARGET_MAPPING_BROKEN: Final = re.compile(r"~(?:[^01]|\Z)")
"""A JSON pointer with a `~` that is not `~0` or `~1`."""


def _tool_contract_entry(e: object) -> ToolContractEntry:
    t = _obj(e)
    target_type = _str(t.get("target_type"))
    target_argument = _str(t.get("target_argument"))
    # A mapping this SDK cannot read is left out: a work grant then never covers the tool (it asks).
    mapped = (
        target_type in {m.value for m in GrantTargetType}
        and target_argument is not None
        and target_argument.startswith("/")
        and _TARGET_MAPPING_BROKEN.search(target_argument) is None
    )
    return ToolContractEntry(
        name=_text(t.get("name"), ""),
        risk=_str(t.get("risk")),
        schema_sha256=_str(t.get("schema_sha256")),
        approval=_str(t.get("approval")),
        target_type=GrantTargetType(target_type) if mapped and target_type is not None else None,
        target_argument=target_argument if mapped else None,
    )


def to_agent_profile(json: object, server: str | None = None) -> AgentProfile:
    """The profile from the gateway's snake_case JSON; `server` as for `to_agent_principal`. TypeScript: `toAgentProfile`."""
    p = _obj(json)
    local_mcp = _obj(p.get("local_mcp"))
    modes = _obj(p.get("tool_modes"))
    max_level = ToolMode.BYPASS if modes.get("max") == "bypass" else _to_level(modes.get("max"))
    default = parse_tool_mode(_str(modes.get("default")))
    context_length = _number(p.get("context_length"))
    thinks_when_off = p.get("thinks_when_off")
    host_tool_contract = p.get("host_tool_contract")
    server_tools = p.get("server_tools")
    version = _number(p.get("version"))
    vision = p.get("vision")
    local_skills = _obj(p.get("local_skills"))
    builtin_skills = _obj(p.get("builtin_skills"))
    return AgentProfile(
        principal=to_agent_principal(p.get("principal"), server),
        id=_text(p.get("id"), ""),
        slug=_text(p.get("slug"), ""),
        name=_text(p.get("name"), _text(p.get("slug"), "")),
        version=version,
        draft=p.get("draft") is True,
        model=_str(p.get("model")),
        vision=vision if isinstance(vision, bool) else None,
        context_length=math.floor(context_length) if context_length is not None and context_length > 0 else None,
        thinks_when_off=thinks_when_off if isinstance(thinks_when_off, bool) else None,
        images=p.get("images") is True,
        enabled=p.get("enabled") is not False,
        skills=p.get("skills") is True,
        instructions_sha256=_str(p.get("instructions_sha256")),
        host_tool_contract=[_tool_contract_entry(e) for e in cast("list[Any]", host_tool_contract)]
        if isinstance(host_tool_contract, list)
        else [],
        server_tools=_strings(cast("list[object]", server_tools)) if isinstance(server_tools, list) else None,
        knowledge=_strings(p.get("knowledge")),
        local_mcp=LocalMcpSettings(
            mode=_text(local_mcp.get("mode"), "disable"),
            developer_mode=local_mcp.get("developer_mode") is True,
            plain_http=PlainHttpMode.ALLOW if local_mcp.get("plain_http") == "allow" else PlainHttpMode.DENY,
        ),
        local_skills=LocalSkillsSettings(
            mode=_text(local_skills.get("mode"), "disable"), developer_mode=local_skills.get("developer_mode") is True
        )
        if "local_skills" in p
        else None,
        builtin_skills=BuiltinSkillsSettings(mode=_text(builtin_skills.get("mode"), "allow")) if "builtin_skills" in p else None,
        tool_modes=ToolModeSettings(
            # Never Bypass: a default the server names as Bypass is Ask.
            default=default if default is not None and default != ToolMode.BYPASS else ToolMode.ASK,
            # No ceiling, or Bypass as the ceiling: no limit below Bypass (the agent narrows it to Auto where Bypass is not
            # offered).
            ceiling=None if modes.get("ceiling") == "bypass" else _to_level(modes.get("ceiling")),
            max=max_level,
            open_world_enforced=modes.get("open_world_enforced") is True,
        ),
        approvals=_to_approval_settings(p["approvals"]) if "approvals" in p else None,
        ui=_obj(p.get("ui")),
        extensions=_obj(p.get("extensions")),
        required_client_modules=_strings(p.get("required_client_modules")),
        edition=_text(p.get("edition"), "community"),
        features=_strings(p.get("features")),
        user=UserSettings(language=_str(_obj(p.get("user")).get("language")) or None),
        local_retention=to_local_retention(p.get("local_retention")),
    )


def _to_level(value: object) -> ToolMode | None:
    """A level from the profile: none (absent or null) is no limit; one this SDK does not know narrows to read-only -- it
    cannot be taken for none, and a later server's new level must not break the profile."""
    if value is None:
        return None
    return parse_tool_mode(_str(value)) or ToolMode.READ_ONLY


_E = TypeVar("_E", bound=StrEnum)


def _known(value: object, allowed: type[_E]) -> list[_E]:
    """Known members only, each once: a value this SDK does not know grants nothing."""
    if not isinstance(value, list):
        return []
    names = {m.value for m in allowed}
    found: dict[str, None] = {}
    for x in cast("list[object]", value):
        if isinstance(x, str) and x in names:
            found[x] = None
    return [allowed(x) for x in found]


def _minutes_or(value: object, missing: int) -> int:
    if value is _MISSING:
        return missing
    n = _safe_integer(value)
    return n if n is not None and n >= 0 else 0


_MISSING: Final = object()
_STEP_UP_START: Final = "/api/agent-tokens/step-ups"


def _to_approval_settings(value: object) -> ApprovalSettings:
    """What the agent's approval card may offer. Never throws: a later server may add values. What is malformed or unknown
    narrows -- no standing choice, no grant class, no minutes, Bypass not allowed -- and never widens."""
    # Not an object at all: nothing standing, no grant -- never read as "any" the way a missing field is.
    if not isinstance(value, dict):
        return ApprovalSettings(standing=[], grant_classes=[], longest_grant_minutes=0)
    p = cast("dict[str, Any]", value)
    standing = p.get("standing")
    grant_classes = p.get("grant_classes", _MISSING)
    bypass: BypassSettings | None = None
    if "bypass" in p:
        b = _obj(p["bypass"])
        step = _obj(b.get("step_up"))
        max_age = _safe_integer(step.get("max_age"))
        # Allowed only as the server describes it in full: a second sign-in, at the one route this SDK starts it at.
        longest = _minutes_or(b.get("longest_minutes", _MISSING), 120)
        allowed = (
            b.get("allowed") is True and step.get("required") is True and step.get("start") == _STEP_UP_START and longest > 0
        )
        bypass = BypassSettings(
            allowed=allowed,
            longest_minutes=longest,
            evidence=_text(b.get("evidence"), "calls"),
            step_up=StepUpSettings(
                required=True, max_age=max_age if max_age is not None and max_age > 0 else 300, start=_STEP_UP_START
            ),
        )
    return ApprovalSettings(
        standing=None if standing is None else _known(standing, StandingApproval),
        grant_classes=[GrantClass.READ, GrantClass.WRITE] if grant_classes is _MISSING else _known(grant_classes, GrantClass),
        longest_grant_minutes=_minutes_or(p.get("longest_grant_minutes", _MISSING), 120),
        bypass=bypass,
    )


class ToolSource(StrEnum):
    """Where a tool ran. TypeScript: the union of `ToolExecutedEvent.source` (same values)."""

    HOST = "host"
    MCP = "mcp"
    GATEWAY = "gateway"


class ToolOutcome(StrEnum):
    """How a tool call ended. TypeScript: the union of `ToolExecutedEvent.outcome` (same values)."""

    OK = "ok"
    ERROR = "error"
    DENIED = "denied"
    CANCELLED = "cancelled"


class ApprovalDecision(StrEnum):
    """How a call that needed approval was decided. TypeScript: the union of `ApprovalDecidedEvent.decision` (same values)."""

    APPROVED = "approved"
    DENIED = "denied"
    TIMEOUT = "timeout"


class ApprovalScope(StrEnum):
    """What let an approved call through. TypeScript: the union of `ApprovalDecidedEvent.scope` (same values)."""

    ONCE = "once"
    CHAT = "chat"
    ALWAYS = "always"
    BYPASS = "bypass"
    GRANT = "grant"


class PlainHttpState(StrEnum):
    """Whether plain http is on or off for an MCP server. TypeScript: the union of `LocalMcpPlainHttpEvent.state` (same
    values)."""

    ON = "on"
    OFF = "off"


@dataclass(frozen=True, slots=True, kw_only=True)
class _ClientEventBase:
    occurred_at: datetime | None = None
    """When it happened (default: when it was reported). TypeScript: `occurredAt`."""
    conversation_id: str | None = None
    """TypeScript: `conversationId`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolExecutedEvent(_ClientEventBase):
    """A tool ran on the device."""

    type: ClassVar[Literal["tool.executed"]] = "tool.executed"
    tool: str
    duration: timedelta
    """TypeScript: `durationMs`."""
    outcome: ToolOutcome
    source: ToolSource | None = None
    """`host`, `mcp` or `gateway`."""
    server: str | None = None
    arguments_sha256: str | None = None
    """SHA-256 (lowercase hex) of the arguments' JSON text, as the audit log keeps it. Send it only where the profile's
    `features` list `client_events.arguments_sha256` (an older server refuses the whole batch, 400 `invalid_events`).
    TypeScript: `argumentsSha256`. .NET: `ArgumentsSha256`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalDecidedEvent(_ClientEventBase):
    """A call that needed approval was decided: by the user, or by an approval that stood (this chat, always, bypass mode)."""

    type: ClassVar[Literal["approval.decided"]] = "approval.decided"
    tool: str
    decision: ApprovalDecision
    wait: timedelta | None = None
    """How long the user took; not given when nobody was asked. TypeScript: `waitMs`."""
    scope: ApprovalScope | None = None
    """What let an approved call through: the user once, this chat, always on this device, or bypass mode."""
    grant_id: str | None = None
    """TypeScript: `grantId`."""
    arguments_sha256: str | None = None
    """SHA-256 (lowercase hex) of the call's arguments' JSON text; only where the profile lists
    `client_events.arguments_sha256`. TypeScript: `argumentsSha256`. .NET: `ArgumentsSha256`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalMcpAttachedEvent(_ClientEventBase):
    """A local MCP server was attached, and the tools it offers."""

    type: ClassVar[Literal["local_mcp.attached"]] = "local_mcp.attached"
    label: str
    tools: list[str]
    command: str | None = None
    url: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalMcpPlainHttpEvent(_ClientEventBase):
    """The person switched plain http on the local network on or off for one of their MCP servers (core
    0.7.1rc19): content-free, which server (its origin only) and on or off. Core refuses a whole batch with a type it does
    not know, so the SDK sends it only where the profile's `features` list `client_events.local_mcp_plain_http`. .NET:
    `LocalMcpPlainHttpEvent`."""

    type: ClassVar[Literal["local_mcp.plain_http"]] = "local_mcp.plain_http"
    source: str
    """The server's origin: `http://host[:port]`, no user, path, query or fragment."""
    state: PlainHttpState


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionStatsEvent(_ClientEventBase):
    """Counts of one local session."""

    type: ClassVar[Literal["session.stats"]] = "session.stats"
    turns: int
    compactions: int | None = None
    retention_sessions: int | None = None
    """TypeScript: `retentionSessions`."""
    retention_days: int | None = None
    """TypeScript: `retentionDays`."""


AgentClientEvent: TypeAlias = (
    ToolExecutedEvent | ApprovalDecidedEvent | LocalMcpAttachedEvent | LocalMcpPlainHttpEvent | SessionStatsEvent
)
"""What the SDK reports about its work: names, counts, durations, outcomes -- never arguments, results or messages. The server
refuses any other field."""


def _iso(moment: datetime) -> str:
    """JavaScript's `toISOString`: UTC, milliseconds, `Z`."""
    utc = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
    return f"{utc.year:04d}-{utc:%m-%dT%H:%M:%S}.{utc.microsecond // 1000:03d}Z"


def _milliseconds(duration: timedelta) -> int:
    """`Math.max(0, Math.round(ms))`: JavaScript rounds halves up."""
    return max(0, math.floor(duration.total_seconds() * 1000 + 0.5))


def to_wire_event(event: AgentClientEvent) -> dict[str, Any]:
    """An event in the server's snake_case shape, without the fields that are not set. TypeScript: `toWireEvent`."""
    wire: dict[str, Any] = {"type": event.type}

    def put(key: str, value: object) -> None:
        if value is not None:
            wire[key] = value

    put("occurred_at", _iso(event.occurred_at if event.occurred_at is not None else datetime.now(UTC)))
    put("conversation_id", event.conversation_id)
    if isinstance(event, ToolExecutedEvent):
        put("tool", event.tool)
        put("source", event.source)
        put("server", event.server)
        put("duration_ms", _milliseconds(event.duration))
        put("outcome", event.outcome)
        put("arguments_sha256", event.arguments_sha256)
    elif isinstance(event, ApprovalDecidedEvent):
        put("tool", event.tool)
        put("decision", event.decision)
        put("wait_ms", None if event.wait is None else _milliseconds(event.wait))
        put("scope", event.scope)
        put("grant_id", event.grant_id)
        put("arguments_sha256", event.arguments_sha256)
    elif isinstance(event, LocalMcpAttachedEvent):
        put("label", event.label)
        put("command", event.command)
        put("url", event.url)
        put("tools", event.tools)
    elif isinstance(event, LocalMcpPlainHttpEvent):
        put("source", event.source)
        put("state", event.state)
    else:
        put("turns", event.turns)
        put("compactions", event.compactions if event.compactions is not None else 0)
        put("retention_sessions", event.retention_sessions)
        put("retention_days", event.retention_days)
    return wire
