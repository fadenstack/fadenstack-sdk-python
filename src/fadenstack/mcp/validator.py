"""The rules for a server entry: the label, a program with a list of arguments, or an address, names of environment variables and
headers that cannot smuggle a line break, and a call timeout the SDK accepts. Applied when a server is typed in, edited or
imported. .NET: `McpServerValidator`, `McpProblem` and `McpValidation` (`Fadenstack.Mcp`). TypeScript's `check_server`
(`servers.py`) is the address side as the TypeScript SDK states it; this is the .NET SDK's, which also has programs and takes
the same shapes to a problem a view words in its own language.

`label_from` and `free_label` (.NET: `LabelFrom` and `FreeLabel`) are in `import_config.py`.
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

import httpx2

from fadenstack.client.endpoints.host_scope import AddressScope
from fadenstack.mcp.program_pin import is_path_rooted
from fadenstack.mcp.servers import is_loopback_url, spelling_scope

if TYPE_CHECKING:
    from fadenstack.mcp.servers import McpServerRecord

__all__ = [
    "MAX_LABEL",
    "MAX_TIMEOUT_SECONDS",
    "MIN_TIMEOUT_SECONDS",
    "McpProblem",
    "McpValidation",
    "is_label",
    "validate",
    "validate_program",
]

MAX_LABEL: Final = 32
"""The longest label. .NET: `McpServerValidator.MaxLabel`."""
MIN_TIMEOUT_SECONDS: Final = 5
MAX_TIMEOUT_SECONDS: Final = 600

_LABEL: Final = re.compile(r"[a-z0-9-]{1,32}")
_ENVIRONMENT_NAME: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_HEADER_NAME: Final = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


class McpProblem(StrEnum):
    """What is wrong with a server entry; a view model turns it into a text in the person's language. .NET: `McpProblem`."""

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
    ADDRESS_NOT_LOOPBACK = "addressNotLoopback"
    """No longer given: https goes anywhere, and a plain-http address beyond this computer is kept and waits for the person's
    switch (its connection is refused until then). Kept so a host's mapping of problems still holds."""
    TIMEOUT_OUT_OF_RANGE = "timeoutOutOfRange"
    PLAIN_HTTP_WITH_HEADERS = "plainHttpWithHeaders"
    """Plain http on the local network with a header value: headers hold tokens, so they need https or this computer."""
    PLAIN_HTTP_NOT_LOCAL = "plainHttpNotLocal"
    """Plain http with the switch on, to an address outside the local network (RFC 1918, link-local, fc00::/7)."""


@dataclass(frozen=True, slots=True)
class McpValidation:
    """The first problem of an entry, and the field it is in. .NET: `McpValidation`."""

    problem: McpProblem
    field: str | None = None

    @property
    def is_valid(self) -> bool:
        return self.problem == McpProblem.NONE


OK: Final = McpValidation(McpProblem.NONE)
"""No problem. .NET: `McpValidation.Ok`."""


def is_label(label: str | None) -> bool:
    """Whether `label` is a valid label (not whether it is free): lower case letters, digits and hyphens, at most 32
    characters. .NET: `McpServerValidator.IsLabel`."""
    return label is not None and _LABEL.fullmatch(label) is not None


def _has_control(text: str) -> bool:
    """A line break in a header value or a command would split a request or hide an argument. .NET: `char.IsControl`."""
    return any(unicodedata.category(c) == "Cc" for c in text)


def validate(entry: McpServerRecord, taken: Iterable[str]) -> McpValidation:
    """The first problem of `entry`. `taken`: the labels the person has already (the entry's own label, when editing, is not in
    it), compared exactly as .NET does. .NET: `McpServerValidator.Validate`."""
    if entry.label == "":
        return McpValidation(McpProblem.LABEL_MISSING, "label")
    if not is_label(entry.label):
        return McpValidation(McpProblem.LABEL_INVALID, "label")
    if entry.label in set(taken):
        return McpValidation(McpProblem.LABEL_TAKEN, "label")
    seconds = entry.call_timeout.total_seconds() if entry.call_timeout is not None else 120
    if seconds < MIN_TIMEOUT_SECONDS or seconds > MAX_TIMEOUT_SECONDS:
        return McpValidation(McpProblem.TIMEOUT_OUT_OF_RANGE, "timeout")
    return validate_program(entry) if entry.is_program else _validate_address(entry)


def validate_program(entry: McpServerRecord) -> McpValidation:
    """The first problem of a program's command, arguments, working folder and environment (not of its label or timeout).
    .NET: `McpServerValidator.ValidateProgram`."""
    command = entry.command or ""
    if command.strip() == "":
        return McpValidation(McpProblem.COMMAND_MISSING, "command")
    if _has_control(command):
        return McpValidation(McpProblem.COMMAND_INVALID, "command")
    if any("\0" in a for a in entry.arguments):
        return McpValidation(McpProblem.VALUE_INVALID, "arguments")
    folder = entry.working_folder
    if folder is not None and folder.strip() != "" and (not is_path_rooted(folder) or _has_control(folder)):
        return McpValidation(McpProblem.FOLDER_NOT_ABSOLUTE, "folder")
    for name, value in entry.environment.items():
        if _ENVIRONMENT_NAME.fullmatch(name) is None:
            return McpValidation(McpProblem.NAME_INVALID, "environment")
        if "\0" in value:
            return McpValidation(McpProblem.VALUE_INVALID, "environment")
    return OK


def _validate_address(entry: McpServerRecord) -> McpValidation:
    if entry.url.strip() == "":
        return McpValidation(McpProblem.ADDRESS_MISSING, "address")
    try:
        url = httpx2.URL(entry.url.strip())
    except httpx2.InvalidURL:
        return McpValidation(McpProblem.ADDRESS_INVALID, "address")
    if url.scheme not in ("http", "https") or url.host == "" or url.userinfo != b"":
        return McpValidation(McpProblem.ADDRESS_INVALID, "address")
    if url.scheme == "http" and not is_loopback_url(url):
        # Plain http beyond this computer connects only with the person's switch, where the agent and this computer allow it (the
        # connection checks that); never with a header value (a token), and never to an address outside the local network,
        # which no switch can change. A name is checked when the server connects.
        if len(entry.headers) > 0:
            return McpValidation(McpProblem.PLAIN_HTTP_WITH_HEADERS, "headers")
        host = url.host.strip("[]")
        try:
            ipaddress.ip_address(host.split("%", 1)[0])
        except ValueError:
            pass  # a name
        else:
            if spelling_scope(host) == AddressScope.PUBLIC:
                return McpValidation(McpProblem.PLAIN_HTTP_NOT_LOCAL, "address")
    for name, value in entry.headers.items():
        if _HEADER_NAME.fullmatch(name) is None:
            return McpValidation(McpProblem.NAME_INVALID, "headers")
        if _has_control(value):
            return McpValidation(McpProblem.VALUE_INVALID, "headers")
    return OK
