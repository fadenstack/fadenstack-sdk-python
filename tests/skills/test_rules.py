"""The six-field rule on read: a skill that breaks it is skipped and logged, and its neighbours stay. Port of the .NET
`SkillRuleTests`.

TypeScript: `packages/skills/test/rules.test.ts`.

The rig (`rig.py`) is the TypeScript `rig.ts`: `standalone(skills={...}, logs=...)` is an agent on a scripted endpoint with a
skills module made from the options, `ask` sends one message, `calls(rig.fake)` lists the model calls as the endpoint saw them
and `standard(...)` is the standard skill. A record that breaks the rule is a mapping with the fields of a skill in `snake_case`
(`allowed_tools`, `faden_yaml`; see `fadenstack.skills.skill_rules`), as TypeScript writes an object with a key too many.
"""

from __future__ import annotations

import pytest

from fadenstack.skills import MemorySkillStore, SkillDefinition, check_skill, extra_frontmatter_key
from fadenstack.skills.skill_rules import SkillRecord, fields_of

from .rig import Entries, ask, calls, standalone, standard


def rec(skill: SkillDefinition, **extra: object) -> dict[str, object]:
    """A skill as a record that may hold what no `SkillDefinition` can: `{...standard(), key: value}`."""
    return {**(fields_of(skill) or {}), **extra}


async def offered(*skills: object) -> tuple[str, Entries]:
    logs = Entries()
    rig = standalone(skills={"bundled": list(skills)}, logs=logs)
    await ask(rig, "Hi")
    return calls(rig.fake)[0].instructions or "", logs


async def test_offers_a_skill_that_follows_the_rule_with_all_six_fields() -> None:
    instructions, logs = await offered(standard())  # name, description, license, compatibility, metadata and allowed-tools

    assert "house-style" in instructions
    assert logs.warnings == []


async def test_skips_a_skill_with_a_key_beyond_the_six_and_logs_it_and_keeps_the_others() -> None:
    instructions, logs = await offered(standard("good-skill"), rec(standard("keyword-skill"), keywords=["mail", "reply"]))

    assert "good-skill" in instructions
    assert "keyword-skill" not in instructions
    assert any("keyword-skill" in line.message and "keywords" in line.message for line in logs.warnings)


@pytest.mark.parametrize(
    "name", ["Upper-Case", "double--hyphen", "-leading", "trailing-", "under_score", "has space", "dotted.name", ""]
)
async def test_skips_a_name_that_is_not_lowercase_letters_digits_and_single_hyphens(name: str) -> None:
    instructions, logs = await offered(standard("good-skill"), standard(name))

    assert "good-skill" in instructions
    if name:
        assert name not in instructions
    assert len(logs.warnings) == 1


async def test_skips_a_name_over_64_characters_and_takes_one_of_exactly_64() -> None:
    instructions, logs = await offered(standard("good-skill"), standard("a" * 65))
    assert "good-skill" in instructions
    assert "a" * 65 not in instructions
    assert len(logs.warnings) == 1

    exact_instructions, exact_logs = await offered(standard("a" * 64))
    assert "a" * 64 in exact_instructions
    assert exact_logs.warnings == []


async def test_skips_a_description_over_1024_characters_and_takes_one_of_1024() -> None:
    instructions, logs = await offered(standard("long-one", "x" * 1025), standard("just-fits", "y" * 1024))

    assert "long-one" not in instructions
    assert "just-fits" in instructions
    assert len(logs.warnings) == 1


async def test_skips_a_skill_without_a_description() -> None:
    instructions, logs = await offered(standard("good-skill"), standard("no-description", "  "))

    assert "no-description" not in instructions
    assert len(logs.warnings) == 1


async def test_skips_a_compatibility_over_500_characters_and_takes_one_of_500() -> None:
    instructions, logs = await offered(
        standard("good-skill"),
        standard("wordy-skill", "Wordy.", compatibility="c" * 501),
        standard("fits-skill", "Fits.", compatibility="c" * 500),
    )

    assert "good-skill" in instructions
    assert "fits-skill" in instructions
    assert "wordy-skill" not in instructions
    assert len(logs.warnings) == 1


async def test_takes_the_skills_metadata_as_a_map_of_text_to_text_and_skips_another_shape() -> None:
    instructions, logs = await offered(
        standard("nested-ok"),
        rec(standard("bad-metadata"), metadata={"author": {"name": "x"}}),
        rec(standard("bad-license"), license=5),
    )

    assert "nested-ok" in instructions
    assert "bad-metadata" not in instructions
    assert "bad-license" not in instructions
    assert len(logs.warnings) == 2


async def test_skips_what_is_no_skill_record_at_all() -> None:
    instructions, logs = await offered(
        standard("good-skill"), None, 5, "text", [], {"name": "no-body", "description": "Has no body."}
    )

    assert "good-skill" in instructions
    assert "no-body" not in instructions
    assert len(logs.warnings) == 5


async def test_skips_a_skill_with_a_resource_that_names_a_place_outside_the_skill() -> None:
    instructions, _ = await offered(
        standard("good-skill"),
        standard("escaper", "Escapes.", resources={"../up.md": "x"}),
        standard("absolute", "Absolute.", resources={"/etc/passwd": "x"}),
        standard("backslash", "Backslash.", resources={"a\\b.md": "x"}),
    )

    assert "good-skill" in instructions
    for name in ("escaper", "absolute", "backslash"):
        assert name not in instructions


class _PlantedStore(MemorySkillStore):
    """A row another script wrote straight into the store: the store itself would have refused it."""

    async def list(self) -> list[SkillRecord]:
        return [standard("kept-skill"), rec(standard("planted"), extra=True)]


async def test_skips_what_the_persons_store_holds_that_breaks_the_rule_and_keeps_their_other_skills() -> None:
    store = _PlantedStore()
    await store.add(standard("kept-skill"))
    logs = Entries()
    rig = standalone(skills={"store": store}, logs=logs)

    await ask(rig, "Hi")

    instructions = calls(rig.fake)[0].instructions
    assert instructions is not None
    assert "kept-skill" in instructions
    assert "planted" not in instructions
    assert any("planted" in line.message for line in logs.warnings)


def test_check_skill_gives_the_reason_and_nothing_for_a_skill() -> None:
    assert check_skill(standard()) is None
    assert "(extra)" in (check_skill(rec(standard(), extra=1)) or "")
    assert "kept under" in (check_skill(standard("name"), "other") or "")
    assert "(extra)" in (check_skill(rec(standard(), extra=1), "house-style") or "")
    assert f"({'k' * 40})" in (check_skill(rec(standard(), **{"k" * 100: 1})) or "")  # a long key is cut in the log


def md(front: str) -> str:
    return f"---\n{front}---\n# Body\n"


def test_extra_frontmatter_key_finds_the_first_key_beyond_the_six() -> None:
    assert extra_frontmatter_key(md("name: a\ndescription: b\nkeywords: [x]\n")) == "keywords"
    assert extra_frontmatter_key(md('name: a\n"quoted": 1\n')) == "quoted"
    assert extra_frontmatter_key(md("name: a\nAllowed-Tools: x\n")) == "Allowed-Tools"


def test_extra_frontmatter_key_takes_the_six_nested_keys_list_items_and_comments() -> None:
    six = md(
        "name: a\ndescription: b\nlicense: MIT\ncompatibility: any\nmetadata:\n  author: me\n  other: 1\n"
        "allowed-tools: read_page\n# a comment\n"
    )
    assert extra_frontmatter_key(six) is None
    assert extra_frontmatter_key(md("name: a\nmetadata:\n  - one\n  - two\n")) is None


def test_extra_frontmatter_key_reads_windows_line_ends_a_leading_blank_line_and_stops_at_the_closing_line() -> None:
    assert extra_frontmatter_key("\r\n---\r\nname: a\r\nextra: 1\r\n---\r\n") == "extra"
    assert extra_frontmatter_key("---\nname: a\n---\nlater: 1\n") is None


def test_extra_frontmatter_key_finds_nothing_in_a_text_without_frontmatter_or_with_an_unclosed_one() -> None:
    assert extra_frontmatter_key("# Just a body\nkey: value\n") is None
    assert extra_frontmatter_key("") is None
    assert extra_frontmatter_key("---\nname: a\n") is None


def test_extra_frontmatter_key_cuts_a_long_key_at_40_characters() -> None:
    assert extra_frontmatter_key(md(f"{'k' * 60}: 1\n")) == "k" * 40
