"""Where the device's provenance files live and how they are written: the signing key's file, the kept records (one JSON file per
record) and the placement log (`placements.jsonl`, which rotates by size). TypeScript: `@fadenstack/provenance` `deviceStore.ts`
keeps these in IndexedDB; here the files are .NET's (`Fadenstack.Provenance/LocalProvenanceBackend.cs`: `Keep`, `Read`,
`TryFileName`, `ReportPlacementAsync`, `Rotate`; the key's path is in its constructor), so a Python app and a .NET app on one
device share the key and read each other's records.

The folders, under the standalone user's folder of the data root (`fadenstack.client.storage.paths.user`):

- `keys/provenance-signing.key`: the device key, protected by the OS key store (`DeviceSigner.for_installation`);
- `provenance/records/<id>.json`: one kept record, `<id>` the record's id in its lower case `D` form (8-4-4-4-12 hex digits);
- `provenance/placements.jsonl`: the placement log, one JSON report per line; beyond `max_bytes` it becomes `placements.jsonl.1`,
  `.1` becomes `.2`, and so on up to `keep_logs`, the oldest going.

A record's id read back from disk is not trusted: only a GUID is ever turned into a file name (OWASP ASVS 5.0 V5 file handling,
V1 injection). Records and keys are written through `write_owner_only` (owner only, atomically; ASVS 5.0 V14 data at rest).

PARITY: TypeScript keys its database by principal (`userStoreName`), and rotates the log by entry count (`maxLogEntries`);
.NET and this SDK keep the standalone user's files, and rotate the log by size.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Final, cast
from uuid import UUID

from fadenstack.client.storage import paths
from fadenstack.provenance.content import RECORD_ID
from fadenstack.secrets import read_shared, write_owner_only
from fadenstack.secrets.secret_protection import require_owner_only

__all__ = [
    "KEY_FILE_NAME",
    "PLACEMENTS_FILE_NAME",
    "RECORDS_FOLDER_NAME",
    "append_placement",
    "default_folder",
    "default_key_file",
    "folder_of",
    "keep_record",
    "key_file_of",
    "read_placements",
    "read_records",
    "try_file_name",
]

KEY_FILE_NAME: Final = "provenance-signing.key"
RECORDS_FOLDER_NAME: Final = "records"
PLACEMENTS_FILE_NAME: Final = "placements.jsonl"


def default_key_file() -> str:
    """The device key's file: `users/standalone/keys/provenance-signing.key` under the data root."""
    return key_file_of(paths.STANDALONE_USER_ID)


def default_folder() -> str:
    """The folder of the records and the placement log: `users/standalone/provenance` under the data root."""
    return folder_of(paths.STANDALONE_USER_ID)


def key_file_of(user_id: str) -> str:
    """A person's device key file: `users/<user>/keys/provenance-signing.key` under the data root. .NET:
    `LocalProvenanceBackend.SignerFile`."""
    return os.path.join(paths.user(user_id, "keys"), KEY_FILE_NAME)


def folder_of(user_id: str) -> str:
    """A person's folder of the records and the placement log: `users/<user>/provenance` under the data root."""
    return paths.user(user_id, "provenance")


def try_file_name(record_id: str | None) -> str | None:
    """A record's id as a file name: parsed as a GUID (format `D`) and written back, so nothing else (`..`, a separator, a drive)
    ever reaches a path; None for an id that is no GUID."""
    if record_id is None or RECORD_ID.fullmatch(record_id) is None:
        return None
    return str(UUID(record_id)) + ".json"


def _serialise(document: Mapping[str, object]) -> bytes:
    return json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def keep_record(folder: str | os.PathLike[str], record_id: str, document: Mapping[str, object]) -> bool:
    """Keeps a record's JSON (replacing the one with the same id); False, and nothing written, when the id is no GUID."""
    name = try_file_name(record_id)
    if name is None:
        return False
    records = Path(folder) / RECORDS_FOLDER_NAME
    records.mkdir(parents=True, exist_ok=True)
    write_owner_only(records / name, _serialise(document))
    return True


def _object(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    return {str(k): v for k, v in cast("dict[object, object]", value).items()}


def _id_of(document: Mapping[str, object]) -> str | None:
    signed = _object(document.get("signed"))
    record = _object(signed.get("record")) if signed is not None else None
    record_id = record.get("id") if record is not None else None
    return record_id if isinstance(record_id, str) and len(record_id) > 0 else None


def read_records(folder: str | os.PathLike[str], on_rejected: Callable[[], None] | None = None) -> list[dict[str, object]]:
    """Every kept record's JSON, in no particular order. A damaged file costs only that file; a file whose record id is no GUID is
    skipped (`on_rejected` is called, which logs it without the value) and never becomes a path."""
    records = Path(folder) / RECORDS_FOLDER_NAME
    if not records.is_dir():
        return []
    out: list[dict[str, object]] = []
    for path in sorted(records.glob("*.json")):
        try:
            document = _object(json.loads(read_shared(path).decode("utf-8")))
        except (OSError, ValueError, RecursionError):
            continue  # a damaged entry costs only that entry (a record nested too deep is one)
        record_id = _id_of(document) if document is not None else None
        if document is None or record_id is None:
            continue
        if try_file_name(record_id) is None:
            if on_rejected is not None:
                on_rejected()  # an id that is no GUID is never turned into a path
            continue
        out.append(document)
    return out


def _rotate(log: Path, keep: int) -> None:
    """placements.jsonl becomes .1, .1 becomes .2, ...; the oldest beyond `keep` goes."""
    if keep == 0:
        log.unlink()
        return
    oldest = Path(f"{log}.{keep}")
    if oldest.exists():
        oldest.unlink()
    for i in range(keep - 1, 0, -1):
        source = Path(f"{log}.{i}")
        if source.exists():
            source.replace(Path(f"{log}.{i + 1}"))
    log.replace(Path(f"{log}.1"))


def _create_owner_only(log: Path) -> None:
    """A log that is not there yet is created owner-only (0600, as the records are) before anything is written to it."""
    try:
        descriptor = os.open(log, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError:
        return
    os.close(descriptor)
    require_owner_only(log)


def append_placement(
    folder: str | os.PathLike[str], report: Mapping[str, object], max_bytes: int, keep_logs: int, lock: threading.Lock
) -> None:
    """Appends the report to the placement log as one line of JSON; the log rotates first when the line would take it beyond
    `max_bytes`. Nothing leaves the device."""
    line = (json.dumps(report, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
    with lock:
        directory = Path(folder)
        directory.mkdir(parents=True, exist_ok=True)
        log = directory / PLACEMENTS_FILE_NAME
        if log.exists() and log.stat().st_size + len(line) > max_bytes:
            _rotate(log, max(0, keep_logs))
        _create_owner_only(log)
        with open(log, "ab") as stream:
            stream.write(line)


def read_placements(folder: str | os.PathLike[str], keep_logs: int) -> list[dict[str, object]]:
    """Every report in the log and its rotated files, oldest first. A line that is not a JSON object is left out."""
    directory = Path(folder)
    files = [directory / f"{PLACEMENTS_FILE_NAME}.{i}" for i in range(max(0, keep_logs), 0, -1)]
    files.append(directory / PLACEMENTS_FILE_NAME)
    out: list[dict[str, object]] = []
    for file in files:
        try:
            text = read_shared(file).decode("utf-8")
        except (OSError, ValueError):
            continue
        for line in text.split("\n"):
            if not line.strip():
                continue
            with contextlib.suppress(ValueError, RecursionError):  # a line nested too deep costs only that line
                report = _object(json.loads(line))
                if report is not None:
                    out.append(report)
    return out
