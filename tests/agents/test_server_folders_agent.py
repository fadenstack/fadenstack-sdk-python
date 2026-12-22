"""Two servers that give the same user id, through whole agents: each keeps its own chats, its own "Allow always" and its own
folder, and an earlier folder is kept, left or set aside as its app records say. .NET: `ServerFolderTests.cs`. TypeScript:
`serverStores.test.ts`. The storage rules alone are in `tests/client/test_server_folders.py`."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder, AppDescription
from fadenstack.agents.my_data import DataScope, MyDataOptions
from fadenstack.client import FadenstackClient
from fadenstack.client.auth.tokens import login_with_password
from fadenstack.client.storage import paths, person_folders
from fadenstack.client.storage.servers import server_key
from fadenstack.client.tools.tool_modes import ToolMode
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeModelRequest, FakeReply, last_tool_results

from .agent_level_support import USERS, agent_for, kept_id
from .helpers import PAGE_CONTRACT, Pages
from .my_data_support import PROTECTOR

A = "https://a.example"
B = "https://b.example"
API = "https://api.a.example"
"""Server A's API address, which one app sets and another does not."""


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    person_folders.reset_for_tests()
    with paths.use_root_for_tests(tmp_path / "root"):
        yield
    person_folders.reset_for_tests()


def _model(request: FakeModelRequest) -> FakeReply:
    if last_tool_results(request):
        return FakeReply(text="Done.")
    return FakeReply(tool_calls=[{"id": "c-1", "name": "write_page", "arguments": {"page": 8, "text": "x"}}])


def gateway(server: str) -> FakeGateway:
    return FakeGateway(
        server_url=server,
        users=USERS,  # anna is user-1 on both
        principal=True,
        model=_model,
        agents=[FakeAgent(slug="docs", contract=list(PAGE_CONTRACT))],
    )


async def agent_of(
    server: str, asked: list[str] | None = None, api: str | None = None, app: str | None = None
) -> FadenstackAgent:
    pages = Pages()

    async def always(request: ApprovalRequest) -> ApprovalDecision:
        if asked is not None:
            asked.append(request.tool_name)
        return ApprovalDecision.approve_always()

    def configured(builder: AgentBuilder) -> AgentBuilder:
        built = builder.add_tools(pages.read, pages.write, pages.delete).use_approvals(always).use_secret_protector(PROTECTOR)
        return built if app is None else built.describe_app(AppDescription(name=app))

    fake = gateway(server)
    if api is None:
        agent: FadenstackAgent = await agent_for(fake, "anna@example.com", configured, memory_sessions=False)
    else:
        client, tokens = FadenstackClient.for_agent(server_url=server, api_url=api, agent="docs", transport=fake.transport)
        token = await login_with_password(api_url=server, email="anna@example.com", password="secret", transport=fake.transport)
        await tokens.sign_in(token, "Test device")
        agent = configured(FadenstackAgent.create_builder().use_client(client)).build()
    await agent.start()
    return agent


async def chat(agent: FadenstackAgent) -> None:
    await (await agent.start_session(ToolMode.ASK)).send("The merger closes on Friday.")


def users(*parts: str) -> str:
    return os.path.join(paths.data_root(), "users", *parts)


NO_RECORD = "no record"


def as_an_earlier_sdk_left_it(server: str | None, *others: str) -> None:
    """Turns server A's folder of Anna into the folder an app on 0.3.4 kept (`users/user-1`), its app record naming `server`
    (none for None, no record at all for `NO_RECORD`), plus a record per other server. A new process start follows."""
    os.rename(users(f"s.{server_key(A)}.user-1"), users("user-1"))
    os.remove(users("user-1", person_folders.OWNER_RECORD_NAME))  # 0.3.4 kept none
    apps = Path(users("user-1"), "apps")
    for record in apps.glob("*.json"):
        if server == NO_RECORD:
            record.unlink()
            continue
        data = json.loads(record.read_text(encoding="utf-8"))
        data.pop("gateway", None)  # an SDK before 0.3.4 wrote none
        if server is None:
            data.pop("server", None)
        else:
            data["server"] = server
        record.write_text(json.dumps(data), encoding="utf-8")
    for i, other in enumerate(others):
        (apps / f"other-{i}.json").write_text(json.dumps({"app": f"other-{i}", "agents": ["docs"], "server": other}), "utf-8")
    person_folders.reset_for_tests()


async def test_two_servers_that_give_the_same_user_id_keep_their_chats_and_approvals_apart() -> None:
    first = await agent_of(A)
    await chat(first)
    assert first.profile.principal is not None
    assert first.profile.principal.user_id == kept_id("user-1", A)
    await first.dispose()

    asked: list[str] = []
    second = await agent_of(B, asked)
    assert await second.list_sessions() == []  # A's chat is not listed, so it cannot be continued or sent to B
    assert await second.list_approvals() == []
    await chat(second)
    assert asked == ["write_page"]  # A's "Allow always" does not count on B: the person is asked
    await second.dispose()

    assert os.path.isdir(users(f"s.{server_key(A)}.user-1"))  # noqa: ASYNC240
    assert os.path.isdir(users(f"s.{server_key(B)}.user-1"))  # noqa: ASYNC240
    again = await agent_of(A)
    assert len(await again.list_sessions()) == 1
    assert [a.tool for a in await again.list_approvals()] == ["write_page"]
    await again.dispose()


async def test_an_earlier_folder_this_servers_apps_alone_recorded_stays_in_place_with_its_chats() -> None:
    first = await agent_of(A)
    await chat(first)
    await first.dispose()
    as_an_earlier_sdk_left_it(A + "/")

    again = await agent_of(A)
    assert again.profile.principal is not None
    assert paths.user_folder(again.profile.principal.user_id) == users("user-1")
    assert len(await again.list_sessions()) == 1
    assert not again.earlier_data_set_aside
    await again.dispose()


async def test_an_earlier_folder_another_server_recorded_stays_theirs() -> None:
    first = await agent_of(A)
    await chat(first)
    await first.dispose()
    as_an_earlier_sdk_left_it(A)

    other = await agent_of(B)
    assert await other.list_sessions() == []
    assert not other.earlier_data_set_aside
    assert os.path.isdir(users("user-1", "sessions"))  # noqa: ASYNC240
    # Its records were read before this app wrote its own, which went to its own folder.
    assert [r["server"] for r in records("user-1")] == [A]
    assert [r["server"] for r in records(f"s.{server_key(B)}.user-1")] == [B + "/"]
    await other.dispose()


@pytest.mark.parametrize(
    ("record", "others"),
    [(NO_RECORD, ()), (None, ()), (A, (B,))],
    ids=["no record", "no server recorded", "this server and another"],
)
async def test_an_earlier_folder_not_this_servers_alone_is_set_aside_offered_and_told(
    record: str | None, others: tuple[str, ...]
) -> None:
    first = await agent_of(A)
    await chat(first)
    await first.dispose()
    as_an_earlier_sdk_left_it(record, *others)

    again = await agent_of(A)
    assert await again.list_sessions() == []
    assert again.earlier_data_set_aside
    [aside] = [i for i in await again.my_data_identities(DataScope.ALL_APPS) if i.set_aside]
    assert aside.folder.startswith("aside.")
    assert aside.folder.endswith(".user-1")
    assert not os.path.isdir(users("user-1"))  # noqa: ASYNC240
    await again.dispose()


async def test_earlier_data_of_another_server_address_is_flagged_named_by_its_address_and_acknowledged() -> None:
    first = await agent_of(B)
    await chat(first)
    await first.dispose()
    person_folders.reset_for_tests()

    agent = await agent_of(A)
    assert agent.earlier_data_other_address
    assert not agent.earlier_data_set_aside
    [theirs] = [i for i in await agent.my_data_identities(DataScope.ALL_APPS) if not i.is_own_ai]
    assert theirs.server == B + "/"  # as the records keep it: the address the app connects to
    assert not theirs.set_aside
    assert not theirs.shares_sign_in_with_current
    agent.acknowledge_earlier_data_other_address()
    assert not agent.earlier_data_other_address
    agent.acknowledge_earlier_data_other_address()  # gone already: no error
    assert os.path.isdir(users(f"s.{server_key(B)}.user-1", "sessions"))  # noqa: ASYNC240
    await agent.dispose()

    person_folders.reset_for_tests()
    again = await agent_of(A)
    assert not again.earlier_data_other_address
    await again.dispose()


async def test_each_app_tells_of_data_for_another_address_until_its_own_ok_and_none_once_it_was_removed() -> None:
    first = await agent_of(B)
    await chat(first)
    await first.dispose()
    person_folders.reset_for_tests()
    agent = await agent_of(A)
    assert agent.earlier_data_other_address
    agent.acknowledge_earlier_data_other_address()
    await agent.dispose()

    person_folders.reset_for_tests()
    other = await agent_of(A, app="Other app")  # another app of the same person: its own notice
    assert other.earlier_data_other_address
    await other.dispose()

    person_folders.reset_for_tests()
    on_b = await agent_of(B)  # the person signs in at the earlier address again and removes all of it there
    await on_b.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))
    await on_b.dispose()

    person_folders.reset_for_tests()
    again = await agent_of(A, app="Other app")
    assert not again.earlier_data_other_address  # what it would tell of is gone, though this app never said OK
    await again.dispose()


async def test_an_earlier_folder_another_server_recorded_is_flagged_for_this_one() -> None:
    first = await agent_of(A)
    await chat(first)
    await first.dispose()
    as_an_earlier_sdk_left_it(A)

    other = await agent_of(B)
    assert other.earlier_data_other_address
    await other.dispose()


async def test_nobody_signed_in_has_no_other_server_flag() -> None:
    agent = await agent_of(A)
    assert not agent.earlier_data_other_address
    await agent.dispose()


def records(folder: str) -> list[dict[str, object]]:
    apps = Path(users(folder, "apps"))
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(apps.glob("*.json"))] if apps.is_dir() else []


async def test_an_earlier_folder_without_a_record_is_set_aside_before_this_app_records_itself() -> None:
    """The earlier folder's records are read before this app writes its own: otherwise its new record would be the one record,
    and the folder would be kept as this server's."""
    first = await agent_of(A)
    await chat(first)
    await first.dispose()
    as_an_earlier_sdk_left_it(NO_RECORD)

    again = await agent_of(A)
    assert again.earlier_data_set_aside
    [aside] = [n for n in os.listdir(users()) if n.startswith("aside.")]
    assert records(aside) == []
    assert [r["server"] for r in records(f"s.{server_key(A)}.user-1")] == [A + "/"]
    await again.dispose()


async def test_the_key_comes_from_the_server_address_whatever_api_address_an_app_sets() -> None:
    plain = await agent_of(A)
    assert plain.profile.principal is not None
    await plain.dispose()
    person_folders.reset_for_tests()

    with_api = await agent_of(A, api=API)
    assert with_api.profile.principal is not None
    assert with_api.profile.principal.user_id == plain.profile.principal.user_id == kept_id("user-1", A)
    await with_api.dispose()


async def test_once_an_app_with_an_api_address_recorded_the_gateway_an_app_without_one_keeps_the_folder_too() -> None:
    # IT set an API address for one app and none for another on the same server. The first app's earlier record names only the
    # API address; its first 0.3.4 start adds the gateway, and the second app then knows the record is its server's.
    first = await agent_of(A)
    await chat(first)
    await first.dispose()
    as_an_earlier_sdk_left_it(API + "/", A)

    with_api = await agent_of(A, api=API)
    assert with_api.profile.principal is not None
    assert paths.user_folder(with_api.profile.principal.user_id) == users("user-1")
    await with_api.dispose()
    records = [json.loads(p.read_text(encoding="utf-8")) for p in Path(users("user-1"), "apps").glob("*.json")]  # noqa: ASYNC240
    assert {"server": API + "/", "gateway": A + "/"} in [{k: r.get(k) for k in ("server", "gateway")} for r in records]
    person_folders.reset_for_tests()  # the second app is another process: it does not know the API address

    without = await agent_of(A)

    assert without.profile.principal is not None
    assert paths.user_folder(without.profile.principal.user_id) == users("user-1")
    assert [n for n in os.listdir(users()) if n.startswith("aside.")] == []
    assert not without.earlier_data_set_aside
    assert len(await without.list_sessions()) == 1
    await without.dispose()


async def test_an_earlier_folder_whose_records_name_the_api_address_and_the_server_address_stays_in_place() -> None:
    first = await agent_of(A)
    await chat(first)
    await first.dispose()
    as_an_earlier_sdk_left_it(API + "/", A)

    again = await agent_of(A, api=API)
    assert again.profile.principal is not None
    assert paths.user_folder(again.profile.principal.user_id) == users("user-1")
    assert len(await again.list_sessions()) == 1
    assert not again.earlier_data_set_aside
    await again.dispose()
