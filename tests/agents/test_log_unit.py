"""Added for the port: the agent's log events, directly. TypeScript: `test/logging.test.ts` ("every agent event has its id, name
and level from the .NET SDK"), whose list is the first test here; the rest checks the templates and that writing one gives the
message.

The templates are the TypeScript SDK's, byte for byte (the TypeScript ones for 2054 and 2087 name a package and a browser
store that Python has not: see the `# PARITY:` notes in `log.py`).
"""

import re

from fadenstack.agents.log import AGENT_LOG_CATEGORY, AgentLog
from fadenstack.client import LogDefinition, LogEvent, LogLevel, write_log


def definitions() -> list[LogDefinition]:
    return [value for value in vars(AgentLog).values() if isinstance(value, LogDefinition)]


def test_every_agent_event_has_its_id_name_and_level_from_the_dotnet_sdk() -> None:
    assert [(d.event_id, d.event_name, d.level.value) for d in definitions()] == [
        (2000, "ProfileLoaded", "information"),
        (2001, "ToolsSettled", "information"),
        (2002, "ToolDropped", "warning"),
        (2003, "BypassMode", "warning"),
        (2004, "DataAdopted", "information"),
        (2005, "DataAdoptionFailed", "warning"),
        (2006, "DataExported", "information"),
        (2007, "DataDeleted", "information"),
        (2008, "DataDeletionFailed", "warning"),
        (2009, "ProfileRereadFailed", "warning"),
        (2010, "TurnStarted", "information"),
        (2011, "TurnEnded", "information"),
        (2012, "ModelRequest", "debug"),
        (2013, "ToolsRefreshed", "information"),
        (2014, "ToolsRefreshFailed", "warning"),
        (2015, "DataLeftInHostStores", "warning"),
        (2016, "ToolNameReserved", "warning"),
        (2017, "ToolNameTaken", "warning"),
        (2018, "DeviceEntryDropped", "warning"),
        (2020, "ToolCall", "information"),
        (2021, "Approval", "information"),
        (2030, "Notice", "information"),
        (2050, "ApprovalsUnreadable", "warning"),
        (2051, "ChatLinesSkipped", "warning"),
        (2052, "ChatUnreadable", "warning"),
        (2053, "ApprovalAnswerRetried", "warning"),
        (2054, "NoProvenanceModule", "warning"),
        (2060, "HookFailed", "warning"),
        (2083, "ContentLoggingStarted", "information"),
        (2084, "ContentLoggingStopped", "information"),
        (2080, "WebSearchRan", "information"),
        (2081, "WebSearchFailed", "warning"),
        (2082, "WebSearchOff", "debug"),
        (2095, "ContextRetried", "information"),
        (2096, "FixedPartsLarge", "warning"),
        (2097, "ReadBackRemovedByStage", "warning"),
        (2098, "Nudged", "information"),
        (2099, "EmptyAnswer", "information"),
        (2031, "TextCall", "information"),
        (2032, "RoundLimitAccount", "information"),
        (2033, "RepeatedFailure", "information"),
        (2090, "AgentTurnedOff", "warning"),
        (2091, "StoppedEverything", "information"),
        (2092, "LogFilesRemoved", "information"),
        (2093, "LogFilesLeft", "warning"),
        (2094, "PersonFoldersLeft", "warning"),
        (2085, "AuditNotWritten", "warning"),
        (2086, "AuditNotPruned", "warning"),
        (2087, "AuditInMemory", "warning"),
        (2040, "TranscriptsNotKept", "warning"),
    ]


def test_the_category_is_fadenstack_agents_and_the_ids_are_unique_and_in_the_agent_range() -> None:
    assert AGENT_LOG_CATEGORY == "Fadenstack.Agents"
    found = definitions()
    assert {d.category for d in found} == {AGENT_LOG_CATEGORY}
    ids = [d.event_id for d in found]
    assert len(set(ids)) == len(ids)
    assert all(2000 <= i <= 2099 for i in ids)
    assert len({d.event_name for d in found}) == len(found)


def test_a_few_templates_are_the_typescript_text() -> None:
    assert AgentLog.HOOK_FAILED.template == "A hook ({HookType}) threw {ErrorType}; the call goes on as the policy decided"
    assert AgentLog.CONTENT_LOGGING_STARTED.template == (
        "Agent {Agent}: content logging was switched on for {Minutes} minutes, until {Until}"
    )
    assert AgentLog.BYPASS_MODE.template == (
        "Agent {Agent} is set to bypass mode, which this server does not allow: every tool call that would ask still asks; "
        "bypass mode never answers the gateway's own tools"
    )
    assert AgentLog.READ_BACK_REMOVED_BY_STAGE.template.endswith("the SDK's other tools are the app's call")
    assert AgentLog.NO_PROVENANCE_MODULE.template.endswith("Add fadenstack.provenance (builder.use(provenance_module()))")


def test_every_placeholder_is_a_plain_field_name() -> None:
    for d in definitions():
        assert "{" not in re.sub(r"\{[A-Za-z]+\}", "", d.template), d.event_name


class Capture:
    def __init__(self) -> None:
        self.events: list[LogEvent] = []

    def log(self, event: LogEvent) -> None:
        self.events.append(event)


def test_writing_an_event_puts_its_fields_in_and_keeps_its_id_name_and_level() -> None:
    capture = Capture()
    write_log(
        capture,
        AgentLog.TURN_ENDED,
        {
            "TurnId": "t",
            "ConversationId": "c",
            "Status": "ok",
            "Outcome": "completed",
            "Rounds": 2,
            "DurationMs": 15,
            "ToolMode": "ask",
        },
    )
    (event,) = capture.events
    assert event.message == "Turn t of conversation c ended ok (completed) after 2 rounds in 15 ms, tool mode ask"
    assert (event.category, event.event_id, event.event_name, event.level) == (
        "Fadenstack.Agents",
        2011,
        "TurnEnded",
        LogLevel.INFORMATION,
    )
