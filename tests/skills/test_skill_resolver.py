"""The pre-selection's rules, ported from core's `skills/tests/test_resolve.py` (release/0.7.1) and its `resolve.py`, through the
.NET `SkillResolverTests`. The tests of owners, visibility and assignments there (a private always-on skill, asking by name for
the closest of three, the project and workspace assignments) have no counterpart here: on a device every skill is the person's
own. The numbers are core's: a keyword and a file type +30, a tag +20, a named skill 1000, three matches, five named.

TypeScript: `packages/skills/test/skillResolver.test.ts`.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from fadenstack.skills import (
    SkillCandidate,
    SkillExtension,
    SkillMatch,
    SkillRequest,
    choose_skills,
    select_skills,
    skill_mentions,
)


def skill(
    name: str,
    activation: str = "auto",
    priority: int = 50,
    *,
    keywords: Sequence[str] | None = None,
    file_types: Sequence[str] | None = None,
    tags: Sequence[str] | None = None,
) -> SkillCandidate:
    """A skill as its faden.yaml would make it."""
    yaml = f"activation: {activation}\npriority: {priority}\n"
    if tags:
        yaml += f"tags: [{', '.join(tags)}]\n"
    if keywords or file_types:
        yaml += "trigger_rules:\n"
        if keywords:
            yaml += "  keywords: [" + ", ".join(f'"{k}"' for k in keywords) + "]\n"
        if file_types:
            yaml += f"  file_types: [{', '.join(file_types)}]\n"
    return SkillCandidate(name, f"{name} description", SkillExtension.parse(yaml))


def ask(
    query: str | None = None,
    *,
    requested: Sequence[str] = (),
    file_types: Sequence[str] = (),
    tags: Sequence[str] = (),
) -> SkillRequest:
    return SkillRequest(query=query, requested=requested, file_types=file_types, tags=tags)


def names(matches: Sequence[SkillMatch]) -> list[str]:
    return [m.skill.name for m in matches]


def pre(skills: Sequence[SkillCandidate], request: SkillRequest, max_preloaded: int = 1) -> list[str]:
    return [m.skill.name for m in select_skills(skills, request, None, None, max_preloaded).preloaded]


def test_mentions_are_skills_not_prices() -> None:
    text = "Use $code-review and $SQL-Tuning, not $100, US$5 or $$x; again $code-review."
    assert skill_mentions(text) == ["code-review", "sql-tuning"]
    assert skill_mentions(None) == []
    assert skill_mentions("") == []


def test_needs_an_auto_skills_trigger_as_a_word() -> None:
    art = skill("art-critic", "auto", 50, keywords=["art"])
    assert choose_skills([art], ask("Let us start the report")) == []
    assert names(choose_skills([art], ask("What makes art good?"))) == ["art-critic"]


def test_gives_a_manual_skill_only_when_asked_for() -> None:
    manual = skill("tone", "manual", 50, keywords=["tone"])
    assert choose_skills([manual], ask("fix the tone")) == []
    matches = choose_skills([manual], ask("fix the tone with $tone"))
    assert len(matches) == 1
    assert matches[0].matched_by == "explicit"


def test_has_an_always_skill_on_in_every_chat() -> None:
    assert names(choose_skills([skill("policy", "always")], ask("hello"))) == ["policy"]


def test_puts_named_skills_first_and_on_top_of_the_limit() -> None:
    always = [skill(f"a{i}", "always", 90 - i) for i in range(4)]
    named = skill("named", "manual", 1)
    chosen = choose_skills([*always, named], ask(None, requested=["named"]), 2, 5)
    assert names(chosen) == ["named", "a0", "a1"]


def test_caps_the_explicit_requests() -> None:
    skills = [skill(f"s{i}", "manual") for i in range(4)]
    chosen = choose_skills(skills, ask(None, requested=[s.name for s in skills]), 3, 2)
    assert names(chosen) == ["s0", "s1"]


# Ranking (core's test_rank_skills): the old resolver cut to the top three before it dropped the skills that did not apply.
_PLAN = skill("test-plan", "auto", 40, keywords=["test plan"])
_CASES = skill("test-cases", "auto", 40, keywords=["pytest"])
_BUGS = skill("bug-triage", "auto", 40, keywords=["bug"])
_STYLE = skill("qa-style", "always", 10)


def test_does_not_crowd_out_an_always_on_skill_with_ones_that_do_not_apply() -> None:
    assert names(choose_skills([_PLAN, _CASES, _BUGS, _STYLE], ask("hello there"))) == ["qa-style"]


def test_ranks_matched_skills_by_score_and_cuts_them_at_the_limit() -> None:
    chosen = choose_skills([_STYLE, _PLAN, _CASES, _BUGS], ask("a test plan for the pytest bug"))
    assert names(chosen) == ["bug-triage", "test-cases", "test-plan"]
    assert [m.score for m in chosen] == [70, 70, 70]


@pytest.mark.parametrize(
    ("query", "keywords"),
    [
        ("slide", 1),
        ("a slide and a slide", 1),
        ("slide and deck", 2),
        ("Slide, DECK, and pitch.", 3),
        ("slides", 0),
        ("deck-building", 1),
        ("slide_one", 0),
        ("nodeck", 0),
    ],
)
def test_adds_thirty_for_each_keyword_once_as_a_whole_word_in_any_case(query: str, keywords: int) -> None:
    chosen = choose_skills([skill("s", "auto", 20, keywords=["slide", "deck", "pitch"])], ask(query))
    if keywords == 0:
        assert chosen == []
        return
    assert len(chosen) == 1
    assert chosen[0].score == 20 + 30 * keywords
    assert chosen[0].trigger_hits == keywords
    assert chosen[0].matched_by == "trigger"


def test_takes_a_keyword_as_a_phrase_and_holds_no_pattern() -> None:
    s = skill("s", "auto", 50, keywords=["test plan", "c++", ".*"])
    assert choose_skills([s], ask("a plan for the test")) == []
    assert len(choose_skills([s], ask("Write a TEST PLAN"))) == 1
    assert len(choose_skills([s], ask("port it to c++ today"))) == 1
    assert choose_skills([s], ask("anything at all")) == []


def test_adds_file_types_and_tags_to_the_score_and_a_tag_alone_is_a_weak_match() -> None:
    sheet = skill("sheet", "auto", 10, file_types=[".XLSX", "csv"], tags=["finance"])
    by_type = choose_skills([sheet], ask(None, file_types=["xlsx", ".csv"]))
    assert len(by_type) == 1
    assert by_type[0].score == 70
    assert by_type[0].trigger_hits == 2
    by_tag = choose_skills([sheet], ask(None, tags=["finance"]))
    assert len(by_tag) == 1
    assert by_tag[0].score == 30
    assert by_tag[0].trigger_hits == 0
    assert choose_skills([sheet], ask(None, file_types=["pdf"], tags=["legal"])) == []


def test_gives_equal_scores_to_the_higher_priority_then_the_name() -> None:
    low = skill("alpha", "auto", 40, keywords=["x"])
    high = skill("zulu", "auto", 41, keywords=["x", "y"])
    tie = skill("bravo", "auto", 40, keywords=["x"])
    chosen = choose_skills([low, tie, high], ask("x"), 5)
    assert names(chosen) == ["zulu", "alpha", "bravo"]
    assert [m.score for m in chosen] == [71, 70, 70]


def test_scores_a_named_skill_by_its_priority_over_a_thousand() -> None:
    matches = choose_skills([skill("review", "auto", 7)], ask("use $Review"))
    assert len(matches) == 1
    assert matches[0].score == 1007
    assert matches[0].matched_by == "explicit"


# The part core does not have: what is listed and what is loaded.
def test_lists_the_matches_then_the_skills_that_are_not_filtered_and_a_skill_without_faden_yaml_is_one_of_them() -> None:
    plain = SkillCandidate("plain", "No faden.yaml.")
    open_skill = skill("open", "auto", 80)  # a faden.yaml with no triggers
    slide = skill("slide-design", "auto", 50, keywords=["slide"])
    manual = skill("manual-one", "manual", 50, keywords=["slide"])
    everything = [plain, slide, manual, open_skill]

    quiet = select_skills(everything, ask("hello"))
    assert [s.name for s in quiet.listed] == ["open", "plain"]
    assert list(quiet.matches) == []

    slides = select_skills(everything, ask("a slide please"))
    assert [s.name for s in slides.listed] == ["slide-design", "open", "plain"]

    named = select_skills(everything, ask("use $manual-one"))
    assert [s.name for s in named.listed] == ["manual-one", "open", "plain"]


def test_pre_loads_a_skill_without_faden_yaml_only_when_the_person_names_it() -> None:
    plain = SkillCandidate("plain", "No faden.yaml.")
    unnamed = select_skills([plain], ask("plain plain plain"))
    assert list(unnamed.matches) == []
    assert list(unnamed.preloaded) == []
    # Named by the person ($plain): they asked for it, so it is first in the list and its instructions come with the turn.
    selection = select_skills([plain], ask("use $plain"))
    assert len(selection.matches) == 1
    assert [m.skill.name for m in selection.preloaded] == ["plain"]
    assert [s.name for s in selection.listed] == ["plain"]


def test_pre_loads_a_keyword_a_named_skill_and_an_always_skill_and_not_a_tag() -> None:
    keyword = skill("kw", "auto", 50, keywords=["slide"])
    tagged = skill("tg", "auto", 50, tags=["design"])
    always = skill("al", "always", 5)
    manual = skill("mn", "manual")

    assert pre([keyword], ask("a slide")) == ["kw"]
    assert pre([manual], ask("$mn")) == ["mn"]
    assert pre([always], ask("hello")) == ["al"]
    weak = select_skills([tagged], ask(None, tags=["design"]))
    assert len(weak.matches) == 1
    assert list(weak.preloaded) == []


def test_pre_loads_only_the_first_strong_matches_up_to_the_limit_in_rank_order() -> None:
    one = skill("one", "auto", 60, keywords=["x"])
    two = skill("two", "auto", 50, keywords=["x"])
    named = skill("named", "manual")
    everything = [one, two, named]

    assert pre(everything, ask("x $named")) == ["named"]
    assert pre(everything, ask("x $named"), 2) == ["named", "one"]
    assert pre(everything, ask("x")) == ["one"]
    assert pre(everything, ask("x"), 0) == []
    assert pre(everything, ask("x"), 5) == ["one", "two"]
