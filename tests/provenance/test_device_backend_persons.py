"""The device backend an app passes for an agent of a server: that agent's records, signing key and placement log go to the
folder of the person the server signed in, where that person's export and "Remove my data" find them, never to the standalone
person's (the person's own AI). A server that names no person gets nothing signed or kept. .NET: `PlacementTests`
(`A_server_agent_on_the_device_backend_...`) and `LocalProvenanceBackend.For`.
"""

from __future__ import annotations

import os

import pytest

from fadenstack.agents import (
    AgentTool,
    FadenstackAgent,
    MemorySessionStore,
    ToolCallContext,
    ToolOutput,
    define_tool,
)
from fadenstack.agents.approvals import ApprovalDecision
from fadenstack.client import EditKind, FadenstackClient, JsonSchema, ToolClass, ToolMode, login_with_password
from fadenstack.client.storage import paths
from fadenstack.provenance import Placement, PlaceRequest, device_store, provenance_module, provenance_of
from fadenstack.provenance.local_backend import LocalProvenanceBackend, LocalProvenanceOptions
from fadenstack.testing import FakeAgent, FakeGateway, FakeProvenanceOptions, FakeUser
from fadenstack.testing.fake_gateway import FakeModelRequest, FakeReply, last_tool_results

from .helpers import LONG, Editor, run

_TEXT = JsonSchema(type="object", properties={"text": JsonSchema(type="string")}, required=["text"])


def _fill_field(editor: Editor, seen: list[Placement[str]]) -> AgentTool:
    async def invoke(args: dict[str, object], context: ToolCallContext) -> str:
        seen.append(
            await provenance_of(context).place(
                PlaceRequest(content=str(args["text"]), media_type="text/html", sink=editor.sink),
                lambda marked: editor.insert(str(marked.content)),
            )
        )
        return "Inserted."

    return define_tool(
        name="fill_field",
        tool_class=ToolClass.WRITE,
        parameters=_TEXT,
        output=ToolOutput(argument="text", media_type="text/html", edit=EditKind.GENERATED),
        run=invoke,
    )


class _Encrypting:
    """What the OS key store is, here, on every system: a reversible scramble that says it encrypts. Without one (Linux with no
    Secret Service, as on CI) the key lives in memory and no file is written, by design."""

    encrypts = True

    def protect(self, data: bytes) -> bytes:
        return bytes(b ^ 0x5A for b in data)

    def unprotect(self, data: bytes) -> bytes:
        return self.protect(data)


def _device() -> LocalProvenanceBackend:
    return LocalProvenanceBackend(LocalProvenanceOptions(timestamping=False))


def _names(folder: str) -> list[str]:
    """The names of the files below `folder`; none when it is not there."""
    return [name for _, _, names in os.walk(folder) for name in names]


def _holds(folder: str, record_id: str) -> bool:
    return any(record_id in name for name in _names(folder))


def _is_file(path: str) -> bool:
    return os.path.isfile(path)


def _standalone(*parts: str) -> str:
    return os.path.join(paths.user_folder(paths.STANDALONE_USER_ID), *parts)


async def test_a_server_agent_on_the_device_backend_keeps_its_records_and_key_in_its_own_persons_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("fadenstack.provenance.local_backend.default_protector", _Encrypting)
    seen: list[Placement[str]] = []
    r = await run(
        [_fill_field(Editor(), seen)], "fill_field", {"text": LONG}, module={"backend": _device()}, gateway={"principal": True}
    )
    try:
        await r.session.send("Write it.")
        principal = r.agent.profile.principal
        assert principal is not None
        record_id = seen[0].record_id
        assert record_id is not None
        person = paths.user_folder(principal.user_id)

        assert _holds(os.path.join(person, "provenance"), record_id)
        assert _is_file(os.path.join(person, "keys", device_store.KEY_FILE_NAME))
        assert not _holds(_standalone("provenance"), record_id)
        assert not _is_file(_standalone("keys", device_store.KEY_FILE_NAME))
    finally:
        await r.agent.dispose()


async def test_a_server_agent_on_the_device_backend_whose_server_names_no_person_keeps_nothing() -> None:
    seen: list[Placement[str]] = []
    r = await run([_fill_field(Editor(), seen)], "fill_field", {"text": LONG}, module={"backend": _device()})
    try:
        await r.session.send("Write it.")

        assert r.agent.profile.principal is None
        assert all(p.record_id is None for p in seen)
        assert _names(_standalone("provenance")) == []
        assert not _is_file(_standalone("keys", device_store.KEY_FILE_NAME))
    finally:
        await r.agent.dispose()


async def test_after_another_person_signs_in_their_records_go_to_their_own_folder() -> None:
    def scripted(request: FakeModelRequest) -> FakeReply:
        if last_tool_results(request):
            return FakeReply(text="Done.")
        return FakeReply(text="", tool_calls=[{"name": "fill_field", "arguments": {"text": LONG}}])

    gateway = FakeGateway(
        principal=True,
        users=[FakeUser(email="a@example.com", password="secret-a"), FakeUser(email="b@example.com", password="secret-b")],
        agents=[FakeAgent(slug="writer", contract=[{"name": "fill_field", "risk": "write"}])],
        provenance=FakeProvenanceOptions(receipts=True),
        model=scripted,
    )
    client, tokens = FadenstackClient.for_agent(server_url=gateway.server_url, agent="writer", transport=gateway.transport)

    async def sign_in(email: str, password: str) -> None:
        token = await login_with_password(api_url=gateway.server_url, email=email, password=password, transport=gateway.transport)
        await tokens.sign_in(token, "Test device")

    async def approve(_request: object) -> ApprovalDecision:
        return ApprovalDecision(approved=True)

    seen: list[Placement[str]] = []
    await sign_in("a@example.com", "secret-a")
    agent = (
        FadenstackAgent.create_builder()
        .use_client(client)
        .add_tools(_fill_field(Editor(), seen))
        .use_session_store(MemorySessionStore())
        .use_approvals(approve)
        .use(provenance_module(backend=_device()))
        .build()
    )
    try:
        await (await agent.start_session(ToolMode.AUTO)).send("Write it.")
        a = agent.profile.principal
        await sign_in("b@example.com", "secret-b")
        await agent.restart()
        await (await agent.start_session(ToolMode.AUTO)).send("Write it.")
        b = agent.profile.principal
        assert a is not None
        assert b is not None
        assert a.user_id != b.user_id
        a_record, b_record = seen[0].record_id, seen[1].record_id
        assert a_record is not None
        assert b_record is not None

        assert _holds(os.path.join(paths.user_folder(a.user_id), "provenance"), a_record)
        assert _holds(os.path.join(paths.user_folder(b.user_id), "provenance"), b_record)
        assert not _holds(os.path.join(paths.user_folder(a.user_id), "provenance"), b_record)  # nothing of B's in A's folder
    finally:
        await agent.dispose()


def test_each_person_has_a_backend_of_their_own_and_the_standalone_person_keeps_the_one_given() -> None:
    device = LocalProvenanceBackend(LocalProvenanceOptions(timestamping=False, folder="host-chosen"))

    person = device.for_person("user-a")

    assert device.for_person(paths.STANDALONE_USER_ID) is device
    assert device.for_person("user-a") is person
    assert device.for_person("user-b") is not person
    assert person.options.timestamping is False  # the options are shared
    assert person.options.folder is None  # a folder the app chose is the standalone person's only
