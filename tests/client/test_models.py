"""The agent's profile, the skills list, and the events the SDK reports. TypeScript: `models.ts`, which has no test file of its
own (`bypassWire.test.ts` and `localSkills.test.ts` reach the profile); these cases are written for the port."""

from datetime import UTC, datetime, timedelta

from fadenstack.client.grants import GrantClass, GrantTargetType
from fadenstack.client.models import (
    ApprovalDecidedEvent,
    ApprovalDecision,
    ApprovalScope,
    LocalMcpAttachedEvent,
    LocalMcpPlainHttpEvent,
    LocalRetention,
    PlainHttpMode,
    PlainHttpState,
    SessionStatsEvent,
    SkillList,
    SkillOption,
    StandingApproval,
    ToolContractEntry,
    ToolExecutedEvent,
    ToolOutcome,
    ToolSource,
    to_agent_principal,
    to_agent_profile,
    to_local_retention,
    to_skill_list,
    to_wire_event,
)
from fadenstack.client.tools.tool_modes import ToolMode

AT = datetime(2026, 12, 6, 10, 0, 0, 123456, tzinfo=UTC)


def test_an_empty_profile_is_read_with_the_narrow_defaults() -> None:
    profile = to_agent_profile({})
    assert (profile.id, profile.slug, profile.name, profile.version, profile.model) == ("", "", "", None, None)
    assert (profile.draft, profile.vision, profile.images, profile.enabled, profile.skills) == (False, None, False, True, False)
    assert profile.local_mcp.plain_http == PlainHttpMode.DENY
    assert (profile.edition, profile.features, profile.server_tools) == ("community", [], None)
    assert profile.tool_modes.default == ToolMode.ASK
    assert profile.approvals is None
    assert profile.user.language is None


def test_reads_the_fields_a_server_sends() -> None:
    profile = to_agent_profile(
        {
            "id": "i",
            "slug": "s",
            "version": 3,
            "draft": True,
            "model": "m",
            "vision": False,
            "context_length": 8192.7,
            "thinks_when_off": True,
            "images": True,
            "enabled": False,
            "skills": True,
            "server_tools": ["a", 1, "b"],
            "local_mcp": {"mode": "allow", "developer_mode": True, "plain_http": "allow"},
            "builtin_skills": {},
            "tool_modes": {"default": "READ_ONLY ", "ceiling": "later", "open_world_enforced": True},
            "user": {"language": "de"},
            "local_retention": {"max_age_days": 30, "max_sessions": 0},
            "principal": {"tenant_id": "t", "user_id": "u", "agent_id": "a"},
        }
    )
    assert (profile.name, profile.version, profile.draft, profile.vision) == ("s", 3, True, False)
    assert (profile.context_length, profile.thinks_when_off, profile.enabled) == (8192, True, False)
    assert profile.server_tools == ["a", "b"]
    assert profile.local_mcp.plain_http == PlainHttpMode.ALLOW
    assert profile.builtin_skills is not None
    assert profile.builtin_skills.mode == "allow"
    assert profile.tool_modes.default == ToolMode.READ_ONLY
    assert profile.tool_modes.ceiling == ToolMode.READ_ONLY  # a level this SDK does not know narrows
    assert profile.tool_modes.open_world_enforced
    assert profile.user.language == "de"
    assert profile.local_retention == LocalRetention(max_age_days=30)
    assert profile.principal is not None
    assert profile.principal.device_id is None


def test_a_tool_contract_entry_keeps_only_a_target_mapping_it_can_read() -> None:
    entries = to_agent_profile(
        {
            "host_tool_contract": [
                {
                    "name": "a",
                    "risk": "write",
                    "schema_sha256": "h",
                    "approval": "ask",
                    "target_type": "folder",
                    "target_argument": "/p/q",
                },
                {"name": "b", "target_type": "folder", "target_argument": "p"},
                {"name": "c", "target_type": "nowhere", "target_argument": "/p"},
                {"name": "d", "target_type": "site", "target_argument": "/p~2"},
                {"name": "e", "target_type": "site", "target_argument": "/p~"},
                {"name": "f", "target_type": "site", "target_argument": "/p~1~0"},
                3,
            ]
        }
    ).host_tool_contract
    assert entries[0] == ToolContractEntry(
        name="a", risk="write", schema_sha256="h", approval="ask", target_type=GrantTargetType.FOLDER, target_argument="/p/q"
    )
    assert [e.target_type for e in entries] == [GrantTargetType.FOLDER, None, None, None, None, GrantTargetType.SITE, None]
    assert [e.name for e in entries] == ["a", "b", "c", "d", "e", "f", ""]


def test_approvals_only_narrow() -> None:
    assert to_agent_profile({"approvals": "x"}).approvals is not None
    nothing = to_agent_profile({"approvals": 3}).approvals
    assert nothing is not None
    assert (nothing.standing, nothing.grant_classes, nothing.longest_grant_minutes) == ([], [], 0)
    default = to_agent_profile({"approvals": {}}).approvals
    assert default is not None
    assert (default.standing, default.grant_classes, default.longest_grant_minutes) == (
        None,
        [GrantClass.READ, GrantClass.WRITE],
        120,
    )
    assert default.bypass is None
    some = to_agent_profile(
        {
            "approvals": {
                "standing": ["chat", "forever", "chat", 3, "grant"],
                "grant_classes": ["write", "destroy"],
                "longest_grant_minutes": -1,
            }
        }
    ).approvals
    assert some is not None
    assert some.standing == [StandingApproval.CHAT, StandingApproval.GRANT]
    assert some.grant_classes == [GrantClass.WRITE]
    assert some.longest_grant_minutes == 0


def test_bypass_is_allowed_only_as_the_server_describes_it_in_full() -> None:
    start = "/api/agent-tokens/step-ups"

    def bypass(**patch: object) -> object:
        b = {"allowed": True, "longest_minutes": 30, "step_up": {"required": True, "max_age": 60, "start": start}, **patch}
        return to_agent_profile({"approvals": {"bypass": b}}).approvals

    full = to_agent_profile(
        {
            "approvals": {
                "bypass": {
                    "allowed": True,
                    "longest_minutes": 30,
                    "evidence": "results",
                    "step_up": {"required": True, "max_age": 60, "start": start},
                }
            }
        }
    ).approvals
    assert full is not None
    assert full.bypass is not None
    assert (full.bypass.allowed, full.bypass.longest_minutes, full.bypass.evidence, full.bypass.step_up.max_age) == (
        True,
        30,
        "results",
        60,
    )
    assert bypass() is not None
    narrow = to_agent_profile(
        {"approvals": {"bypass": {"allowed": True, "step_up": {"required": True, "start": "/other"}}}}
    ).approvals
    assert narrow is not None
    assert narrow.bypass is not None
    assert (narrow.bypass.allowed, narrow.bypass.longest_minutes, narrow.bypass.evidence, narrow.bypass.step_up.max_age) == (
        False,
        120,
        "calls",
        300,
    )


def test_a_governed_user_id_is_marked_where_it_could_meet_the_standalone_person() -> None:
    assert to_agent_principal({"tenant_id": "standalone", "user_id": "standalone", "agent_id": "a"}) is not None
    principal = to_agent_principal({"tenant_id": "standalone", "user_id": "standalone", "agent_id": "a", "device_id": "d"})
    assert principal is not None
    assert (principal.user_id, principal.device_id) == ("governed:standalone", "d")
    again = to_agent_principal({"tenant_id": "t", "user_id": "governed:x", "agent_id": "a"})
    assert again is not None
    assert again.user_id == "governed:governed:x"
    # Added for the port (PARITY, .NET's rule): the device's folders carry no tenant, so a server's user `standalone` in any
    # tenant, in any case, is marked too; another id stays as it is.
    other = to_agent_principal({"tenant_id": "acme", "user_id": "Standalone", "agent_id": "a"})
    assert other is not None
    assert other.user_id == "governed:Standalone"
    plain = to_agent_principal({"tenant_id": "acme", "user_id": "ana", "agent_id": "a"})
    assert plain is not None
    assert plain.user_id == "ana"
    assert to_agent_principal({"tenant_id": "t", "user_id": "", "agent_id": "a"}) is None
    assert to_agent_principal("x") is None


def test_local_retention_counts_only_positive_whole_numbers() -> None:
    assert to_local_retention({"max_age_days": 2.5, "max_sessions": 2_147_483_648}) is None
    assert to_local_retention({"max_age_days": True}) is None
    assert to_local_retention({"max_sessions": 5.0}) == LocalRetention(max_sessions=5)
    assert to_local_retention(None) is None


def test_the_skill_list_leaves_out_what_has_no_slug() -> None:
    assert to_skill_list(
        {"available": False, "data": [{"id": "1", "slug": "a", "name": "", "activation": "manual"}, {"id": "2"}, 5]}
    ) == SkillList(available=False, skills=[SkillOption("1", "a", "", "", "manual")])
    assert to_skill_list(None) == SkillList(available=True, skills=[])


def test_an_event_is_written_in_the_servers_shape_without_what_is_not_set() -> None:
    executed = ToolExecutedEvent(
        tool="t",
        duration=timedelta(milliseconds=12.5),
        outcome=ToolOutcome.OK,
        source=ToolSource.MCP,
        occurred_at=AT,
        conversation_id="c",
    )
    assert to_wire_event(executed) == {
        "type": "tool.executed",
        "occurred_at": "2026-12-06T10:00:00.123Z",
        "conversation_id": "c",
        "tool": "t",
        "source": "mcp",
        "duration_ms": 13,
        "outcome": "ok",
    }
    decided = ApprovalDecidedEvent(
        tool="t",
        decision=ApprovalDecision.APPROVED,
        wait=timedelta(seconds=-1),
        scope=ApprovalScope.BYPASS,
        grant_id="g",
        occurred_at=AT,
    )
    assert to_wire_event(decided) == {
        "type": "approval.decided",
        "occurred_at": "2026-12-06T10:00:00.123Z",
        "tool": "t",
        "decision": "approved",
        "wait_ms": 0,
        "scope": "bypass",
        "grant_id": "g",
    }
    attached = LocalMcpAttachedEvent(label="l", tools=["a"], url="http://x", occurred_at=AT)
    assert to_wire_event(attached) == {
        "type": "local_mcp.attached",
        "occurred_at": "2026-12-06T10:00:00.123Z",
        "label": "l",
        "url": "http://x",
        "tools": ["a"],
    }
    plain = LocalMcpPlainHttpEvent(source="http://x:1", state=PlainHttpState.ON, occurred_at=AT)
    assert to_wire_event(plain) == {
        "type": "local_mcp.plain_http",
        "occurred_at": "2026-12-06T10:00:00.123Z",
        "source": "http://x:1",
        "state": "on",
    }
    stats = SessionStatsEvent(turns=3, retention_days=7, occurred_at=AT)
    assert to_wire_event(stats) == {
        "type": "session.stats",
        "occurred_at": "2026-12-06T10:00:00.123Z",
        "turns": 3,
        "compactions": 0,
        "retention_days": 7,
    }
    assert to_wire_event(SessionStatsEvent(turns=1))["occurred_at"].endswith("Z")
