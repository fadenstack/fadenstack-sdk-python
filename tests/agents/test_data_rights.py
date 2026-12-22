"""A person's rights over the data on this device: the export (GDPR Art. 15 and 20) and the removal (GDPR Art. 17). TypeScript:
`test/dataRights.test.ts` (the export and deletion cases). .NET: `DataRightsTests.cs` (the cases about files on the device).

Adaptations: the TypeScript cases read IndexedDB databases and their key; these read the files the stores write (encrypted by a
protector that XORs the bytes, as the .NET tests' `FakeEncryptingProtector`). "The stores are encrypted under a key of the user's
own" is the stores' own cases (`test_file_session_store.py`, `test_approval_store.py`). The session limit cases
(`withinServerRetention`, `toLocalRetention`, the server's limit) are in `test_session_store.py` and `test_models.py`. The
cases that go through an agent are run on `build_export`, `write_export`, `delete_sdk_data` and `delete_my_data`.

The cases that run a whole agent (`FadenstackAgent` on the `FakeGateway`: the stores it keeps, the export and deletion through
it, the session limit it applies) are in `test_data_rights_agent.py`, with the TypeScript cases that are not portable (a browser's
IndexedDB, `localStorage` and WebCrypto key). Not yet ported: the .NET export cases that read the agent's own start
(`apps/docs-assistant.json`, `audit/tool-calls.csv` written by an agent run).

Added for the port: the order of the removal (.NET's: the identities are checked, then `before_removal`, the SDK's data, the
other identities', the log files, the host's), what a failing `before_removal` leaves, and the three log events.
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents import data_rights
from fadenstack.agents.audit import AuditDecisions, AuditOutcomes, AuditRecord, FileAuditLog, arguments_sha256
from fadenstack.agents.data_rights import (
    NOT_INCLUDED,
    DataDeletion,
    ExportPerson,
    build_export,
    delete_host_data,
    delete_my_data,
    delete_sdk_data,
    write_export,
)
from fadenstack.agents.log import AgentLog
from fadenstack.agents.my_data import DataScope, path_of, recorded, try_record
from fadenstack.agents.my_data_identities import HostDataRemoval, MyDataIdentity
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.agents.user_data import PrincipalIds
from fadenstack.client.storage import paths

from .my_data_support import (
    AT,
    PROTECTOR,
    ListLogger,
    approval_store,
    entry,
    folder_of,
    is_dir,
    is_file,
    seed_approval,
    seed_chat,
    seed_reasoning,
    seed_record,
    session_store,
    write,
)

SLUG = "docs-assistant"
USER = "u-1"
SECRET = "agent-token-secret"


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


@pytest.fixture(autouse=True)
def _protector(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(data_rights, "default_protector", lambda: PROTECTOR)


def person(user: str = USER) -> str:
    return folder_of(user)


def unzip(data: io.BytesIO) -> dict[str, str]:
    data.seek(0)
    with zipfile.ZipFile(data) as archive:
        return {name: archive.read(name).decode("utf-8") for name in archive.namelist()}


def keep_a_token() -> str:
    return write(paths.data_root(), "tokens/agent.bin", SECRET)


async def export_all(
    user: str | None = USER, *, scope: DataScope = DataScope.ALL_APPS
) -> tuple[dict[str, str], data_rights.ExportCounts]:
    data = io.BytesIO()
    folder = person(user) if user is not None else None
    assert scope is DataScope.ALL_APPS
    counts = await write_export(
        data,
        session_store(folder) if folder else session_store(paths.data_root()),
        approval_store(folder) if folder else approval_store(paths.data_root()),
        SLUG,
        person_folder=folder,
        shared_preferences=None if folder else os.path.join(paths.data_root(), "preferences"),
    )
    return unzip(data), counts


def seed_persons_files(user: str) -> None:
    folder = person(user)
    write(folder, "preferences/reasoning.json", '{"docs-assistant":"high"}')
    write(folder, "preferences/skills.json", '{"off":["quiet-skill"]}')
    write(folder, "language", "de")
    write(folder, "skills/notes/SKILL.md", "---\nname: notes\ndescription: Keeps notes.\n---\n\nShort sentences.\n")
    write(folder, "skills/notes/template.txt", "a template")
    write(folder, "mcp/audit.jsonl", '{"event":"local_mcp.plain_http","state":"on"}')
    write(folder, "mcp/audit.jsonl.1", '{"event":"local_mcp.plain_http","state":"off"}')
    write(folder, "mcp/servers.dat.lock", "")
    write(folder, "provenance/records/r1.json", '{"id":"r1","kind":"text"}')
    write(folder, "provenance/placements.jsonl", '{"record":"r1","app":"word"}')
    write(folder, "provenance/policies.json", '{"https://faden.test|docs-assistant":{"on_missing":"refuse"}}')
    write(folder, "keys/provenance-signing.key", "s3cret-signing-key")
    write(folder, "mcp/.servers.dat.0123.tmp", "s3cret-in-flight")
    write(folder, "unknown.bin", "s3cret-unknown")
    servers = {
        "version": 1,
        "servers": [
            {
                "label": "notes",
                "enabled": True,
                "command": "node",
                "arguments": ["server.js", "--token=s3cret-arg"],
                "workingFolder": "/work",
                "environment": [{"name": "API_KEY", "value": "s3cret-env"}],
                "headers": [],
                "callTimeoutSeconds": 90,
                "origin": "Cursor",
                "trusted": True,
                "toolClasses": {"find": "read"},
            },
            {
                "label": "web",
                "enabled": False,
                "url": "https://anna:s3cret-pw@mcp.example.com/mcp?token=s3cret-query#s3cret-frag",
                "headers": [{"name": "Authorization", "value": "Bearer s3cret-header"}],
                "futureSecret": "s3cret-future",
                "plainHttpInLan": True,
            },
        ],
    }
    with open(os.path.join(folder, "mcp", "servers.dat"), "wb") as file:
        file.write(PROTECTOR.protect(json.dumps(servers).encode("utf-8")))


# -- the export (TypeScript: "export (F2)"; .NET: the export cases) ----------------------------------------------------------


async def test_the_export_holds_every_session_and_approval_of_the_user_decrypted_and_a_readme() -> None:
    await seed_chat(person(), SLUG, "mine", "hello from my chat")
    await seed_chat(person(), "other-agent", "s9", "hello from another agent")
    await seed_approval(person(), "other-agent")
    await seed_approval(person(), SLUG, "stamp")
    await seed_chat(person("u-2"), SLUG, "s1", "somebody else's secret")
    seed_record(person(), "docs-assistant", SLUG)
    keep_a_token()
    audit = FileAuditLog(os.path.join(person(), "audit"), PROTECTOR)
    await audit.append(_call())

    data = io.BytesIO()
    counts = await write_export(
        data, session_store(person()), approval_store(person()), SLUG, person_folder=person(), audit=audit
    )
    files = unzip(data)

    assert sorted(files) == [
        "README.txt",
        "approvals/docs-assistant.json",
        "approvals/other-agent.json",
        "apps/docs-assistant.json",
        "audit/tool-calls.csv",
        "sessions/docs-assistant/mine.json",
        "sessions/other-agent/s9.json",
    ]
    assert "hello from another agent" in files["sessions/other-agent/s9.json"]
    assert "stamp" in files["approvals/docs-assistant.json"]
    assert "1 entry" in files["README.txt"]
    assert "never exported" in files["README.txt"]
    # Compliance's blind review (22 Dec): "Remove my data" can remove what was set aside; the export leaves it out, and says why.
    assert (
        "- Earlier data that was set aside unopened, and data for another address of your server, if this device has any."
        in files["README.txt"]
    )
    assert '  to another sign-in, so it is not exported. "Remove my data" can remove it.' in files["README.txt"]
    assert any("may belong to another sign-in, so it is not exported" in line for line in NOT_INCLUDED)
    assert not any("somebody else's secret" in text or SECRET in text for text in files.values())
    assert (counts.agents, counts.sessions, counts.approvals, counts.unreadable, counts.audit_entries) == (2, 2, 2, 0, 1)
    assert counts.audit_intact


async def test_without_a_principal_the_export_holds_the_shared_folders_of_an_older_sdk() -> None:
    root = paths.data_root()
    await session_store(root).append(SLUG, "s1", entry(data={"text": "shared chat"}))
    await seed_approval(root, SLUG, "stamp")
    await seed_chat(person("u-2"), SLUG, "s1", "somebody else's secret")

    files, _ = await export_all(None)

    assert sorted(files) == ["README.txt", "approvals/docs-assistant.json", "sessions/docs-assistant/s1.json"]
    assert not any("somebody else's secret" in text for text in files.values())


async def test_the_export_holds_all_the_deletion_removes_without_a_key_or_a_secret_value() -> None:
    seed_persons_files(USER)
    seed_persons_files("u-2")
    seed_record(person(), SLUG, SLUG)

    files, _ = await export_all()

    assert sorted(files) == [
        "README.txt",
        "apps/docs-assistant.json",
        "language",
        "mcp/audit.jsonl",
        "mcp/audit.jsonl.1",
        "mcp/servers.json",
        "preferences/reasoning.json",
        "preferences/skills.json",
        "provenance/placements.jsonl",
        "provenance/policies.json",
        "provenance/records/r1.json",
        "skills/notes/SKILL.md",
        "skills/notes/template.txt",
    ]
    assert not any("s3cret" in text or "anna" in text for text in files.values())
    # the last marking rule each server gave goes with the person's data (0.3.4)
    assert json.loads(files["provenance/policies.json"]) == {"https://faden.test|docs-assistant": {"on_missing": "refuse"}}
    assert files["language"] == "de"
    assert "quiet-skill" in files["preferences/skills.json"]
    notes, web = json.loads(files["mcp/servers.json"])["servers"]
    assert (notes["label"], notes["command"], notes["argumentCount"], notes["environmentNames"][0]) == (
        "notes",
        "node",
        2,
        "API_KEY",
    )
    assert notes["toolClasses"]["find"] == "read"
    assert notes["trusted"] is True
    assert web["url"] == "https://mcp.example.com/mcp"
    assert web["headerNames"][0] == "Authorization"
    assert "futureSecret" not in web  # a key the export does not know stays out
    assert web["plainHttpInLan"] is True
    readme = files["README.txt"]
    assert "2 MCP server(s)" in readme
    assert "unknown.bin" in readme
    assert "servers.dat.lock" not in readme


# Compliance's blind review (22 Dec): a record kept the address as given, with a user and password, a query and a fragment, and
# the export copied it while its README says no secret goes out.
def test_a_record_keeps_its_addresses_without_a_user_a_query_or_a_fragment() -> None:
    try_record(
        person(),
        "office",
        SLUG,
        AT,
        server="https://anna:s3cret-pw@API.faden.test/?token=s3cret-query#s3cret-frag",
        gateway="https://anna:s3cret-pw@faden.test/x?token=s3cret-query",
    )
    with open(path_of(person(), "office"), encoding="utf-8") as file:
        text = file.read()
    assert "s3cret" not in text
    assert "anna" not in text
    assert '"https://api.faden.test/"' in text
    assert '"https://faden.test/x"' in text


async def test_an_earlier_record_goes_out_and_is_read_without_a_user_a_query_or_a_fragment() -> None:
    seed_record(person(), SLUG, SLUG)
    earlier = {  # as 0.3.3 wrote it
        "app": "office",
        "agents": [SLUG],
        "server": "https://anna:s3cret-pw@API.faden.test/?token=s3cret-query#s3cret-frag",
        "gateway": "https://anna:s3cret-pw@faden.test/x?token=s3cret-query",
        "gateway2": "kept",
    }
    write(person(), "apps/office.json", json.dumps(earlier))

    files, _ = await export_all()

    assert not any("s3cret" in text or "anna" in text for text in files.values())
    office = json.loads(files["apps/office.json"])
    assert (office["server"], office["gateway"], office["gateway2"]) == (
        "https://api.faden.test/",
        "https://faden.test/x",
        "kept",
    )
    assert recorded(person(), "office")[0] == "https://api.faden.test/"


async def test_without_a_principal_the_export_holds_the_shared_preferences_too() -> None:
    root = paths.data_root()
    seed_reasoning(root, {SLUG: "low"})
    seed_persons_files("u-2")

    files, _ = await export_all(None)

    assert sorted(files) == ["README.txt", "preferences/reasoning.json"]
    assert "low" in files["preferences/reasoning.json"]


async def test_a_host_store_is_exported_for_this_agent_only_and_the_destination_stays_open() -> None:
    sessions = MemorySessionStore()
    await sessions.append(SLUG, "s1", entry(data={"text": "mine"}))
    await sessions.append("other-agent", "s2", entry(data={"text": "not listed"}))
    data = io.BytesIO()

    await write_export(data, sessions, approval_store(person()), SLUG)

    assert not data.closed
    assert sorted(unzip(data)) == ["README.txt", "sessions/docs-assistant/s1.json"]


async def test_the_export_logs_counts_only() -> None:
    await seed_chat(person(), SLUG, "s1", "never in a log")
    logger = ListLogger()

    await write_export(
        io.BytesIO(), session_store(person()), approval_store(person()), SLUG, person_folder=person(), logger=logger
    )

    (logged,) = logger.of(AgentLog.DATA_EXPORTED.event_id)
    assert (logged.event_id, AgentLog.DATA_EXPORTED.event_name) == (2006, "DataExported")
    assert "never in a log" not in repr(logged)


async def test_the_export_document_holds_the_users_sessions_and_approvals_of_every_agent_the_stores_hold() -> None:
    await seed_chat(person(), SLUG, "s1", "my chat")
    await seed_chat(person(), "other-agent", "s9", "another agent's chat")
    await seed_approval(person(), SLUG, "stamp")
    await seed_chat(person("u-2"), SLUG, "s1", "somebody else's secret")

    document = await build_export(session_store(person()), approval_store(person()), SLUG, lambda: 0)
    wire = document.to_wire()

    assert wire["format"] == "fadenstack-my-data"
    assert (document.counts.agents, document.counts.sessions, document.counts.approvals) == (2, 2, 1)
    text = json.dumps(wire)
    assert "my chat" in text
    assert "another agent's chat" in text
    assert "somebody else's secret" not in text


async def test_the_export_document_counts_what_it_could_not_read_instead_of_failing() -> None:
    await seed_chat(person(), SLUG, "good", "readable")
    write(os.path.join(person(), "sessions", SLUG), "bad.jsonl", "not a protected line")
    problems = iter([0, 2])  # what the stores' problem handler counted before and after the read

    document = await build_export(session_store(person()), approval_store(person()), SLUG, lambda: next(problems))

    assert document.counts.unreadable >= 2
    assert "readable" in json.dumps(document.to_wire())


async def test_the_export_document_reads_a_store_the_host_passed_for_this_agent_only() -> None:
    sessions = MemorySessionStore()
    await sessions.append(SLUG, "s1", entry(data={"text": "mine"}))
    await sessions.append("other-agent", "s2", entry(data={"text": "not listed"}))

    document = await build_export(sessions, approval_store(person()), SLUG, lambda: 0)

    assert [s.agent for s in document.sessions] == [SLUG]
    assert "not listed" not in json.dumps(document.to_wire())


async def test_the_export_document_reads_the_persons_other_files_by_the_allowlist() -> None:
    seed_persons_files(USER)
    document = await build_export(
        session_store(person()),
        approval_store(person()),
        SLUG,
        lambda: 0,
        personal=ExportPerson(PrincipalIds("standalone", USER)),
    )
    text = json.dumps(document.to_wire())
    assert "quiet-skill" in text
    assert "s3cret" not in text


# -- the removal (TypeScript: "deletion (F2)"; .NET: the deletion cases) ------------------------------------------------------


async def test_deleting_removes_the_users_folder_only() -> None:
    await seed_chat(person(), SLUG, "s1", "mine")
    await seed_approval(person(), SLUG, "stamp")
    await seed_chat(person(), "other-agent", "s9", "also mine")
    await seed_chat(person("u-2"), SLUG, "s1", "somebody else's")
    keep_a_token()

    deletion = await delete_my_data(DataScope.ALL_APPS, user_id=USER, app_name=SLUG, slug=SLUG)

    assert not deletion.host_stores_left  # the SDK's own stores: nothing left anywhere
    assert deletion.folders_removed == 1
    assert not is_dir(person())
    assert is_file(os.path.join(person("u-2"), "sessions", SLUG, "s1.jsonl"))
    assert is_file(os.path.join(paths.data_root(), "tokens", "agent.bin"))  # the sign-in stays: never signs out
    assert await session_store(person()).list(SLUG) == []
    assert await approval_store(person()).list(SLUG) == []
    # the next start begins empty and works
    await seed_chat(person(), SLUG, "again", "new")
    assert len(await session_store(person()).list(SLUG)) == 1


async def test_deleting_takes_the_persons_own_skills_and_thinking_level_with_it() -> None:
    seed_persons_files(USER)
    seed_persons_files("u-2")

    await delete_my_data(DataScope.ALL_APPS, user_id=USER, app_name=SLUG, slug=SLUG)

    assert not is_dir(person())
    assert is_file(os.path.join(person("u-2"), "skills", "notes", "SKILL.md"))
    assert is_file(os.path.join(person("u-2"), "preferences", "reasoning.json"))


async def test_deleting_says_so_when_the_host_passed_its_own_store_and_leaves_it_to_the_host() -> None:
    logger = ListLogger()
    deletion = await delete_my_data(
        DataScope.ALL_APPS,
        user_id=USER,
        app_name=SLUG,
        slug=SLUG,
        host_session_store_left=True,
        host_approval_store_left=False,
        logger=logger,
    )
    assert (deletion.host_session_store_left, deletion.host_approval_store_left, deletion.host_stores_left) == (True, False, True)
    assert [e.event_id for e in logger.of(AgentLog.DATA_LEFT_IN_HOST_STORES.event_id)] == [2015]


async def test_deleting_does_not_empty_the_hosts_own_store() -> None:
    sessions = MemorySessionStore()
    await sessions.append(SLUG, "s1", entry())
    await delete_my_data(DataScope.ALL_APPS, user_id=USER, app_name=SLUG, slug=SLUG, host_session_store_left=True)
    assert len(await sessions.list(SLUG)) == 1


@pytest.mark.parametrize("scope", [DataScope.THIS_APP, DataScope.ALL_APPS])
async def test_deleting_takes_the_hosts_own_data_with_it_and_counts_it(scope: DataScope) -> None:
    await seed_chat(person(), SLUG, "s1", "mine")
    told: list[HostDataRemoval] = []
    scopes: list[DataScope] = []

    async def removal(r: HostDataRemoval) -> int:
        told.append(r)
        return 3

    async def by_scope(s: DataScope) -> int:
        scopes.append(s)
        return 5

    deletion = await delete_my_data(scope, user_id=USER, app_name=SLUG, slug=SLUG, host_removal=removal)
    assert [r.scope for r in told] == [scope]
    assert deletion.folders_removed >= 3
    plain = await delete_my_data(scope, user_id=USER, app_name=SLUG, slug=SLUG, host_data=by_scope)
    assert scopes == [scope]
    assert plain.folders_removed >= 5
    assert await delete_host_data(scope) == 0  # nothing without a host removal


async def test_a_host_removal_that_fails_never_keeps_the_sdks_data() -> None:
    await seed_chat(person(), SLUG, "s1", "mine")

    async def removal(_: HostDataRemoval) -> int:
        raise RuntimeError("the host's store is locked")

    with pytest.raises(RuntimeError, match="the host's store is locked"):
        await delete_my_data(DataScope.ALL_APPS, user_id=USER, app_name=SLUG, slug=SLUG, host_removal=removal)

    assert not is_dir(person())  # the SDK's data went first


async def test_a_before_removal_that_fails_removes_nothing() -> None:
    await seed_chat(person(), SLUG, "s1", "mine")

    async def before(_: HostDataRemoval) -> None:
        raise RuntimeError("the app could not stop")

    with pytest.raises(RuntimeError, match="the app could not stop"):
        await delete_my_data(DataScope.ALL_APPS, user_id=USER, app_name=SLUG, slug=SLUG, before_removal=before)
    assert is_dir(person())


async def test_the_other_identities_are_checked_before_anything_goes() -> None:
    await seed_chat(person(), SLUG, "s1", "mine")
    await seed_chat(person("u-2"), SLUG, "s1", "theirs")
    with pytest.raises(ValueError, match="not one this device lists now"):
        await delete_my_data(DataScope.ALL_APPS, [MyDataIdentity(folder="nobody")], user_id=USER, app_name=SLUG, slug=SLUG)
    assert is_dir(person())
    assert is_dir(person("u-2"))


async def test_without_a_principal_deleting_removes_the_shared_folders_only() -> None:
    root = paths.data_root()
    await session_store(root).append(SLUG, "s1", entry())
    await seed_approval(root, SLUG, "stamp")
    seed_reasoning(root, {SLUG: "low"})
    await seed_chat(person("u-2"), SLUG, "s1", "somebody else's")
    keep_a_token()

    await delete_my_data(DataScope.ALL_APPS, user_id=None, app_name=SLUG, slug=SLUG)

    assert not is_dir(os.path.join(root, "sessions"))
    assert not is_dir(os.path.join(root, "approvals"))
    assert not is_dir(os.path.join(root, "preferences"))
    assert is_file(os.path.join(person("u-2"), "sessions", SLUG, "s1.jsonl"))
    assert is_file(os.path.join(root, "tokens", "agent.bin"))


def test_deleting_never_goes_outside_the_data_root(tmp_path: Path) -> None:
    os.makedirs(os.path.join(paths.data_root(), "users"))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("x")

    for target in (
        str(outside),
        os.path.join(paths.data_root(), "..", "outside"),
        paths.data_root(),
        os.path.join(paths.data_root(), "users") + os.sep + ".." + os.sep + "..",
    ):
        with pytest.raises(ValueError, match="below the data root"):
            paths.delete_under_data(target)
    assert (outside / "keep.txt").exists()
    assert is_dir(os.path.join(paths.data_root(), "users"))
    assert paths.delete_under_data(os.path.join(paths.data_root(), "users", "nobody")) is False


async def test_a_user_id_with_path_parts_is_deleted_as_one_folder_below_users() -> None:
    await seed_chat(person("../.."), SLUG, "s1", "hostile")
    assert is_dir(os.path.join(paths.data_root(), "users", paths.user_segment("../..")))

    await delete_my_data(user_id="../..", app_name=SLUG, slug=SLUG)

    assert not is_dir(os.path.join(paths.data_root(), "users", paths.user_segment("../..")))
    assert is_dir(paths.data_root())


# -- what is reported ----------------------------------------------------------------------------------------------------------


def test_the_deletion_says_what_stayed() -> None:
    deletion = DataDeletion(2, True, False, DataScope.THIS_APP, other_apps=("Desktop agent",))
    assert deletion.host_stores_left
    assert deletion.shared_data_kept
    assert not DataDeletion(0, False, False).shared_data_kept


async def test_the_removal_logs_counts_and_the_kind_of_a_failure_only() -> None:
    await seed_chat(person(), SLUG, "s1", "mine")
    logger = ListLogger()
    await delete_my_data(DataScope.ALL_APPS, user_id=USER, app_name=SLUG, slug=SLUG, logger=logger)
    assert [e.event_id for e in logger.of(AgentLog.DATA_DELETED.event_id)] == [2007]
    assert [e.event_id for e in logger.of(AgentLog.LOG_FILES_REMOVED.event_id)] == [2092]
    assert (AgentLog.DATA_DELETED.event_name, AgentLog.LOG_FILES_REMOVED.event_name) == ("DataDeleted", "LogFilesRemoved")


def test_a_removal_that_cannot_finish_logs_the_kind_and_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    logger = ListLogger()

    def fail(*_: object, **__: object) -> tuple[int, int]:
        raise PermissionError("the secret path")

    monkeypatch.setattr(data_rights.person_folders_of, "remove_whole", fail)
    os.makedirs(person())
    with pytest.raises(PermissionError):
        delete_sdk_data(DataScope.ALL_APPS, user_id=USER, app_name=SLUG, slug=SLUG, logger=logger)
    (failed,) = logger.of(AgentLog.DATA_DELETION_FAILED.event_id)
    assert "the secret path" not in repr(failed)


def _call() -> AuditRecord:
    return AuditRecord(
        app="Word",
        agent=SLUG,
        chat="chat-1",
        turn="turn-1",
        tool="read_page",
        class_="read",
        source="host",
        decision=AuditDecisions.MODE,
        outcome=AuditOutcomes.RAN,
        arguments_sha256=arguments_sha256('{"page":1}'),
    )
