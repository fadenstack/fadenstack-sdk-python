"""My data per app: which apps use the person's data, what a removal of one app's data takes and leaves, and what an export of it
holds. TypeScript: `test/myDataScope.test.ts`. .NET: `MyDataScopeTests.cs`.

Adaptations: the TypeScript cases read and write IndexedDB databases; these read and write the person's folder, as the .NET cases
do. Where the .NET and TypeScript cases go through a whole agent (`DeleteMyDataAsync`, `ExportMyDataAsync`, `MyDataAppsAsync`),
these call what the agent calls: `delete_sdk_data`, `write_export`, `build_export`, `list_apps`, `plan_removal`. App A is "Word
add-in" with the agent `docs-assistant`; app B is "Desktop agent" with `desktop-assistant`; the person is `u-1`.

Not yet ported: everything that needs the agent itself (`FadenstackAgent`, `FakeGateway`): the default scope of `deleteMyData`
with an `AbortSignal`, the browser log case (the log is tested in `test_file_log.py`), the record an agent start writes (its
members and the app named by the agent when it is not described: only `try_record` is tested here), the agent's own reasoning and
retention picks (`delete_sdk_data` returns the plan for them), and the "governed person and the standalone principal" case of
`userStoreName` (the device keeps them in two folders: tested below on the folders).
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents.approval_store import FileApprovalStore, StoredApproval
from fadenstack.agents.data_rights import (
    ExportPerson,
    ExportScope,
    build_export,
    delete_my_data,
    delete_sdk_data,
    write_export,
)
from fadenstack.agents.my_data import (
    DataScope,
    FileAppRecords,
    MemoryAppRecords,
    MyDataApp,
    MyDataPlan,
    agents_with_data,
    app_display_name,
    app_name_of,
    chats,
    clean_display_names,
    exported_app_folders,
    list_apps,
    list_my_data_apps,
    path_of,
    plan_my_data,
    plan_removal,
    remove_app_data,
)
from fadenstack.agents.user_data import PrincipalIds
from fadenstack.client.storage import paths
from fadenstack.client.tools.tool_modes import ToolClass

from .my_data_support import (
    AT,
    ListLogger,
    approval_store,
    entry,
    folder_of,
    is_dir,
    is_file,
    read_json,
    seed_approval,
    seed_chat,
    seed_reasoning,
    seed_record,
    session_store,
    write,
)

APP_A = "Word add-in"
APP_B = "Desktop agent"
AGENT_A = "docs-assistant"
AGENT_B = "desktop-assistant"
USER = "u-1"

SHARED = ("preferences/web-search.json", "skills/notes/SKILL.md", "mcp/audit.jsonl", "keys/provenance-signing.key", "language")


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def person() -> str:
    return folder_of(USER)


def inside(*parts: str) -> str:
    return os.path.join(person(), *parts)


async def seed_a() -> None:
    """A's own data: a chat, an "Allow always" and its record."""
    await seed_chat(person(), AGENT_A, "a1", "A's chat")
    await seed_approval(person(), AGENT_A, "stamp")
    seed_record(person(), APP_A, AGENT_A)


async def seed_b(
    *, record: bool = True, approval: bool = True, agent: str = AGENT_B, record_agents: list[str] | None = None
) -> None:
    if record:
        for each in record_agents or [agent]:
            seed_record(person(), APP_B, each)
    await seed_chat(person(), agent, "b1", "B's chat")
    if approval:
        await seed_approval(person(), agent, "read_page")


def seed_shared() -> None:
    seed_reasoning(person(), {AGENT_A: "high", AGENT_B: "low"})
    write(person(), "preferences/web-search.json", '{"provider":"searxng"}')
    write(person(), "skills/notes/SKILL.md", "---\nname: notes\ndescription: Keeps notes.\n---\n")
    write(person(), "mcp/audit.jsonl", '{"event":"local_mcp.plain_http","state":"on"}')
    write(person(), "keys/provenance-signing.key", "a-key")
    write(person(), "provenance/records/r1.json", '{"id":"r1"}')
    write(person(), "language", "de")


def reasoning() -> dict[str, str]:
    with open(inside("preferences", "reasoning.json"), encoding="utf-8") as file:
        return json.load(file)  # type: ignore[no-any-return]


def remove(scope: DataScope = DataScope.THIS_APP, app: str = APP_A, slug: str = AGENT_A) -> tuple[int, MyDataPlan | None]:
    deletion, plan = delete_sdk_data(scope, user_id=USER, app_name=app, slug=slug)
    return deletion.folders_removed, plan


def unzip(data: io.BytesIO) -> dict[str, str]:
    data.seek(0)
    with zipfile.ZipFile(data) as archive:
        return {name: archive.read(name).decode("utf-8") for name in archive.namelist()}


async def export(scope: DataScope, app: str = APP_A, slug: str = AGENT_A) -> dict[str, str]:
    data = io.BytesIO()
    plan = plan_removal(person(), app, slug) if scope is DataScope.THIS_APP else None
    await write_export(
        data,
        session_store(person()),
        approval_store(person()),
        slug,
        person_folder=person(),
        scope=ExportScope(app, plan) if plan is not None else None,
    )
    return unzip(data)


# -- the removal ---------------------------------------------------------------------------------------------------------------


async def test_by_default_the_removal_takes_this_apps_data_and_leaves_the_other_apps_and_the_shared_data() -> None:
    await seed_a()
    await seed_b()
    seed_shared()

    deletion, plan = delete_sdk_data(DataScope.THIS_APP, user_id=USER, app_name=APP_A, slug=AGENT_A)

    assert (deletion.scope, deletion.other_apps, deletion.shared_data_kept, deletion.agents_kept) == (
        DataScope.THIS_APP,
        (APP_B,),
        True,
        (),
    )
    assert plan is not None
    assert plan.own_agents == (AGENT_A,)
    assert not is_dir(inside("sessions", AGENT_A))  # A's data is gone ...
    assert not is_file(inside("approvals", AGENT_A + ".json"))
    assert not is_file(path_of(person(), APP_A))
    assert list(reasoning()) == [AGENT_B]
    assert await session_store(person()).list(AGENT_A) == []
    assert is_file(inside("sessions", AGENT_B, "b1.jsonl"))  # ... and B's, and the shared data, stay
    assert is_file(inside("approvals", AGENT_B + ".json"))
    assert is_file(inside("approvals", FileApprovalStore.SEAL_KEY_NAME))  # B's approvals still need it
    assert is_file(path_of(person(), APP_B))
    assert all(is_file(inside(*f.split("/"))) for f in SHARED)


async def test_when_no_other_app_uses_the_data_this_apps_removal_takes_the_shared_data_and_the_folder() -> None:
    await seed_a()
    seed_shared()
    seed_reasoning(person(), {AGENT_A: "high"})

    deletion, _ = delete_sdk_data(DataScope.THIS_APP, user_id=USER, app_name=APP_A, slug=AGENT_A)

    assert deletion.other_apps == ()
    assert not deletion.shared_data_kept
    assert not is_dir(person())


async def test_the_last_app_removing_its_data_takes_the_shared_data_and_the_folder() -> None:
    await seed_a()
    await seed_b()
    seed_shared()
    remove()
    assert is_dir(inside("approvals"))
    seed_reasoning(person(), {AGENT_B: "low"})

    deletion, _ = delete_sdk_data(DataScope.THIS_APP, user_id=USER, app_name=APP_B, slug=AGENT_B)

    assert deletion.other_apps == ()
    assert not deletion.shared_data_kept
    assert not is_dir(person())


async def test_an_app_on_an_older_sdk_without_a_record_still_keeps_the_shared_data_and_is_listed_by_its_agent() -> None:
    await seed_a()
    await seed_b(record=False, agent="excel-assistant")
    seed_shared()
    seed_reasoning(person(), {AGENT_A: "high"})

    apps = list_apps(person(), APP_A, AGENT_A)
    deletion, _ = delete_sdk_data(DataScope.THIS_APP, user_id=USER, app_name=APP_A, slug=AGENT_A)

    (older,) = [a for a in apps if not a.is_this_app]
    assert (older.name, older.recorded) == ("excel-assistant", False)
    assert deletion.other_apps == ("excel-assistant",)
    assert is_file(inside("sessions", "excel-assistant", "b1.jsonl"))
    assert all(is_file(inside(*f.split("/"))) for f in SHARED)


async def test_an_app_whose_record_is_gone_is_inferred_from_the_agents_data_never_lost() -> None:
    await seed_a()
    await seed_b()
    assert await FileAppRecords(person()).remove(APP_B)

    deletion, _ = delete_sdk_data(DataScope.THIS_APP, user_id=USER, app_name=APP_A, slug=AGENT_A)

    assert deletion.other_apps == (AGENT_B,)  # named by its agent
    assert is_file(inside("sessions", AGENT_B, "b1.jsonl"))


async def test_an_agent_another_app_also_uses_keeps_its_data() -> None:
    await seed_a()
    await seed_b(record_agents=[AGENT_B, AGENT_A])  # B runs docs-assistant too

    deletion, _ = delete_sdk_data(DataScope.THIS_APP, user_id=USER, app_name=APP_A, slug=AGENT_A)

    assert deletion.agents_kept == (AGENT_A,)
    assert len(await session_store(person()).list(AGENT_A)) == 1
    assert is_file(inside("approvals", AGENT_A + ".json"))
    assert not is_file(path_of(person(), APP_A))  # A's record goes all the same


async def test_the_seal_key_goes_with_the_last_approvals() -> None:
    await seed_a()
    await seed_b(approval=False)  # B keeps chats, no "Allow always"

    remove()

    assert not is_file(inside("approvals", FileApprovalStore.SEAL_KEY_NAME))
    assert is_file(inside("sessions", AGENT_B, "b1.jsonl"))


async def test_remove_all_takes_every_apps_data_and_the_list_names_them_first() -> None:
    await seed_a()
    await seed_b()
    await seed_b(record=False, agent="excel-assistant", approval=False)
    seed_shared()

    apps = list_apps(person(), APP_A, AGENT_A)
    deletion, _ = delete_sdk_data(DataScope.ALL_APPS, user_id=USER, app_name=APP_A, slug=AGENT_A)

    assert [(a.name, a.is_this_app, a.recorded) for a in apps] == [
        (APP_A, True, True),
        (APP_B, False, True),
        ("excel-assistant", False, False),
    ]
    assert apps[0].agents == (AGENT_A,)
    assert deletion.scope is DataScope.ALL_APPS
    assert not is_dir(person())


async def test_the_default_scope_of_the_removal_is_this_apps() -> None:
    await seed_a()
    await seed_b()
    deletion = await delete_my_data(user_id=USER, app_name=APP_A, slug=AGENT_A)
    assert deletion.scope is DataScope.THIS_APP
    assert deletion.other_apps == (APP_B,)


async def test_this_apps_removal_reports_the_log_files_it_took_and_the_shared_data_stays() -> None:
    await seed_a()
    await seed_b()
    logger = ListLogger()

    deletion = await delete_my_data(DataScope.THIS_APP, user_id=USER, app_name=APP_A, slug=AGENT_A, logger=logger)

    assert deletion.shared_data_kept
    assert (deletion.log_files_removed, deletion.log_files_left) == (0, 0)  # no log was open for this app
    assert [e.event_id for e in logger.of(2007)] == [2007]  # DataDeleted
    assert [e.event_id for e in logger.of(2092)] == [2092]  # LogFilesRemoved


# -- the export ----------------------------------------------------------------------------------------------------------------


async def test_the_export_of_this_app_holds_exactly_what_its_removal_takes_and_says_what_stayed() -> None:
    await seed_a()
    await seed_b()
    seed_shared()

    files = await export(DataScope.THIS_APP)

    assert sorted(files) == [
        "README.txt",
        "approvals/docs-assistant.json",
        "apps/Word add-in.json",
        "preferences/reasoning.json",
        "sessions/docs-assistant/a1.json",
    ]
    assert list(json.loads(files["preferences/reasoning.json"])) == [AGENT_A]
    assert not any("B's chat" in text for text in files.values())
    assert "Scope: the data of Word add-in only" in files["README.txt"]
    assert APP_B in files["README.txt"]


async def test_the_export_of_all_apps_holds_every_apps_data_and_the_shared_data() -> None:
    await seed_a()
    await seed_b()
    seed_shared()

    files = await export(DataScope.ALL_APPS)

    for name in (
        "sessions/desktop-assistant/b1.json",
        "approvals/desktop-assistant.json",
        "apps/Desktop agent.json",
        "apps/Word add-in.json",
        "skills/notes/SKILL.md",
    ):
        assert name in files
    assert "Scope: all of your Fadenstack data on this device" in files["README.txt"]
    assert not any(name.startswith("keys/") for name in files)  # never a key


async def test_the_export_of_the_only_app_holds_all_of_it() -> None:
    await seed_a()
    seed_shared()
    seed_reasoning(person(), {AGENT_A: "high"})  # another agent's thinking level would make its app another app
    files = await export(DataScope.THIS_APP)
    assert "skills/notes/SKILL.md" in files
    assert "preferences/web-search.json" in files


async def test_the_export_document_of_this_app_holds_exactly_what_its_removal_takes() -> None:
    await seed_a()
    await seed_b()
    plan = plan_removal(person(), APP_A, AGENT_A)

    document = await build_export(
        session_store(person()),
        approval_store(person()),
        AGENT_A,
        lambda: 0,
        personal=ExportPerson(PrincipalIds("standalone", USER)),
        scope=ExportScope(APP_A, plan),
    )

    wire = document.to_wire()
    text = json.dumps(wire)
    assert "A's chat" in text
    assert "B's chat" not in text
    assert wire["otherApps"] == [APP_B]
    assert wire["app"] == APP_A
    assert wire["scope"] == "thisApp"


# -- from a server that names no user ------------------------------------------------------------------------------------------


async def test_from_a_server_that_names_no_user_this_apps_removal_takes_this_agents_data_and_leaves_the_rest() -> None:
    root = paths.data_root()
    await session_store(root).append(AGENT_A, "a1", entry())
    await session_store(root).append(AGENT_B, "b1", entry())
    await approval_store(root).add(AGENT_A, StoredApproval("stamp", ToolClass.WRITE, AT))
    seed_reasoning(root, {AGENT_A: "high", AGENT_B: "low"})
    write(root, "preferences/web-search.json", '{"provider":"searxng"}')

    deletion, plan = delete_sdk_data(DataScope.THIS_APP, user_id=None, app_name=APP_A, slug=AGENT_A)

    assert plan == MyDataPlan.no_user(AGENT_A)
    assert deletion.other_apps == ()
    assert not is_dir(os.path.join(root, "sessions", AGENT_A))
    assert is_file(os.path.join(root, "sessions", AGENT_B, "b1.jsonl"))
    assert not is_file(os.path.join(root, "approvals", AGENT_A + ".json"))
    assert list(read_json(os.path.join(root, "preferences", "reasoning.json"))) == [AGENT_B]
    assert is_file(os.path.join(root, "preferences", "web-search.json"))


async def test_from_a_server_that_names_no_user_the_export_holds_exactly_what_the_removal_takes() -> None:
    root = paths.data_root()
    await session_store(root).append(AGENT_A, "a1", entry(data={"text": "A's chat"}))
    await session_store(root).append(AGENT_B, "b1", entry(data={"text": "B's chat"}))
    shared = os.path.join(root, "preferences")
    seed_reasoning(root, {AGENT_A: "high", AGENT_B: "low"})
    data = io.BytesIO()

    await write_export(
        data,
        session_store(root),
        approval_store(root),
        AGENT_A,
        shared_preferences=shared,
        scope=ExportScope(APP_A, MyDataPlan.no_user(AGENT_A)),
    )

    files = unzip(data)
    assert any(name.startswith(f"sessions/{AGENT_A}/") for name in files)
    assert not any(name.startswith(f"sessions/{AGENT_B}/") for name in files)
    assert list(json.loads(files["preferences/reasoning.json"])) == [AGENT_A]


async def test_a_governed_persons_removal_leaves_the_standalone_principals_data() -> None:
    await seed_chat(folder_of("standalone"), AGENT_A, "own", "the own AI's chat")
    await seed_a()

    delete_sdk_data(DataScope.ALL_APPS, user_id=USER, app_name=APP_A, slug=AGENT_A)

    assert not is_dir(person())
    assert chats(folder_of("standalone"), [AGENT_A]) == 1
    delete_sdk_data(DataScope.ALL_APPS, user_id="standalone", app_name=APP_A, slug=AGENT_A)
    assert not is_dir(folder_of("standalone"))


# -- the lists and the plan ----------------------------------------------------------------------------------------------------


def test_the_plan_leaves_an_agent_another_app_uses_and_the_shared_data_while_another_app_is_there() -> None:
    apps = [
        MyDataApp(APP_A, (AGENT_A, "both"), None, True, True),
        MyDataApp(APP_B, (AGENT_B, "both"), None, False, True),
    ]
    plan = plan_my_data(apps)
    assert (plan.own_agents, plan.kept_agents, plan.shared_goes) == ((AGENT_A,), ("both",), False)
    assert plan_my_data(apps[:1]).shared_goes is True


def test_the_list_names_this_app_first_then_the_records_then_an_agent_with_data_that_no_record_names() -> None:
    listed = list_my_data_apps([], ["x-agent"], APP_A, AGENT_A)
    assert [(a.name, a.is_this_app, a.recorded) for a in listed] == [(APP_A, True, False), ("x-agent", False, False)]


async def test_the_memory_records_keep_the_apps_agents_and_forget_an_app() -> None:
    records = MemoryAppRecords()
    await records.record(APP_A, AGENT_A, AT)
    await records.record(APP_A, "second", AT)
    (record,) = await records.list()
    assert (record.app, record.agents) == (APP_A, (AGENT_A, "second"))
    assert await records.remove(APP_A)
    assert not await records.remove(APP_A)


async def test_the_record_names_the_app_and_its_agents_and_no_content() -> None:
    seed_record(person(), APP_A, AGENT_A, server="https://faden.test")
    record = read_json(path_of(person(), APP_A))
    assert record["app"] == APP_A
    assert record["agents"] == [AGENT_A]
    assert record["server"] == "https://faden.test/"
    assert sorted(record) == ["agents", "app", "firstSeen", "lastSeen", "server"]


def test_an_app_that_is_not_described_is_named_by_its_agent() -> None:
    assert app_name_of(None, AGENT_A) == AGENT_A
    assert app_name_of("  ", AGENT_A) == AGENT_A
    assert app_name_of(APP_A, AGENT_A) == APP_A


def test_an_apps_name_in_the_panels_languages_is_cleaned_and_falls_back_to_the_apps_name() -> None:
    assert clean_display_names({"en": " Docs ", "de": "  ", "xx": "no", "fr": 3}) == {"en": "Docs"}
    assert clean_display_names({}) is None
    assert app_display_name(APP_A, {"de": "Dokumente"}, "de") == "Dokumente"
    assert app_display_name(APP_A, {"de": "Dokumente"}, "fr") == APP_A
    assert app_display_name(APP_A, None, "de") == APP_A


async def test_an_app_folder_goes_with_its_apps_data_unless_another_app_names_it_too() -> None:
    await seed_a()
    seed_record(person(), APP_A, AGENT_A, folders=["notes", "shared-list"], exported=["notes"])
    seed_record(person(), APP_B, AGENT_B, folders=["shared-list"])
    write(person(), "notes/n.txt", "n")
    write(person(), "shared-list/l.txt", "l")

    plan = plan_removal(person(), APP_A, AGENT_A)
    assert (plan.own_folders, plan.kept_folders) == (("notes",), ("shared-list",))
    assert exported_app_folders(person(), None) == ["notes"]
    remove_app_data(person(), APP_A, plan)

    assert not is_dir(inside("notes"))
    assert is_dir(inside("shared-list"))
    assert AGENT_A not in agents_with_data(person())


async def test_a_damaged_record_still_names_its_app_by_its_file() -> None:
    write(person(), "apps/Broken app.json", "not json at all")
    apps = list_apps(person(), APP_A, AGENT_A)
    assert [a.name for a in apps] == [APP_A, "Broken app"]
