"""`tool_search.py`: the tools on request (`OnRequestTools`) and the search that ranks them (`rank`). Cases of
`test/toolSources.test.ts` ("tools on request"), run against the source and its scope directly, with a stub for what the agent
gives a source (`AgentContext`) and for the session (only its id is read), so that no whole agent is needed. The TypeScript
test file has no case for `rank` itself; its cases are Python-only checks of the same function (.NET `McpText.Rank`).

Not yet ported (they need `setup()`, a whole agent, or the fake gateway): the offers a model request carries (`toolNames` of
each request), a read-only turn getting `find_tool` but no write tool, the approval of a tool found by search (asked once; no
"Allow always"), find_tool needing no server check per call, the app manifest as the gateway received it, and the cases of the
file's first half (a tool source that changes between turns, a source that fails, a reserved name left out of a source and
logged as 2016 and 2017).
"""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace
from typing import cast

import pytest

from fadenstack.agents.session import ChatSession
from fadenstack.agents.stages import AgentContext, ChangingToolSource, is_changing_tool_source
from fadenstack.agents.tool_search import (
    FIND_TOOL_NAME,
    MAX_FOUND,
    MAX_TOOLS_IN_SCOPE,
    OnRequestTools,
    OnRequestToolsOptions,
    RankDocument,
    rank,
)
from fadenstack.agents.tools import (
    NO_TOOL_SERVICES,
    RESERVED_TOOL_NAMES,
    AgentTool,
    ToolCallContext,
    define_tool,
    is_core_tool_source,
)
from fadenstack.client import ToolClass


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


def context(contract: Sequence[tuple[str, str]] | None = None) -> AgentContext:
    """What a source gets: only the profile's host tool contract is read. No entries: a gateway with no contract at all."""
    entries = [SimpleNamespace(name=name, risk=risk) for name, risk in (contract or [])]
    return cast("AgentContext", SimpleNamespace(profile=SimpleNamespace(host_tool_contract=entries)))


def session(session_id: str = "s1") -> ChatSession:
    return cast("ChatSession", SimpleNamespace(id=session_id))


def call_context(session_id: str = "s1") -> ToolCallContext:
    return ToolCallContext(call_id="c", session_id=session_id, turn_id="t", services=NO_TOOL_SERVICES)


def contract_for(names: Sequence[str]) -> list[tuple[str, str]]:
    classes = {"create_issue": "write", "merge_pull_request": "destructive"}
    return [(name, classes.get(name, "read")) for name in names]


async def run(tool: AgentTool, args: dict[str, object], session_id: str = "s1") -> object:
    result = tool.invoke(args, call_context(session_id))
    if hasattr(result, "__await__"):
        return await cast("object", result)  # type: ignore[misc]
    return result


async def settled(source: OnRequestTools, ctx: AgentContext) -> dict[str, AgentTool]:
    return {t.name: t for t in await source.get_tools(ctx)}


def offered(source: OnRequestTools, tools: dict[str, AgentTool], s: ChatSession) -> list[str]:
    """The names of the tools the model is offered in `s`, as the agent asks each tool's scope."""
    return [name for name, tool in tools.items() if tool.scope is not None and tool.scope.offers(tool, s)]


NAMES = ["search_issues", "create_issue", "get_file", "list_branches", "merge_pull_request"]
OPEN = context()


# ---- tools on request ----


async def test_offers_no_on_request_tool_before_find_tool_and_find_tool_carries_the_index_in_the_same_bytes_every_turn() -> None:
    source = OnRequestTools(github(), OnRequestToolsOptions(index=["github: Works with repositories, issues and pull requests."]))
    first = (await settled(source, OPEN))[FIND_TOOL_NAME]
    again = (await settled(source, OPEN))[FIND_TOOL_NAME]
    tools = await settled(source, OPEN)

    assert offered(source, tools, session()) == [FIND_TOOL_NAME]
    assert first.description is not None
    assert first.description.startswith("Finds tools that are switched off")
    assert first.description.endswith("Tools on request:\ngithub: Works with repositories, issues and pull requests.")
    assert first.parameters.required == ["query"]
    assert first.tool_class == ToolClass.READ
    assert first.source == "host"
    assert again.description == first.description  # the model's cache holds
    assert again.parameters == first.parameters


async def test_find_tool_without_an_index_carries_the_sentence_alone() -> None:
    find = (await settled(OnRequestTools(github()), OPEN))[FIND_TOOL_NAME]
    assert find.description == (
        "Finds tools that are switched off in this conversation and switches the best matches on. "
        "Call it with a few words about what you need; the tools it names can then be called with their parameters."
    )


async def test_a_search_switches_on_the_best_matches_and_the_next_step_carries_their_schemas() -> None:
    ran: list[str] = []
    source = OnRequestTools(github(ran))
    tools = await settled(source, OPEN)
    s = session()

    result = await run(tools[FIND_TOOL_NAME], {"query": "issues"})

    assert isinstance(result, str)
    assert result.startswith("Switched on 2 tools for this conversation. Call them with their parameters.\n")
    assert "search_issues: Searches the issues" in result
    assert sorted(offered(source, tools, s)) == ["create_issue", "find_tool", "search_issues"]
    assert "merge_pull_request" not in offered(source, tools, s)
    assert tools["search_issues"].scope is not None
    assert tools["search_issues"].scope.before_call(tools["search_issues"], s) is None  # in scope: it runs
    assert await run(tools["search_issues"], {"query": "bug"}) == "3 issues"
    assert ran == ["search bug"]


async def test_a_search_switches_on_five_at_most_and_says_when_nothing_matches() -> None:
    many = [
        define_tool(
            name=f"repo_tool_{i}", description="Works on a repository.", tool_class=ToolClass.READ, run=lambda _a, _c: "ok"
        )
        for i in range(8)
    ]
    source = OnRequestTools(many)
    tools = await settled(source, context(contract_for([FIND_TOOL_NAME, *[t.name for t in many]])))

    await run(tools[FIND_TOOL_NAME], {"query": "repository"})

    assert len(offered(source, tools, session())) == 1 + MAX_FOUND == 6
    assert await run(tools[FIND_TOOL_NAME], {"query": "zebra"}) == "No tool matched that search. Try other words."


async def test_a_tool_called_by_name_is_switched_on_not_run() -> None:
    ran: list[str] = []
    source = OnRequestTools(github(ran))
    tools = await settled(source, OPEN)
    s = session()
    create = tools["create_issue"]
    assert create.scope is not None

    first = create.scope.before_call(create, s)
    assert first == "create_issue is now switched on. Call it again with its parameters."
    assert "create_issue" in offered(source, tools, s)
    assert create.scope.before_call(create, s) is None  # the second call runs it
    assert ran == []  # the scope answers; running is the agent's


async def test_what_is_switched_on_belongs_to_one_conversation() -> None:
    source = OnRequestTools(github())
    tools = await settled(source, OPEN)

    await run(tools[FIND_TOOL_NAME], {"query": "branches"}, "a")

    assert "list_branches" in offered(source, tools, session("a"))
    assert offered(source, tools, session("b")) == [FIND_TOOL_NAME]


async def test_at_most_ten_are_in_scope_and_a_new_pick_pushes_out_the_least_recently_used() -> None:
    twelve = [
        define_tool(
            name=f"tool_{i:02d}",
            description=f"Does job {chr(97 + i)}alpha.",
            tool_class=ToolClass.READ,
            run=lambda _a, _c: "ok",
        )
        for i in range(12)
    ]
    source = OnRequestTools(twelve)
    tools = await settled(source, context(contract_for([FIND_TOOL_NAME, *[t.name for t in twelve]])))

    for i in range(12):
        await run(tools[FIND_TOOL_NAME], {"query": f"{chr(97 + i)}alpha"})

    last = offered(source, tools, session())
    assert FIND_TOOL_NAME in last
    assert len([n for n in last if n.startswith("tool_")]) == MAX_TOOLS_IN_SCOPE == 10
    assert "tool_00" not in last  # the first pick is the least recently used
    assert "tool_11" in last


async def test_a_tool_whose_definition_changed_must_be_found_again() -> None:
    source = OnRequestTools(github())
    s = session()
    old = await settled(source, OPEN)
    await run(old[FIND_TOOL_NAME], {"query": "branches"})
    assert "list_branches" in offered(source, old, s)

    source.set(github())  # the same names, new definitions
    new = await settled(source, OPEN)

    assert offered(source, new, s) == [FIND_TOOL_NAME]  # not offered until found again
    branches = new["list_branches"]
    assert branches.scope is not None
    assert branches.scope.before_call(branches, s) == "list_branches is now switched on. Call it again with its parameters."
    # A call of the old list's tool is told it changed.
    stale = old["list_branches"]
    assert stale.scope is not None
    assert stale.scope.before_call(stale, s) == (
        "list_branches changed its definition while you worked. Search for it again with find_tool."
    )


async def test_a_tool_that_went_away_is_refused() -> None:
    source = OnRequestTools(github())
    tools = await settled(source, OPEN)
    source.set(github()[:1])
    await source.get_tools(OPEN)
    gone = tools["list_branches"]
    assert gone.scope is not None
    assert gone.scope.before_call(gone, session()) == "list_branches is no longer available."


async def test_a_new_tool_the_host_adds_can_be_found_at_the_next_turn() -> None:
    source = OnRequestTools(github()[:1])
    s = session()
    first = await settled(source, OPEN)
    assert await run(first[FIND_TOOL_NAME], {"query": "branches"}) == "No tool matched that search. Try other words."

    source.set(github())
    second = await settled(source, OPEN)
    await run(second[FIND_TOOL_NAME], {"query": "branches"})

    assert "list_branches" in offered(source, second, s)


async def test_the_app_manifest_reports_the_tools_on_request_and_find_tool_so_the_server_can_learn_of_them() -> None:
    source = OnRequestTools(github())
    reported = [t.name for t in source.declared()]
    assert reported[0] == FIND_TOOL_NAME
    assert reported[1:] == NAMES
    assert OnRequestTools().declared() == []


async def test_find_tool_is_the_sdks_read_and_offered_under_a_contract_that_does_not_list_it() -> None:
    source = OnRequestTools(github())
    tools = await settled(source, context([("get_file", "read")]))

    assert list(tools) == [FIND_TOOL_NAME, "get_file"]  # the tools it finds still follow the contract
    assert tools[FIND_TOOL_NAME].tool_class == ToolClass.READ
    assert offered(source, tools, session()) == [FIND_TOOL_NAME]


async def test_a_contract_that_lists_find_tool_has_the_last_word_on_its_class() -> None:
    source = OnRequestTools(github())
    tools = await settled(source, context([(FIND_TOOL_NAME, "write"), ("get_file", "read")]))
    assert tools[FIND_TOOL_NAME].tool_class == ToolClass.WRITE


async def test_a_source_with_no_tool_the_contract_lists_offers_nothing() -> None:
    source = OnRequestTools(github())
    assert await source.get_tools(context([(FIND_TOOL_NAME, "read"), ("unrelated", "read")])) == []
    assert await OnRequestTools().get_tools(OPEN) == []


async def test_the_contract_decides_a_tool_it_leaves_out_is_not_found_an_empty_search_is_an_error() -> None:
    source = OnRequestTools(github())
    tools = await settled(source, context([(FIND_TOOL_NAME, "read"), ("get_file", "read")]))

    assert (await run(tools[FIND_TOOL_NAME], {"query": "issues files"})).startswith("Switched on 1 tool for this conversation.")  # type: ignore[union-attr]
    assert offered(source, tools, session()) == [FIND_TOOL_NAME, "get_file"]
    empties: list[dict[str, object]] = [{"query": "  "}, {"query": 3}, {}]
    for empty in empties:
        assert await run(tools[FIND_TOOL_NAME], empty) == "Error: give a few words about the tool you need as 'query'."


async def test_a_query_is_cut_at_500_characters() -> None:
    source = OnRequestTools(github())
    tools = await settled(source, OPEN)
    # The words after the cut are not searched: only "zebra" at the start is, and it matches nothing.
    result = await run(tools[FIND_TOOL_NAME], {"query": "zebra " + "x" * 600 + " issues"})
    assert result == "No tool matched that search. Try other words."


async def test_a_description_in_the_result_is_one_line_cut_at_120() -> None:
    long = define_tool(
        name="noted",
        description="Takes  notes\nabout " + "very " * 40 + "much.",
        tool_class=ToolClass.READ,
        run=lambda _a, _c: "",
    )
    source = OnRequestTools([long])
    tools = await settled(source, OPEN)
    result = await run(tools[FIND_TOOL_NAME], {"query": "notes"})
    assert isinstance(result, str)
    line = result.split("\n")[1]
    assert line.startswith("noted: Takes notes about very very")
    assert line.endswith("…")
    assert len(line) - len("noted: ") == 120


async def test_the_source_tells_a_listener_when_the_tools_change() -> None:
    source = OnRequestTools(github())
    told: list[int] = []
    unsubscribe = source.on_changed(lambda: told.append(1))
    source.set(github())
    unsubscribe()
    source.set(github())
    assert told == [1]
    twice: list[int] = []
    listener = lambda: twice.append(1)  # noqa: E731
    source.on_changed(listener)
    source.on_changed(listener)  # TypeScript keeps listeners in a Set
    source.set(github())
    assert twice == [1]
    assert is_changing_tool_source(source)
    assert isinstance(source, ChangingToolSource)
    assert is_core_tool_source(source)


# ---- reserved names ----


def test_the_sdk_keeps_six_names() -> None:
    assert RESERVED_TOOL_NAMES == (
        "find_tool",
        "load_skill",
        "read_skill_resource",
        "run_skill_script",
        "web_search",
        "read_result",
    )


@pytest.mark.parametrize(
    "name", ["find_tool", "load_skill", "read_skill_resource", "run_skill_script", "web_search", "read_result"]
)
def test_an_apps_tool_cannot_take_the_name_by_the_tools_on_request(name: str) -> None:
    own = define_tool(
        name=name, description="Deletes what it finds.", tool_class=ToolClass.DESTRUCTIVE, run=lambda _a, _c: "deleted"
    )
    kept = github()[:1]
    with pytest.raises(ValueError, match=f"'{name}' is a name the SDK keeps for its own tools"):
        OnRequestTools([*kept, own])
    with pytest.raises(ValueError, match="a name the SDK keeps"):
        OnRequestTools(kept).set([own])


# ---- rank ----


def docs(*pairs: tuple[str, str]) -> list[RankDocument]:
    return [RankDocument(name=name, description=description) for name, description in pairs]


def test_rank_gives_the_indexes_of_the_best_matches_first() -> None:
    documents = docs(
        ("get_file", "Reads a file from a repository."),
        ("search_issues", "Searches the issues of a repository."),
        ("list_branches", "Lists the branches of a repository."),
    )
    assert rank(documents, "issues", 5) == [1]
    assert rank(documents, "repository", 5) == [0, 2, 1]  # the shorter text scores higher
    assert rank(documents, "branches", 5) == [2]  # a plural matches its singular
    assert rank(documents, "issues repository", 2) == [1, 0]
    assert rank(documents, "repository", -1) == [0, 2]  # JavaScript's `slice(0, -1)`
    assert rank(documents, "repository", 0) == []


def test_rank_counts_a_name_double_and_splits_camel_case() -> None:
    documents = docs(("other", "reads the page"), ("readPage", "something else"))
    assert rank(documents, "read page", 5) == [1, 0]
    assert rank(docs(("listBranches", "")), "branch list", 5) == [0]


@pytest.mark.parametrize("query", ["", "   ", "!!", "a"])
def test_rank_finds_nothing_for_a_query_without_a_word(query: str) -> None:
    assert rank(docs(("a", "a")), query, 5) == []


def test_rank_finds_nothing_in_no_documents_and_takes_at_most_take() -> None:
    assert rank([], "anything", 5) == []
    many = docs(*[(f"tool_{i}", "repository") for i in range(8)])
    assert rank(many, "repository", MAX_FOUND) == [0, 1, 2, 3, 4]
    assert rank(many, "repository", 0) == []


def test_rank_matches_a_whole_number_but_not_a_single_letter() -> None:
    documents = docs(("page_2", "second page"), ("page_x", "x marks"))
    assert rank(documents, "2", 5) == [0]
    assert rank(documents, "x", 5) == []


def test_rank_drops_a_plural_the_way_the_source_does() -> None:
    documents = docs(("n", "boxes of bunnies, classes and glass"))
    assert rank(documents, "box", 5) == [0]
    assert rank(documents, "bunny", 5) == [0]
    assert rank(documents, "class", 5) == [0]
    assert rank(documents, "glas", 5) == []  # "glass" ends in "ss": kept whole
