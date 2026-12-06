"""SKILL.md as text, and the `faden.yaml` it travels with: reading, writing, and the names made from any text. TypeScript:
the `SKILL.md` and `faden.yaml fields` groups of `packages/skills/test/skillValidator.test.ts`, which is the only place the
TypeScript tests call these functions directly (the other groups of that file test the validator of the skills module).

Adaptations: `workshopRig.ts`'s `doc()` and `fields()` are the helpers below; the lengths count code points (PORTING.md
section 4); a lone UTF-16 half is a lone surrogate here.

Not yet ported (these need the skills module's workshop, `workshop.check` and `workshop.parseExtension`, which is not ported yet):
- every case of the group "the validator" (one test per rule), and the read half of "survive writing and reading,
  awkward text included" and of "come back as an error when they do not read, and an unknown field as a warning".

Added for the port (from the marker below): every exported function directly, each refusal and branch of the reader, round
trips of several documents, the quoting rules of `yaml_scalar`, the order the metadata is written in, and the
JavaScript white space the reader skips. The expected texts were checked against the TypeScript output for the same
documents (4,000 generated documents and 3,000 generated scalars; the only differences are the 40-character cut of a
key in an error message when it holds a character outside the Basic Multilingual Plane, which counts code points here).
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from fadenstack.agents.skill_authoring import (
    SkillDocument,
    SkillLimits,
    create_extension_fields,
    create_skill_document,
)
from fadenstack.agents.skill_markdown import (
    SkillMarkdownParseError,
    SkillMarkdownParseOk,
    parse_skill_markdown,
    slugify_skill_name,
    write_extension_yaml,
    write_skill_markdown,
    yaml_scalar,
)

BS = chr(92)
FEFF = chr(0xFEFF)
NBSP = chr(0xA0)
LINE_SEPARATOR = chr(0x2028)
PARAGRAPH_SEPARATOR = chr(0x2029)
EMOJI = chr(0x1F600)


def doc(
    name: str = "contract-review", description: str = "Reviews a contract clause by clause.", **more: object
) -> SkillDocument:
    base = create_skill_document(
        name=name,
        description=description,
        instructions="## Goal\nReview the contract.\n\n## Procedure\n1. Read each clause.\n2. Flag the risky ones.\n",
    )
    return replace(base, **more)  # type: ignore[arg-type]


def parsed(text: str | None) -> SkillDocument:
    result = parse_skill_markdown(text)
    assert isinstance(result, SkillMarkdownParseOk), result
    return result.document


def refused(text: str | None) -> str:
    result = parse_skill_markdown(text)
    assert isinstance(result, SkillMarkdownParseError), result
    assert result.ok is False
    return result.error


# --- skills/test/skillValidator.test.ts ------------------------------------------------------------------------------


def test_the_faden_yaml_fields_are_written_awkward_text_included() -> None:
    original = create_extension_fields(
        title="Contract: review # 1",
        tags=("legal", "yes"),
        priority=61,
        activation="always",
        keywords=("clause", "Vertragsprüfung", 'say "hi"', "it's", "a: b", "true", "123", "c:" + BS + "x"),
        file_types=(".docx", "pdf"),
        preferred_tools=("read_page", "search.web"),
        allowed_tools=("x",),
        forbidden_tools=("y",),
        knowledge_sources=("z",),
    )
    assert write_extension_yaml(original) == (
        'title: "Contract: review # 1"\n'
        "tags:\n"
        "  - legal\n"
        '  - "yes"\n'
        "priority: 61\n"
        "activation: always\n"
        "trigger_rules:\n"
        "  keywords:\n"
        "    - clause\n"
        '    - "Vertragsprüfung"\n'
        '    - "say ' + BS + '"hi' + BS + '""\n'
        '    - "it\'s"\n'
        '    - "a: b"\n'
        '    - "true"\n'
        '    - "123"\n'
        '    - "c:' + BS + BS + 'x"\n'
        "  file_types:\n"
        '    - ".docx"\n'
        "    - pdf\n"
        "preferred_tools:\n"
        "  - read_page\n"
        "  - search.web\n"
        "allowed_tools:\n"
        "  - x\n"
        "forbidden_tools:\n"
        '  - "y"\n'
        "knowledge_sources:\n"
        "  - z\n"
    )


def test_skill_md_round_trips_and_reads_loose_forms() -> None:
    document = doc(license="MIT", compatibility="needs: nothing", metadata={"a": "b: c"}, allowed_tools="read_page")

    back = parsed(write_skill_markdown(document))

    assert [back.name, back.description, back.license, back.compatibility, back.allowed_tools] == [
        document.name,
        document.description,
        "MIT",
        "needs: nothing",
        "read_page",
    ]
    assert back.metadata["a"] == "b: c"
    assert back.instructions.strip() == document.instructions.strip()

    loose = parsed(
        "\r\n---\r\nname: a-b\r\ndescription: >\r\n  Folded text\r\n  over lines.\r\n"
        "allowed-tools:\r\n  - read_page\r\n  - find_tool\r\n"
        "extra: 1\r\n---\r\nBody\r\n"
    )
    assert [loose.name, loose.description, loose.allowed_tools, loose.instructions.strip()] == [
        "a-b",
        "Folded text over lines.",
        "read_page find_tool",
        "Body",
    ]
    assert loose.unknown_keys == ("extra",)

    assert isinstance(parse_skill_markdown("# no frontmatter"), SkillMarkdownParseError)
    assert isinstance(parse_skill_markdown("---\nname: a\n"), SkillMarkdownParseError)
    assert isinstance(parse_skill_markdown("---\nname: a\nname: b\n---\n"), SkillMarkdownParseError)
    assert isinstance(parse_skill_markdown('---\nname: "unclosed\n---\n'), SkillMarkdownParseError)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SQL Review", "sql-review"),
        ("  Code  Review!! ", "code-review"),
        ("Überprüfung", "berpr-fung"),
        ("!!!", "new-skill"),
        ("", "new-skill"),
    ],
)
def test_makes_a_name_from_any_text_as_core_does(text: str, expected: str) -> None:
    assert slugify_skill_name(text) == expected


def test_cuts_a_slug_at_64_characters_without_a_trailing_hyphen() -> None:
    slug = slugify_skill_name("a" * 63 + " b")

    assert len(slug) <= 64
    assert not slug.endswith("-")


def test_keeps_the_six_fields_only_when_it_writes_a_skill() -> None:
    text = write_skill_markdown(doc(extension=create_extension_fields(keywords=("clause",), title="Contract review")))

    assert text.startswith("---\nname: contract-review\ndescription: ")
    assert "keywords" not in text
    assert "title" not in text


# --- Added for the port ----------------------------------------------------------------------------------------------


class TestSlugifySkillName:
    def test_none_is_the_default_name(self) -> None:
        assert slugify_skill_name(None) == "new-skill"

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("already-a-slug", "already-a-slug"),
            ("a", "a"),
            ("7 days", "7-days"),
            ("a---b", "a-b"),
            ("--a--", "a"),
            ("a_b.c", "a-b-c"),
            ("été", "t"),
            (EMOJI + "x" + EMOJI, "x"),
            ("   ", "new-skill"),
            ("üöä", "new-skill"),
        ],
    )
    def test_keeps_ascii_letters_and_digits_with_single_hyphens(self, text: str, expected: str) -> None:
        assert slugify_skill_name(text) == expected

    def test_a_name_of_exactly_64_characters_is_kept(self) -> None:
        assert slugify_skill_name("a" * SkillLimits.NAME_MAX) == "a" * 64

    def test_a_longer_name_is_cut_to_64_and_a_hyphen_at_the_cut_goes(self) -> None:
        assert slugify_skill_name("a" * 70) == "a" * 64
        assert slugify_skill_name("a" * 63 + "-bcd") == "a" * 63

    def test_a_cut_slug_has_the_form_of_a_name(self) -> None:
        slug = slugify_skill_name(("ab " * 40).strip())
        assert len(slug) <= 64
        assert slug[0] != "-"
        assert slug[-1] != "-"


class TestYamlScalar:
    @pytest.mark.parametrize("text", ["hello", "hello world", "a.b_c", "Abc 123", "a/b(c)+d=e,f-g", "A", "no-way", "yes please"])
    def test_a_plain_text_stays_plain(self, text: str) -> None:
        assert yaml_scalar(text) == text

    @pytest.mark.parametrize("text", ["true", "True", "FALSE", "yes", "No", "on", "OFF", "null", "Null", "y", "N"])
    def test_a_word_yaml_reads_as_something_else_is_quoted(self, text: str) -> None:
        assert yaml_scalar(text) == '"' + text + '"'

    @pytest.mark.parametrize(
        "text", ["1abc", "123", "-a", ".a", "a: b", "a:b", "a#b", "a #b", " a", "a ", "a\tb", "[a]", "{a}", "a'b", "*a", "&a"]
    )
    def test_a_text_that_would_not_read_back_the_same_is_quoted(self, text: str) -> None:
        assert yaml_scalar(text) == '"' + text.replace("\t", BS + "t") + '"'

    def test_empty_and_none_are_an_empty_quoted_text(self) -> None:
        assert yaml_scalar("") == '""'
        assert yaml_scalar(None) == '""'

    def test_the_quote_and_the_backslash_are_escaped(self) -> None:
        assert yaml_scalar('say "hi"') == '"say ' + BS + '"hi' + BS + '""'
        assert yaml_scalar("c:" + BS + "x") == '"c:' + BS + BS + 'x"'

    def test_line_breaks_and_tabs_are_escaped_by_name(self) -> None:
        assert yaml_scalar("a\nb\rc\td") == '"a' + BS + "nb" + BS + "rc" + BS + 'td"'

    @pytest.mark.parametrize(
        ("code", "escape"),
        [
            (0x00, "u0000"),
            (0x01, "u0001"),
            (0x1F, "u001F"),
            (0x7F, "u007F"),
            (0x80, "u0080"),
            (0x85, "u0085"),
            (0x9F, "u009F"),
            (0x2028, "u2028"),
            (0x2029, "u2029"),
        ],
    )
    def test_control_and_separator_characters_are_escaped_as_four_upper_case_hex_digits(self, code: int, escape: str) -> None:
        assert yaml_scalar("a" + chr(code) + "b") == '"a' + BS + escape + 'b"'

    @pytest.mark.parametrize("char", [chr(0xA0), chr(0xA1), "é", chr(0xFEFF), chr(0x200B), EMOJI])
    def test_other_characters_are_kept_as_they_are(self, char: str) -> None:
        assert yaml_scalar("a" + char) == '"a' + char + '"'

    def test_a_plain_text_may_be_2000_characters_and_a_longer_one_is_quoted(self) -> None:
        assert yaml_scalar("a" * 2000) == "a" * 2000
        assert yaml_scalar("a" * 2001) == '"' + "a" * 2001 + '"'

    def test_a_text_that_javascript_would_trim_is_quoted(self) -> None:
        assert yaml_scalar("a" + FEFF) == '"a' + FEFF + '"'
        assert yaml_scalar("a" + NBSP) == '"a' + NBSP + '"'

    @pytest.mark.parametrize(
        "text", ["plain", "with: colon", 'quote"d', "multi\nline", "t" + chr(1) + "x", "café", "yes", "", " lead"]
    )
    def test_what_it_writes_reads_back_as_the_same_text(self, text: str) -> None:
        assert parsed("---\nname: " + yaml_scalar(text) + "\n---\n").name == text.strip()


class TestParseSkillMarkdown:
    def test_reads_the_standard_fields_and_the_body(self) -> None:
        document = parsed(
            "---\nname: contract-review\ndescription: Reviews a contract.\nlicense: MIT\ncompatibility: any agent\n"
            "allowed-tools: read_page find_tool\n---\n\n# Goal\n\nReview it.\n"
        )
        assert document.name == "contract-review"
        assert document.description == "Reviews a contract."
        assert document.license == "MIT"
        assert document.compatibility == "any agent"
        assert document.allowed_tools == "read_page find_tool"
        assert document.instructions == "# Goal\n\nReview it."
        assert document.unknown_keys == ()
        assert document.metadata == {}
        assert document.resources == ()

    def test_none_has_no_frontmatter(self) -> None:
        assert refused(None) == "There is no frontmatter (the file must begin with ---)."

    @pytest.mark.parametrize(
        "text", ["", "   \n\n", "# Title\n---\n", "name: a\n---\n", "--\nname: a\n---\n", "----\nname: a\n---\n"]
    )
    def test_a_file_that_does_not_begin_with_the_marker_has_no_frontmatter(self, text: str) -> None:
        assert refused(text) == "There is no frontmatter (the file must begin with ---)."

    def test_a_frontmatter_without_a_closing_marker_is_refused(self) -> None:
        assert refused("---\nname: a\n") == "The frontmatter is not closed with ---."

    def test_blank_lines_before_the_marker_and_spaces_after_it_are_allowed(self) -> None:
        assert parsed("\n \n\t\n---  \nname: a\n---\t\n").name == "a"

    def test_a_byte_order_mark_is_dropped(self) -> None:
        assert parsed(FEFF + "---\nname: a\n---\n").name == "a"

    @pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
    def test_every_kind_of_line_end_reads_the_same(self, newline: str) -> None:
        text = newline.join(["---", "name: a", "description: b", "---", "line one", "line two"])
        document = parsed(text)
        assert (document.name, document.description, document.instructions) == ("a", "b", "line one\nline two")

    def test_an_empty_frontmatter_is_a_document_with_nothing_in_it(self) -> None:
        document = parsed("---\n---\nBody")
        assert document == create_skill_document(instructions="Body")

    def test_comments_and_blank_lines_in_the_frontmatter_are_skipped(self) -> None:
        document = parsed("---\n# a comment\n\nname: a\n   # another\ndescription: b\n---\n")
        assert (document.name, document.description) == ("a", "b")

    def test_a_line_that_is_not_a_key_is_refused_and_named(self) -> None:
        assert refused("---\nnot a key\n---\n") == "A line of the frontmatter is not a key: not a key"

    def test_the_line_named_in_the_error_is_cut_to_40_characters(self) -> None:
        assert refused("---\n" + "x" * 60 + "\n---\n") == "A line of the frontmatter is not a key: " + "x" * 40

    @pytest.mark.parametrize("line", ["- item", "-a: b", ": value", "a b: c", "a[0]: b", "a/b: c", "a;b: c"])
    def test_a_line_whose_key_is_not_a_name_is_refused(self, line: str) -> None:
        assert refused("---\n" + line + "\n---\n").startswith("A line of the frontmatter is not a key: ")

    @pytest.mark.parametrize("line", ["1abc: x", "a.b: x", "a-b: x", "größe: x", "_a: x", "é: x"])
    def test_a_key_of_letters_digits_marks_and_connectors_is_a_key(self, line: str) -> None:
        document = parsed("---\n" + line + "\n---\n")
        assert document.unknown_keys == (line.split(":", maxsplit=1)[0],)

    def test_a_key_may_have_white_space_before_its_colon(self) -> None:
        assert parsed("---\nname : a\n---\n").name == "a"
        assert parsed("---\nname\t:a\n---\n").name == "a"

    def test_a_line_or_paragraph_separator_in_a_value_makes_the_line_no_key(self) -> None:
        # The key pattern's `.` matches neither of them, as in JavaScript.
        assert refused("---\nname: a" + LINE_SEPARATOR + "b\n---\n").startswith("A line of the frontmatter is not a key: ")
        assert refused("---\nname: a" + PARAGRAPH_SEPARATOR + "\n---\n").startswith("A line of the frontmatter is not a key: ")

    def test_a_line_separator_before_the_value_is_white_space(self) -> None:
        assert parsed("---\nname:" + LINE_SEPARATOR + "a\n---\n").name == "a"

    def test_a_key_twice_is_refused_and_named(self) -> None:
        assert refused("---\nname: a\nname: b\n---\n") == "The key name is there twice."

    def test_a_key_in_the_error_is_cut_to_40_characters(self) -> None:
        key = "k" * 50
        assert refused("---\n" + key + ": a\n" + key + ": b\n---\n") == "The key " + "k" * 40 + " is there twice."

    def test_keys_beyond_the_six_are_listed_not_dropped_and_cut_to_40_characters(self) -> None:
        long = "z" * 45
        document = parsed("---\nname: a\nversion: 2\n" + long + ": 1\n---\n")
        assert document.unknown_keys == ("version", "z" * 40)

    def test_the_value_of_an_unknown_key_must_still_read(self) -> None:
        assert refused('---\nextra: "open\n---\n') == "A quoted value is not closed."

    def test_values_are_trimmed_with_javascripts_white_space(self) -> None:
        document = parsed("---\nname:  a" + FEFF + "\ndescription: b" + NBSP + "\n---\n")
        assert (document.name, document.description) == ("a", "b")

    def test_a_line_that_begins_with_a_javascript_space_continues_the_key_before_it(self) -> None:
        assert parsed("---\nname: a\n" + FEFF + "b\n---\n").name == "a b"

    def test_a_plain_value_continues_over_indented_lines_joined_by_a_space(self) -> None:
        assert parsed("---\ndescription: one\n  two\n\tthree\n---\n").description == "one two three"

    def test_a_comment_after_a_plain_value_is_cut_but_a_hash_inside_a_word_stays(self) -> None:
        document = parsed("---\nname: a # note\ndescription: c#d\n---\n")
        assert (document.name, document.description) == ("a", "c#d")

    def test_a_value_may_be_empty(self) -> None:
        document = parsed("---\nname:\ndescription:  \nlicense: ''\n---\n")
        assert (document.name, document.description, document.license) == ("", "", "")

    def test_a_list_is_joined_by_spaces_and_its_comments_are_skipped(self) -> None:
        document = parsed("---\nallowed-tools:\n  - read_page\n  # not this\n\n  - find_tool\n---\n")
        assert document.allowed_tools == "read_page find_tool"

    def test_a_list_after_a_value_on_the_key_line_goes_on_from_it(self) -> None:
        assert parsed("---\nallowed-tools: first\n- second\n---\n").allowed_tools == "first second"

    def test_a_list_item_is_read_as_a_scalar(self) -> None:
        assert parsed("---\nallowed-tools:\n  - \"a b\"\n  - 'c'\n---\n").allowed_tools == "a b c"

    def test_an_item_that_does_not_read_is_refused(self) -> None:
        assert refused('---\nallowed-tools:\n  - "open\n---\n') == "A value is not readable."

    @pytest.mark.parametrize(
        ("scalar", "expected"),
        [
            ("|", "line one\nline two\n\nsecond paragraph"),
            ("|-", "line one\nline two\n\nsecond paragraph"),
            ("|+", "line one\nline two\n\nsecond paragraph"),
            (">", "line one line two\nsecond paragraph"),
            (">-", "line one line two\nsecond paragraph"),
            ("> ", "line one line two\nsecond paragraph"),
        ],
    )
    def test_block_scalars_keep_or_fold_their_lines(self, scalar: str, expected: str) -> None:
        text = "---\ndescription: " + scalar + "\n  line one\n    line two\n\n  second paragraph\n---\n"
        assert parsed(text).description == expected

    def test_a_block_scalar_marker_with_more_after_it_is_a_plain_value(self) -> None:
        assert parsed("---\nname: |x\n---\n").name == "|x"

    def test_an_empty_block_scalar_is_empty(self) -> None:
        assert parsed("---\nname: |\ndescription: b\n---\n").name == ""

    def test_a_quoted_value_that_runs_over_lines_is_refused(self) -> None:
        assert refused('---\ndescription: "a"\n  more\n---\n') == "A quoted value runs over several lines."

    @pytest.mark.parametrize(
        "value", ['"open', "'open", '"a" b', "'a' b", '"bad' + BS + 'x"', '"' + BS + 'u12"', '"' + BS + 'uzzzz"', '"a' + BS + '"']
    )
    def test_a_quoted_value_that_is_not_closed_or_not_clean_is_refused(self, value: str) -> None:
        assert refused("---\ndescription: " + value + "\n---\n") == "A quoted value is not closed."

    def test_a_double_quoted_value_reads_its_escapes(self) -> None:
        value = '"a' + BS + "nb" + BS + "tc" + BS + "rd" + BS + "0e" + BS + '"f' + BS + BS + "g" + BS + "/h" + BS + 'u00e9"'
        assert parsed("---\nname: " + value + "\n---\n").name == "a\nb\tc\rd\x00e" + '"f' + BS + "g/hé"

    def test_a_pair_of_escaped_utf16_halves_is_one_character(self) -> None:
        assert parsed('---\nname: "' + BS + "ud83d" + BS + 'ude00"\n---\n').name == EMOJI

    def test_a_lone_escaped_half_stays_a_lone_surrogate(self) -> None:
        assert parsed('---\nname: "' + BS + 'ud83d"\n---\n').name == chr(0xD83D)

    def test_a_double_quoted_value_may_be_followed_by_a_comment(self) -> None:
        assert parsed('---\nname: "a"  # note\n---\n').name == "a"

    def test_a_single_quoted_value_doubles_its_quote(self) -> None:
        assert parsed("---\nname: 'it''s'\n---\n").name == "it's"
        assert parsed("---\nname: 'a\\b'\n---\n").name == "a" + BS + "b"

    def test_a_quoted_value_keeps_what_a_plain_one_would_cut(self) -> None:
        assert parsed('---\ndescription: "a: b # c"\n---\n').description == "a: b # c"

    def test_metadata_is_a_map_of_text_to_text(self) -> None:
        text = "---\nname: a\nmetadata:\n  author: Jo\n  # a comment\n\n  x: 'y z'\n  tag: \"q: r\"\n---\n"
        assert dict(parsed(text).metadata) == {"author": "Jo", "x": "y z", "tag": "q: r"}

    def test_a_metadata_key_in_quotes_is_no_key(self) -> None:
        assert refused('---\nmetadata:\n  "x": y\n---\n') == "metadata is a map of text to text."

    @pytest.mark.parametrize("key", ["k" + chr(0xFC), "other key"])
    def test_a_metadata_key_with_a_space_or_that_needs_quotes_is_written_but_not_read_back(self, key: str) -> None:
        # As in TypeScript: the writer quotes what is not plain (or writes a key with a space plain), and the reader takes
        # keys of letters, digits, marks, connectors, `.` and `-` only.
        text = write_skill_markdown(create_skill_document(name="a-b", description="d", metadata={key: "v"}))
        assert refused(text) == "metadata is a map of text to text."

    def test_empty_metadata_may_be_written_as_a_pair_of_braces(self) -> None:
        assert parsed("---\nmetadata: {}\n---\n").metadata == {}
        assert parsed("---\nmetadata:\n---\n").metadata == {}

    @pytest.mark.parametrize("line", ["metadata: text", "metadata: {a: b}", "metadata: [a]"])
    def test_metadata_with_a_value_on_its_line_is_refused(self, line: str) -> None:
        assert refused("---\n" + line + "\n---\n") == "metadata is a map of text to text."

    def test_metadata_with_a_child_that_is_no_key_is_refused(self) -> None:
        assert refused("---\nmetadata:\n  - a\n---\n") == "metadata is a map of text to text."

    def test_a_metadata_value_that_does_not_read_is_refused(self) -> None:
        assert refused('---\nmetadata:\n  a: "open\n---\n') == "A value in metadata is not readable."

    def test_metadata_twice_is_refused(self) -> None:
        assert refused("---\nmetadata:\n  a: b\nmetadata:\n  c: d\n---\n") == "The key metadata is there twice."

    def test_a_metadata_key_twice_keeps_the_last_value(self) -> None:
        assert dict(parsed("---\nmetadata:\n  a: 1\n  a: 2\n---\n").metadata) == {"a": "2"}

    def test_the_body_loses_its_leading_line_ends_and_trailing_white_space_only(self) -> None:
        document = parsed("---\nname: a\n---\n\n\n  indented first line\n\nlast line  \n\n\n")
        assert document.instructions == "  indented first line\n\nlast line"

    def test_a_body_of_only_white_space_is_empty(self) -> None:
        assert parsed("---\nname: a\n---\n\n  \n\t\n").instructions == ""

    def test_a_body_may_hold_the_marker_again(self) -> None:
        assert parsed("---\nname: a\n---\nabove\n---\nbelow\n").instructions == "above\n---\nbelow"

    def test_the_first_closing_marker_ends_the_frontmatter(self) -> None:
        assert parsed("---\nname: a\n---\ndescription: not a field\n").description == ""

    def test_the_result_carries_the_tag_ok(self) -> None:
        good = parse_skill_markdown("---\nname: a\n---\n")
        bad = parse_skill_markdown("")
        assert good.ok is True
        assert bad.ok is False

    def test_the_document_has_the_defaults_for_what_the_file_cannot_say(self) -> None:
        document = parsed("---\nname: a\n---\n")
        assert document.extension == create_extension_fields()
        assert document.resources == ()


class TestWriteSkillMarkdown:
    def test_writes_the_fields_that_are_set_in_the_order_of_the_format(self) -> None:
        document = create_skill_document(
            name="contract-review",
            description="Reviews a contract.",
            license="MIT",
            compatibility="any agent",
            metadata={"b": "2", "a": "1"},
            allowed_tools="read_page find_tool",
            instructions="Do it.",
        )
        assert write_skill_markdown(document) == (
            "---\nname: contract-review\ndescription: Reviews a contract.\nlicense: MIT\ncompatibility: any agent\n"
            'metadata:\n  a: "1"\n  b: "2"\nallowed-tools: read_page find_tool\n---\n\nDo it.\n'
        )

    def test_a_document_with_nothing_set_still_names_and_describes_itself(self) -> None:
        assert write_skill_markdown(create_skill_document()) == '---\nname: ""\ndescription: ""\n---\n'

    def test_optional_fields_that_are_empty_are_left_out(self) -> None:
        text = write_skill_markdown(create_skill_document(name="a-b", description="Does it."))
        assert text == "---\nname: a-b\ndescription: Does it.\n---\n"

    def test_the_body_is_normalised_and_stripped_of_its_outer_line_ends(self) -> None:
        text = write_skill_markdown(
            create_skill_document(name="a-b", description="d", instructions="\r\n\r\nline one\r\nline two\r\r\n")
        )
        assert text.endswith("---\n\nline one\nline two\n")

    def test_a_body_of_only_line_ends_is_no_body(self) -> None:
        assert write_skill_markdown(create_skill_document(name="a-b", description="d", instructions="\n\n")).endswith("---\n")

    def test_the_body_keeps_its_leading_spaces(self) -> None:
        assert write_skill_markdown(create_skill_document(name="a-b", description="d", instructions="  x")).endswith("\n\n  x\n")

    def test_metadata_keys_are_in_utf16_code_unit_order(self) -> None:
        # U+1F600 is the pair D83D DE00 in UTF-16, which sorts before U+FF5E; by code point it would sort after it.
        document = create_skill_document(name="a-b", description="d", metadata={chr(0xFF5E): "1", EMOJI: "2", "Z": "3", "a": "4"})
        keys = [
            line.split(":", maxsplit=1)[0].strip() for line in write_skill_markdown(document).split("\n") if line.startswith("  ")
        ]
        assert keys == ["Z", "a", '"' + EMOJI + '"', '"' + chr(0xFF5E) + '"']

    def test_never_writes_the_extension_the_resources_or_the_unknown_keys(self) -> None:
        document = create_skill_document(
            name="a-b",
            description="d",
            extension=create_extension_fields(title="T", keywords=("k",)),
            unknown_keys=("version",),
        )
        text = write_skill_markdown(document)
        assert "version" not in text
        assert "title" not in text
        assert "keywords" not in text

    def test_text_that_needs_quotes_is_quoted_in_every_field(self) -> None:
        document = create_skill_document(
            name="a-b", description="Use: now", license="No", compatibility="1.0", allowed_tools="a # b"
        )
        assert write_skill_markdown(document) == (
            '---\nname: a-b\ndescription: "Use: now"\nlicense: "No"\ncompatibility: "1.0"\nallowed-tools: "a # b"\n---\n'
        )


class TestRoundTrips:
    @pytest.mark.parametrize(
        "document",
        [
            create_skill_document(name="a", description="b"),
            create_skill_document(
                name="a-b", description="Uses: colons, # hashes and \"quotes\" and 'ticks'.", instructions="Body."
            ),
            create_skill_document(name="a-b", description="Line one\nline two\ttabbed", instructions="x"),
            create_skill_document(name="a-b", description="yes", license="no", compatibility="null", allowed_tools="true"),
            create_skill_document(name="a-b", description="café " + EMOJI, instructions="## Goal\n\nText with " + EMOJI),
            create_skill_document(name="a-b", description="d", metadata={"k": "v: w", "other-key": "x", "a.b": "#1"}),
            create_skill_document(name="a-b", description="C:" + BS + "dir" + BS + "file"),
            create_skill_document(name="a-b", description="d", instructions="  indented\n\n\nspread\n\n    more"),
            create_skill_document(name="a-b", description="d" * 1024, compatibility="c" * 500),
            create_skill_document(name="a-b", description="d", instructions="---\nnot frontmatter\n---\n"),
            create_skill_document(
                name="a-b", description="ctl " + chr(1) + chr(0x7F) + chr(0x85) + LINE_SEPARATOR + PARAGRAPH_SEPARATOR + "x"
            ),
        ],
    )
    def test_a_document_written_and_read_again_is_the_same_document(self, document: SkillDocument) -> None:
        back = parsed(write_skill_markdown(document))
        assert back.name == document.name
        assert back.description == document.description
        assert back.license == document.license
        assert back.compatibility == document.compatibility
        assert dict(back.metadata) == dict(document.metadata)
        assert back.allowed_tools == document.allowed_tools
        assert back.instructions == document.instructions.strip("\n").rstrip()
        assert back.unknown_keys == ()

    def test_what_is_written_is_written_the_same_after_one_more_round(self) -> None:
        document = create_skill_document(
            name="a-b",
            description="Use: x # y",
            metadata={"b": "1", "a": "2"},
            instructions="\n\nBody\n\n",
        )
        once = write_skill_markdown(document)
        assert write_skill_markdown(parsed(once)) == once

    def test_white_space_at_the_ends_of_a_value_does_not_survive_the_trim_of_the_reader(self) -> None:
        document = create_skill_document(name="a-b", description="  padded  ")
        assert parsed(write_skill_markdown(document)).description == "padded"


class TestWriteExtensionYaml:
    def test_fields_that_say_nothing_write_no_file(self) -> None:
        assert write_extension_yaml(create_extension_fields()) is None

    def test_unknown_keys_alone_say_nothing(self) -> None:
        assert write_extension_yaml(create_extension_fields(unknown_keys=("mystery",))) is None

    def test_the_default_priority_and_activation_say_nothing(self) -> None:
        assert write_extension_yaml(create_extension_fields(priority=50, activation="auto")) is None

    def test_a_title_alone(self) -> None:
        assert write_extension_yaml(create_extension_fields(title="Review")) == "title: Review\n"

    def test_a_priority_other_than_50_is_a_number_not_a_scalar(self) -> None:
        assert write_extension_yaml(create_extension_fields(priority=0)) == "priority: 0\n"
        assert write_extension_yaml(create_extension_fields(priority=100)) == "priority: 100\n"

    def test_an_activation_other_than_auto_is_written(self) -> None:
        assert write_extension_yaml(create_extension_fields(activation="manual")) == "activation: manual\n"

    def test_the_keywords_alone_open_the_trigger_rules(self) -> None:
        assert write_extension_yaml(create_extension_fields(keywords=("a",))) == "trigger_rules:\n  keywords:\n    - a\n"

    def test_the_file_types_alone_open_the_trigger_rules(self) -> None:
        assert write_extension_yaml(create_extension_fields(file_types=("pdf",))) == "trigger_rules:\n  file_types:\n    - pdf\n"

    def test_the_lists_are_written_in_the_order_of_the_format(self) -> None:
        fields = create_extension_fields(
            knowledge_sources=("k",),
            forbidden_tools=("f",),
            allowed_tools=("a",),
            preferred_tools=("p",),
            tags=("t",),
        )
        assert write_extension_yaml(fields) == (
            "tags:\n  - t\npreferred_tools:\n  - p\nallowed_tools:\n  - a\nforbidden_tools:\n  - f\nknowledge_sources:\n  - k\n"
        )

    def test_list_items_are_quoted_like_any_scalar(self) -> None:
        assert (
            write_extension_yaml(create_extension_fields(tags=("on", "a b", "x: y"))) == 'tags:\n  - "on"\n  - a b\n  - "x: y"\n'
        )
