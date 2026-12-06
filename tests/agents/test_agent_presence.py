"""An agent's entry in the device agent registry, as the file holds it. No TypeScript test; .NET has no test of the entry's JSON
(the registry is exercised through the delegation and workspace tests). These tests pin the bytes of the file, so that a Python
agent and a .NET agent on one device read each other's entries: the member names and their order, `null` written, the status as
a number, the time with up to seven fractional digits and a `Z`, every character outside ASCII and the characters
`System.Text.Json` escapes as `\\uXXXX`.

Added for the port: everything here.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime

import pytest

from fadenstack.agents.registry import (
    AgentCardSkill,
    AgentCardSummary,
    AgentDelegationEndpoint,
    AgentPresence,
    AgentStatus,
    presence_from_json,
    presence_to_json,
)

BACKSLASH = chr(92)
MOMENT = datetime(2026, 12, 6, 10, 15, 30, 123456, tzinfo=UTC)


def _entry(**changes: object) -> AgentPresence:
    base = AgentPresence(
        agent="word-assistant", host_process_id=42, host_start_ticks=639_000_000_000_000_000, heartbeat_utc=MOMENT
    )
    return dataclasses.replace(base, **changes)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]


def test_an_entry_is_written_as_net_writes_it() -> None:
    entry = _entry(workspaces=("/docs/notes.docx",), status=AgentStatus.BUSY)

    assert presence_to_json(entry) == (
        '{"agent":"word-assistant","instance":"","window":null,"workspaces":["/docs/notes.docx"],"status":1,"bridge":null,'
        '"delegation":null,"hostProcessId":42,"hostStartTicks":639000000000000000,"heartbeatUtc":"2026-12-06T10:15:30.123456Z"}'
    )


def test_the_default_entry_is_written_with_every_member() -> None:
    assert presence_to_json(AgentPresence()) == (
        '{"agent":"","instance":"","window":null,"workspaces":[],"status":0,"bridge":null,"delegation":null,'
        '"hostProcessId":0,"hostStartTicks":0,"heartbeatUtc":"0001-01-01T00:00:00Z"}'
    )


@pytest.mark.parametrize(
    ("moment", "text"),
    [
        (datetime(2026, 12, 6, 10, 15, 30, tzinfo=UTC), "2026-12-06T10:15:30Z"),
        (datetime(2026, 12, 6, 10, 15, 30, 500000, tzinfo=UTC), "2026-12-06T10:15:30.5Z"),
        (datetime(2026, 12, 6, 10, 15, 30, 120000, tzinfo=UTC), "2026-12-06T10:15:30.12Z"),
        (datetime(2026, 12, 6, 10, 15, 30, 1, tzinfo=UTC), "2026-12-06T10:15:30.000001Z"),
    ],
)
def test_the_time_has_as_many_fractional_digits_as_it_needs(moment: datetime, text: str) -> None:
    assert json.loads(presence_to_json(_entry(heartbeat_utc=moment)))["heartbeatUtc"] == text


def test_characters_system_text_json_escapes_are_escaped() -> None:
    entry = _entry(agent="a+b<c>&'d\"e`f", instance="Z" + chr(0xFC) + "rich " + chr(0x1F600), window="w" + BACKSLASH)

    text = presence_to_json(entry)

    assert text.isascii()
    assert '"agent":"a' + BACKSLASH + "u002Bb" + BACKSLASH + "u003Cc" + BACKSLASH + "u003E" + BACKSLASH + "u0026" in text
    assert BACKSLASH + "u0027d" + BACKSLASH + "u0022e" + BACKSLASH + "u0060f" in text
    assert "Z" + BACKSLASH + "u00FCrich " + BACKSLASH + "uD83D" + BACKSLASH + "uDE00" in text
    assert '"window":"w' + BACKSLASH + BACKSLASH + '"' in text
    assert presence_from_json(text) == entry


def test_the_delegation_endpoint_and_its_card_are_written_in_order() -> None:
    card = AgentCardSummary(
        slug="word-assistant", name="Word", description="Edits documents.", skills=(AgentCardSkill("edit", "Changes text."),)
    )
    entry = _entry(bridge="faden-bridge", delegation=AgentDelegationEndpoint("faden-pipe", "s3cret", card))

    assert presence_to_json(entry) == (
        '{"agent":"word-assistant","instance":"","window":null,"workspaces":[],"status":0,"bridge":"faden-bridge","delegation":'
        '{"pipe":"faden-pipe","secret":"s3cret","card":{"slug":"word-assistant","name":"Word","description":"Edits documents.",'
        '"skills":[{"name":"edit","description":"Changes text."}]}},"hostProcessId":42,"hostStartTicks":639000000000000000,'
        '"heartbeatUtc":"2026-12-06T10:15:30.123456Z"}'
    )
    assert presence_from_json(presence_to_json(entry)) == entry


def test_an_entry_net_wrote_is_read() -> None:
    # What `JsonSerializer.Serialize(entry, JsonSerializerDefaults.Web)` writes: seven fractional digits, the status as a number.
    written = (
        '{"agent":"ping-assistant","instance":"3-4","window":null,"workspaces":["C:'
        + BACKSLASH
        + BACKSLASH
        + "Docs"
        + BACKSLASH
        + BACKSLASH
        + 'notes.docx"],"status":1,"bridge":null,"delegation":null,"hostProcessId":4711,"hostStartTicks":639012345678901234,'
        '"heartbeatUtc":"2026-12-06T10:15:30.1234567Z"}'
    )

    entry = presence_from_json(written)

    assert entry is not None
    assert entry.agent == "ping-assistant"
    assert entry.instance == "3-4"
    assert entry.window is None
    assert entry.workspaces == ("C:" + BACKSLASH + "Docs" + BACKSLASH + "notes.docx",)
    assert entry.status == AgentStatus.BUSY
    assert entry.host_process_id == 4711
    assert entry.host_start_ticks == 639012345678901234
    assert entry.heartbeat_utc == datetime(2026, 12, 6, 10, 15, 30, 123456, tzinfo=UTC)  # to the microsecond


def test_names_are_read_without_regard_to_letter_case_and_unknown_members_are_ignored() -> None:
    entry = presence_from_json('{"AGENT":"x","HostProcessId":"7","hostStartTicks":"8","extra":{"a":[1]},"Status":1}')

    assert entry is not None
    assert (entry.agent, entry.host_process_id, entry.host_start_ticks, entry.status) == ("x", 7, 8, AgentStatus.BUSY)


def test_a_missing_member_has_its_default_and_a_null_entry_is_none() -> None:
    entry = presence_from_json("{}")

    assert entry == AgentPresence()
    assert presence_from_json("null") is None


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        "5",
        '{"agent":5}',
        '{"workspaces":"x"}',
        '{"workspaces":[1]}',
        '{"status":"Busy"}',
        '{"status":"1"}',
        '{"status":2}',
        '{"status":null}',
        '{"hostProcessId":1.5}',
        '{"hostProcessId":true}',
        '{"hostProcessId":null}',
        '{"hostProcessId":2147483648}',
        '{"heartbeatUtc":"yesterday"}',
        '{"heartbeatUtc":5}',
        '{"delegation":5}',
        '{"delegation":{"card":[]}}',
    ],
)
def test_an_entry_of_the_wrong_shape_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match=r"."):
        presence_from_json(text)
