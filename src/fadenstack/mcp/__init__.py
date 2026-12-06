"""Local MCP servers as tools of a Fadenstack agent, over HTTP: the person's own list (the .NET SDK's file), the app's own
servers, the hint rule, the plain-http rules, the pasted import, and the Tools view's catalog. TypeScript: `@fadenstack/mcp`.
.NET: `Fadenstack.Mcp` (this part is its HTTP side; programs, the scan, pins and the audit of programs come later).

Needs the optional extra `mcp` (`pip install "fadenstack[mcp]"`): importing this package without it raises an `ImportError`.
"""

from __future__ import annotations

from importlib.util import find_spec

if find_spec("mcp") is None:  # pragma: no cover - the extra is installed in the test environment
    raise ImportError('fadenstack.mcp needs the optional extra "mcp": pip install "fadenstack[mcp]".')

from fadenstack.mcp.errors import (
    McpConfigError,
    McpConfigProblem,
    McpConnectError,
    McpConnectFailure,
    McpError,
    McpFailure,
    McpPolicyError,
    McpStoreError,
    mcp_failure_of,
)
from fadenstack.mcp.hints import McpToolHints, tool_class_for
from fadenstack.mcp.import_config import (
    MAX_IMPORT_CHARS,
    MAX_IMPORT_SERVERS,
    McpImportResult,
    McpImportShape,
    McpImportSkipKind,
    McpImportSkipped,
    parse_mcp_config,
)
from fadenstack.mcp.log import MCP_LOG_CATEGORY, McpLog
from fadenstack.mcp.module import (
    MCP_MODULE,
    McpImportOutcome,
    McpModule,
    McpServerSource,
    McpServerState,
    McpServerStatus,
    McpTestOutcome,
    McpTestResult,
    McpToolInfo,
    mcp_module,
)
from fadenstack.mcp.plain_http import (
    PLAIN_HTTP_EVENT_FEATURE,
    McpPlainHttpRefusal,
    McpPlainHttpRefusedError,
    PlainHttpWarningVersion,
    PolicyContext,
    check_mcp_plain_http,
    mcp_origin,
    plain_http_permitted,
)
from fadenstack.mcp.policy import CORE_LOCAL_MCP_POLICY, LocalMcpDecision, LocalMcpPolicy, mcp_source_names
from fadenstack.mcp.servers import (
    DEFAULT_CALL_TIMEOUT,
    HEADERS_MAX,
    LABEL_MAX,
    MAX_CALL_TIMEOUT,
    URL_MAX,
    McpAppServer,
    McpServerRecord,
    RaisedClass,
    check_server,
    is_loopback_url,
)
from fadenstack.mcp.store import (
    MCP_AUDIT_MAX,
    FileMcpServerStore,
    McpAuditEntry,
    McpServerStore,
    MemoryMcpServerStore,
    StoredMcpServer,
    StorePrincipal,
    UserMcpServerStore,
    open_mcp_server_store,
)
from fadenstack.mcp.text import MAX_RESULT_CHARS, clean_result, fence, one_line
from fadenstack.mcp.tools_catalog import AgentToolsView, FadenstackAgentToolsView, McpToolsCatalog, agent_tools_view

fence_mcp_result = fence
"""TypeScript: `fenceMcpResult` (`text.ts`'s `fence`)."""
mcp_one_line = one_line
"""TypeScript: `mcpOneLine` (`text.ts`'s `oneLine`)."""

__all__ = [
    "CORE_LOCAL_MCP_POLICY",
    "DEFAULT_CALL_TIMEOUT",
    "HEADERS_MAX",
    "LABEL_MAX",
    "MAX_CALL_TIMEOUT",
    "MAX_IMPORT_CHARS",
    "MAX_IMPORT_SERVERS",
    "MAX_RESULT_CHARS",
    "MCP_AUDIT_MAX",
    "MCP_LOG_CATEGORY",
    "MCP_MODULE",
    "PLAIN_HTTP_EVENT_FEATURE",
    "URL_MAX",
    "AgentToolsView",
    "FadenstackAgentToolsView",
    "FileMcpServerStore",
    "LocalMcpDecision",
    "LocalMcpPolicy",
    "McpAppServer",
    "McpAuditEntry",
    "McpConfigError",
    "McpConfigProblem",
    "McpConnectError",
    "McpConnectFailure",
    "McpError",
    "McpFailure",
    "McpImportOutcome",
    "McpImportResult",
    "McpImportShape",
    "McpImportSkipKind",
    "McpImportSkipped",
    "McpLog",
    "McpModule",
    "McpPlainHttpRefusal",
    "McpPlainHttpRefusedError",
    "McpPolicyError",
    "McpServerRecord",
    "McpServerSource",
    "McpServerState",
    "McpServerStatus",
    "McpServerStore",
    "McpStoreError",
    "McpTestOutcome",
    "McpTestResult",
    "McpToolHints",
    "McpToolInfo",
    "McpToolsCatalog",
    "MemoryMcpServerStore",
    "PlainHttpWarningVersion",
    "PolicyContext",
    "RaisedClass",
    "StorePrincipal",
    "StoredMcpServer",
    "UserMcpServerStore",
    "agent_tools_view",
    "check_mcp_plain_http",
    "check_server",
    "clean_result",
    "fence_mcp_result",
    "is_loopback_url",
    "mcp_failure_of",
    "mcp_module",
    "mcp_one_line",
    "mcp_origin",
    "mcp_source_names",
    "open_mcp_server_store",
    "parse_mcp_config",
    "plain_http_permitted",
    "tool_class_for",
]
