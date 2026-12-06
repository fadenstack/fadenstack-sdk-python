"""The contract the Tools view and the MCP module share, tested directly. TypeScript: none of the TypeScript tests call these
on their own (the MCP module's tests reach them through its catalog), so every case here is added for the port.

Covered: the values of every enum, `new_server_draft`, `clear_server_secrets`, `cloud_tool_of`, the frozen values and their
defaults, and the shape of `LocalToolsCatalog`.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

import pytest

from fadenstack.agents import local_tools as lt
from fadenstack.client import AgentToolInfo, ToolClass


def values(enum: type[lt.ToolsPolicy] | type[lt.ServerProblem] | type[lt.LocalServerState]) -> dict[str, str]:
    return {m.name: m.value for m in enum}


def test_tools_policy() -> None:
    assert values(lt.ToolsPolicy) == {
        "UNKNOWN": "unknown",
        "ALLOWED": "allowed",
        "NOT_ALLOWED": "notAllowed",
        "DEVELOPER_MODE": "developerMode",
    }


def test_local_server_failure() -> None:
    assert {m.name: m.value for m in lt.LocalServerFailure} == {
        "OTHER": "other",
        "NO_ANSWER": "noAnswer",
        "PROGRAM_NOT_FOUND": "programNotFound",
        "SIGN_IN_REFUSED": "signInRefused",
        "UNREACHABLE": "unreachable",
        "KEPT_STOPPING": "keptStopping",
        "STOPPED": "stopped",
    }


def test_local_server_state() -> None:
    assert values(lt.LocalServerState) == {
        "OFF": "off",
        "STARTING": "starting",
        "RUNNING": "running",
        "FAILED": "failed",
        "NOT_ALLOWED": "notAllowed",
        "PROGRAM_CHANGED": "programChanged",
    }


def test_local_tool_class_and_raise() -> None:
    assert {m.name: m.value for m in lt.LocalToolClass} == {
        "UNKNOWN": "unknown",
        "READ": "read",
        "WRITE": "write",
        "DESTRUCTIVE": "destructive",
    }
    assert {m.name: m.value for m in lt.LocalToolRaise} == {"NONE": "none", "READ": "read", "WRITE": "write"}


def test_local_plain_http_refusal() -> None:
    assert {m.name: m.value for m in lt.LocalPlainHttpRefusal} == {
        "NO_OPT_IN": "noOptIn",
        "NOT_LOCAL": "notLocal",
        "SECRET": "secret",
        "NOT_ALLOWED": "notAllowed",
    }


def test_server_problem() -> None:
    assert values(lt.ServerProblem) == {
        "NONE": "none",
        "LABEL_MISSING": "labelMissing",
        "LABEL_INVALID": "labelInvalid",
        "LABEL_TAKEN": "labelTaken",
        "COMMAND_MISSING": "commandMissing",
        "COMMAND_INVALID": "commandInvalid",
        "FOLDER_NOT_ABSOLUTE": "folderNotAbsolute",
        "NAME_INVALID": "nameInvalid",
        "VALUE_INVALID": "valueInvalid",
        "ADDRESS_MISSING": "addressMissing",
        "ADDRESS_INVALID": "addressInvalid",
        "TIMEOUT_OUT_OF_RANGE": "timeoutOutOfRange",
        "TOO_MANY_HEADERS": "tooManyHeaders",
        "PLAIN_HTTP_WITH_HEADERS": "plainHttpWithHeaders",
        "PLAIN_HTTP_NOT_LOCAL": "plainHttpNotLocal",
    }


def test_the_test_outcome_import_and_cloud_enums() -> None:
    assert {m.name: m.value for m in lt.TestOutcome} == {
        "NOT_ALLOWED": "notAllowed",
        "STARTED": "started",
        "FAILED": "failed",
        "PROGRAM_CHANGED": "programChanged",
    }
    assert {m.name: m.value for m in lt.ImportProblem} == {
        "NONE": "none",
        "EMPTY": "empty",
        "NOT_JSON": "notJson",
        "NO_SERVER_LIST": "noServerList",
        "TOO_LARGE": "tooLarge",
        "NOT_FOUND": "notFound",
        "UNREADABLE": "unreadable",
    }
    assert {m.name: m.value for m in lt.ImportNote} == {
        "HEADERS_LEFT_OUT": "headersLeftOut",
        "NEEDS_VALUE": "needsValue",
        "HAS_PLACEHOLDERS": "hasPlaceholders",
        "IGNORED_FIELDS": "ignoredFields",
        "RENAMED": "renamed",
        "WAS_OFF": "wasOff",
    }
    assert {m.name: m.value for m in lt.ImportSkipReason} == {
        "PROGRAM": "program",
        "SSE": "sse",
        "NETWORK_SERVER": "networkServer",
        "NOTHING_TO_START": "nothingToStart",
        "LABEL_TAKEN": "labelTaken",
        "NOT_VALID": "notValid",
        "NOT_UNDERSTOOD": "notUnderstood",
    }
    assert {m.name: m.value for m in lt.CloudToolsStatus} == {
        "NOT_SIGNED_IN": "notSignedIn",
        "LISTED": "listed",
        "NOT_LISTED": "notListed",
        "UNAVAILABLE": "unavailable",
    }


class TestNewServerDraft:
    def test_is_empty_switched_on_with_a_timeout_of_two_minutes(self) -> None:
        draft = lt.new_server_draft()
        assert draft.label == ""
        assert draft.enabled is True
        assert draft.url == ""
        assert draft.headers == []
        assert draft.call_timeout == timedelta(seconds=120)

    def test_every_draft_has_its_own_header_list(self) -> None:
        first = lt.new_server_draft()
        second = lt.new_server_draft()
        first.headers.append(lt.SecretPairDraft("Authorization", "token", False))
        assert second.headers == []

    def test_a_draft_made_by_hand_has_the_same_defaults(self) -> None:
        assert lt.ServerDraft() == lt.new_server_draft()

    def test_a_draft_is_edited_in_place(self) -> None:
        draft = lt.new_server_draft()
        draft.label = "files"
        draft.url = "https://mcp.example.test/"
        draft.enabled = False
        assert (draft.label, draft.url, draft.enabled) == ("files", "https://mcp.example.test/", False)


class TestClearServerSecrets:
    def test_forgets_every_typed_value_and_keeps_names_and_kept_marks(self) -> None:
        draft = lt.new_server_draft()
        draft.headers.extend(
            [
                lt.SecretPairDraft("Authorization", "Bearer secret", False),
                lt.SecretPairDraft("X-Key", "other secret", False),
                lt.SecretPairDraft("Kept", "", True),
            ]
        )
        lt.clear_server_secrets(draft)
        assert [(h.name, h.value, h.is_kept) for h in draft.headers] == [
            ("Authorization", "", False),
            ("X-Key", "", False),
            ("Kept", "", True),
        ]

    def test_a_draft_without_headers_is_left_alone(self) -> None:
        draft = lt.new_server_draft()
        lt.clear_server_secrets(draft)
        assert draft == lt.new_server_draft()

    def test_returns_nothing_and_changes_the_other_fields_not_at_all(self) -> None:
        draft = lt.ServerDraft("l", False, "u", [lt.SecretPairDraft("n", "v", False)], timedelta(seconds=5))
        assert lt.clear_server_secrets(draft) is None  # type: ignore[func-returns-value]  # pyright: ignore[reportFunctionMemberAccess]
        assert (draft.label, draft.enabled, draft.url, draft.call_timeout) == ("l", False, "u", timedelta(seconds=5))


class TestCloudToolOf:
    def test_carries_the_same_fields(self) -> None:
        tool = AgentToolInfo(name="mcp.github.search", server="github", description="Search.", allowed=True, enabled=False)
        info = lt.cloud_tool_of(tool)
        assert info == lt.CloudToolInfo(
            name="mcp.github.search", server="github", description="Search.", allowed=True, enabled=False
        )

    def test_allowed_and_enabled_are_kept_as_they_are(self) -> None:
        tool = AgentToolInfo(name="a", server="s", description="", allowed=False, enabled=True)
        info = lt.cloud_tool_of(tool)
        assert (info.allowed, info.enabled) == (False, True)


class TestValues:
    def test_a_tool_has_the_class_it_has_now_and_the_persons_raise(self) -> None:
        tool = lt.LocalToolInfo(name="read", description="d", class_=lt.LocalToolClass.READ, raise_=lt.LocalToolRaise.NONE)
        assert (tool.class_, tool.raise_) == (lt.LocalToolClass.READ, lt.LocalToolRaise.NONE)
        assert (tool.title, tool.read_only, tool.destructive, tool.idempotent, tool.open_world) == (None, None, None, None, None)

    def test_a_server_carries_names_never_values(self) -> None:
        server = lt.LocalServerInfo(
            label="files",
            where="https://mcp.example.test/",
            enabled=True,
            state=lt.LocalServerState.RUNNING,
            tools_changed=False,
            origin="typed",
            tools=(),
            secret_names=("Authorization",),
            missing_values=(),
            call_timeout=timedelta(seconds=120),
            trusted=False,
            plain_http_applies=False,
            plain_http_in_lan=False,
            running_since=datetime(2026, 12, 6, tzinfo=UTC),
        )
        assert server.secret_names == ("Authorization",)
        assert (server.detail, server.failure, server.plain_http_refusal) == (None, None, None)
        assert server.running_since is not None
        assert server.running_since.tzinfo is UTC

    def test_a_server_cannot_be_changed(self) -> None:
        server = lt.LocalServerInfo(
            label="a",
            where="b",
            enabled=True,
            state=lt.LocalServerState.OFF,
            tools_changed=False,
            origin="typed",
            tools=(),
            secret_names=(),
            missing_values=(),
            call_timeout=timedelta(seconds=1),
            trusted=False,
            plain_http_applies=False,
            plain_http_in_lan=False,
        )
        with pytest.raises(dataclasses.FrozenInstanceError):
            server.label = "x"  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]

    def test_a_test_result_holds_the_outcome_the_tools_and_the_refusal(self) -> None:
        info = lt.ServerTestInfo(outcome=lt.TestOutcome.FAILED, tools=(), error="no", plain_http=lt.LocalPlainHttpRefusal.SECRET)
        assert (info.outcome, info.error, info.plain_http) == (lt.TestOutcome.FAILED, "no", lt.LocalPlainHttpRefusal.SECRET)
        assert lt.ServerTestInfo(outcome=lt.TestOutcome.STARTED, tools=("a",)).error is None

    def test_an_import_preview_holds_names_and_the_reasons_for_skipping(self) -> None:
        preview = lt.ImportPreview(
            problem=lt.ImportProblem.NONE,
            servers=(
                lt.ImportCandidateInfo(
                    label="a", where="https://x/", notes=(lt.ImportNote.HEADERS_LEFT_OUT,), detail="Authorization"
                ),
            ),
            skipped=(
                lt.ImportSkipInfo(name="b", reason=lt.ImportSkipReason.NOT_VALID, problem=lt.ServerProblem.ADDRESS_INVALID),
                lt.ImportSkipInfo(name="c", reason=lt.ImportSkipReason.SSE),
            ),
        )
        assert preview.servers[0].detail == "Authorization"
        assert [s.problem for s in preview.skipped] == [lt.ServerProblem.ADDRESS_INVALID, None]

    def test_the_cloud_result_and_the_app_tool(self) -> None:
        result = lt.CloudToolsResult(status=lt.CloudToolsStatus.NOT_LISTED, tools=())
        assert result.tools == ()
        app = lt.AppToolInfo(name="open_doc", description="Opens it.", tool_class=ToolClass.WRITE)
        assert app.tool_class == ToolClass.WRITE


class _Catalog:
    """The smallest thing that is a `LocalToolsCatalog`."""

    signed_in = True
    policy = lt.ToolsPolicy.ALLOWED
    governed = False
    app_tools: Sequence[lt.AppToolInfo] = ()
    servers_kept_on_disk = True
    servers_unreadable = False
    local_servers: Sequence[lt.LocalServerInfo] = ()
    plain_http_permitted = False
    marks_are_yours = True

    def __init__(self) -> None:
        self.listeners: list[Callable[[], None]] = []

    async def refresh(self) -> None:
        for listener in list(self.listeners):
            listener()

    async def get_cloud_tools(self) -> lt.CloudToolsResult:
        return lt.CloudToolsResult(status=lt.CloudToolsStatus.NOT_SIGNED_IN, tools=())

    async def set_enabled(self, label: str, enabled: bool) -> None:
        return None

    async def set_trusted(self, label: str, trusted: bool) -> None:
        return None

    async def set_tool_class(self, label: str, tool: str, raise_: lt.LocalToolRaise) -> None:
        return None

    async def set_plain_http_in_lan(self, label: str, on: bool, warning_version: str | None = None) -> lt.ServerProblem:
        return lt.ServerProblem.NONE

    async def get_draft(self, label: str) -> lt.ServerDraft | None:
        return None

    def validate(self, draft: lt.ServerDraft, original_label: str | None) -> lt.ServerProblem:
        return lt.ServerProblem.LABEL_MISSING if draft.label == "" else lt.ServerProblem.NONE

    async def save(self, original_label: str | None, draft: lt.ServerDraft) -> lt.ServerProblem:
        return self.validate(draft, original_label)

    async def remove(self, label: str) -> None:
        return None

    async def test(self, draft: lt.ServerDraft, original_label: str | None) -> lt.ServerTestInfo:
        return lt.ServerTestInfo(outcome=lt.TestOutcome.NOT_ALLOWED, tools=())

    async def read_import(self, text: str) -> lt.ImportPreview:
        return lt.ImportPreview(problem=lt.ImportProblem.EMPTY, servers=(), skipped=())

    async def import_(self, preview: lt.ImportPreview, labels: Sequence[str]) -> int:
        return len(labels)

    async def restart(self, label: str) -> None:
        return None

    async def confirm_new_program(self, label: str) -> lt.ServerProblem:
        return lt.ServerProblem.NONE

    def find_import_file(self, source: lt.ImportSourceKind) -> str | None:
        return None

    async def read_import_file(self, source: lt.ImportSourceKind, path: str | None) -> lt.ImportPreview:
        return lt.ImportPreview(problem=lt.ImportProblem.NOT_FOUND, servers=(), skipped=())

    can_scan = False
    scan_app_names: Sequence[str] = ()
    scan_port_ranges: Sequence[lt.PortRangeInfo] = ()

    async def scan(self, options: lt.ScanOptionsInfo, progress: Callable[[int, int], None] | None = None) -> lt.ScanResultInfo:
        return lt.ScanResultInfo(apps=(), ports_checked=0, findings=(), seconds=0.0)

    async def add_found(self, result: lt.ScanResultInfo, ids: Sequence[str]) -> int:
        return 0

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)


async def test_a_class_with_the_members_serves_as_a_local_tools_catalog() -> None:
    catalog: lt.LocalToolsCatalog = _Catalog()
    calls: list[int] = []
    remove = catalog.on_changed(lambda: calls.append(1))
    await catalog.refresh()
    remove()
    await catalog.refresh()
    assert calls == [1]
    assert catalog.validate(lt.new_server_draft(), None) == lt.ServerProblem.LABEL_MISSING
    assert await catalog.import_(lt.ImportPreview(problem=lt.ImportProblem.NONE, servers=(), skipped=()), ["a", "b"]) == 2
    assert catalog.policy == lt.ToolsPolicy.ALLOWED
