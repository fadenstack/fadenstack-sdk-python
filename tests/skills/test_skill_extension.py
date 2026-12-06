"""What `faden.yaml` may say, by the rules of core's `bundle.py` (`split_extension`, `normalize_manifest`). Port of the .NET
`SkillExtensionTests`.

TypeScript: `packages/skills/test/skillExtension.test.ts`.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fadenstack.skills import FadenYamlError, SkillExtension
from fadenstack.skills.skill_extension import MAX_KEYWORD_LENGTH, MAX_KEYWORDS


def slide_design_yaml() -> str:
    # The rig's `slideDesignYaml`: the Office agent's slide-design file, as the fixture holds it.
    return (Path(__file__).parent / "fixtures" / "slide-design" / "faden.yaml").read_text(encoding="utf-8")


def test_reads_the_office_agents_slide_design_file() -> None:
    e = SkillExtension.parse(slide_design_yaml())

    assert e.title == "Slide design"
    assert e.tags == ("powerpoint", "presentations", "design")
    assert e.activation == "auto"
    assert e.priority == 60
    assert e.keywords == ("slide", "slides", "presentation", "deck", "powerpoint", "pitch")
    assert e.preferred_tools == ("get_design", "add_slide", "check_slide", "render_slide")


@pytest.mark.parametrize("text", ["", "# nothing\n", "unknown_field: 1\n", "preferred_tools:\ntrigger_rules: {}\ntags: []\n"])
def test_gives_the_defaults_for_an_empty_file_and_for_a_file_without_the_fields(text: str) -> None:
    e = SkillExtension.parse(text)

    assert e.priority == 50
    assert e.activation == "auto"
    assert e.keywords == ()
    assert e.preferred_tools == ()


def test_splits_a_string_where_a_list_goes_at_commas_and_white_space_as_core_does() -> None:
    e = SkillExtension.parse("preferred_tools: get_design, add_slide render_slide\ntrigger_rules:\n  keywords: slide, deck\n")

    assert e.preferred_tools == ("get_design", "add_slide", "render_slide")
    assert e.keywords == ("slide", "deck")


@pytest.mark.parametrize(
    "text",
    [
        "priority: 101",
        "priority: -1",
        "priority: high",
        "priority: true",
        "priority: 1.5",
        "activation: sometimes",
        "activation: true",
        "preferred_tools: [a, [b]]",
        "preferred_tools: 5",
        "tags: {a: b}",
        "trigger_rules: [slide]",
        "trigger_rules:\n  keywords: [yes]",
        "allowed_tools: [1]",
        "- just\n- a list\n",
        "just text\n",
        "a: &x 1\nb: *x\n",
    ],
)
def test_refuses_the_whole_file_for_a_field_of_the_wrong_type(text: str) -> None:
    with pytest.raises(FadenYamlError):
        SkillExtension.parse(text)


def test_checks_allowed_forbidden_and_knowledge_fields_and_never_uses_them() -> None:
    e = SkillExtension.parse(
        "allowed_tools: [read_page]\nforbidden_tools: [send_mail]\nknowledge_sources: [wiki]\nactivation: manual\n"
    )

    assert e.activation == "manual"
    assert e.preferred_tools == ()  # nothing of the three reaches anything that decides a tool


def test_limits_the_keywords_in_number_and_length() -> None:
    many = "trigger_rules:\n  keywords: [" + ",".join(f"k{i}" for i in range(MAX_KEYWORDS + 1)) + "]\n"
    with pytest.raises(FadenYamlError):
        SkillExtension.parse(many)
    long = f"trigger_rules:\n  keywords: [{'k' * (MAX_KEYWORD_LENGTH + 1)}]\n"
    with pytest.raises(FadenYamlError):
        SkillExtension.parse(long)
    assert len(SkillExtension.parse(many.replace(f",k{MAX_KEYWORDS}", "")).keywords) == MAX_KEYWORDS


def test_cuts_the_title_at_255_characters() -> None:
    assert len(SkillExtension.parse(f"title: {'t' * 400}\n").title or "") == 255


def test_reads_a_keyword_as_text_never_as_a_pattern() -> None:
    e = SkillExtension.parse('trigger_rules:\n  keywords: ["c++", ".*", "(a+)+$", "[x"]\n')

    assert len(e.keyword_matchers) == 4
    assert e.keyword_matchers[0].test("port it to c++ today") is True
    assert e.keyword_matchers[1].test("anything at all") is False
    assert e.keyword_matchers[2].test("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa!") is False
    assert e.keyword_matchers[3].test("a [x here") is True


def test_matches_a_keyword_as_a_whole_word_in_any_case_with_letters_beyond_ascii_as_word_characters() -> None:
    e = SkillExtension.parse("trigger_rules:\n  keywords: [slide, übung]\n")
    slide, practice = e.keyword_matchers

    assert slide.test("A SLIDE.") is True
    assert slide.test("slides") is False
    assert slide.test("slide_one") is False
    assert slide.test("deck-slide") is True
    assert practice.test("Eine ÜBUNG heute") is True
    assert practice.test("dieübung") is False
