"""The last marking rule each server gave, kept on the device for when it cannot be read (056). TypeScript:
`test/keptPolicies.test.ts` and the kept-rule cases of `test/module.test.ts`. .NET: `KeptPoliciesTests`.

Adaptations: the rules are a file in the person's folder (`users/<user>/provenance/policies.json`), not an IndexedDB database,
so the store's cases read the file, and "Remove my data" is checked by the file being gone.
"""

from __future__ import annotations

import json
import os

from fadenstack.agents import AgentTool, FadenstackAgent, MemorySessionStore, ToolCallContext, ToolOutput, define_tool
from fadenstack.agents.approvals import ApprovalDecision
from fadenstack.agents.my_data import DataScope, MyDataOptions
from fadenstack.client import (
    DEFAULT_PROVENANCE_POLICY,
    EditKind,
    FadenstackClient,
    JsonSchema,
    ProvenancePolicy,
    ToolClass,
    ToolMode,
    login_with_password,
    to_provenance_policy,
)
from fadenstack.client.provenance import OnMissing
from fadenstack.client.storage import paths
from fadenstack.provenance import Placement, PlaceRequest, provenance_module, provenance_of
from fadenstack.provenance.kept_policies import (
    KEPT_POLICIES_FILE,
    FileKeptPolicies,
    MemoryKeptPolicies,
    policy_server_key,
)
from fadenstack.provenance.pipeline import ProvenanceEntryTypes
from fadenstack.testing import FakeAgent, FakeGateway, FakeProvenanceOptions, FakeUser
from fadenstack.testing.fake_gateway import FakeModelRequest, FakeReply, last_tool_results

from .helpers import LONG, Editor, run

_TEXT = JsonSchema(type="object", properties={"text": JsonSchema(type="string")}, required=["text"])
_REFUSE = to_provenance_policy({**DEFAULT_PROVENANCE_POLICY.model_dump(mode="json"), "on_missing": "refuse"})


def _fill_field(editor: Editor, seen: list[Placement[str]] | None = None) -> AgentTool:
    async def invoke(args: dict[str, object], context: ToolCallContext) -> str:
        placement = await provenance_of(context).place(
            PlaceRequest(content=str(args["text"]), media_type="text/html", sink=editor.sink),
            lambda marked: editor.insert(str(marked.content)),
        )
        if seen is not None:
            seen.append(placement)
        return "Inserted."

    return define_tool(
        name="fill_field",
        tool_class=ToolClass.WRITE,
        parameters=_TEXT,
        output=ToolOutput(argument="text", media_type="text/html", edit=EditKind.GENERATED),
        run=invoke,
    )


class _Watching:
    """A host's own store that says which servers it was asked to keep."""

    def __init__(self, kept: MemoryKeptPolicies) -> None:
        self.kept = kept
        self.keys: list[str] = []

    async def read(self, server: str) -> ProvenancePolicy | None:
        return await self.kept.read(server)

    async def keep(self, server: str, policy: ProvenancePolicy) -> None:
        self.keys.append(server)
        await self.kept.keep(server, policy)


# ---- the store ----


async def test_are_kept_per_server_in_the_persons_own_folder_and_read_back_as_the_servers_answer_is() -> None:
    kept = FileKeptPolicies("u1")
    await kept.keep("https://a.example|writer", _REFUSE)
    assert await kept.read("https://a.example|writer") == _REFUSE
    assert await kept.read("https://b.example|writer") is None
    assert kept.path == os.path.join(paths.user_folder("u1"), "provenance", KEPT_POLICIES_FILE)
    assert _is_file(kept.path)
    # another person's folder does not hold it
    assert await FileKeptPolicies("u2").read("https://a.example|writer") is None


async def test_a_damaged_file_or_a_field_of_the_wrong_type_is_read_as_the_servers_answer_is() -> None:
    kept = FileKeptPolicies("u1")
    _write(kept.path, '{"https://a.example|writer":{"on_missing":"refuse","short_text_tokens":"many"}}')
    read = await kept.read("https://a.example|writer")
    assert read is not None
    assert (read.on_missing, read.short_text_tokens) == (OnMissing.REFUSE, DEFAULT_PROVENANCE_POLICY.short_text_tokens)
    _write(kept.path, "{not json")
    assert await kept.read("https://a.example|writer") is None
    # the next keep writes a whole file again
    await kept.keep("https://a.example|writer", _REFUSE)
    assert await kept.read("https://a.example|writer") == _REFUSE


async def test_keeps_at_most_64_servers_the_earliest_going_first_and_writes_nothing_once_closed() -> None:
    kept = FileKeptPolicies("u1")
    for i in range(65):
        await kept.keep(f"https://s{i}.example|writer", _REFUSE)
    document = _read_json(kept.path)
    assert len(document) == 64
    assert "https://s0.example|writer" not in document
    assert list(document)[-1] == "https://s64.example|writer"
    # kept again: it goes last
    await kept.keep("https://s1.example|writer", _REFUSE)
    assert list(_read_json(kept.path))[-1] == "https://s1.example|writer"
    kept.close()
    await kept.keep("https://late.example|writer", _REFUSE)
    assert await kept.read("https://late.example|writer") is None


def test_the_server_key_is_the_sign_in_address_normalised_and_the_agent() -> None:
    def key(server_url: str, api_url: str | None = None, agent: str | None = "writer") -> str | None:
        return policy_server_key(FadenstackClient(server_url=server_url, api_url=api_url, agent=agent))

    assert key("https://Faden.TEST/") == "https://faden.test|writer"
    assert key("HTTPS://faden.test:443/base//") == "https://faden.test/base|writer"
    assert key("https://faden.test:8443") == "https://faden.test:8443|writer"
    assert key("https://chat.faden.test", api_url="https://api.faden.test/v2/") == "https://api.faden.test/v2|writer"
    assert key("https://bücher.test") == "https://xn--bcher-kva.test|writer"
    assert key("https://faden.test", agent=None) == "https://faden.test|"
    assert policy_server_key(None) is None


# ---- through the module ----


async def test_keeps_the_servers_rule_per_server_and_uses_it_when_the_rule_cannot_be_read() -> None:
    kept = MemoryKeptPolicies()
    watching = _Watching(kept)
    first = await run(
        [_fill_field(Editor())],
        "fill_field",
        {"text": LONG},
        policy=ProvenancePolicy(on_missing=OnMissing.REFUSE),
        module={"kept_policies": watching},
    )
    await first.session.send("Write it.")
    assert watching.keys == ["https://faden.test|writer"]
    rule = await kept.read(watching.keys[0])
    assert rule is not None
    assert rule.on_missing == OnMissing.REFUSE

    # A new start (a new agent), the server's rule cannot be read, records can still be signed: the kept rule holds.
    editor = Editor()
    second = await run([_fill_field(editor)], "fill_field", {"text": LONG}, module={"kept_policies": kept})
    second.gateway.set_provenance_policy_down(True)
    result = await second.session.send("Write it.")
    assert LONG not in editor.html  # "refuse": no watermark here
    assert second.entries(ProvenanceEntryTypes.REFUSED)[0].data["missing"] == [
        {"layer": "watermark", "method": "model", "reason": "runtime-without-watermark"}
    ]
    assert not any(n.outcome == "provenance_policy_unread" for n in result.notices)


async def test_with_no_rule_kept_uses_the_defaults_and_tells_the_app_the_signed_record_still_required() -> None:
    editor = Editor()
    seen: list[Placement[str]] = []
    r = await run([_fill_field(editor, seen)], "fill_field", {"text": LONG}, module={"kept_policies": MemoryKeptPolicies()})
    r.gateway.set_provenance_policy_down(True)
    result = await r.session.send("Write it.")
    assert any(
        n.outcome == "provenance_policy_unread" and n.stage == "tool" and n.category == "provenance" for n in result.notices
    )
    assert seen[0].signed is True  # "record" for the watermark; the record itself was signed
    assert seen[0].record_id is not None
    assert seen[0].record_id in editor.html
    # a server whose records cannot be signed either: refused, and told both
    down = await run([_fill_field(Editor())], "fill_field", {"text": LONG}, module={"kept_policies": MemoryKeptPolicies()})
    down.gateway.set_provenance_down(True)
    refused = await down.session.send("Write it.")
    outcomes = [n.outcome for n in refused.notices]
    assert "provenance_policy_unread" in outcomes
    assert "provenance_refused" in outcomes


async def test_uses_a_rule_kept_for_one_server_or_agent_never_for_another() -> None:
    kept = MemoryKeptPolicies()
    await kept.keep("https://other.test|writer", _REFUSE)  # another server, the same agent
    await kept.keep("https://faden.test|other", _REFUSE)  # the same server, another agent
    editor = Editor()
    r = await run([_fill_field(editor)], "fill_field", {"text": LONG}, module={"kept_policies": kept})
    r.gateway.set_provenance_policy_down(True)
    result = await r.session.send("Write it.")
    assert "data-ai-generated" in editor.html  # the defaults: placed with its record, the watermark only recorded
    assert "provenance_policy_unread" in [n.outcome for n in result.notices]


async def test_marking_switched_off_is_not_a_rule_that_could_not_be_read() -> None:
    r = await run([_fill_field(Editor())], "fill_field", {"text": LONG}, module={"kept_policies": MemoryKeptPolicies()})
    r.gateway.set_provenance_off(True)
    result = await r.session.send("Write it.")
    outcomes = [n.outcome for n in result.notices]
    assert "provenance_off" in outcomes
    assert "provenance_policy_unread" not in outcomes


async def test_drops_the_last_persons_rule_when_another_person_signs_in() -> None:
    def scripted(request: FakeModelRequest) -> FakeReply:
        if last_tool_results(request):
            return FakeReply(text="Done.")
        return FakeReply(text="", tool_calls=[{"name": "fill_field", "arguments": {"text": LONG}}])

    gateway = FakeGateway(
        principal=True,
        users=[FakeUser(email="a@example.com", password="secret-a"), FakeUser(email="b@example.com", password="secret-b")],
        agents=[
            FakeAgent(
                slug="writer",
                contract=[{"name": "fill_field", "risk": "write"}],
                provenance_policy=ProvenancePolicy(on_missing=OnMissing.REFUSE),
            )
        ],
        provenance=FakeProvenanceOptions(receipts=True),
        model=scripted,
    )
    client, tokens = FadenstackClient.for_agent(server_url=gateway.server_url, agent="writer", transport=gateway.transport)

    async def sign_in(email: str, password: str) -> None:
        token = await login_with_password(api_url=gateway.server_url, email=email, password=password, transport=gateway.transport)
        await tokens.sign_in(token, "Test device")

    async def approve(_request: object) -> ApprovalDecision:
        return ApprovalDecision(approved=True)

    await sign_in("a@example.com", "secret-a")
    editor = Editor()
    agent = (
        FadenstackAgent.create_builder()
        .use_client(client)
        .add_tools(_fill_field(editor))
        .use_session_store(MemorySessionStore())
        .use_approvals(approve)
        .use(provenance_module())
        .build()
    )
    try:
        # Person A: the server's rule is "refuse", and there is no watermark here: refused.
        await (await agent.start_session(ToolMode.AUTO)).send("Write it.")
        assert LONG not in editor.html
        a_file = os.path.join(paths.user_folder(_user_id(agent)), "provenance", KEPT_POLICIES_FILE)
        assert _is_file(a_file)  # A's rule, in A's folder

        # Person B signs in; the rule cannot be read now. A's rule is not B's: the defaults, and the app is told.
        await sign_in("b@example.com", "secret-b")
        await agent.restart()
        gateway.set_provenance_policy_down(True)
        result = await (await agent.start_session(ToolMode.AUTO)).send("Write it.")
        assert LONG in editor.html
        assert "provenance_policy_unread" in [n.outcome for n in result.notices]
        b_file = os.path.join(paths.user_folder(_user_id(agent)), "provenance", KEPT_POLICIES_FILE)
        assert b_file != a_file
        assert not _is_file(b_file)  # nothing read for B, nothing kept for B
    finally:
        await agent.dispose()


async def test_go_with_the_persons_other_data_on_remove_my_data() -> None:
    r = await run([_fill_field(Editor())], "fill_field", {"text": LONG}, gateway={"principal": True})
    await r.session.send("Write it.")
    principal = r.agent.profile.principal
    assert principal is not None
    file = os.path.join(paths.user_folder(principal.user_id), "provenance", KEPT_POLICIES_FILE)
    assert _is_file(file)

    await r.agent.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))

    assert not _is_file(file)


async def test_remove_my_data_clears_a_hosts_own_store_that_can_be_cleared() -> None:
    kept = MemoryKeptPolicies()
    r = await run([_fill_field(Editor())], "fill_field", {"text": LONG}, module={"kept_policies": kept})
    await r.session.send("Write it.")
    assert await kept.read("https://faden.test|writer") is not None

    await r.agent.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))

    assert await kept.read("https://faden.test|writer") is None


def _is_file(path: str) -> bool:
    return os.path.isfile(path)


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as stream:
        stream.write(text)


def _read_json(path: str) -> dict[str, object]:
    with open(path, encoding="utf-8") as stream:
        return json.load(stream)


def _user_id(agent: FadenstackAgent) -> str:
    principal = agent.profile.principal
    assert principal is not None
    return principal.user_id
