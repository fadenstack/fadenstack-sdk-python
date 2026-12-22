"""The one move of the files `OwnerOnlyFileProtector` wrote in the clear before the OS key store was on. .NET:
`Fadenstack.Secrets/PlainMigration.cs`.

The sign-ins (`tokens/*.token`), the "always allow" approvals and their seal key, shared and per person, are files a .NET app
on the same device may have written, so the Python SDK runs the same move. Each plain one is encrypted where it lies; then the
move is recorded (`keystore/plain-files-moved`), and from then on `OsKeyStoreProtector` refuses plain data: a plain file planted
later is never read (OWASP ASVS 5.0 V8, V14). A file that cannot be moved now keeps the move open for the next start; nothing is
ever deleted.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from fadenstack.secrets.log import SecretsLog, SecretsLogger
from fadenstack.secrets.os_key_store_protector import OsKeyStoreProtector
from fadenstack.secrets.secret_protection import SecretProtectionError, write_owner_only

__all__ = ["MARKER_NAME", "run"]

MARKER_NAME: Final = "plain-files-moved"


def run(protector: OsKeyStoreProtector, data_root: str | os.PathLike[str], logger: SecretsLogger | None = None) -> bool:
    """Moves the plain files under `data_root`, once; True when the move is recorded (now or before). .NET:
    `PlainMigration.Run`."""
    marker = Path(data_root) / "keystore" / MARKER_NAME
    if marker.is_file():
        return True
    protector.accepts_plain = True
    try:
        moved = 0
        for file in _candidates(Path(data_root)):
            data = file.read_bytes()
            if len(data) == 0 or OsKeyStoreProtector.is_encrypted(data):
                continue
            write_owner_only(file, protector.protect(data))
            moved += 1
        marker.parent.mkdir(parents=True, exist_ok=True)
        # .NET's round-trip format "O": seven fractional digits, `+00:00`.
        write_owner_only(marker, (datetime.now(UTC).isoformat(timespec="microseconds") + "0").encode())
        if logger is not None:
            SecretsLog.plain_files_moved(logger, moved)
        return True
    except (OSError, SecretProtectionError) as error:
        if logger is not None:
            SecretsLog.plain_move_failed(logger, type(error).__name__)
        return False
    finally:
        protector.accepts_plain = False


def _files_in(folder: Path, pattern: str) -> Iterator[Path]:
    if folder.is_dir():
        yield from (f for f in sorted(folder.glob(pattern)) if f.is_file())


def _not_set_aside(folder: Path) -> bool:
    """A folder set aside whole (`aside.*`), or one that holds the shared-folder marker, is left unopened."""
    return not folder.name.lower().startswith("aside.") and not (folder / "shared-folder.marker").is_file()


def _candidates(data_root: Path) -> list[Path]:
    """The files the owner-only protector writes: sign-ins, approvals and their seal key (shared, and in each person's folder)."""
    users = data_root / "users"
    people = sorted(p for p in users.iterdir() if p.is_dir() and _not_set_aside(p)) if users.is_dir() else []
    found = [
        *_files_in(data_root / "tokens", "*.token"),
        *_files_in(data_root / "approvals", "*.json"),
        *_files_in(data_root / "approvals", "approvals-seal.key"),
    ]
    for person in people:
        found.extend(_files_in(person / "approvals", "*.json"))
        found.extend(_files_in(person / "approvals", "approvals-seal.key"))
    return found
