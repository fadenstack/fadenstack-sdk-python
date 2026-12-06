"""What the stores have in common. Added for the port: TypeScript has no test of its own for `storeSupport.ts` (its stores' tests
reach it), and its IndexedDB helpers (`request`, `transact`, `deleteDatabase`, `WorkQueue`) have no Python counterpart. The
expected JSON is what System.Text.Json writes with the .NET SDK's `FadenstackJson.Options`.
"""

from __future__ import annotations

import binascii
import json
import os
from datetime import UTC, datetime, timedelta, timezone

import pytest

from fadenstack.agents.store_support import (
    StoreName,
    StoreProblem,
    StoreProblemKind,
    TimeText,
    deletes_agents,
    dotnet_json,
    dotnet_time,
    failure_kind,
    lists_agents,
    open_json,
    parse_instant,
    seal_json,
)
from fadenstack.secrets import SecretProtectionError


class XorProtector:
    """Stands in for the OS key store (.NET: `FakeEncryptingProtector`)."""

    @property
    def encrypts(self) -> bool:
        return True

    def protect(self, data: bytes) -> bytes:
        return bytes(b ^ 0x5A for b in data)

    def unprotect(self, data: bytes) -> bytes:
        return self.protect(data)


def test_a_problem_names_the_store_and_the_kind_only() -> None:
    problem = StoreProblem(StoreName.SESSIONS, StoreProblemKind.UNDECRYPTABLE, "docs")
    assert (problem.store, problem.kind, problem.agent) == ("sessions", "undecryptable", "docs")
    assert StoreProblem(StoreName.APPROVALS, StoreProblemKind.MIGRATION).agent is None
    assert [kind.value for kind in StoreProblemKind] == ["undecryptable", "unreadable", "migration"]
    assert [name.value for name in StoreName] == ["sessions", "approvals"]


def test_a_store_that_names_its_agents_or_deletes_one_is_told_by_its_methods() -> None:
    class Names:
        async def agents(self) -> list[str]:
            return []

    class Deletes:
        async def delete_agent(self, agent: str) -> None:
            return None

    assert lists_agents(Names())
    assert not lists_agents(Deletes())
    assert deletes_agents(Deletes())
    assert not deletes_agents(Names())
    assert not lists_agents(None)
    assert not deletes_agents(object())


def test_json_is_written_as_system_text_json_writes_it() -> None:
    assert dotnet_json({"a": 1, "b": [True, None, "x"], "c": {}}) == '{"a":1,"b":[true,null,"x"],"c":{}}'
    # `"`, `<`, `>`, `&`, `'` and `+`, and everything from DEL up, are escaped, in upper-case hex (a pair above U+FFFF)
    assert dotnet_json("Zo\u00eb <b>&'\"+") == '"Zo\\u00EB \\u003Cb\\u003E\\u0026\\u0027\\u0022\\u002B"'
    assert dotnet_json("\U0001f600") == '"\\uD83D\\uDE00"'
    assert dotnet_json("a\\b\n\r\t\b\f\x01") == r'"a\\b\n\r\t\b\f\u0001"'
    assert dotnet_json(3.0) == "3"
    assert dotnet_json(1.5) == "1.5"


@pytest.mark.parametrize("value", [float("nan"), float("inf"), {1: 2}, object(), b"bytes"])
def test_json_that_is_not_json_data_is_refused(value: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        dotnet_json(value)


def test_sealed_json_opens_again_and_is_not_plain() -> None:
    protector = XorProtector()
    sealed = seal_json(protector, {"text": "secret"})
    assert b"secret" not in sealed
    assert open_json(protector, sealed) == {"text": "secret"}


def test_data_that_is_not_the_protectors_does_not_open() -> None:
    class Strict(XorProtector):
        def unprotect(self, data: bytes) -> bytes:
            raise SecretProtectionError("not mine")

    with pytest.raises(SecretProtectionError):
        open_json(Strict(), b"x")
    with pytest.raises(ValueError, match=r"."):
        open_json(XorProtector(), b"not json")


def test_a_failure_is_named_as_the_dotnet_sdk_would_name_it() -> None:
    assert failure_kind(FileNotFoundError()) == "IOException"
    assert failure_kind(PermissionError()) == "UnauthorizedAccessException"
    sharing = PermissionError()
    sharing.winerror = 32  # pyright: ignore[reportAttributeAccessIssue]
    assert failure_kind(sharing) == "IOException"
    assert failure_kind(binascii.Error()) == "FormatException"
    assert failure_kind(SecretProtectionError()) == "CryptographicException"
    assert failure_kind(json.JSONDecodeError("m", "d", 0)) == "JsonException"
    assert failure_kind(KeyError()) == "KeyError"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-12-06T10:00:00.123Z", datetime(2026, 12, 6, 10, 0, 0, 123000, tzinfo=UTC)),
        ("2026-12-06T10:00:00.1234567+00:00", datetime(2026, 12, 6, 10, 0, 0, 123456, tzinfo=UTC)),
        ("2026-12-06T12:00:00+02:00", datetime(2026, 12, 6, 10, 0, 0, tzinfo=UTC)),
        ("2026-12-06T10:00:00", datetime(2026, 12, 6, 10, 0, 0, tzinfo=UTC)),
        ("not a time", None),
        ("2026-13-45T10:00:00Z", None),
    ],
)
def test_times_are_read_as_every_sdk_writes_them(text: str, expected: datetime | None) -> None:
    assert parse_instant(text) == expected


def test_the_backtick_is_escaped_as_system_text_json_escapes_it() -> None:
    """Added for the port: checked against a session file the .NET SDK wrote (`JavaScriptEncoder.Default` escapes U+0060)."""
    assert dotnet_json("a" + chr(0x60) + "b") == '"a' + chr(92) + 'u0060b"'


def test_a_time_is_written_as_system_text_json_writes_a_date_time_offset_with_its_plus_as_it_is() -> None:
    """Added for the port: System.Text.Json formats a `DateTimeOffset` itself and never escapes its `+` (it does in a text);
    checked against the .NET SDK's app records and approvals."""
    moment = datetime(2026, 12, 6, 9, 0, 0, 123000, tzinfo=UTC)
    assert dotnet_json(moment) == '"2026-12-06T09:00:00.123+00:00"'
    assert dotnet_json({"at": datetime(2026, 12, 6, 9, 5, tzinfo=UTC), "text": "+"}) == (
        '{"at":"2026-12-06T09:05:00+00:00","text":"' + chr(92) + 'u002B"}'
    )
    assert dotnet_json([datetime.min.replace(tzinfo=UTC)], indented=True) == os.linesep.join(
        ["[", '  "0001-01-01T00:00:00+00:00"', "]"]
    )  # the platform's line break, as .NET 8 writes it
    assert (
        dotnet_time(datetime(2026, 12, 6, 10, 0, 0, 500000, tzinfo=timezone(timedelta(hours=1)))) == "2026-12-06T09:00:00.5+00:00"
    )


def test_a_time_kept_as_text_is_written_as_it_is_and_any_other_text_is_escaped() -> None:
    """Added for the port: a transcript's `timestamp` is .NET's `DateTimeOffset`, so its `+` stays as it is."""
    assert dotnet_json(TimeText("2026-12-06T10:09:14.4446287+00:00")) == '"2026-12-06T10:09:14.4446287+00:00"'
    assert dotnet_json(TimeText("2026-12-06T10:00:00.000Z")) == '"2026-12-06T10:00:00.000Z"'
    assert dotnet_json(TimeText("<b>+")) == '"' + chr(92) + "u003Cb" + chr(92) + "u003E" + chr(92) + 'u002B"'
