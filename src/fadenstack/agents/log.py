"""What the agent logs: names, ids, counts, durations and outcomes -- never a prompt, an answer, reasoning, attachment text, tool
arguments or results, a token, a secret, or who the user is. TypeScript: `@fadenstack/agents` `log.ts`. .NET:
`Fadenstack.Agents/Log.cs` (`Fadenstack.Agents.Log`).

Event ids 2000-2099, the .NET SDK's. The templates are the TypeScript SDK's, byte for byte; the events only .NET has (those
of the stores on a disk: 2004-2008, 2015, 2050-2052, 2092-2094) keep .NET's.
"""

from __future__ import annotations

from typing import Final

from fadenstack.client.logging import LogLevel, define_log

__all__ = ["AGENT_LOG_CATEGORY", "AgentLog"]

AGENT_LOG_CATEGORY: Final = "Fadenstack.Agents"
"""The category of everything the agent logs."""


class AgentLog:
    """What the agent logs. TypeScript: `AgentLog` (`profileLoaded` is `PROFILE_LOADED`...). .NET: `Fadenstack.Agents.Log`."""

    PROFILE_LOADED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2000,
        "ProfileLoaded",
        LogLevel.INFORMATION,
        "Agent {Agent} loaded: version {Version}, edition {Edition}, {FeatureCount} features, user partition {UserPartition}",
    )
    TOOLS_SETTLED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2001,
        "ToolsSettled",
        LogLevel.INFORMATION,
        "Agent {Agent} tools settled: {HostTools} host, {SourceTools} from sources, {Dropped} dropped by the contract",
    )
    TOOL_DROPPED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2002,
        "ToolDropped",
        LogLevel.WARNING,
        "Host tool {Tool} is not in the agent's contract and was dropped",
    )
    BYPASS_MODE: Final = define_log(
        AGENT_LOG_CATEGORY,
        2003,
        "BypassMode",
        LogLevel.WARNING,
        "Agent {Agent} is set to bypass mode, which this server does not allow: every tool call that would ask still asks; "
        "bypass mode never answers the gateway's own tools",
    )
    DATA_ADOPTED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2004,
        "DataAdopted",
        LogLevel.INFORMATION,
        "The earlier sessions and approvals ({Folders} folders) moved into the user's own folder",
    )
    """The .NET `Log.DataAdopted` (a log of the files on a disk, which TypeScript has no use for): how many folders, nothing
    else."""
    DATA_ADOPTION_FAILED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2005,
        "DataAdoptionFailed",
        LogLevel.WARNING,
        "The earlier sessions and approvals could not move into the user's own folder ({ErrorType}); they stay where they are",
    )
    """The .NET `Log.DataAdoptionFailed`: the kind of failure only, never a user or a path."""
    DATA_EXPORTED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2006,
        "DataExported",
        LogLevel.INFORMATION,
        "The user's data on this device was exported: {Agents} agents, {Sessions} sessions, {Approvals} approvals, "
        "{Unreadable} unreadable",
    )
    DATA_DELETED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2007,
        "DataDeleted",
        LogLevel.INFORMATION,
        "The user's data on this device was deleted: {Folders} folders removed",
    )
    DATA_DELETION_FAILED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2008,
        "DataDeletionFailed",
        LogLevel.WARNING,
        "The user's data on this device could not be deleted ({ErrorType})",
    )
    PROFILE_REREAD_FAILED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2009,
        "ProfileRereadFailed",
        LogLevel.WARNING,
        "Agent {Agent} could not read its profile again ({ErrorType}); the one held stays",
    )
    TURN_STARTED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2010,
        "TurnStarted",
        LogLevel.INFORMATION,
        "Turn {TurnId} of conversation {ConversationId} started in tool mode {ToolMode} with {Attachments} attachments",
    )
    TURN_ENDED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2011,
        "TurnEnded",
        LogLevel.INFORMATION,
        "Turn {TurnId} of conversation {ConversationId} ended {Status} ({Outcome}) after {Rounds} rounds in {DurationMs} ms, "
        "tool mode {ToolMode}",
    )
    MODEL_REQUEST: Final = define_log(
        AGENT_LOG_CATEGORY,
        2012,
        "ModelRequest",
        LogLevel.DEBUG,
        "Model request {Round} of turn {TurnId} answered with {ToolCalls} tool calls in {DurationMs} ms",
    )
    TOOLS_REFRESHED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2013,
        "ToolsRefreshed",
        LogLevel.INFORMATION,
        "Agent {Agent} asked {Sources} changed tool sources again: {Tools} tools now",
    )
    TOOLS_REFRESH_FAILED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2014,
        "ToolsRefreshFailed",
        LogLevel.WARNING,
        "Agent {Agent} could not ask a changed tool source again ({ErrorType}); it keeps the tools it had",
    )
    DATA_LEFT_IN_HOST_STORES: Final = define_log(
        AGENT_LOG_CATEGORY,
        2015,
        "DataLeftInHostStores",
        LogLevel.WARNING,
        "The user's data on this device was deleted, but not in the stores the host passed "
        "(sessions {Sessions}, approvals {Approvals}): "
        "the host deletes its part",
    )
    TOOL_NAME_RESERVED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2016,
        "ToolNameReserved",
        LogLevel.WARNING,
        "A tool source's tool {Tool} was left out: the name is the SDK's own",
    )
    TOOL_NAME_TAKEN: Final = define_log(
        AGENT_LOG_CATEGORY,
        2017,
        "ToolNameTaken",
        LogLevel.WARNING,
        "A tool source's tool {Tool} was left out: {Winner} has that name",
    )
    DEVICE_ENTRY_DROPPED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2018,
        "DeviceEntryDropped",
        LogLevel.WARNING,
        "A {Kind} was left out of the device report: {Reason}",
    )
    """The device block of the manifest left an entry out (kind and reason only, never the entry)."""
    TOOL_CALL: Final = define_log(
        AGENT_LOG_CATEGORY,
        2020,
        "ToolCall",
        LogLevel.INFORMATION,
        "Tool {Tool} ({ToolClass}, {Source}) ended {Outcome} in {DurationMs} ms, approval {Approval}",
    )
    APPROVAL: Final = define_log(
        AGENT_LOG_CATEGORY,
        2021,
        "Approval",
        LogLevel.INFORMATION,
        "Approval for {Tool} ({ToolClass}): {Approval}, asked {Asked}, waited {WaitMs} ms",
    )
    NOTICE: Final = define_log(
        AGENT_LOG_CATEGORY,
        2030,
        "Notice",
        LogLevel.INFORMATION,
        "Governance notice {Outcome} at stage {Stage}, category {Category}, code {Code}, decision {DecisionId}",
    )
    APPROVALS_UNREADABLE: Final = define_log(
        AGENT_LOG_CATEGORY,
        2050,
        "ApprovalsUnreadable",
        LogLevel.WARNING,
        "Stored approvals could not be read ({Kind}); the user is asked again",
    )
    """The .NET `Log.ApprovalsUnreadable` (the log of a file store, which TypeScript has no use for): the kind of failure only."""
    CHAT_LINES_SKIPPED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2051,
        "ChatLinesSkipped",
        LogLevel.WARNING,
        "{Count} lines of a saved chat could not be read (the first: {Kind}); they are skipped",
    )
    """The .NET `Log.ChatLinesSkipped` (a log of the files on a disk, which TypeScript has no use for): a count and a kind."""
    CHAT_UNREADABLE: Final = define_log(
        AGENT_LOG_CATEGORY,
        2052,
        "ChatUnreadable",
        LogLevel.WARNING,
        "A saved chat could not be read ({Kind}); it is left out for now",
    )
    """The .NET `Log.ChatUnreadable`: the kind of failure only, never the path."""
    APPROVAL_ANSWER_RETRIED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2053,
        "ApprovalAnswerRetried",
        LogLevel.WARNING,
        "An approval answer got no word back ({Kind}); it is sent once more",
    )
    NO_PROVENANCE_MODULE: Final = define_log(
        AGENT_LOG_CATEGORY,
        2054,
        "NoProvenanceModule",
        LogLevel.WARNING,
        "Agent {Agent} runs on its own model endpoint without the provenance module: what it places in documents carries no "
        "mark. Add fadenstack.provenance (builder.use(provenance_module()))",
    )
    """`build()` says once that a standalone agent goes without the provenance module. PARITY: TypeScript's text names its
    package and function (`@fadenstack/provenance`, `provenanceModule()`), .NET's its own (`Fadenstack.Provenance`,
    `builder.UseProvenance`); this one names the Python ones."""
    HOOK_FAILED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2060,
        "HookFailed",
        LogLevel.WARNING,
        "A hook ({HookType}) threw {ErrorType}; the call goes on as the policy decided",
    )
    """An app's hook threw; it counts as "go on". The hook's name and the error's type, never the message."""

    # Content logging: when it was switched on or off and when it ends; never any content.
    CONTENT_LOGGING_STARTED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2083,
        "ContentLoggingStarted",
        LogLevel.INFORMATION,
        "Agent {Agent}: content logging was switched on for {Minutes} minutes, until {Until}",
    )
    CONTENT_LOGGING_STOPPED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2084,
        "ContentLoggingStopped",
        LogLevel.INFORMATION,
        "Agent {Agent}: content logging is off ({How}); it was set to end at {Until}",
    )

    # web_search: the provider, a count, a duration and the kind of failure; never the query, a result or the key.
    WEB_SEARCH_RAN: Final = define_log(
        AGENT_LOG_CATEGORY,
        2080,
        "WebSearchRan",
        LogLevel.INFORMATION,
        "A web search with {Provider} found {Count} results in {DurationMs} ms",
    )
    WEB_SEARCH_FAILED: Final = define_log(
        AGENT_LOG_CATEGORY, 2081, "WebSearchFailed", LogLevel.WARNING, "A web search with {Provider} failed ({Kind})"
    )
    WEB_SEARCH_OFF: Final = define_log(
        AGENT_LOG_CATEGORY, 2082, "WebSearchOff", LogLevel.DEBUG, "Web search is not offered ({Reason})"
    )

    # Compaction part A (sdk 0.3.1-rc.4): counts only.
    CONTEXT_RETRIED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2095,
        "ContextRetried",
        LogLevel.INFORMATION,
        "Turn {TurnId}, round {Round}: the model refused the request as longer than its window; built again at 75% of the "
        "history budget",
    )
    FIXED_PARTS_LARGE: Final = define_log(
        AGENT_LOG_CATEGORY,
        2096,
        "FixedPartsLarge",
        LogLevel.WARNING,
        "The instructions and tool definitions take about {Tokens} tokens of the model's {Window}-token window, more than 30%: "
        "little is left for the chat",
    )
    READ_BACK_REMOVED_BY_STAGE: Final = define_log(
        AGENT_LOG_CATEGORY,
        2097,
        "ReadBackRemovedByStage",
        LogLevel.WARNING,
        "A chat stage of the app took read_result out of the request: the history keeps earlier results whole or cut and does "
        "not point to it. A stage that narrows the tools should keep read_result, which reads only this chat's own transcript; "
        "the SDK's other tools are the app's call",
    )
    # An empty answer (sdk 0.3.1-rc.4): counts only.
    NUDGED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2098,
        "Nudged",
        LogLevel.INFORMATION,
        "Turn {TurnId}, round {Round}: the model stopped without an answer after tool results; it is asked once more",
    )
    EMPTY_ANSWER: Final = define_log(
        AGENT_LOG_CATEGORY,
        2099,
        "EmptyAnswer",
        LogLevel.INFORMATION,
        "Turn {TurnId}, round {Round} ended without an answer: finish {Finish}, {PromptTokens} prompt and {CompletionTokens} "
        "completion tokens, asked again {Nudged}",
    )
    TEXT_CALL: Final = define_log(
        AGENT_LOG_CATEGORY,
        2031,
        "TextCall",
        LogLevel.INFORMATION,
        "Turn {TurnId}, round {Round}: the model wrote a tool's arguments as text, not as a call; it is asked once more",
    )
    # An honest end (sdk 0.3.1).
    ROUND_LIMIT_ACCOUNT: Final = define_log(
        AGENT_LOG_CATEGORY,
        2032,
        "RoundLimitAccount",
        LogLevel.INFORMATION,
        "Turn {TurnId} reached its limit of {Rounds} rounds; the model is asked once more, without tools, for an account",
    )
    REPEATED_FAILURE: Final = define_log(
        AGENT_LOG_CATEGORY,
        2033,
        "RepeatedFailure",
        LogLevel.INFORMATION,
        "Turn {TurnId}: {Tool} failed {Failures} times with the same arguments; its result says to change them",
    )

    # The off-switch and "Stop everything" (core 0.7.1): the agent's slug and counts, never content (ASVS 5.0 V16).
    AGENT_TURNED_OFF: Final = define_log(
        AGENT_LOG_CATEGORY,
        2090,
        "AgentTurnedOff",
        LogLevel.WARNING,
        "Agent {Agent} was turned off by the organisation: its turns stopped and its grants ended",
    )
    STOPPED_EVERYTHING: Final = define_log(
        AGENT_LOG_CATEGORY,
        2091,
        "StoppedEverything",
        LogLevel.INFORMATION,
        "Agent {Agent} stopped everything: {Turns} turns stopped, {Grants} grants ended, {NotTold} the server was not told about",
    )
    LOG_FILES_REMOVED: Final = define_log(
        AGENT_LOG_CATEGORY,
        2092,
        "LogFilesRemoved",
        LogLevel.INFORMATION,
        "The user's log files on this device were removed: {Files} files",
    )
    LOG_FILES_LEFT: Final = define_log(
        AGENT_LOG_CATEGORY,
        2093,
        "LogFilesLeft",
        LogLevel.WARNING,
        "{Files} log files could not be removed: another process holds them open, or the system refused",
    )
    PERSON_FOLDERS_LEFT: Final = define_log(
        AGENT_LOG_CATEGORY,
        2094,
        "PersonFoldersLeft",
        LogLevel.WARNING,
        "{Folders} of the app's own person folders could not be removed: a file in them is in use",
    )
    AUDIT_NOT_WRITTEN: Final = define_log(
        AGENT_LOG_CATEGORY,
        2085,
        "AuditNotWritten",
        LogLevel.WARNING,
        "A tool call could not be written to the audit log ({Kind}); the call goes on and the next check of the log reports "
        "the gap",
    )
    """A tool call could not be written to the person's audit log; the call goes on and the next check reports the gap."""
    AUDIT_NOT_PRUNED: Final = define_log(
        AGENT_LOG_CATEGORY, 2086, "AuditNotPruned", LogLevel.WARNING, "Old entries of the audit log could not be removed ({Kind})"
    )
    # PARITY: "IndexedDB" is the TypeScript SDK's browser store; the .NET SDK keeps the record in a file. Kept as in TypeScript.
    AUDIT_IN_MEMORY: Final = define_log(
        AGENT_LOG_CATEGORY,
        2087,
        "AuditInMemory",
        LogLevel.WARNING,
        "Agent {Agent} has no IndexedDB here: its record of tool calls stays in memory for the run",
    )
    # PARITY: the .NET SDK's event (it has no TypeScript counterpart: a browser always has its database). Where no key store
    # encrypts the transcripts, the default store keeps them in memory only and says so once.
    TRANSCRIPTS_NOT_KEPT: Final = define_log(
        AGENT_LOG_CATEGORY,
        2040,
        "TranscriptsNotKept",
        LogLevel.WARNING,
        "Agent {Agent} keeps session transcripts in memory only: no OS key store is available to encrypt them on disk",
    )
