"""The client's agent: its profile, the events the SDK reports, and approvals the gateway waits for. TypeScript:
`@fadenstack/client` `resources/agent.ts`. .NET: `AgentResource`.

There is no `signal`: Python cancels the task, so the overloads of `answerApproval` that tell a signal from a scope are one method
with optional parameters. A bad value (an event count, an answer scope) is a `ValueError` (TypeScript: a `RangeError` or a
`TypeError`; PORTING.md section 5). Durations are `timedelta` values and points in time aware `datetime` values, as the
readers of `grants.py` give them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, Protocol, cast

from fadenstack.client.errors import FadenstackApiError, FadenstackError
from fadenstack.client.grants import (
    AgentGrant,
    GrantExtension,
    GrantList,
    GrantReport,
    GrantRequest,
    StepUpPoll,
    StepUpPollError,
    StepUpProof,
    StepUpStarted,
    grant_date,
    grant_number,
    grant_object,
    grant_string,
    to_agent_grant,
    to_agent_grants,
    to_wire_grant,
)
from fadenstack.client.http.error_reader import to_api_error
from fadenstack.client.http.route_template import route_template
from fadenstack.client.http.transport import FadenstackTransport, RequestSpec, absolute_url, encode_uri_component, json_request
from fadenstack.client.manifest import AppManifest, to_wire_manifest
from fadenstack.client.models import (
    AgentClientEvent,
    AgentPrincipal,
    AgentProfile,
    AnswerScope,
    SkillList,
    to_agent_principal,
    to_agent_profile,
    to_skill_list,
    to_wire_event,
)
from fadenstack.client.resources.agent_setup import js_string
from fadenstack.client.resources.provenance import AgentProvenanceResource
from fadenstack.client.server_tools import AgentToolInfo, to_agent_tool_list
from fadenstack.client.storage import servers
from fadenstack.client.tools.tool_modes import ToolClass, ToolMode

if TYPE_CHECKING:
    import httpx2

__all__ = [
    "HOST_TOOL_DISPATCH_FEATURE",
    "MAX_EVENTS_PER_REPORT",
    "AgentResource",
    "HostToolCheck",
    "HostToolDecision",
    "HostToolDecisionKind",
    "HostToolOrigin",
    "HostToolPhase",
    "HostToolStamps",
    "ManifestReportResult",
]

MAX_EVENTS_PER_REPORT: Final = 100
"""The server takes at most this many events per report."""

HOST_TOOL_DISPATCH_FEATURE: Final = "host_tools.dispatch_check"

_DIGEST: Final = re.compile(r"[0-9a-f]{64}")
_POLL_ERRORS: Final = frozenset(e.value for e in StepUpPollError)


class HostToolOrigin(StrEnum):
    """What asked for a host tool. TypeScript: the string union of `HostToolCheck.origin` (same values)."""

    USER_COMMAND = "user_command"
    USER_HISTORY = "user_history"
    MODEL_TOOL = "model_tool"


class HostToolPhase(StrEnum):
    """When in the call's life the check is made. TypeScript: the string union of `HostToolCheck.phase` (same values)."""

    PREPARE = "prepare"
    DISPATCH = "dispatch"


class HostToolDecisionKind(StrEnum):
    """What the gateway decided. TypeScript: the string union of `HostToolDecision.decision` (same values)."""

    DENY = "deny"
    ASK = "ask"
    RUN = "run"


class HostToolStamps(Protocol):
    """What a `dispatch` check takes over from the `prepare` check's answer: its three stamps. A `HostToolDecision` is one.
    TypeScript: `Pick<HostToolDecision, "profileStamp" | "argumentsStamp" | "decisionStamp">`."""

    @property
    def profile_stamp(self) -> str: ...

    @property
    def arguments_stamp(self) -> str: ...

    @property
    def decision_stamp(self) -> str: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class HostToolCheck:
    """A device's explicit user command (or a model's call) to be checked against the current policy."""

    name: str
    arguments: Mapping[str, object]
    tool_mode: ToolMode
    """TypeScript: `toolMode`."""
    origin: HostToolOrigin
    phase: HostToolPhase
    schema_sha256: str
    """TypeScript: `schemaSha256`."""
    conversation_id: str
    """TypeScript: `conversationId`."""
    turn_id: str
    """TypeScript: `turnId`."""
    call_id: str | None = None
    """Required for model calls; binds audit attribution across preparation and dispatch. TypeScript: `callId`."""
    prepared: HostToolStamps | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class HostToolDecision:
    """The gateway's decision on a host tool call."""

    decision: HostToolDecisionKind
    tool_class: ToolClass
    """TypeScript: `toolClass`."""
    effective_tool_mode: ToolMode
    """TypeScript: `effectiveToolMode`."""
    required_by_rule: bool
    """TypeScript: `requiredByRule`."""
    message: str
    profile_stamp: str
    """TypeScript: `profileStamp`."""
    arguments_stamp: str
    """TypeScript: `argumentsStamp`."""
    decision_stamp: str
    """TypeScript: `decisionStamp`."""
    principal: AgentPrincipal


@dataclass(frozen=True, slots=True)
class ManifestReportResult:
    """What the server says about a reported manifest. TypeScript: `{ sha256, isNew }`."""

    sha256: str
    is_new: bool
    """False when the same manifest was reported before and only counted. TypeScript: `isNew`."""


def _truthy(value: object) -> bool:
    if value is None or value is False or value == "":
        return False
    return not (isinstance(value, int | float) and not isinstance(value, bool) and value == 0)


class AgentResource:
    """The client's agent: its profile, the events the SDK reports, and approvals the gateway waits for."""

    def __init__(self, transport: FadenstackTransport, agent: str) -> None:
        self._transport = transport
        self.agent = agent
        self.provenance = AgentProvenanceResource(transport, agent)
        """The agent's provenance routes: its marking policy, signed records of placements, placement reports."""

    def _server(self) -> str:
        """The address the person's id is kept for: the server's (`server_url`), which gives the profile and so names the
        person. An API address of its own does not change it, but an earlier app record that names it still counts as this
        server's (`servers.note_api_address`). .NET: `ServerUrl`."""
        server = str(self._transport.server_url)
        servers.note_api_address(server, str(self._transport.api_url))
        return server

    def _route(self, rest: str) -> httpx2.URL:
        return self._transport.gateway(f"v1/agents/{encode_uri_component(self.agent)}/{rest}")

    async def get_profile(self) -> AgentProfile:
        """The agent's current version: model, tool contract, local MCP mode, tool modes; never its instructions.

        An empty answer or JSON null is the server's error, named by its route, never a blank profile (0.3.4). .NET: the same.
        """
        url = self._route("profile")
        answer = await self._transport.get(url)
        if answer is None:
            raise FadenstackError(f"The server sent no answer to GET {route_template(url)}.")
        if not isinstance(answer, Mapping):
            raise FadenstackError(f"The server's answer to GET {route_template(url)} is not a profile.")
        return to_agent_profile(cast("Mapping[str, object]", answer), self._server())

    async def list_tools(self) -> list[AgentToolInfo] | None:
        """The tools of the organisation's MCP servers for the signed-in user and this agent, each with whether it is allowed
        and switched on (`GET /v1/agents/{agent}/tools`). None when the server does not list them (an older one, without the
        route: a 404 whose code is not `agent_not_found`); an unknown agent stays an error. .NET:
        `AgentResource.ListToolsAsync`."""
        try:
            return to_agent_tool_list(await self._transport.get(self._route("tools")))
        except FadenstackApiError as error:
            if error.status == 404 and error.code != "agent_not_found":
                return None
            raise

    async def check_host_tool(self, check: HostToolCheck) -> HostToolDecision:
        """Current policy for a device's explicit user command. Never invokes a native/gateway tool or a model."""
        body: dict[str, Any] = {
            "name": check.name,
            "arguments": dict(check.arguments),
            "tool_mode": str(check.tool_mode),
            "origin": str(check.origin),
        }
        if check.call_id is not None:
            body["call_id"] = check.call_id
        body["phase"] = str(check.phase)
        body["schema_sha256"] = check.schema_sha256
        if check.prepared is not None:
            body["prepared_profile"] = check.prepared.profile_stamp
            body["prepared_arguments"] = check.prepared.arguments_stamp
            body["prepared_decision"] = check.prepared.decision_stamp

        def build() -> RequestSpec:
            spec = json_request("POST", self._route("tools/check"), body)
            headers = {**(spec.headers or {}), "x-faden-conversation-id": check.conversation_id, "x-faden-turn-id": check.turn_id}
            return replace(spec, headers=headers)

        response, text = await self._transport.request(build)
        if not response.is_success:
            raise to_api_error(response, text)
        parsed: object = json.loads(text)
        p = cast("dict[str, Any]", parsed) if isinstance(parsed, dict) else {}
        principal = to_agent_principal(p.get("principal"), self._server())
        decision, tool_class, mode = p.get("decision"), p.get("tool_class"), p.get("effective_tool_mode")
        profile_stamp, arguments_stamp, decision_stamp = p.get("profile_stamp"), p.get("arguments_stamp"), p.get("decision_stamp")
        required, message = p.get("required_by_rule"), p.get("message")
        if (
            decision not in {k.value for k in HostToolDecisionKind}
            or tool_class not in {c.value for c in ToolClass}
            or mode not in {m.value for m in ToolMode}
            or not isinstance(profile_stamp, str)
            or not _DIGEST.fullmatch(profile_stamp)
            or not isinstance(arguments_stamp, str)
            or not _DIGEST.fullmatch(arguments_stamp)
            or not isinstance(decision_stamp, str)
            or not _DIGEST.fullmatch(decision_stamp)
            or not isinstance(required, bool)
            or not isinstance(message, str)
            or principal is None
        ):
            raise FadenstackError("The gateway did not return a valid host-command policy decision.")
        return HostToolDecision(
            decision=HostToolDecisionKind(cast("str", decision)),
            tool_class=ToolClass(cast("str", tool_class)),
            effective_tool_mode=ToolMode(cast("str", mode)),
            required_by_rule=required,
            message=message,
            profile_stamp=profile_stamp,
            arguments_stamp=arguments_stamp,
            decision_stamp=decision_stamp,
            principal=principal,
        )

    async def report(self, events: Sequence[AgentClientEvent]) -> None:
        """Reports what the SDK did -- names, counts, outcomes. Up to 100 per call."""
        if len(events) == 0:
            return
        if len(events) > MAX_EVENTS_PER_REPORT:
            raise ValueError(f"At most {MAX_EVENTS_PER_REPORT} events per report.")
        await self._transport.post(self._route("events"), {"events": [to_wire_event(e) for e in events]})

    async def report_manifest(self, manifest: AppManifest) -> ManifestReportResult:
        """Tells the server what the app brings -- its tools with their classes, its context, its greeting -- for its admins to
        review. The same manifest again is only counted (`is_new` false). TypeScript: `reportManifest`."""
        answer = await self._transport.json("PUT", self._route("manifest"), to_wire_manifest(manifest))
        fields = cast("dict[str, Any]", answer) if isinstance(answer, dict) else {}
        return ManifestReportResult(sha256=js_string(fields.get("sha256")), is_new=_truthy(fields.get("new")))

    async def set_user_language(self, language: str | None) -> str | None:
        """Keeps the language the user picked (a BCP 47 tag such as `de` or `zh-Hans`) for all their clients and the console;
        None forgets it, so each client follows its host. Returns the language kept. An older server, without the route,
        answers 404. TypeScript: `setUserLanguage`."""
        answer = await self._transport.patch(self._route("user"), {"language": language})
        kept = cast("dict[str, Any]", answer).get("language") if isinstance(answer, dict) else None
        return kept if isinstance(kept, str) and kept else None

    async def list_skills(self, *, query: str | None = None, limit: int | None = None) -> SkillList:
        """The skills the signed-in user can pick for a message in this agent's chats (they go as `ChatOptions.skills`): the
        ones a chat could be given, `query` narrowing them by name or description. A server without skills, or an older one
        without the route, offers none (`available` false). TypeScript: `listSkills`."""
        url = self._route("skills")
        if query is not None and query.strip():
            url = url.copy_add_param("q", query.strip()[:200])
        if limit is not None:
            url = url.copy_add_param("limit", str(max(1, min(100, limit))))
        try:
            return to_skill_list(await self._transport.get(url))
        except FadenstackApiError as error:
            if error.status == 404 and error.code != "agent_not_found":
                return SkillList(available=False, skills=[])
            raise

    async def answer_approval(
        self,
        approval_id: str,
        approved: bool,
        scope: AnswerScope | str | None = None,
        arguments_sha256: str | None = None,
    ) -> None:
        """Approves or declines a gateway tool call waiting for the user (`faden.approval_required`). `scope` says how long the
        answer stands (without one, the server's default holds). `arguments_sha256`: the SHA-256 (lowercase hex) of the held
        call's arguments' JSON text, as the audit log keeps it. Send it only to a server whose profile lists
        `client_events.arguments_sha256`; None leaves it out. .NET: `AnswerApprovalAsync(..., argumentsSha256, ...)`.
        TypeScript: `answerApproval` (its overloads that take a signal have no counterpart)."""
        if scope is not None and scope not in {s.value for s in AnswerScope}:
            raise ValueError("Invalid approval answer scope.")
        body: dict[str, Any] = {"approved": approved}
        if scope is not None:
            body["scope"] = str(scope)
        if arguments_sha256 is not None:
            body["arguments_sha256"] = arguments_sha256
        await self._transport.post(self._route(f"approvals/{encode_uri_component(approval_id)}"), body)

    async def create_grant(
        self, request: GrantRequest, *, conversation_id: str | None = None, step_up_proof: str | None = None
    ) -> AgentGrant:
        """The person's confirmed request; only the returned server scope holds. Never create a grant automatically.
        TypeScript: `createGrant`."""
        answer = await self._grant_request("POST", "grants", to_wire_grant(request), conversation_id, step_up_proof)
        return to_agent_grant(answer)

    async def list_grants(self) -> GrantList:
        """The grants the server holds for this agent, device and user, and the server's clock. TypeScript: `listGrants`."""
        value = grant_object(await self._transport.get(self._route("grants")))
        server_now = grant_string(value.get("server_now"))
        if not isinstance(value.get("data"), list):
            raise FadenstackError("Invalid grant list.")
        return GrantList(data=to_agent_grants(cast("list[object]", value["data"]), server_now), server_now=grant_date(server_now))

    async def get_grant(self, id: str) -> AgentGrant:
        """One grant. TypeScript: `getGrant`."""
        return to_agent_grant(await self._transport.get(self._route(f"grants/{encode_uri_component(id)}")))

    async def revoke_grant(self, id: str) -> AgentGrant:
        """Revokes a grant. TypeScript: `revokeGrant`."""
        return to_agent_grant(await self._transport.json("DELETE", self._route(f"grants/{encode_uri_component(id)}")))

    async def pause_grant(self, id: str) -> AgentGrant:
        """Pauses a grant. TypeScript: `pauseGrant`."""
        return to_agent_grant(await self._transport.post(self._route(f"grants/{encode_uri_component(id)}/pause"), {}))

    async def resume_grant(self, id: str) -> AgentGrant:
        """Resumes a paused grant. TypeScript: `resumeGrant`."""
        return to_agent_grant(await self._transport.post(self._route(f"grants/{encode_uri_component(id)}/resume"), {}))

    async def extend_grant(self, id: str, extension: GrantExtension) -> AgentGrant:
        """Extends a grant. TypeScript: `extendGrant`."""
        body: dict[str, Any] = {}
        if extension.minutes is not None:
            body["minutes"] = extension.minutes
        if extension.targets is not None:
            body["targets"] = [t.model_dump(mode="json", exclude_unset=True) for t in extension.targets]
        if extension.shown_text_sha256 is not None:
            body["shown_text_sha256"] = extension.shown_text_sha256
        return to_agent_grant(await self._transport.post(self._route(f"grants/{encode_uri_component(id)}/extend"), body))

    async def report_grant(self, id: str, calls: Sequence[str]) -> GrantReport:
        """Reports the calls the device made under a grant. TypeScript: `reportGrant`."""
        value = grant_object(
            await self._transport.post(self._route(f"grants/{encode_uri_component(id)}/report"), {"calls": list(calls)})
        )
        return GrantReport(
            matched=grant_number(value.get("matched")),
            device_only=grant_number(value.get("device_only")),
            gateway_only=grant_number(value.get("gateway_only")),
        )

    async def start_step_up(self, longest_minutes: int | None = None, client_version: str | None = None) -> StepUpStarted:
        """Codes and proofs are memory-only; the host opens the verified same-server sign-in page. TypeScript:
        `startStepUp`."""
        body: dict[str, Any] = {}
        if longest_minutes is not None:
            body["longest_minutes"] = longest_minutes
        if client_version is not None:
            body["client_version"] = client_version
        value = grant_object(await self._transport.post(self._transport.api("api/agent-tokens/step-ups"), body))
        uri = grant_string(value.get("verification_uri"))
        complete = grant_string(value.get("verification_uri_complete"))
        # A malformed/compromised response cannot redirect the second sign-in to another origin (ASVS 5.0 V3.7).
        if not self._on_api_origin(uri) or not self._on_api_origin(complete):
            raise FadenstackError("The step-up sign-in origin changed.")
        interval = grant_number(value.get("interval"))
        expires_in = grant_number(value.get("expires_in"))
        if not interval or not expires_in:
            raise FadenstackError("Invalid step-up timing.")
        return StepUpStarted(
            step_up_code=grant_string(value.get("step_up_code")),
            user_code=grant_string(value.get("user_code")),
            verification_uri=uri,
            verification_uri_complete=complete,
            expires_in=timedelta(seconds=expires_in),
            interval=timedelta(seconds=interval),
        )

    async def poll_step_up(self, step_up_code: str) -> StepUpPoll:
        """Asks whether the second sign-in is done: the proof, or why not yet (RFC 8628). TypeScript: `pollStepUp`."""
        url = self._transport.api("api/agent-tokens/step-ups/token")
        response, text = await self._transport.request(lambda: json_request("POST", url, {"step_up_code": step_up_code}))
        if not response.is_success:
            if response.status_code == 400:
                value = grant_object(json.loads(text))
                error = value.get("error")
                if isinstance(error, str) and error in _POLL_ERRORS:
                    return StepUpPoll(
                        proof=None,
                        error=StepUpPollError(error),
                        interval=timedelta(seconds=grant_number(value["interval"])) if "interval" in value else None,
                    )
            raise to_api_error(response, text)
        value = grant_object(json.loads(text))
        proof = StepUpProof(
            proof=grant_string(value.get("proof")),
            expires_in=timedelta(seconds=grant_number(value.get("expires_in"))),
            signed_in_at=grant_date(value.get("signed_in_at")),
            method=grant_string(value.get("method")),
        )
        return StepUpPoll(proof=proof, error=None, interval=None)

    def _on_api_origin(self, page: str) -> bool:
        """An absolute http(s) address with the API's scheme, host and port, and no sign-in in the address."""
        try:
            url = absolute_url(page, "page")
        except ValueError:
            return False
        api = self._transport.api_url
        return (
            url.scheme in ("http", "https")
            and not url.userinfo
            and (url.scheme, url.host, url.port) == (api.scheme, api.host, api.port)
        )

    async def _grant_request(
        self, method: str, rest: str, body: object, conversation_id: str | None, step_up_proof: str | None
    ) -> object:
        def build() -> RequestSpec:
            spec = json_request(method, self._route(rest), body)
            headers = dict(spec.headers or {})
            if conversation_id is not None:
                headers["x-faden-conversation-id"] = conversation_id
            if step_up_proof is not None:
                headers["x-faden-step-up"] = step_up_proof
            return replace(spec, headers=headers)

        response, text = await self._transport.request(build)
        if not response.is_success:
            raise to_api_error(response, text)
        return cast("object", json.loads(text))
