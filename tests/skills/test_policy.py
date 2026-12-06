"""The governed-mode rule: with a server local skills are on only when the profile's `local_skills.mode` is `allow` or its
`developer_mode` is true; absent or unknown is off. Standalone they are on unless the person or the machine policy turned them
off, and a machine policy that lists sources keeps only the bundled skills. Port of the .NET
`SkillsPolicyTests`.

TypeScript: `packages/skills/test/policy.test.ts`.

PARITY: the core policy is asked with a stand-in profile that has only `local_skills` (TypeScript casts an object
with `as never`).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from fadenstack.agents.machine_policy import MachinePolicy, PolicyAccess, PolicyRule
from fadenstack.client import AgentProfile, ToolClass
from fadenstack.client.models import LocalSkillsSettings
from fadenstack.skills import CORE_LOCAL_SKILLS_POLICY, MemorySkillStore, skills_module
from fadenstack.testing.open_ai_fake import OpenAiFake

from .rig import BASE, Entries, ask, calls, governed, quiet_own_store, standalone, standard


def decide(mode: str | None, developer_mode: bool) -> Any:
    settings = LocalSkillsSettings(mode="" if mode is None else mode, developer_mode=developer_mode)
    return CORE_LOCAL_SKILLS_POLICY.decide(cast("AgentProfile", SimpleNamespace(local_skills=settings)))


@pytest.mark.parametrize(
    ("mode", "developer", "allowed"),
    [
        ("allow", False, True),
        ("allow", True, True),
        ("disable", True, True),  # developer mode allows them
        ("disable", False, False),
        ("", False, False),
        (None, False, False),
        ("mystery", False, False),  # unknown is off
        ("mystery", True, True),  # as local MCP: the person's developer mode is their own
    ],
)
def test_reads_mode_and_developer_mode_as_local_mcp_does(mode: str | None, developer: bool, allowed: bool) -> None:
    assert decide(mode, developer).allowed is allowed


def test_is_off_for_a_profile_that_says_nothing_about_skills() -> None:
    assert CORE_LOCAL_SKILLS_POLICY.decide(cast("AgentProfile", SimpleNamespace(local_skills=None))).allowed is False


def test_says_why_the_reason_is_shown_to_the_person() -> None:
    assert "'mystery'" in decide("mystery", False).reason
    assert decide("disable", False).reason == "The agent does not allow local skills."
    assert decide("allow", False).reason == "The agent allows local skills."
    assert decide("disable", True).reason == "Developer mode."


async def _governed_offers(local_skills: dict[str, Any] | None) -> bool:
    module = skills_module(bundled=[standard()], store=quiet_own_store())
    gateway, agent = await governed({"local_skills": local_skills} if local_skills is not None else {}, module)
    session = await agent.start_session()
    await session.send("Hi")

    offered = any(t.name in ("load_skill", "read_skill_resource") for t in agent.tools)
    told = "house-style" in str(gateway.model_calls[0].body)
    assert offered == told  # what the module offers is what the model is told
    assert any(t.name == "load_skill" for t in gateway.model_calls[0].tools) == offered
    return offered


@pytest.mark.parametrize(
    ("local_skills", "on"),
    [
        ({"mode": "allow", "developer_mode": False}, True),
        ({"mode": "disable", "developer_mode": True}, True),
        ({"mode": "disable", "developer_mode": False}, False),
        ({"mode": "mystery", "developer_mode": False}, False),
        ({"developer_mode": False}, False),
        (None, False),  # an older server: the profile has no local_skills at all
    ],
)
async def test_follows_the_profile(local_skills: dict[str, Any] | None, on: bool) -> None:
    assert await _governed_offers(local_skills) is on


async def test_takes_the_tools_as_read_unless_the_agents_contract_lists_them_then_the_contracts_word_never_a_looser_one() -> None:
    module = skills_module(bundled=[standard()], store=quiet_own_store())
    _, agent = await governed(
        {
            "local_skills": {"mode": "allow"},
            "contract": [{"name": "read_page", "risk": "read"}, {"name": "load_skill", "risk": "write"}],
        },
        module,
    )
    await agent.start()

    tools = {t.name: t.tool_class for t in agent.tools if t.source == "skills"}
    assert tools == {"load_skill": ToolClass.WRITE, "read_skill_resource": ToolClass.READ}


async def test_is_off_where_the_machine_policy_forbids_skills_whatever_the_server_says() -> None:
    module = skills_module(bundled=[standard()], store=quiet_own_store())
    _, agent = await governed(
        {"local_skills": {"mode": "allow"}},
        module,
        None,
        lambda b: b.use_machine_policy(MachinePolicy(skills=PolicyRule.FORBIDDEN)),
    )
    await agent.start()
    assert "load_skill" not in [t.name for t in agent.tools]


async def test_standalone_is_on_by_default_and_off_when_the_person_turned_local_skills_off() -> None:
    from fadenstack.agents.local_backend import LocalProfileOptions  # noqa: PLC0415

    on = standalone(skills={"bundled": [standard()]}).builder.build()
    await on.start()
    assert "load_skill" in [t.name for t in on.tools]

    off = standalone(skills={"bundled": [standard()]}, local=LocalProfileOptions(local_skills=False)).builder.build()
    await off.start()
    assert "load_skill" not in [t.name for t in off.tools]
    assert "read_skill_resource" not in [t.name for t in off.tools]


async def test_standalone_is_off_where_the_machine_policy_forbids_skills() -> None:
    rig = standalone(skills={"bundled": [standard()]}, policy=MachinePolicy(skills=PolicyRule.FORBIDDEN))

    await ask(rig, "Hi")

    first = calls(rig.fake)[0]
    assert first.tools == []
    assert first.instructions == BASE


async def test_standalone_is_off_where_the_machine_policy_lists_nothing() -> None:
    agent = standalone(
        skills={"bundled": [standard()]}, policy=MachinePolicy(skills=PolicyRule(PolicyAccess.LISTED, ()))
    ).builder.build()

    await agent.start()

    assert "load_skill" not in [t.name for t in agent.tools]


async def test_standalone_keeps_only_the_bundled_skills_as_built_in_alone_where_the_machine_policy_lists_sources() -> None:
    store = MemorySkillStore()
    await store.add(standard("own-skill", "The person's own."))
    logs = Entries()
    policy = MachinePolicy(skills=PolicyRule(PolicyAccess.LISTED, ("/skills/listed",)))
    rig = standalone(skills={"bundled": [standard("bundled-skill", "From the app.")], "store": store}, policy=policy, logs=logs)

    await ask(rig, "Use $bundled-skill and $own-skill.")

    instructions = calls(rig.fake)[0].instructions or ""
    assert "=== ACTIVE SKILL: bundled-skill ===" in instructions
    assert "own-skill" not in instructions
    assert calls(rig.fake)[0].tools == []  # nothing but the app's own skills: no tools, no list
    assert any(line.event_id == 3103 for line in logs.lines)


async def test_standalone_leaves_the_model_call_as_it_was_when_skills_are_off() -> None:
    from fadenstack.agents.local_backend import LocalProfileOptions  # noqa: PLC0415

    rig = standalone(skills={"bundled": [standard()]}, local=LocalProfileOptions(local_skills=False))
    rig.fake.answers.append(OpenAiFake.text("Hello."))  # type: ignore[arg-type]

    await ask(rig, "Hi")

    first = calls(rig.fake)[0]
    assert first.tools == []
    assert first.instructions == BASE


class _Refuse:
    def decide(self, profile: object) -> Any:
        from fadenstack.skills import LocalSkillsDecision  # noqa: PLC0415

        return LocalSkillsDecision(False, "Not here.")


async def test_standalone_lets_an_apps_own_policy_replace_the_core_one() -> None:
    logs = Entries()
    # Built-in skills off too (they have a switch of their own), so the module is off and says why.
    rig = standalone(
        skills={"bundled": [standard()], "policy": _Refuse(), "logger": logs},
        policy=MachinePolicy(builtin_skills=PolicyAccess.FORBIDDEN),
    )
    agent = rig.builder.build()

    await agent.start()

    assert "load_skill" not in [t.name for t in agent.tools]
    assert any(line.message == "Skills are off: Not here. Built-in skills are off too." for line in logs.lines)
    assert rig.module is not None
    assert rig.module.instructions is None
