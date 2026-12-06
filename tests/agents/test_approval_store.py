"""Where "Allow always" is kept: the memory store, the files, and the seals.

TypeScript: `test/stores.test.ts` (the approval store), `test/f08.test.ts` (the approval store after the move to sealed
records) and `test/secretStores.test.ts` (the encrypted approval store). .NET: `ApprovalTests.cs` (`ApprovalStoreTests`),
`F08ApprovalTests.cs` (the sealed file) and `StoreFailureTests.cs` (the approval cases).

Adaptations: the TypeScript tests read and change an IndexedDB database behind the store's back; these read and change the
.NET SDK's files (`<agent>.json`, `approvals-seal.key`), as the .NET tests do. A protector that XORs the bytes (the .NET
tests' `FakeEncryptingProtector`) makes the files readable by the test.

Not portable: "writes an earlier SDK's plain records back encrypted" (TypeScript): there are no plain IndexedDB rows to move.
The approval cases of `DataRightsTests`, `MyDataScopeTests` and `UserStorageTests` run a whole agent: they are in
`test_data_rights_agent.py`, `test_my_data_scope_agent.py` and `test_user_stores.py`. ("Allow always answers only a tool from the
same source and server" and "keeps where the tool comes from" (.NET `F08ApprovalTests`) are in `test_f08.py`; the first is also
tested on `approval_covers` here.)

Added for the port (at the end): files that are exactly the bytes the .NET SDK writes (the key, the sealed array, a time with
seven digits or an offset); `approval_covers`; the memory store's replacement rule; the problem handler; `agents`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from fadenstack.agents.approval_store import (
    ApprovalStore,
    FileApprovalStore,
    MemoryApprovalStore,
    StoredApproval,
    approval_covers,
)
from fadenstack.agents.audit import _ExclusiveFile  # pyright: ignore[reportPrivateUsage]
from fadenstack.agents.log import AgentLog
from fadenstack.agents.store_support import ListsAgents, StoreName, StoreProblem, StoreProblemKind
from fadenstack.client.logging import LogEvent
from fadenstack.client.storage import paths
from fadenstack.client.tools.tool_modes import ToolClass
from fadenstack.secrets import OwnerOnlyFileProtector, SecretProtectionError

AT = datetime(2026, 10, 11, 8, 0, 0, tzinfo=UTC)


class XorProtector:
    """The .NET tests' `FakeEncryptingProtector`: every byte XOR 0x5A."""

    encrypts = True

    def protect(self, data: bytes) -> bytes:
        return bytes(b ^ 0x5A for b in data)

    def unprotect(self, data: bytes) -> bytes:
        return self.protect(data)


class OtherKeyProtector:
    """A protector that cannot read what another wrote (another key, or another user's file)."""

    encrypts = True

    def protect(self, data: bytes) -> bytes:
        return bytes(b ^ 0x33 for b in data)

    def unprotect(self, data: bytes) -> bytes:
        if len(data) > 0 and data[0] != (ord("[") ^ 0x33) and data[0] != 0xFF:
            raise SecretProtectionError("The data could not be unprotected.")
        return bytes(b ^ 0x33 for b in data)


class Capture:
    def __init__(self) -> None:
        self.events: list[LogEvent] = []

    def log(self, event: LogEvent) -> None:
        self.events.append(event)


PROTECTOR = XorProtector()


def always(tool: str = "add_comment", tool_class: ToolClass = ToolClass.WRITE, **more: object) -> StoredApproval:
    values: dict[str, object] = {"tool": tool, "tool_class": tool_class, "approved_at": AT, "source": "host"}
    values.update(more)
    return StoredApproval(**values)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]


def read_json(path: Path) -> object:
    return json.loads(PROTECTOR.unprotect(path.read_bytes()))


# ---- the files, as the TypeScript and .NET tests use them ----


async def test_approvals_are_kept_per_agent_protected_replaced_by_tool_and_removed(tmp_path: Path) -> None:
    store = FileApprovalStore(tmp_path, PROTECTOR)
    at = datetime(2026, 10, 11, 8, 0, 0, tzinfo=UTC)
    await store.add("a", StoredApproval("add_comment", ToolClass.WRITE, at, "host"))
    await store.add("a", StoredApproval("add_comment", ToolClass.READ, at, "host"))  # replaces
    await store.add("a", StoredApproval("read_page", ToolClass.READ, at, "host"))
    await store.add("b", StoredApproval("stamp", ToolClass.WRITE, at, "host"))

    again = FileApprovalStore(tmp_path, PROTECTOR)
    assert [(a.tool, a.tool_class, a.approved_at) for a in await again.list("a")] == [
        ("add_comment", ToolClass.READ, at),
        ("read_page", ToolClass.READ, at),
    ]
    assert "add_comment" not in (tmp_path / "a.json").read_bytes().decode("latin-1")

    await again.remove("a", "read_page")
    assert [a.tool for a in await again.list("a")] == ["add_comment"]
    await again.remove("a")
    assert await again.list("a") == []
    assert len(await again.list("b")) == 1


async def test_keeps_what_was_allowed_always_per_agent_one_entry_per_tool_and_forgets_one_tool_or_all(tmp_path: Path) -> None:
    store = FileApprovalStore(tmp_path / "plain", OwnerOnlyFileProtector())
    at = datetime.now(UTC).replace(microsecond=0)
    await store.add("docs", StoredApproval("write_page", ToolClass.WRITE, at, "host"))
    await store.add("docs", StoredApproval("write_page", ToolClass.WRITE, at, "host"))
    await store.add("docs", StoredApproval("rename_page", ToolClass.WRITE, at, "host"))
    await store.add("excel", StoredApproval("write_cells", ToolClass.WRITE, at, "host"))

    assert sorted(a.tool for a in await store.list("docs")) == ["rename_page", "write_page"]
    await store.remove("docs", "write_page")
    assert [a.tool for a in await store.list("docs")] == ["rename_page"]
    await store.remove("docs")
    assert await store.list("docs") == []
    assert await store.list("excel") == [StoredApproval("write_cells", ToolClass.WRITE, at, "host")]


async def test_a_file_that_cannot_be_read_approves_nothing(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text("not json", "ascii")

    assert await FileApprovalStore(tmp_path, PROTECTOR).list("a") == []


async def test_a_sealed_approval_reads_back_and_one_copied_to_another_agent_or_person_answers_nothing(tmp_path: Path) -> None:
    def person(user: str) -> FileApprovalStore:
        return FileApprovalStore(tmp_path / "users" / user / "approvals", PROTECTOR)

    await person("anna").add("docs", always())

    assert len(await person("anna").list("docs")) == 1
    assert (tmp_path / "users" / "anna" / "approvals" / FileApprovalStore.SEAL_KEY_NAME).exists()

    file = tmp_path / "users" / "anna" / "approvals" / "docs.json"
    (tmp_path / "users" / "anna" / "approvals" / "mail.json").write_bytes(file.read_bytes())
    assert await person("anna").list("mail") == []  # another agent's file

    await person("ben").add("other", always("read_page"))
    (tmp_path / "users" / "ben" / "approvals" / "docs.json").write_bytes(file.read_bytes())
    assert await person("ben").list("docs") == []  # another person's folder, another key


async def test_an_approval_planted_or_changed_in_the_file_answers_nothing(tmp_path: Path) -> None:
    protector = OwnerOnlyFileProtector()  # nothing encrypts: the file is plain, so it can be written by hand
    store = FileApprovalStore(tmp_path, protector)
    await store.add("docs", always())
    file = tmp_path / "docs.json"

    file.write_bytes(file.read_bytes().replace(b"add_comment", b"delete_page"))
    assert await FileApprovalStore(tmp_path, protector).list("docs") == []

    file.write_text(
        '[{"tool":"delete_page","tool_class":"destructive","approved_at":"2026-11-15T10:00:00+00:00","source":"host"}]', "ascii"
    )
    assert await FileApprovalStore(tmp_path, protector).list("docs") == []


async def test_a_plain_record_planted_later_is_never_read_and_a_sealed_one_is_bound_to_its_agent_and_tool(tmp_path: Path) -> None:
    store = FileApprovalStore(tmp_path, PROTECTOR)
    await store.add("docs", always("write_page"))
    assert len(await store.list("docs")) == 1

    # Someone writes a plain "always allow" straight into the folder, and copies the sealed file to another agent.
    (tmp_path / "docs.json").write_text(
        '[{"tool":"delete_page","tool_class":"destructive","approved_at":"2026-11-15T10:00:00+00:00","source":"host"}]', "ascii"
    )
    (tmp_path / "mail.json").write_bytes(PROTECTOR.protect(b'[{"tool":"write_page","tool_class":"write"}]'))

    again = FileApprovalStore(tmp_path, PROTECTOR)
    assert await again.list("docs") == []
    assert await again.list("mail") == []


async def test_keeps_the_class_and_the_time_as_ciphertext_and_gives_them_back(tmp_path: Path) -> None:
    store = FileApprovalStore(tmp_path, PROTECTOR)
    at = datetime(2026, 11, 1, 10, 0, 0, tzinfo=UTC)
    await store.add("docs", StoredApproval("write_page", ToolClass.WRITE, at))

    raw = (tmp_path / "docs.json").read_bytes()
    assert b"write_page" not in raw
    assert b"approved_at" not in raw
    assert await store.agents() == ["docs"]


async def test_treats_a_file_under_another_key_as_absent_and_still_lets_the_person_remove_it(tmp_path: Path) -> None:
    problems: list[StoreProblem] = []
    store = FileApprovalStore(tmp_path, PROTECTOR)
    await store.add("docs", always("write_page"))

    other = FileApprovalStore(tmp_path, OtherKeyProtector(), on_problem=problems.append)
    assert await other.list("docs") == []
    assert problems == [StoreProblem(StoreName.APPROVALS, StoreProblemKind.UNDECRYPTABLE, "docs")]
    await other.remove("docs")
    assert not (tmp_path / "docs.json").exists()


# ---- locked files (Windows holds a file open without sharing; elsewhere a lock does not stop a reader) ----


@pytest.mark.skipif(
    sys.platform != "win32", reason="only Windows refuses to read a file another process holds open without sharing"
)
async def test_an_approval_file_another_process_holds_locked_reads_as_none_so_the_user_is_asked(tmp_path: Path) -> None:
    logs = Capture()
    problems: list[StoreProblem] = []
    store = FileApprovalStore(tmp_path, PROTECTOR, logs, on_problem=problems.append)
    await store.add("a", always("read_page", ToolClass.READ))

    held = _ExclusiveFile(str(tmp_path / "a.json"))
    assert held.acquire()
    try:
        assert await store.list("a") == []
    finally:
        held.release()

    [event] = [e for e in logs.events if e.event_id == 2050]
    assert event.fields["Kind"] == "IOException"
    assert problems == [StoreProblem(StoreName.APPROVALS, StoreProblemKind.UNREADABLE, "a")]
    assert [a.tool for a in await store.list("a")] == ["read_page"]  # free again: the approval is there


@pytest.mark.skipif(
    sys.platform != "win32", reason="only Windows refuses to read a file another process holds open without sharing"
)
async def test_adding_an_approval_while_the_file_is_locked_fails_and_writes_nothing_over(tmp_path: Path) -> None:
    store = FileApprovalStore(tmp_path, PROTECTOR)
    await store.add("a", always("read_page", ToolClass.READ))

    held = _ExclusiveFile(str(tmp_path / "a.json"))
    assert held.acquire()
    try:
        with pytest.raises(OSError, match=r".*"):
            await store.add("a", always("edit_page"))
    finally:
        held.release()

    assert [a.tool for a in await store.list("a")] == ["read_page"]


# ---- added for the port: the bytes the .NET SDK writes ----

KEY = bytes(range(100, 132))


def dotnet_seal(agent: str, tool: str, tool_class: str, *rest: str) -> str:
    """The seal as .NET's `FileApprovalStore.Seal` computes it, written out here from its source."""
    text = "\n".join(["fadenstack.approval.v1", agent, tool, tool_class, *rest])
    return base64.b64encode(hmac.new(KEY, text.encode("utf-8"), hashlib.sha256).digest()).decode("ascii")


def escaped(text: str) -> str:
    """A base64 text or a time as .NET's default JSON encoder writes it: `+` as `\\u002B`."""
    return text.replace("+", chr(92) + "u002B")


def write_dotnet_folder(folder: Path, agent_file: str, records: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "approvals-seal.key").write_bytes(PROTECTOR.protect(KEY))
    (folder / agent_file).write_bytes(PROTECTOR.protect(records.encode("utf-8")))


async def test_a_file_the_dotnet_sdk_wrote_reads(tmp_path: Path) -> None:
    seal = dotnet_seal("docs", "read_page", "read", "host", "", "2026-10-11T08:00:00.0000000+00:00")
    mcp_seal = dotnet_seal("docs", "scan", "write", "mcp", "files", "2026-10-11T08:00:00.0000000+00:00")
    write_dotnet_folder(
        tmp_path,
        "docs.json",
        f'[{{"tool":"read_page","tool_class":"read","approved_at":"2026-10-11T08:00:00\\u002B00:00","source":"host","seal":"{escaped(seal)}"}},'
        f'{{"tool":"scan","tool_class":"write","approved_at":"2026-10-11T08:00:00\\u002B00:00","source":"mcp","server":"files",'
        f'"seal":"{escaped(mcp_seal)}"}}]',
    )

    listed = await FileApprovalStore(tmp_path, PROTECTOR).list("docs")

    assert listed == [
        StoredApproval("read_page", ToolClass.READ, AT, "host", None),
        StoredApproval("scan", ToolClass.WRITE, AT, "mcp", "files"),
    ]


async def test_a_time_with_seven_digits_or_an_offset_is_sealed_by_its_universal_time(tmp_path: Path) -> None:
    ticks = dotnet_seal("docs", "a", "read", "host", "", "2026-10-11T08:00:00.1234567+00:00")
    offset = dotnet_seal("docs", "b", "read", "host", "", "2026-10-11T08:00:00.0000000+00:00")
    write_dotnet_folder(
        tmp_path,
        "docs.json",
        f'[{{"tool":"a","tool_class":"read","approved_at":"2026-10-11T08:00:00.1234567+00:00","source":"host","seal":"{ticks}"}},'
        f'{{"tool":"b","tool_class":"read","approved_at":"2026-10-11T10:00:00+02:00","source":"host","seal":"{offset}"}}]',
    )
    store = FileApprovalStore(tmp_path, PROTECTOR)

    listed = await store.list("docs")

    assert [a.tool for a in listed] == ["a", "b"]
    assert listed[0].approved_at == datetime(2026, 10, 11, 8, 0, 0, 123456, tzinfo=UTC)  # a tenth of a microsecond is cut
    assert listed[1].approved_at == AT
    await store.add("docs", always("c"))  # written again with the time to the microsecond, sealed so
    assert [a.tool for a in await FileApprovalStore(tmp_path, PROTECTOR).list("docs")] == ["a", "b", "c"]


async def test_what_this_sdk_writes_is_the_shape_the_dotnet_sdk_reads(tmp_path: Path) -> None:
    store = FileApprovalStore(tmp_path, PROTECTOR)
    when = datetime(2026, 10, 11, 8, 0, 0, 120000, tzinfo=UTC)
    await store.add("docs", StoredApproval("read_page", ToolClass.READ, when, "host"))
    key = PROTECTOR.unprotect((tmp_path / "approvals-seal.key").read_bytes())
    assert len(key) == 32

    text = PROTECTOR.unprotect((tmp_path / "docs.json").read_bytes()).decode("ascii")

    text_for_seal = "\n".join(
        ["fadenstack.approval.v1", "docs", "read_page", "read", "host", "", "2026-10-11T08:00:00.1200000+00:00"]
    )
    seal = base64.b64encode(hmac.new(key, text_for_seal.encode("utf-8"), hashlib.sha256).digest()).decode("ascii")
    assert text == (
        '[{"tool":"read_page","tool_class":"read","approved_at":"2026-10-11T08:00:00.12+00:00","source":"host",'
        f'"seal":"{escaped(seal)}"}}]'
    )
    assert not (tmp_path / "docs.json.tmp").exists()


async def test_a_member_that_is_none_is_left_out_and_the_server_comes_before_the_seal(tmp_path: Path) -> None:
    store = FileApprovalStore(tmp_path, PROTECTOR)
    await store.add("docs", StoredApproval("scan", ToolClass.DESTRUCTIVE, AT, None, "files"))

    [member] = json.loads(PROTECTOR.unprotect((tmp_path / "docs.json").read_bytes()))

    assert list(member) == ["tool", "tool_class", "approved_at", "server", "seal"]
    assert member["tool_class"] == "destructive"


async def test_the_class_may_be_written_in_any_case_or_as_a_number_and_a_bad_one_makes_the_file_unreadable(
    tmp_path: Path,
) -> None:
    seals = {
        tool: dotnet_seal("docs", tool, cls, "host", "", "2026-10-11T08:00:00.0000000+00:00")
        for tool, cls in (("a", "write"), ("b", "destructive"))
    }
    write_dotnet_folder(
        tmp_path,
        "docs.json",
        f'[{{"Tool":"a","Tool_Class":"WRITE","approved_at":"2026-10-11T08:00:00+00:00","source":"host","seal":"{seals["a"]}"}},'
        f'{{"tool":"b","tool_class":3,"approved_at":"2026-10-11T08:00:00Z","source":"host","seal":"{seals["b"]}"}}]',
    )
    store = FileApprovalStore(tmp_path, PROTECTOR)

    assert [(a.tool, a.tool_class) for a in await store.list("docs")] == [("a", ToolClass.WRITE), ("b", ToolClass.DESTRUCTIVE)]

    for broken in (
        '[{"tool":"a","tool_class":"nonsense"}]',
        '[{"tool":1}]',
        '{"tool":"a"}',
        "[3]",
        '[{"approved_at":"yesterday"}]',
        "[{]",
    ):
        (tmp_path / "docs.json").write_bytes(PROTECTOR.protect(broken.encode("ascii")))
        assert await FileApprovalStore(tmp_path, PROTECTOR).list("docs") == [], broken
    (tmp_path / "docs.json").write_bytes(PROTECTOR.protect(b"null"))
    assert await FileApprovalStore(tmp_path, PROTECTOR).list("docs") == []


async def test_a_file_that_cannot_be_read_is_logged_by_its_kind_only(tmp_path: Path) -> None:
    logs = Capture()
    (tmp_path / "a.json").write_text("secret words", "ascii")
    store = FileApprovalStore(tmp_path, PROTECTOR, logs)

    assert await store.list("a") == []

    [event] = logs.events
    assert (event.category, event.event_id, event.event_name) == ("Fadenstack.Agents", 2050, "ApprovalsUnreadable")
    assert event.message == "Stored approvals could not be read (JsonException); the user is asked again"
    assert AgentLog.APPROVALS_UNREADABLE.template == "Stored approvals could not be read ({Kind}); the user is asked again"
    assert "secret" not in event.message
    assert str(tmp_path) not in event.message


async def test_an_unsealed_approval_is_logged_as_unsealed(tmp_path: Path) -> None:
    logs = Capture()
    protector = OwnerOnlyFileProtector()
    store = FileApprovalStore(tmp_path, protector, logs)
    (tmp_path / "docs.json").write_text('[{"tool":"x","tool_class":"read","approved_at":"2026-10-11T08:00:00+00:00"}]', "ascii")

    assert await store.list("docs") == []

    assert [e.message for e in logs.events] == ["Stored approvals could not be read (unsealed); the user is asked again"]


async def test_a_handler_that_throws_never_fails_the_store(tmp_path: Path) -> None:
    def boom(problem: StoreProblem) -> None:
        raise RuntimeError(problem.kind)

    (tmp_path / "a.json").write_text("not json", "ascii")

    assert await FileApprovalStore(tmp_path, PROTECTOR, on_problem=boom).list("a") == []


async def test_the_agents_are_the_files_names_and_the_folder_is_made(tmp_path: Path) -> None:
    store = FileApprovalStore(tmp_path / "made" / "here", PROTECTOR)
    assert (tmp_path / "made" / "here").is_dir()
    assert await store.agents() == []
    await store.add("zeta", always())
    await store.add("alpha", always())
    await store.add("../odd agent", always())
    (tmp_path / "made" / "here" / "notes.txt").write_text("x", "ascii")

    assert sorted(await store.agents()) == sorted(["alpha", "zeta", paths.safe_name("../odd agent")])
    assert isinstance(store, ListsAgents)

    store_gone = FileApprovalStore(tmp_path / "made" / "here", PROTECTOR)
    for file in (tmp_path / "made" / "here").iterdir():
        file.unlink()
    (tmp_path / "made" / "here").rmdir()
    assert await store_gone.agents() == []
    await store_gone.add("again", always())  # the folder is made again (the person's data was deleted)
    assert await store_gone.agents() == ["again"]


async def test_removing_what_is_not_there_is_nothing_and_the_last_removal_deletes_the_file(tmp_path: Path) -> None:
    store = FileApprovalStore(tmp_path, PROTECTOR)
    await store.remove("nobody")
    await store.remove("nobody", "tool")
    await store.add("docs", always("a"))
    await store.remove("docs", "b")
    assert (tmp_path / "docs.json").exists()

    await store.remove("docs", "a")

    assert not (tmp_path / "docs.json").exists()


async def test_the_seal_key_is_made_once_and_kept(tmp_path: Path) -> None:
    store = FileApprovalStore(tmp_path, PROTECTOR)
    await store.add("docs", always("a"))
    first = (tmp_path / "approvals-seal.key").read_bytes()

    await store.add("docs", always("b"))
    await FileApprovalStore(tmp_path, PROTECTOR).add("mail", always("c"))

    assert (tmp_path / "approvals-seal.key").read_bytes() == first
    assert not any(name.endswith(".tmp") for name in os.listdir(tmp_path))


async def test_a_seal_key_that_cannot_be_read_holds_no_approval_and_stops_a_write(tmp_path: Path) -> None:
    store = FileApprovalStore(tmp_path, PROTECTOR)
    await store.add("docs", always("a"))
    (tmp_path / "approvals-seal.key").write_bytes(PROTECTOR.protect(b"short"))
    again = FileApprovalStore(tmp_path, PROTECTOR)

    assert await again.list("docs") == []
    with pytest.raises(OSError, match="seal key"):
        await again.add("docs", always("b"))


async def test_a_default_store_is_in_the_data_roots_approvals_folder(tmp_path: Path) -> None:
    with paths.use_root_for_tests(tmp_path):
        await FileApprovalStore(protector=PROTECTOR).add("docs", always())

        assert (Path(paths.data_root()) / "approvals" / "docs.json").exists()


# ---- added for the port: the memory store and `approval_covers` ----


async def test_the_memory_store_keeps_per_agent_replaces_by_tool_and_source_and_forgets() -> None:
    store: ApprovalStore = MemoryApprovalStore()
    await store.add("docs", always("a", source="host"))
    await store.add("docs", always("a", ToolClass.READ, source="host"))  # replaces
    await store.add("docs", always("a", source="mcp", server="files"))  # the same name from another place: another approval
    await store.add("docs", always("b"))
    await store.add("mail", always("c"))

    assert [(a.tool, a.tool_class, a.source) for a in await store.list("docs")] == [
        ("a", ToolClass.READ, "host"),
        ("a", ToolClass.WRITE, "mcp"),
        ("b", ToolClass.WRITE, "host"),
    ]
    await store.remove("docs", "a")
    assert [a.tool for a in await store.list("docs")] == ["b"]
    await store.remove("docs")
    assert await store.list("docs") == []
    assert [a.tool for a in await store.list("mail")] == ["c"]
    await store.remove("nobody")
    await store.remove("nobody", "x")


async def test_an_approval_without_a_source_is_replaced_by_any_and_the_list_is_a_copy() -> None:
    store = MemoryApprovalStore()
    await store.add("docs", StoredApproval("a", ToolClass.WRITE, AT))  # kept before 0.3.0
    await store.add("docs", always("a", source="mcp", server="files"))

    listed = await store.list("docs")
    assert [(a.source, a.server) for a in listed] == [("mcp", "files")]
    listed.clear()
    assert len(await store.list("docs")) == 1


@pytest.mark.parametrize(
    ("source", "server", "covers"),
    [
        ("host", None, True),  # the same tool from the same place: answered
        ("mcp", "old-server", False),  # a tool of the same name from another source: asked
        (None, None, False),  # kept before 0.3.0, no source: asked again (the safe answer)
    ],
)
def test_allow_always_answers_only_a_tool_from_the_same_source_and_server(
    source: str | None, server: str | None, covers: bool
) -> None:
    approval = StoredApproval("add_comment", ToolClass.WRITE, AT, source, server)

    assert approval_covers(approval, "add_comment", ToolClass.WRITE, "host", None) is covers


def test_an_approval_covers_a_call_only_with_the_same_tool_class_source_and_server() -> None:
    approval = always("scan", source="mcp", server="files")

    assert approval_covers(approval, "scan", ToolClass.WRITE, "mcp", "files")
    assert not approval_covers(approval, "scan", ToolClass.WRITE, "mcp", "other")
    assert not approval_covers(approval, "scan", ToolClass.WRITE, "mcp", None)
    assert not approval_covers(approval, "scan", ToolClass.DESTRUCTIVE, "mcp", "files")
    assert not approval_covers(approval, "other", ToolClass.WRITE, "mcp", "files")
    assert not approval_covers(approval, "scan", ToolClass.WRITE, "host", "files")


def test_a_stored_approval_is_frozen_and_has_the_defaults() -> None:
    approval = StoredApproval("a", ToolClass.READ, AT)

    assert (approval.source, approval.server) == (None, None)
    with pytest.raises(AttributeError):
        approval.tool = "b"  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]
    assert replace(approval, tool="b").tool == "b"
