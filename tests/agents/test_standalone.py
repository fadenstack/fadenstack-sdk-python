"""An agent on the person's own endpoint. Port of the .NET `StandaloneAgentTests`. TypeScript: `test/standalone.test.ts`. Every
case here runs the whole agent.

Not here: the three cases of "the notice for a standalone agent without the provenance module", the five of "the build rules" and
the builder-only parts of "the instructions" (what `build()` hands to the agent) run without one and are in `test_builder_unit.py`
(`test_the_notice_*`, `test_refuses_a_server_and_an_endpoint_together`, `test_needs_a_local_profile_for_an_endpoint`,
`test_takes_one_model_only_and_a_local_profile_only_with_an_endpoint`, `test_takes_the_slug_from_the_definition`,
`test_still_refuses_two_tools_of_one_name_and_the_governed_path_keeps_its_errors`, `test_the_instructions_*`).

Adaptations: the fake endpoint's `fetch` is its `transport`. TypeScript's `vi.stubGlobal("fetch", ...)` that fails when a request
leaves the endpoint's own transport has no counterpart: every request of the SDK goes through an `httpx2` transport that the
case passes, and the fake gateway that must receive nothing records every request (`gateway.requests`). The data guard case
counts the
folders the stores made where TypeScript counts IndexedDB databases
(`test_keeps_a_standalone_agents_stores_apart_from_the_shared_base_and_from_a_governed_users`).
`useLogging`'s `console` is not involved.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approval_store import MemoryApprovalStore
from fadenstack.agents.approvals import ApprovalDecision
from fadenstack.agents.backend import AgentConnection
from fadenstack.agents.builder import AgentBuilder, AppDescription
from fadenstack.agents.definition import AgentDefinition
from fadenstack.agents.local_backend import LocalProfileOptions
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.agents.stages import AgentContext, StageOrder
from fadenstack.agents.tools import define_tool
from fadenstack.client import (
    AnswerScope,
    ChatMessage,
    ChatOptions,
    ChatStreamer,
    ChatUpdate,
    EndpointDialect,
    EndpointReport,
    EndpointServer,
    GrantRequest,
    JsonSchema,
    ModelEndpoint,
    StaticTokenProvider,
    ToolClass,
    ToolMode,
)
from fadenstack.client.chat.types import FinishUpdate, ReasoningEffort, TextUpdate
from fadenstack.client.endpoints.endpoint_check import EndpointReportData
from fadenstack.client.endpoints.text_watermarks import EndpointWatermarkStatus, TextWatermark
from fadenstack.client.grants import GrantKind
from fadenstack.client.resources.agent import HostToolCheck, HostToolDecisionKind, HostToolOrigin, HostToolPhase
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent, FakeGateway, FakeReply, OpenAiFake

from ..client.signed_in import signed_in
from .agent_level_support import kept_id
from .grant_helpers import isolated_root  # noqa: F401  # pyright: ignore[reportUnusedImport]
from .helpers import PAGE_CONTRACT, Pages, setup
from .my_data_support import PROTECTOR

DEFINITION: dict[str, Any] = {
    "slug": "docs-assistant",
    "name": "Docs assistant",
    "version": {
        "instructions": "You are the docs assistant.",
        "host_tool_contract": [
            {"name": "read_page", "risk": "read"},
            {"name": "add_comment", "risk": "write"},
            {"name": "stamp", "risk": "mystery"},
        ],
        "ui": {"greeting": "Hello there."},
    },
}

LOCAL = "http://localhost:11434/v1"


def _page(args: dict[str, object]) -> int:
    page = args["page"]
    assert isinstance(page, int)
    return page


read_page = define_tool(
    name="read_page",
    description="Reads a page.",
    tool_class=ToolClass.READ,
    parameters=JsonSchema(type="object", properties={"page": JsonSchema(type="integer")}, required=["page"]),
    run=lambda args, _context: f"Page {_page(args)}: hello",
)
add_comment = define_tool(
    name="add_comment",
    description="Adds a comment.",
    tool_class=ToolClass.WRITE,
    parameters=JsonSchema(type="object", properties={"text": JsonSchema(type="string")}, required=["text"]),
    run=lambda _args, _context: "added",
)
stamp = define_tool(name="stamp", description="Stamps.", tool_class=ToolClass.READ, run=lambda _args, _context: "stamped")


def definition_of(definition: dict[str, Any]) -> AgentDefinition:
    return AgentDefinition.from_json(json.dumps(definition))


def standalone(
    *,
    base: str = LOCAL,
    own: str | None = None,
    definition: dict[str, Any] | None = None,
    endpoint: dict[str, Any] | None = None,
) -> tuple[AgentBuilder, OpenAiFake]:
    """A standalone builder on a fake endpoint, with stores of its own in memory."""
    fake = OpenAiFake()
    options: dict[str, Any] = {
        "base_url": base,
        "model": "qwen3:14b",
        "dialect": EndpointDialect.OLLAMA,
        "transport": fake.transport,
    }
    options.update(endpoint or {})
    builder = (
        FadenstackAgent.create_builder()
        .use_endpoint(ModelEndpoint(**options))
        .use_local_profile(definition_of(definition if definition is not None else DEFINITION), own)
        .use_session_store(MemorySessionStore())
        .use_approval_store(MemoryApprovalStore())
    )
    return builder, fake


def chats(fake: OpenAiFake) -> list[Any]:
    return [r for r in fake.requests if r.url.path.endswith("/chat/completions")]


def seeing(see: Callable[[ChatOptions | None], None]) -> Callable[[ChatStreamer], ChatStreamer]:
    """A stage that tells what the options it was given say."""

    def wrap(inner: ChatStreamer) -> ChatStreamer:
        class Seeing:
            def stream(self, messages: Sequence[ChatMessage], options: ChatOptions | None = None) -> AsyncIterator[ChatUpdate]:
                see(options)
                return inner.stream(messages, options)

        return Seeing()

    return wrap


class HostStreamer:
    """A host's own model: it answers "echo", and notices a close."""

    def __init__(self) -> None:
        self.closed = 0
        self.calls = 0

    async def stream(self, messages: Sequence[ChatMessage], options: ChatOptions | None = None) -> AsyncIterator[ChatUpdate]:
        self.calls += 1
        yield TextUpdate(text="echo")
        yield FinishUpdate(reason="stop")

    def close(self) -> None:
        self.closed += 1


class TestTheInstructionsAboveTheStages:
    async def test_go_first_the_definitions_then_the_persons_own_and_the_stages_see_them(self) -> None:
        builder, fake = standalone(own="  Answer in German.  ")
        seen: list[str | None] = []
        agent = builder.add_chat_stage(StageOrder.CUSTOM, seeing(lambda o: seen.append(o.instructions if o else None))).build()

        session = await agent.start_session()
        await session.send("Hi")

        assert seen == ["You are the docs assistant.\n\nAnswer in German."]
        messages = chats(fake)[0].json()["messages"]
        assert messages[0] == {"role": "system", "content": "You are the docs assistant.\n\nAnswer in German."}
        assert messages[1]["role"] == "user"

    async def test_are_the_definitions_alone_without_the_persons_and_the_persons_alone_without_the_definitions(self) -> None:
        builder, fake = standalone(definition={"slug": "docs-assistant"}, own="Be brief.")
        await (await builder.build().start_session()).send("Hi")
        assert chats(fake)[0].json()["messages"][0]["content"] == "Be brief."

        bare, bare_fake = standalone(definition={"slug": "docs-assistant"})
        await (await bare.build().start_session()).send("Hi")
        assert [m["role"] for m in chats(bare_fake)[0].json()["messages"]] == ["user"]

    async def test_are_counted_in_the_history_budget(self) -> None:
        long = "i" * (4 * 900)  # about 900 tokens

        async def run(instructions: str) -> list[str]:
            builder, fake = standalone(
                definition={**DEFINITION, "version": {**DEFINITION["version"], "instructions": instructions}}
            )
            agent = builder.use_history_budget(1000).build()
            session = await agent.start_session()
            fake.answers.append(OpenAiFake.text("a" * (4 * 200)))
            await session.send("q" * (4 * 50))  # turn 1: about 250 tokens in all
            await session.send("Second?")
            return [m["content"] for m in chats(fake)[-1].json()["messages"]]

        # 900 of the 1000 tokens go to the instructions, so turn 1 no longer fits beside them; without the reserve it would.
        assert await run(long) == [long, "Second?"]
        assert await run("Hi.") == ["Hi.", "q" * 200, "a" * 800, "Second?"]

    async def test_are_not_set_on_the_device_with_a_server_whose_gateway_adds_the_agents(self) -> None:
        seen: list[str | None] = ["unset"]

        def see(options: ChatOptions | None) -> None:
            seen[0] = options.instructions if options is not None else None

        s = await setup({}, configure=lambda b: b.add_chat_stage(StageOrder.CUSTOM, seeing(see)))
        await (await s.agent.start_session()).send("Hi")

        assert seen[0] is None
        assert not any(m["role"] == "system" for m in s.gateway.model_calls[0].messages)


class TestTheLocalProfile:
    async def test_comes_from_the_definition_with_no_server_parts(self) -> None:
        builder, _fake = standalone()
        agent = builder.build()
        await agent.start()

        assert agent.connection == AgentConnection.STANDALONE
        assert agent.server_client is None
        with pytest.raises(RuntimeError, match="no Fadenstack server"):
            _ = agent.client
        assert agent.endpoint_url is not None
        assert str(agent.endpoint_url) == LOCAL
        p = agent.profile
        assert (p.slug, p.name, p.model, p.version, p.draft) == ("docs-assistant", "Docs assistant", "qwen3:14b", None, False)
        assert (p.images, p.skills, p.features, p.edition, p.required_client_modules, p.server_tools) == (
            False,
            False,
            [],
            "standalone",
            [],
            None,
        )
        assert p.principal is not None
        assert (p.principal.tenant_id, p.principal.user_id, p.principal.agent_id, p.principal.device_id) == (
            "standalone",
            "standalone",
            "docs-assistant",
            None,
        )
        assert (p.tool_modes.default, p.tool_modes.ceiling, p.tool_modes.max) == ("ask", "auto", "auto")
        assert p.ui["greeting"] == "Hello there."
        assert p.ui["model_residency"] == "private"
        assert (p.local_mcp.mode, p.local_skills.mode if p.local_skills else None, p.user.language) == ("disable", "allow", None)
        assert p.approvals is None
        assert p.instructions_sha256 is not None
        assert len(p.instructions_sha256) == 64
        assert agent.ceiling == "auto"
        assert agent.bypass_offered is False
        assert agent.grants.available is False
        assert await agent.list_server_tools() == []
        assert await agent.list_skills() == []

    async def test_takes_the_persons_settings_local_mcp_on_local_skills_off_vision_said(self) -> None:
        builder, _fake = standalone()
        agent = builder.use_local_profile(
            definition_of(DEFINITION), None, LocalProfileOptions(local_mcp=True, local_skills=False, vision=True)
        ).build()
        await agent.start()
        p = agent.profile
        assert p.local_mcp.mode == "allow"
        assert p.local_skills is not None
        assert p.local_skills.mode == "disable"
        assert p.vision is True

    @pytest.mark.parametrize(
        ("base", "residency"),
        [
            ("https://203.0.113.5/v1", "external"),
            ("https://api.example.com/v1", "external"),
            ("http://192.168.1.20:8000/v1", "private"),
            ("http://localhost:11434/v1", "private"),
            ("http://[::1]:11434/v1", "private"),
            ("http://127.0.0.1:11434/v1", "private"),
        ],
    )
    async def test_sets_the_models_residency_from_the_endpoints_address(self, base: str, residency: str) -> None:
        builder, _fake = standalone(base=base, endpoint={"allow_plain_http_in_lan": True})
        agent = builder.build()
        await agent.start()
        assert agent.profile.ui["model_residency"] == residency

    async def test_a_hosts_own_chat_streamer_is_external_and_is_never_closed_by_the_agent(self) -> None:
        streamer = HostStreamer()
        agent = (
            FadenstackAgent.create_builder()
            .use_chat_streamer(streamer)
            .use_local_profile(definition_of(DEFINITION))
            .use_session_store(MemorySessionStore())
            .use_approval_store(MemoryApprovalStore())
            .build()
        )
        await agent.start()
        assert agent.profile.ui["model_residency"] == "external"
        assert agent.profile.model is None
        assert agent.endpoint_url is None

        result = await (await agent.start_session()).send("Hi")
        assert result.text == "echo"
        await agent.dispose()
        assert streamer.closed == 0  # the host's own streamer is left as it is
        assert streamer.calls == 1

    async def test_an_unknown_risk_asks_and_without_a_contract_every_tool_asks(self) -> None:
        builder, _fake = standalone()
        agent = builder.add_tools(read_page, add_comment, stamp).build()
        await agent.start()
        by_name = {t.name: t for t in agent.tools}
        assert by_name["stamp"].tool_class == "unknown"
        assert by_name["read_page"].tool_class == "read"
        assert by_name["add_comment"].tool_class == "write"

        bare = standalone(definition={"slug": "docs-assistant"})[0].add_tools(read_page, add_comment, stamp).build()
        await bare.start()
        assert [t.tool_class for t in bare.tools] == ["unknown", "unknown", "unknown"]

    async def test_gives_a_tool_source_no_server_client(self) -> None:
        seen: dict[str, Any] = {}

        class Source:
            async def get_tools(self, context: AgentContext) -> list[Any]:
                seen["connection"] = context.connection
                seen["server"] = context.server_client
                try:
                    _ = context.client
                    seen["threw"] = False
                except RuntimeError:
                    seen["threw"] = True
                return []

        agent = standalone()[0].add_tool_source(Source()).build()
        await agent.start()
        assert seen == {"connection": "standalone", "server": None, "threw": True}
        # a refresh builds the context again: it must not read the client
        agent.clock = lambda: datetime.now(UTC) + timedelta(seconds=120)
        await agent.refresh_profile()
        assert agent.context.connection == "standalone"
        with pytest.raises(RuntimeError, match="no Fadenstack server"):
            _ = agent.context.client

    async def test_has_no_events_no_manifest_and_no_grants_to_send_anywhere(self) -> None:
        builder, fake = standalone()
        agent = builder.add_tools(read_page).describe_app(AppDescription(name="Docs add-in")).build()
        await agent.start()
        await agent.flush()
        with pytest.raises(RuntimeError, match="no grants"):
            await agent.backend.create_grant(GrantRequest(kind=GrantKind.BYPASS, minutes=5))
        with pytest.raises(RuntimeError, match="second sign-in"):
            await agent.backend.start_step_up()
        with pytest.raises(RuntimeError, match="gateway approval"):
            await agent.backend.answer_approval("a", True, AnswerScope.ONCE)
        decision = await agent.backend.check_host_tool(
            HostToolCheck(
                name="x",
                arguments={},
                tool_mode=ToolMode.ASK,
                origin=HostToolOrigin.MODEL_TOOL,
                phase=HostToolPhase.PREPARE,
                schema_sha256="0" * 64,
                conversation_id="c",
                turn_id="t",
            )
        )
        assert decision.decision == HostToolDecisionKind.DENY
        assert fake.requests == []


class TestTheUsersLanguage:
    async def test_is_kept_in_memory_for_the_run_and_a_bad_tag_is_refused(self) -> None:
        agent = standalone()[0].build()
        await agent.start()
        assert agent.profile.user.language is None

        assert await agent.set_user_language("de") == "de"
        assert agent.profile.user.language == "de"
        assert await agent.set_user_language(" zh-Hans ") == "zh-Hans"
        with pytest.raises((TypeError, ValueError)):
            await agent.set_user_language("de; drop")
        with pytest.raises((TypeError, ValueError)):
            await agent.set_user_language("x" * 36)
        assert await agent.set_user_language(None) is None
        assert await agent.set_user_language("  ") is None
        assert agent.profile.user.language is None

    async def test_stays_on_the_device_in_the_store_the_app_passes_which_the_next_agent_reads(self) -> None:
        kept: list[str | None] = [None]

        class Store:
            def read(self) -> str | None:
                return kept[0]

            def write(self, language: str | None) -> None:
                kept[0] = language

        options = LocalProfileOptions(language_store=Store())
        first = standalone()
        agent = first[0].use_local_profile(definition_of(DEFINITION), None, options).build()
        await agent.start()
        assert agent.profile.user.language is None
        await agent.set_user_language("de")
        assert kept[0] == "de"

        following = standalone()
        again = following[0].use_local_profile(definition_of(DEFINITION), None, options).build()
        await again.start()
        assert again.profile.user.language == "de"
        assert [first[1].requests, following[1].requests] == [[], []]  # nothing to any endpoint for it
        await again.set_user_language(None)
        assert kept[0] is None

    async def test_reads_an_unreadable_or_an_invalid_stored_tag_as_none(self) -> None:
        class Throwing:
            def read(self) -> str | None:
                raise RuntimeError("denied")

            def write(self, language: str | None) -> None:
                return None

        class Invalid:
            async def read(self) -> str | None:
                return "not a tag!"

            def write(self, language: str | None) -> None:
                return None

        for store in (Throwing(), Invalid()):
            agent = (
                standalone()[0]
                .use_local_profile(definition_of(DEFINITION), None, LocalProfileOptions(language_store=store))
                .build()
            )
            await agent.start()
            assert agent.profile.user.language is None


def folders(root: Path) -> list[str]:
    """The folders of the stores, below the data root, as `/`-joined paths: what each person's stores made."""
    found: list[str] = []
    for current, names, _files in os.walk(root):
        for name in names:
            found.append(os.path.relpath(os.path.join(current, name), root).replace(os.sep, "/"))
    return sorted(found)


class TestTheDataGuard:
    async def test_keeps_a_standalone_agents_stores_apart_from_the_shared_base_and_from_a_governed_users(
        self, tmp_path: Path
    ) -> None:
        # TypeScript has no adoption: an older SDK's shared databases are never moved to anyone. Here the stores are folders
        # (the .NET layout, PORTING.md section 1): the shared ones, and one per person below `users`.
        def model(_request: Any) -> FakeReply:
            return FakeReply(text="Hi.")

        # A transcript goes to disk only encrypted (`_settle_stores`): a Linux or macOS runner without a key store would keep
        # every chat in memory, so each agent here gets a protector that encrypts.
        # An older SDK's chats, in the shared folders (a gateway that names no user).
        old = FakeGateway(model=model, agents=[FakeAgent(slug="docs", contract=list(PAGE_CONTRACT))])
        client = await signed_in(old, "docs")
        older = (
            FadenstackAgent.create_builder().use_client(client).use_secret_protector(PROTECTOR).add_tools(Pages().read).build()
        )
        await (await older.start_session(ToolMode.ASK)).send("old chat")
        await older.dispose()
        before = folders(tmp_path / "data")

        # A standalone start: its stores are its own, and the shared ones are neither read nor moved.
        fake = OpenAiFake()

        def own_agent() -> FadenstackAgent:
            return (
                FadenstackAgent.create_builder()
                .use_endpoint(ModelEndpoint(base_url=LOCAL, model="m", transport=fake.transport))
                .use_local_profile(definition_of(DEFINITION))
                .use_secret_protector(PROTECTOR)
                .build()
            )

        own = own_agent()
        await own.start()
        assert await own.list_sessions() == []
        await (await own.start_session()).send("standalone chat")
        assert len(await own.list_sessions()) == 1
        await own.dispose()
        after_own = folders(tmp_path / "data")
        assert [f for f in after_own if f not in before] != []
        assert all(f == "users" or f.startswith("users/standalone") for f in after_own if f not in before)

        # A governed person who signs in later gets a folder of their own and never sees the standalone chat. Unlike TypeScript,
        # the first named user adopts what an older SDK kept in the shared folders (the .NET behaviour, `adopt_user_data`).
        named = FakeGateway(model=model, principal=True, agents=[FakeAgent(slug="docs", contract=list(PAGE_CONTRACT))])
        governed = await signed_in(named, "docs")
        anna = (
            FadenstackAgent.create_builder().use_client(governed).use_secret_protector(PROTECTOR).add_tools(Pages().read).build()
        )
        await anna.start()
        assert [info.title for info in await anna.list_sessions()] == ["old chat"]
        await anna.dispose()
        governed_folder = os.path.relpath(paths.user_folder(kept_id("user-1")), paths.data_root()).replace(os.sep, "/")  # noqa: ASYNC240
        assert governed_folder.startswith("users/s.")  # the server's person, apart per server
        assert any(f.startswith(governed_folder) for f in folders(tmp_path / "data"))

        # The standalone chat is still in its own folder, and nobody else's.
        back = own_agent()
        assert [info.title for info in await back.list_sessions()] != ["old chat"]
        assert len(await back.list_sessions()) == 1
        await back.dispose()


class TestATurnOnTheEndpoint:
    async def test_runs_a_tool_call_against_the_endpoint_and_nothing_is_sent_to_us_or_anyone_else(self) -> None:
        reached: list[str] = []
        builder, fake = standalone()

        def intercept(request: Any) -> None:
            reached.append(f"{request.url.scheme}://{request.url.host}:{request.url.port}")

        fake.intercept = intercept
        gateway = FakeGateway(agents=[FakeAgent(slug="docs-assistant")])  # must receive nothing
        fake.answers.extend([OpenAiFake.calls(("call-1", "read_page", '{"page":3}')), OpenAiFake.text("Page 3 says hello.")])
        agent = builder.add_tools(read_page, add_comment, stamp).build()

        session = await agent.start_session()
        result = await session.send("What does page 3 say?")
        await agent.flush()
        await agent.dispose()

        assert (result.outcome, result.text) == ("completed", "Page 3 says hello.")
        assert len(reached) > 0
        assert set(reached) == {"http://localhost:11434"}
        assert [f"{r.method} {r.url.path}" for r in fake.requests] == ["POST /v1/chat/completions", "POST /v1/chat/completions"]
        tool = next((m for m in fake.requests[1].json()["messages"] if m["role"] == "tool"), None)
        assert tool is not None
        assert tool["tool_call_id"] == "call-1"
        assert gateway.requests == []
        # no header of the gateway's, no field of the gateway's
        for request in fake.requests:
            assert [h for h in request.headers if h.lower().startswith("x-faden-")] == []
            assert "session_id" not in request.json()

    async def test_asks_before_a_write_tool_and_a_decline_never_reaches_anything_but_the_endpoint(self) -> None:
        builder, fake = standalone()
        fake.answers.extend([OpenAiFake.calls(("call-1", "add_comment", '{"text":"hi"}')), OpenAiFake.text("I did not add it.")])
        asked: list[str] = []

        async def deny(request: Any) -> ApprovalDecision:
            asked.append(request.tool_name)
            return ApprovalDecision.deny()

        agent = builder.add_tools(read_page, add_comment, stamp).use_approvals(deny).build()

        session = await agent.start_session()
        result = await session.send("Add a comment.")

        assert asked == ["add_comment"]
        assert result.outcome == "tool_denied"
        assert [r.url.path for r in fake.requests] == ["/v1/chat/completions", "/v1/chat/completions"]

    async def test_runs_a_write_tool_the_person_allowed(self) -> None:
        builder, fake = standalone()
        fake.answers.extend([OpenAiFake.calls(("call-1", "add_comment", '{"text":"hi"}')), OpenAiFake.text("Added.")])

        async def approve(_request: Any) -> ApprovalDecision:
            return ApprovalDecision.approve()

        agent = builder.add_tools(read_page, add_comment, stamp).use_approvals(approve).build()
        result = await (await agent.start_session()).send("Add a comment.")
        assert (result.outcome, result.text) == ("completed", "Added.")


class TestTheEndpointsWatermarkRecordedPerAnswer:
    async def test_each_answer_records_what_the_endpoint_did_about_its_watermark_and_a_servers_answer_records_none(self) -> None:
        builder, fake = standalone()
        fake.chat_headers["x-watermark"] = "false"
        agent = builder.build()
        session = await agent.start_session()
        await session.send("Hi")

        assert agent.endpoint_watermark is not None
        assert agent.endpoint_watermark.status == "Never"
        assert agent.endpoint_watermark.requested is False
        answer = next(e for e in session.transcript if e.type == "assistant.message")
        assert answer.data["endpoint_marking"] == {
            "status": "Never",
            "requested": False,
            "confirmed": False,
            "deterministic": False,
        }

        # Without the server's word the key is absent, as .NET leaves out a null.
        silent = standalone()
        other = silent[0].build()
        s2 = await other.start_session()
        await s2.send("Hi")
        marking = cast("dict[str, Any]", next(e for e in s2.transcript if e.type == "assistant.message").data["endpoint_marking"])
        assert "confirmed" not in marking

        governed = await setup({"model": lambda _r: FakeReply(text="Hi.")})  # pyright: ignore[reportUnknownLambdaType]
        g = await governed.agent.start_session()
        await g.send("Hi")
        assert governed.agent.endpoint_watermark is None
        assert "endpoint_marking" not in next(e for e in g.transcript if e.type == "assistant.message").data

    async def test_the_status_is_the_checks_report_when_the_app_gave_one_else_the_sourced_table(self) -> None:
        builder, _fake = standalone(base="https://api.anthropic.com/v1", endpoint={"key": StaticTokenProvider("k")})
        marking = builder.build().endpoint_watermark
        assert marking is not None
        assert marking.status == "Marks"
        host = (
            FadenstackAgent.create_builder()
            .use_chat_streamer(HostStreamer())
            .use_local_profile(definition_of(DEFINITION))
            .build()
        )
        assert host.endpoint_watermark is not None
        assert host.endpoint_watermark.status == "Unknown"

    async def test_deterministic_sampling_is_said_in_the_record(self) -> None:
        builder, fake = standalone()

        def deterministic(inner: ChatStreamer) -> ChatStreamer:
            class Zero:
                def stream(
                    self, messages: Sequence[ChatMessage], options: ChatOptions | None = None
                ) -> AsyncIterator[ChatUpdate]:
                    return inner.stream(messages, replace(options or ChatOptions(), temperature=0))

            return Zero()

        agent = builder.add_chat_stage(StageOrder.CUSTOM, deterministic).build()
        session = await agent.start_session()
        await session.send("Hi")
        assert len(fake.requests) == 1
        marking = cast(
            "dict[str, Any]", next(e for e in session.transcript if e.type == "assistant.message").data["endpoint_marking"]
        )
        assert marking["deterministic"] is True


def report_with(thinks_when_off: bool | None, dialect: str, effort_levels: bool | None = None) -> EndpointReport:
    return EndpointReport.of(
        EndpointReportData(
            base_url=LOCAL,
            model="gpt-oss:20b",
            checked_at=datetime.fromtimestamp(0, UTC),
            server=EndpointServer.OLLAMA,
            server_version=None,
            dialect=dialect,
            reachable=True,
            key_accepted=True,
            models=("gpt-oss:20b",),
            chat=True,
            usage=True,
            tool_calls=True,
            vision=None,
            thinks_when_off=thinks_when_off,
            effort_levels=effort_levels,
            context_length=None,
            model_context_length=None,
            pictures=False,
            watermark=EndpointWatermarkStatus(
                status=TextWatermark.UNKNOWN, source=None, checked=None, requested=False, confirmed=None
            ),
            problems=(),
        )
    )


def with_dialect(dialect: EndpointDialect, report: EndpointReport | None = None) -> tuple[FadenstackAgent, OpenAiFake]:
    fake = OpenAiFake()
    builder = (
        FadenstackAgent.create_builder()
        .use_endpoint(ModelEndpoint(base_url=LOCAL, model="gpt-oss:20b", dialect=dialect, transport=fake.transport), report)
        .use_local_profile(definition_of(DEFINITION))
        .use_session_store(MemorySessionStore())
        .use_approval_store(MemoryApprovalStore())
    )
    return builder.build(), fake


async def levels(dialect: EndpointDialect) -> list[str]:
    agent, _fake = with_dialect(dialect)
    await agent.start()
    return list(agent.reasoning_choices.levels)


class TestTheThinkingMenuOfAStandaloneAgent:
    @pytest.mark.parametrize(
        "dialect", [EndpointDialect.OPEN_AI_COMPATIBLE, EndpointDialect.LM_STUDIO, EndpointDialect.MISTRAL], ids=lambda d: d.name
    )
    async def test_a_dialect_with_no_thinking_switch_offers_no_level(self, dialect: EndpointDialect) -> None:
        assert await levels(dialect) == []

    @pytest.mark.parametrize(
        "dialect",
        [EndpointDialect.OLLAMA, EndpointDialect.OPEN_ROUTER, EndpointDialect.VLLM, EndpointDialect.OPEN_AI],
        ids=lambda d: d.name,
    )
    async def test_a_dialect_with_a_switch_keeps_its_five_levels(self, dialect: EndpointDialect) -> None:
        assert await levels(dialect) == ["auto", "off", "low", "medium", "high"]

    async def test_with_thinks_when_off_true_off_sends_the_lowest_level_low_on_a_reasoning_effort_dialect(self) -> None:
        agent, fake = with_dialect(EndpointDialect.OLLAMA, report_with(True, "ollama"))
        await agent.start()
        assert agent.reasoning_choices.thinks_when_off == "lowest"
        await agent.set_reasoning("off")  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
        await (await agent.start_session()).send("Hi")
        assert chats(fake)[-1].json()["reasoning_effort"] == "low"

    async def test_without_the_flag_off_still_sends_none(self) -> None:
        agent, fake = with_dialect(EndpointDialect.OLLAMA, report_with(False, "ollama"))
        await agent.start()
        assert agent.reasoning_choices.thinks_when_off is None
        await agent.set_reasoning("off")  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
        await (await agent.start_session()).send("Hi")
        assert chats(fake)[-1].json()["reasoning_effort"] == "none"

    async def test_a_model_with_no_levels_that_thinks_anyway_qwen3_4b_offers_auto_and_off_only_and_off_sends_nothing(
        self,
    ) -> None:
        agent, fake = with_dialect(EndpointDialect.OLLAMA, report_with(True, "ollama", False))
        await agent.start()
        assert list(agent.reasoning_choices.levels) == ["auto", "off"]
        assert agent.reasoning_choices.thinks_when_off == "always"
        await agent.set_reasoning("off")  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
        await (await agent.start_session()).send("Hi")
        assert "reasoning_effort" not in chats(fake)[-1].json()

    async def test_a_model_with_no_levels_that_stops_qwen3_8b_off_sends_none_and_a_saved_high_sends_nothing(
        self,
    ) -> None:
        agent, fake = with_dialect(EndpointDialect.OLLAMA, report_with(False, "ollama", False))
        await agent.start()
        assert list(agent.reasoning_choices.levels) == ["auto", "off"]
        assert agent.reasoning_choices.thinks_when_off is None
        await agent.set_reasoning("off")  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
        await (await agent.start_session()).send("Hi")
        assert chats(fake)[-1].json()["reasoning_effort"] == "none"
        # A level picked before the check found none, or set by the app, goes out without the field.
        app = (
            FadenstackAgent.create_builder()
            .use_endpoint(
                ModelEndpoint(base_url=LOCAL, model="qwen3:8b", dialect=EndpointDialect.OLLAMA, transport=fake.transport),
                report_with(False, "ollama", False),
            )
            .use_local_profile(definition_of(DEFINITION))
            .use_reasoning(ReasoningEffort.HIGH)
            .use_session_store(MemorySessionStore())
            .use_approval_store(MemoryApprovalStore())
            .build()
        )
        await (await app.start_session()).send("Hi")
        assert "reasoning_effort" not in chats(fake)[-1].json()

    async def test_a_chat_template_dialect_keeps_the_off_switch_and_says_the_model_thinks_anyway(self) -> None:
        agent, fake = with_dialect(EndpointDialect.VLLM, report_with(True, "vllm"))
        await agent.start()
        assert agent.reasoning_choices.thinks_when_off == "always"
        await agent.set_reasoning("off")  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
        await (await agent.start_session()).send("Hi")
        assert chats(fake)[-1].json()["chat_template_kwargs"] == {"enable_thinking": False}
