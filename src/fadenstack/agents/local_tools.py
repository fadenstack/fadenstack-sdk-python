"""What the Tools view and the MCP module share. The layers keep `@fadenstack/ui` from importing a module and a module from
importing `@fadenstack/ui` (the architecture test), so the contract sits here, in the core, as .NET puts it in
`Fadenstack.Agents` (`Fadenstack.LocalTools`): `@fadenstack/ui` builds its view models on `LocalToolsCatalog`, and
`@fadenstack/mcp` implements it over the person's servers (`McpToolsCatalog`). TypeScript: `@fadenstack/agents`
`localTools.ts`. .NET: `LocalTools.cs`. The Python SDK holds both: the address side is TypeScript's (a pasted configuration is
imported by text), and what only a program on a computer has is .NET's (a stdio server with its arguments, working folder and
environment, the program's pin, the import of another app's file and the scan).

Python adaptations: the string unions are `StrEnum`s with TypeScript's values; the values are frozen dataclasses, their
lists are tuples; the two drafts are plain (mutable) dataclasses, as the sheet edits them; durations are `timedelta`
(`callTimeoutSeconds` is `call_timeout`); there is no `signal` (Python cancels the task); `import` is `import_`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from fadenstack.client import AgentToolInfo, ToolClass

__all__ = [
    "AppToolInfo",
    "CloudToolInfo",
    "CloudToolsResult",
    "CloudToolsStatus",
    "ImportCandidateInfo",
    "ImportNote",
    "ImportPreview",
    "ImportProblem",
    "ImportSkipInfo",
    "ImportSkipReason",
    "ImportSourceKind",
    "LocalPlainHttpRefusal",
    "LocalProgramChange",
    "LocalServerFailure",
    "LocalServerInfo",
    "LocalServerState",
    "LocalStartRefusal",
    "LocalToolClass",
    "LocalToolInfo",
    "LocalToolRaise",
    "LocalToolsCatalog",
    "PortRangeInfo",
    "ScanAppInfo",
    "ScanFindingInfo",
    "ScanFindingState",
    "ScanOptionsInfo",
    "ScanResultInfo",
    "SecretPairDraft",
    "ServerDraft",
    "ServerProblem",
    "ServerTestInfo",
    "TestOutcome",
    "ToolsPolicy",
    "clear_server_secrets",
    "cloud_tool_of",
    "new_server_draft",
]


class ToolsPolicy(StrEnum):
    """What the agent's local MCP policy says; the page's banner."""

    UNKNOWN = "unknown"
    """Not known yet: nobody is signed in, or the agent has not started."""
    ALLOWED = "allowed"
    """The organisation (or, standalone, the app) lets this assistant use MCP servers."""
    NOT_ALLOWED = "notAllowed"
    """It has not allowed it."""
    DEVELOPER_MODE = "developerMode"
    """Any server, for this person only."""


class LocalServerFailure(StrEnum):
    """Why a local server failed (`LocalServerInfo.failure`; the MCP module's `McpFailure`, the same values). .NET:
    `LocalServerFailure`."""

    OTHER = "other"
    NO_ANSWER = "noAnswer"
    PROGRAM_NOT_FOUND = "programNotFound"
    SIGN_IN_REFUSED = "signInRefused"
    UNREACHABLE = "unreachable"
    KEPT_STOPPING = "keptStopping"
    STOPPED = "stopped"


class LocalServerState(StrEnum):
    """Where a local server stands."""

    OFF = "off"
    STARTING = "starting"
    """Switched on, and the agent has not attached it yet (it is attached at the start of the next message)."""
    RUNNING = "running"
    FAILED = "failed"
    NOT_ALLOWED = "notAllowed"
    PROGRAM_CHANGED = "programChanged"
    """The program (or its script) is not the one the person added: another file, other content, or gone. It does not run until
    the person says "Use the new program" or removes it (`LocalServerInfo.program_change` says what differs). .NET:
    `ProgramChanged`."""


class LocalProgramChange(StrEnum):
    """What differs about a local server's program since the person added it (the MCP module's reason, in the view's terms).
    .NET: `LocalProgramChange`."""

    HASH = "hash"
    """A file has other content than when it was pinned."""
    PATH = "path"
    """The command now names another file."""
    MISSING = "missing"
    """The program or its script is not there."""


class LocalStartRefusal(StrEnum):
    """Why a program server was not started (the MCP module's reason, in the view's terms). .NET: `LocalStartRefusal`."""

    SHELL_CHARACTER = "shellCharacter"
    """A `.cmd` or `.bat` program runs through `cmd.exe`, and an argument holds a character it reads as a command."""


class LocalToolClass(StrEnum):
    """The class a tool has now (what decides whether a call asks): a server's word alone never makes it `read`."""

    UNKNOWN = "unknown"
    """Not marked: every call asks."""
    READ = "read"
    """Reads only: the server is trusted and says so, or the person raised the tool."""
    WRITE = "write"
    """The person raised the tool to write."""
    DESTRUCTIVE = "destructive"
    """The server says it may delete or overwrite: always asks, and no raise can lower it."""


class LocalToolRaise(StrEnum):
    """The person's raise of one tool, or none."""

    NONE = "none"
    """No raise: the tool is as it arrives."""
    READ = "read"
    WRITE = "write"


class LocalPlainHttpRefusal(StrEnum):
    """Why plain http to a server was refused (the MCP module's reason, in the view's terms)."""

    NO_OPT_IN = "noOptIn"
    """The address is beyond this computer and the person has not turned on the switch."""
    NOT_LOCAL = "notLocal"
    """The switch is on, but the address is not on the local network."""
    SECRET = "secret"  # noqa: S105 - the name of a reason, not a secret
    """The server is sent a header value: never over plain http beyond this computer."""
    NOT_ALLOWED = "notAllowed"
    """The agent's profile or this computer's policy does not allow plain http on the local network."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalToolInfo:
    """What a server says about one of its tools, with the class the tool has now and the person's raise."""

    name: str
    description: str
    class_: LocalToolClass
    """The class the tool has now. TypeScript: `class`."""
    raise_: LocalToolRaise
    """The person's raise of this tool. TypeScript: `raise`."""
    title: str | None = None
    read_only: bool | None = None
    """The server's own word: it counts only from a server marked trusted. TypeScript: `readOnly`."""
    destructive: bool | None = None
    """The server's own word: it always counts, and it is a floor no raise goes below."""
    idempotent: bool | None = None
    open_world: bool | None = None
    """TypeScript: `openWorld`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalServerInfo:
    """One of the person's local servers with where it stands. Never carries a secret."""

    label: str
    where: str
    """The program's name or the address."""
    enabled: bool
    state: LocalServerState
    tools_changed: bool
    """The server changed its tools after it was attached. TypeScript: `toolsChanged`."""
    origin: str
    """Where it came from: "typed" or the configuration it was imported from (`mcpServers`, `servers`)."""
    tools: tuple[LocalToolInfo, ...]
    secret_names: tuple[str, ...]
    """The names, never the values, of the environment variables or headers the server takes. TypeScript: `secretNames`."""
    missing_values: tuple[str, ...]
    """The names among `secret_names` that have no value. TypeScript: `missingValues`."""
    call_timeout: timedelta
    """The longest one call may take. TypeScript: `callTimeoutSeconds`."""
    trusted: bool
    """The server's read-only hints count (the person, or the administrator, marked it trusted)."""
    plain_http_applies: bool
    """The server is an address over plain http beyond this computer: the switch "Allow plain http on the local network"
    applies. TypeScript: `plainHttpApplies`."""
    plain_http_in_lan: bool
    """The person's switch is on. TypeScript: `plainHttpInLan`."""
    detail: str | None = None
    """The last error (`failed`) or the policy's reason (`notAllowed`), in English: for "Copy details", not for the card."""
    failure: LocalServerFailure | None = None
    """What kind of failure it was (`failed`; sdk 0.3.1-rc.4): the card names it in the panel's language. `None`
    otherwise."""
    running_since: datetime | None = None
    """When the server was seen running first (an aware `datetime` in UTC); `None` while it is not running. TypeScript:
    `runningSince`."""
    plain_http_refusal: LocalPlainHttpRefusal | None = None
    """Why a connection over plain http was refused; `None` when it was not. TypeScript: `plainHttpRefusal`."""
    is_program: bool = False
    """The server starts a program (otherwise it is an address). .NET: `IsProgram`."""
    start_refusal: LocalStartRefusal | None = None
    """Why the program was not started; `None` when it was not refused. .NET: `StartRefusal`."""
    program_change: LocalProgramChange | None = None
    """What differs about the program (`LocalServerState.PROGRAM_CHANGED`); `None` otherwise. .NET: `ProgramChange`."""
    only_runner_checked: bool = False
    """The program is a runner (`npx`, `uvx`, `docker`, ...) and no script among its arguments is pinned: only the runner is
    checked, and the package it fetches can change. .NET: `OnlyRunnerChecked`."""
    program_pinned: bool = False
    """The program has a pin: it is checked before every start. False for an entry kept before pins, until its next start.
    .NET: `ProgramPinned`."""


@dataclass(slots=True)
class SecretPairDraft:
    """A header's name and value while the person edits them."""

    name: str
    value: str = field(repr=False)
    """The new value. Empty with `is_kept`: the saved value stays. Not in `repr`: it is a secret (a token), and a log line or a
    traceback must never print it (.NET: `McpSecretPair.ToString` writes `name=***`)."""
    is_kept: bool
    """The value is the one saved earlier, which the page never sees (it shows dots). TypeScript: `isKept`."""


@dataclass(slots=True)
class ServerDraft:
    """A server as the add and edit sheet holds it."""

    label: str = ""
    enabled: bool = True
    url: str = ""
    headers: list[SecretPairDraft] = field(default_factory=list[SecretPairDraft])
    call_timeout: timedelta = timedelta(seconds=120)
    """TypeScript: `callTimeoutSeconds`."""
    is_program: bool = False
    """The draft starts a program (`command`, `arguments`, `working_folder`, `environment`) instead of using an address (`url`,
    `headers`). PARITY: .NET's default is a program; here the default stays an address, as the draft's positional shape is
    TypeScript's. .NET: `IsProgram`."""
    command: str = ""
    arguments: list[str] = field(default_factory=list[str])
    working_folder: str = ""
    environment: list[SecretPairDraft] = field(default_factory=list[SecretPairDraft])


def new_server_draft() -> ServerDraft:
    """A new, empty draft. TypeScript: `newServerDraft`."""
    return ServerDraft("", True, "", [], timedelta(seconds=120))


def clear_server_secrets(draft: ServerDraft) -> None:
    """Forgets every typed header value of a draft (a draft is not kept once it was saved or tested). TypeScript:
    `clearServerSecrets`."""
    for pair in (*draft.headers, *draft.environment):
        pair.value = ""


class ServerProblem(StrEnum):
    """What is wrong with a draft."""

    NONE = "none"
    LABEL_MISSING = "labelMissing"
    LABEL_INVALID = "labelInvalid"
    LABEL_TAKEN = "labelTaken"
    COMMAND_MISSING = "commandMissing"
    COMMAND_INVALID = "commandInvalid"
    FOLDER_NOT_ABSOLUTE = "folderNotAbsolute"
    NAME_INVALID = "nameInvalid"
    VALUE_INVALID = "valueInvalid"
    ADDRESS_MISSING = "addressMissing"
    ADDRESS_INVALID = "addressInvalid"
    TIMEOUT_OUT_OF_RANGE = "timeoutOutOfRange"
    TOO_MANY_HEADERS = "tooManyHeaders"
    PLAIN_HTTP_WITH_HEADERS = "plainHttpWithHeaders"
    """Plain http beyond this computer with a header value: headers hold tokens, so they need https."""
    PLAIN_HTTP_NOT_LOCAL = "plainHttpNotLocal"
    """Plain http to an address outside the local network."""


class TestOutcome(StrEnum):
    """How a test of a server went."""

    NOT_ALLOWED = "notAllowed"
    """The policy does not allow local servers: nothing was sent."""
    STARTED = "started"
    FAILED = "failed"
    PROGRAM_CHANGED = "programChanged"
    """The saved program is not the one the person added: nothing was started (`LocalServerState.PROGRAM_CHANGED`)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ServerTestInfo:
    """The result of a test. `error` is a short cleaned line, never a secret."""

    outcome: TestOutcome
    tools: tuple[str, ...]
    error: str | None = None
    plain_http: LocalPlainHttpRefusal | None = None
    """Why plain http to the server was refused, when it was: nothing was sent. TypeScript: `plainHttp`."""
    start_refusal: LocalStartRefusal | None = None
    """Why the program was not started, when it was refused: the view says it in its own words. .NET: `StartRefusal`."""


class ImportProblem(StrEnum):
    """Why a pasted configuration could not be read."""

    NONE = "none"
    EMPTY = "empty"
    """Nothing was pasted."""
    NOT_JSON = "notJson"
    NO_SERVER_LIST = "noServerList"
    TOO_LARGE = "tooLarge"
    NOT_FOUND = "notFound"
    """The file is not there (the import of another app's file)."""
    UNREADABLE = "unreadable"
    """The file cannot be read or is not JSON."""


class ImportSourceKind(StrEnum):
    """The programs whose server list can be imported. .NET: `ImportSourceKind`."""

    CLAUDE_DESKTOP = "claudeDesktop"
    VS_CODE = "vsCode"
    CURSOR = "cursor"
    PROJECT_FILE = "projectFile"


class ImportNote(StrEnum):
    """Something the person should know about a server before they tick it."""

    HEADERS_LEFT_OUT = "headersLeftOut"
    """One or more headers were left out (a placeholder or not text); `detail` names them."""
    NEEDS_VALUE = "needsValue"
    """VS Code asks for a value when the server starts; it is empty here and the server stays off. .NET: `NeedsValue`."""
    HAS_PLACEHOLDERS = "hasPlaceholders"
    """Placeholders that are not expanded are kept as written. .NET: `HasPlaceholders`."""
    IGNORED_FIELDS = "ignoredFields"
    """Fields this app does not use were left out (`detail` names them). .NET: `IgnoredFields`."""
    RENAMED = "renamed"
    """The name was not a valid label and became the entry's label. .NET: `Renamed`."""
    WAS_OFF = "wasOff"
    """The other program had the server switched off. .NET: `WasOff`."""


class ImportSkipReason(StrEnum):
    """Why a server of a pasted configuration is not offered."""

    PROGRAM = "program"
    """It starts a program (TypeScript: "which a browser cannot do")."""
    SSE = "sse"
    """It uses the old SSE transport."""
    NETWORK_SERVER = "networkServer"
    """Plain http beyond this computer: it is added by hand, with the switch."""
    NOTHING_TO_START = "nothingToStart"
    """It has no address."""
    LABEL_TAKEN = "labelTaken"
    """The person's list already has a server of that name."""
    NOT_VALID = "notValid"
    """It breaks a rule; `problem` says which."""
    NOT_UNDERSTOOD = "notUnderstood"


@dataclass(frozen=True, slots=True, kw_only=True)
class ImportCandidateInfo:
    label: str
    where: str
    notes: tuple[ImportNote, ...]
    detail: str | None = None
    """The names of the headers (or fields) that were left out."""
    original_name: str = ""
    """The name the server had in the other app's file. .NET: `OriginalName`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ImportSkipInfo:
    name: str
    reason: ImportSkipReason
    problem: ServerProblem | None = None
    """The rule it breaks, with `not_valid`."""
    detail: str | None = None
    """The field that broke a rule, or the address without its query (an import of a file). .NET: `Detail`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ImportPreview:
    """What was found in a pasted configuration. Nothing is copied until `LocalToolsCatalog.import_`; an import never turns on
    the plain-http switch or marks a server trusted, and every server comes in switched off. The pasted text may hold header
    values: the preview carries names only."""

    problem: ImportProblem
    servers: tuple[ImportCandidateInfo, ...]
    skipped: tuple[ImportSkipInfo, ...]
    path: str | None = None
    """The file read (an import of another app's file). .NET: `Path`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ScanOptionsInfo:
    """What a scan looks at: the person ticks the places on the scan sheet. .NET: `ScanOptionsInfo`."""

    other_apps: bool = True
    """Other apps' MCP settings files."""
    this_computer: bool = True
    """Servers answering on this computer's loopback ports."""


@dataclass(frozen=True, slots=True)
class PortRangeInfo:
    """A range of loopback ports a scan looks at, both ends included. .NET: `PortRangeInfo`."""

    from_port: int
    """`From` in .NET (`from` is a keyword here)."""
    to_port: int
    """`To` in .NET."""


class ScanFindingState(StrEnum):
    """What the person can do with a finding of a scan. .NET: `ScanFindingState`."""

    NEW = "new"
    """Not among the person's servers: it can be ticked and added."""
    ALREADY_ADDED = "alreadyAdded"
    """The person has a server that starts the same program or has the same address."""
    NETWORK_LATER = "networkLater"
    """An address that is not on this computer: a scan does not add it; the person types it in."""
    NEEDS_VALUE = "needsValue"
    """It can be added, but a value it needs is empty: it is added switched off."""
    NOT_UNDERSTOOD = "notUnderstood"
    """The entry could not be read; shown with the reason, not addable."""


@dataclass(frozen=True, slots=True)
class ScanAppInfo:
    """One app the scan looked in: whether it is on this computer, and how many servers it had. .NET: `ScanAppInfo`."""

    name: str
    installed: bool
    found: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ScanFindingInfo:
    """One server a scan found. Names of secrets only, never a value; `id` is what `LocalToolsCatalog.add_found` takes. .NET:
    `ScanFindingInfo`."""

    id: str
    label: str
    found_in: str
    """The app whose settings had it ("Claude Desktop"), or "This computer" for a server answering on a port."""
    from_app: bool
    """Found in another app's settings (otherwise answering on this computer)."""
    is_program: bool
    where: str
    """The program with its arguments, or the address."""
    state: ScanFindingState
    secret_names: tuple[str, ...] = ()
    server_name: str | None = None
    """What a server answering on a port called itself."""
    tool_count: int | None = None
    detail: str | None = None
    """Why it was not understood."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ScanResultInfo:
    """What a scan found. .NET: `ScanResultInfo`."""

    apps: tuple[ScanAppInfo, ...]
    ports_checked: int
    findings: tuple[ScanFindingInfo, ...]
    seconds: float


class CloudToolsStatus(StrEnum):
    """Whether the organisation's tools could be listed."""

    NOT_SIGNED_IN = "notSignedIn"
    """Nobody is signed in or the agent has not started."""
    LISTED = "listed"
    NOT_LISTED = "notListed"
    """The server does not list its tools (an older one)."""
    UNAVAILABLE = "unavailable"
    """The list could not be loaded right now."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CloudToolInfo:
    """A tool of the organisation's server, as "On your server" lists it."""

    name: str
    server: str
    description: str
    allowed: bool
    """This assistant's tool rules let it be offered and run."""
    enabled: bool
    """Switched on; an administrator may have switched it off."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AppToolInfo:
    """A tool the app itself gives the agent (its `host` tools), as "In this app" lists it: not an MCP, gateway or SDK
    built-in tool."""

    name: str
    description: str
    tool_class: ToolClass
    """What the tool does to things: the class the agent runs it under. TypeScript: `toolClass`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CloudToolsResult:
    status: CloudToolsStatus
    tools: tuple[CloudToolInfo, ...]


def cloud_tool_of(tool: AgentToolInfo) -> CloudToolInfo:
    """The cloud tools of an agent's server as the page lists them (`AgentToolInfo` carries the same fields). TypeScript:
    `cloudToolOf`."""
    return CloudToolInfo(
        name=tool.name, server=tool.server, description=tool.description, allowed=tool.allowed, enabled=tool.enabled
    )


class LocalToolsCatalog(Protocol):
    """Everything the Tools view shows and changes: the person's local MCP servers with their tools, and the cloud tools of
    their server. Secrets of a server never leave the host: a draft carries only names and "kept" marks, and the host puts
    the saved values back when it stores the draft. The lists are a snapshot the catalog keeps up to date (`refresh`, and
    `on_changed` tells when it moved), because a browser's database answers asynchronously. .NET: `ILocalToolsCatalog`."""

    @property
    def signed_in(self) -> bool:
        """The agent is running for a signed-in person: the lists are real. TypeScript: `signedIn`."""
        ...

    @property
    def policy(self) -> ToolsPolicy: ...

    @property
    def governed(self) -> bool:
        """The agent is connected to an organisation's server; `False` while that is not known yet and in standalone mode
        ("On your server" is then not shown)."""
        ...

    @property
    def app_tools(self) -> Sequence[AppToolInfo]:
        """The tools the app itself gives the agent (source `host`); empty while the agent has not started. TypeScript:
        `appTools`."""
        ...

    @property
    def servers_kept_on_disk(self) -> bool:
        """The list of servers is written to the browser's database (header values sealed); `False`: it is kept in memory
        until the page closes. TypeScript: `serversKeptOnDisk`."""
        ...

    @property
    def servers_unreadable(self) -> bool:
        """The saved list could not be read; it starts empty. TypeScript: `serversUnreadable`."""
        ...

    @property
    def local_servers(self) -> Sequence[LocalServerInfo]:
        """TypeScript: `localServers`."""
        ...

    @property
    def plain_http_permitted(self) -> bool:
        """Plain http on the local network is allowed here: the agent's profile says `local_mcp.plain_http: allow` and this
        computer's policy allows it (`plainHttpPermitted`). The person's switch per server is still needed. `False`: the view
        hides the switch. TypeScript: `plainHttpPermitted`."""
        ...

    @property
    def marks_are_yours(self) -> bool:
        """The person's own marks count (standalone); `False`: an administrator's do, and the view shows them without a way
        to change them. TypeScript: `marksAreYours`."""
        ...

    async def refresh(self) -> None:
        """Reads the person's servers again; the lists are up to date when it returns."""
        ...

    async def get_cloud_tools(self) -> CloudToolsResult:
        """Loads the cloud tools for this assistant (`GET /v1/agents/{agent}/tools`). TypeScript: `getCloudTools`."""
        ...

    async def set_enabled(self, label: str, enabled: bool) -> None:
        """Switches a server on or off; it holds from the next message."""
        ...

    async def set_trusted(self, label: str, trusted: bool) -> None:
        """Marks a server trusted or not: only a trusted server's read-only hints count. From the next message."""
        ...

    async def set_tool_class(self, label: str, tool: str, raise_: LocalToolRaise) -> None:
        """The person's raise of one tool: read, write or none. A tool the server says is destructive is never lowered: the
        raise is not kept for it."""
        ...

    async def set_plain_http_in_lan(self, label: str, on: bool, warning_version: str | None = None) -> ServerProblem:
        """The switch "Allow plain http on the local network" of a server. Turning it on needs the version of the warning
        the person confirmed just before (`warning_version`); the problem when the server cannot have it."""
        ...

    async def get_draft(self, label: str) -> ServerDraft | None:
        """A draft of a saved server for the edit sheet (header names, never values); `None` for an unknown label."""
        ...

    def validate(self, draft: ServerDraft, original_label: str | None) -> ServerProblem:
        """Checks a draft without saving it. `original_label` is the server being edited, `None` for a new one."""
        ...

    async def save(self, original_label: str | None, draft: ServerDraft) -> ServerProblem:
        """Saves a new server (`original_label` `None`) or replaces one; the problem when it is not valid."""
        ...

    async def remove(self, label: str) -> None: ...

    async def test(self, draft: ServerDraft, original_label: str | None) -> ServerTestInfo:
        """Connects to the draft's server for a moment, lists its tools and closes. Nothing is sent where the policy does not
        allow it."""
        ...

    async def read_import(self, text: str) -> ImportPreview:
        """Reads a pasted configuration (`mcpServers` or `servers`). TypeScript: `readImport`."""
        ...

    async def import_(self, preview: ImportPreview, labels: Sequence[str]) -> int:
        """Adds the ticked servers (by their labels in `preview`), every one switched off; returns how many were added.
        TypeScript: `import`."""
        ...

    async def restart(self, label: str) -> None:
        """Stops the server and starts it again (it holds from the next message)."""
        ...

    async def confirm_new_program(self, label: str) -> ServerProblem:
        """ "Use the new program": the person confirms the program a changed server names now. It is pinned again and the
        server starts with it. The problem when the command names no file that can be read now (nothing is changed). .NET:
        `ConfirmNewProgramAsync`."""
        ...

    def find_import_file(self, source: ImportSourceKind) -> str | None:
        """The file this computer has for the source, or `None`. .NET: `FindImportFile`."""
        ...

    async def read_import_file(self, source: ImportSourceKind, path: str | None) -> ImportPreview:
        """Reads another program's server list. `path` `None`: this computer's own file for the source. .NET:
        `ReadImportAsync`."""
        ...

    @property
    def can_scan(self) -> bool:
        """The host has a scanner: otherwise the page hides its Scan buttons. .NET: `CanScan`."""
        ...

    @property
    def scan_app_names(self) -> Sequence[str]:
        """The apps a scan can look in on this operating system, by name, in the order the sheet lists them. .NET:
        `ScanAppNames`."""
        ...

    @property
    def scan_port_ranges(self) -> Sequence[PortRangeInfo]:
        """The loopback port ranges a scan looks at. .NET: `ScanPortRanges`."""
        ...

    async def scan(self, options: ScanOptionsInfo, progress: Callable[[int, int], None] | None = None) -> ScanResultInfo:
        """Looks for MCP servers where the person ticked: reads and probes only, never starts a program, sends nothing off this
        computer. `progress` gets the steps done and the steps in all; cancelling the awaiting task is Cancel. .NET:
        `ScanAsync`."""
        ...

    async def add_found(self, result: ScanResultInfo, ids: Sequence[str]) -> int:
        """Adds the findings with these ids from a scan's result (a finding that needs a value is added switched off); returns
        how many were added. .NET: `AddFoundAsync`."""
        ...

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Servers, their states, the policy or the signed-in agent changed. Returns the function that removes the listener.
        TypeScript: `onChanged`."""
        ...
