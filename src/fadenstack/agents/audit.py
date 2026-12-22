"""The person's own record of what the agent's tools did on this device: the chain, its seals, the export and the logs.
TypeScript: `@fadenstack/agents` `audit.ts`. .NET: `Fadenstack.Agents/Audit/AuditModel.cs` (`AuditChain`, the entry types),
`AuditExport.cs` and `AuditLog.cs`.

The chain (the canonical text, the hashes and the seals) is the same bytes in the TypeScript, the .NET and this SDK; the
shared test vectors are in the tests of all three.

Python adaptations:

- `IndexedDbAuditLog` is `FileAuditLog` here, as in the .NET SDK: where TypeScript keeps data in the browser's IndexedDB, a
  Python app keeps the .NET SDK's files, so a Python app and a .NET app of one OS user read and write the same record.
- The functions TypeScript makes `async` only because WebCrypto is (`audit_hash`, `audit_seal`, `audit_anchor_seal`,
  `audit_head_seal`, `arguments_sha256`, `next_audit_entry`, `verify_audit_chain`) are plain functions here, as in .NET: they
  do no input or output.
- `class` is `class_` (a Python keyword) in `AuditRecord` and `AuditEntry`; the wire and the export keep `class`.
- A point in time is an aware `datetime` in UTC, to the millisecond (`AuditEntry.time`, `AuditVerification.first_time`).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from types import TracebackType
from typing import Final, Protocol, cast

from fadenstack.agents.store_support import dotnet_json, parse_instant
from fadenstack.client.logging import FadenstackLogger
from fadenstack.client.storage import paths
from fadenstack.secrets import (
    SecretProtectionError,
    SecretProtector,
    default_protector,
    owner_only,
    read_shared,
    write_owner_only,
)

__all__ = [
    "ARGUMENTS_SHA256_FEATURE",
    "AUDIT_VERSION",
    "AUDIT_ZEROS",
    "AuditAnchor",
    "AuditDecisions",
    "AuditEntry",
    "AuditExportFormat",
    "AuditHead",
    "AuditKinds",
    "AuditLink",
    "AuditLog",
    "AuditOutcomes",
    "AuditProblems",
    "AuditRecord",
    "AuditRetention",
    "AuditScopes",
    "AuditVerification",
    "FileAuditLog",
    "MemoryAuditLog",
    "arguments_sha256",
    "audit_anchor_seal",
    "audit_canonical_text",
    "audit_export_text",
    "audit_from_wire",
    "audit_hash",
    "audit_head_seal",
    "audit_iso",
    "audit_seal",
    "audit_to_wire",
    "csv_cell",
    "next_audit_entry",
    "verify_audit_chain",
]


class AuditKinds:
    """What an audit entry is about. Only `TOOL` exists today; the field stays so later kinds fit. TypeScript: `AuditKinds`
    (`tool` is `TOOL`). .NET: `AuditKinds`."""

    TOOL: Final = "tool"


class AuditDecisions:
    """Who or what let a tool call run, or stopped it (`AuditRecord.decision`). The SDK writes exactly these; a later version
    may add more, so a reader treats an unknown one as "other". TypeScript: `AuditDecisions` (`askedApproved` is
    `ASKED_APPROVED`...). .NET: `AuditDecisions`."""

    ASKED_APPROVED: Final = "asked_approved"
    """The person was asked and allowed it (the scope says for how long)."""
    ASKED_DENIED: Final = "asked_denied"
    """The person was asked and declined."""
    ASKED_TIMEOUT: Final = "asked_timeout"
    """The person was asked and did not answer in time: the call did not run."""
    SAVED_APPROVAL: Final = "saved_approval"
    """An approval the person gave earlier stood: "Allow always" on this device, or "for this chat"."""
    MODE: Final = "mode"
    """Nobody was asked: the chat's tool mode lets this class of tool run."""
    RULE_ALLOWED: Final = "rule_allowed"
    """The server's rule for host tools said allow, and nobody was asked."""
    RULE_DENIED: Final = "rule_denied"
    """A rule refused it: the server's deny rule, or the app's own hook."""
    SERVER_GRANT: Final = "server_grant"
    """A grant the server holds (a time grant, a stretch of work, or the chat's Bypass) let it run, and nobody was asked."""
    FLOOR: Final = "floor"
    """The approval floor says the question is never skipped, and the app has no way to ask it (no approval handler): the call
    did not run."""
    HIDDEN: Final = "hidden"
    """The chat's tool mode (ReadOnly) hides this tool: the call was refused."""
    NONE: Final = "none"
    """Nothing was decided: the tool does not exist, its arguments were not JSON, or the call stopped before a decision."""


class AuditOutcomes:
    """What became of a tool call (`AuditRecord.outcome`). TypeScript: `AuditOutcomes` (`notRun` is `NOT_RUN`). .NET:
    `AuditOutcomes`."""

    RAN: Final = "ran"
    """The tool ran and returned. For a gateway tool the server runs, the call was released to it."""
    FAILED: Final = "failed"
    """The tool ran and failed."""
    REFUSED: Final = "refused"
    """Somebody or something refused it (the person, a rule, the mode)."""
    CANCELLED: Final = "cancelled"
    """The turn was stopped while the call waited or ran."""
    NOT_RUN: Final = "not_run"
    """It never ran and nobody refused it (unknown tool, arguments that were not JSON, a check that could not be made)."""


class AuditScopes:
    """For how long an approval holds (`AuditRecord.scope`). TypeScript: `AuditScopes`. .NET: `AuditScopes`."""

    ONCE: Final = "once"
    CHAT: Final = "chat"
    ALWAYS: Final = "always"
    TIME: Final = "time"


class AuditProblems:
    """The kinds of problem `AuditVerification.problem` names. TypeScript: `AuditProblems` (`seqGap` is `SEQ_GAP`...). .NET:
    `AuditProblems`."""

    UNREADABLE: Final = "unreadable_line"
    """A line cannot be decrypted or parsed (damaged, or another person's)."""
    SEQ_GAP: Final = "seq_gap"
    """A seq is missing, repeated or out of order (a deleted or swapped entry)."""
    PREV_MISMATCH: Final = "prev_mismatch"
    """An entry's `prev` is not the previous entry's hash."""
    HASH_MISMATCH: Final = "hash_mismatch"
    """An entry's hash is not what its fields give (a changed field)."""
    SEAL_MISMATCH: Final = "seal_mismatch"
    """An entry's seal does not hold under this log's key (forged, or from another log)."""
    ANCHOR_MISMATCH: Final = "anchor_mismatch"
    """The anchor left by a prune does not hold, or does not match the first entry."""
    ANCHOR_MISSING: Final = "anchor_missing"
    """The log starts after seq 1 and no anchor says why."""
    KEY_MISSING: Final = "key_missing"
    """The log has entries and the seal key is gone: no seal can be checked."""
    HEAD_MISMATCH: Final = "head_mismatch"
    """The last entry is not the one the sealed head names: entries after the head's number are missing (the tail was cut), or
    the head names another hash, or was forged."""
    HEAD_MISSING: Final = "head_missing"
    """The log has entries and no head: the head was deleted (or the log is from before the head existed and has not been
    written to since)."""


class AuditRetention:
    """How long entries are kept: 180 days unless the machine policy's `auditRetentionDays` says otherwise (30 to 3650).
    TypeScript: `AuditRetention` (`defaultDays` is `DEFAULT_DAYS`, `isValid` is `is_valid`). .NET: `AuditRetention`."""

    DEFAULT_DAYS: Final = 180
    MIN_DAYS: Final = 30
    MAX_DAYS: Final = 3650

    @staticmethod
    def is_valid(days: int) -> bool:
        """Whether `days` is a whole number within what the policy may set."""
        return isinstance(days, int) and not isinstance(days, bool) and 30 <= days <= 3650  # pyright: ignore[reportUnnecessaryIsInstance]


ARGUMENTS_SHA256_FEATURE: Final = "client_events.arguments_sha256"
"""The profile's feature that lets the SDK send `arguments_sha256` in its events and answers (an older server refuses the
batch)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditRecord:
    """One tool call decision and outcome, as an app hands it to `AuditLog.append`: content-free (no prompt, answer, argument
    or result text). The log adds `seq`, `prev`, `hash` and `seal`. TypeScript: `AuditRecord`. .NET: `AuditRecord`."""

    app: str
    """The app's name, as the per-app records use it (`appName`)."""
    agent: str
    """The agent's slug."""
    chat: str
    """The chat's (session's) id."""
    turn: str
    """The turn's id."""
    tool: str
    """The tool's name; `(unknown)` for a name the model made up."""
    class_: str
    """The tool's class by its wire name (`read`, `write`, `destructive`, `unknown`). TypeScript: `class`."""
    decision: str
    """`AuditDecisions`."""
    outcome: str
    """`AuditOutcomes`."""
    time: datetime | None = None
    """When it happened, kept to the millisecond, UTC; absent: now. TypeScript: an ISO 8601 text."""
    kind: str | None = None
    """`AuditKinds`; `tool` by default."""
    source: str | None = None
    """Where the tool comes from (`host`, `mcp`, `skills`, `web`, `gateway`, ...), as the approvals key it."""
    server: str | None = None
    """The MCP server's label, for an MCP tool."""
    scope: str | None = None
    """`AuditScopes`, or absent."""
    arguments_sha256: str | None = None
    """SHA-256, lowercase hex, of the call's arguments JSON text (`arguments_sha256`); absent when the SDK never had the
    text."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditEntry:
    """An entry of the log: the record, its place in the chain, its hash and its seal. TypeScript: `AuditEntry`. .NET:
    `AuditEntry`. An entry that has no `hash` and `seal` yet (both empty) is what `audit_hash` and `audit_canonical_text` take."""

    seq: int
    time: datetime
    """UTC to the millisecond (`2026-11-16T09:30:00.123Z` as text)."""
    app: str
    agent: str
    chat: str
    turn: str
    tool: str
    class_: str
    decision: str
    outcome: str
    kind: str = AuditKinds.TOOL
    source: str | None = None
    server: str | None = None
    scope: str | None = None
    arguments_sha256: str | None = None
    prev: str = "0" * 64
    """The previous entry's `hash`; 64 zeros for seq 1."""
    hash: str = ""
    """SHA-256, lowercase hex, of the canonical text (`audit_canonical_text`)."""
    seal: str = ""
    """Base64 HMAC-SHA256 of `hash` under the log's own key."""


@dataclass(frozen=True, slots=True)
class AuditVerification:
    """What `AuditLog.verify` found. A problem names its kind and the entry's seq, never content. TypeScript:
    `AuditVerification`. .NET: `AuditVerification`."""

    intact: bool
    """Every line reads, `seq` has no gap, every `prev` links, every hash and seal holds, and the first entry links to the
    anchor (or to zeros at seq 1)."""
    entries: int
    """How many entries the log holds now."""
    first_seq: int | None = None
    first_time: datetime | None = None
    last_time: datetime | None = None
    broken_at_seq: int | None = None
    """Where the chain breaks: the seq of the entry that does not hold (for a line that cannot be read or a gap, the seq that
    was expected)."""
    problem: str | None = None
    """One of `AuditProblems`."""


class AuditExportFormat(StrEnum):
    """The format of `AuditLog.export`. TypeScript: `"csv" | "html"` (same values). .NET: `AuditExportFormat`."""

    CSV = "csv"
    HTML = "html"


@dataclass(frozen=True, slots=True)
class AuditHead:
    """The sealed head: the last entry's number and hash, written with every append, so that cutting off the end of the log is
    found. .NET: `audit-head.json`."""

    seq: int
    hash: str
    seal: str


@dataclass(frozen=True, slots=True)
class AuditAnchor:
    """The sealed mark a prune leaves: the last removed entry's seq and hash. .NET: `audit-anchor.json`."""

    seq: int
    hash: str
    pruned_at: datetime
    seal: str


class AuditLink(Protocol):
    """What the next entry links to: the seq and hash of the one before (an `AuditEntry`, an `AuditAnchor` or an `AuditHead`
    will do). Not in TypeScript, where it is an object type of the parameter."""

    @property
    def seq(self) -> int: ...

    @property
    def hash(self) -> str: ...


class AuditLog(Protocol):
    """The person's own tamper-evident record of what the agent's tools did on this device: one entry per tool call decision
    and outcome, content-free, every app of the person writing into the same log. Hash-chained and sealed, so a changed,
    deleted, swapped or forged entry is found by `verify`. OWASP ASVS 5.0 V16 (security logging: integrity, protection,
    retention). .NET: `IAuditLog`.

    PARITY: the TypeScript text says "in this browser"; here, as in .NET, it is "on this device".
    """

    async def append(self, record: AuditRecord) -> AuditEntry:
        """Adds an entry after the last one. Never forks the chain, whatever other apps of the person write at the same time."""
        ...

    async def verify(self) -> AuditVerification:
        """Checks the whole chain."""
        ...

    async def export(self, format: AuditExportFormat) -> str:
        """Every entry readable, with the verification result at the top: a CSV, or one self-contained HTML page (a table,
        escaped text, inline CSS, no script, no outside resource), as text."""
        ...

    async def prune(self, retention_days: int) -> int:
        """Removes the entries older than `retention_days` days from the start of the log and says how many went. The last
        removed entry's seq and hash stay in the sealed anchor, so what is left still verifies."""
        ...


# ---- the chain: the same bytes as .NET's `AuditChain` (shared test vectors in both suites) ----

AUDIT_VERSION: Final = "fadenstack.audit.v1"
"""The first line of the canonical text."""
_ANCHOR_VERSION: Final = "fadenstack.audit.anchor.v1"
_HEAD_VERSION: Final = "fadenstack.audit.head.v1"

AUDIT_ZEROS: Final = "0" * 64
"""The `prev` of seq 1: 64 zeros."""

_ISO_TIME: Final = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", re.ASCII)


def audit_canonical_text(e: AuditEntry) -> str:
    """The canonical text of an entry: the version, then seq, time, kind, app, agent, chat, turn, tool, class, source, server,
    decision, scope, outcome, arguments_sha256 and prev, joined by a line feed; absent is the empty string. Never a JSON
    serialization, so all the SDKs agree byte for byte. The entry's `hash` and `seal` are not part of it. .NET:
    `AuditChain.CanonicalText`."""
    return "\n".join(
        [
            AUDIT_VERSION,
            str(e.seq),
            audit_iso(e.time),
            e.kind,
            e.app,
            e.agent,
            e.chat,
            e.turn,
            e.tool,
            e.class_,
            e.source or "",
            e.server or "",
            e.decision,
            e.scope or "",
            e.outcome,
            e.arguments_sha256 or "",
            e.prev,
        ]
    )


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _hmac(key: bytes, text: str) -> str:
    return base64.b64encode(hmac.new(key, text.encode("utf-8"), hashlib.sha256).digest()).decode("ascii")


def audit_hash(e: AuditEntry) -> str:
    """The entry's hash: SHA-256 of `audit_canonical_text` (UTF-8), lowercase hex. .NET: `AuditChain.HashOf`."""
    return _sha256_hex(audit_canonical_text(e))


def audit_seal(key: bytes, hash: str) -> str:
    """The seal of a hash: base64 of HMAC-SHA256 under `key`, over the hash text (ASCII). .NET: `AuditChain.SealOf`."""
    return _hmac(key, hash)


def audit_anchor_seal(key: bytes, seq: int, hash: str) -> str:
    """The anchor's seal: HMAC-SHA256 over the anchor version, the seq and the hash. .NET: `AuditChain.AnchorSeal`."""
    return _hmac(key, f"{_ANCHOR_VERSION}\n{seq}\n{hash}")


def audit_head_seal(key: bytes, seq: int, hash: str) -> str:
    """The head's seal: the same shape as the anchor's, under the head version. .NET: `AuditChain.HeadSeal`."""
    return _hmac(key, f"{_HEAD_VERSION}\n{seq}\n{hash}")


def arguments_sha256(arguments_json: str) -> str:
    """The arguments hash: SHA-256 of the arguments' JSON text, UTF-8, lowercase hex. The text is the model's
    `function.arguments` string exactly as the stream carried it (blank: `{}`, as the SDK writes it back). .NET:
    `AuditChain.ArgumentsSha256`."""
    return _sha256_hex(arguments_json)


def _utc_ms(time_: datetime | int | float | str) -> datetime:
    """A point in time as an aware UTC `datetime`, cut to the millisecond (a naive one is taken as UTC; a number is
    milliseconds since 1970, as TypeScript's `Date` takes it)."""
    if isinstance(time_, datetime):
        value = time_ if time_.tzinfo is not None else time_.replace(tzinfo=UTC)
    elif isinstance(time_, str):
        parsed = datetime.fromisoformat(time_)
        value = parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    else:
        value = datetime.fromtimestamp(time_ / 1000, UTC)
    value = value.astimezone(UTC)
    return value.replace(microsecond=value.microsecond // 1000 * 1000)


def audit_iso(time_: datetime | int | float | str) -> str:
    """A time as the chain writes it: UTC, ISO 8601, to the millisecond (`2026-11-16T09:30:00.123Z`)."""
    t = _utc_ms(time_)
    return f"{t.year:04d}-{t.month:02d}-{t.day:02d}T{t.hour:02d}:{t.minute:02d}:{t.second:02d}.{t.microsecond // 1000:03d}Z"


def _parse_iso(text: str) -> datetime | None:
    if _ISO_TIME.fullmatch(text) is None:
        return None
    try:
        return datetime(
            int(text[0:4]),
            int(text[5:7]),
            int(text[8:10]),
            int(text[11:13]),
            int(text[14:16]),
            int(text[17:19]),
            int(text[20:23]) * 1000,
            tzinfo=UTC,
        )
    except ValueError:
        return None


def _fixed_equals(a: str, b: str) -> bool:
    """Compares two texts without stopping at the first difference."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def next_audit_entry(record: AuditRecord, prev: AuditLink | None, key: bytes, now: datetime) -> AuditEntry:
    """Makes the entry after `prev` (the seq and hash of the one before; None: the first). .NET: `AuditChain.Next`."""
    entry = AuditEntry(
        seq=(prev.seq if prev is not None else 0) + 1,
        time=_utc_ms(record.time if record.time is not None else now),
        kind=record.kind if record.kind is not None else AuditKinds.TOOL,
        app=record.app,
        agent=record.agent,
        chat=record.chat,
        turn=record.turn,
        tool=record.tool,
        class_=record.class_,
        source=record.source or None,
        server=record.server or None,
        decision=record.decision,
        scope=record.scope or None,
        outcome=record.outcome,
        arguments_sha256=record.arguments_sha256 or None,
        prev=prev.hash if prev is not None else AUDIT_ZEROS,
    )
    digest = audit_hash(entry)
    return replace(entry, hash=digest, seal=audit_seal(key, digest))


def audit_to_wire(e: AuditEntry) -> dict[str, object]:
    """The entry as a line keeps it (snake_case keys, as .NET writes them, in its order; nulls kept)."""
    return {
        "seq": e.seq,
        "time": audit_iso(e.time),
        "kind": e.kind,
        "app": e.app,
        "agent": e.agent,
        "chat": e.chat,
        "turn": e.turn,
        "tool": e.tool,
        "class": e.class_,
        "source": e.source,
        "server": e.server,
        "decision": e.decision,
        "scope": e.scope,
        "outcome": e.outcome,
        "arguments_sha256": e.arguments_sha256,
        "prev": e.prev,
        "hash": e.hash,
        "seal": e.seal,
    }


def audit_from_wire(value: object) -> AuditEntry | None:
    """Reads a line's JSON; None when it is not an entry of the format (a missing or mistyped field, a time of another
    shape)."""
    if not isinstance(value, dict):
        return None
    o = cast("dict[str, object]", value)
    required: dict[str, str] = {}
    for name in ("time", "kind", "app", "agent", "chat", "turn", "tool", "class", "decision", "outcome", "prev", "hash", "seal"):
        found = o.get(name)
        if not isinstance(found, str):
            return None
        required[name] = found
    optional: dict[str, str | None] = {}
    for name in ("source", "server", "scope", "arguments_sha256"):
        found = o.get(name)
        if found is not None and not isinstance(found, str):
            return None
        optional[name] = found or None
    seq = o.get("seq")
    if isinstance(seq, float) and seq.is_integer():
        seq = int(seq)
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        return None
    when = _parse_iso(required["time"])
    if when is None:
        return None
    return AuditEntry(
        seq=seq,
        time=when,
        kind=required["kind"],
        app=required["app"],
        agent=required["agent"],
        chat=required["chat"],
        turn=required["turn"],
        tool=required["tool"],
        class_=required["class"],
        source=optional["source"],
        server=optional["server"],
        decision=required["decision"],
        scope=optional["scope"],
        outcome=required["outcome"],
        arguments_sha256=optional["arguments_sha256"],
        prev=required["prev"],
        hash=required["hash"],
        seal=required["seal"],
    )


def verify_audit_chain(
    entries: Sequence[AuditEntry | None],
    key: bytes | None,
    anchor: AuditAnchor | None,
    head: AuditHead | None = None,
) -> AuditVerification:
    """Checks entries in order (None: a line that could not be read). `key` None: no seal can be checked. The first entry links
    to `anchor` when the log starts after seq 1. .NET: `AuditChain.Verify`."""
    count = 0
    first: AuditEntry | None = None
    last: AuditEntry | None = None

    def broken(seq: int, problem: str) -> AuditVerification:
        return AuditVerification(
            intact=False,
            entries=count,
            first_seq=first.seq if first is not None else None,
            first_time=first.time if first is not None else None,
            last_time=last.time if last is not None else None,
            broken_at_seq=seq,
            problem=problem,
        )

    if anchor is not None and (key is None or not _fixed_equals(anchor.seal, audit_anchor_seal(key, anchor.seq, anchor.hash))):
        return broken(anchor.seq, AuditProblems.ANCHOR_MISMATCH)
    for entry in entries:
        if entry is None:
            base = last.seq if last is not None else (anchor.seq if anchor is not None else 0)
            return broken(base + 1, AuditProblems.UNREADABLE)
        if last is not None:
            expected_seq, expected_prev = last.seq + 1, last.hash
        elif entry.seq == 1:
            expected_seq, expected_prev = 1, AUDIT_ZEROS
        elif anchor is None:
            return broken(entry.seq, AuditProblems.ANCHOR_MISSING)
        else:
            expected_seq, expected_prev = anchor.seq + 1, anchor.hash
        if entry.seq != expected_seq:
            return broken(expected_seq, AuditProblems.SEQ_GAP)
        if not _fixed_equals(entry.prev, expected_prev):
            return broken(entry.seq, AuditProblems.PREV_MISMATCH)
        if not _fixed_equals(entry.hash, audit_hash(entry)):
            return broken(entry.seq, AuditProblems.HASH_MISMATCH)
        if key is None:
            return broken(entry.seq, AuditProblems.KEY_MISSING)
        if not _fixed_equals(entry.seal, audit_seal(key, entry.hash)):
            return broken(entry.seq, AuditProblems.SEAL_MISMATCH)
        if anchor is not None and entry.seq == anchor.seq and not _fixed_equals(entry.hash, anchor.hash):
            return broken(entry.seq, AuditProblems.ANCHOR_MISMATCH)  # a prune that did not finish
        if first is None:
            first = entry
        last = entry
        count += 1
    # The sealed head: the log must end where it says. Entries gone from the end, a head that names another entry, a forged
    # head or a deleted one are found.
    if last is not None or anchor is not None or head is not None:
        end_seq = last.seq if last is not None else (anchor.seq if anchor is not None else 0)
        end_hash = last.hash if last is not None else (anchor.hash if anchor is not None else "")
        if head is None:
            return broken(end_seq, AuditProblems.HEAD_MISSING)
        if key is None or not _fixed_equals(head.seal, audit_head_seal(key, head.seq, head.hash)):
            return broken(head.seq, AuditProblems.HEAD_MISMATCH)
        if head.seq != end_seq or not _fixed_equals(head.hash, end_hash):
            return broken(end_seq + 1 if head.seq > end_seq else head.seq, AuditProblems.HEAD_MISMATCH)
    return AuditVerification(
        intact=True,
        entries=count,
        first_seq=first.seq if first is not None else None,
        first_time=first.time if first is not None else None,
        last_time=last.time if last is not None else None,
    )


# ---- export: the verification first, content-free like the log ----

_COLUMNS: Final = (
    "seq",
    "time",
    "kind",
    "app",
    "agent",
    "chat",
    "turn",
    "tool",
    "class",
    "source",
    "server",
    "decision",
    "scope",
    "outcome",
    "arguments_sha256",
    "prev",
    "hash",
    "seal",
)


def _cells(e: AuditEntry) -> list[str]:
    return [
        str(e.seq),
        audit_iso(e.time),
        e.kind,
        e.app,
        e.agent,
        e.chat,
        e.turn,
        e.tool,
        e.class_,
        e.source or "",
        e.server or "",
        e.decision,
        e.scope or "",
        e.outcome,
        e.arguments_sha256 or "",
        e.prev,
        e.hash,
        e.seal,
    ]


_FORMULA_START: Final = re.compile(r"(^|[;,])(?=[=+\-@\t\r\x00])")
_NEEDS_QUOTES: Final = re.compile(r'[;,"\r\n]')


def csv_cell(value: str) -> str:
    """A CSV cell: quoted when it needs it (a `,`, `;`, quote, CR or LF), and never read as a formula by a spreadsheet: a `'`
    goes before a `= + - @`, tab, CR or NUL at the start of the field and right after a `;` or `,` inside it. .NET:
    `AuditExport.Cell`; the table download of `@fadenstack/ui` (`csvField`) follows the same rule."""
    value = _FORMULA_START.sub(r"\1'", value)
    if _NEEDS_QUOTES.search(value) is not None:
        return '"' + value.replace('"', '""') + '"'
    return value


def _row(values: Sequence[str]) -> str:
    return ",".join(csv_cell(v) for v in values) + "\r\n"


def _html_escape(text: str) -> str:
    # PARITY: .NET's `WebUtility.HtmlEncode` also writes the characters U+00A0 to U+00FF and those outside the Basic Multilingual
    # Plane as numeric references (`&#233;`); TypeScript, and so this port, leaves them as they are. The page declares UTF-8 and
    # reads the same either way.
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;")


def audit_export_text(format: AuditExportFormat, v: AuditVerification, entries: Sequence[AuditEntry]) -> str:
    """The export as text: a CSV (the verification as the first two lines, a blank line, the column names, then the rows) or
    one HTML page. .NET: `AuditExport`."""
    if format == AuditExportFormat.HTML:
        return _audit_html(v, entries)
    return (
        _row(["verification", "intact", "entries", "first_seq", "first_time", "last_time", "broken_at_seq", "problem"])
        + _row(
            [
                "verification",
                "true" if v.intact else "false",
                str(v.entries),
                "" if v.first_seq is None else str(v.first_seq),
                "" if v.first_time is None else audit_iso(v.first_time),
                "" if v.last_time is None else audit_iso(v.last_time),
                "" if v.broken_at_seq is None else str(v.broken_at_seq),
                v.problem or "",
            ]
        )
        + "\r\n"
        + _row(_COLUMNS)
        + "".join(_row(_cells(e)) for e in entries)
    )


_HASH_CLASS: Final = ' class="hash"'


def _audit_html(v: AuditVerification, entries: Sequence[AuditEntry]) -> str:
    e = _html_escape
    lines = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        "<title>Record of tool calls</title>",
        "<style>",
        "body{font-family:system-ui,sans-serif;margin:24px;color:#1b1b1b;background:#fff}",
        "table{border-collapse:collapse;font-size:12px}",
        "th,td{border:1px solid #b0b0b0;padding:3px 6px;text-align:left;vertical-align:top}",
        "th{background:#eee}",
        ".hash{font-family:ui-monospace,monospace;font-size:11px;word-break:break-all}",
        ".ok{color:#0b6b2a;font-weight:600}.bad{color:#a00000;font-weight:600}",
        "@media (prefers-color-scheme:dark){body{background:#161616;color:#e8e8e8}th{background:#2a2a2a}th,td{border-color:#555}"
        ".ok{color:#6fd68c}.bad{color:#ff8a8a}}",
        "</style>",
        "</head>",
        "<body>",
        "<h1>Record of tool calls</h1>",
    ]
    state = '<span class="ok">Intact</span>' if v.intact else '<span class="bad">Damaged</span>'
    summary = f"<p>{state}: {v.entries} entries"
    if v.first_time is not None and v.last_time is not None:
        summary += f", from {e(audit_iso(v.first_time))} to {e(audit_iso(v.last_time))}"
    if not v.intact:
        at = "" if v.broken_at_seq is None else str(v.broken_at_seq)
        summary += f". Problem: {e(v.problem or '')} at entry {at}"
    head = "".join(f"<th>{e(c)}</th>" for c in _COLUMNS)
    lines += [f"{summary}.</p>", "<table>", f"<thead><tr>{head}</tr></thead>", "<tbody>"]
    for entry in entries:
        cells = "".join(f"<td{_HASH_CLASS if i >= 14 else ''}>{e(c)}</td>" for i, c in enumerate(_cells(entry)))
        lines.append(f"<tr>{cells}</tr>")
    lines += ["</tbody>", "</table>", "</body>", "</html>", ""]
    return "\n".join(lines)


# ---- the logs ----


def _random_key() -> bytes:
    return secrets.token_bytes(32)


def _now() -> datetime:
    return datetime.now(UTC)


class MemoryAuditLog:
    """The log kept in memory only: gone with the process (tests, a host that keeps nothing). Same chain, same checks. .NET:
    `MemoryAuditLog`."""

    def __init__(self, clock: Callable[[], datetime] | None = None) -> None:
        """`clock`: the time of an entry that names none; now by default."""
        self._entries: list[AuditEntry] = []
        self._key = _random_key()
        self._clock = clock if clock is not None else _now
        self._lock = asyncio.Lock()
        self._anchor: AuditAnchor | None = None
        self._head: AuditHead | None = None

    @property
    def entries(self) -> list[AuditEntry]:
        """The entries now, for a test."""
        return list(self._entries)

    async def append(self, record: AuditRecord) -> AuditEntry:
        async with self._lock:
            last = self._entries[-1] if self._entries else None
            prev: AuditLink | None = last if last is not None else self._anchor
            entry = next_audit_entry(record, prev, self._key, self._clock())
            self._entries.append(entry)
            self._head = AuditHead(entry.seq, entry.hash, audit_head_seal(self._key, entry.seq, entry.hash))
            return entry

    async def verify(self) -> AuditVerification:
        async with self._lock:
            return verify_audit_chain(self._entries, self._key, self._anchor, self._head)

    async def export(self, format: AuditExportFormat) -> str:
        async with self._lock:
            verification = verify_audit_chain(self._entries, self._key, self._anchor, self._head)
            return audit_export_text(format, verification, self._entries)

    async def prune(self, retention_days: int) -> int:
        async with self._lock:
            cutoff = self._clock() - timedelta(days=retention_days)
            gone = 0
            while gone < len(self._entries) and self._entries[gone].time < cutoff:
                gone += 1
            if gone > 0:
                last_gone = self._entries[gone - 1]
                self._anchor = AuditAnchor(
                    last_gone.seq,
                    last_gone.hash,
                    _utc_ms(self._clock()),
                    audit_anchor_seal(self._key, last_gone.seq, last_gone.hash),
                )
                del self._entries[:gone]
            return gone


class _ExclusiveFile:
    """An exclusive lock on a file, shared by the writers of every app (and of the .NET SDK): on Windows the file is opened
    without sharing (as .NET's `FileShare.None`), elsewhere it carries an `flock` (what .NET's `FileShare.None` is on Unix).
    `acquire` says False while another holds it."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._descriptor: int | None = None
        self._handle: int | None = None

    def acquire(self) -> bool:
        if sys.platform == "win32":
            return self._acquire_windows()
        import fcntl  # noqa: PLC0415

        descriptor = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            return False
        except BaseException:
            os.close(descriptor)
            raise
        self._descriptor = descriptor
        return True

    def _acquire_windows(self) -> bool:
        if sys.platform != "win32":  # read by the type checker, too: the rest is Windows only
            raise OSError("Windows only")
        import ctypes  # noqa: PLC0415

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel32.CreateFileW
        create.argtypes = (
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        )
        create.restype = ctypes.c_void_p
        generic_read_write, no_sharing, open_always, normal = 0xC0000000, 0, 4, 0x80
        handle = create(self._path, generic_read_write, no_sharing, None, open_always, normal, None)
        if handle is None or handle == ctypes.c_void_p(-1).value:
            error = ctypes.get_last_error()
            if error in (32, 33):  # a sharing or lock violation: another holds it
                return False
            raise ctypes.WinError(error)
        self._handle = handle
        return True

    def release(self) -> None:
        if self._descriptor is not None:
            with contextlib.suppress(OSError):
                os.close(self._descriptor)  # closing releases the flock
            self._descriptor = None
        if sys.platform == "win32" and self._handle is not None:
            import ctypes  # noqa: PLC0415

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
            kernel32.CloseHandle(self._handle)
            self._handle = None


class _Held:
    """What `_lock` returns: a lock held, or none (a read of a log that does not exist yet)."""

    def __init__(self, lock: _ExclusiveFile | None) -> None:
        self._lock = lock

    def __enter__(self) -> _Held:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None) -> None:
        if self._lock is not None:
            self._lock.release()


_LOCK_ATTEMPTS: Final = 200
_MAX_TAIL_LINE: Final = 1 << 20


class FileAuditLog:
    """The log on disk, in the person's own data folder (`users/<user>/audit/` under the data root; the data root's `audit/`
    when the server names no user): `audit.jsonl`, one entry per line, each line the entry's JSON encrypted with the same
    `SecretProtector` as the approvals (DPAPI on Windows; owner-only files elsewhere) and written in base64; `audit-seal.key`
    (32 random bytes, protected, made at the first write); `audit-anchor.json` (sealed; what a prune leaves); `audit-head.json`
    (sealed; the last entry's number and hash, written with every append, so that a cut-off end is found). TypeScript:
    `IndexedDbAuditLog`. .NET: `FileAuditLog`.

    Other apps of the person (Word and Excel add-ins, the desktop, a .NET app) append to the same file: an exclusive lock on
    `audit.lock` is held while the last entry is read and the next appended, so the chain never forks. Writing never breaks a
    turn: the agent logs a failed append (the kind of failure only), the call goes on, and the next verify reports the gap.

    PARITY: when the last line of the file cannot be read, .NET (and so this port) numbers the next entry after the last line
    that can be read, and verify reports the damaged line; TypeScript numbers it after the highest key in its database.
    """

    FILE_NAME: Final = "audit.jsonl"
    """The log's file."""
    SEAL_KEY_NAME: Final = "audit-seal.key"
    """The seal key's file."""
    ANCHOR_NAME: Final = "audit-anchor.json"
    """The anchor's file."""
    HEAD_NAME: Final = "audit-head.json"
    """The sealed head's file: the last entry's number and hash."""
    LOCK_NAME: Final = "audit.lock"
    """The lock file the writers of all apps take."""

    def __init__(
        self,
        directory: str | os.PathLike[str] | None = None,
        protector: SecretProtector | None = None,
        clock: Callable[[], datetime] | None = None,
        logger: FadenstackLogger | None = None,
    ) -> None:
        """`directory`: the folder; the data root's `audit` by default. `protector`: how the lines and the key are encrypted;
        `default_protector()` by default. `clock`: the time of an entry that names none; now by default. `logger`: kept for
        the .NET signature, which does not use it either."""
        root = os.fspath(directory) if directory is not None else paths.data("audit")
        self._root = root
        self._file = os.path.join(root, self.FILE_NAME)
        self._lock_file = os.path.join(root, self.LOCK_NAME)
        self._key_file = os.path.join(root, self.SEAL_KEY_NAME)
        self._anchor_file = os.path.join(root, self.ANCHOR_NAME)
        self._head_file = os.path.join(root, self.HEAD_NAME)
        self._protector = protector if protector is not None else default_protector()
        self._clock = clock if clock is not None else _now
        self._logger = logger
        self._gate = asyncio.Lock()

    @property
    def root(self) -> str:
        """Internal. The folder the log keeps its files in: an export reads it only when no link leads there. .NET: `Root`."""
        return self._root

    async def append(self, record: AuditRecord) -> AuditEntry:
        async with self._gate:
            return await asyncio.to_thread(self._append, record)

    async def verify(self) -> AuditVerification:
        async with self._gate:
            return await asyncio.to_thread(self._verify)

    async def export(self, format: AuditExportFormat) -> str:
        async with self._gate:
            verification, entries = await asyncio.to_thread(self._read_for_export)
        return audit_export_text(format, verification, entries)

    async def prune(self, retention_days: int) -> int:
        async with self._gate:
            return await asyncio.to_thread(self._prune, retention_days)

    # ---- the work, on a thread: blocking file work under the file lock ----

    def _append(self, record: AuditRecord) -> AuditEntry:
        with self._lock(create=True):
            key = self._seal_key(create=True)
            if key is None:
                raise OSError("The audit log's seal key cannot be read.")
            last = self._last_known()
            entry = next_audit_entry(record, last, key, self._clock())
            line = base64.b64encode(self._protector.protect(_to_json(entry))) + b"\n"
            if not os.path.exists(self._file):
                write_owner_only(self._file, b"")
            with open(self._file, "r+b") as stream:
                length = stream.seek(0, os.SEEK_END)
                partial = False
                if length > 0:
                    stream.seek(length - 1)
                    partial = stream.read(1) != b"\n"
                    stream.seek(0, os.SEEK_END)
                stream.write(b"\n" + line if partial else line)
                stream.flush()
                os.fsync(stream.fileno())
            self._write_head(key, entry)  # in the same lock: a log from before the head takes its head with its first append here
            return entry

    def _verify(self) -> AuditVerification:
        with self._lock(create=False):
            return verify_audit_chain(self._read_all(), self._seal_key(create=False), self._read_anchor(), self._read_head())

    def _read_for_export(self) -> tuple[AuditVerification, list[AuditEntry]]:
        with self._lock(create=False):
            everything = self._read_all()
            key = self._seal_key(create=False)
            verification = verify_audit_chain(everything, key, self._read_anchor(), self._read_head())
            return verification, [e for e in everything if e is not None]

    def _prune(self, retention_days: int) -> int:
        with self._lock(create=False):
            if not os.path.exists(self._file):
                return 0
            key = self._seal_key(create=False)
            if key is None:
                return 0
            cutoff = self._clock() - timedelta(days=retention_days)
            lines = self._read_lines()
            gone = 0
            last_gone: AuditEntry | None = None
            for line in lines:
                entry = self._decode(line)
                if entry is None or entry.time >= cutoff:
                    break  # a damaged line is kept for verify to name; so is everything after the first entry that is not old
                last_gone = entry
                gone += 1
            if last_gone is None:
                return 0
            # The anchor first: if the rewrite does not finish, the old file still verifies (the anchor names an entry it holds).
            self._write_anchor(key, last_gone, self._clock())
            kept = "".join(line + "\n" for line in lines[gone:])
            write_owner_only(self._file, kept.encode("ascii"))
            return gone

    # ---- the lock ----

    def _lock(self, *, create: bool) -> _Held:
        """Takes the exclusive lock the writers of every app share, trying again for a few seconds while another holds it."""
        if not create and not os.path.isdir(self._root):
            return _Held(None)
        os.makedirs(self._root, exist_ok=True)
        owner_only(self._root, directory=True)
        lock = _ExclusiveFile(self._lock_file)
        attempt = 1
        while not lock.acquire():
            if attempt >= _LOCK_ATTEMPTS:
                raise OSError("The audit log is busy.")
            time.sleep((10 + attempt % 7 * 5) / 1000)
            attempt += 1
        return _Held(lock)

    # ---- reading ----

    def _last_known(self) -> AuditLink | None:
        """The last entry's seq and hash: the file's last readable line, else the anchor, else none (the first entry comes
        next)."""
        if os.path.exists(self._file):
            tail = self._tail_line()
            if tail is not None:
                entry = self._decode(tail)
                if entry is not None:
                    return entry
            readable = [e for e in (self._decode(line) for line in self._read_lines()) if e is not None]
            if readable:
                return readable[-1]
        return self._read_anchor()

    def _tail_line(self) -> str | None:
        with open(self._file, "rb") as stream:
            end = stream.seek(0, os.SEEK_END)
            while end > 0:
                stream.seek(end - 1)
                if stream.read(1) not in (b"\n", b"\r"):
                    break
                end -= 1
            if end == 0:
                return None
            start = end
            while start > 0:
                stream.seek(start - 1)
                if stream.read(1) == b"\n":
                    break
                start -= 1
                if end - start > _MAX_TAIL_LINE:
                    return None  # not a line of ours
            stream.seek(start)
            return stream.read(end - start).decode("ascii", errors="replace")

    def _read_lines(self) -> list[str]:
        if not os.path.exists(self._file):
            return []
        text = read_shared(self._file).decode("ascii", errors="replace")
        return [line for line in (part.rstrip("\r") for part in text.split("\n")) if line]

    def _read_all(self) -> list[AuditEntry | None]:
        return [self._decode(line) for line in self._read_lines()]

    def _decode(self, line: str) -> AuditEntry | None:
        """A line as an entry; None when it cannot be decrypted or parsed."""
        try:
            return _from_json(self._protector.unprotect(base64.b64decode(line, validate=True)))
        except (SecretProtectionError, binascii.Error, ValueError):
            return None

    # ---- the key and the anchor ----

    def _seal_key(self, *, create: bool) -> bytes | None:
        try:
            if os.path.exists(self._key_file):
                kept = self._protector.unprotect(read_shared(self._key_file))
                return kept if len(kept) == 32 else None
        except (OSError, SecretProtectionError):
            return None
        if not create:
            return None
        key = _random_key()
        os.makedirs(self._root, exist_ok=True)
        write_owner_only(self._key_file, self._protector.protect(key))
        return key

    def _read_anchor(self) -> AuditAnchor | None:
        try:
            if not os.path.exists(self._anchor_file):
                return None
            root = json.loads(read_shared(self._anchor_file))
            if not isinstance(root, dict):
                raise ValueError
            o = cast("dict[str, object]", root)
            seq, digest, pruned, seal = o["seq"], o["hash"], o["pruned_at"], o["seal"]
            if not isinstance(seq, int) or isinstance(seq, bool) or not isinstance(pruned, str):
                raise ValueError
            if not (isinstance(digest, str) or digest is None) or not (isinstance(seal, str) or seal is None):
                raise ValueError
            when = parse_instant(pruned)
            if when is None:
                raise ValueError
            return AuditAnchor(seq, digest or "", when, seal or "")
        except (OSError, ValueError, KeyError):
            return AuditAnchor(0, "", datetime.min.replace(tzinfo=UTC), "")  # present but unreadable: never verifies

    def _read_head(self) -> AuditHead | None:
        try:
            if not os.path.exists(self._head_file):
                return None
            root = json.loads(read_shared(self._head_file))
            if not isinstance(root, dict):
                raise ValueError
            o = cast("dict[str, object]", root)
            seq, digest, seal = o["seq"], o["hash"], o["seal"]
            if not isinstance(seq, int) or isinstance(seq, bool):
                raise ValueError
            if not (isinstance(digest, str) or digest is None) or not (isinstance(seal, str) or seal is None):
                raise ValueError
            return AuditHead(seq, digest or "", seal or "")
        except (OSError, ValueError, KeyError):
            return AuditHead(0, "", "")  # present but unreadable: never verifies

    def _write_head(self, key: bytes, last: AuditEntry) -> None:
        text = _dumps({"seq": last.seq, "hash": last.hash, "seal": audit_head_seal(key, last.seq, last.hash)})
        write_owner_only(self._head_file, text)

    def _write_anchor(self, key: bytes, last: AuditEntry, now: datetime) -> None:
        text = _dumps(
            {
                "seq": last.seq,
                "hash": last.hash,
                "pruned_at": audit_iso(now),
                "seal": audit_anchor_seal(key, last.seq, last.hash),
            }
        )
        write_owner_only(self._anchor_file, text)


def _dumps(value: object) -> bytes:
    """JSON as .NET's `Utf8JsonWriter` writes it: compact, keys in the order given, non-ASCII as `\\uXXXX`."""
    return dotnet_json(value).encode("ascii")


def _to_json(entry: AuditEntry) -> bytes:
    """The entry as its line keeps it (JSON, fixed order, nulls kept). .NET: `AuditChain.ToJson`."""
    return _dumps(audit_to_wire(entry))


def _from_json(data: bytes) -> AuditEntry | None:
    """Reads a line's JSON; None when it is not an entry of the format. .NET: `AuditChain.FromJson`."""
    try:
        return audit_from_wire(json.loads(data))
    except (ValueError, RecursionError):
        return None
