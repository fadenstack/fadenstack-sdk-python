"""Provenance with no server: the device's own policy defaults, records signed on the device in the server's format
(`DeviceSigner`) with an RFC 3161 time-stamp from DigiCert, and placements in a local log that rotates. Nothing leaves the
device but the signature's hash to the time-stamp authority, and that only when the machine policy allows. TypeScript:
`@fadenstack/provenance` `localBackend.ts`. .NET: `Fadenstack.Provenance/LocalProvenanceBackend.cs` (`LocalProvenanceBackend`,
`LocalProvenanceOptions`, `KeptRecord`).

The local backup: every signed record is kept on the device with its token, in the person's folder: the standalone user's for
the person's own AI, the signed-in person's for an agent of a server (`for_person`) (ASVS 5.0 V14). When
the authority cannot be reached, the record keeps the device's clock, labelled as such (`time_source: device-clock`), and waits
in the queue (the kept records still waiting, so it survives a restart); it is stamped when the authority answers again, so it
then also proves it existed no later than that time.

The record's `content_hash` is the plain SHA-256 of the content (`hash_key_version` 0): a server's is a keyed HMAC under its own
key version, which a device does not have.

Where the files are and how they look is `device_store`'s and the .NET SDK's: a Python app and a .NET app on one device share the
key and read each other's records. A kept record's file is `{"signed": {"record", "signature", "timestamp"}, "time_source",
"queued", "stamped_later_at"}` with the names in snake case and nothing null written, as .NET's `FadenstackJson.Options`
writes it.

PARITY: TypeScript keys the key, the records and the log by principal (`principal` option and context, `userStoreName`) in
IndexedDB; .NET and this SDK keep each person's files in their folder (`DeviceSigner.for_installation`, `device_store`,
`for_person`), so there is no `principal`, `indexedDB`, `crypto`, `maxLogEntries` or `fetch` option: the log rotates by size
(`max_log_bytes`, `keep_logs`), and
`transport` replaces `fetch`. There is no in-memory fallback for the records and the log: the folder is the store.

PARITY: `created_at` is written as TypeScript writes it, `2026-11-14T09:01:00.123Z`; .NET's `DateTimeOffset` is written `+00:00`
instead of `Z` (and without trailing zeros of the fraction), and that is also what its signature covers. A record kept by .NET
reads here and the reverse, because both forms are read (`created_at` stays the text it was written as, and kept records are
ordered by the time it names); a verifier that compares a record's `created_at` with the signed payload's as text finds the
one SDK's records written the other SDK's way.

PARITY: `LocalProvenanceContext` has no `principal()` (see above). `flush_timestamp_queue` takes no signal (PORTING.md section 5).
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Final, Protocol, cast
from uuid import uuid4

import httpx2

from fadenstack.agents import TimestampingMode, TimestampingPolicy, chat_removals
from fadenstack.client import (
    DEFAULT_PROVENANCE_POLICY,
    PROVENANCE_CONTRACT,
    SDK_VERSION,
    PlacementReport,
    ProvenancePolicy,
    RecordRequest,
    SignedRecord,
    digital_source_type,
    to_provenance_policy,
)
from fadenstack.client.logging import FadenstackLogger, write_log
from fadenstack.client.provenance.contract import ModelInfo, ProvenanceRecordPayload, SystemInfo
from fadenstack.client.storage import paths
from fadenstack.provenance import device_store
from fadenstack.provenance.device_signer import DeviceSigner, to_base64
from fadenstack.provenance.log import ProvenanceLog
from fadenstack.provenance.rfc3161 import Rfc3161
from fadenstack.provenance.timestamp_roots import DIGICERT_TIMESTAMP_ROOTS
from fadenstack.secrets import default_protector

__all__ = [
    "AUTHORITY_TIME",
    "DEFAULT_TIMESTAMP_AUTHORITY",
    "DEVICE_CLOCK_TIME",
    "KEY_STORE_RETRY",
    "KeptRecord",
    "LocalProvenanceBackend",
    "LocalProvenanceContext",
    "LocalProvenanceOptions",
]

_MAX_TIMESTAMP_ANSWER: Final = 1024 * 1024
"""The most bytes of a time-stamp authority's answer that are read."""

KEY_STORE_RETRY: Final = timedelta(minutes=1)
"""How long a key in memory signs before the locked key store is asked for the kept key again: it may ask the person each time.
.NET: `LocalProvenanceBackend.KeyStoreRetry`."""

DEFAULT_TIMESTAMP_AUTHORITY: Final = "http://timestamp.digicert.com"
"""DigiCert's public time-stamp service. Plain http is fine: the token is signed, and only a hash leaves."""

AUTHORITY_TIME: Final = "authority"
"""What dated a record: the authority's token."""
DEVICE_CLOCK_TIME: Final = "device-clock"
"""What dated a record: the device's clock, labelled as such, until a token comes."""

_RECORD_ORDER: Final = (
    "contract",
    "id",
    "digital_source_type",
    "edit_kind",
    "system",
    "provider",
    "created_at",
    "media_type",
    "content_hash",
    "hash_key_version",
    "text_hash",
    "model",
    "receipt_id",
)


def _iso(time: datetime) -> str:
    return time.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_time(text: str) -> datetime:
    """An ISO 8601 time, with `Z` or an offset (TypeScript writes the first, .NET the second); naive reads as UTC."""
    time = datetime.fromisoformat(text)
    return time.replace(tzinfo=UTC) if time.tzinfo is None else time.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class KeptRecord:
    """A record kept on the device with its token (the local backup)."""

    signed: SignedRecord
    """The record, its signature and its token (None while it waits)."""
    time_source: str = DEVICE_CLOCK_TIME
    """`authority`: the token dates it; `device-clock`: the device's clock does, labelled as such."""
    queued: bool = False
    """Waiting for a token, because the authority could not be reached when it was signed."""
    stamped_later_at: datetime | None = None
    """When a waiting record got its token: it then proves it existed no later than that."""

    def to_json(self) -> dict[str, object]:
        """The record as .NET's `JsonSerializer.Serialize(kept, FadenstackJson.Options)` writes it: names in snake case, what
        is None left out, the properties in .NET's order."""
        signed = self.signed.model_dump(mode="json", exclude_none=True)
        record = cast("dict[str, object]", signed["record"])
        ordered = {name: record[name] for name in _RECORD_ORDER if name in record}
        ordered.update({name: value for name, value in record.items() if name not in ordered})
        signed["record"] = ordered
        document: dict[str, object] = {"signed": signed, "time_source": self.time_source, "queued": self.queued}
        if self.stamped_later_at is not None:
            document["stamped_later_at"] = _iso(self.stamped_later_at)
        return document

    @staticmethod
    def from_json(document: Mapping[str, object]) -> KeptRecord:
        """A kept record from its JSON, as .NET or this SDK wrote it. `ValueError` (or `TypeError`) for one that is not."""
        signed = SignedRecord.model_validate(document["signed"])
        time_source = document.get("time_source", DEVICE_CLOCK_TIME)
        queued = document.get("queued", False)
        later = document.get("stamped_later_at")
        if not isinstance(time_source, str) or not isinstance(queued, bool) or not (later is None or isinstance(later, str)):
            raise ValueError("Not a kept record.")
        return KeptRecord(signed, time_source, queued, None if later is None else _parse_time(later))

    def created_at(self) -> datetime:
        """The time the record's `created_at` names."""
        return _parse_time(self.signed.record.created_at)


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalProvenanceOptions:
    """What the device's own provenance backend does beyond its defaults."""

    timestamp_authority: str | httpx2.URL | None = DEFAULT_TIMESTAMP_AUTHORITY
    """The RFC 3161 time-stamp authority a record's signature is sent to when the machine policy says `on` (only the signature's
    SHA-256 leaves the device); DigiCert's (`DEFAULT_TIMESTAMP_AUTHORITY`) when omitted, None for none. A policy address replaces
    it; `off` sends nothing. DigiCert answers over plain http, which is fine: the token is signed and only a hash leaves."""
    timestamping: bool = True
    """Whether records are time-stamped at all (the app's own switch; the machine policy has its own)."""
    timestamp_timeout: timedelta = timedelta(seconds=5)
    """How long the authority may take before the record goes without a token and waits in the queue."""
    timestamp_roots: Sequence[bytes] = ()
    """Roots trusted for the authority's certificate besides DigiCert's (`DIGICERT_TIMESTAMP_ROOTS`): DER certificates, the roots
    an organisation's own time-stamp server chains to. The computer's certificate store is not asked. A token whose signer
    chains to none of them does not count."""
    queue_batch: int = 20
    """How many queued records are stamped in one round, once the authority answers again (at least 1)."""
    now: Callable[[], datetime] | None = None
    """The time, for a record's `created_at` and when a waiting record was stamped; tests set it. TypeScript: `now`. .NET:
    `Clock`."""
    transport: httpx2.AsyncBaseTransport | None = None
    """The transport the time-stamp request goes through (tests, a proxy); the SDK's own when omitted. TypeScript: `fetch`."""
    provider: str = "standalone"
    """Who provides the AI system, as the record names it (a server names its organisation)."""
    signer: DeviceSigner | None = field(default=None, repr=False)
    """The signer; the installation's (a key per OS user, kept by the OS key store) when omitted."""
    folder: str | None = None
    """Where the records and the placement log go; the standalone user's `provenance` folder when omitted."""
    max_log_bytes: int = 1024 * 1024
    """The largest the placement log grows before it rotates."""
    keep_logs: int = 3
    """How many rotated logs are kept besides the current one."""
    logger: FadenstackLogger | None = None
    """Where the backend logs what it skips (event ids only, never a value); the agent's logger once it signs a record, else
    none."""


class LocalProvenanceContext(Protocol):
    """What the module tells the local backend about the agent it serves (the backend has no agent argument)."""

    def system(self) -> SystemInfo:
        """The app's name and version for the record's `system`; the SDK's when it described none."""
        ...

    def timestamping(self) -> TimestampingPolicy:
        """The machine policy's `timestamping`: on, off, or the organisation's own server."""
        ...


def _file_state(file: str) -> tuple[int, int, int] | None:
    """What tells one key file from the next: its change time, size and file id; None when there is none."""
    try:
        state = os.stat(file)
    except OSError:
        return None
    return state.st_mtime_ns, state.st_size, state.st_ino


class LocalProvenanceBackend:
    """The device's own provenance backend (see the module docstring)."""

    PLAIN_HASH_KEY_VERSION: Final = 0
    """The `hash_key_version` of a device's record: the content's plain SHA-256. TypeScript: `plainHashKeyVersion`."""

    def __init__(self, options: LocalProvenanceOptions | None = None, context: LocalProvenanceContext | None = None) -> None:
        self.options = LocalProvenanceOptions() if options is None else options
        self._context = context
        self._signer: DeviceSigner | None = self.options.signer
        self._signer_tried: datetime | None = None
        self._signer_lock = threading.Lock()
        self._signer_removals = 0
        self._signer_file: tuple[int, int, int] | None = None
        self._logger: FadenstackLogger | None = self.options.logger
        self._log_lock = threading.Lock()
        self._stamping = False
        """One stamping round at a time (.NET: `SemaphoreSlim.WaitAsync(0)`)."""
        self._user_id = paths.STANDALONE_USER_ID
        """Whose records, key and log these are."""
        self._persons: dict[str, LocalProvenanceBackend] = {}
        self._persons_lock = threading.Lock()

    def for_person(self, user_id: str) -> LocalProvenanceBackend:
        """The backend of a person a server signed in, by their user id as the SDK keeps it (`AgentPrincipal.user_id`): this one
        for the standalone person, one of their own for each other person, with that person's records, signing key and
        placement log in their own folder, where that person's export and "Remove my data" find them, never in the standalone
        person's. The module asks for it by itself when an app passes this backend for an agent of a server; an app asks for it
        to read a person's `kept_records`. The options are shared, a signer given in them too; a folder given in them is the
        standalone person's only. `ValueError` for an empty id. ASVS 5.0 V8.2.2 (data per user). .NET:
        `LocalProvenanceBackend.For`."""
        if not user_id:
            raise ValueError("user_id")
        if user_id == self._user_id:
            return self
        with self._persons_lock:
            person = self._persons.get(user_id)
            if person is None:
                person = LocalProvenanceBackend(replace(self.options, folder=None), self._context)
                person._user_id = user_id
                person._logger = self._logger
                self._persons[user_id] = person
            return person

    def use_logger(self, logger: FadenstackLogger | None) -> None:
        """The agent's logger, unless the app passed its own. .NET: `UseLogger`."""
        if self.options.logger is None:
            self._logger = logger
            with self._persons_lock:
                persons = list(self._persons.values())
            for person in persons:
                person._logger = logger

    async def signer(self) -> DeviceSigner:
        """The device's signer (made, or read from the OS key store, on first use); the app's own (`options.signer`) when it
        passed one. A key whose file is gone or was replaced is not used any more, nor a key in memory once the person's data was
        removed: after "Remove my data", here or in another app, the next record is signed with a new key, never with the removed
        one (OWASP ASVS 5.0 V11 key management, V14.2.7). While the key store is locked a key in memory signs, one for all of
        that time, and the kept key is asked for again after `KEY_STORE_RETRY`; a kept key is never written over meanwhile
        (`DeviceSigner.for_installation`). A signer that could not be made at all (the error is raised) is tried again on the
        next call. .NET: `LocalProvenanceBackend.Signer`."""
        if self.options.signer is not None:
            return self.options.signer
        with self._signer_lock:
            protector = default_protector()
            now = self._now()
            removals = chat_removals.count(paths.user_folder(self._user_id), None)
            before = self._signer if removals == self._signer_removals else None  # a removal takes a key in memory too
            waited = self._signer_tried is not None and abs(now - self._signer_tried) < KEY_STORE_RETRY
            if before is not None and not before.persisted and (not protector.encrypts or waited):
                return before
            file = device_store.key_file_of(self._user_id)
            there = _file_state(file)  # looked at before the key is read, so one replaced meanwhile is read next time
            if before is not None and before.persisted and there is not None and there == self._signer_file:
                return before
            # The one before is not closed: a record may be being signed with it.
            signer = DeviceSigner.for_installation(file, protector)
            if before is not None and not before.persisted and not signer.persisted:
                signer = before  # still locked: one key in memory for all of that time, not one per try
            self._signer, self._signer_removals, self._signer_tried = signer, removals, now
            self._signer_file = there if there is not None else _file_state(file)
            return signer

    def _now(self) -> datetime:
        return datetime.now(UTC) if self.options.now is None else self.options.now()

    def _folder(self) -> str:
        return self.options.folder if self.options.folder is not None else device_store.folder_of(self._user_id)

    async def policy(self) -> ProvenancePolicy:
        """The local defaults: mark everything but standard editing (the default exempt kinds), record what is missing."""
        return to_provenance_policy(DEFAULT_PROVENANCE_POLICY.model_dump(mode="json", exclude_none=True))

    async def sign_record(self, request: RecordRequest) -> SignedRecord:
        system = self._context.system() if self._context is not None else SystemInfo(name="Fadenstack SDK", version=SDK_VERSION)
        now = self._now().astimezone(UTC)
        created = now.replace(microsecond=now.microsecond // 1000 * 1000)  # to the millisecond, so it reads back as it was signed
        # Left out when empty, as .NET's JSON leaves out nulls: what is signed is exactly what the record says.
        record = ProvenanceRecordPayload(
            contract=PROVENANCE_CONTRACT,
            id=str(uuid4()),
            digital_source_type=digital_source_type(request.edit_kind),
            edit_kind=request.edit_kind,
            system=system,
            provider=self.options.provider,
            created_at=_iso(created),
            media_type=request.media_type,
            content_hash=request.content_sha256,
            hash_key_version=self.PLAIN_HASH_KEY_VERSION,
            text_hash=request.text_sha256 or None,
            model=ModelInfo(id=request.model) if request.model else None,
            receipt_id=request.receipt_id or None,
        )
        payload = record.model_dump(mode="json", exclude_none=True)
        signature = (await self.signer()).sign(payload)
        # The machine policy may name its own server, or switch time-stamps off: then nothing leaves the device at all.
        authority = self._authority()
        timestamp = None if authority is None else await self._timestamp(signature, authority)
        signed = SignedRecord(record=record, signature=signature, timestamp=timestamp)
        self._keep(
            KeptRecord(
                signed,
                DEVICE_CLOCK_TIME if timestamp is None else AUTHORITY_TIME,
                queued=timestamp is None and authority is not None,
            )
        )
        # The authority answers: what waited while it did not is stamped now.
        if timestamp is not None and authority is not None:
            await self._stamp_queued(authority)
        return signed

    async def flush_timestamp_queue(self) -> int:
        """Stamps the records that wait in the queue, when the authority the policy names answers (an app may call it at start;
        signing a record does it too, once the authority answers). The number stamped; 0 when there is no authority, or another
        round is on its way."""
        authority = self._authority()
        return 0 if authority is None else await self._stamp_queued(authority)

    async def kept_records(self) -> list[KeptRecord]:
        """The records kept on the device, oldest first: each with its token, or labelled with the device's clock."""
        kept: list[KeptRecord] = []
        for document in device_store.read_records(self._folder(), self._rejected):
            try:
                kept.append(KeptRecord.from_json(document))
            except (ValueError, TypeError, KeyError):
                continue  # a damaged entry costs only that entry
        epoch = datetime.min.replace(tzinfo=UTC)

        def created(record: KeptRecord) -> datetime:
            try:
                return record.created_at()
            except ValueError:
                return epoch

        return sorted(kept, key=created)

    def _rejected(self) -> None:
        write_log(self._logger, ProvenanceLog.RECORD_ID_REJECTED, {})  # an id that is no GUID is never turned into a path

    def _authority(self) -> str | None:
        """The authority for the policy: its own server, the app's (DigiCert's by default) for `on`, none for `off`. .NET:
        `AuthorityFor`."""
        if not self.options.timestamping:
            return None
        policy = self._context.timestamping() if self._context is not None else TimestampingPolicy.ON
        if policy.mode is TimestampingMode.OFF:
            return None
        if policy.mode is TimestampingMode.OWN_SERVER:
            return None if policy.server is None else str(policy.server)
        own = self.options.timestamp_authority
        return None if own is None else str(own)

    async def _stamp_queued(self, authority: str) -> int:
        if self._stamping:
            return 0  # another stamping round is on its way
        self._stamping = True
        try:
            stamped = 0
            waiting = [kept for kept in await self.kept_records() if kept.queued][: max(1, self.options.queue_batch)]
            for kept in waiting:
                token = await self._timestamp(kept.signed.signature, authority)
                if token is None:
                    break  # the authority stopped answering: the rest waits on
                # The record's own `created_at` is the device's clock, so its time source stays; the token proves it existed
                # by now.
                self._keep(
                    replace(
                        kept,
                        signed=kept.signed.model_copy(update={"timestamp": token}),
                        queued=False,
                        stamped_later_at=self._now(),
                    )
                )
                stamped += 1
            return stamped
        finally:
            self._stamping = False

    def _keep(self, kept: KeptRecord) -> None:
        if not device_store.keep_record(self._folder(), kept.signed.record.id, kept.to_json()):
            write_log(self._logger, ProvenanceLog.RECORD_ID_REJECTED, {})

    async def report_placement(self, report: PlacementReport) -> None:
        """Appends the report to the local log; nothing leaves the device."""
        device_store.append_placement(
            self._folder(),
            report.model_dump(mode="json", exclude_none=True),
            self.options.max_log_bytes,
            self.options.keep_logs,
            self._log_lock,
        )

    async def placements(self) -> list[PlacementReport]:
        """The placement log, oldest first (what the host shows or exports; the log holds hashes and outcomes, never content)."""
        reports: list[PlacementReport] = []
        for document in device_store.read_placements(self._folder(), self.options.keep_logs):
            try:
                reports.append(PlacementReport.model_validate(document))
            except ValueError:
                continue
        return reports

    async def _timestamp(self, signature: str, authority: str) -> str | None:
        """An RFC 3161 token over the signature's bytes (as the engine's), base64 of the authority's whole answer; None when the
        authority does not answer, or answers with a token whose signature, certificate or nonce does not check out."""
        nonce = bytearray(secrets.token_bytes(8))
        nonce[0] = (nonce[0] & 0x7F) | 0x40  # positive, and never a leading zero
        digest = hashlib.sha256(DeviceSigner.signature_bytes(signature)).digest()
        body = Rfc3161.request(digest, bytes(nonce))
        try:
            async with (
                asyncio.timeout(self.options.timestamp_timeout.total_seconds()),
                httpx2.AsyncClient(transport=self.options.transport, follow_redirects=False, timeout=None) as http,
                # PARITY: TypeScript and .NET read an answer of any size; here one beyond 1 MiB is a bad answer (a token is a few
                # kilobytes), read as a stream so that it is never held whole.
                http.stream("POST", authority, content=body, headers={"Content-Type": "application/timestamp-query"}) as response,
            ):
                if not response.is_success:
                    return None
                received = bytearray()
                async for chunk in response.aiter_bytes():
                    received.extend(chunk)
                    if len(received) > _MAX_TIMESTAMP_ANSWER:
                        return None
                answer = bytes(received)
            # The token must be signed by the authority's certificate, which chains to a root we trust, over our hash with our
            # nonce; anything else is no token.
            roots = [*DIGICERT_TIMESTAMP_ROOTS, *self.options.timestamp_roots]
            return to_base64(answer) if await Rfc3161.grants(answer, digest, bytes(nonce), roots, self._now()) else None
        except (httpx2.HTTPError, TimeoutError):
            return None  # offline, slow or a bad answer: the device's clock, as without an authority
