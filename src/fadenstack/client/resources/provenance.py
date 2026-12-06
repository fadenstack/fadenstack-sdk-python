"""The provenance routes of the agent and of the server. TypeScript: `@fadenstack/client` `resources/provenance.ts`.

There is no `signal`: Python cancels the task. A request that is not a hash or names no edit kind, and a check of both a text and
a file, is a `ValueError` (TypeScript: a `TypeError`; PORTING.md section 5). The server's answers are read into the contract's
models once they have the shape TypeScript checks for; one that does not fit the model is refused with the same sentence.
"""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING, Any, Final, cast

from pydantic import ValidationError

from fadenstack.client.errors import FadenstackError
from fadenstack.client.http.transport import FadenstackTransport, encode_uri_component
from fadenstack.client.provenance.contract import (
    DEFAULT_PROVENANCE_POLICY,
    Anchors,
    EditKind,
    OnMissing,
    PlacementReport,
    ProvenancePolicy,
    RecordRequest,
    SignedRecord,
    VerifyRequest,
    VerifyResult,
    is_edit_kind,
)

if TYPE_CHECKING:
    import httpx2

__all__ = ["AgentProvenanceResource", "ProvenanceResource", "to_provenance_policy", "to_signed_record"]

_SHA256: Final = re.compile(r"[0-9a-f]{64}")


def _obj(value: object) -> dict[str, Any] | None:
    return cast("dict[str, Any]", value) if isinstance(value, dict) else None


class AgentProvenanceResource:
    """The agent's provenance routes: its marking policy, signing the record of a placement, and reporting where content
    went. Content never goes to the server: a record is signed by the content's hash."""

    def __init__(self, transport: FadenstackTransport, agent: str) -> None:
        self._transport = transport
        self._agent = agent

    def _route(self, rest: str) -> httpx2.URL:
        return self._transport.gateway(f"v1/agents/{encode_uri_component(self._agent)}/provenance/{rest}")

    async def policy(self) -> ProvenancePolicy:
        """The agent's marking policy (`GET .../provenance/policy`), completed with the contract's defaults."""
        return to_provenance_policy(await self._transport.get(self._route("policy")))

    async def sign_record(self, request: RecordRequest) -> SignedRecord:
        """Records one placement and has the server sign the record (`POST .../provenance/records`). The request holds the
        content's SHA-256 (`text_sha256`, `bytes_sha256`), never the content. TypeScript: `signRecord`."""
        if not _SHA256.fullmatch(request.content_sha256):
            raise ValueError("content_sha256 is a SHA-256 in lowercase hex.")
        if request.text_sha256 and not _SHA256.fullmatch(request.text_sha256):
            raise ValueError("text_sha256 is a SHA-256 in lowercase hex.")
        if not is_edit_kind(request.edit_kind):
            raise ValueError(f"Not an edit kind: '{request.edit_kind}'.")
        body: dict[str, Any] = {
            "content_sha256": request.content_sha256,
            "media_type": request.media_type,
            "edit_kind": str(request.edit_kind),
        }
        if request.text_sha256:
            body["text_sha256"] = request.text_sha256
        if request.receipt_id:
            body["receipt_id"] = request.receipt_id
        if request.model:
            body["model"] = request.model
        return to_signed_record(await self._transport.post(self._route("records"), body))

    async def report_placement(self, report: PlacementReport) -> None:
        """Reports a placement (`POST .../provenance/placements`): where content went and which layers held. TypeScript:
        `reportPlacement`."""
        await self._transport.post(self._route("placements"), report.model_dump(mode="json", exclude_unset=True))

    async def verify(self, request: VerifyRequest) -> VerifyResult:
        """Checks content for marks with the agent's token (`POST .../provenance/verify`). Nothing submitted is kept."""
        return await _verify_at(self._transport, self._route("verify"), request)


class ProvenanceResource:
    """The server's provenance routes any client may use: the anchors that check signatures, and the detector."""

    def __init__(self, transport: FadenstackTransport, agent: str | None = None) -> None:
        """`agent`: the client's agent, whose route `verify` takes (an agent token is refused on the user's route)."""
        self._transport = transport
        self._agent = agent

    async def anchors(self) -> Anchors:
        """Every signing certificate chain the installation used and the CAs they end in (`GET /v1/provenance/anchors`)."""
        answer = _obj(await self._transport.get(self._transport.gateway("v1/provenance/anchors")))
        if (
            answer is None
            or not isinstance(answer.get("signing_chains"), list)
            or not isinstance(answer.get("trust_anchors"), list)
            or _obj(answer.get("detector")) is None
        ):
            raise FadenstackError("The server's anchors are not in the provenance/v1 shape.")
        try:
            return Anchors.model_validate(answer)
        except ValidationError:
            raise FadenstackError("The server's anchors are not in the provenance/v1 shape.") from None

    async def verify(self, request: VerifyRequest) -> VerifyResult:
        """Checks content for marks. Nothing submitted is kept. An agent's client checks on its agent's route (`POST
        /v1/agents/{agent}/provenance/verify`, its agent token), as its other routes go; a client without an agent on the
        signed-in user's (`POST /v1/provenance/verify`)."""
        route = (
            f"v1/agents/{encode_uri_component(self._agent)}/provenance/verify"
            if self._agent is not None
            else "v1/provenance/verify"
        )
        return await _verify_at(self._transport, self._transport.gateway(route), request)


async def _verify_at(transport: FadenstackTransport, url: httpx2.URL, request: VerifyRequest) -> VerifyResult:
    if (request.text is not None) == (request.file is not None):
        raise ValueError("Check either a text or a file (base64), not both and not neither.")
    if request.file is not None and not request.media_type:
        raise ValueError("A file to check needs its media_type.")
    answer = _obj(await transport.post(url, request.model_dump(mode="json", exclude_unset=True)))
    if answer is None or not isinstance(answer.get("verdict"), str) or not isinstance(answer.get("findings"), list):
        raise FadenstackError("The server's verify result is not in the provenance/v1 shape.")
    try:
        return VerifyResult.model_validate(answer)
    except ValidationError:
        raise FadenstackError("The server's verify result is not in the provenance/v1 shape.") from None


def to_provenance_policy(json: object) -> ProvenancePolicy:
    """A policy from the server, completed with the contract's defaults; a field of the wrong type takes its default.
    TypeScript: `toProvenancePolicy` (`Required<ProvenancePolicy>`)."""
    p = _obj(json) or {}
    d = DEFAULT_PROVENANCE_POLICY
    tokens = p.get("short_text_tokens")
    kinds = p.get("exempt_edit_kinds")
    return ProvenancePolicy(
        on_missing=OnMissing.REFUSE if p.get("on_missing") == "refuse" else OnMissing.RECORD,
        short_text_tokens=(
            int(tokens)  # a whole number stays itself; a fraction is cut (`Math.floor`, never negative here)
            if isinstance(tokens, int | float) and not isinstance(tokens, bool) and math.isfinite(tokens) and tokens >= 0
            else d.short_text_tokens
        ),
        exempt_edit_kinds=(
            tuple(EditKind(k) for k in cast("list[Any]", kinds) if is_edit_kind(k))
            if isinstance(kinds, list)
            else d.exempt_edit_kinds
        ),
        internal_technical=_flag(p, "internal_technical", d.internal_technical),
        visible_label=_flag(p, "visible_label", d.visible_label),
        output_log=_flag(p, "output_log", d.output_log),
    )


def _flag(p: dict[str, Any], key: str, default: bool | None) -> bool | None:
    value = p.get(key)
    return value if isinstance(value, bool) else default


def to_signed_record(json: object) -> SignedRecord:
    """A signed record from the server, kept exactly as it came (its signature covers it); refused if it is not one.
    TypeScript: `toSignedRecord`."""
    answer = _obj(json)
    record = _obj(answer.get("record")) if answer is not None else None
    if (
        answer is None
        or record is None
        or not isinstance(record.get("id"), str)
        or not record["id"]
        or not isinstance(answer.get("signature"), str)
    ):
        raise FadenstackError("The server's signed record is not in the provenance/v1 shape.")
    try:
        return SignedRecord.model_validate(answer)
    except ValidationError:
        raise FadenstackError("The server's signed record is not in the provenance/v1 shape.") from None
