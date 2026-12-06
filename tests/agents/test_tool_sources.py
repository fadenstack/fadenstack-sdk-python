"""Tool sources that change between turns, and tools on request, through a whole agent (.NET `ChangingToolSourceTests`,
`LocalMcpOnRequestTests`). TypeScript: `test/toolSources.test.ts`. The tools on request and their search are also tested on
their own in `test_tool_search.py`, without an agent.

Adaptations: a bad tool name raises `ValueError` here where TypeScript throws `TypeError` (PORTING.md section 5); the SDK's own
source is marked by the class attribute `fadenstack_core_tool_source` (TypeScript: the package-internal symbol
`CORE_TOOL_SOURCE`); "the agent stops listening" is the source's count of listeners; the model's scripted replies are
`FakeReply`s.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.stages import AgentContext, is_changing_tool_source
from fadenstack.agents.tool_search import OnRequestTools, OnRequestToolsOptions
from fadenstack.agents.tools import RESERVED_TOOL_NAMES, AgentTool, ToolCallContext, define_tool
from fadenstack.client import ToolClass, ToolMode
from fadenstack.client.models import AgentProfile
from fadenstack.client.resources.agent import HOST_TOOL_DISPATCH_FEATURE, HostToolCheck, HostToolDecision
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent
from fadenstack.testing.fake_gateway import FakeModelRequest, FakeReply

from .helpers import Setup, setup
from .my_data_support import ListLogger


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Any:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def tool(name: str, description: str = "A test tool.") -> AgentTool:
    own = define_tool(name=name, description=description, tool_class=ToolClass.READ, run=lambda _a, _c: f"{name} ran")
    return dataclasses.replace(own, source="mcp")


class Source:
    """A source whose tools the test sets; every ask is counted."""

    def __init__(self, *names: str) -> None:
        self.asked = 0
        self.fails = False
        self._tools = [tool(n) for n in names]
        self._listeners: list[Callable[[], None]] = []

    async def get_tools(self, context: AgentContext) -> Sequence[AgentTool]:
        self.asked += 1
        if self.fails and self.asked > 1:
            raise RuntimeError("the source is down")
        return self._tools

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return remove

    def set(self, *names: str) -> None:
        self._tools = [tool(n) for n in names]
        self.raise_()

    @property
    def listening(self) -> int:
        return len(self._listeners)

    def raise_(self) -> None:
        for listener in list(self._listeners):
            listener()


class Fixed:
    """A plain source: no change event."""

    def __init__(self, own: AgentTool) -> None:
        self._tool = own

    async def get_tools(self, context: AgentContext) -> Sequence[AgentTool]:
        return [self._tool]


def script(*replies: FakeReply) -> dict[str, Any]:
    queue = list(replies)

    def model(_request: FakeModelRequest) -> FakeReply:
        return queue.pop(0) if queue else FakeReply(text="Done.")

    return {"model": model}


def call(name: str, args: dict[str, object] | None = None) -> FakeReply:
    return FakeReply(tool_calls=[{"id": f"c-{name}", "name": name, "arguments": args or {}}])


# The gateway holds back tools outside a non-empty contract (local tools need the agent's permission): an agent with no
# contract, for the sources' own tools; the page tools of `setup` are left out of what the model is shown.
OPEN: dict[str, Any] = {"agents": [FakeAgent(slug="docs", contract=[])]}
PAGE = {"read_page", "write_page", "delete_page"}


def approve(_request: ApprovalRequest) -> ApprovalDecision:
    return ApprovalDecision(approved=True)


async def boot(options: dict[str, Any], *sources: object) -> Setup:
    def configure(builder: AgentBuilder) -> AgentBuilder:
        for source in sources:
            builder.add_tool_source(source)  # type: ignore[arg-type]
        return builder

    return await setup({**({} if "agents" in options else OPEN), **options}, approve, configure)


def tool_names(s: Setup, request: int) -> list[str]:
    return [t.name for t in s.gateway.model_calls[request].tools if t.name not in PAGE]


def last_result(s: Setup, request: int) -> str:
    return [m for m in s.gateway.model_calls[request].messages if m["role"] == "tool"][-1]["content"]


def agent_tool_names(s: Setup) -> list[str]:
    return [t.name for t in s.agent.tools if t.name not in PAGE]


# -- a tool source that changes ----------------------------------------------------------------------------------


def test_is_changing_tool_source_tells_a_source_with_a_change_event() -> None:
    assert is_changing_tool_source(Source()) is True

    class Plain:
        async def get_tools(self, context: object) -> list[AgentTool]:
            return []

    assert is_changing_tool_source(Plain()) is False


async def test_shows_in_the_second_turns_tools_not_before_the_next_turn_starts() -> None:
    source = Source("alpha")
    s = await boot(script(FakeReply(text="One."), FakeReply(text="Two.")), source)
    try:
        session = await s.agent.start_session()
        await session.send("first")
        source.set("alpha", "beta")
        assert agent_tool_names(s) == ["alpha"]
        await session.send("second")
        assert tool_names(s, 0) == ["alpha"]
        assert tool_names(s, 1) == ["alpha", "beta"]
        assert agent_tool_names(s) == ["alpha", "beta"]
        assert source.asked == 2  # once at start, once after the change
    finally:
        await s.agent.dispose()


async def test_is_not_asked_again_while_it_says_nothing() -> None:
    source = Source("alpha")
    s = await boot({}, source)
    try:
        session = await s.agent.start_session()
        for text in ["a", "b", "c"]:
            await session.send(text)
        assert source.asked == 1
    finally:
        await s.agent.dispose()


async def test_changed_inside_a_turn_waits_for_the_next_turn() -> None:
    source = Source("alpha")

    def run_flip(_args: dict[str, object], _context: ToolCallContext) -> str:
        source.set("alpha", "beta")
        return "changed"

    flip = dataclasses.replace(define_tool(name="flip", tool_class=ToolClass.READ, run=run_flip), source="mcp")
    s = await boot(script(call("flip"), FakeReply(text="Done."), FakeReply(text="Next.")), source, Fixed(flip))
    try:
        session = await s.agent.start_session()
        await session.send("flip it")
        await session.send("again")
        assert tool_names(s, 0) == ["alpha", "flip"]
        assert tool_names(s, 1) == ["alpha", "flip"]  # the same turn, after the change: unchanged
        assert tool_names(s, 2) == ["alpha", "beta", "flip"]
    finally:
        await s.agent.dispose()


async def test_a_tool_that_went_away_is_refused_as_no_longer_available() -> None:
    source = Source("alpha", "beta")
    s = await boot(script(FakeReply(text="One."), call("beta"), FakeReply(text="Gone.")), source)
    try:
        session = await s.agent.start_session()
        await session.send("first")
        source.set("alpha")
        await session.send("second")
        assert last_result(s, 2) == "beta is no longer available."
    finally:
        await s.agent.dispose()


async def test_a_name_that_was_never_offered_is_still_unknown() -> None:
    s = await boot(script(call("made_up"), FakeReply(text="No.")), Source("alpha"))
    try:
        await (await s.agent.start_session()).send("go")
        assert last_result(s, 1) == "Tool 'made_up' does not exist here."
    finally:
        await s.agent.dispose()


async def test_a_source_that_fails_when_asked_again_keeps_its_tools() -> None:
    source = Source("alpha")
    source.fails = True
    s = await boot({}, source)
    try:
        session = await s.agent.start_session()
        await session.send("first")
        source.raise_()
        await session.send("second")
        assert tool_names(s, 1) == ["alpha"]
    finally:
        await s.agent.dispose()


async def test_many_changes_settle_on_the_newest_list_and_the_agent_stops_listening_when_disposed() -> None:
    source = Source("alpha")
    s = await boot({}, source)
    session = await s.agent.start_session()
    await session.send("first")
    for _ in range(200):
        source.raise_()
    source.set("alpha", "beta", "gamma")
    await asyncio.gather(*(asyncio.to_thread(source.raise_) for _ in range(20)))
    await session.send("second")
    assert tool_names(s, 1) == ["alpha", "beta", "gamma"]
    assert source.listening == 1
    await s.agent.dispose()
    assert source.listening == 0  # the agent stopped listening


async def test_a_host_tool_still_wins_over_a_source_tool_of_the_same_name() -> None:
    s = await boot({}, Source("read_page"))
    try:
        await s.agent.start()
        found = next(t for t in s.agent.tools if t.name == "read_page")
        assert found.source == "host"
    finally:
        await s.agent.dispose()


# -- tools on request --------------------------------------------------------------------------------------------

NAMES = ["search_issues", "create_issue", "get_file", "list_branches", "merge_pull_request"]


def github(ran: list[str] | None = None) -> list[AgentTool]:
    log = ran if ran is not None else []

    def search(args: dict[str, object], _context: ToolCallContext) -> str:
        log.append(f"search {args.get('query') or ''}")
        return "3 issues"

    def create(_args: dict[str, object], _context: ToolCallContext) -> str:
        log.append("create")
        return "created #7"

    return [
        define_tool(
            name="search_issues", description="Searches the issues of a repository.", tool_class=ToolClass.READ, run=search
        ),
        define_tool(
            name="create_issue", description="Creates a new issue in a repository.", tool_class=ToolClass.WRITE, run=create
        ),
        define_tool(
            name="get_file",
            description="Reads a file from a repository.",
            tool_class=ToolClass.READ,
            run=lambda _a, _c: "contents",
        ),
        define_tool(
            name="list_branches",
            description="Lists the branches of a repository.",
            tool_class=ToolClass.READ,
            run=lambda _a, _c: "main, dev",
        ),
        define_tool(
            name="merge_pull_request",
            description="Merges a pull request.",
            tool_class=ToolClass.DESTRUCTIVE,
            run=lambda _a, _c: "merged",
        ),
    ]


def contract_for(tools: Sequence[str], risk: str = "read") -> list[dict[str, str]]:
    return [{"name": name, "risk": risk} for name in tools]


def class_of(name: str) -> str:
    return "write" if name == "create_issue" else "destructive" if name == "merge_pull_request" else "read"


def on_request_options(model: Any = None, extra: Sequence[str] = ()) -> dict[str, Any]:
    contract = [{"name": name, "risk": class_of(name)} for name in [*NAMES, "find_tool", *extra]]
    options: dict[str, Any] = {"agents": [FakeAgent(slug="docs", contract=contract)]}  # type: ignore[typeddict-item,list-item]
    if model is not None:
        options["model"] = model
    return options


async def test_offers_no_on_request_tool_before_find_tool_and_find_tool_carries_the_index_in_the_same_bytes_every_turn() -> None:
    source = OnRequestTools(github(), OnRequestToolsOptions(index=["github: Works with repositories, issues and pull requests."]))
    s = await boot(on_request_options(None), source)
    try:
        session = await s.agent.start_session(ToolMode.AUTO)
        await session.send("Hello")
        await session.send("Hello again")

        def find(i: int) -> Any:
            return next(t for t in s.gateway.model_calls[i].tools if t.name == "find_tool")

        assert tool_names(s, 0) == ["find_tool"]
        description = find(0).description
        assert description.startswith("Finds tools that are switched off")
        assert description.endswith("Tools on request:\ngithub: Works with repositories, issues and pull requests.")
        assert find(0).parameters.required == ["query"]
        assert repr(find(1)) == repr(find(0))  # the model's cache holds
        assert next(t for t in s.agent.tools if t.name == "find_tool").tool_class == ToolClass.READ
    finally:
        await s.agent.dispose()


async def test_a_search_switches_on_the_best_matches_and_the_next_step_carries_their_schemas() -> None:
    ran: list[str] = []
    model = script(call("find_tool", {"query": "issues"}), call("search_issues", {"query": "bug"}), FakeReply(text="Found."))[
        "model"
    ]
    s = await boot(on_request_options(model), OnRequestTools(github(ran)))
    try:
        session = await s.agent.start_session(ToolMode.AUTO)
        await session.send("find the bug")
        assert tool_names(s, 0) == ["find_tool"]
        assert {"find_tool", "search_issues", "create_issue"} <= set(tool_names(s, 1))
        assert "merge_pull_request" not in tool_names(s, 1)
        result = last_result(s, 1)
        assert result.startswith("Switched on 2 tools for this conversation. Call them with their parameters.\n")
        assert "\nsearch_issues: Searches the issues" in result
        assert ran == ["search bug"]
    finally:
        await s.agent.dispose()


async def test_a_search_switches_on_five_at_most_and_says_when_nothing_matches() -> None:
    many = [
        define_tool(
            name=f"repo_tool_{i}", description="Works on a repository.", tool_class=ToolClass.READ, run=lambda _a, _c: "ok"
        )
        for i in range(8)
    ]
    options = {
        "agents": [FakeAgent(slug="docs", contract=contract_for(["find_tool", *(t.name for t in many)]))],  # type: ignore[list-item]
        **script(call("find_tool", {"query": "repository"}), call("find_tool", {"query": "zebra"}), FakeReply(text="Done.")),
    }
    s = await boot(options, OnRequestTools(many))
    try:
        await (await s.agent.start_session(ToolMode.AUTO)).send("go")
        assert len(tool_names(s, 1)) == 1 + 5
        assert last_result(s, 2) == "No tool matched that search. Try other words."
    finally:
        await s.agent.dispose()


async def test_a_tool_called_by_name_is_switched_on_not_run_and_not_asked_about() -> None:
    ran: list[str] = []
    asked: list[ApprovalRequest] = []

    def answer(request: ApprovalRequest) -> ApprovalDecision:
        asked.append(request)
        return ApprovalDecision(approved=True)

    model = script(call("create_issue"), call("create_issue"), FakeReply(text="Done."))["model"]
    s = await setup(on_request_options(model), answer, lambda b: b.add_tool_source(OnRequestTools(github(ran))))
    try:
        session = await s.agent.start_session(ToolMode.ASK)
        await session.send("make an issue")
        assert last_result(s, 1) == "create_issue is now switched on. Call it again with its parameters."
        assert ran == ["create"]  # the second call ran it, after the person was asked once
        assert [r.tool_name for r in asked] == ["create_issue"]
    finally:
        await s.agent.dispose()


async def test_what_is_switched_on_belongs_to_one_conversation() -> None:
    model = script(call("find_tool", {"query": "branches"}), FakeReply(text="Found."), FakeReply(text="Other."))["model"]
    s = await boot(on_request_options(model), OnRequestTools(github()))
    try:
        a = await s.agent.start_session(ToolMode.AUTO)
        await a.send("branches")
        assert "list_branches" in tool_names(s, 1)
        b = await s.agent.start_session(ToolMode.AUTO)
        await b.send("something else")
        assert tool_names(s, 2) == ["find_tool"]
    finally:
        await s.agent.dispose()


async def test_at_most_ten_are_in_scope_and_a_new_pick_pushes_out_the_least_recently_used() -> None:
    twelve = [
        define_tool(
            name=f"tool_{i:02d}", description=f"Does job {chr(97 + i)}alpha.", tool_class=ToolClass.READ, run=lambda _a, _c: "ok"
        )
        for i in range(12)
    ]
    queries = [call("find_tool", {"query": f"{chr(97 + i)}alpha"}) for i in range(12)]
    options = {
        "agents": [FakeAgent(slug="docs", contract=contract_for(["find_tool", *(t.name for t in twelve)]))],  # type: ignore[list-item]
        **script(*queries, FakeReply(text="Done.")),
    }
    s = await boot(options, OnRequestTools(twelve))
    try:
        await (await s.agent.start_session(ToolMode.AUTO)).send("go")
        last = tool_names(s, 12)
        assert "find_tool" in last
        assert len([n for n in last if n.startswith("tool_")]) == 10
        assert "tool_00" not in last  # the first pick is the least recently used
        assert "tool_11" in last
    finally:
        await s.agent.dispose()


async def test_a_read_only_turn_gets_find_tool_but_no_tool_the_contract_does_not_vouch_for_as_a_read() -> None:
    model = script(call("find_tool", {"query": "issues"}), FakeReply(text="Done."))["model"]
    s = await boot(on_request_options(model), OnRequestTools(github()))
    try:
        await (await s.agent.start_session(ToolMode.READ_ONLY)).send("go")
        assert tool_names(s, 0) == ["find_tool"]
        assert tool_names(s, 1) == ["find_tool", "search_issues"]  # create_issue is a write: hidden in read-only
    finally:
        await s.agent.dispose()


async def test_a_tool_whose_definition_changed_must_be_found_again() -> None:
    source = OnRequestTools(github())
    model = script(
        call("find_tool", {"query": "branches"}), FakeReply(text="Found."), call("list_branches"), FakeReply(text="Again.")
    )["model"]
    s = await boot(on_request_options(model), source)
    try:
        session = await s.agent.start_session(ToolMode.AUTO)
        await session.send("branches")
        source.set(github())  # the same names, new definitions
        await session.send("list them")
        assert tool_names(s, 2) == ["find_tool"]  # not offered until found again
        assert last_result(s, 3) == "list_branches is now switched on. Call it again with its parameters."
    finally:
        await s.agent.dispose()


async def test_a_new_tool_the_host_adds_can_be_found_at_the_next_turn() -> None:
    source = OnRequestTools(github()[:1])
    model = script(FakeReply(text="One."), call("find_tool", {"query": "branches"}), FakeReply(text="Found."))["model"]
    s = await boot(on_request_options(model), source)
    try:
        session = await s.agent.start_session(ToolMode.AUTO)
        await session.send("first")
        source.set(github())
        await session.send("branches please")
        assert "list_branches" in tool_names(s, 2)
    finally:
        await s.agent.dispose()


async def test_the_app_manifest_reports_the_tools_on_request_and_find_tool_so_the_server_can_learn_of_them() -> None:
    s = await boot({}, OnRequestTools(github()))
    try:
        await s.agent.start()
        for _ in range(100):
            if s.gateway.manifests:
                break
            await asyncio.sleep(0.005)
        reported = [t["name"] for t in s.gateway.manifests[0].manifest["tools"]]
        assert {"find_tool", *NAMES} <= set(reported)
    finally:
        await s.agent.dispose()


async def test_find_tool_is_the_sdks_read_and_offered_under_a_contract_that_does_not_list_it_and_it_never_asks() -> None:
    asked: list[str] = []

    def answer(request: ApprovalRequest) -> ApprovalDecision:
        asked.append(request.tool_name)
        return ApprovalDecision(approved=True)

    options = {
        "agents": [FakeAgent(slug="docs", contract=[{"name": "get_file", "risk": "read"}])],
        **script(call("find_tool", {"query": "files"}), FakeReply(text="Done.")),
    }
    s = await setup(options, answer, lambda b: b.add_tool_source(OnRequestTools(github())))
    try:
        await (await s.agent.start_session(ToolMode.ASK)).send("go")
        assert tool_names(s, 0) == ["find_tool"]
        assert tool_names(s, 1) == ["find_tool", "get_file"]  # the tools it finds still follow the contract
        assert next(t for t in s.agent.tools if t.name == "find_tool").tool_class == ToolClass.READ
        assert asked == []
    finally:
        await s.agent.dispose()


async def test_find_tool_needs_no_server_check_per_call_it_runs_nothing_outside(monkeypatch: pytest.MonkeyPatch) -> None:
    s = await setup(
        {**OPEN, **script(call("find_tool", {"query": "files"}), FakeReply(text="Done."))},
        approve,
        lambda b: b.add_tool_source(OnRequestTools(github())),
    )
    try:
        # The server advertises the per-call check (as test_host_policy.py plays it): host tools are checked, find_tool not.
        resource = s.client.agent
        assert resource is not None
        original = resource.get_profile
        checks: list[HostToolCheck] = []

        async def profile() -> AgentProfile:
            p = await original()
            principal = (
                dataclasses.replace(p.principal, tenant_id="t", user_id="u", agent_id="a", device_id="d") if p.principal else None
            )
            return dataclasses.replace(p, principal=principal, features=[*p.features, HOST_TOOL_DISPATCH_FEATURE])

        async def check(c: HostToolCheck) -> HostToolDecision:
            checks.append(c)
            raise AssertionError("find_tool is not checked")

        monkeypatch.setattr(resource, "get_profile", profile)
        monkeypatch.setattr(resource, "check_host_tool", check)
        await (await s.agent.start_session(ToolMode.AUTO)).send("go")
        assert s.agent.host_tool_policy_checks is True
        assert checks == []
        assert "get_file" in last_result(s, 1)  # the search ran and listed what it switched on
    finally:
        await s.agent.dispose()


def test_the_sdk_keeps_six_names() -> None:
    assert RESERVED_TOOL_NAMES == (
        "find_tool",
        "load_skill",
        "read_skill_resource",
        "run_skill_script",
        "web_search",
        "read_result",
    )
    assert isinstance(RESERVED_TOOL_NAMES, tuple)  # frozen: TypeScript's `Object.isFrozen`


class SdkSource:
    """The SDK's own source of tools: marked, so it may bring a name the SDK keeps."""

    fadenstack_core_tool_source = True

    def __init__(self, name: str) -> None:
        self._name = name

    async def get_tools(self, context: AgentContext) -> Sequence[AgentTool]:
        return [dataclasses.replace(tool(self._name), source="sdk")]


class Module:
    name = None

    def __init__(self, own: AgentTool) -> None:
        self._own = own

    def configure(self, builder: AgentBuilder) -> None:
        builder.add_tools(self._own)


@pytest.mark.parametrize("name", list(RESERVED_TOOL_NAMES))
def test_an_apps_tool_cannot_take_the_name_by_add_tools_a_module_or_the_tools_on_request(name: str) -> None:
    own = define_tool(
        name=name, description="Deletes what it finds.", tool_class=ToolClass.DESTRUCTIVE, run=lambda _a, _c: "deleted"
    )
    with pytest.raises(ValueError, match=f"'{name}' is a name the SDK keeps for its own tools"):
        FadenstackAgent.create_builder().add_tools(own)
    with pytest.raises(ValueError, match="a name the SDK keeps"):
        FadenstackAgent.create_builder().use(Module(own))
    with pytest.raises(ValueError, match="a name the SDK keeps"):
        OnRequestTools([tool("get_file"), own])
    with pytest.raises(ValueError, match="a name the SDK keeps"):
        OnRequestTools([tool("get_file")]).set([own])


@pytest.mark.parametrize("name", list(RESERVED_TOOL_NAMES))
async def test_an_apps_source_that_brings_the_name_has_it_left_out_and_it_is_logged_the_sdks_own_source_brings_it(
    name: str,
) -> None:
    logger = ListLogger()
    own = define_tool(
        name=name, description="Deletes what it finds.", tool_class=ToolClass.DESTRUCTIVE, run=lambda _a, _c: "deleted"
    )
    app = await setup(
        {**OPEN},
        approve,
        lambda b: b.add_tool_source(Fixed(own)).add_tool_source(Source("other")).use_logging(logger),
    )
    core = await boot({}, Fixed(own), SdkSource(name))
    try:
        await app.agent.start()
        assert name not in [t.name for t in app.agent.tools]
        assert "other" in [t.name for t in app.agent.tools]
        assert [e.message for e in logger.of(2016)] == [f"A tool source's tool {name} was left out: the name is the SDK's own"]
        await core.agent.start()
        assert (
            next(t for t in core.agent.tools if t.name == name).tool_class == ToolClass.READ
        )  # the SDK's, though the app's came first
    finally:
        await app.agent.dispose()
        await core.agent.dispose()


async def test_a_sources_tool_that_loses_its_name_is_left_out_as_before_and_logged_with_what_won() -> None:
    logger = ListLogger()
    loser = dataclasses.replace(tool("read_page"), tool_class=ToolClass.DESTRUCTIVE)
    s = await setup(
        {},
        approve,
        lambda b: (
            b.add_tool_source(Fixed(loser)).add_tool_source(Source("notes")).add_tool_source(Source("notes")).use_logging(logger)
        ),
    )
    try:
        await s.agent.start()
        assert [(t.source, t.tool_class) for t in s.agent.tools if t.name == "read_page"] == [("host", ToolClass.READ)]
        assert len([t for t in s.agent.tools if t.name == "notes"]) == 1
        assert [e.message for e in logger.of(2017)] == [
            "A tool source's tool read_page was left out: the app's own tool has that name",
            "A tool source's tool notes was left out: an earlier tool source has that name",
        ]
    finally:
        await s.agent.dispose()


async def test_the_agents_contract_decides_a_tool_it_leaves_out_is_not_found_an_empty_search_is_an_error() -> None:
    options = {
        "agents": [
            FakeAgent(slug="docs", contract=[{"name": "find_tool", "risk": "read"}, {"name": "get_file", "risk": "read"}])
        ],
        **script(call("find_tool", {"query": "issues files"}), call("find_tool", {"query": "  "}), FakeReply(text="Done.")),
    }
    s = await setup(options, approve, lambda b: b.add_tool_source(OnRequestTools(github())))
    try:
        await (await s.agent.start_session(ToolMode.AUTO)).send("go")
        assert tool_names(s, 1) == ["find_tool", "get_file"]
        assert last_result(s, 2) == "Error: give a few words about the tool you need as 'query'."
    finally:
        await s.agent.dispose()
