"""The backends of the provenance module: the agent's server, and one in memory for tests. TypeScript: `@fadenstack/provenance`
`backend.ts`.

PARITY: no `signal` parameter (PORTING.md section 5). `route` is TypeScript's generic function type, as a protocol.
`MemoryBackend.sign_record`'s signature is `memory.<base64 of the id>.unsigned`, as in TypeScript.
"""

from __future__ import annotations

import base64
import copy
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol, TypeVar

from fadenstack.client import (
    DEFAULT_PROVENANCE_POLICY,
    PROVENANCE_CONTRACT,
    PlacementReport,
    ProvenancePolicy,
    ProvenanceRecordPayload,
    RecordRequest,
    SignedRecord,
    digital_source_type,
    to_provenance_policy,
)
from fadenstack.client.provenance.contract import ModelInfo, SystemInfo

if TYPE_CHECKING:
    from fadenstack.client import FadenstackClient

__all__ = ["MemoryBackend", "RouteCall", "ServerBackend"]

T = TypeVar("T")


class RouteCall(Protocol):
    """How a call goes to the server: the agent's (`AgentContext.route`) refuses it, on the device, while the organisation has the
    agent turned off and notes an `agent_disabled` answer."""

    def __call__(self, call: Callable[[], Awaitable[T]], /) -> Awaitable[T]: ...


async def _direct(call: Callable[[], Awaitable[T]]) -> T:
    return await call()


class ServerBackend:
    """The agent's server: its provenance routes (`client.agent.provenance`)."""

    def __init__(self, client: FadenstackClient, route: RouteCall = _direct) -> None:
        """`route`: how a call goes to the server: the agent's (`agent.route`) refuses it, on the device, while the organisation
        has the agent turned off and notes an `agent_disabled` answer; by default it goes as it is."""
        if client.agent is None:
            raise TypeError("The provenance module needs an agent's client.")
        self._client = client
        self._route = route

    async def policy(self) -> ProvenancePolicy:
        agent = self._client.agent
        assert agent is not None  # noqa: S101
        return await self._route(agent.provenance.policy)

    async def sign_record(self, request: RecordRequest) -> SignedRecord:
        agent = self._client.agent
        assert agent is not None  # noqa: S101
        return await self._route(lambda: agent.provenance.sign_record(request))

    async def report_placement(self, report: PlacementReport) -> None:
        agent = self._client.agent
        assert agent is not None  # noqa: S101
        await self._route(lambda: agent.provenance.report_placement(report))


class MemoryBackend:
    """A backend in memory, for tests and the marker test kit: it signs records with a signature nobody can check, keeps them
    and the placement reports, and can be made unavailable."""

    def __init__(self, policy: ProvenancePolicy | None = None) -> None:
        self.records: list[tuple[RecordRequest, SignedRecord]] = []
        """What was signed: the request and the record. TypeScript: `{ request, signed }` objects."""
        self.reports: list[PlacementReport] = []
        self.down = False
        """While true, every call fails as if the server were down."""
        merged = DEFAULT_PROVENANCE_POLICY.model_dump(mode="json", exclude_none=True)
        if policy is not None:
            merged.update(policy.model_dump(mode="json", exclude_none=True))
        self.policy_value: ProvenancePolicy = to_provenance_policy(merged)
        """TypeScript: `policyValue`."""

    async def policy(self) -> ProvenancePolicy:
        self._check()
        return self.policy_value

    async def sign_record(self, request: RecordRequest) -> SignedRecord:
        self._check()
        record_id = str(uuid.uuid4())
        record = ProvenanceRecordPayload(
            contract=PROVENANCE_CONTRACT,
            id=record_id,
            digital_source_type=digital_source_type(request.edit_kind),
            edit_kind=request.edit_kind,
            system=SystemInfo(name="Fadenstack", version="memory"),
            provider="Example organisation",
            model=ModelInfo(id=request.model, version=None) if request.model else None,
            created_at=datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            receipt_id=request.receipt_id,
            media_type=request.media_type,
            content_hash=request.content_sha256[::-1],
            hash_key_version=1,
            text_hash=request.text_sha256[::-1] if request.text_sha256 else None,
        )
        encoded = base64.b64encode(record_id.encode("ascii")).decode("ascii")
        signed = SignedRecord(record=record, signature=f"memory.{encoded}.unsigned", timestamp=None)
        self.records.append((request.model_copy(), signed))
        return signed

    async def report_placement(self, report: PlacementReport) -> None:
        self._check()
        self.reports.append(copy.deepcopy(report))

    def _check(self) -> None:
        if self.down:
            raise RuntimeError("The provenance service is not available.")
