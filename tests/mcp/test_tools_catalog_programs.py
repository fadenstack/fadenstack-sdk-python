"""The Tools view's side of a server that starts a program: its card (name, secrets by name, pin state), the draft and the checks,
the test, "Use the new program", the import of another app's file, and the scan. .NET: `McpToolsCatalogTests` (the program and
scan parts) and `McpProgramPinTests` (the catalog cases).

PARITY: .NET's catalog sits on `McpHost`; this one sits on the module and its store, so a test makes the agent's first turn
(`ask`) where .NET awaits the host's load. The programs that start are the fake of `stdio_fake.py`. The scanner is a fake that
answers what it is given (the real one is tested in `test_scanner.py`); the importer is given a home folder of the test's own.
Not ported: `The_folders_told_to_servers_are_named` (the Python client offers no roots), `Where_the_policy_...` of the shared
list is in `test_tools_catalog.py`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from fadenstack.agents.local_tools import (
    ImportNote,
    ImportPreview,
    ImportProblem,
    ImportSkipReason,
    ImportSourceKind,
    LocalProgramChange,
    LocalServerState,
    PortRangeInfo,
    ScanFindingState,
    ScanOptionsInfo,
    ScanResultInfo,
    SecretPairDraft,
    ServerDraft,
    ServerProblem,
    new_server_draft,
)
from fadenstack.agents.local_tools import TestOutcome as Outcome
from fadenstack.mcp import McpToolsCatalog, MemoryMcpServerStore, agent_tools_view
from fadenstack.mcp.importer import McpImporter, McpImportLocations, McpImportSource, McpOs
from fadenstack.mcp.scanner import (
    McpFinding,
    McpFindingState,
    McpScanApp,
    McpScanOptions,
    McpScanProgress,
    McpScanResult,
)
from fadenstack.mcp.servers import McpServerRecord

from .rig import ask, server, standalone
from .stdio_fake import change_program, write_program

CATALOGS: list[McpToolsCatalog] = []


@pytest.fixture(autouse=True)
def _catalogs_disposed() -> Iterator[None]:
    yield
    while CATALOGS:
        CATALOGS.pop().dispose()


def sha(path: Path | str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def program(label: str, command: Path | str, *arguments: str, **more: Any) -> McpServerRecord:
    return server(label, "", command=str(command), arguments=arguments, **more)


NO_ANSWER_NEEDED = timedelta(seconds=2)
"""For a test whose program is never meant to answer ("node" waits on its input): the start gives up soon, not after the limit."""


async def start(
    tmp_path: Path,
    *records: McpServerRecord,
    scanner: Any = None,
    importer: McpImporter | None = None,
    connect_timeout: timedelta | None = None,
) -> tuple[MemoryMcpServerStore, McpToolsCatalog]:
    """An agent that has made its first turn over a memory store holding `records`, and a catalog over it. `connect_timeout`: the
    module's limit for a start, when the test does not need the program to answer."""
    store = MemoryMcpServerStore()
    for record in records:
        await store.save(record)
    mcp: dict[str, Any] = {"store": store}
    if connect_timeout is not None:
        mcp["connect_timeout"] = connect_timeout
    rig = standalone(None, mcp=mcp)
    agent = await ask(rig, "hi")
    if importer is None:
        importer = McpImporter(McpImportLocations(McpOs.LINUX, lambda _: None, str(tmp_path / "home")))
    catalog = McpToolsCatalog(rig.module, agent_tools_view(agent), scanner=scanner, importer=importer)
    CATALOGS.append(catalog)
    await catalog.refresh()
    return store, catalog


def program_draft(**more: Any) -> ServerDraft:
    made = new_server_draft()
    made.is_program, made.label, made.command = True, "notes", "node"
    for name, value in more.items():
        setattr(made, name, value)
    return made


# ---- the card ----


async def test_a_program_comes_with_its_state_name_secrets_by_name_and_pin_never_a_value(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "prog")
    _, catalog = await start(
        tmp_path,
        program("alpha", launcher, environment={"API_KEY": "s3cret-key-123"}, call_timeout=timedelta(seconds=90)),
        program(
            "github",
            "docker",
            "run",
            environment={"GITHUB_TOKEN": "", "REGION": "eu"},
            call_timeout=timedelta(seconds=30),
            enabled=False,
            imported_from="VS Code",
        ),
    )

    cards = {s.label: s for s in catalog.local_servers}

    alpha, github = cards["alpha"], cards["github"]
    assert (alpha.where, alpha.is_program, alpha.state) == (launcher.name, True, LocalServerState.RUNNING)
    assert (alpha.secret_names, alpha.missing_values, alpha.call_timeout) == (("API_KEY",), (), timedelta(seconds=90))
    assert alpha.program_pinned is True
    assert alpha.only_runner_checked is False
    assert alpha.program_change is None
    assert (github.where, github.origin, github.state) == ("docker", "VS Code", LocalServerState.OFF)
    assert (github.secret_names, github.missing_values, github.call_timeout) == (
        ("GITHUB_TOKEN", "REGION"),
        ("GITHUB_TOKEN",),
        timedelta(seconds=30),
    )
    assert github.only_runner_checked is True  # docker fetches what its arguments name
    # whether `docker` is pinned depends on this computer's path: the card only says what the store holds
    shown = repr(catalog.local_servers)
    assert "s3cret" not in shown
    assert "'eu'" not in shown


async def test_a_program_that_changed_is_listed_as_program_changed_with_what_differs(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "prog")
    store = MemoryMcpServerStore()
    await store.save(program("files", launcher))
    change_program(launcher)  # the pin is of the old file
    rig = standalone(None, mcp={"store": store})
    agent = await ask(rig, "hi")
    catalog = McpToolsCatalog(rig.module, agent_tools_view(agent))
    CATALOGS.append(catalog)
    await catalog.refresh()
    # the store pinned the file as it was when saved; a later change is what the next start finds
    await store.save(program("files", launcher))  # saving pins again as it is now: the person's word
    change_program(launcher)
    agent = await ask(rig, "again")
    await catalog.refresh()

    [card] = catalog.local_servers
    assert (card.state, card.program_change) == (LocalServerState.PROGRAM_CHANGED, LocalProgramChange.HASH)
    assert card.detail == "The program of files changed since you added it."
    assert card.tools == ()
    assert str(launcher.parent) not in repr(card)


# ---- the draft and the checks ----


async def test_a_draft_of_a_saved_program_holds_names_but_never_values_and_saving_it_keeps_the_saved_secret(
    tmp_path: Path,
) -> None:
    launcher = write_program(tmp_path / "prog")
    store, catalog = await start(
        tmp_path, program("alpha", launcher, "--flag", environment={"API_KEY": "s3cret-key-123"}, working_folder=str(tmp_path))
    )
    draft = await catalog.get_draft("alpha")
    assert draft is not None

    assert (draft.is_program, draft.command, draft.arguments, draft.working_folder) == (
        True,
        str(launcher),
        ["--flag"],
        str(tmp_path),
    )
    assert [(p.name, p.value, p.is_kept) for p in draft.environment] == [("API_KEY", "", True)]
    draft.call_timeout = timedelta(seconds=45)
    assert await catalog.save("alpha", draft) == ServerProblem.NONE

    saved = await store.get("alpha")
    assert saved is not None
    assert (dict(saved.environment), saved.call_timeout) == ({"API_KEY": "s3cret-key-123"}, timedelta(seconds=45))
    draft.environment[0].is_kept, draft.environment[0].value = False, "new"
    await catalog.save("alpha", draft)
    again = await store.get("alpha")
    assert again is not None
    assert dict(again.environment) == {"API_KEY": "new"}


async def test_the_checks_name_the_problems_of_a_program(tmp_path: Path) -> None:
    _, catalog = await start(tmp_path, program("alpha", "node"), connect_timeout=NO_ANSWER_NEEDED)

    assert catalog.validate(program_draft(), None) == ServerProblem.NONE
    assert catalog.validate(program_draft(label=""), None) == ServerProblem.LABEL_MISSING
    assert catalog.validate(program_draft(label="No Good"), None) == ServerProblem.LABEL_INVALID
    assert catalog.validate(program_draft(label="alpha"), None) == ServerProblem.LABEL_TAKEN
    assert catalog.validate(program_draft(label="alpha"), "alpha") == ServerProblem.NONE
    assert catalog.validate(program_draft(command="  "), None) == ServerProblem.COMMAND_MISSING
    assert catalog.validate(program_draft(command="no\nde"), None) == ServerProblem.COMMAND_INVALID
    assert catalog.validate(program_draft(working_folder="relative/folder"), None) == ServerProblem.FOLDER_NOT_ABSOLUTE
    assert catalog.validate(program_draft(working_folder=str(tmp_path)), None) == ServerProblem.NONE
    assert catalog.validate(program_draft(environment=[SecretPairDraft("1 BAD", "x", False)]), None) == ServerProblem.NAME_INVALID
    assert catalog.validate(program_draft(arguments=["a\0b"]), None) == ServerProblem.VALUE_INVALID
    assert catalog.validate(program_draft(call_timeout=timedelta(seconds=1)), None) == ServerProblem.TIMEOUT_OUT_OF_RANGE


async def test_saving_a_program_pins_it_and_an_edit_of_its_command_pins_again(tmp_path: Path) -> None:
    first = write_program(tmp_path / "one", "one")
    second = write_program(tmp_path / "two", "two")
    store, catalog = await start(tmp_path)

    assert await catalog.save(None, program_draft(label="notes", command=str(first), enabled=False)) == ServerProblem.NONE
    saved = await store.get("notes")
    assert saved is not None
    assert saved.program_pin is not None
    assert saved.program_pin.sha256 == sha(first)

    edited = await catalog.get_draft("notes")
    assert edited is not None
    edited.command = str(second)
    assert await catalog.save("notes", edited) == ServerProblem.NONE
    moved = await store.get("notes")
    assert moved is not None
    assert moved.program_pin is not None
    assert moved.program_pin.sha256 == sha(second)
    assert await catalog.save(None, program_draft(label="notes", command=str(first))) == ServerProblem.LABEL_TAKEN
    assert await catalog.save(None, program_draft(label="bad label")) == ServerProblem.LABEL_INVALID


async def test_the_switch_for_plain_http_is_not_for_a_program_or_a_server_that_is_not_there(tmp_path: Path) -> None:
    _, catalog = await start(tmp_path, program("alpha", "node"), connect_timeout=NO_ANSWER_NEEDED)

    assert await catalog.set_plain_http_in_lan("alpha", True, "2026-11-15") == ServerProblem.ADDRESS_INVALID
    assert await catalog.set_plain_http_in_lan("nobody", True, "2026-11-15") == ServerProblem.LABEL_MISSING


# ---- the test and "Use the new program" ----


async def test_a_test_starts_the_program_for_a_moment_and_lists_its_tools(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "prog")
    _, catalog = await start(tmp_path)

    result = await catalog.test(program_draft(command=str(launcher)), None)

    assert result.outcome == Outcome.STARTED
    assert {"add", "now"} <= set(result.tools)


async def test_a_test_of_a_saved_program_that_changed_is_refused_and_starts_nothing_until_the_new_program_is_confirmed(
    tmp_path: Path,
) -> None:
    launcher = write_program(tmp_path / "prog")
    marker = tmp_path / "started"
    store, catalog = await start(tmp_path)
    await store.save(program("files", launcher, environment={"FAKE_STARTED_FILE": str(marker)}, enabled=False))
    change_program(launcher)
    await catalog.refresh()
    draft = await catalog.get_draft("files")
    assert draft is not None

    result = await catalog.test(draft, "files")

    assert result.outcome == Outcome.PROGRAM_CHANGED
    assert not marker.exists()  # nothing started
    assert await catalog.confirm_new_program("files") == ServerProblem.NONE
    pinned = await store.get("files")
    assert pinned is not None
    assert pinned.program_pin is not None
    assert pinned.program_pin.sha256 == sha(launcher)
    again = await catalog.test(draft, "files")
    assert again.outcome == Outcome.STARTED  # the confirmed program is the pinned one


async def test_using_the_new_program_says_what_is_wrong_when_there_is_none_to_use(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "prog")
    store, catalog = await start(
        tmp_path, program("files", launcher, enabled=False), server("web", "https://x.example.com/mcp", enabled=False)
    )
    launcher.unlink()
    (tmp_path / "prog" / "server.py").unlink()

    assert await catalog.confirm_new_program("files") == ServerProblem.COMMAND_INVALID  # nothing is changed
    assert await catalog.confirm_new_program("web") == ServerProblem.LABEL_MISSING  # an address has no program
    assert await catalog.confirm_new_program("nobody") == ServerProblem.LABEL_MISSING
    kept = await store.get("files")
    assert kept is not None
    assert kept.program_pin is not None


# ---- import of a file ----


def write_json(path: Path, value: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


async def test_import_reads_a_file_adds_only_the_ticked_servers_and_never_trusts_them_or_sets_the_switch(tmp_path: Path) -> None:
    file = write_json(
        tmp_path / "work" / ".mcp.json",
        {
            "mcpServers": {
                "one": {"command": "node"},
                "two": {"command": "python", "env": {"KEY": "s3cret-value"}},
                "net": {"type": "http", "url": "http://192.168.1.5:8080/mcp"},
            }
        },
    )
    store, catalog = await start(tmp_path, program("alpha", "node", enabled=False))

    preview = await catalog.read_import_file(ImportSourceKind.PROJECT_FILE, str(file))

    assert preview.problem == ImportProblem.NONE
    assert preview.path == str(file)
    assert [s.label for s in preview.servers] == ["one", "two"]
    assert [(s.name, s.reason) for s in preview.skipped] == [("net", ImportSkipReason.NETWORK_SERVER)]
    assert "s3cret" not in repr(preview)
    assert [s.label for s in await store.list()] == ["alpha"]  # reading adds nothing

    assert await catalog.import_(preview, ["two"]) == 1

    assert [s.label for s in catalog.local_servers] == ["alpha", "two"]
    two = await store.get("two")
    assert two is not None
    assert two.imported_from == ".mcp.json"
    assert (two.trusted, two.plain_http_in_lan, two.enabled, two.reviewed, dict(two.tool_classes)) == (
        False,
        False,
        False,
        False,
        {},
    )
    assert dict(two.environment) == {"KEY": "s3cret-value"}
    assert await catalog.import_(ImportPreview(problem=ImportProblem.NONE, servers=(), skipped=()), ["one"]) == 0  # not made here


async def test_a_file_that_is_not_there_or_not_a_list_is_said_so(tmp_path: Path) -> None:
    _, catalog = await start(tmp_path)
    bare = write_json(tmp_path / "bare.json", {"nothing": 1})

    assert (await catalog.read_import_file(ImportSourceKind.PROJECT_FILE, str(tmp_path / "missing.json"))).problem == (
        ImportProblem.NOT_FOUND
    )
    assert (await catalog.read_import_file(ImportSourceKind.PROJECT_FILE, str(bare))).problem == ImportProblem.NO_SERVER_LIST
    assert catalog.find_import_file(ImportSourceKind.CURSOR) is None  # the importer looks in the test's own home only
    assert ImportNote.NEEDS_VALUE.value == "needsValue"


async def test_importing_pins_the_program_like_adding_one_does(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "bin")
    file = write_json(tmp_path / "import" / "mcp.json", {"mcpServers": {"notes": {"command": str(launcher), "args": ["--x"]}}})
    store, catalog = await start(tmp_path)

    preview = await catalog.read_import_file(ImportSourceKind.PROJECT_FILE, str(file))
    added = await catalog.import_(preview, [s.label for s in preview.servers])

    assert added == 1
    [saved] = await store.list()
    assert saved.program_pin is not None
    assert saved.program_pin.sha256 == sha(launcher)


# ---- scan ----


@dataclass(slots=True)
class FakeScanner:
    """A scanner that answers what it is given, and keeps what it was asked."""

    result: McpScanResult
    options: McpScanOptions | None = None
    current: list[McpServerRecord] = field(default_factory=list[McpServerRecord])
    wait: asyncio.Event | None = None

    @property
    def apps(self) -> tuple[McpImportSource, ...]:
        return (McpImportSource.CLAUDE_DESKTOP, McpImportSource.VS_CODE, McpImportSource.LM_STUDIO)

    async def scan(
        self,
        options: McpScanOptions,
        current: Sequence[McpServerRecord],
        progress: Callable[[McpScanProgress], None] | None = None,
    ) -> McpScanResult:
        self.options, self.current = options, list(current)
        if self.wait is not None:
            await self.wait.wait()
        if progress is not None:
            progress(McpScanProgress(2, 5))
        return self.result


def some_findings() -> McpScanResult:
    desktop = McpImportSource.CLAUDE_DESKTOP
    return McpScanResult(
        apps=(McpScanApp(desktop, "Claude Desktop", True, 3), McpScanApp(McpImportSource.LM_STUDIO, "LM Studio", False, 0)),
        ports_checked=2000,
        findings=(
            McpFinding(
                "github",
                "Claude Desktop",
                desktop,
                server(
                    "github",
                    "",
                    command="docker",
                    environment={"GITHUB_TOKEN": "ghp_VERYSECRET"},
                    imported_from="Claude Desktop",
                    trusted=True,
                    plain_http_in_lan=True,
                ),
                McpFindingState.NEW,
                "docker run github",
                ("GITHUB_TOKEN",),
            ),
            McpFinding(
                "notes",
                "Claude Desktop",
                desktop,
                server("notes", "", command="node", imported_from="Claude Desktop"),
                McpFindingState.ALREADY_ADDED,
                "node",
                (),
            ),
            McpFinding(
                "needs",
                "Claude Desktop",
                desktop,
                server("needs", "", command="python", environment={"KEY": ""}, imported_from="Claude Desktop", enabled=True),
                McpFindingState.NEEDS_VALUE,
                "python",
                ("KEY",),
            ),
            McpFinding(
                "linear", "Claude Desktop", desktop, None, McpFindingState.NETWORK_LATER, "https://mcp.linear.app/sse", ()
            ),
            McpFinding("odd", "Claude Desktop", desktop, None, McpFindingState.NOT_UNDERSTOOD, "", (), detail="no program"),
            McpFinding(
                "calendar",
                "",
                None,
                server("calendar", "http://127.0.0.1:8123/mcp", imported_from="x"),
                McpFindingState.NEW,
                "http://127.0.0.1:8123/mcp",
                (),
                server_name="calendar-server 1.2",
                tool_count=3,
            ),
        ),
        took=timedelta(seconds=4.2),
    )


async def test_without_a_scanner_the_catalog_cannot_scan_and_says_so(tmp_path: Path) -> None:
    _, catalog = await start(tmp_path)

    assert catalog.can_scan is False
    assert list(catalog.scan_app_names) == []
    with pytest.raises(RuntimeError):
        await catalog.scan(ScanOptionsInfo())


async def test_a_scan_goes_to_the_scanner_with_the_persons_servers_and_comes_back_with_names_only(tmp_path: Path) -> None:
    scanner = FakeScanner(some_findings())
    _, catalog = await start(tmp_path, program("alpha", "node", enabled=False), scanner=scanner)
    steps: list[tuple[int, int]] = []

    assert catalog.can_scan is True
    assert list(catalog.scan_app_names) == ["Claude Desktop", "VS Code", "LM Studio"]
    assert list(catalog.scan_port_ranges) == [PortRangeInfo(3000, 3999), PortRangeInfo(8000, 8999)]

    result = await catalog.scan(ScanOptionsInfo(other_apps=True, this_computer=False), lambda d, t: steps.append((d, t)))

    assert scanner.options is not None
    assert (scanner.options.other_apps, scanner.options.this_computer) == (True, False)
    assert [e.label for e in scanner.current] == ["alpha"]
    assert steps == [(2, 5)]
    assert [(a.name, a.installed, a.found) for a in result.apps] == [("Claude Desktop", True, 3), ("LM Studio", False, 0)]
    assert (result.ports_checked, round(result.seconds, 1)) == (2000, 4.2)
    assert [f.label for f in result.findings] == ["github", "notes", "needs", "linear", "odd", "calendar"]
    assert [f.id for f in result.findings] == ["0", "1", "2", "3", "4", "5"]
    assert [f.state for f in result.findings] == [
        ScanFindingState.NEW,
        ScanFindingState.ALREADY_ADDED,
        ScanFindingState.NEEDS_VALUE,
        ScanFindingState.NETWORK_LATER,
        ScanFindingState.NOT_UNDERSTOOD,
        ScanFindingState.NEW,
    ]
    github, calendar = result.findings[0], result.findings[5]
    assert (github.from_app, github.is_program, github.found_in, github.where) == (
        True,
        True,
        "Claude Desktop",
        "docker run github",
    )
    assert github.secret_names == ("GITHUB_TOKEN",)
    assert (calendar.from_app, calendar.is_program, calendar.server_name, calendar.tool_count) == (
        False,
        False,
        "calendar-server 1.2",
        3,
    )
    assert result.findings[4].detail == "no program"
    assert "VERYSECRET" not in repr(result)


async def test_adding_findings_adds_the_new_ones_the_one_that_needs_a_value_switched_off_and_a_probe_as_found_by_a_scan(
    tmp_path: Path,
) -> None:
    store, catalog = await start(tmp_path, program("alpha", "node", enabled=False), scanner=FakeScanner(some_findings()))
    result = await catalog.scan(ScanOptionsInfo())

    added = await catalog.add_found(result, ["0", "1", "2", "3", "4", "5", "99", "x", "0"])

    assert added == 3
    store = {s.label: s for s in await store.list()}
    assert sorted(store) == ["alpha", "calendar", "github", "needs"]
    github = store["github"]
    assert (dict(github.environment), github.imported_from) == ({"GITHUB_TOKEN": "ghp_VERYSECRET"}, "Claude Desktop")
    assert store["needs"].enabled is False
    assert (store["calendar"].imported_from, store["calendar"].url) == ("scan", "http://127.0.0.1:8123/mcp")
    # A scan never marks a server trusted or turns on the switch, whatever the finding carried.
    assert all(not (s.trusted or s.plain_http_in_lan) for s in store.values())
    assert await catalog.add_found(result, ["0", "5"]) == 0  # they are in the list now
    unknown = ScanResultInfo(apps=(), ports_checked=0, findings=(), seconds=0.0)
    assert await catalog.add_found(unknown, ["0"]) == 0  # a result the catalog never made adds nothing


async def test_a_cancelled_scan_is_cancelled_so_the_sheet_can_say_stopped(tmp_path: Path) -> None:
    scanner = FakeScanner(some_findings(), wait=asyncio.Event())
    _, catalog = await start(tmp_path, scanner=scanner)

    task = asyncio.create_task(catalog.scan(ScanOptionsInfo()))
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
