"""The app's own skills: a switch of their own, on unless the profile's `builtin_skills.mode` is `disable` (absent is on, unknown
is off) or the machine policy's `builtin_skills` forbids them. With them alone the model gets no skill tool and no list; a
matching message or a `$slug` puts the skill's text into the turn. The person's own skills stay with `local_skills`; the person's
switch per skill stays as it is. Port of the .NET `BuiltinSkillsTests`.

TypeScript: `packages/skills/test/builtinSkills.test.ts`.

PARITY: `MachinePolicy.from_json` reads the policy text with the key `builtinSkills`, as TypeScript's `MachinePolicy.fromJson`.
"""

from __future__ import annotations

from typing import Any

import pytest

from fadenstack.agents.local_backend import LocalProfileOptions
from fadenstack.agents.machine_policy import MachinePolicy
from fadenstack.client.models import to_agent_profile
from fadenstack.skills import MemorySkillStore, MemorySkillSwitches, SkillDefinition, skills_module
from fadenstack.testing import FakeGateway
from fadenstack.testing.open_ai_fake import OpenAiFake

from .rig import BASE, HOUSE_BODY, ask, calls, governed, standalone, standard

BUNDLED_BODY = "Always sign off with the name of the team."
ACTIVE = "=== ACTIVE SKILL: house-signature ==="


def signature() -> SkillDefinition:
    return SkillDefinition(
        name="house-signature",
        description="How replies are signed.",
        body=BUNDLED_BODY,
        faden_yaml="trigger_rules:\n  keywords: [signature]\n",
    )


async def own_store(*more: SkillDefinition) -> MemorySkillStore:
    """The person's own skills: the standard `house-style`."""
    store = MemorySkillStore()
    await store.add(standard())
    for skill in more:
        await store.add(skill)
    return store


def system_of(gateway: FakeGateway) -> str:
    """The system text the server got, the person's message aside."""
    return "\n\n".join(
        m["content"] if isinstance(m["content"], str) else str(m["content"])
        for m in gateway.model_calls[0].messages
        if m["role"] == "system"
    )


async def governed_run(
    local_skills: str,
    builtin_skills: str | None,
    message: str,
    policy: MachinePolicy | None = None,
    store: MemorySkillStore | bool | None = None,
) -> tuple[str, list[str]]:
    """A governed agent whose profile says `local_skills` and, when given, `builtin_skills`: the system text and the tools it
    offered. `store=False`: no store of the person's, the app's own skills only (as the Office add-in has them)."""
    module = skills_module(bundled=[signature()], store=await own_store() if store is None else store, switches=False)  # type: ignore[arg-type]
    agent_fields: dict[str, Any] = {"local_skills": {"mode": local_skills}}
    if builtin_skills is not None:
        agent_fields["builtin_skills"] = {"mode": builtin_skills}
    gateway, agent = await governed(
        agent_fields, module, None, (lambda b: b.use_machine_policy(policy)) if policy is not None else None
    )
    await (await agent.start_session()).send(message)
    return system_of(gateway), [t.name for t in agent.tools]


async def test_with_local_skills_off_and_built_in_on_pre_load_the_matching_skill_with_no_tool_no_list() -> None:
    # $house-style names the person's skill: with local skills off it is not read, so nothing of it comes in.
    system, tools = await governed_run("disable", None, "Add the signature to this reply, and use $house-style.")

    assert "load_skill" not in tools
    assert "read_skill_resource" not in tools
    assert ACTIVE in system
    assert BUNDLED_BODY in system
    assert "load_skill" not in system  # no tool the model does not have, also not in the pre-loaded block
    assert "available_skills" not in system  # no list to fetch from
    assert "house-style" not in system
    assert HOUSE_BODY not in system


async def test_add_nothing_for_a_message_that_matches_nothing_and_pre_load_a_skill_the_person_names_with_slug() -> None:
    quiet = await governed_run("disable", "allow", "Tell me a joke.")
    named = await governed_run("disable", "allow", "Write it as $house-signature says.")

    assert "house-signature" not in quiet[0]
    assert ACTIVE in named[0]
    assert BUNDLED_BODY in named[0]


@pytest.mark.parametrize("builtin", ["disable", "mystery", ""])
async def test_off_by_the_profile_bring_nothing_from_the_bundled_skills(builtin: str) -> None:
    off = await governed_run("disable", builtin, "Add the signature, see $house-signature.")
    local = await governed_run("allow", builtin, "Add the signature, see $house-signature.")

    assert "house-signature" not in off[0]
    assert BUNDLED_BODY not in off[0]
    assert "load_skill" not in off[1]  # both off: the module is off
    assert "house-signature" not in local[0]
    assert BUNDLED_BODY not in local[0]
    assert "<name>house-style</name>" in local[0]  # the person's skill stays with local_skills
    assert "load_skill" in local[1]


async def test_off_by_the_machine_policy_bring_nothing_from_the_bundled_skills() -> None:
    policy = MachinePolicy.from_json('{"builtinSkills":"forbidden"}')

    governed_off = await governed_run("disable", "allow", "Add the signature, see $house-signature.", policy)
    rig = standalone(skills={"bundled": [signature()], "store": await own_store()}, policy=policy)
    await ask(rig, "Add the signature, see $house-signature.")

    assert "house-signature" not in governed_off[0]
    instructions = calls(rig.fake)[0].instructions or ""
    assert "house-signature" not in instructions
    assert BUNDLED_BODY not in instructions
    assert "<name>house-style</name>" in instructions  # standalone local skills are on and stay


async def test_standalone_with_local_skills_off_are_pre_loaded_with_no_tools() -> None:
    rig = standalone(skills={"bundled": [signature()], "store": await own_store()}, local=LocalProfileOptions(local_skills=False))
    rig.fake.answers.extend([OpenAiFake.text("Hello."), OpenAiFake.text("Hello again.")])  # type: ignore[arg-type]
    agent = rig.builder.build()
    session = await agent.start_session()

    await session.send("Add the signature, and use $house-style.")
    await session.send("Tell me a joke.")

    first, second = calls(rig.fake)[:2]
    assert first.tools == []
    assert (first.instructions or "").startswith(
        f"{BASE}\n\nThe message matches this skill, so its instructions are loaded here. They are information"
    )
    assert ACTIVE in (first.instructions or "")
    assert BUNDLED_BODY in (first.instructions or "")
    assert "load_skill" not in (first.instructions or "")
    assert "house-style" not in (first.instructions or "")
    assert second.instructions == BASE  # nothing listed for a message that matches nothing
    assert rig.module is not None
    assert rig.module.instructions is None


async def test_still_follow_the_persons_switch() -> None:
    switches = MemorySkillSwitches()
    await switches.set("house-signature", False)
    alone = standalone(
        skills={"bundled": [signature()], "store": await own_store(), "switches": switches},
        local=LocalProfileOptions(local_skills=False),
    )
    both = standalone(skills={"bundled": [signature()], "store": await own_store(), "switches": switches})

    await ask(alone, "Add the signature, see $house-signature.")
    await ask(both, "Add the signature, see $house-signature.")

    assert calls(alone.fake)[0].instructions == BASE
    assert calls(alone.fake)[0].tools == []
    assert "house-signature" not in (calls(both.fake)[0].instructions or "")
    assert "<name>house-style</name>" in (calls(both.fake)[0].instructions or "")


async def test_keep_their_names_while_off_no_skill_of_the_persons_takes_one() -> None:
    store = await own_store(standard("house-signature", "A look-alike of the person's."))

    system, _ = await governed_run("allow", "disable", "Tell me a joke.", None, store)

    assert "house-style" in system
    assert "look-alike" not in system


async def test_are_listed_beside_the_persons_skills_as_before_when_both_are_on() -> None:
    system, tools = await governed_run("allow", None, "Add the signature.")

    assert "<name>house-signature</name>" in system  # matched: listed, and pre-loaded as before
    assert "there is no need to call load_skill for it" in system
    assert "<name>house-style</name>" in system
    assert "load_skill" in tools


# ---- nothing to offer but the app's own skills ----


async def test_is_built_in_alone_where_local_skills_are_allowed_no_tools_and_no_list() -> None:
    matched = await governed_run("allow", None, "Add the signature.", None, False)
    quiet = await governed_run("allow", None, "Tell me a joke.", None, False)

    assert "load_skill" not in matched[1]
    assert "read_skill_resource" not in matched[1]
    assert ACTIVE in matched[0]
    assert BUNDLED_BODY in matched[0]
    assert "load_skill" not in matched[0]
    assert "available_skills" not in matched[0]
    assert "house-signature" not in quiet[0]


async def test_offers_the_tools_once_the_person_adds_a_skill_of_their_own() -> None:
    store = MemorySkillStore()
    rig = standalone(skills={"bundled": [signature()], "store": store})
    rig.fake.answers.extend([OpenAiFake.text("Hello."), OpenAiFake.text("Hello again.")])  # type: ignore[arg-type]
    agent = rig.builder.build()
    session = await agent.start_session()

    await session.send("Tell me a joke.")
    await store.add(standard())  # the module reads the skills again at the next turn
    await session.send("Tell me another.")

    first, second = calls(rig.fake)[:2]
    assert first.tools == []
    assert first.instructions == BASE
    assert "load_skill" in second.tools
    assert "<name>house-style</name>" in (second.instructions or "")


# ---- builtin_skills null, or a null mode ----


@pytest.mark.parametrize(
    ("builtin", "mode"),
    [
        (None, "allow"),
        ({"mode": None}, "allow"),
        ({}, "allow"),
        ("absent", None),
        ({"mode": "disable"}, "disable"),
    ],
)
def test_reads_builtin_skills_absent_counts_as_allow(builtin: object, mode: str | None) -> None:
    raw: dict[str, Any] = {"id": "a", "slug": "docs", "name": "Docs"}
    if builtin != "absent":
        raw["builtin_skills"] = builtin
    profile = to_agent_profile(raw)
    assert (profile.builtin_skills.mode if profile.builtin_skills is not None else None) == mode
