"""Added for the port: explicit host-command input as strict JSON, directly. TypeScript tests it through a whole agent
(`test/commands.test.ts`, which needs `setup()` from `test/helpers.ts`, not ported yet): the text is sorted, compact and
refuses anything that is not a JSON value, so what the person reviewed is what runs. The number cases are JavaScript's
`String(number)`."""

import hashlib
import math

import pytest

from fadenstack.agents.commands import command_json, command_schema_hash


def test_scalars() -> None:
    assert command_json(None) == "null"
    assert command_json(True) == "true"
    assert command_json(False) == "false"
    assert command_json('a"b\\c\nd') == '"a\\"b\\\\c\\nd"'
    assert command_json("caf" + chr(0xE9)) == '"caf' + chr(0xE9) + '"'  # not escaped


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0, "0"),
        (-0.0, "0"),
        (1, "1"),
        (1.0, "1"),
        (-2.5, "-2.5"),
        (0.1, "0.1"),
        (100.0, "100"),
        (123.456, "123.456"),
        (0.000001, "0.000001"),
        (1e-7, "1e-7"),
        (1.5e-7, "1.5e-7"),
        (1e16, "10000000000000000"),
        (1e20, "100000000000000000000"),
        (1e21, "1e+21"),
        (1.5e300, "1.5e+300"),
        (2**53, "9007199254740992"),
        (10**21, "1e+21"),
        (-(10**21), "-1e+21"),
    ],
)
def test_numbers_are_written_as_javascript_writes_them(value: float, text: str) -> None:
    assert command_json(value) == text


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_a_number_that_is_not_finite_is_refused(value: float) -> None:
    with pytest.raises(TypeError, match="only JSON values"):
        command_json(value)


def test_lists_keep_their_order_and_objects_are_sorted_by_key_at_every_depth() -> None:
    assert command_json([3, "a", None, [True]]) == '[3,"a",null,[true]]'
    assert command_json((1, 2)) == "[1,2]"
    assert command_json({"b": 1, "a": {"d": 1, "c": [{"z": 1, "y": 2}]}}) == '{"a":{"c":[{"y":2,"z":1}],"d":1},"b":1}'
    assert command_json({}) == "{}"
    assert command_json([]) == "[]"


def test_the_same_input_in_another_key_order_gives_the_same_text() -> None:
    assert command_json({"x": 1, "y": [1, {"b": 1, "a": 2}]}) == command_json({"y": [1, {"a": 2, "b": 1}], "x": 1})


def test_keys_are_sorted_by_utf16_code_unit_as_javascript_sorts_them() -> None:
    low, high = chr(0xFFFF), chr(0x10000)
    # U+10000 is the surrogate pair D800 DC00 in UTF-16, which sorts before U+FFFF.
    assert command_json({low: 1, high: 2}) == "{" + f'"{high}":2,"{low}":1' + "}"


@pytest.mark.parametrize("value", [object(), {1, 2}, b"x", {1: "a"}, {"a": object()}, [object()], {"a": [float("nan")]}, 1 + 2j])
def test_anything_that_is_not_a_json_value_is_refused(value: object) -> None:
    with pytest.raises(TypeError, match=r"Command arguments must contain only JSON values\."):
        command_json(value)


async def test_the_schema_hash_is_the_sha256_of_the_json_text_in_lower_case_hex() -> None:
    assert await command_schema_hash({}) == "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"
    schema = {"type": "object", "properties": {"b": {"type": "string"}, "a": {"type": "integer"}}}
    expected = hashlib.sha256(b'{"properties":{"a":{"type":"integer"},"b":{"type":"string"}},"type":"object"}').hexdigest()
    assert await command_schema_hash(schema) == expected
    assert await command_schema_hash({"a": 1, "b": 2}) == await command_schema_hash({"b": 2, "a": 1})


async def test_the_schema_hash_is_over_the_utf8_bytes() -> None:
    expected = hashlib.sha256(('{"d":"caf' + chr(0xE9) + '"}').encode("utf-8")).hexdigest()
    assert await command_schema_hash({"d": "caf" + chr(0xE9)}) == expected


async def test_a_schema_that_is_not_json_is_refused() -> None:
    with pytest.raises(TypeError):
        await command_schema_hash({"a": object()})
