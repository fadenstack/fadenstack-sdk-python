"""The agent as a whole: start and the profile's refresh, the off-switch, the tools it composes, the person's choices, sessions,
approvals, the person's data, the stop, and dispose. TypeScript: `test/agent.test.ts` and the agent cases of
`test/session.test.ts`, on the fake gateway. .NET: `FadenstackAgentTests`.

Adaptations: the stores are .NET's files in a temporary folder (`paths.use_root_for_tests`), so the "my data" cases read and
delete real folders; TypeScript's IndexedDB export document is not here (the export is the ZIP). The device agent registry is not
part of the stop (neither SDK's `stop_all` uses it, see the module docstring of `agent.py`): "across processes" is two agents of
this process, stopped together by `FadenstackAgent.stop_all_agents`.
"""

from __future__ import annotations

import asyncio
import io
import os
import zipfile
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from fadenstack.agents.agent import PROFILE_MAX_AGE, FadenstackAgent
from fadenstack.agents.approval_store import MemoryApprovalStore, StoredApproval
from fadenstack.agents.audit import MemoryAuditLog
from fadenstack.agents.backend import AgentConnection
from fadenstack.agents.builder import UNDESCRIBED_APP_NAME, AppDescription
from fadenstack.agents.chat_retention import ChatRetentionChoice, ChatRetentionControl
from fadenstack.agents.grants import GrantPlace
from fadenstack.agents.log import AgentLog
from fadenstack.agents.my_data import DataScope, MyDataOptions
from fadenstack.agents.reasoning import MemoryReasoningStore, ReasoningLevel
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.agents.stages import AgentContext
from fadenstack.agents.stop_all import StopAllResult
from fadenstack.agents.tools import AgentTool, define_tool
from fadenstack.client import ToolClass, ToolMode
from fadenstack.client.logging import LogDefinition, LogEvent
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeContractEntry
from fadenstack.testing.fake_grants import FakeGrantsOptions

from .agent_support import AgentRig, make_agent
from .grant_support import OFFERED
from .my_data_support import AT, seed_chat
from .session_support import read_tool

MIN = timedelta(minutes=1)
REPORT = GrantPlace.document("C:" + chr(92) + "Docs" + chr(92) + "report.docx")


@pytest.fixture(autouse=True)
def root(tmp_path: Path) -> Iterator[str]:
    """Every case keeps its stores in a folder of its own."""
    with paths.use_root_for_tests(tmp_path / "root"):
        yield str(tmp_path / "root")


def tool(name: str, tool_class: ToolClass = ToolClass.READ) -> AgentTool:
    return define_tool(name=name, tool_class=tool_class, run=lambda _arguments, _context: "ok")


class Source:
    """A tool source with a fixed list of tools; `changing` makes it announce changes."""

    def __init__(self, *names: str) -> None:
        self.names = list(names)
        self.asked = 0
        self.disposed = False
        self.listeners: list[Callable[[], None]] = []

    async def get_tools(self, context: AgentContext) -> Sequence[AgentTool]:
        self.asked += 1
        return [tool(n) for n in self.names]

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)

    def change(self, *names: str) -> None:
        self.names = list(names)
        for listener in list(self.listeners):
            listener()

    def dispose(self) -> None:
        self.disposed = True


def logged(rig: AgentRig, event: LogDefinition) -> list[LogEvent]:
    return rig.logger.of(event.event_id)


# --- start and the profile -------------------------------------------------------------------------------------------


async def test_the_profile_and_the_context_are_there_only_after_start() -> None:
    rig = await make_agent()
    assert rig.agent.is_started is False
    with pytest.raises(RuntimeError, match=r"Call start\(\) first\."):
        _ = rig.agent.profile
    with pytest.raises(RuntimeError, match=r"Call start\(\) first\."):
        _ = rig.agent.context
    with pytest.raises(RuntimeError, match=r"Call start\(\) first\."):
        _ = rig.agent.session_store
    await rig.agent.start()
    assert rig.agent.is_started
    assert rig.agent.profile.slug == "docs"
    assert rig.agent.connection == AgentConnection.GOVERNED
    assert len(logged(rig, AgentLog.PROFILE_LOADED)) == 1
    await rig.agent.start()  # again: nothing is read twice
    assert len(logged(rig, AgentLog.PROFILE_LOADED)) == 1


async def test_two_starts_at_once_read_the_profile_once() -> None:
    rig = await make_agent()
    await asyncio.gather(rig.agent.start(), rig.agent.start())
    assert len(logged(rig, AgentLog.PROFILE_LOADED)) == 1


async def test_a_cancelled_start_leaves_the_agent_able_to_start_again() -> None:
    rig = await make_agent()
    task = asyncio.create_task(rig.agent.start())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await rig.agent.start()
    assert rig.agent.is_started


async def test_restart_reads_the_profile_again() -> None:
    rig = await make_agent()
    await rig.agent.start()
    await rig.agent.restart()
    assert len(logged(rig, AgentLog.PROFILE_LOADED)) == 2


async def test_the_profile_is_read_again_when_a_session_starts_after_its_age() -> None:
    rig = await make_agent()
    now = datetime(2026, 12, 6, 9, 0, 0, tzinfo=UTC)
    rig.agent.clock = lambda: now
    await rig.agent.start()
    await rig.agent.start_session()
    assert rig.agent.default_tool_mode == ToolMode.ASK
    rig.gateway.update_agent("docs", default_level="auto")
    now += PROFILE_MAX_AGE - timedelta(seconds=1)
    await rig.agent.start_session()
    assert rig.agent.default_tool_mode == ToolMode.ASK  # too young: not read
    now += timedelta(seconds=2)
    await rig.agent.start_session()
    assert rig.agent.default_tool_mode == ToolMode.AUTO


async def test_a_profile_that_cannot_be_read_again_keeps_the_one_held() -> None:
    rig = await make_agent()
    now = datetime(2026, 12, 6, 9, 0, 0, tzinfo=UTC)
    rig.agent.clock = lambda: now
    await rig.agent.start()
    now += PROFILE_MAX_AGE + timedelta(seconds=1)
    rig.gateway.revoke()
    await rig.agent.refresh_profile()
    assert rig.agent.profile.slug == "docs"
    assert len(logged(rig, AgentLog.PROFILE_REREAD_FAILED)) == 1


async def test_an_agent_without_a_user_still_starts() -> None:
    gateway = FakeGateway(agents=[FakeAgent(slug="docs")])
    rig = await make_agent(gateway=gateway)
    await rig.agent.start()
    assert rig.agent.profile.principal is None
    assert isinstance(await rig.agent.list_sessions(), list)


# --- turned off ------------------------------------------------------------------------------------------------------


async def test_an_agent_the_organisation_turned_off_starts_and_says_so() -> None:
    gateway = FakeGateway(agents=[FakeAgent(slug="docs")], principal=True)
    gateway.turn_off()
    rig = await make_agent(gateway=gateway)
    changes: list[bool] = []
    rig.agent.on_turned_off_change(lambda: changes.append(rig.agent.turned_off))
    await rig.agent.start()
    assert rig.agent.turned_off
    assert changes == [True]
    assert len(logged(rig, AgentLog.AGENT_TURNED_OFF)) == 1


async def test_check_again_turns_the_agent_back_on_and_the_listeners_hear_it() -> None:
    gateway = FakeGateway(agents=[FakeAgent(slug="docs")], principal=True)
    gateway.turn_off()
    rig = await make_agent(gateway=gateway)
    await rig.agent.start()
    changes: list[bool] = []
    stop = rig.agent.on_turned_off_change(lambda: changes.append(rig.agent.turned_off))
    assert await rig.agent.check_again() is True  # still off
    gateway.turn_on()
    assert await rig.agent.check_again() is False
    assert changes == [False]
    stop()
    rig.agent.mark_turned_off()
    assert changes == [False]  # nobody listens any more


async def test_a_listener_that_fails_never_breaks_the_switch() -> None:
    rig = await make_agent()
    await rig.agent.start()

    def broken() -> None:
        raise RuntimeError("no")

    rig.agent.on_turned_off_change(broken)
    rig.agent.mark_turned_off()
    assert rig.agent.turned_off


async def test_an_agent_that_is_off_reads_its_profile_only_when_asked_to() -> None:
    rig = await make_agent()
    now = datetime(2026, 12, 6, 9, 0, 0, tzinfo=UTC)
    rig.agent.clock = lambda: now
    await rig.agent.start()
    rig.agent.mark_turned_off()
    now += PROFILE_MAX_AGE * 2
    before = len(rig.gateway.requests)
    await rig.agent.refresh_profile()
    assert len(rig.gateway.requests) == before


# --- tools -----------------------------------------------------------------------------------------------------------


async def test_host_tools_come_first_then_each_source_in_order() -> None:
    first, second = Source("from_a", "shared"), Source("from_b", "shared_two")
    rig = await make_agent(tools=[tool("mine")], sources=[first, second])
    await rig.agent.start()
    assert [t.name for t in rig.agent.tools] == ["mine", "from_a", "shared", "from_b", "shared_two"]
    assert rig.agent.find("from_a") is not None
    assert rig.agent.find("nothing") is None


async def test_a_name_taken_twice_keeps_the_first_and_is_logged() -> None:
    rig = await make_agent(tools=[tool("mine")], sources=[Source("mine", "other"), Source("other")])
    await rig.agent.start()
    assert [t.name for t in rig.agent.tools] == ["mine", "other"]
    assert len(logged(rig, AgentLog.TOOL_NAME_TAKEN)) == 2


async def test_a_reserved_name_from_an_app_source_is_left_out() -> None:
    rig = await make_agent(sources=[Source("read_result", "fine")])
    await rig.agent.start()
    assert [t.name for t in rig.agent.tools] == ["fine"]
    assert len(logged(rig, AgentLog.TOOL_NAME_RESERVED)) == 1


async def test_read_result_is_offered_only_for_a_known_window() -> None:
    plain = await make_agent()
    await plain.agent.start()
    assert plain.agent.reads_back is False
    assert all(t.name != "read_result" for t in plain.agent.tools)
    windowed = await make_agent(agent=FakeAgent(slug="docs", context_length=8192))
    await windowed.agent.start()
    assert windowed.agent.reads_back is True
    assert any(t.name == "read_result" for t in windowed.agent.tools)


async def test_a_host_tool_outside_the_contract_is_dropped() -> None:
    contract = [{"name": "listed", "risk": "read"}]
    rig = await make_agent(agent=FakeAgent(slug="docs", contract=contract), tools=[tool("listed"), tool("unlisted")])  # type: ignore[list-item]
    await rig.agent.start()
    assert [t.name for t in rig.agent.tools] == ["listed"]
    assert len(logged(rig, AgentLog.TOOL_DROPPED)) == 1


async def test_offer_follows_the_mode() -> None:
    contract: list[FakeContractEntry] = [{"name": "reads", "risk": "read"}, {"name": "writes", "risk": "write"}]
    rig = await make_agent(
        agent=FakeAgent(slug="docs", contract=contract), tools=[tool("reads"), tool("writes", ToolClass.WRITE)]
    )
    await rig.agent.start()
    assert {d.name for d in rig.agent.offer(ToolMode.OFF)} == set()
    assert {d.name for d in rig.agent.offer(ToolMode.READ_ONLY)} == {"reads"}
    assert {d.name for d in rig.agent.offer(ToolMode.AUTO)} == {"reads", "writes"}


async def test_a_picture_tool_is_offered_only_while_the_server_offers_pictures() -> None:
    picture = define_tool(name="paint", tool_class=ToolClass.WRITE, makes_pictures=True, run=lambda _a, _c: "")
    rig = await make_agent(agent=FakeAgent(slug="docs", images=True), tools=[picture])
    await rig.agent.start()
    assert rig.agent.images_available
    assert [d.name for d in rig.agent.offer(ToolMode.AUTO)] == ["paint"]
    assert rig.agent.find("paint") is not None
    rig.agent.mark_images_refused()
    assert not rig.agent.images_available
    assert rig.agent.offer(ToolMode.AUTO) == []
    assert rig.agent.find("paint") is None
    assert rig.agent.is_refused_picture_tool("paint")
    assert not rig.agent.is_refused_picture_tool("other")


async def test_a_source_that_changes_is_asked_again_and_a_gone_tool_is_remembered() -> None:
    source = Source("a", "b")
    rig = await make_agent(sources=[source])
    await rig.agent.start()
    source.change("b", "c")
    await rig.agent.refresh_tools()
    assert [t.name for t in rig.agent.tools] == ["b", "c"]
    assert rig.agent.is_gone("a")
    assert not rig.agent.is_gone("b")
    assert len(logged(rig, AgentLog.TOOLS_REFRESHED)) == 1
    await rig.agent.refresh_tools()  # nothing changed
    assert source.asked == 2
    source.change("a", "b", "c")
    await rig.agent.refresh_tools()
    assert not rig.agent.is_gone("a")


async def test_a_source_that_fails_on_refresh_keeps_its_tools() -> None:
    source = Source("a")
    rig = await make_agent(sources=[source])
    await rig.agent.start()

    async def failing(context: AgentContext) -> Sequence[AgentTool]:
        raise RuntimeError("down")

    source.get_tools = failing  # type: ignore[method-assign]
    source.change("a")
    await rig.agent.refresh_tools()
    assert [t.name for t in rig.agent.tools] == ["a"]
    assert len(logged(rig, AgentLog.TOOLS_REFRESH_FAILED)) == 1


async def test_a_cancelled_refresh_does_not_forget_what_the_source_announced() -> None:
    source = Source("a")
    rig = await make_agent(sources=[source])
    await rig.agent.start()
    gate = asyncio.Event()

    async def slow(context: AgentContext) -> Sequence[AgentTool]:
        await gate.wait()
        return [tool("z")]

    source.get_tools = slow  # type: ignore[method-assign]
    source.change("a")
    task = asyncio.create_task(rig.agent.refresh_tools())
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.set()
    await rig.agent.refresh_tools()
    assert [t.name for t in rig.agent.tools] == ["z"]


# --- reasoning and retention -----------------------------------------------------------------------------------------


async def test_the_reasoning_pick_is_kept_per_person_and_lowered_to_a_maximum_set_later() -> None:
    rig = await make_agent(agent=FakeAgent(slug="docs", ui={"reasoning": {"max": "high"}}))
    await rig.agent.start()
    assert rig.agent.reasoning == ReasoningLevel.AUTO
    assert rig.agent.reasoning_choice is None
    assert await rig.agent.set_reasoning(ReasoningLevel.HIGH) == ReasoningLevel.HIGH
    again = await make_agent(gateway=rig.gateway)
    await again.agent.start()
    assert again.agent.reasoning_choice == ReasoningLevel.HIGH
    rig.gateway.update_agent("docs", ui={"reasoning": {"max": "medium"}})
    await rig.agent.refresh_profile(True)
    assert rig.agent.reasoning_choice == ReasoningLevel.HIGH  # kept
    assert rig.agent.reasoning == ReasoningLevel.MEDIUM  # lowered
    await rig.agent.set_reasoning(None)
    assert rig.agent.reasoning_choice is None


async def test_a_host_store_for_the_reasoning_pick_is_the_one_used() -> None:
    store = MemoryReasoningStore()
    rig = await make_agent(reasoning_store=store)
    await rig.agent.set_reasoning(ReasoningLevel.LOW)
    assert await store.get("docs") == ReasoningLevel.LOW


async def test_a_level_the_agent_does_not_offer_is_ignored() -> None:
    rig = await make_agent(agent=FakeAgent(slug="docs", ui={"reasoning": {"max": "medium"}}))
    await rig.agent.start()
    assert await rig.agent.set_reasoning(ReasoningLevel.HIGH) == ReasoningLevel.AUTO
    assert rig.agent.reasoning_choice is None


async def test_the_chat_retention_is_the_organisations_when_governed() -> None:
    rig = await make_agent()
    await rig.agent.start()
    state = rig.agent.chat_retention
    assert state.control == ChatRetentionControl.ORGANISATION
    assert state.can_change is False
    again = await rig.agent.set_chat_retention(ChatRetentionChoice(auto_delete=False, max_age_days=30, max_sessions=10))
    assert again == rig.agent.chat_retention


async def test_a_retention_choice_out_of_bounds_is_a_bad_value() -> None:
    rig = await make_agent()
    with pytest.raises(ValueError, match=r"days"):
        await rig.agent.set_chat_retention(ChatRetentionChoice(auto_delete=True, max_age_days=0, max_sessions=10))


# --- sessions and approvals ------------------------------------------------------------------------------------------


async def test_a_session_starts_is_listed_opens_and_is_deleted() -> None:
    rig = await make_agent()
    session = await rig.agent.start_session()
    assert session.id
    listed = await rig.agent.list_sessions()
    assert [s.id for s in listed] == [session.id]
    opened = await rig.agent.open_session(session.id)
    assert opened.id == session.id
    await rig.agent.delete_session(session.id)
    assert await rig.agent.list_sessions() == []
    with pytest.raises(KeyError, match="No session") as missing:
        await rig.agent.open_session(session.id)
    assert str(missing.value) == f"No session '{session.id}' for '{rig.agent.slug}' on this device."  # not quoted


async def test_the_sessions_are_files_in_the_persons_folder_when_the_protector_encrypts() -> None:
    rig = await make_agent()
    await rig.agent.start_session()
    folder = paths.user_folder(rig.agent.profile.principal.user_id)  # type: ignore[union-attr]
    assert await asyncio.to_thread(os.path.isdir, os.path.join(folder, "sessions"))


async def test_without_a_key_store_the_transcripts_stay_in_memory_and_the_log_says_so() -> None:
    class NoKeys:
        encrypts = False

        def protect(self, data: bytes) -> bytes:
            return data

        def unprotect(self, data: bytes) -> bytes:
            return data

    rig = await make_agent(secret_protector=NoKeys())
    await rig.agent.start()
    assert isinstance(rig.agent.session_store, MemorySessionStore)
    assert len(logged(rig, AgentLog.TRANSCRIPTS_NOT_KEPT)) == 1


async def test_the_hosts_own_stores_are_used_as_they_are() -> None:
    sessions, approvals, audit = MemorySessionStore(), MemoryApprovalStore(), MemoryAuditLog()
    rig = await make_agent(sessions=sessions, approval_store=approvals, audit_log=audit)
    assert rig.agent.session_store is sessions
    assert rig.agent.approval_store is approvals
    assert rig.agent.audit is audit
    assert await rig.agent.list_sessions() == []  # no start needed for the host's own


async def test_what_was_allowed_always_is_listed_and_forgotten() -> None:
    rig = await make_agent()
    await rig.agent.start()
    store = rig.agent.approval_store
    await store.add("docs", StoredApproval(tool="send", tool_class=ToolClass.WRITE, approved_at=AT))
    await store.add("docs", StoredApproval(tool="move", tool_class=ToolClass.WRITE, approved_at=AT))
    assert {a.tool for a in await rig.agent.list_approvals()} == {"send", "move"}
    await rig.agent.reset_approvals("send")
    assert {a.tool for a in await rig.agent.list_approvals()} == {"move"}
    await rig.agent.reset_approvals()
    assert await rig.agent.list_approvals() == []


async def test_the_record_of_tool_calls_verifies_and_exports() -> None:
    rig = await make_agent()
    verification = await rig.agent.verify_audit()
    assert verification.intact
    assert rig.agent.audit_retention_days == 180
    assert rig.agent.sends_arguments_hash is False or rig.agent.sends_arguments_hash is True
    text = await rig.agent.export_audit("csv")  # type: ignore[arg-type]
    assert isinstance(text, str)


# --- the person's data -----------------------------------------------------------------------------------------------


async def test_my_data_is_exported_as_a_zip_and_deleted() -> None:
    rig = await make_agent()
    session = await rig.agent.start_session()
    buffer = io.BytesIO()
    counts = await rig.agent.export_my_data(buffer, MyDataOptions(scope=DataScope.THIS_APP))
    assert counts.sessions == 1
    with zipfile.ZipFile(io.BytesIO(buffer.getvalue())) as archive:
        assert archive.namelist()
    apps = await rig.agent.my_data_apps()
    assert apps[0].name == rig.agent.app_name
    folder = paths.user_folder(rig.agent.profile.principal.user_id)  # type: ignore[union-attr]
    assert await asyncio.to_thread(os.path.isdir, folder)
    deletion = await rig.agent.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))
    assert deletion.folders_removed >= 1
    assert deletion.host_session_store_left is False
    assert not await asyncio.to_thread(os.path.exists, folder)
    assert session.id


async def test_a_removal_of_all_forgets_the_picks_the_agent_held() -> None:
    rig = await make_agent()
    await rig.agent.set_reasoning(ReasoningLevel.LOW)
    await rig.agent.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))
    assert rig.agent.reasoning_choice is None


async def test_a_removal_says_which_stores_the_host_keeps() -> None:
    rig = await make_agent(sessions=MemorySessionStore(), approval_store=MemoryApprovalStore())
    deletion = await rig.agent.delete_my_data()
    assert deletion.host_session_store_left
    assert deletion.host_approval_store_left


async def test_the_app_is_named_by_what_the_host_described_else_by_the_slug() -> None:
    rig = await make_agent()
    assert rig.agent.app_name == "Test app"
    assert rig.agent.app is not None
    plain = await make_agent(app=AppDescription(name=UNDESCRIBED_APP_NAME))
    assert plain.agent.app is None
    assert plain.agent.app_name == "docs"


async def test_the_apps_that_use_the_data_include_one_recorded_at_start() -> None:
    rig = await make_agent()
    await rig.agent.start()
    folder = paths.user_folder(rig.agent.profile.principal.user_id)  # type: ignore[union-attr]
    await seed_chat(folder, "other-agent")
    names = [a.name for a in await rig.agent.my_data_apps()]
    assert names[0] == "Test app"
    identities = await rig.agent.my_data_identities(DataScope.ALL_APPS)
    assert isinstance(identities, list)


# --- the stop --------------------------------------------------------------------------------------------------------


async def test_a_stop_with_nothing_running_ends_nothing() -> None:
    rig = await make_agent()
    await rig.agent.start()
    assert await rig.agent.stop_all() == StopAllResult(0, 0, 0, 0)


async def test_a_stop_ends_the_grants_here_and_tells_the_server() -> None:
    rig = await make_agent(grants=True)
    await rig.agent.start()
    await rig.agent.grants.refresh()
    grant = await rig.agent.grants.grant_work([REPORT], 30 * MIN, "c-1")
    assert rig.agent.grants.find(grant.id) is not None
    result = await rig.agent.stop_all()
    assert result.grants_ended == 1
    assert result.grants_not_told == 0
    assert rig.agent.grants.live == []
    assert len(logged(rig, AgentLog.STOPPED_EVERYTHING)) == 1


async def test_a_stop_counts_the_grants_a_slow_server_was_not_told_of() -> None:
    rig = await make_agent(grants=True)
    await rig.agent.start()
    await rig.agent.grants.refresh()
    await rig.agent.grants.grant_work([REPORT], 30 * MIN, "c-1")
    rig.agent.stop_server_wait = timedelta(milliseconds=50)

    async def never(grant_id: str) -> object:
        await asyncio.Event().wait()
        return None

    rig.agent.grants.revoke = never  # type: ignore[method-assign]
    result = await rig.agent.stop_all()
    assert result.grants_ended == 1
    assert result.grants_not_told == 1


async def test_two_agents_stop_together_and_the_results_add_up() -> None:
    gateway = FakeGateway(
        agents=[FakeAgent(slug="docs", max_level="bypass")],
        grants=FakeGrantsOptions(approvals=OFFERED),
        principal=True,
    )
    one = await make_agent(slug="docs", gateway=gateway, grants=True)
    two = await make_agent(slug="docs", gateway=gateway, grants=True)  # a second app of the same agent
    for rig in (one, two):
        await rig.agent.start()
        await rig.agent.grants.refresh()
        await rig.agent.grants.grant_work([REPORT], 30 * MIN, "c-1")
    total = await FadenstackAgent.stop_all_agents([one.agent, two.agent, one.agent])
    assert total.grants_ended == 4  # each copy holds both grants of the one person and agent
    assert one.agent.grants.live == []
    assert two.agent.grants.live == []


async def test_a_stop_is_not_cut_by_a_cancel_of_the_caller() -> None:
    rig = await make_agent(grants=True)
    await rig.agent.start()
    await rig.agent.grants.refresh()
    await rig.agent.grants.grant_work([REPORT], 30 * MIN, "c-1")
    task = asyncio.create_task(rig.agent.stop_all())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert rig.agent.grants.live == []
    assert len(logged(rig, AgentLog.STOPPED_EVERYTHING)) == 1


async def test_turning_the_agent_off_ends_the_grants_without_asking_the_server() -> None:
    rig = await make_agent(grants=True)
    await rig.agent.start()
    await rig.agent.grants.refresh()
    await rig.agent.grants.grant_work([REPORT], 30 * MIN, "c-1")
    rig.agent.mark_turned_off()
    assert rig.agent.grants.live == []


# --- dispose ---------------------------------------------------------------------------------------------------------


async def test_dispose_lets_go_of_the_sources_and_stops_listening() -> None:
    source = Source("a")
    rig = await make_agent(sources=[source])
    await rig.agent.start()
    assert len(source.listeners) == 1
    await rig.agent.dispose()
    assert source.disposed
    assert source.listeners == []


async def test_the_manifest_is_reported_by_a_task_dispose_waits_for() -> None:
    rig = await make_agent(report=True, tools=[tool("mine")])
    await rig.agent.start()
    await rig.agent.dispose()
    assert rig.gateway.manifests
    assert [t["name"] for t in rig.gateway.manifests[-1].manifest["tools"]] == ["mine"]  # type: ignore[index]


async def test_the_surface_names_what_the_agent_was_built_with() -> None:
    rig = await make_agent(read_tool_names=None) if False else await make_agent()
    assert rig.agent.slug == "docs"
    assert rig.agent.server_client is not None
    assert rig.agent.client is rig.agent.server_client
    assert rig.agent.endpoint_url is None
    assert rig.agent.endpoint_dialect_name is None
    assert rig.agent.endpoint_watermark is None
    assert rig.agent.browser_log is None
    assert rig.agent.bypass_offered is False
    assert rig.agent.step_up_handler is None
    assert read_tool("x", lambda _a, _c: "").name == "x"
