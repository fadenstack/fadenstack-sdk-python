"""Reads a pasted configuration of other apps (Claude Desktop, Cursor, VS Code) into servers that are off and not reviewed.
TypeScript: `@fadenstack/mcp` `importConfig.ts`. .NET: the desktop's `McpImport`.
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
from fadenstack.mcp.servers import LABEL_MAX, McpServerRecord, check_server, is_loopback_url, record_of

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
_TRAILING_COMMA: Final = re.compile(r",(\s*[}\]])")
_BOM: Final = "\ufeff"


class McpImportSkipKind(StrEnum):
    """Why a server of a pasted configuration did not come in. TypeScript: the string union of `McpImportSkipped.kind` (same
    values).

    - `stdio`: it starts a program (not possible here yet);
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
    """The HTTP servers, every one off and not reviewed."""
    skipped: list[McpImportSkipped]
    """The ones that are not HTTP, or not usable."""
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
            out.append(c)
            i += 1
    return _TRAILING_COMMA.sub(r"\1", "".join(out))


def _reject_constant(name: str) -> object:
    raise ValueError(name)  # JSON has no NaN or Infinity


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


def parse_mcp_config(  # noqa: PLR0915 - one pass, as the TypeScript reader is
    text: str, *, labels: SharedListLabels | None = None
) -> McpImportResult:
    """Reads a pasted configuration: `{ "mcpServers": { "name": { "url": ..., "headers": {...} } } }` (Claude Desktop, Cursor and
    others), VS Code's `{ "servers": { "name": { "type": "http", "url": ... } } }` (and `mcp.servers` of its settings). HTTP
    servers come in; a server that starts a program (`command`, or `type: stdio`) is listed as not possible here, one on the
    old SSE transport as not supported. Every server that comes in is off and not reviewed: the person switches each on, and a
    server never starts because it was pasted. Raises `McpConfigError` for text that is not a configuration. Nothing is sent
    anywhere and no header value is put in a message. `labels`: for the list the .NET apps share, the labels the servers get
    (`SharedListLabels`); without it a label is the name as it is. .NET: the desktop's `McpImport`, which also reads the other
    apps' files from disk. TypeScript: `parseMcpConfig`."""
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
            # PARITY: TypeScript says "which a browser cannot do" (a browser word, PORTING.md section 6); this SDK starts no
            # program, so it says that.
            skip(McpImportSkipKind.STDIO, "It starts a program on this computer, which this SDK does not do.")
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
