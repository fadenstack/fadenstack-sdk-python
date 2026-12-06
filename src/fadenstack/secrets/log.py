"""What the key-store module logs: the kind of failure, never a key, a path or data. Event ids 5000-5099.

.NET: `Fadenstack.Secrets/Log.cs`. The secrets package sits below the client and imports nothing of it, so it has its own
small entry type; a host forwards it to its `FadenstackLogger` (same category, event ids, names and levels as the .NET SDK's).
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import Final, Protocol

__all__ = ["SECRETS_LOG_CATEGORY", "SecretsLog", "SecretsLogEvent", "SecretsLogger"]

SECRETS_LOG_CATEGORY: Final = "Fadenstack.Secrets"


@dataclass(frozen=True, slots=True)
class SecretsLogEvent:
    """One log entry, with the fields of the client's `LogEvent` (`level` is `warning` or `information`)."""

    category: str
    event_id: int
    event_name: str
    level: str
    message: str


class SecretsLogger(Protocol):
    """Where the key-store module's entries go."""

    def log(self, event: SecretsLogEvent) -> None: ...


class SecretsLog:
    """The entries, as .NET's `Log` class has them."""

    @staticmethod
    def no_key_store(logger: SecretsLogger, error_type: str) -> None:
        _write(
            logger,
            5000,
            "NoKeyStore",
            "warning",
            f"No usable OS key store ({error_type}); data stays in owner-only files",
        )

    @staticmethod
    def plain_files_moved(logger: SecretsLogger, count: int) -> None:
        _write(
            logger,
            5001,
            "PlainFilesMoved",
            "information",
            f"The OS key store is on: {count} plain files were encrypted, once; plain data is refused from now on",
        )

    @staticmethod
    def plain_move_failed(logger: SecretsLogger, error_type: str) -> None:
        _write(
            logger,
            5002,
            "PlainMoveFailed",
            "warning",
            f"The plain files could not all be encrypted ({error_type}); the move is tried again at the next start",
        )


def _write(logger: SecretsLogger, event_id: int, name: str, level: str, message: str) -> None:
    # a broken logger never fails the SDK
    with contextlib.suppress(Exception):
        logger.log(SecretsLogEvent(SECRETS_LOG_CATEGORY, event_id, name, level, message))
