"""The profile's `local_skills` (core 0.7.1). TypeScript: `test/localSkills.test.ts`."""

from fadenstack.client.models import LocalSkillsSettings, to_agent_profile


def test_reads_the_mode_and_developer_mode_as_local_mcp_has_them() -> None:
    profile = to_agent_profile({"id": "a", "slug": "a", "local_skills": {"mode": "allow", "developer_mode": True}})
    assert profile.local_skills == LocalSkillsSettings("allow", True)


def test_is_absent_from_a_server_that_does_not_say_and_disable_where_it_says_nothing_of_the_mode() -> None:
    assert to_agent_profile({"id": "a", "slug": "a"}).local_skills is None
    assert to_agent_profile({"id": "a", "slug": "a", "local_skills": {}}).local_skills == LocalSkillsSettings("disable", False)
    assert to_agent_profile({"id": "a", "slug": "a", "local_skills": "allow"}).local_skills == LocalSkillsSettings(
        "disable", False
    )
