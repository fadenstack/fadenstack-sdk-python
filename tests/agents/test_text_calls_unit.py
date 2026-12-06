"""A tool call a model wrote as text: how `text_call` tells, and the note a round is asked again with. Added for the port. The
table of the first group is TypeScript's (`test/session.test.ts`, "recognises ... as a call written as text"); the note is the
text of its session test.
"""

from __future__ import annotations

import pytest

from fadenstack.agents.text_calls import text_call, text_call_note
from fadenstack.client.chat.types import JsonSchema, ToolDefinition


def tool(name: str, properties: list[str], required: list[str] | None = None) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        parameters=JsonSchema(type="object", properties={p: JsonSchema(type="string") for p in properties}, required=required),
    )


TOOLS = [
    tool("read_page", ["page"], ["page"]),
    tool("delete_page", ["page"], ["page"]),
    tool("add_comment", ["page", "text"], ["page", "text"]),
]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"page":7}', ""),  # two tools fit: whose is unsure
        ('{"page":7,"text":"ok"}', "add_comment"),
        ('{"name":"add_comment","arguments":{"page":1,"text":"x"}}', "add_comment"),
        ('{"text":"ok"}', None),
        ('{"page":7,"colour":"red"}', None),
        ("{}", None),
        ('The page is {"page":7}', None),
        ('[{"page":7}]', None),
        ('{"page":7', None),
    ],
)
def test_recognises_a_call_written_as_text_by_the_offered_tools_parameters(text: str, expected: str | None) -> None:
    assert text_call(text, TOOLS) == expected


def test_the_note_names_the_tool_or_says_a_tool() -> None:
    assert text_call_note("find_files") == (
        "[Note from the app, not from the person: your last reply was the arguments for find_files written as text, not a call. "
        "To use the tool, call it; to answer, write your answer for the person.]"
    )
    assert text_call_note("") == (
        "[Note from the app, not from the person: your last reply was the arguments for a tool written as text, not a call. "
        "To use the tool, call it; to answer, write your answer for the person.]"
    )


@pytest.mark.parametrize("tools", [None, []])
def test_no_offered_tool_is_no_call(tools: list[ToolDefinition] | None) -> None:
    assert text_call('{"page":7}', tools) is None


@pytest.mark.parametrize("text", ["", "{", "}", "x", " ", "{ ", "null", "7", '"{}"'])
def test_text_that_is_not_an_object_is_no_call(text: str) -> None:
    assert text_call(text, TOOLS) is None


def test_the_text_is_trimmed_as_javascript_trims_it() -> None:
    assert text_call("\n  " + '{"page":7,"text":"ok"}' + chr(0xA0) + chr(0xFEFF), TOOLS) == "add_comment"


def test_keys_must_all_be_parameters_and_all_required_ones_must_be_there() -> None:
    only = [tool("t", ["a", "b"], ["a"])]
    assert text_call('{"a":1}', only) == "t"
    assert text_call('{"a":1,"b":2}', only) == "t"
    assert text_call('{"b":2}', only) is None  # a required one is missing
    assert text_call('{"a":1,"c":3}', only) is None  # a key that is no parameter
    optional = [tool("t", ["a", "b"])]
    assert text_call('{"b":2}', optional) == "t"  # nothing is required


def test_a_tool_without_a_schema_or_without_properties_never_fits() -> None:
    bare = [ToolDefinition(name="bare"), ToolDefinition(name="empty", parameters=JsonSchema(type="object"))]
    assert text_call('{"page":7}', bare) is None


def test_a_call_envelope_names_an_offered_tool() -> None:
    envelope = '{"name":"read_page","arguments":{"page":1}}'
    assert text_call(envelope, TOOLS) == "read_page"
    assert text_call('{"name":"read_page","parameters":{"page":1}}', TOOLS) == "read_page"
    assert text_call('{"name":"read_page","arguments":"{\\"page\\":1}"}', TOOLS) == "read_page"  # arguments as text
    assert text_call('{"name":"read_page","arguments":null,"parameters":{"page":1}}', TOOLS) == "read_page"


def test_an_envelope_for_a_tool_that_is_not_offered_or_with_bad_arguments_falls_back_to_the_keys() -> None:
    assert text_call('{"name":"unknown","arguments":{"page":1}}', TOOLS) is None
    assert text_call('{"name":"read_page","arguments":[1]}', TOOLS) is None
    assert text_call('{"name":"read_page","arguments":7}', TOOLS) is None
    assert text_call('{"name":7,"arguments":{}}', TOOLS) is None
    # Its keys fit no tool's parameters either, but a tool that has "name" and "arguments" as parameters is matched by them.
    lookup = [tool("lookup", ["name", "arguments"], ["name"])]
    assert text_call('{"name":"unknown","arguments":{"page":1}}', lookup) == "lookup"


def test_json_constants_that_json_does_not_have_are_no_call() -> None:
    assert text_call('{"page":NaN}', TOOLS) is None
    assert text_call('{"page":Infinity}', TOOLS) is None


def test_two_tools_that_both_fit_give_the_empty_name_and_one_that_fits_alone_gives_its_name() -> None:
    assert text_call('{"page":7}', TOOLS[:2]) == ""
    assert text_call('{"page":7}', [TOOLS[0]]) == "read_page"
    assert text_call('{"page":7}', [TOOLS[2], TOOLS[0]]) == "read_page"
