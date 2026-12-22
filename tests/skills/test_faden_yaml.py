"""The reader of `faden.yaml` (untrusted input) keeps the limits of core's `safe_yaml.py`: 32 KiB, 8 levels, no anchors, aliases
or tags, and reads plain scalars as PyYAML's safe loader does. The tables are the .NET `FadenYamlTests`, which were checked
against PyYAML's `safe_load`.

TypeScript: `packages/skills/test/fadenYaml.test.ts`.

Not portable: the second half of "holds a key such as __proto__ as a key and nothing else" checks that JavaScript's
`Object.prototype` is not touched by a key of that name. A Python dict has no prototype; only the first half (the keys are read
as keys) is ported.
"""

from __future__ import annotations

import time

import pytest

from fadenstack.skills import MAX_YAML_BYTES, FadenYamlError, YamlValue, parse_faden_yaml


def show(value: YamlValue) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return f'"{value}"'
    if isinstance(value, list):
        return "[" + ",".join(show(v) for v in value) + "]"
    return "{" + ",".join(f"{k}:{show(v)}" for k, v in value.items()) + "}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", "null"),
        ("# only a comment\n", "null"),
        ("a: 1", "{a:1}"),
        ("---\na: 1\n", "{a:1}"),
        ("title: Slide design\npriority: 60\n", '{title:"Slide design",priority:60}'),
        ("tags: [powerpoint, presentations, design]", '{tags:["powerpoint","presentations","design"]}'),
        ("tags:\n  - one\n  - two\n", '{tags:["one","two"]}'),
        ("tags:\n- one\n- two\nnext: 1\n", '{tags:["one","two"],next:1}'),
        ("a:\n  b:\n    c: x\n  d: y\n", '{a:{b:{c:"x"},d:"y"}}'),
        ("list:\n  - name: a\n    n: 1\n  - name: b\n", '{list:[{name:"a",n:1},{name:"b"}]}'),
        ("a: 'it''s'\nb: \"tab\\there\"\n", '{a:"it\'s",b:"tab\there"}'),
        ('a: x # a comment\nb: "has # inside"\n', '{a:"x",b:"has # inside"}'),
        ("a: don't stop\n", '{a:"don\'t stop"}'),
        ("url: http://x.y/z\n", '{url:"http://x.y/z"}'),
        ("a: {x: 1, y: [2, 3]}\n", "{a:{x:1,y:[2,3]}}"),
        ("a: [one,\n  two]\n", '{a:["one","two"]}'),
        ("a: ~\nb: null\nc:\nd: Null\n", "{a:null,b:null,c:null,d:null}"),
        ("a: true\nb: False\nc: yes\nd: No\ne: on\nf: OFF\n", "{a:true,b:false,c:true,d:false,e:true,f:false}"),
        (
            'a: 12\nb: -3\nc: +4\nd: 0x1F\ne: 010\nf: 1_000\ng: 09\nh: 1.5\ni: "12"\n',
            '{a:12,b:-3,c:4,d:31,e:8,f:1000,g:"09",h:"1.5",i:"12"}',
        ),
        ("a: 1\na: 2\n", "{a:2}"),
        ('"quoted key": 1\n', "{quoted key:1}"),
        ("a: x\r\nb: y\r\n", '{a:"x",b:"y"}'),
    ],
)
def test_reads(text: str, expected: str) -> None:
    assert show(parse_faden_yaml(text)) == expected


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("a: &x [1]\nb: *x\n", "anchors"),
        ("a: &x 1\n", "anchors"),
        ("b: *x\n", "aliases"),
        ("a: !!python/object:os.system x\n", "tags"),
        ("a: !tag x\n", "tags"),
        ("a: |\n  text\n", "block scalars"),
        ("a: >\n  text\n", "block scalars"),
        ("a: 1\n---\nb: 2\n", "more than one document"),
        ("a: 1\n...\n", "more than one document"),
        ("a:\n\tb: 1\n", "tab"),
        ("a: [1, 2\n", "bracket"),
        ('a: "open\n', "quoted"),
        ('a: "x" y\n', "quoted"),
        ("a: b: c\n", "map"),
        ("? complex\n: 1\n", "complex keys"),
        ("a: 1\n b: 2\n", "laid out"),
        ("a: 1\nb\n", "laid out"),
        ("a: x\u200by\n", "invisible"),
        ("a: x\u202ey\n", "invisible"),
        ("a: x\u0007y\n", "invisible"),
        ('a: "x\\u0007y"\n', "invisible"),
        ("a: x\U000e0100y\n", "invisible"),
        ("a: x\u061cy\n", "invisible"),
        ("a: x\U000e0041y\n", "invisible"),
        ("a: \u2764\ufe0f\ufe0f\n", "invisible"),
        ("a: \ufe0f\n", "invisible"),
        ('a: "\\q"\n', "escape"),
    ],
)
def test_is_refused(text: str, why: str) -> None:
    with pytest.raises(FadenYamlError) as raised:
        parse_faden_yaml(text)
    assert why.lower() in str(raised.value).lower()


def test_refuses_text_over_32_kib_and_reads_text_at_the_limit() -> None:
    at_limit = f"a: {'x' * (MAX_YAML_BYTES - 4)}\n"
    assert len(at_limit.encode("utf-8")) == MAX_YAML_BYTES
    assert isinstance(parse_faden_yaml(at_limit), dict)
    over = f"a: {'x' * MAX_YAML_BYTES}\n"
    with pytest.raises(FadenYamlError, match="32 KiB"):
        parse_faden_yaml(over)
    # bytes, not characters: 3-byte characters
    wide = "a: " + "\u20ac" * (MAX_YAML_BYTES // 3 + 1) + "\n"
    with pytest.raises(FadenYamlError):
        parse_faden_yaml(wide)


def _nest(maps: int) -> str:
    return "".join(" " * (2 * i) + "k:" + (" v\n" if i == maps - 1 else "\n") for i in range(maps))


def test_counts_every_node_as_a_level_and_stops_after_eight() -> None:
    # PyYAML's loader counts maps, lists and scalars alike: a map of a map of ... with a scalar at the bottom.
    assert parse_faden_yaml(_nest(7)) is not None  # 7 maps and the scalar: 8 levels
    with pytest.raises(FadenYamlError, match="8 levels"):
        parse_faden_yaml(_nest(8))
    assert parse_faden_yaml(f"a: {'[' * 6}{']' * 6}\n") is not None  # map + 6 lists: 7, the empty innermost is a list
    assert parse_faden_yaml(f"a: {'[' * 7}{']' * 7}\n") is not None  # PyYAML reads this too
    with pytest.raises(FadenYamlError):
        parse_faden_yaml(f"a: {'[' * 8}{']' * 8}\n")
    with pytest.raises(FadenYamlError):
        parse_faden_yaml(f"a: {'[' * 200}{']' * 200}\n")
    with pytest.raises(FadenYamlError):
        parse_faden_yaml("".join(f"{' ' * (2 * i)}- \n" for i in range(200)))


def test_is_bounded_by_its_size_because_nothing_can_be_referenced() -> None:
    # The "billion laughs" shape needs aliases; without them the biggest list a 32 KiB file makes is its own size.
    many = f"a: [{','.join(['x'] * 10000)}]\n"
    parsed = parse_faden_yaml(many)
    assert isinstance(parsed, dict)
    listed = parsed["a"]
    assert isinstance(listed, list)
    assert len(listed) == 10000


def test_reads_a_flow_value_over_many_lines_once_not_once_per_line() -> None:
    lines = (MAX_YAML_BYTES - 16) // 3
    unclosed = "k: [\n" + "a,\n" * lines
    started = time.perf_counter()
    with pytest.raises(FadenYamlError, match="A bracket in the YAML is not closed"):
        parse_faden_yaml(unclosed)
    parsed = parse_faden_yaml(f"{unclosed}]\nnext: 1\n")
    assert time.perf_counter() - started < 2  # quadratic before: over two minutes each
    assert isinstance(parsed, dict)
    listed = parsed["k"]
    assert isinstance(listed, list)
    assert len(listed) == lines


def test_joins_the_lines_of_a_flow_value_with_a_space_and_goes_on_after_its_closing_line() -> None:
    parsed = parse_faden_yaml("k: [a\n  b, 'c\n  d', {x:\n  1}]\nnext: [1,\n 2]\nlast: 3\n")
    assert show(parsed) == '{k:["a b","c d",{x:1}],next:[1,2],last:3}'
    with pytest.raises(FadenYamlError, match="A flow value in the YAML is followed by more text"):
        parse_faden_yaml("k: [a,\n  b] c\n")


def test_holds_a_key_such_as_proto_as_a_key_and_nothing_else() -> None:
    parsed = parse_faden_yaml("__proto__: 1\nconstructor: 2\n")
    assert isinstance(parsed, dict)
    assert list(parsed.keys()) == ["__proto__", "constructor"]


def test_reads_an_integer_as_dotnets_long_does_64_bits_else_text() -> None:
    parsed = parse_faden_yaml(
        "a: 9223372036854775807\nb: 9223372036854775808\nc: -9223372036854775807\nd: 0xFFFFFFFFFFFFFFFF\ne: 0x1ffffffffffffffff\n"
    )
    assert isinstance(parsed, dict)
    assert parsed["a"] == 9223372036854775807
    assert parsed["b"] == "9223372036854775808"
    assert parsed["c"] == -9223372036854775807
    assert parsed["d"] == -1
    assert parsed["e"] == "0x1ffffffffffffffff"


def test_keeps_an_emojis_presentation_selector_after_the_emoji() -> None:
    parsed = parse_faden_yaml("a: \u2764\ufe0f ok\nb: \u263a\ufe0e\n")
    assert show(parsed) == '{a:"\u2764\ufe0f ok",b:"\u263a\ufe0e"}'
