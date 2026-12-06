"""Reads a pasted configuration of other apps (Claude Desktop, Cursor, VS Code) into servers that are off and not reviewed.
TypeScript: `@fadenstack/mcp` `importConfig.ts`. .NET: the desktop's `McpImport`.

PARITY: TypeScript skips a server that starts a program, because a browser cannot start one. This SDK starts programs as .NET
does, so such a server comes in as .NET's import has it (`McpImporter.Read`): the command trimmed, the arguments and the
environment as written (a `${input:...}` placeholder emptied, any other kept as written), the working folder only when it is an
absolute path, and the server off and not reviewed like every imported server. A command that breaks a rule of
`validator.validate_program` is skipped as `invalid` with the rule. Nothing starts, and nothing is hashed or looked up, until the
person saves the server (the store pins it) and switches it on.

PARITY: JSON nested deeper than 32 levels is "not JSON", as .NET's import reads it (`System.Text.Json` with `MaxDepth = 32`).
TypeScript has no such limit. Without it the answer would depend on the interpreter: from Python 3.14 `json` reads as deep as
the C stack allows, which differs between Windows and Linux or macOS.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Final, Literal, cast

from fadenstack.agents.approvals import js_trim
from fadenstack.mcp.errors import McpConfigError, McpConfigProblem
from fadenstack.mcp.program_pin import is_path_rooted
from fadenstack.mcp.servers import LABEL_MAX, McpServerRecord, check_server, is_loopback_url, record_of
from fadenstack.mcp.validator import McpProblem, validate_program

__all__ = [
    "MAX_IMPORT_CHARS",
    "MAX_IMPORT_SERVERS",
    "McpImportResult",
    "McpImportShape",
    "McpImportSkipKind",
    "McpImportSkipped",
    "SharedListLabels",
    "free_label",
    "label_from",
    "parse_mcp_config",
]

MAX_IMPORT_CHARS: Final = 256 * 1024
"""The longest configuration read. The most servers taken from it is `MAX_IMPORT_SERVERS`."""
MAX_IMPORT_SERVERS: Final = 100

_PLACEHOLDER: Final = re.compile(r"\$\{[^}]*\}|\$\([^)]*\)")
_INPUT: Final = re.compile(r"\$\{input:[^}]*\}")
_ANY_PLACEHOLDER: Final = re.compile(r"\$\{[^}]*\}")
_BOM: Final = "\ufeff"


class McpImportSkipKind(StrEnum):
    """Why a server of a pasted configuration did not come in. TypeScript: the string union of `McpImportSkipped.kind` (same
    values).

    - `stdio`: it starts a program (no longer given: a program comes in off, as in .NET; the value stays for a host that maps it);
    - `sse`: it is on the old SSE transport;
    - `plainHttp`: plain http beyond this computer (the person adds it by hand and turns its switch on: an import never does);
    - `invalid`: it breaks a rule or is not usable.
    """

    STDIO = "stdio"
    SSE = "sse"
    PLAIN_HTTP = "plainHttp"
    INVALID = "invalid"


class McpImportShape(StrEnum):
    """Which key a pasted configuration was found under. TypeScript: the string union of `McpImportResult.shape` (same
    values)."""

    MCP_SERVERS = "mcpServers"
    """Claude Desktop, Cursor and others."""
    SERVERS = "servers"
    """VS Code."""
    MCP_DOT_SERVERS = "mcp.servers"
    """VS Code's settings."""


@dataclass(frozen=True, slots=True, kw_only=True)
class McpImportSkipped:
    """A server of a pasted configuration that did not come in, and why."""

    label: str
    reason: str
    kind: McpImportSkipKind
    why: McpConfigProblem | Literal["noAddress"] | None = None
    """For `invalid`: which rule it breaks, or `noAddress` (no `url`), so a host can word it; None when it is none of these."""


@dataclass(frozen=True, slots=True, kw_only=True)
class McpImportResult:
    """What a pasted configuration holds."""

    shape: McpImportShape
    """Which key it was found under."""
    servers: list[McpServerRecord]
    """The servers that came in (an address or a program), every one off and not reviewed."""
    skipped: list[McpImportSkipped]
    """The ones that are not usable."""
    notes: list[str]
    """Things the person should know that are not errors (a header left out because its value is a placeholder)."""
    left_out: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    """The names of the headers left out of a server that came in, by its label (a host words this itself; the notes are
    English). TypeScript: `leftOut`."""


SHARED_LABEL_MAX: Final = 32
"""The longest label of the list the apps of every SDK share. .NET: `McpServerValidator.MaxLabel`."""

_HYPHENS: Final = re.compile("-{2,}")


def label_from(name: str) -> str:
    """A label for the shared list made from a name found in another program's file: lower case, anything else a hyphen,
    runs of hyphens made one and the ends trimmed, cut to 32 characters; `server` when nothing is left. .NET:
    `McpServerValidator.LabelFrom`.

    PARITY: TypeScript keeps the name as it is (up to 40 characters, spaces and dots too); the file the .NET apps read holds
    only `^[a-z0-9-]{1,32}$`, so a pasted name is made into one before it is kept."""
    lowered = (c.lower() if len(c.lower()) == 1 else c for c in name)
    label = _HYPHENS.sub("-", "".join(c if ("a" <= c <= "z" or "0" <= c <= "9") else "-" for c in lowered)).strip("-")
    if len(label) > SHARED_LABEL_MAX:
        label = label[:SHARED_LABEL_MAX].rstrip("-")
    return label or "server"


def free_label(wanted: str, taken: Iterable[str]) -> str:
    """The first free label starting from `wanted`: itself, then `-2`, `-3`... within 32 characters. `taken` holds lower-case
    labels. .NET: `McpServerValidator.FreeLabel`."""
    used = {t.lower() for t in taken}
    if wanted.lower() not in used:
        return wanted
    n = 2
    while True:
        suffix = f"-{n}"
        label = (
            wanted[: SHARED_LABEL_MAX - len(suffix)].rstrip("-") if len(wanted) + len(suffix) > SHARED_LABEL_MAX else wanted
        ) + suffix
        if label.lower() not in used:
            return label
        n += 1


class SharedListLabels:
    """The labels a pasted configuration gets when the list is the file the .NET apps share (`FileMcpServerStore`): made by
    `label_from` and made free (`free_label`) against `taken`, the labels of every entry of the file (programs too) and of the
    servers this import has already taken. `parse_mcp_config` asks for the label of a server with `free` and keeps it with
    `keep` once the server comes in, so a server that is skipped holds no label."""

    def __init__(self, taken: Iterable[str]) -> None:
        self._taken: set[str] = {t.lower() for t in taken}

    def free(self, name: str) -> str:
        """The label `name` gets now."""
        return free_label(label_from(name), self._taken)

    def keep(self, label: str) -> None:
        """Takes `label` for a server that came in."""
        self._taken.add(label.lower())


def _drop_trailing_comma(out: list[str]) -> None:
    """Removes the comma that stands just before a closing bracket (white space and comments between do not count). A string is
    one entry of `out` starting with a quote, so a comma inside a string is never seen here."""
    k = len(out) - 1
    while k >= 0 and out[k].isspace():
        k -= 1
    if k >= 0 and out[k] == ",":
        del out[k]


def _strip_jsonc(text: str) -> str:
    """JSON with comments and trailing commas, as VS Code writes it, made plain JSON. Strings are left alone."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
        elif c == "/" and text[i + 1 : i + 2] == "/":
            while i < n and text[i] != "\n":
                i += 1
        elif c == "/" and text[i + 1 : i + 2] == "*":
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            if c in "}]":
                _drop_trailing_comma(out)
            out.append(c)
            i += 1
    return "".join(out)


def _reject_constant(name: str) -> object:
    raise ValueError(name)  # JSON has no NaN or Infinity


_MAX_DEPTH: Final = 32
"""How deeply objects and arrays may nest. .NET: `JsonDocumentOptions.MaxDepth` of `McpImport`."""


def _depth(value: object) -> int:
    """How deeply objects and arrays are nested (a bare value is 0). Without recursion, so any depth `json` read is measured."""
    deepest = 0
    pending: list[tuple[object, int]] = [(value, 0)]
    while pending:
        item, level = pending.pop()
        if isinstance(item, dict):
            children: Iterable[object] = cast("dict[str, object]", item).values()
        elif isinstance(item, list):
            children = cast("list[object]", item)
        else:
            continue
        deepest = max(deepest, level + 1)
        pending.extend((child, level + 1) for child in children)
    return deepest


def _is_object(value: object) -> bool:
    return isinstance(value, dict)


def _table_of(root: object) -> tuple[McpImportShape, object] | None:
    if not isinstance(root, dict):
        return None
    top = cast("dict[str, Any]", root)
    if _is_object(top.get("mcpServers")):
        return McpImportShape.MCP_SERVERS, top["mcpServers"]
    if _is_object(top.get("servers")):
        return McpImportShape.SERVERS, top["servers"]
    mcp = top.get("mcp")
    if isinstance(mcp, dict) and _is_object(cast("dict[str, Any]", mcp).get("servers")):
        return McpImportShape.MCP_DOT_SERVERS, cast("dict[str, Any]", mcp)["servers"]
    return None


_PROBLEMS: Final = {
    McpProblem.COMMAND_MISSING: McpConfigProblem.COMMAND_MISSING,
    McpProblem.COMMAND_INVALID: McpConfigProblem.COMMAND_INVALID,
    McpProblem.FOLDER_NOT_ABSOLUTE: McpConfigProblem.FOLDER_NOT_ABSOLUTE,
    McpProblem.NAME_INVALID: McpConfigProblem.NAME_INVALID,
    McpProblem.VALUE_INVALID: McpConfigProblem.VALUE_INVALID,
}


def _text_of(value: object, flags: dict[str, bool]) -> str:
    """A value as .NET's reader converts it: a text as it is, anything else as its JSON text; a `${input:...}` placeholder is
    emptied (the server needs a value), any other `${...}` is kept as written."""
    text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    if _INPUT.search(text):
        flags["needsInput"] = True
        text = _INPUT.sub("", text)
    if _ANY_PLACEHOLDER.search(text):
        flags["placeholders"] = True
    return text


def _program_of(
    shown: str, entry: dict[str, Any], shape: McpImportShape, notes: list[str]
) -> tuple[McpServerRecord | None, str | None, McpConfigProblem | None]:
    """A server that starts a program, as .NET's reader makes it: `(record, None, None)`, or `(None, reason, problem)` when
    it breaks a rule. Always off and not reviewed."""
    command = entry.get("command")
    if not isinstance(command, str) or command.strip() == "":
        return None, "It has no command.", McpConfigProblem.COMMAND_MISSING
    flags: dict[str, bool] = {}
    raw_args = entry.get("args")
    raw_env = entry.get("env")
    cwd = entry.get("cwd")
    record = record_of(
        label=shown,
        command=command.strip(),
        arguments=[_text_of(a, flags) for a in cast("list[object]", raw_args)] if isinstance(raw_args, list) else [],
        working_folder=_text_of(cwd, flags) if isinstance(cwd, str) and cwd.strip() != "" and is_path_rooted(cwd) else None,
        environment={n: _text_of(v, flags) for n, v in cast("dict[str, object]", raw_env).items()}
        if isinstance(raw_env, dict)
        else {},
        enabled=False,
        trusted=False,
        reviewed=False,
        imported_from="servers" if shape == McpImportShape.MCP_DOT_SERVERS else str(shape),
    )
    check = validate_program(record)
    if not check.is_valid:
        return None, f"Its {check.field or 'entry'} is not valid.", _PROBLEMS.get(check.problem)
    if flags.get("needsInput"):
        notes.append(
            f"{shown[:LABEL_MAX]}: it asks for a value when it starts (a '${{input:...}}' placeholder); fill it in by hand."
        )
    if flags.get("placeholders"):
        notes.append(f"{shown[:LABEL_MAX]}: it uses placeholders that this app does not expand; they are kept as written.")
    return record, None, None


def parse_mcp_config(  # noqa: PLR0915 - one pass, as the TypeScript reader is
    text: str, *, labels: SharedListLabels | None = None
) -> McpImportResult:
    """Reads a pasted configuration: `{ "mcpServers": { "name": { "url": ..., "headers": {...} } } }` (Claude Desktop, Cursor
    and others), VS Code's `{ "servers": { "name": { "type": "http", "url": ... } } }` (and `mcp.servers` of its settings).
    HTTP servers come in, and so do servers that start a program (`command`, or `type: stdio`; see the module docstring); one
    on the old SSE transport is listed as not supported. Every server that comes in is off and not reviewed: the person
    switches each on, and a server never starts because it was pasted. Raises `McpConfigError` for text that is not a
    configuration. Nothing is sent anywhere and no header value is put in a message. `labels`: for the list the .NET apps
    share, the labels the servers get (`SharedListLabels`); without it a label is the name as it is. .NET: the desktop's
    `McpImport`, which also reads the other apps' files from disk. TypeScript: `parseMcpConfig`."""
    if js_trim(text) == "":
        raise McpConfigError("There is nothing to import.", McpConfigProblem.IMPORT_EMPTY)
    if len(text) > MAX_IMPORT_CHARS:
        raise McpConfigError("The configuration is too long to import.", McpConfigProblem.IMPORT_TOO_LARGE)
    try:
        root: object = json.loads(_strip_jsonc(text.removeprefix(_BOM)), parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        # PARITY: JSON nested deeper than the interpreter reads is "not JSON", as TypeScript's bare `catch` has it for a
        # `RangeError`.
        raise McpConfigError("The text is not JSON.", McpConfigProblem.IMPORT_NOT_JSON) from None
    if _depth(root) > _MAX_DEPTH:
        raise McpConfigError("The text is not JSON.", McpConfigProblem.IMPORT_NOT_JSON)  # see the module docstring
    found = _table_of(root)
    if found is None:
        raise McpConfigError("There is no 'mcpServers' or 'servers' entry in the text.", McpConfigProblem.IMPORT_NO_LIST)
    shape, table_value = found
    table = cast("dict[str, Any]", table_value)

    servers: list[McpServerRecord] = []
    skipped: list[McpImportSkipped] = []
    notes: list[str] = []
    left_out: dict[str, list[str]] = {}
    seen: set[str] = set()
    for name, definition in list(table.items())[:MAX_IMPORT_SERVERS]:
        label = js_trim(name)[:200]

        def skip(
            kind: McpImportSkipKind,
            reason: str,
            why: McpConfigProblem | Literal["noAddress"] | None = None,
            *,
            label: str = label,
        ) -> None:
            skipped.append(McpImportSkipped(label=label[:LABEL_MAX], reason=reason, kind=kind, why=why))

        if not isinstance(definition, dict):
            skip(McpImportSkipKind.INVALID, "The entry is not an object.")
            continue
        entry = cast("dict[str, Any]", definition)
        raw_type = entry.get("type")
        kind_text = raw_type.lower() if isinstance(raw_type, str) else None
        if kind_text == "stdio" or (kind_text is None and isinstance(entry.get("command"), str)):
            # PARITY: TypeScript skips a program ("which a browser cannot do"); this SDK starts programs, so one comes in off.
            program_shown = labels.free(label) if labels is not None else label
            if labels is None and label.lower() in seen:
                skip(McpImportSkipKind.INVALID, "Another entry has the same label.")
                continue
            made, reason, problem = _program_of(program_shown, entry, shape, notes)
            if made is None:
                skip(McpImportSkipKind.INVALID, cast("str", reason), problem)
                continue
            seen.add(program_shown.lower())
            if labels is not None:
                labels.keep(program_shown)
            servers.append(made)
            continue
        if kind_text == "sse":
            skip(McpImportSkipKind.SSE, "It uses the old SSE transport, which this app does not support.")
            continue
        if kind_text is not None and kind_text not in ("http", "streamable-http", "streamablehttp"):
            skip(McpImportSkipKind.INVALID, f"The type '{kind_text[:30]}' is not one this app knows.")
            continue
        url = entry.get("url") if isinstance(entry.get("url"), str) else entry.get("serverUrl")
        if not isinstance(url, str):
            skip(McpImportSkipKind.INVALID, "It has no address ('url').", "noAddress")
            continue
        headers: dict[str, str] = {}
        raw_headers = entry.get("headers")
        if raw_headers is not None and not isinstance(raw_headers, dict):
            skip(McpImportSkipKind.INVALID, "Its headers are not an object.")
            continue
        shown = labels.free(label) if labels is not None else label  # the label the server will have
        for header, value in cast("dict[str, Any]", raw_headers or {}).items():
            if not isinstance(value, str):
                notes.append(f"{shown[:LABEL_MAX]}: the header '{header[:40]}' was left out (its value is not text).")
                left_out.setdefault(shown, []).append(header[:40])
                continue
            if _PLACEHOLDER.search(value):
                notes.append(
                    f"{shown[:LABEL_MAX]}: the header '{header[:40]}' was left out "
                    "(its value is a placeholder this app cannot fill; add it by hand)."
                )
                left_out.setdefault(shown, []).append(header[:40])
                continue
            headers[header] = value
        if labels is None and label.lower() in seen:
            skip(McpImportSkipKind.INVALID, "Another entry has the same label.")
            continue
        try:
            address = check_server(shown, url, headers)
        except McpConfigError as error:
            skip(McpImportSkipKind.INVALID, str(error), error.problem)
            continue
        if address.scheme == "http" and not is_loopback_url(address):
            skip(
                McpImportSkipKind.PLAIN_HTTP,
                'It uses plain http to another computer: add it by hand and turn on "Allow plain http on the local network".',
            )
            continue
        seen.add(shown.lower())
        if labels is not None:
            labels.keep(shown)
        servers.append(
            record_of(
                label=shown,
                url=url,
                headers=headers,
                enabled=False,
                trusted=False,
                reviewed=False,
                imported_from="servers" if shape == McpImportShape.MCP_DOT_SERVERS else str(shape),
            )
        )
    if len(table) > MAX_IMPORT_SERVERS:
        notes.append(f"Only the first {MAX_IMPORT_SERVERS} servers were read.")
    return McpImportResult(shape=shape, servers=servers, skipped=skipped, notes=notes, left_out=left_out)
