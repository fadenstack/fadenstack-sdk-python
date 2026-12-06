"""Fakes for the secrets tests. .NET: `FakeKeyStore` in `OsKeyStoreProtectorTests.cs`."""

from __future__ import annotations


class FakeKeyStore:
    def __init__(self) -> None:
        self.key: bytes | None = None
        self.writes = 0

    def read(self) -> bytes | None:
        return self.key

    def write(self, key: bytes) -> None:
        self.key = key
        self.writes += 1


class ForgetfulKeyStore:
    def read(self) -> bytes | None:
        return None

    def write(self, key: bytes) -> None:
        return None


class ListLogger:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def log(self, event: object) -> None:
        self.messages.append(getattr(event, "message"))  # noqa: B009
