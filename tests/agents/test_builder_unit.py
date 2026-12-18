"""`builder.py`, up to the point where it creates the agent: what `build()` refuses, what it hands to `FadenstackAgent.create`
(the settings it assembles), and what each `use_*` and `add_*` refuses. TypeScript's `AgentBuilder` is tested through a whole
agent; `FadenstackAgent.create` is replaced here by a function that keeps its settings. The cases are those of
`test/standalone.test.ts` (the build rules, the notice for a standalone agent without the provenance module, the instructions'
order), `test/backend.test.ts` (the Bypass flow announced on a host's client, the logger given to a client without one, the
client untouched when the build fails), `test/seams.test.ts` (a tool service added twice), `test/dataRights.test.ts` (a limit
below one), `test/logging.test.ts` (a logger without a log method) and `test/machinePolicy.test.ts` (only a machine policy).

Not yet ported (they need `setup()`, a whole agent): the rest of `standalone.test.ts` (an agent on an endpoint talks, the
definition's tools, the person's language) and the stage order seen in a request. The content logging timers,
`backend.test.ts`, `machinePolicy.test.ts` and `dataRights.test.ts` are in `test_content_logging.py`, `test_backend.py`,
`test_machine_policy_agent.py` and `test_data_rights_agent.py`.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from typing import cast

import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approvals import ApprovalDecision, ApprovalHandler, ApprovalRequest, PermissionMode
from fadenstack.agents.builder import UNDESCRIBED_APP_NAME, AgentBuilder, AgentSettings, AppDescription
from fadenstack.agents.definition import AgentDefinition
from fadenstack.agents.local_backend import LocalBackend, LocalProfileOptions
from fadenstack.agents.machine_policy import MachinePolicy, MachinePolicyError
from fadenstack.agents.session_store import SessionRetention
from fadenstack.agents.stages import AgentContext, StageOrder, ToolSource
from fadenstack.agents.tools import AgentTool, ToolServiceKey, define_tool, tool_service_key
from fadenstack.client import (
    BYPASS_SUPPORTS,
    ChatMessage,
    ChatOptions,
    ChatStreamer,
    ChatUpdate,
    EndpointDialect,
    EndpointReport,
    FadenstackClient,
    LogEvent,
    ManifestPlugin,
    ModelEndpoint,
    StaticTokenProvider,
    ToolClass,
)

LOCAL = "http://localhost:11434/v1"
DEFINITION = {
    "slug": "docs-assistant",
    "name": "Docs assistant",
    "version": {
        "instructions": "You are the docs assistant.",
        "host_tool_contract": [{"name": "read_page", "risk": "read"}],
    },
}


class Created:
    """Stands in for `FadenstackAgent.create`: keeps the settings it is given."""

    def __init__(self) -> None:
        self.settings: list[AgentSettings] = []

    def __call__(self, settings: AgentSettings) -> object:
        self.settings.append(settings)
        return settings

    @property
    def last(self) -> AgentSettings:
        return self.settings[-1]


@pytest.fixture
def created(monkeypatch: pytest.MonkeyPatch) -> Created:
    keep = Created()
    monkeypatch.setattr(FadenstackAgent, "create", staticmethod(keep))
    return keep


class Logger:
    def __init__(self) -> None:
        self.events: list[LogEvent] = []

    def log(self, event: LogEvent) -> None:
        self.events.append(event)

    def of_id(self, event_id: int) -> list[LogEvent]:
        return [e for e in self.events if e.event_id == event_id]


class HostStreamer:
    def stream(self, messages: Sequence[ChatMessage], options: ChatOptions | None = None) -> Iterator[ChatUpdate]:
        raise NotImplementedError


def read_page() -> AgentTool:
    return define_tool(name="read_page", description="Reads a page.", tool_class=ToolClass.READ, run=lambda _a, _c: "hello")


def new_builder() -> AgentBuilder:
    return AgentBuilder()


def standalone(own: str | None = None, definition: object = DEFINITION) -> AgentBuilder:
    return (
        new_builder()
        .use_endpoint(ModelEndpoint(base_url=LOCAL, model="qwen3:14b", dialect=EndpointDialect.OLLAMA))
        .use_local_profile(AgentDefinition.from_json(json.dumps(definition)), own)
    )


def server() -> AgentBuilder:
    return new_builder().use_server("https://faden.test", StaticTokenProvider("t")).use_agent("docs-assistant")


def host_client(agent: str = "docs") -> FadenstackClient:
    return FadenstackClient(server_url="https://faden.test", agent=agent)


# ---- the build rules ----


def test_refuses_a_server_and_an_endpoint_together() -> None:
    builder = (
        server().use_endpoint(ModelEndpoint(base_url=LOCAL, model="m")).use_local_profile(AgentDefinition.from_json(DEFINITION))
    )
    with pytest.raises(RuntimeError, match="never both"):
        builder.build()
    with_client = (
        new_builder()
        .use_client(host_client("docs-assistant"))
        .use_endpoint(ModelEndpoint(base_url=LOCAL, model="m"))
        .use_local_profile(AgentDefinition.from_json(DEFINITION))
    )
    with pytest.raises(RuntimeError, match="never both"):
        with_client.build()


def test_needs_a_local_profile_for_an_endpoint() -> None:
    with pytest.raises(RuntimeError, match="use_local_profile"):
        new_builder().use_endpoint(ModelEndpoint(base_url=LOCAL, model="m")).build()
    with pytest.raises(RuntimeError, match="use_local_profile"):
        new_builder().use_chat_streamer(cast("ChatStreamer", HostStreamer())).build()


def test_takes_one_model_only_and_a_local_profile_only_with_an_endpoint() -> None:
    both = (
        new_builder()
        .use_endpoint(ModelEndpoint(base_url=LOCAL, model="m"))
        .use_chat_streamer(cast("ChatStreamer", HostStreamer()))
        .use_local_profile(AgentDefinition.from_json(DEFINITION))
    )
    with pytest.raises(RuntimeError, match="one model"):
        both.build()
    with pytest.raises(RuntimeError, match="use_local_profile is for an agent on an endpoint"):
        server().use_local_profile(AgentDefinition.from_json(DEFINITION)).build()


def test_takes_the_slug_from_the_definition(created: Created) -> None:
    standalone().build()
    assert created.last.agent == "docs-assistant"
    with pytest.raises(RuntimeError, match="slug comes from the definition"):
        standalone().use_agent("word-assistant").build()
    standalone().use_agent("docs-assistant").build()
    assert created.last.agent == "docs-assistant"


def test_still_refuses_two_tools_of_one_name_and_the_governed_path_keeps_its_errors() -> None:
    with pytest.raises(RuntimeError, match="Two tools are named 'read_page'"):
        standalone().add_tools(read_page(), read_page()).build()
    with pytest.raises(RuntimeError, match="Call use_agent"):
        new_builder().build()
    with pytest.raises(RuntimeError, match="Call use_server"):
        new_builder().use_agent("x").build()


def test_refuses_a_client_for_another_agent_and_leaves_the_client_alone() -> None:
    client = host_client("docs")
    opener = Opener()
    with pytest.raises(RuntimeError, match="one agent per client"):
        new_builder().use_client(client).use_agent("other").use_step_up_handler(opener).build()
    assert client.transport.announced == ()


def test_a_client_for_no_agent_is_named_so() -> None:
    client = FadenstackClient(server_url="https://faden.test")
    with pytest.raises(RuntimeError, match=r"The client is for '\(no agent\)', not 'docs'"):
        new_builder().use_client(client).use_agent("docs").build()


# ---- the machine policy ----


def test_refuses_what_the_machine_policy_forbids() -> None:
    forbidden = MachinePolicy.from_json('{"standalone":"forbidden"}')
    with pytest.raises(MachinePolicyError, match="does not allow an agent on its own model endpoint") as standalone_refused:
        standalone().use_machine_policy(forbidden).build()
    assert standalone_refused.value.key == "standalone"

    listed = MachinePolicy.from_json('{"endpoints":["https://models.example.com"]}')
    with pytest.raises(MachinePolicyError, match="does not list this endpoint") as endpoint_refused:
        standalone().use_machine_policy(listed).build()
    assert endpoint_refused.value.key == "endpoints"

    with pytest.raises(MachinePolicyError, match="a host's own chat client names none"):
        new_builder().use_chat_streamer(cast("ChatStreamer", HostStreamer())).use_local_profile(
            AgentDefinition.from_json(DEFINITION)
        ).use_machine_policy(listed).build()


def test_the_policy_takes_away_plain_http_and_narrows_what_the_person_turned_on(created: Created) -> None:
    policy = MachinePolicy.from_json('{"plainHttp":"forbidden","mcp":"forbidden","skills":"forbidden"}')
    options = LocalProfileOptions(local_mcp=True, local_skills=True)
    endpoint = ModelEndpoint(base_url=LOCAL, model="m", allow_plain_http_in_lan=True)
    (
        new_builder()
        .use_endpoint(endpoint)
        .use_local_profile(AgentDefinition.from_json(DEFINITION), None, options)
        .use_machine_policy(policy)
        .build()
    )
    backend = cast("LocalBackend", created.last.backend)
    made = backend._settings
    assert created.last.machine_policy is policy
    assert made.endpoint is not None
    assert (made.endpoint.allow_plain_http_in_lan, made.endpoint.plain_http_forbidden) == (False, True)
    assert made.options is not None
    assert (made.options.local_mcp, made.options.local_skills) == (False, False)


def test_without_a_policy_the_persons_choices_stand(created: Created) -> None:
    standalone().build()
    made = cast("LocalBackend", created.last.backend)._settings
    assert made.endpoint is not None
    assert (made.endpoint.allow_plain_http_in_lan, made.endpoint.plain_http_forbidden) == (False, False)
    assert made.options == LocalProfileOptions(local_mcp=False, local_skills=True)


def test_the_builders_logger_is_the_endpoints_unless_it_has_its_own(created: Created) -> None:
    mine, theirs = Logger(), Logger()
    standalone().use_logging(mine).build()
    endpoint = cast("LocalBackend", created.last.backend)._settings.endpoint
    assert endpoint is not None
    assert endpoint.logger is mine
    new_builder().use_endpoint(ModelEndpoint(base_url=LOCAL, model="m", logger=theirs)).use_local_profile(
        AgentDefinition.from_json(DEFINITION)
    ).use_logging(mine).build()
    endpoint = cast("LocalBackend", created.last.backend)._settings.endpoint
    assert endpoint is not None
    assert endpoint.logger is theirs


def test_the_off_switch_the_check_found_thinking_through_is_set_on_the_dialect(created: Created) -> None:
    report = EndpointReport.from_json(json.dumps({"thinksWhenOff": True}))
    new_builder().use_endpoint(
        ModelEndpoint(base_url=LOCAL, model="m", dialect=EndpointDialect.OLLAMA), report
    ).use_local_profile(AgentDefinition.from_json(DEFINITION)).build()
    endpoint = cast("LocalBackend", created.last.backend)._settings.endpoint
    assert endpoint is not None
    assert endpoint.dialect is not None
    assert (endpoint.dialect.name, endpoint.dialect.thinks_when_off) == ("ollama", True)
    standalone().build()
    plain = cast("LocalBackend", created.last.backend)._settings.endpoint
    assert plain is not None
    assert plain.dialect is not None
    assert plain.dialect.thinks_when_off is None


def test_a_model_with_no_levels_the_check_found_is_set_on_the_dialect(created: Created) -> None:
    report = EndpointReport.from_json(json.dumps({"effortLevels": False}))
    new_builder().use_endpoint(
        ModelEndpoint(base_url=LOCAL, model="m", dialect=EndpointDialect.OLLAMA), report
    ).use_local_profile(AgentDefinition.from_json(DEFINITION)).build()
    endpoint = cast("LocalBackend", created.last.backend)._settings.endpoint
    assert endpoint is not None
    assert endpoint.dialect is not None
    assert (endpoint.dialect.name, endpoint.dialect.effort_levels) == ("ollama", False)
    taken = EndpointReport.from_json(json.dumps({"effortLevels": True}))
    new_builder().use_endpoint(ModelEndpoint(base_url=LOCAL, model="m", dialect=EndpointDialect.OLLAMA), taken).use_local_profile(
        AgentDefinition.from_json(DEFINITION)
    ).build()
    kept = cast("LocalBackend", created.last.backend)._settings.endpoint
    assert kept is not None
    assert kept.dialect is not None
    assert kept.dialect.effort_levels is None


# ---- the notice for a standalone agent without the provenance module ----


def test_the_notice_is_logged_once_with_the_agents_slug(created: Created) -> None:
    logger = Logger()
    standalone().use_logging(logger).build()
    notices = logger.of_id(2054)
    assert len(notices) == 1
    assert notices[0].event_name == "NoProvenanceModule"
    assert notices[0].fields["Agent"] == "docs-assistant"
    assert "fadenstack.provenance" in notices[0].message


def test_the_notice_is_not_logged_when_a_module_named_provenance_is_added(created: Created) -> None:
    logger = Logger()
    standalone().use_logging(logger).use(NamedModule("provenance")).build()
    assert logger.of_id(2054) == []
    assert created.last.modules == ("provenance",)


def test_the_notice_is_not_logged_for_an_agent_with_a_server(created: Created) -> None:
    logger = Logger()
    new_builder().use_client(host_client("docs-assistant")).use_logging(logger).build()
    assert logger.of_id(2054) == []


class NamedModule:
    def __init__(self, name: str | None) -> None:
        self.name = name
        self.configured = 0

    def configure(self, builder: AgentBuilder) -> None:
        self.configured += 1


def test_a_module_without_a_name_is_configured_but_not_listed(created: Created) -> None:
    module = NamedModule(None)
    server_less = new_builder().use_client(host_client("docs")).use(module)
    server_less.build()
    assert module.configured == 1
    assert created.last.modules == ()


# ---- the instructions ----


def test_the_instructions_go_first_the_definitions_then_the_persons_own(created: Created) -> None:
    standalone(own="  Answer in German.  ").build()
    assert created.last.instructions == "You are the docs assistant.\n\nAnswer in German."


def test_the_instructions_are_the_definitions_alone_or_the_persons_alone(created: Created) -> None:
    standalone().build()
    assert created.last.instructions == "You are the docs assistant."
    standalone(definition={"slug": "docs-assistant"}, own="Be brief.").build()
    assert created.last.instructions == "Be brief."
    standalone(definition={"slug": "docs-assistant"}, own="   ").build()
    assert created.last.instructions is None


def test_a_server_has_no_instructions_of_its_own(created: Created) -> None:
    new_builder().use_client(host_client("docs")).build()
    assert created.last.instructions is None


# ---- what the builder hands to the agent ----


def test_the_defaults(created: Created) -> None:
    new_builder().use_client(host_client("docs")).build()
    settings = created.last
    assert settings.agent == "docs"
    assert settings.permission_mode == PermissionMode.ASK
    assert (settings.max_rounds, settings.history_tokens, settings.report) == (16, 24_000, True)
    assert settings.require_host_tool_policy_checks is False
    assert settings.machine_policy is MachinePolicy.NONE
    assert settings.app == AppDescription(name=UNDESCRIBED_APP_NAME)
    assert (settings.tools, settings.sources, settings.tool_stages, settings.hooks, settings.plugins) == ((), (), (), (), ())
    assert settings.tool_services == {}
    assert settings.modules == ()
    assert settings.hook_content is False
    assert settings.logger is None
    assert settings.browser_log is None


def test_the_options_are_handed_on(created: Created) -> None:
    approvals = Approvals()
    plugin = ManifestPlugin(name="spell", version="1.0", sha256="a" * 64)
    tool = read_page()
    (
        new_builder()
        .use_client(host_client("docs"))
        .add_tools(tool)
        .use_approvals(approvals)
        .use_permission_mode(PermissionMode.BYPASS)
        .require_host_tool_policy_checks()
        .use_max_rounds(4)
        .use_history_budget(500)
        .use_event_reporting(False)
        .use_hook_content()
        .describe_app(AppDescription(name="Word add-in", version="1"))
        .describe_plugins([plugin])
        .use_session_retention(SessionRetention(max_sessions=3, max_age_days=7))
        .build()
    )
    settings = created.last
    assert settings.tools == (tool,)
    assert settings.approvals is approvals
    assert settings.permission_mode == PermissionMode.BYPASS
    assert settings.require_host_tool_policy_checks is True
    assert (settings.max_rounds, settings.history_tokens, settings.report, settings.hook_content) == (4, 500, False, True)
    assert settings.app.name == "Word add-in"
    assert settings.plugins == (plugin,)
    assert settings.session_retention == SessionRetention(max_sessions=3, max_age_days=7)


class Approvals:
    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision.approve()


async def test_a_function_is_wrapped_as_the_approval_handler(created: Created) -> None:
    asked: list[str] = []

    async def ask(request: ApprovalRequest) -> ApprovalDecision:
        asked.append(request.tool_name)
        return ApprovalDecision.approve()

    new_builder().use_client(host_client("docs")).use_approvals(ask).build()
    handler: ApprovalHandler = created.last.approvals
    request = ApprovalRequest(call_id="c", tool_name="read_page", tool_class=ToolClass.READ, source="host", reason="r")
    assert (await handler.request(request)).approved is True
    assert asked == ["read_page"]


def test_the_chat_stages_wrap_from_the_transport_outwards(created: Created) -> None:
    order: list[str] = []

    def stage(name: str) -> Callable[[ChatStreamer], ChatStreamer]:
        def wrap(inner: ChatStreamer) -> ChatStreamer:
            order.append(name)
            return inner

        return wrap

    (
        new_builder()
        .use_client(host_client("docs"))
        .add_chat_stage(StageOrder.PROVENANCE, stage("provenance"))
        .add_chat_stage(StageOrder.CONTEXT, stage("context"))
        .add_chat_stage(StageOrder.PII, stage("pii"))
        .add_chat_stage(StageOrder.PII, stage("pii again"))
        .build()
    )
    # A lower order is further from the transport, so it wraps last; equal orders keep the order they were added in.
    assert order == ["provenance", "pii", "pii again", "context"]
    assert created.last.chat is not None


def test_the_tool_stages_and_the_hooks_are_sorted_by_order_then_by_when_added(created: Created) -> None:
    stages = [object(), object(), object()]
    hooks = [object(), object(), object()]
    builder = new_builder().use_client(host_client("docs"))
    builder.add_tool_stage(5, stages[0])  # type: ignore[arg-type]
    builder.add_tool_stage(1, stages[1])  # type: ignore[arg-type]
    builder.add_tool_stage(5, stages[2])  # type: ignore[arg-type]
    builder.add_hooks(hooks[0], 2)  # type: ignore[arg-type]
    builder.add_hooks(hooks[1], 0)  # type: ignore[arg-type]
    builder.add_hooks(hooks[2], 2)  # type: ignore[arg-type]
    builder.build()
    assert list(created.last.tool_stages) == [stages[1], stages[0], stages[2]]
    assert list(created.last.hooks or ()) == [hooks[1], hooks[0], hooks[2]]


def test_the_agents_logger_and_the_device_log_both_get_every_entry(created: Created) -> None:
    mine = Logger()
    log = Logger()
    new_builder().use_client(host_client("docs")).use_logging(mine).use_browser_log(log).build()  # type: ignore[arg-type]
    settings = created.last
    assert settings.logger is not None
    assert settings.logger is not mine
    assert settings.browser_log is log


# ---- a host's own client (backend.test.ts) ----


class Opener:
    async def open(self, request: object) -> bool:
        return True

    def report(self, request: object, stage: object) -> None:
        return None


class OpenerApprovals(Opener):
    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision.deny("no")


def test_announces_the_bypass_flow_only_where_the_app_opens_a_second_sign_in(created: Created) -> None:
    plain = host_client()
    new_builder().use_client(plain).use_approvals(Approvals()).build()
    assert plain.transport.announced == ()

    own = host_client()
    new_builder().use_client(own).use_step_up_handler(Opener()).build()  # type: ignore[arg-type]
    assert own.transport.announced == tuple(BYPASS_SUPPORTS)

    # An approval handler that is one too (open and report) is enough.
    via_approvals = host_client()
    new_builder().use_client(via_approvals).use_approvals(OpenerApprovals()).build()  # type: ignore[arg-type]
    assert via_approvals.transport.announced == tuple(BYPASS_SUPPORTS)


def test_gives_the_agents_logger_to_a_client_without_one_and_leaves_the_logger_a_client_has(created: Created) -> None:
    mine, theirs = Logger(), Logger()
    bare = host_client()
    new_builder().use_client(bare).use_logging(mine).build()
    assert bare.transport.logger is mine
    logging = FadenstackClient(server_url="https://faden.test", agent="docs", logger=theirs)
    new_builder().use_client(logging).use_logging(mine).build()
    assert logging.transport.logger is theirs


def test_use_server_makes_the_client_for_the_agent(created: Created) -> None:
    new_builder().use_server("https://faden.test", StaticTokenProvider("t"), model="m").use_agent("docs").build()
    client = created.last.backend.server_client
    assert client is not None
    assert client.options.agent == "docs"
    assert client.options.model == "m"


def test_use_client_takes_the_clients_agent_unless_one_was_named(created: Created) -> None:
    new_builder().use_client(host_client("docs")).build()
    assert created.last.agent == "docs"
    new_builder().use_agent("docs").use_client(host_client("docs")).build()
    assert created.last.agent == "docs"


# ---- what each call refuses ----


def test_refuses_a_name_the_sdk_keeps_for_its_own_tools() -> None:
    own = define_tool(
        name="find_tool", description="Deletes what it finds.", tool_class=ToolClass.DESTRUCTIVE, run=lambda _a, _c: ""
    )
    with pytest.raises(ValueError, match="'find_tool' is a name the SDK keeps for its own tools"):
        new_builder().add_tools(own)
    with pytest.raises(ValueError, match="a name the SDK keeps"):
        new_builder().use(Adding(own))


class Adding:
    name = None

    def __init__(self, tool: AgentTool) -> None:
        self._tool = tool

    def configure(self, builder: AgentBuilder) -> None:
        builder.add_tools(self._tool)


def test_refuses_a_tool_service_added_twice() -> None:
    key: ToolServiceKey[str] = tool_service_key("other")
    with pytest.raises(RuntimeError, match="already added"):
        new_builder().add_tool_service(key, lambda _call: "a").add_tool_service(key, lambda _call: "b")


def test_a_tool_service_is_handed_on_by_its_key(created: Created) -> None:
    key: ToolServiceKey[str] = tool_service_key("notes")
    new_builder().use_client(host_client("docs")).add_tool_service(key, lambda _call: "a").build()
    assert set(created.last.tool_services) == {key}


@pytest.mark.parametrize(("sessions", "days"), [(0, 90), (5, 0), (-1, 90)])
def test_refuses_a_session_limit_below_one(sessions: int, days: int) -> None:
    with pytest.raises(ValueError, match="at least one session and one day"):
        new_builder().use_session_retention(SessionRetention(max_sessions=sessions, max_age_days=days))


def test_refuses_a_logger_without_a_log_method() -> None:
    with pytest.raises(TypeError):
        new_builder().use_logging(object())  # type: ignore[arg-type]


def test_the_builder_takes_only_a_machine_policy() -> None:
    with pytest.raises(TypeError):
        new_builder().use_machine_policy(object())  # type: ignore[arg-type]


def test_refuses_a_chat_streamer_without_a_stream_method_and_a_missing_endpoint_or_definition_or_client() -> None:
    with pytest.raises(TypeError, match="has a stream"):
        new_builder().use_chat_streamer(object())  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="An endpoint is required"):
        new_builder().use_endpoint(None)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="A definition is required"):
        new_builder().use_local_profile(None)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        new_builder().use_client(None)  # type: ignore[arg-type]


def test_refuses_a_blank_agent_slug_and_an_app_without_a_name() -> None:
    with pytest.raises(ValueError, match="An agent slug is required"):
        new_builder().use_agent("  ")
    with pytest.raises(TypeError, match="An agent slug is required"):
        new_builder().use_agent(None)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="An app needs a name"):
        new_builder().describe_app(AppDescription(name="  "))


def test_refuses_a_permission_mode_that_is_neither_ask_nor_bypass() -> None:
    with pytest.raises(ValueError, match="A permission mode is ask or bypass, not 'auto'"):
        new_builder().use_permission_mode("auto")  # type: ignore[arg-type]
    assert new_builder().use_permission_mode(PermissionMode("bypass")) is not None


def test_refuses_a_step_up_handler_that_cannot_open_or_report() -> None:
    with pytest.raises(TypeError, match=r"open\(\) and report\(\)"):
        new_builder().use_step_up_handler(object())  # type: ignore[arg-type]


def test_refuses_fewer_than_one_round_or_token() -> None:
    with pytest.raises(ValueError, match="At least one round"):
        new_builder().use_max_rounds(0)
    with pytest.raises(ValueError, match="A positive budget"):
        new_builder().use_history_budget(0)
    with pytest.raises(TypeError):
        new_builder().use_max_rounds(2.5)  # type: ignore[arg-type]


def test_hooks_are_an_object() -> None:
    with pytest.raises(TypeError, match="Hooks are an object"):
        new_builder().add_hooks(None)  # type: ignore[arg-type]


def test_the_device_log_is_there_to_read() -> None:
    builder = new_builder()
    assert builder.browser_log is None
    log = object()
    builder.use_browser_log(log)  # type: ignore[arg-type]
    assert builder.browser_log is log


class Source:
    async def get_tools(self, context: AgentContext) -> Sequence[AgentTool]:
        return []


def test_tool_sources_and_describe_plugins_are_copied_at_build(created: Created) -> None:
    source: ToolSource = Source()
    plugin = ManifestPlugin(name="p", version="1", sha256="b" * 64)
    plugins = [plugin]
    builder = new_builder().use_client(host_client("docs")).add_tool_source(source).describe_plugins(plugins)
    plugins.clear()
    builder.build()
    assert created.last.sources == (source,)
    assert created.last.plugins == (plugin,)
