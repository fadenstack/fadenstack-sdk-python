"""Where the agent writes the record of tool calls: every call's decision and outcome, content-free, in every mode;
the hash of the arguments' text in the events and answers only for a server that lists the feature; the record on the person's
device. ASVS 5.0 V16 (security logging). Port of the .NET `AuditWiringTests`. TypeScript: `test/auditWiring.test.ts`. The log
itself is tested in `test_audit.py`.

Adaptations: TypeScript's default log is an encrypted IndexedDB database of the person's own; here, as in .NET, it is the audit
folder of the person's folder (`users/<user>/audit`, the shared `audit` folder for a server that names no user), under a
temporary data root. "Where there is no IndexedDB ..." has no counterpart: a device always has files. The export of all data
is the .NET ZIP (`audit/tool-calls.csv`), not a JSON document. A text is the JSON the model wrote, so a hash is of a compact
JSON text (`arguments_sha256` of `json.dumps(..., separators=(",", ":"))`).

Not portable:
- "where there is no IndexedDB the record stays in memory and the agent says so once, by its kind only": see above.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approval_store import MemoryApprovalStore, StoredApproval
from fadenstack.agents.approvals import DENY_ALL_APPROVALS, ApprovalDecision
from fadenstack.agents.audit import (
    ARGUMENTS_SHA256_FEATURE,
    AuditDecisions,
    AuditEntry,
    AuditExportFormat,
    AuditLog,
    AuditOutcomes,
    AuditRecord,
    AuditScopes,
    AuditVerification,
    MemoryAuditLog,
    arguments_sha256,
)
from fadenstack.agents.builder import AppDescription
from fadenstack.agents.machine_policy import MachinePolicy
from fadenstack.agents.my_data import DataScope, MyDataOptions
from fadenstack.agents.session_store import MemorySessionStore
from fadenstack.agents.user_data import STANDALONE_PRINCIPAL
from fadenstack.client import ToolClass, ToolMode
from fadenstack.client.client import FadenstackClient
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent, FakeGateway, FakeModel, FakeModelRequest, FakeReply, FakeUser, last_tool_results

from ..client.signed_in import login
from .approval_support import isolated_storage as isolated_storage  # noqa: PLC0414 -- an autouse fixture
from .approval_support import show
from .helpers import PAGE_CONTRACT, Pages, setup


def sha(text: str) -> str:
    return arguments_sha256(text)


def scripted(calls: list[dict[str, Any]]) -> FakeModel:
    """A model that makes the next call of the script in each turn, then says what the script's last word is."""
    queue = list(calls)

    def model(request: FakeModelRequest) -> FakeReply:
        if last_tool_results(request) or not queue:
            return FakeReply(text="Done.")
        return FakeReply(tool_calls=[queue.pop(0)])  # type: ignore[list-item]

    return model


def audited(log: AuditLog) -> Callable[[Any], Any]:
    return lambda b: b.use_audit_log(log)


async def say_yes(_request: object) -> ApprovalDecision:
    return ApprovalDecision.approve()


async def test_records_a_call_the_mode_runs_with_the_hash_of_the_arguments_text_exactly_as_the_model_wrote_it() -> None:
    text = '{ "page" : 7 }'  # spaces the SDK's own JSON would not write back
    log = MemoryAuditLog()
    s = await setup(
        {"model": scripted([{"name": "read_page", "arguments": text}])},
        say_yes,
        lambda b: b.use_audit_log(log).describe_app(AppDescription(name="Word add-in")),
    )

    await (await s.agent.start_session(ToolMode.AUTO)).send("Read.")

    assert len(log.entries) == 1
    entry = log.entries[0]
    show(
        entry,
        kind="tool",
        app="Word add-in",
        agent="docs",
        tool="read_page",
        class_="read",
        source="host",
        decision=AuditDecisions.MODE,
        outcome=AuditOutcomes.RAN,
        arguments_sha256=sha(text),
    )
    assert entry.scope is None
    assert entry.chat != ""
    assert entry.turn != ""
    assert (await log.verify()).intact is True


async def test_names_every_decision_the_loop_makes() -> None:
    log = MemoryAuditLog()
    answers = [ApprovalDecision.approve(), ApprovalDecision.deny("no"), ApprovalDecision.approve_for_session()]
    s = await setup(
        {
            "model": scripted(
                [
                    {"name": "write_page", "arguments": {"page": 1, "text": "first"}},  # asked, once
                    {"name": "write_page", "arguments": {"page": 1, "text": "second"}},  # asked, declined
                    {"name": "write_page", "arguments": {"page": 1, "text": "third"}},  # asked, for this chat
                    {"name": "write_page", "arguments": {"page": 1, "text": "fourth"}},  # the chat's approval stands
                    {"name": "no_such_tool", "arguments": {}},
                    {"name": "read_page", "arguments": "not json"},
                ]
            )
        },
        lambda _r: answers.pop(0),
        audited(log),
    )
    session = await s.agent.start_session(ToolMode.ASK)

    for i in range(1, 7):
        await session.send(f"Go {i}")

    assert [(e.tool, e.decision, e.scope, e.outcome) for e in log.entries] == [
        ("write_page", AuditDecisions.ASKED_APPROVED, AuditScopes.ONCE, AuditOutcomes.RAN),
        ("write_page", AuditDecisions.ASKED_DENIED, None, AuditOutcomes.REFUSED),
        ("write_page", AuditDecisions.ASKED_APPROVED, AuditScopes.CHAT, AuditOutcomes.RAN),
        ("write_page", AuditDecisions.SAVED_APPROVAL, AuditScopes.CHAT, AuditOutcomes.RAN),
        ("(unknown)", AuditDecisions.NONE, None, AuditOutcomes.NOT_RUN),
        ("read_page", AuditDecisions.NONE, None, AuditOutcomes.NOT_RUN),  # arguments that are not JSON
    ]
    assert [e.seq for e in log.entries] == [1, 2, 3, 4, 5, 6]


async def test_records_a_call_the_app_cannot_ask_about_as_the_floor_and_a_hidden_tool_as_hidden() -> None:
    log = MemoryAuditLog()
    s = await setup(
        {
            "model": scripted(
                [{"name": "delete_page", "arguments": {"page": 1}}, {"name": "write_page", "arguments": {"page": 1, "text": "x"}}]
            )
        },
        say_yes,
        lambda b: b.use_audit_log(log).use_approvals(DENY_ALL_APPROVALS),  # destructive in ask: asks; nobody can answer
    )

    await (await s.agent.start_session(ToolMode.ASK)).send("Delete.")
    await (await s.agent.start_session(ToolMode.READ_ONLY)).send("Write.")

    assert [(e.tool, e.decision, e.outcome) for e in log.entries] == [
        ("delete_page", AuditDecisions.FLOOR, AuditOutcomes.REFUSED),
        ("write_page", AuditDecisions.HIDDEN, AuditOutcomes.REFUSED),
    ]


async def test_records_a_kept_always_approval_as_a_saved_approval() -> None:
    store = MemoryApprovalStore()
    await store.add(
        "docs",
        StoredApproval(
            tool="write_page",
            tool_class=ToolClass.WRITE,
            approved_at=datetime(2026, 11, 16, 9, 0, tzinfo=UTC),
            source="host",
        ),
    )
    log = MemoryAuditLog()
    s = await setup(
        {"model": scripted([{"name": "write_page", "arguments": {"page": 1, "text": "x"}}])},
        say_yes,
        lambda b: b.use_audit_log(log).use_approval_store(store),
    )

    await (await s.agent.start_session(ToolMode.ASK)).send("Write.")

    assert [(e.decision, e.scope, e.outcome) for e in log.entries] == [
        (AuditDecisions.SAVED_APPROVAL, AuditScopes.ALWAYS, AuditOutcomes.RAN)
    ]


async def test_holds_no_prompt_answer_argument_or_result_text() -> None:
    log = MemoryAuditLog()
    s = await setup(
        {"model": scripted([{"name": "write_page", "arguments": {"page": 1, "text": "SECRET-ARGUMENT"}}])}, say_yes, audited(log)
    )

    await (await s.agent.start_session(ToolMode.ASK)).send("SECRET-PROMPT")

    everything = repr(log.entries) + await log.export(AuditExportFormat.CSV) + await log.export(AuditExportFormat.HTML)
    for secret in ["SECRET-ARGUMENT", "SECRET-PROMPT", "written"]:
        assert secret not in everything


async def test_does_not_break_the_turn_when_the_log_cannot_be_written() -> None:
    class Broken:
        async def append(self, record: AuditRecord) -> AuditEntry:
            raise OSError("disk full")

        async def verify(self) -> AuditVerification:
            raise OSError("no")

        async def export(self, format: AuditExportFormat) -> str:
            raise OSError("no")

        async def prune(self, retention_days: int) -> int:
            return 0

    s = await setup({"model": scripted([{"name": "read_page", "arguments": {"page": 7}}])}, say_yes, audited(Broken()))

    result = await (await s.agent.start_session(ToolMode.AUTO)).send("Read.")

    assert result.text == "Done."


# ---- the server's events: the hash only for a server that lists the feature ----


async def test_with_the_feature_the_events_carry_the_arguments_hash() -> None:
    text = '{"page":1,"text":"x"}'
    s = await setup(
        {"features": [ARGUMENTS_SHA256_FEATURE], "model": scripted([{"name": "write_page", "arguments": text}])},
        say_yes,
        audited(MemoryAuditLog()),
    )

    await (await s.agent.start_session(ToolMode.ASK)).send("Write.")

    events = s.gateway.reported
    assert next(e for e in events if e["type"] == "tool.executed")["arguments_sha256"] == sha(text)
    assert next(e for e in events if e["type"] == "approval.decided")["arguments_sha256"] == sha(text)


async def test_without_the_feature_nothing_new_is_sent() -> None:
    s = await setup(
        {"model": scripted([{"name": "write_page", "arguments": '{"page":1,"text":"x"}'}])}, say_yes, audited(MemoryAuditLog())
    )

    await (await s.agent.start_session(ToolMode.ASK)).send("Write.")

    assert len(s.gateway.reported) > 0
    assert "arguments_sha256" not in json.dumps(s.gateway.reported)


HELD = '{"title":"x"}'
OTHER = "b" * 64


@pytest.mark.parametrize(
    ("why", "event", "expected"),
    [
        ("a gateway of rc22 with the hash", {"arguments_sha256": OTHER}, OTHER),
        ("the text alone", {"arguments": HELD}, "hash-of-held"),
        ("the text and its hash", {"arguments": HELD, "arguments_sha256": OTHER}, OTHER),
        (
            "a cut text with the hash of the whole",
            {"arguments": '{"ti', "arguments_truncated": True, "arguments_sha256": OTHER},
            OTHER,
        ),
        ("a cut text without a hash", {"arguments": '{"ti', "arguments_truncated": True}, None),
        ("an older gateway", {}, None),
    ],
)
async def test_a_call_the_server_holds_takes_its_hash_from_the_event_and_the_answer_carries_none(
    why: str, event: dict[str, Any], expected: str | None
) -> None:
    log = MemoryAuditLog()

    def model(request: FakeModelRequest) -> FakeReply:
        if last_tool_results(request):
            return FakeReply(text="Done.")
        return FakeReply(
            text="Commenting.",
            gateway_tool={
                "name": "mcp.github.comment",
                "arguments": {"title": "x"},
                "approval": {"rule": True, "tool_class": "write", "arguments_event": event},  # type: ignore[typeddict-item]
            },
        )

    s = await setup({"features": [ARGUMENTS_SHA256_FEATURE], "model": model}, say_yes, audited(log))

    await (await s.agent.start_session(ToolMode.ASK)).send("Comment.")

    answer = s.gateway.approvals[0]
    assert answer.arguments_sha256 is None  # the server records its own hash of a call it holds
    assert len(log.entries) == 1
    entry = log.entries[0]
    assert (entry.tool, entry.source, entry.decision) == ("mcp.github.comment", "gateway", AuditDecisions.ASKED_APPROVED)
    assert entry.arguments_sha256 == (sha(HELD) if expected == "hash-of-held" else expected)


# ---- retention ----


@pytest.mark.parametrize(("policy", "kept"), [(None, 1), ('{"auditRetentionDays":30}', 1), ('{"auditRetentionDays":365}', 2)])
async def test_the_start_removes_entries_older_than_180_days_or_than_the_policy_s_days(policy: str | None, kept: int) -> None:
    log = MemoryAuditLog()

    def old(days: int) -> AuditRecord:
        return AuditRecord(
            app="a",
            agent="docs",
            chat="c",
            turn="t",
            tool="t",
            class_="read",
            decision="mode",
            outcome="ran",
            time=datetime.now(UTC) - timedelta(days=days),
        )

    await log.append(old(200))
    await log.append(old(10))
    s = await setup(
        {},
        say_yes,
        (lambda b: b.use_audit_log(log).use_machine_policy(MachinePolicy.from_json(policy)))
        if policy
        else (lambda b: b.use_audit_log(log)),
    )
    await s.agent.start()
    assert (await log.verify()).intact is True
    assert len(log.entries) == kept


# ---- on the device: the person's own record ----

USERS = [FakeUser(email="anna@example.com", password="secret")]


def gateway_for(model: FakeModel) -> FakeGateway:
    return FakeGateway(
        users=USERS,
        principal=True,
        model=model,
        agents=[FakeAgent(slug="docs", contract=list(PAGE_CONTRACT)), FakeAgent(slug="desktop-assistant")],
    )


async def signed_in_client(gateway: FakeGateway, slug: str) -> FadenstackClient:
    client, tokens = FadenstackClient.for_agent(server_url=gateway.server_url, agent=slug, transport=gateway.transport)
    await tokens.sign_in(await login(gateway, "anna@example.com"), "Test device")
    return client


async def app(gateway: FakeGateway, slug: str, name: str) -> FadenstackAgent:
    client = await signed_in_client(gateway, slug)
    pages = Pages()
    return (
        FadenstackAgent.create_builder()
        .use_client(client)
        .add_tools(pages.read, pages.write, pages.delete)
        .describe_app(AppDescription(name=name))
        .use_approvals(say_yes)
        .build()
    )


def names() -> list[str]:
    """The folders of the record that exist (TypeScript: the names of the IndexedDB databases)."""
    root = Path(paths.data_root())
    found = [str(p.relative_to(root).as_posix()) for p in root.glob("users/*/audit") if p.is_dir()]
    if (root / "audit").is_dir():
        found.append("audit")
    return sorted(found)


async def audit_db(agent: FadenstackAgent) -> str:
    await agent.start()
    principal = agent.profile.principal
    assert principal is not None
    return f"users/{Path(paths.user_folder(principal.user_id)).name}/audit"


async def test_by_default_the_log_is_the_person_s_own_files_and_two_apps_write_into_the_same_chain() -> None:
    gateway = gateway_for(
        scripted(
            [
                {"name": "read_page", "arguments": {"page": 7}},
                {"name": "read_page", "arguments": {"page": 8}},
                {"name": "read_page", "arguments": {"page": 7}},
            ]
        )
    )
    word = await app(gateway, "docs", "Word add-in")
    excel = await app(gateway, "docs", "Excel add-in")

    await (await word.start_session(ToolMode.AUTO)).send("Read.")
    await (await excel.start_session(ToolMode.AUTO)).send("Read.")
    await (await word.start_session(ToolMode.AUTO)).send("Read.")

    assert names() == [await audit_db(word)]
    verified = await word.verify_audit()
    assert (verified.intact, verified.entries) == (True, 3)
    csv = await excel.export_audit(AuditExportFormat.CSV)
    assert "Word add-in" in csv
    assert "Excel add-in" in csv
    await word.dispose()
    await excel.dispose()


async def test_an_app_with_both_of_its_own_stores_still_gets_the_durable_record_and_a_memory_log_is_its_own_choice() -> None:
    gateway = gateway_for(
        scripted([{"name": "read_page", "arguments": {"page": 7}}, {"name": "read_page", "arguments": {"page": 8}}])
    )
    client = await signed_in_client(gateway, "docs")

    def builder() -> Any:
        return (
            FadenstackAgent.create_builder()
            .use_client(client)
            .add_tools(Pages().read)
            .use_session_store(MemorySessionStore())
            .use_approval_store(MemoryApprovalStore())
        )

    own = builder().build()
    await (await own.start_session(ToolMode.AUTO)).send("Read.")
    assert names() == [await audit_db(own)]
    assert (await own.verify_audit()).entries == 1
    await own.dispose()

    quiet = builder().use_audit_log(MemoryAuditLog()).build()  # an app whose server keeps the record
    await (await quiet.start_session(ToolMode.AUTO)).send("Read.")
    assert (await quiet.verify_audit()).entries == 1  # its own, in memory
    await quiet.dispose()
    other = FadenstackAgent.create_builder().use_client(client).add_tools(Pages().read).build()
    assert (await other.verify_audit()).entries == 1  # the durable record still holds only the first
    await other.dispose()


async def test_the_export_of_all_data_holds_the_record_as_a_csv_with_its_verification() -> None:
    gateway = gateway_for(scripted([{"name": "read_page", "arguments": {"page": 7}}]))
    word = await app(gateway, "docs", "Word add-in")
    await (await word.start_session(ToolMode.AUTO)).send("Read.")

    destination = io.BytesIO()
    counts = await word.export_my_data(destination, MyDataOptions(scope=DataScope.ALL_APPS))

    assert (counts.audit_entries, counts.audit_intact) == (1, True)
    with zipfile.ZipFile(io.BytesIO(destination.getvalue())) as archive:
        csv = archive.read("audit/tool-calls.csv").decode("utf-8")
    assert csv.lstrip("\ufeff").startswith("verification,intact,entries,")
    assert "read_page" in csv
    await word.dispose()


async def test_the_record_is_shared_data_it_stays_while_another_app_uses_it_and_goes_with_remove_all_or_the_last_app() -> None:
    gateway = gateway_for(scripted([{"name": "read_page", "arguments": {"page": 7}}]))
    word = await app(gateway, "docs", "Word add-in")
    desktop = await app(gateway, "desktop-assistant", "Desktop agent")
    await desktop.start()
    await (await word.start_session(ToolMode.AUTO)).send("Read.")

    kept = await word.delete_my_data()
    assert kept.shared_data_kept is True
    assert names() == [await audit_db(word)]
    destination = io.BytesIO()
    await word.export_my_data(destination)
    with zipfile.ZipFile(io.BytesIO(destination.getvalue())) as archive:
        assert "audit/tool-calls.csv" not in archive.namelist()  # not this app's: named in what stayed

    await word.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))
    assert names() == []
    await word.dispose()
    await desktop.dispose()


async def test_the_last_app_takes_the_record_with_it_and_a_server_without_a_user_keeps_it_in_the_shared_folder() -> None:
    gateway = gateway_for(
        scripted([{"name": "read_page", "arguments": {"page": 7}}, {"name": "read_page", "arguments": {"page": 8}}])
    )
    word = await app(gateway, "docs", "Word add-in")
    await (await word.start_session(ToolMode.AUTO)).send("Read.")
    assert (await word.delete_my_data()).shared_data_kept is False
    assert names() == []
    await word.dispose()

    anonymous = FakeGateway(
        users=USERS,
        model=scripted([{"name": "read_page", "arguments": {"page": 7}}]),
        agents=[FakeAgent(slug="docs", contract=list(PAGE_CONTRACT))],
    )
    nobody = await app(anonymous, "docs", "Word add-in")
    await (await nobody.start_session(ToolMode.AUTO)).send("Read.")
    assert names() == ["audit"]
    await nobody.delete_my_data()  # this app's part: the device's record is shared by every agent on it
    assert names() == ["audit"]
    await nobody.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))
    assert names() == []
    await nobody.dispose()
    assert STANDALONE_PRINCIPAL.user_id == "standalone"
