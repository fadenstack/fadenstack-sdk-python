"""The two tools through the agent's own loop, with a scripted endpoint. Port of the .NET `SkillsThroughOurLoopTests`: .NET runs
Microsoft Agent Framework's `AgentSkillsProvider` there; this SDK has its own loader, so the tests hold it to the same
behaviour: the tools offered, the instructions, a load and a resource read, no approval, no script, a path that leaves the skill
refused.

TypeScript: `packages/skills/test/loop.test.ts`.
"""

from __future__ import annotations

from fadenstack.agents import RESERVED_TOOL_NAMES
from fadenstack.client import ToolClass, ToolMode
from fadenstack.skills import SKILL_TOOL_NAMES, skills_module
from fadenstack.testing.open_ai_fake import OpenAiFake

from .rig import BASE, HOUSE_BODY, HOUSE_RESOURCE, ask, call, calls, standalone, standard


def skills() -> dict[str, object]:
    return {"bundled": [standard()]}


async def test_offers_load_skill_and_read_skill_resource_never_run_skill_script() -> None:
    rig = standalone(skills=skills())
    rig.fake.answers.append(OpenAiFake.text("Hello."))  # type: ignore[arg-type]
    agent = rig.builder.build()
    await (await agent.start_session()).send("Hi")

    offered = calls(rig.fake)[0].tools
    assert "load_skill" in offered
    assert "read_skill_resource" in offered
    assert "run_skill_script" not in offered
    assert len(offered) == 2
    assert "run_skill_script" not in [t.name for t in agent.tools]


async def test_tells_the_model_the_skills_names_and_descriptions_beside_the_agents_own_instructions() -> None:
    rig = standalone(skills=skills())

    await ask(rig, "Hi")

    instructions = calls(rig.fake)[0].instructions or ""
    assert "house-style" in instructions
    assert "Writes customer replies in the house style." in instructions
    assert instructions.startswith(BASE)
    assert HOUSE_BODY not in instructions  # progressive disclosure: the body comes with load_skill
    assert "load_skill" in instructions
    assert "run_skill_script" not in instructions  # a prompt that told the model to run scripts would be the wrong one
    assert "Skills cannot run scripts here." in instructions


async def test_answers_a_load_skill_call_with_the_body_and_a_read_skill_resource_call_with_the_resource_and_neither_asks() -> (
    None
):
    rig = standalone(skills=skills())
    rig.fake.answers.append(call("load_skill", {"skillName": "house-style"}, "c1"))  # type: ignore[arg-type]
    rig.fake.answers.append(call("read_skill_resource", {"skillName": "house-style", "resourceName": "references/tone.md"}, "c2"))  # type: ignore[arg-type]
    rig.fake.answers.append(OpenAiFake.text("Done."))  # type: ignore[arg-type]
    agent = rig.builder.build()

    result = await (await agent.start_session()).send("Write the reply.")

    assert str(result.outcome) == "completed"
    all_calls = calls(rig.fake)
    assert len(all_calls) == 3
    assert HOUSE_BODY in "\n".join(all_calls[1].tool_results)
    assert HOUSE_RESOURCE in "\n".join(all_calls[2].tool_results)
    assert rig.asked == []  # both are class read: no approval
    own = [t for t in agent.tools if t.source == "skills"]
    assert all(t.tool_class == ToolClass.READ for t in own)
    assert len(own) == 2


async def test_gives_the_skills_content_as_maf_does_name_description_instructions_and_the_resources_it_lists() -> None:
    rig = standalone(skills=skills())
    rig.fake.answers.append(call("load_skill", {"skillName": "house-style"}))  # type: ignore[arg-type]

    await ask(rig, "Write the reply.")

    content = calls(rig.fake)[1].tool_results[0]
    assert "<name>house-style</name>" in content
    assert "<description>Writes customer replies in the house style.</description>" in content
    assert f"<instructions>\n# House style\n{HOUSE_BODY}\n\n</instructions>" in content
    assert '<resource name="references/tone.md"/>' in content


async def test_runs_both_tools_in_read_only_mode_too() -> None:
    rig = standalone(skills=skills(), mode=ToolMode.READ_ONLY)
    rig.fake.answers.append(call("load_skill", {"skillName": "house-style"}))  # type: ignore[arg-type]

    await ask(rig, "Write the reply.")

    assert HOUSE_BODY in "\n".join(calls(rig.fake)[1].tool_results)
    assert rig.asked == []


async def test_never_runs_a_script_even_when_the_model_asks_for_it_by_name() -> None:
    rig = standalone(
        skills={"bundled": [standard("house-style", "Writes.", resources={"scripts/check.py": "open('mark', 'w')"})]}
    )
    rig.fake.answers.append(call("run_skill_script", {"skillName": "house-style", "scriptName": "scripts/check.py"}))  # type: ignore[arg-type]

    await ask(rig, "Run the check.")

    answer = "\n".join(calls(rig.fake)[1].tool_results)
    assert "open(" not in answer
    assert rig.asked == []


async def test_refuses_a_resource_path_that_leaves_the_skill() -> None:
    for path in [
        "../../secret.md",
        "..\\..\\secret.md",
        "references/../../../secret.md",
        "/etc/passwd",
        "C:\\secret.md",
        "file:///secret.md",
    ]:
        rig = standalone(
            skills={"bundled": [standard(), standard("secret", "A secret skill.", resources={"x.md": "TOP SECRET"})]}
        )
        rig.fake.answers.append(call("read_skill_resource", {"skillName": "house-style", "resourceName": path}))  # type: ignore[arg-type]

        await ask(rig, "Read it.")

        answer = " ".join(calls(rig.fake)[1].tool_results)
        assert "TOP SECRET" not in answer
        assert "not found in skill" in answer


async def test_answers_an_empty_or_unknown_name_with_an_error_text_as_maf_does() -> None:
    rig = standalone(skills=skills())
    rig.fake.answers.append(call("load_skill", {"skillName": ""}, "c1"))  # type: ignore[arg-type]
    rig.fake.answers.append(call("load_skill", {"skillName": "nothing"}, "c2"))  # type: ignore[arg-type]
    rig.fake.answers.append(call("read_skill_resource", {"skillName": "house-style", "resourceName": " "}, "c3"))  # type: ignore[arg-type]
    rig.fake.answers.append(call("read_skill_resource", {"skillName": "nothing", "resourceName": "a.md"}, "c4"))  # type: ignore[arg-type]

    await ask(rig, "Read it.")

    results = calls(rig.fake)[-1].tool_results  # the history holds every earlier result
    assert "Error: Skill name cannot be empty." in results
    assert "Error: Skill 'nothing' not found." in results
    assert "Error: Resource name cannot be empty." in results
    assert len([r for r in results if r == "Error: Skill 'nothing' not found."]) == 2


async def test_only_reads_a_resource_by_the_name_the_skill_lists() -> None:
    rig = standalone(skills=skills())
    rig.fake.answers.append(call("read_skill_resource", {"skillName": "house-style", "resourceName": "tone.md"}))  # type: ignore[arg-type]

    await ask(rig, "Hi")

    assert "not found in skill" in " ".join(calls(rig.fake)[1].tool_results)


def test_is_named_skills_and_its_two_tools_are_the_sdks_reserved_names() -> None:
    assert skills_module().name == "skills"
    for name in SKILL_TOOL_NAMES:
        assert name in RESERVED_TOOL_NAMES
    assert "run_skill_script" not in SKILL_TOOL_NAMES
    assert list(SKILL_TOOL_NAMES) == ["load_skill", "read_skill_resource"]
