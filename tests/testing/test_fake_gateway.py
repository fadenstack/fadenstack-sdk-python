"""The fakes of `fadenstack.testing`, played through `FadenstackTransport` and a plain `httpx2` client. TypeScript has no test of
its
own for them (the client tests use them everywhere); these cases are written for the port, so that a mistake in a fake shows
here and not in a test that uses it."""

import asyncio
import base64
import json
from datetime import timedelta
from typing import Any

import httpx2
import pytest

from fadenstack.client.auth.tokens import AgentTokenProvider, login_with_password
from fadenstack.client.errors import FadenstackApiError, FadenstackPermissionError
from fadenstack.client.http.transport import BYPASS_SUPPORTS, FadenstackTransport, RequestSpec, json_request
from fadenstack.client.provenance.hash import text_sha256
from fadenstack.testing import (
    DEFAULT_APPROVALS,
    FakeAgent,
    FakeGateway,
    FakeGrantsOptions,
    FakeModelRequest,
    FakePairingOptions,
    FakeProvenanceOptions,
    FakeReply,
    FakeToolRule,
    FakeUser,
    last_tool_results,
    last_user_text,
)

Wire = dict[str, Any]


async def connect(gateway: FakeGateway, agent: str = "test-agent", *announce: str) -> FadenstackTransport:
    login = await login_with_password(
        api_url=gateway.server_url, email="user@example.com", password="secret", transport=gateway.transport
    )
    tokens = AgentTokenProvider(api_url=gateway.server_url, agent=agent, transport=gateway.transport)
    await tokens.sign_in(login, "Test device")
    transport = FadenstackTransport(server_url=gateway.server_url, credentials=tokens, transport=gateway.transport)
    transport.announce(*announce)
    return transport


def route(transport: FadenstackTransport, agent: str, rest: str) -> httpx2.URL:
    return transport.gateway(f"v1/agents/{agent}/{rest}")


async def get(transport: FadenstackTransport, url: httpx2.URL) -> Wire:
    answer = await transport.get(url)
    assert isinstance(answer, dict)
    return answer  # pyright: ignore[reportUnknownVariableType]


async def post(transport: FadenstackTransport, url: httpx2.URL, body: object = None) -> Wire:
    answer = await transport.post(url, body)
    assert isinstance(answer, dict)
    return answer  # pyright: ignore[reportUnknownVariableType]


CHAT = {"model": "x", "messages": [{"role": "user", "content": "Hi there"}]}


async def test_serves_the_profile_the_features_and_the_principal() -> None:
    gateway = FakeGateway(
        features=["approvals.idempotent"],
        principal=True,
        agents=[FakeAgent(slug="test-agent", vision=True, context_length=8192, local_skills={"mode": "allow"})],
    )
    transport = await connect(gateway)
    profile = await get(transport, route(transport, "test-agent", "profile"))
    assert (profile["slug"], profile["name"], profile["id"], profile["version"]) == ("test-agent", "test-agent", "agent-1", 1)
    assert profile["features"] == ["agents", "approvals.idempotent"]
    assert profile["vision"] is True
    assert profile["context_length"] == 8192
    assert profile["local_skills"] == {"mode": "allow", "developer_mode": False}
    assert profile["principal"]["user_id"] == "user-1"
    assert "approvals" not in profile
    assert "thinks_when_off" not in profile
    assert "local_retention" not in profile


async def test_answers_whole_and_streamed_chats_and_keeps_the_model_calls() -> None:
    gateway = FakeGateway(chunk_size=4, model=lambda r: FakeReply(text=f"You said: {last_user_text(r)}"))
    transport = await connect(gateway)
    whole = await post(transport, route(transport, "test-agent", "chat/completions"), CHAT)
    assert whole["choices"][0]["message"]["content"] == "You said: Hi there"
    assert whole["usage"]["completion_tokens"] == 5
    response = await transport.open(
        lambda: json_request("POST", route(transport, "test-agent", "chat/completions"), {**CHAT, "stream": True})
    )
    text = (await response.aread()).decode()
    assert response.headers["content-type"] == "text/event-stream"
    assert text.endswith("data: [DONE]\n\n")
    contents = [
        json.loads(line[6:])["choices"][0]["delta"].get("content")
        for line in text.splitlines()
        if line.startswith("data: {") and json.loads(line[6:])["choices"]
    ]
    assert "".join(c for c in contents if c) == "You said: Hi there"
    assert len(gateway.model_calls) == 2
    assert [c.stream for c in gateway.model_calls] == [False, True]


async def test_streams_tool_calls_in_two_halves_and_screens_them_for_a_client_that_reads_events() -> None:
    gateway = FakeGateway(
        agents=[
            FakeAgent(
                slug="test-agent", contract=[{"name": "read_page", "risk": "read"}, {"name": "write_page", "risk": "write"}]
            )
        ],
        model=lambda _r: FakeReply(tool_calls=[{"name": "write_page", "arguments": {"text": "x"}, "id": "call-1"}]),
    )
    transport = await connect(gateway)
    tools = [{"type": "function", "function": {"name": n}} for n in ("read_page", "write_page", "not_in_the_contract")]

    def build() -> RequestSpec:
        return RequestSpec(
            "POST",
            route(transport, "test-agent", "chat/completions"),
            {"x-faden-events": "1", "x-faden-tool-mode": "ask", "content-type": "application/json"},
            json.dumps({**CHAT, "stream": True, "tools": tools}),
        )

    response = await transport.open(build)
    text = (await response.aread()).decode()
    assert response.headers["x-faden-held-tools"] == "not_in_the_contract"
    assert gateway.held_tools == ["not_in_the_contract"]
    assert [t.name for t in gateway.model_calls[0].tools] == ["read_page", "write_page"]
    assert "event: faden" in text
    assert '"name":"faden.approval_required"' in text
    assert '"toolClass":"write"' in text
    assert '"finish_reason":"tool_calls"' in text
    assert text.count('"tool_calls":[{"index":0') == 2


async def test_a_gateway_tool_waits_for_the_approval_and_goes_on_when_it_comes() -> None:
    reply = FakeReply(
        text="Done.", gateway_tool={"name": "search", "call_id": "gw-a", "result": "ok", "approval": {"message": "Search?"}}
    )
    gateway = FakeGateway(model=lambda _r: reply)
    transport = await connect(gateway)
    response = await transport.open(
        lambda: json_request("POST", route(transport, "test-agent", "chat/completions"), {**CHAT, "stream": True})
    )
    # events are read only by a client that sends the header; this one does not, so the wait is on the answer's approval id
    reading = asyncio.create_task(response.aread())
    for _ in range(10):
        await asyncio.sleep(0)
    assert not reading.done()
    approval_id = next(iter(gateway._pending_approvals))  # the id a client would read from the event
    answered = await post(transport, route(transport, "test-agent", f"approvals/{approval_id}"), {"approved": True})
    assert answered == {"status": "approved"}
    text = (await reading).decode()
    assert "Done." in text.replace('"},"finish_reason"', "")  # the answer came after the approval
    assert [(a.approval_id, a.approved) for a in gateway.approvals] == [(approval_id, True)]


async def test_checks_what_a_client_reports_and_what_an_app_brings() -> None:
    gateway = FakeGateway(features=["client_events.arguments_sha256"])
    transport = await connect(gateway)
    events = route(transport, "test-agent", "events")
    ok = {"type": "tool.executed", "tool": "t", "outcome": "ok", "conversation_id": "c-1"}
    assert await post(transport, events, {"events": [ok]}) == {"accepted": 1}
    assert gateway.reported == [ok]
    bad_events: list[Wire] = [
        {"events": []},
        {"events": [{"type": "nope"}]},
        {"events": [{**ok, "extra": 1}]},
        {"events": [{**ok, "conversation_id": "no spaces"}]},
    ]
    for bad in bad_events:
        with pytest.raises(FadenstackApiError) as raised:
            await post(transport, events, bad)
        assert raised.value.status == 422
    manifest = route(transport, "test-agent", "manifest")
    sent: Wire = {
        "app": {"name": "App"},
        "tools": [{"name": "read_page", "class": "read"}],
        "device": {"os": "Windows", "plugins": []},
    }
    assert (await transport.json("PUT", manifest, sent)) == {"sha256": "fake-1", "new": True}
    assert (await transport.json("PUT", manifest, sent)) == {"sha256": "fake-2", "new": False}
    assert gateway.device_of("test-agent") == {"os": "Windows", "plugins": []}
    broken_manifests: list[Wire] = [
        {"tools": []},
        {"app": {"name": "A"}, "tools": [{"name": "bad name"}]},
        {"app": {"name": "A"}, "device": {"os": "x" * 101}},
    ]
    for broken in broken_manifests:
        with pytest.raises(FadenstackApiError) as raised:
            await transport.json("PUT", manifest, broken)
        assert raised.value.code == "invalid_manifest"


async def test_signs_records_finds_them_again_and_checks_placements() -> None:
    gateway = FakeGateway(provenance=FakeProvenanceOptions(receipts=True))
    transport = await connect(gateway)
    policy = await get(transport, route(transport, "test-agent", "provenance/policy"))
    assert policy["on_missing"] == "record"
    assert policy["short_text_tokens"] == 200
    digest = await text_sha256("Hello there")
    record = await post(
        transport,
        route(transport, "test-agent", "provenance/records"),
        {"content_sha256": digest, "media_type": "text/plain", "edit_kind": "generated", "model": "m"},
    )
    assert record["record"]["model"] == {"id": "m", "version": None}
    assert record["signature"].count(".") == 2
    assert len(gateway.provenance_records) == 1
    found = await post(transport, route(transport, "test-agent", "provenance/verify"), {"text": "Hello there"})
    assert found["verdict"] == "ai-generated"
    assert found["findings"][0]["record_id"] == record["record"]["id"]
    nothing = await post(
        transport, route(transport, "test-agent", "provenance/verify"), {"file": base64.b64encode(b"x").decode()}
    )
    assert nothing["verdict"] == "no-mark-found"
    placement = {
        "tool": "t",
        "sink_kind": "word.range",
        "media_type": "text/plain",
        "edit_kind": "generated",
        "length_class": "short",
        "layers": [{"layer": "metadata", "method": "m", "applied": True}],
    }
    assert await post(transport, route(transport, "test-agent", "provenance/placements"), placement) == {"stored": True}
    assert gateway.placements[0].report.tool == "t"
    for broken in (
        {**placement, "extra": 1},
        {**placement, "layers": [{"layer": "x", "method": "m", "applied": True}]},
        {**placement, "failure": "x"},
    ):
        with pytest.raises(FadenstackApiError) as raised:
            await post(transport, route(transport, "test-agent", "provenance/placements"), broken)
        assert raised.value.status == 422
    with pytest.raises(FadenstackApiError) as bad_record:
        await post(transport, route(transport, "test-agent", "provenance/records"), {"content_sha256": "no"})
    assert bad_record.value.status == 422
    anchors = await transport.get(transport.gateway("v1/provenance/anchors"))
    assert isinstance(anchors, dict)
    assert anchors["detector"]["id"] == "fadenstack-provenance/fake"  # pyright: ignore[reportUnknownVariableType]
    # an agent token is refused on the user's verify route
    with pytest.raises(FadenstackPermissionError):
        await post(transport, transport.gateway("v1/provenance/verify"), {"text": "x"})


async def test_receipts_come_with_the_answer_and_the_module_may_be_off_or_down() -> None:
    gateway = FakeGateway(provenance=FakeProvenanceOptions(receipts=True))
    transport = await connect(gateway)
    url = route(transport, "test-agent", "chat/completions")
    response, _ = await transport.request(lambda: json_request("POST", url, CHAT))
    assert response.headers["x-faden-provenance"] == gateway.receipts[0].id
    gateway.set_provenance_down(True)
    with pytest.raises(FadenstackApiError) as down:
        await get(transport, route(transport, "test-agent", "provenance/policy"))
    assert down.value.status == 503
    off = await connect(FakeGateway(provenance=FakeProvenanceOptions(enabled=False)))
    with pytest.raises(FadenstackApiError) as missing:
        await get(off, route(off, "test-agent", "provenance/policy"))
    assert missing.value.status == 404


async def test_holds_grants_and_the_second_sign_in_for_bypass() -> None:
    gateway = FakeGateway(grants=FakeGrantsOptions())
    transport = await connect(gateway, "test-agent", *BYPASS_SUPPORTS)
    profile = await get(transport, route(transport, "test-agent", "profile"))
    assert profile["approvals"] == DEFAULT_APPROVALS
    assert "approval_scopes.grant" in profile["features"]
    grants = route(transport, "test-agent", "grants")
    made = await post(transport, grants, {"kind": "time", "minutes": 500, "tools": ["read_page"]})
    assert (made["id"], made["status"], made["narrowed"], made["evidence_level"]) == ("g-1", "active", ["minutes"], "decisions")
    assert [g["id"] for g in (await get(transport, grants))["data"]] == ["g-1"]
    assert (await post(transport, route(transport, "test-agent", "grants/g-1/pause")))["status"] == "paused"
    assert (await post(transport, route(transport, "test-agent", "grants/g-1/resume")))["status"] == "active"
    assert (await transport.json("DELETE", route(transport, "test-agent", "grants/g-1")))["revoked_by"] == "person"  # pyright: ignore[reportUnknownVariableType, reportIndexIssue, reportOptionalSubscript]
    with pytest.raises(FadenstackApiError) as challenge:
        await post(transport, grants, {"kind": "bypass", "minutes": 30})
    assert challenge.value.status == 401
    assert challenge.value.code == "bypass_step_up_required"
    started = await post(transport, transport.api("api/agent-tokens/step-ups"), {"longest_minutes": 60})
    assert started["verification_uri"] == "https://faden.test/step-up"
    proof = await post(transport, transport.api("api/agent-tokens/step-ups/token"), {"step_up_code": started["step_up_code"]})
    assert gateway.grants is not None
    assert gateway.grants.step_ups_started == 1
    assert proof["method"] == "password"
    assert transport.announced == BYPASS_SUPPORTS
    with_proof = RequestSpec(
        "POST",
        grants,
        {"x-faden-step-up": str(proof["proof"]), "content-type": "application/json"},
        '{"kind":"bypass","minutes":30}',
    )
    response, text = await transport.request(lambda: with_proof)
    assert response.status_code == 201
    assert json.loads(text)["scope"]["classes"] == ["read", "write", "destructive", "unknown"]
    with pytest.raises(FadenstackApiError) as retry:
        await post(transport, grants, {"kind": "bypass", "minutes": 30})
    assert retry.value.code == "bypass_step_up_required"  # no proof sent: only a request that carries it passes


async def test_lists_skills_and_server_tools_and_keeps_the_users_language() -> None:
    gateway = FakeGateway(
        agents=[
            FakeAgent(
                slug="test-agent",
                skills=[{"slug": "tidy", "description": "Tidies"}, {"slug": "sort"}],
                server_tools=[{"name": "search", "allowed": False}],
            ),
            FakeAgent(slug="plain"),
        ],
        users=[FakeUser(email="user@example.com", password="secret", language="de")],
    )
    transport = await connect(gateway)
    skills = await get(transport, route(transport, "test-agent", "skills?q=tid&limit=5"))
    assert [(s["slug"], s["activation"]) for s in skills["data"]] == [("tidy", "manual")]
    assert (await get(transport, route(transport, "test-agent", "tools")))["tools"] == [
        {"name": "search", "server": "", "description": "", "allowed": False, "enabled": True}
    ]
    assert (await get(transport, route(transport, "test-agent", "profile")))["user"] == {"language": "de"}
    patched = await transport.patch(route(transport, "test-agent", "user"), {"language": "fr-CA"})
    assert patched == {"object": "agent.user", "language": "fr-CA"}
    assert gateway.language_of("user@example.com") == "fr-CA"
    with pytest.raises(FadenstackApiError) as raised:
        await transport.patch(route(transport, "test-agent", "user"), {"language": "not a tag"})
    assert raised.value.code == "invalid_language"
    plain = await connect(gateway, "plain")
    assert (await get(plain, route(plain, "plain", "skills")))["available"] is False
    with pytest.raises(FadenstackApiError) as no_tools:
        await get(plain, route(plain, "plain", "tools"))
    assert no_tools.value.status == 404


async def test_applies_the_tenants_tool_rules_and_the_models_refusals() -> None:
    rules = [FakeToolRule("danger_*", "deny", "No."), FakeToolRule("ask_*", "approval_required", "Sure?")]
    gateway = FakeGateway(tool_rules=rules)
    transport = await connect(gateway)
    tools = [{"type": "function", "function": {"name": n}} for n in ("danger_zone", "ask_me", "free")]
    url = route(transport, "test-agent", "chat/completions")
    await post(transport, url, {**CHAT, "tools": tools})
    assert [t.name for t in gateway.model_calls[0].tools] == ["free"]  # no event header: the asking tool is not offered either
    gateway.set_model(lambda _r: FakeReply(refuse={"stage": "input", "message": "Blocked"}))
    with pytest.raises(FadenstackApiError) as blocked:
        await post(transport, url, CHAT)
    assert (blocked.value.status, blocked.value.code) == (422, "policy_blocked")
    gateway.set_model(lambda _r: FakeReply(rate_limit={"retry_after": timedelta(seconds=7)}))
    with pytest.raises(FadenstackApiError) as limited:
        await post(transport, url, CHAT)
    assert limited.value.status == 429
    gateway.set_model(lambda _r: FakeReply(bad_request={"code": "picture_missing", "param": "messages[0]"}))
    with pytest.raises(FadenstackApiError) as bad:
        await post(transport, url, CHAT)
    assert (bad.value.status, bad.value.code) == (400, "picture_missing")


async def test_turning_the_agent_off_answers_403_and_keeps_the_profile_and_events() -> None:
    gateway = FakeGateway()
    transport = await connect(gateway)
    gateway.turn_off()
    assert gateway.is_off
    assert (await get(transport, route(transport, "test-agent", "profile")))["enabled"] is False
    with pytest.raises(FadenstackApiError) as raised:
        await post(transport, route(transport, "test-agent", "chat/completions"), CHAT)
    assert (raised.value.status, raised.value.code) == (403, "agent_disabled")
    assert [r.path for r in gateway.refused_while_off(gateway.off_at)] == ["/v1/agents/test-agent/chat/completions"]
    gateway.turn_on()
    assert (await get(transport, route(transport, "test-agent", "profile")))["enabled"] is True


async def test_updates_an_agent_and_rejects_what_it_does_not_have() -> None:
    gateway = FakeGateway(agents=[FakeAgent(slug="test-agent")])
    transport = await connect(gateway)
    gateway.update_agent("test-agent", ceiling="read_only", default_level="auto")
    modes = (await get(transport, route(transport, "test-agent", "profile")))["tool_modes"]
    assert (modes["default"], modes["ceiling"]) == ("auto", "read_only")
    with pytest.raises(TypeError):
        gateway.update_agent("test-agent", nothing_like_it=1)
    with pytest.raises(LookupError):
        gateway.update_agent("nobody")


async def test_serves_over_http_on_this_machine() -> None:
    gateway = FakeGateway(chunk_size=3, model=lambda _r: FakeReply(text="Hello!"))
    listener = await gateway.listen()
    try:
        async with httpx2.AsyncClient() as client:
            health = await client.get(f"{listener.url}/api/health")
            assert health.json() == {"status": "ok"}
            login = await client.post(
                f"{listener.url}/api/auth/jwt/login", data={"username": "user@example.com", "password": "secret"}
            )
            assert login.status_code == 200
            async with client.stream("POST", f"{listener.url}/nowhere", json={}) as missing:
                assert missing.status_code == 404
    finally:
        await listener.close()


def test_reads_the_last_user_text_and_the_last_tool_results() -> None:
    def request(messages: list[Wire]) -> FakeModelRequest:
        return FakeModelRequest("a", messages, [], False, None, None, None, {})

    assert (
        last_user_text(
            request([{"role": "user", "content": [{"type": "text", "text": "a"}, {"type": "image_url"}, {"text": "b"}]}])
        )
        == "ab"
    )
    assert last_user_text(request([{"role": "assistant", "content": "x"}])) == ""
    tools = [
        {"role": "user", "content": "q"},
        {"role": "tool", "tool_call_id": "1", "content": "r1"},
        {"role": "tool", "tool_call_id": "2", "content": "r2"},
    ]
    assert last_tool_results(request(tools)) == {"1": "r1", "2": "r2"}
    assert last_tool_results(request(tools[:1])) == {}


async def test_refuses_what_a_real_server_refuses() -> None:
    gateway = FakeGateway(
        users=[FakeUser(email="admin@example.com", password="p", creates_agents=True)], pairing=FakePairingOptions()
    )
    transport = FadenstackTransport(server_url=gateway.server_url, transport=gateway.transport)
    for method, url in (("GET", "v1/agents/test-agent/profile"), ("GET", "v1/models"), ("POST", "api/agent-tokens")):
        _, text = await transport.request(lambda m=method, u=url: json_request(m, transport.gateway(u)))
        assert json.loads(text)  # an error body, with no token
    with pytest.raises(FadenstackApiError) as unknown:
        await transport.get(transport.gateway("v1/nowhere"))
    assert unknown.value.status == 404
