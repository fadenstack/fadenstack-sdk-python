"""Local MCP servers as tools of a Fadenstack agent, over HTTP or as a program started over standard input and output: the
person's own list (the .NET SDK's file), the app's own servers, the hint rule, the plain-http rules, the program's pin and start,
the pasted import and the import of other apps' files, the scan, and the Tools view's catalog. TypeScript: `@fadenstack/mcp`
(the HTTP side). .NET: `Fadenstack.Mcp`.

PARITY: a few .NET names would collide with a name here and are exported under another: the file importer's result is
`McpFileImportResult` (`McpImportResult` is the pasted configuration's), and the functions of `scan_matching`, `validator` and
`program_pin` carry an `mcp` in their name (`mcp_display_address`, `validate_server`, `compare_program`). The modules
themselves (`fadenstack.mcp.scan_matching`, ...) keep .NET's names.

Needs the optional extra `mcp` (`pip install "fadenstack-sdk[mcp]"`): importing this package without it raises an `ImportError`.
"""

from __future__ import annotations

from importlib.util import find_spec

if find_spec("mcp") is None:  # pragma: no cover - the extra is installed in the test environment
    raise ImportError('fadenstack.mcp needs the optional extra "mcp": pip install "fadenstack-sdk[mcp]".')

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
from fadenstack.mcp.host import McpHost, McpRoot, McpRootsSource, McpServerMarks, McpServerRow, roots_from
from fadenstack.mcp.import_config import (
    MAX_IMPORT_CHARS,
    MAX_IMPORT_SERVERS,
    McpImportResult,
    McpImportShape,
    McpImportSkipKind,
    McpImportSkipped,
    parse_mcp_config,
)
from fadenstack.mcp.importer import (
    McpImportCandidate,
    McpImporter,
    McpImportLocations,
    McpImportNote,
    McpImportProblem,
    McpImportSource,
    McpOs,
    McpSkip,
    McpSkipReason,
    current_os,
    source_name,
)
from fadenstack.mcp.importer import McpImportResult as McpFileImportResult
from fadenstack.mcp.log import MCP_LOG_CATEGORY, McpLog
from fadenstack.mcp.module import (
    MAX_RECONNECTS,
    MCP_MODULE,
    McpImportOutcome,
    McpModule,
    McpProgramEvent,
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
from fadenstack.mcp.program_pin import McpProgramChange, McpProgramPin, only_runner_checked, pin_of
from fadenstack.mcp.program_pin import compare as compare_program
from fadenstack.mcp.program_pin import resolve as resolve_program
from fadenstack.mcp.scan_matching import display as mcp_display_address
from fadenstack.mcp.scan_matching import same_address as same_mcp_address
from fadenstack.mcp.scan_matching import same_program as same_mcp_program
from fadenstack.mcp.scan_matching import where as mcp_where
from fadenstack.mcp.scanner import (
    DEFAULT_PORTS,
    McpFinding,
    McpFindingState,
    McpPortRange,
    McpScanApp,
    McpScanner,
    McpScannerProtocol,
    McpScanOptions,
    McpScanProgress,
    McpScanResult,
    McpScanTimings,
    expand_ports,
)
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
from fadenstack.mcp.start import McpStartRefusal, McpStartRefusedError, McpStdioLaunch, open_stdio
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
from fadenstack.mcp.validator import McpProblem, McpValidation, is_label, validate_program
from fadenstack.mcp.validator import validate as validate_server

fence_mcp_result = fence
"""TypeScript: `fenceMcpResult` (`text.ts`'s `fence`)."""
mcp_one_line = one_line
"""TypeScript: `mcpOneLine` (`text.ts`'s `oneLine`)."""

__all__ = [
    "CORE_LOCAL_MCP_POLICY",
    "DEFAULT_CALL_TIMEOUT",
    "DEFAULT_PORTS",
    "HEADERS_MAX",
    "LABEL_MAX",
    "MAX_CALL_TIMEOUT",
    "MAX_IMPORT_CHARS",
    "MAX_IMPORT_SERVERS",
    "MAX_RECONNECTS",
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
    "McpFileImportResult",
    "McpFinding",
    "McpFindingState",
    "McpHost",
    "McpImportCandidate",
    "McpImportLocations",
    "McpImportNote",
    "McpImportOutcome",
    "McpImportProblem",
    "McpImportResult",
    "McpImportShape",
    "McpImportSkipKind",
    "McpImportSkipped",
    "McpImportSource",
    "McpImporter",
    "McpLog",
    "McpModule",
    "McpOs",
    "McpPlainHttpRefusal",
    "McpPlainHttpRefusedError",
    "McpPolicyError",
    "McpPortRange",
    "McpProblem",
    "McpProgramChange",
    "McpProgramEvent",
    "McpProgramPin",
    "McpRoot",
    "McpRootsSource",
    "McpScanApp",
    "McpScanOptions",
    "McpScanProgress",
    "McpScanResult",
    "McpScanTimings",
    "McpScanner",
    "McpScannerProtocol",
    "McpServerMarks",
    "McpServerRecord",
    "McpServerRow",
    "McpServerSource",
    "McpServerState",
    "McpServerStatus",
    "McpServerStore",
    "McpSkip",
    "McpSkipReason",
    "McpStartRefusal",
    "McpStartRefusedError",
    "McpStdioLaunch",
    "McpStoreError",
    "McpTestOutcome",
    "McpTestResult",
    "McpToolHints",
    "McpToolInfo",
    "McpToolsCatalog",
    "McpValidation",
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
    "compare_program",
    "current_os",
    "expand_ports",
    "fence_mcp_result",
    "is_label",
    "is_loopback_url",
    "mcp_display_address",
    "mcp_failure_of",
    "mcp_module",
    "mcp_one_line",
    "mcp_origin",
    "mcp_source_names",
    "mcp_where",
    "only_runner_checked",
    "open_mcp_server_store",
    "open_stdio",
    "parse_mcp_config",
    "pin_of",
    "plain_http_permitted",
    "resolve_program",
    "roots_from",
    "same_mcp_address",
    "same_mcp_program",
    "source_name",
    "tool_class_for",
    "validate_program",
    "validate_server",
]
