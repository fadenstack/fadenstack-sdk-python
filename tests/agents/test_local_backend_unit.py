"""The standalone backend, directly: the profile it makes from the definition and the endpoint check, the language the person
picked, and what it has no server for. TypeScript tests it through a whole agent (`test/standalone.test.ts`, which builds one with
`setup()` of `test/helpers.ts`); `AgentBuilder.use_local_profile` and `FadenstackAgent` are skeletons in this port.

The cases that build a whole standalone agent are in `test_standalone.py` (and `test_user_data.py` for `standaloneKeys`).

Added for the port: every case here.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import httpx2
import pytest

from fadenstack.agents.backend import AgentBackend, AgentConnection
from fadenstack.agents.definition import AgentDefinition
from fadenstack.agents.local_backend import STANDALONE_ID, LocalBackend, LocalBackendSettings, LocalProfileOptions
from fadenstack.client import (
    AnswerScope,
    EndpointCheck,
    EndpointDialect,
    EndpointServer,
    GrantExtension,
    GrantRequest,
    HostToolCheck,
    ModelEndpoint,
    ToolMode,
    bytes_sha256,
)
from fadenstack.client.endpoints.endpoint_check import EndpointReport, EndpointReportData
from fadenstack.client.endpoints.text_watermarks import TextWatermarks
from fadenstack.client.resources.agent import HostToolDecisionKind, HostToolOrigin, HostToolPhase
from fadenstack.client.storage import paths

DEFINITION = AgentDefinition.from_json(
    {
        "slug": "docs",
        "name": "Docs",
        "version": {
            "instructions": "Be brief.",
            "host_tool_contract": [{"name": "read_page", "risk": "read"}, {"name": "mystery"}],
            "ui": {"greeting": "Hello", "reasoning": {"max": "high"}},
        },
    }
)


PLAIN = AgentDefinition.from_json({"slug": "plain", "version": {"ui": {"greeting": "Hi"}}})


class Streamer:
    def stream(self, messages: object, options: object = None) -> object:
        raise NotImplementedError


def backend(
    endpoint: ModelEndpoint | None = None,
    report: EndpointReport | None = None,
    options: LocalProfileOptions | None = None,
    definition: AgentDefinition = DEFINITION,
) -> LocalBackend:
    return LocalBackend(
        LocalBackendSettings(definition=definition, chat=Streamer(), endpoint=endpoint, report=report, options=options)  # type: ignore[arg-type]
    )


async def private(host: str) -> list[str]:
    return ["10.0.0.5"]


async def public(host: str) -> list[str]:
    return ["93.184.216.34"]


def report_of(**changes: object) -> EndpointReport:
    data = {
        "base_url": "http://localhost:11434/v1",
        "model": "qwen3:14b",
        "checked_at": datetime(2026, 12, 1, tzinfo=UTC),
        "server": EndpointServer.OLLAMA,
        "server_version": None,
        "dialect": "ollama",
        "reachable": True,
        "key_accepted": True,
        "models": (),
        "chat": True,
        "usage": True,
        "tool_calls": True,
        "vision": None,
        "thinks_when_off": None,
        "context_length": None,
        "model_context_length": None,
        "pictures": False,
        "watermark": TextWatermarks.for_(EndpointServer.OLLAMA, None, False, None),
        "problems": (),
    }
    return EndpointReport.of(EndpointReportData(**{**data, **changes}))  # type: ignore[arg-type]


def language_file() -> Path:
    return Path(paths.user_folder(STANDALONE_ID), "language")


def kept_text() -> str | None:
    return language_file().read_text(encoding="utf-8") if language_file().exists() else None


def keep_text(text: str) -> None:
    Path(paths.user(STANDALONE_ID), "language").write_text(text, encoding="utf-8")


@pytest.fixture(autouse=True)
def person_folders(tmp_path: Path) -> object:
    with paths.use_root_for_tests(tmp_path / "root") as scope:
        yield scope


def test_is_an_agent_backend_without_a_server() -> None:
    local: AgentBackend = backend()  # type: ignore[assignment]
    assert local.connection == AgentConnection.STANDALONE
    assert local.server_client is None
    assert local.accepts_events is False
    assert isinstance(local.chat, Streamer)


async def test_the_profile_comes_from_the_definition_and_the_endpoint() -> None:
    endpoint = ModelEndpoint(base_url="http://localhost:11434/v1", model="qwen3:14b", dialect=EndpointDialect.OLLAMA)

    profile = await backend(endpoint).get_profile()

    assert (profile.id, profile.slug, profile.name, profile.version, profile.draft) == ("docs", "docs", "Docs", None, False)
    assert (profile.model, profile.vision, profile.images, profile.enabled, profile.skills) == (
        "qwen3:14b",
        None,
        False,
        True,
        False,
    )
    assert profile.instructions_sha256 == await bytes_sha256(b"Be brief.")
    assert [(e.name, e.risk) for e in profile.host_tool_contract] == [("read_page", "read"), ("mystery", None)]
    assert profile.principal is not None
    assert (profile.principal.tenant_id, profile.principal.user_id, profile.principal.agent_id, profile.principal.device_id) == (
        STANDALONE_ID,
        STANDALONE_ID,
        "docs",
        None,
    )
    assert (profile.edition, profile.features, profile.approvals, profile.server_tools) == ("standalone", [], None, None)
    assert (profile.tool_modes.default, profile.tool_modes.ceiling, profile.tool_modes.max) == (
        ToolMode.ASK,
        ToolMode.AUTO,
        ToolMode.AUTO,
    )
    assert (profile.local_mcp.mode, profile.local_skills.mode if profile.local_skills else None) == ("disable", "allow")
    assert profile.ui["greeting"] == "Hello"
    assert profile.ui["model_residency"] == "private"
    assert profile.user.language is None


async def test_the_persons_settings_decide_local_mcp_skills_and_vision() -> None:
    options = LocalProfileOptions(local_mcp=True, local_skills=False, vision=True)

    profile = await backend(options=options).get_profile()

    assert (profile.local_mcp.mode, profile.local_skills.mode if profile.local_skills else None) == ("allow", "disable")
    assert profile.vision is True


async def test_the_checks_report_fills_what_the_person_did_not_say() -> None:
    report = report_of(vision=True, context_length=32768, thinks_when_off=True, model="reported")
    endpoint = ModelEndpoint(base_url="http://localhost:11434/v1", dialect=EndpointDialect.OLLAMA)

    profile = await backend(endpoint, report).get_profile()

    assert (profile.model, profile.vision, profile.context_length, profile.thinks_when_off) == ("reported", True, 32768, True)
    assert (await backend(endpoint, report, LocalProfileOptions(vision=False)).get_profile()).vision is False
    assert (await backend(endpoint, report_of(context_length=0)).get_profile()).context_length is None


async def test_a_hosts_own_streamer_is_external_and_has_no_endpoint() -> None:
    local = backend(definition=PLAIN)

    profile = await local.get_profile()

    assert profile.ui["model_residency"] == "external"
    assert "reasoning" not in profile.ui
    assert profile.model is None
    assert (local.endpoint_url, local.dialect_name, local.server) == (None, None, EndpointServer.UNKNOWN)
    assert local.watermark == TextWatermarks.for_(EndpointServer.UNKNOWN, None, False, None)


@pytest.mark.parametrize(("resolver", "residency"), [(private, "private"), (public, "external")])
async def test_decides_the_residency_by_where_the_name_resolves(resolver: object, residency: str) -> None:
    endpoint = ModelEndpoint(base_url="https://models.example.com/v1", resolve=resolver)  # type: ignore[arg-type]

    profile = await backend(endpoint).get_profile()

    assert profile.ui["model_residency"] == residency


async def test_says_what_the_dialect_says_about_thinking() -> None:
    none = ModelEndpoint(base_url="http://localhost:1/v1", dialect=EndpointDialect.MISTRAL)
    assert (await backend(none, definition=PLAIN).get_profile()).ui["reasoning"] == {"offered": False}

    effort = ModelEndpoint(base_url="http://localhost:1/v1", dialect=EndpointDialect.OLLAMA)
    assert "reasoning" not in (await backend(effort, definition=PLAIN).get_profile()).ui
    thinks = report_of(thinks_when_off=True)
    assert (await backend(effort, thinks, definition=PLAIN).get_profile()).ui["reasoning"] == {"thinks_when_off": "lowest"}

    switch = ModelEndpoint(base_url="http://localhost:1/v1", dialect=EndpointDialect.VLLM)
    assert (await backend(switch, thinks, definition=PLAIN).get_profile()).ui["reasoning"] == {"thinks_when_off": "always"}

    # A model with no levels (qwen3 on Ollama): the check says so, or the dialect does; with levels gone Off cannot go lower.
    no_levels = report_of(effort_levels=False)
    assert (await backend(effort, no_levels, definition=PLAIN).get_profile()).ui["reasoning"] == {"effort_levels": False}
    both = report_of(thinks_when_off=True, effort_levels=False)
    assert (await backend(effort, both, definition=PLAIN).get_profile()).ui["reasoning"] == {
        "thinks_when_off": "always",
        "effort_levels": False,
    }
    bare = ModelEndpoint(base_url="http://localhost:1/v1", dialect=replace(EndpointDialect.OLLAMA, effort_levels=False))
    assert (await backend(bare, definition=PLAIN).get_profile()).ui["reasoning"] == {"effort_levels": False}
    assert "reasoning" not in (await backend(effort, report_of(effort_levels=True), definition=PLAIN).get_profile()).ui


async def test_keeps_what_the_definition_says_about_reasoning_beside_the_dialects_word() -> None:
    endpoint = ModelEndpoint(base_url="http://localhost:1/v1", dialect=EndpointDialect.MISTRAL)

    profile = await backend(endpoint).get_profile()

    assert profile.ui["reasoning"] == {"max": "high", "offered": False}


def test_names_the_endpoint_its_dialect_and_its_server() -> None:
    endpoint = ModelEndpoint(base_url="http://localhost:11434/v1", dialect=EndpointDialect.OLLAMA)
    local = backend(endpoint)

    assert local.endpoint_url == httpx2.URL("http://localhost:11434/v1")
    assert local.dialect_name == "ollama"
    assert local.server == EndpointServer.OLLAMA
    assert backend(ModelEndpoint(base_url="http://localhost:11434/v1")).dialect_name == "openai-compatible"
    assert backend(endpoint, report_of(server=EndpointServer.VLLM)).server == EndpointServer.VLLM
    assert backend(endpoint, report_of(server=EndpointServer.UNKNOWN)).server == EndpointServer.OLLAMA
    assert local.watermark == EndpointCheck.watermark_of(endpoint)


async def test_keeps_the_language_on_the_device_in_the_standalone_folder() -> None:
    local = backend()
    assert (await local.get_profile()).user.language is None

    assert await local.set_user_language("  zh-Hans ") == "zh-Hans"

    assert kept_text() == "zh-Hans"
    assert (await backend().get_profile()).user.language == "zh-Hans"  # another run, or another app
    assert await local.set_user_language(None) is None
    assert kept_text() is None
    assert (await backend().get_profile()).user.language is None


@pytest.mark.parametrize("bad", ["not a tag", "de_DE", "x" * 36, "de;rm"])
async def test_refuses_a_language_that_is_no_tag(bad: str) -> None:
    with pytest.raises(ValueError, match="BCP 47 tag"):
        await backend().set_user_language(bad)


async def test_reads_no_language_from_a_file_that_holds_none() -> None:
    keep_text("not a tag at all")

    assert (await backend().get_profile()).user.language is None


class MemoryStore:
    def __init__(self, kept: str | None = None, fail: bool = False) -> None:
        self.kept = kept
        self.fail = fail
        self.writes: list[str | None] = []

    async def read(self) -> str | None:
        if self.fail:
            raise OSError("The store is gone.")
        return self.kept

    def write(self, language: str | None) -> None:
        self.writes.append(language)
        self.kept = language


async def test_keeps_the_language_in_the_hosts_store_when_it_gave_one() -> None:
    store = MemoryStore(" de ")
    local = backend(options=LocalProfileOptions(language_store=store))

    assert (await local.get_profile()).user.language == "de"
    assert await local.set_user_language("fr") == "fr"
    assert (store.writes, (await local.get_profile()).user.language) == (["fr"], "fr")
    assert await local.set_user_language("") is None
    assert store.writes == ["fr", None]
    assert kept_text() is None


async def test_an_unreadable_store_is_no_language() -> None:
    local = backend(options=LocalProfileOptions(language_store=MemoryStore("de", fail=True)))

    assert (await local.get_profile()).user.language is None


async def test_has_no_events_no_skills_and_no_server_tools() -> None:
    local = backend()

    assert await local.report([]) is None
    assert await local.list_tools() == []
    skills = await local.list_skills()
    assert (skills.available, skills.skills) == (False, [])
    receipt = await local.report_manifest(None)  # type: ignore[arg-type]
    assert (receipt.sha256, receipt.is_new) == ("", False)


async def test_never_allows_a_host_tool_it_cannot_check() -> None:
    check = HostToolCheck(
        name="read_page",
        arguments={},
        tool_mode=ToolMode.AUTO,
        origin=HostToolOrigin.MODEL_TOOL,
        phase=HostToolPhase.PREPARE,
        schema_sha256="0" * 64,
        conversation_id="c-1",
        turn_id="u1",
    )

    decision = await backend().check_host_tool(check)

    assert decision.decision == HostToolDecisionKind.DENY
    assert decision.message == "There is no server to check host tools with."
    assert decision.effective_tool_mode == ToolMode.OFF
    assert decision.required_by_rule is False
    assert decision.principal.user_id == STANDALONE_ID


NO_SERVER: list[tuple[Callable[[LocalBackend], Awaitable[object]], str]] = [
    (lambda b: b.answer_approval("a-1", True, AnswerScope.ONCE), "a gateway approval"),
    (lambda b: b.create_grant(cast("GrantRequest", None)), "grants"),
    (lambda b: b.report_grant("g-1", []), "grants"),
    (lambda b: b.get_grant("g-1"), "grants"),
    (lambda b: b.extend_grant("g-1", cast("GrantExtension", None)), "grants"),
    (lambda b: b.revoke_grant("g-1"), "grants"),
    (lambda b: b.pause_grant("g-1"), "grants"),
    (lambda b: b.resume_grant("g-1"), "grants"),
    (lambda b: b.list_grants(), "grants"),
    (lambda b: b.start_step_up(), "a second sign-in"),
    (lambda b: b.poll_step_up("code"), "a second sign-in"),
]


@pytest.mark.parametrize(("call", "what"), NO_SERVER)
async def test_has_no_server_for_what_a_server_does(call: Callable[[LocalBackend], Awaitable[object]], what: str) -> None:
    with pytest.raises(RuntimeError) as refused:
        await call(backend())

    assert str(refused.value) == f"This agent runs on the person's own endpoint, without a Fadenstack server: it has no {what}."
