"""My data per app, through whole agents. TypeScript: `test/myDataScope.test.ts` (the cases that run a `FadenstackAgent` on the
`FakeGateway`; the cases that call `delete_sdk_data`, `write_export`, `list_apps` and `plan_removal` on their own are in
`test_my_data_scope.py`). .NET: `MyDataScopeTests.cs`. App A is "Word add-in" (agent `docs`), app B is "Desktop agent"
(agent `desktop-assistant`): two agents of one profile, one person.

Adaptations: the data is the person's folder `users/user-1/` (the TypeScript tests list IndexedDB databases); the export is a zip.
"an AbortSignal alone still works" has no counterpart: there is no signal argument (a call is cancelled by cancelling its task).

Not portable: "this app's removal takes the person's browser log too" (`useBrowserLog` is an IndexedDB log; the file log's removal
is in `test_file_log.py` and, through `delete_my_data`, in `test_my_data_scope.py`: "this app's removal reports the log files it
took and the shared data stays").
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approval_store import StoredApproval
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder, AppDescription
from fadenstack.agents.my_data import DataScope, MyDataOptions
from fadenstack.agents.reasoning import ReasoningLevel
from fadenstack.client.storage import paths
from fadenstack.client.tools.tool_modes import ToolClass, ToolMode
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeReply

from .agent_level_support import USERS, agent_for, kept_id
from .my_data_support import AT, PROTECTOR

APP_A = "Word add-in"
APP_B = "Desktop agent"
AGENT_A = "docs"
AGENT_B = "desktop-assistant"


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def gateway(*, principal: bool = True, agents: list[FakeAgent] | None = None) -> FakeGateway:
    return FakeGateway(
        users=USERS,
        principal=principal,
        model=lambda _request: FakeReply(text="Done."),
        agents=agents or [FakeAgent(slug=AGENT_A), FakeAgent(slug=AGENT_B), FakeAgent(slug="excel-assistant")],
    )


async def _approve(_request: ApprovalRequest) -> ApprovalDecision:
    return ApprovalDecision.approve_always()


async def app(gw: FakeGateway, slug: str, name: str | None) -> FadenstackAgent:
    def configure(builder: AgentBuilder) -> AgentBuilder:
        builder.use_approvals(_approve).use_secret_protector(PROTECTOR)
        return builder.describe_app(AppDescription(name=name)) if name else builder

    return await agent_for(gw, "anna@example.com", configure, agent=slug, memory_sessions=False)


async def seed_own(agent: FadenstackAgent, text: str) -> str:
    """An app's own data: a chat, an "Allow always", a thinking level."""
    session = await agent.start_session(ToolMode.ASK)
    await session.send(text)
    await agent.approval_store.add(agent.slug, StoredApproval("write_page", ToolClass.WRITE, AT))
    await agent.set_reasoning(ReasoningLevel.HIGH)
    return session.id


def person() -> str:
    return paths.user_folder(kept_id("user-1"))


def exists(*parts: str) -> bool:
    return os.path.exists(os.path.join(person(), *parts))


def record_of(name: str) -> dict[str, object]:
    with open(os.path.join(person(), "apps", f"{name}.json"), encoding="utf-8") as stream:
        return json.load(stream)  # type: ignore[no-any-return]


def folders(*parts: str) -> list[str]:
    return sorted(os.listdir(os.path.join(person(), *parts)))


async def export_of(agent: FadenstackAgent, scope: DataScope | None = None) -> dict[str, str]:
    data = io.BytesIO()
    await agent.export_my_data(data, MyDataOptions(scope=scope) if scope is not None else None)
    data.seek(0)
    with zipfile.ZipFile(data) as archive:
        return {name: archive.read(name).decode("utf-8") for name in archive.namelist()}


async def test_the_default_scope_is_this_apps() -> None:
    gw = gateway()
    a = await app(gw, AGENT_A, APP_A)
    b = await app(gw, AGENT_B, APP_B)
    await seed_own(a, "A's chat")
    await seed_own(b, "B's chat")

    exported = await export_of(a)
    assert sorted({n.split("/")[1] for n in exported if n.startswith("sessions/")}) == [AGENT_A]
    deletion = await a.delete_my_data()

    assert deletion.scope == DataScope.THIS_APP
    assert deletion.other_apps == (APP_B,)
    assert len(await b.list_sessions()) == 1


async def test_by_default_the_removal_takes_this_apps_data_and_leaves_the_other_app_and_the_shared_data() -> None:
    gw = gateway()
    a = await app(gw, AGENT_A, APP_A)
    b = await app(gw, AGENT_B, APP_B)
    mine = await seed_own(a, "A's chat")
    await seed_own(b, "B's chat")

    deletion = await a.delete_my_data()

    assert (deletion.scope, deletion.other_apps, deletion.shared_data_kept, deletion.agents_kept) == (
        DataScope.THIS_APP,
        (APP_B,),
        True,
        (),
    )
    assert await a.list_sessions() == []
    assert await a.list_approvals() == []
    assert [f for f in folders("sessions") if folders("sessions", f)] == [AGENT_B]  # this agent's folder holds no chat
    with open(os.path.join(person(), "preferences", "reasoning.json"), encoding="utf-8") as stream:  # noqa: ASYNC230
        assert list(json.load(stream)) == [AGENT_B]
    assert folders("apps") == [f"{APP_B}.json"]
    assert mine not in "".join((await export_of(a, DataScope.ALL_APPS)).values())
    assert len(await b.list_sessions()) == 1
    assert [x.tool for x in await b.list_approvals()] == ["write_page"]
    assert (await export_of(b))["README.txt"]


async def test_when_no_other_app_uses_the_data_this_apps_removal_takes_the_shared_data_and_everything() -> None:
    a = await app(gateway(), AGENT_A, APP_A)
    await seed_own(a, "A's chat")

    deletion = await a.delete_my_data(MyDataOptions(scope=DataScope.THIS_APP))

    assert (deletion.scope, deletion.other_apps, deletion.shared_data_kept, deletion.agents_kept) == (
        DataScope.THIS_APP,
        (),
        False,
        (),
    )
    assert not os.path.exists(person())  # noqa: ASYNC240


async def test_the_last_app_removing_its_data_takes_the_shared_data_and_the_rest() -> None:
    gw = gateway()
    a = await app(gw, AGENT_A, APP_A)
    b = await app(gw, AGENT_B, APP_B)
    await seed_own(a, "A's chat")
    await seed_own(b, "B's chat")

    await a.delete_my_data()
    assert os.path.exists(person())  # noqa: ASYNC240
    last = await b.delete_my_data()

    assert (last.other_apps, last.shared_data_kept) == ((), False)
    assert not os.path.exists(person())  # noqa: ASYNC240


async def test_an_app_on_an_older_sdk_without_a_record_still_keeps_the_shared_data_and_is_listed_by_its_agent() -> None:
    gw = gateway()
    a = await app(gw, AGENT_A, APP_A)
    older = await app(gw, "excel-assistant", None)
    await seed_own(a, "A's chat")
    await seed_own(older, "the older app's chat")
    os.remove(os.path.join(person(), "apps", "excel-assistant.json"))  # it never wrote one

    apps = await a.my_data_apps()
    deletion = await a.delete_my_data(MyDataOptions(scope=DataScope.THIS_APP))

    other = [x for x in apps if not x.is_this_app]
    assert [(x.name, x.recorded) for x in other] == [("excel-assistant", False)]
    assert deletion.other_apps == ("excel-assistant",)
    assert len(await older.list_sessions()) == 1
    assert exists("preferences")


async def test_an_app_whose_record_exists_but_whose_agent_is_not_named_is_inferred_from_the_agents_data_never_lost() -> None:
    gw = gateway()
    a = await app(gw, AGENT_A, APP_A)
    b = await app(gw, AGENT_B, APP_B)
    await seed_own(a, "A's chat")
    await seed_own(b, "B's chat")
    os.remove(os.path.join(person(), "apps", f"{APP_B}.json"))

    deletion = await a.delete_my_data()

    assert deletion.other_apps == (AGENT_B,)  # named by its agent
    assert len(await b.list_sessions()) == 1


async def test_an_agent_another_app_also_uses_keeps_its_data_when_this_apps_data_is_removed() -> None:
    gw = gateway()
    a = await app(gw, AGENT_A, APP_A)
    b = await app(gw, AGENT_B, APP_B)
    await seed_own(a, "A's chat")
    await seed_own(b, "B's chat")
    record = record_of(APP_B)
    agents = record["agents"]
    assert isinstance(agents, list)
    record["agents"] = [*agents, AGENT_A]  # B runs docs too
    with open(os.path.join(person(), "apps", f"{APP_B}.json"), "w", encoding="utf-8") as stream:  # noqa: ASYNC230
        json.dump(record, stream)

    deletion = await a.delete_my_data(MyDataOptions(scope=DataScope.THIS_APP))

    assert deletion.agents_kept == (AGENT_A,)
    assert len(await a.list_sessions()) == 1
    assert len(await a.list_approvals()) == 1
    assert folders("apps") == [f"{APP_B}.json"]  # A's record goes all the same

    again = await b.delete_my_data()  # neither removes that agent's chats while the other's record lists it
    assert again.other_apps == ()
    assert not os.path.exists(person())  # noqa: ASYNC240


async def test_the_record_names_the_app_and_its_agents_and_holds_no_content() -> None:
    a = await app(gateway(), AGENT_A, APP_A)
    await a.start()

    record = record_of(APP_A)

    assert record["app"] == APP_A
    assert record["agents"] == [AGENT_A]
    assert sorted(record) == ["agents", "app", "firstSeen", "gateway", "lastSeen", "server"]  # the server: addresses only


async def test_an_app_that_is_not_described_is_named_by_its_agent() -> None:
    a = await app(gateway(), AGENT_A, None)
    first = (await a.my_data_apps())[0]
    assert (first.name, first.is_this_app, first.recorded) == (AGENT_A, True, True)


async def test_an_app_that_is_not_described_shows_its_agents_name_not_its_id_here_and_in_the_other_apps_lists() -> None:
    gw = gateway(agents=[FakeAgent(slug=AGENT_A, name="Desktop assistant"), FakeAgent(slug=AGENT_B)])
    a = await app(gw, AGENT_A, None)
    await a.start()
    names = dict.fromkeys(("en", "de", "fr", "es", "zh-Hans"), "Desktop assistant")
    first = (await a.my_data_apps())[0]
    assert first.name == AGENT_A
    assert dict(first.display_names or {}) == names
    stored = record_of(AGENT_A).get("displayNames")
    assert isinstance(stored, dict)
    assert stored == names  # so another app's panel shows it too
    b = await app(gw, AGENT_B, APP_B)
    [listed] = [x for x in await b.my_data_apps() if x.name == AGENT_A]
    assert dict(listed.display_names or {}) == names


async def test_from_a_gateway_that_names_no_user_this_apps_removal_takes_this_agents_data_and_leaves_the_other_agent() -> None:
    gw = gateway(principal=False, agents=[FakeAgent(slug=AGENT_A), FakeAgent(slug=AGENT_B)])
    a = await app(gw, AGENT_A, APP_A)
    b = await app(gw, AGENT_B, APP_B)
    await seed_own(a, "A's chat")
    await seed_own(b, "B's chat")

    deletion = await a.delete_my_data(MyDataOptions(scope=DataScope.THIS_APP))

    assert deletion.scope == DataScope.THIS_APP
    assert await a.list_sessions() == []
    assert len(await b.list_sessions()) == 1
    assert [x.tool for x in await b.list_approvals()] == ["write_page"]


async def test_what_modules_keep_in_memory_is_forgotten_after_the_removal_and_one_that_fails_stops_none() -> None:
    # `AgentBuilder.add_my_data_removal` (0.3.4): the provenance module drops the marking rules it holds for the person.
    told: list[tuple[str, DataScope, bool]] = []

    def failing(_scope: DataScope) -> None:
        raise RuntimeError("a module that fails")

    async def watching(scope: DataScope) -> None:
        told.append(("async", scope, exists("apps")))

    def configure(builder: AgentBuilder) -> AgentBuilder:
        builder.use_approvals(_approve).use_secret_protector(PROTECTOR)
        builder.add_my_data_removal(failing)
        builder.add_my_data_removal(watching)
        return builder.add_my_data_removal(lambda scope: told.append(("plain", scope, exists("apps"))))

    gw = gateway()
    agent = await agent_for(gw, "anna@example.com", configure, agent=AGENT_A, memory_sessions=False)
    await seed_own(agent, "A's chat")

    await agent.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))

    # each ran once, in order, after the person's data was gone
    assert told == [("async", DataScope.ALL_APPS, False), ("plain", DataScope.ALL_APPS, False)]
