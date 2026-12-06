"""What the MCP module throws, and the kinds of failure a server can have. TypeScript: `@fadenstack/mcp` `errors.ts`. .NET: the
module's `ArgumentException`s and `McpException`, `McpFailures`, `McpProblem`.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final, cast

import httpx2

from fadenstack.client import FadenstackError

__all__ = [
    "McpConfigError",
    "McpConfigProblem",
    "McpConnectError",
    "McpConnectFailure",
    "McpError",
    "McpFailure",
    "McpPolicyError",
    "McpStoreError",
    "McpStoreNewerVersionError",
    "mcp_failure_of",
]


class McpError(FadenstackError):
    """Everything the MCP module throws is one of these, so a host can catch the family. .NET: the module's
    `ArgumentException`s and `McpException`."""


class McpConnectFailure(StrEnum):
    """Why a server could not be attached. The message and the fields never carry the URL or a header. TypeScript: the string
    union `McpConnectFailure` (same values)."""

    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    UNAUTHORIZED = "unauthorized"
    PROTOCOL = "protocol"
    STOPPED = "stopped"
    NOT_STARTED = "notStarted"
    """A program could not be started, or ended before it answered. Programs only."""
    PROGRAM_NOT_FOUND = "programNotFound"
    """The command names no file that can be started. Programs only."""


_REASONS: Final = {
    McpConnectFailure.UNREACHABLE: (
        "it did not answer (the address is wrong, the server is down, or it does not allow this app's origin)"
    ),
    McpConnectFailure.TIMEOUT: "it did not answer in time",
    McpConnectFailure.UNAUTHORIZED: "it refused the sign-in (check the headers)",
    McpConnectFailure.PROTOCOL: "it does not speak a version of MCP this app supports over HTTP",
    McpConnectFailure.STOPPED: "the attach was stopped",
    McpConnectFailure.NOT_STARTED: "its program could not be started or ended before it answered",
    McpConnectFailure.PROGRAM_NOT_FOUND: "its program was not found (check the command and the PATH)",
}


class McpCause(Exception):  # noqa: N818 - a stand-in for an error that may carry an address or a header, not an error of its own
    """What `McpConnectError.__cause__` holds in place of the error the transport or the client raised: the kind of error and
    the HTTP status, nothing else. The original can carry the request (its address, its headers) or the value that was refused,
    and an error's cause outlives it in logs, reports and tracebacks. TypeScript keeps the original as `cause`; see
    `McpConnectError`."""

    def __init__(self, kind: str, status: int | None = None) -> None:
        super().__init__(f"The server failed: {kind}" + (f" (HTTP status {status})." if status is not None else "."))
        self.kind: str = kind
        """The class name of the error it stands for."""
        self.status: int | None = status
        """The HTTP status the error carried, or None; `mcp_failure_of` reads it."""


def _scrubbed(cause: BaseException | None) -> BaseException | None:
    """`cause` without anything it holds: a time limit stays a `TimeoutError`, anything else becomes a `McpCause` that keeps
    its class name and the status it carried."""
    if cause is None or isinstance(cause, McpCause):
        return cause
    if isinstance(cause, (TimeoutError, httpx2.TimeoutException)):
        return TimeoutError("The server did not answer in time.")
    return McpCause(type(cause).__name__, _status_of(cause))


class McpConnectError(McpError):
    """A server could not be attached (or lost): `reason` says which kind of failure it was.

    PARITY: TypeScript keeps the original error as `cause`. Here the cause is a `McpCause` (its class name and HTTP status): the
    original can hold the request, whose address and headers are secrets, or the header value that could not be sent, and it
    would travel with this error into every log that prints the chain. The error is also marked to hide the error that was
    being handled when it was made (`__suppress_context__`)."""

    def __init__(self, label: str, reason: McpConnectFailure, *, cause: BaseException | None = None) -> None:
        super().__init__(f"The MCP server '{label}' could not be attached: {_REASONS[reason]}.", cause=_scrubbed(cause))
        self.__suppress_context__ = True
        self.label: str = label
        self.reason: McpConnectFailure = reason


class McpFailure(StrEnum):
    """What kind of failure a server had, for a panel's own words (sdk 0.3.1-rc.4); `McpServerStatus.failure`. The same
    values as .NET's `McpFailure` (`programNotFound` and `keptStopping` are for programs).
    `detail` keeps the English. TypeScript: the string union `McpFailure` (same values)."""

    OTHER = "other"
    NO_ANSWER = "noAnswer"
    PROGRAM_NOT_FOUND = "programNotFound"
    SIGN_IN_REFUSED = "signInRefused"
    UNREACHABLE = "unreachable"
    KEPT_STOPPING = "keptStopping"
    STOPPED = "stopped"


class McpConfigProblem(StrEnum):
    """Which rule an entry breaks, so a host can say it in its own words: the plain-http rules, the form of the label, the
    address and the headers, and a program's command and working folder. A rule with no code here is a limit the host need
    not word. .NET: `McpProblem`. TypeScript: the string union `McpConfigProblem` (same values)."""

    LABEL_MISSING = "labelMissing"
    LABEL_INVALID = "labelInvalid"
    ADDRESS_MISSING = "addressMissing"
    ADDRESS_INVALID = "addressInvalid"
    NAME_INVALID = "nameInvalid"
    VALUE_INVALID = "valueInvalid"
    TOO_MANY_HEADERS = "tooManyHeaders"
    PLAIN_HTTP_WITH_HEADERS = "plainHttpWithHeaders"
    PLAIN_HTTP_NOT_LOCAL = "plainHttpNotLocal"
    COMMAND_MISSING = "commandMissing"
    COMMAND_INVALID = "commandInvalid"
    FOLDER_NOT_ABSOLUTE = "folderNotAbsolute"
    IMPORT_EMPTY = "importEmpty"
    IMPORT_TOO_LARGE = "importTooLarge"
    IMPORT_NOT_JSON = "importNotJson"
    IMPORT_NO_LIST = "importNoList"


class McpConfigError(McpError):
    """A server's address, label or headers break a rule (`check_server`), or a pasted configuration is not usable."""

    def __init__(self, message: str, problem: McpConfigProblem | None = None) -> None:
        super().__init__(message)
        self.problem: McpConfigProblem | None = problem
        """The plain-http rule it breaks, when it is one of those."""


class McpPolicyError(McpError):
    """The agent's policy or the machine policy does not allow a server. `reason` is the policy's own words."""

    def __init__(self, label: str, reason: str) -> None:
        super().__init__(f"The MCP server '{label}' is not allowed: {reason}")
        self.label: str = label


class McpStoreError(McpError):
    """The person's servers could not be kept or read (no key to seal the headers, no store, a name that is taken)."""


class McpStoreNewerVersionError(McpStoreError):
    """The list on this computer was written by a newer version of the file format: it is read, never changed. Python-only; the
    .NET store rewrites such a file as version 1."""


def _status_of(error: object) -> int | None:
    """The HTTP status an error carries: `status`, `status_code`, or `data["status"]`. TypeScript: `statusOf` (`error.data.status`
    is where the MCP client puts it; here the connection's status watch sets `status`)."""
    data = getattr(error, "data", None)
    candidates: tuple[object, ...] = (
        cast("dict[str, object]", data).get("status") if isinstance(data, dict) else None,
        getattr(error, "status", None),
        getattr(error, "status_code", None),
    )
    for candidate in candidates:
        if isinstance(candidate, int) and not isinstance(candidate, bool):
            return candidate
    return None


def mcp_failure_of(error: object) -> McpFailure:
    """The kind of a failure to attach, from the error and what caused it (its `__cause__` chain), not from any message. .NET:
    `McpFailures.Of`. A time limit is no answer; 401 and 403 are a refused sign-in; a network failure with no HTTP status is an
    unreachable address; any other status, or anything else, is `other`. TypeScript: `mcpFailureOf`."""
    current: object = error
    for _ in range(8):
        if current is None:
            break
        if isinstance(current, McpConnectError):
            if current.reason == McpConnectFailure.TIMEOUT:
                return McpFailure.NO_ANSWER
            if current.reason == McpConnectFailure.UNAUTHORIZED:
                return McpFailure.SIGN_IN_REFUSED
            if current.reason == McpConnectFailure.STOPPED:
                return McpFailure.STOPPED
            if current.reason == McpConnectFailure.PROGRAM_NOT_FOUND:
                return McpFailure.PROGRAM_NOT_FOUND
            if current.reason in (McpConnectFailure.PROTOCOL, McpConnectFailure.NOT_STARTED):
                return McpFailure.OTHER
            # unreachable: the cause may say more (an HTTP status)
            status = _status_of(current.__cause__)
            if status is None:
                return McpFailure.UNREACHABLE
            return McpFailure.SIGN_IN_REFUSED if status in (401, 403) else McpFailure.OTHER
        if isinstance(current, (McpConfigError, McpPolicyError, McpStoreError)):
            return McpFailure.OTHER
        if isinstance(current, (TimeoutError, httpx2.TimeoutException)):
            return McpFailure.NO_ANSWER  # a time limit: the caller's own stop is `stopped` upstream
        status = _status_of(current)
        if status is not None:
            return McpFailure.SIGN_IN_REFUSED if status in (401, 403) else McpFailure.OTHER
        if isinstance(current, FileNotFoundError):
            return McpFailure.PROGRAM_NOT_FOUND  # a program that is not there (.NET: `FileNotFoundException`, Win32 error 2)
        if isinstance(current, (OSError, httpx2.TransportError)):
            return McpFailure.UNREACHABLE  # the request failed: refused, not found, TLS
        current = getattr(current, "__cause__", None)
    return McpFailure.OTHER
