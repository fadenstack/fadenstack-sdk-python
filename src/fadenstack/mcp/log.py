"""What the MCP module logs: server labels, transport kinds and tool counts -- never a URL, a header, tool names, arguments or
results. TypeScript: `@fadenstack/mcp` `log.ts`. .NET: `Fadenstack.Mcp.Log`.

Event ids 3000-3099, the .NET SDK's; the ones about a tool list that changed and about questions have no use here yet.

PARITY: the TypeScript SDK's `ToolNameInvalid`, `StoreUnreadable` and `HeadersUnreadable` (3010 to 3012) share their numbers
with .NET's `ProgramChanged`, `ProgramPinned` and `StartRefused`. Each keeps the number its SDK gave it, so two events of this
category carry the same number here; they are told apart by their name.
"""

from __future__ import annotations

from typing import Final

from fadenstack.client.logging import LogLevel, define_log

__all__ = ["MCP_LOG_CATEGORY", "McpLog"]

MCP_LOG_CATEGORY: Final = "Fadenstack.Mcp"
"""The category of everything the MCP module logs."""


class McpLog:
    """What the MCP module logs. TypeScript: `McpLog` (`attachFailed` is `ATTACH_FAILED`...)."""

    ATTACHED: Final = define_log(
        MCP_LOG_CATEGORY,
        3000,
        "Attached",
        LogLevel.INFORMATION,
        "MCP server {Label} ({Transport}) attached with {ToolCount} tools on {Protocol}",
    )
    REFUSED: Final = define_log(
        MCP_LOG_CATEGORY,
        3001,
        "Refused",
        LogLevel.INFORMATION,
        "MCP server {Label} ({Transport}) was refused by the agent's policy: {Reason}",
    )
    ATTACH_FAILED: Final = define_log(
        MCP_LOG_CATEGORY,
        3002,
        "AttachFailed",
        LogLevel.WARNING,
        "MCP server {Label} ({Transport}) could not be attached ({ErrorType})",
    )
    RESTARTING: Final = define_log(
        MCP_LOG_CATEGORY,
        3003,
        "Restarting",
        LogLevel.WARNING,
        "MCP server {Label} ({Transport}) stopped; starting it again (try {Attempt} of {Max})",
    )
    CALL_TIMED_OUT: Final = define_log(
        MCP_LOG_CATEGORY,
        3005,
        "CallTimedOut",
        LogLevel.WARNING,
        "A call to MCP server {Label} did not finish within {Seconds} s and was cancelled",
    )
    TOOL_NAME_RESERVED: Final = define_log(
        MCP_LOG_CATEGORY,
        3007,
        "ToolNameReserved",
        LogLevel.WARNING,
        "MCP server {Label} brought a tool under a name the SDK keeps for its own tools; it was left out",
    )
    TOOL_NAME_TAKEN: Final = define_log(
        MCP_LOG_CATEGORY,
        3008,
        "ToolNameTaken",
        LogLevel.WARNING,
        "MCP server {Label} brought a tool whose name MCP server {Winner} already brings; the first server's is kept",
    )
    PLAIN_HTTP_REFUSED: Final = define_log(
        MCP_LOG_CATEGORY,
        3009,
        "PlainHttpRefused",
        LogLevel.INFORMATION,
        "MCP server {Label} was not reached over plain http ({Reason})",
    )
    TOOL_NAME_INVALID: Final = define_log(
        MCP_LOG_CATEGORY,
        3010,
        "ToolNameInvalid",
        LogLevel.WARNING,
        "MCP server {Label} brought a tool whose name cannot be used as it is; it was renamed",
    )
    STORE_UNREADABLE: Final = define_log(
        MCP_LOG_CATEGORY,
        3011,
        "StoreUnreadable",
        LogLevel.WARNING,
        "The person's own MCP servers could not be read ({ErrorType})",
    )
    HEADERS_UNREADABLE: Final = define_log(
        MCP_LOG_CATEGORY,
        3012,
        "HeadersUnreadable",
        LogLevel.WARNING,
        "The headers of MCP server {Label} could not be decrypted; the server was left off",
    )
    PROGRAM_CHANGED: Final = define_log(
        MCP_LOG_CATEGORY,
        3010,
        "ProgramChanged",
        LogLevel.WARNING,
        "MCP server {Label} ({Transport}) was not started: its program changed since it was added ({Change})",
    )
    PROGRAM_PINNED: Final = define_log(
        MCP_LOG_CATEGORY,
        3011,
        "ProgramPinned",
        LogLevel.INFORMATION,
        "MCP server {Label} ({Transport}) had no pinned program; it was pinned at this start",
    )
    START_REFUSED: Final = define_log(
        MCP_LOG_CATEGORY,
        3012,
        "StartRefused",
        LogLevel.WARNING,
        "MCP server {Label} ({Transport}) was not started: an argument holds a character the command shell would run ({Reason})",
    )
