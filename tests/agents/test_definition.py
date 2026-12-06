"""The agent definition an app ships, read in place of the server's profile. Port of the .NET AgentDefinitionTests. TypeScript:
`test/definition.test.ts`.

Adaptations: TypeScript throws a `TypeError` for every bad input; PORTING.md section 5 makes a bad value (text that is not
JSON, not an object, or without a valid slug) a `ValueError`, and keeps `TypeError` for an argument of the wrong kind (a list
or None where an object belongs), so the cases that pass text expect `ValueError`. The `__proto__` case checks that the key is
only a field. `definition.json` is a mapping and `definition.ui` too, so `toHaveProperty` becomes `in`; the property
`modelAlias` the TypeScript test looks for is a field no Python definition has.
"""

import json
from pathlib import Path
from typing import Any, cast

import pytest

from fadenstack.agents.definition import AgentDefinition, LocalMode
from fadenstack.client import ToolContractEntry, parse_tool_class
from fadenstack.client.grants import GrantTargetType
from fadenstack.client.tools.tool_modes import ToolClass

TEMPLATES = ["word-assistant", "excel-assistant", "powerpoint-assistant", "outlook-assistant", "browser-assistant"]


def template(name: str) -> str:
    """Core's templates (release/0.7.1): the apps' own `contracts/*.json`, with `local_skills_mode` added (copied from the .NET
    tests)."""
    return (Path(__file__).parent / "fixtures" / "definitions" / f"{name}.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("name", TEMPLATES)
def test_reads_a_template_with_its_contract_and_instructions(name: str) -> None:
    text = template(name)
    raw = json.loads(text)

    definition = AgentDefinition.from_json(text)

    assert definition.slug == name
    assert definition.name == raw["name"]
    assert definition.instructions == raw["version"]["instructions"]
    assert len(definition.host_tool_contract) == len(raw["version"]["host_tool_contract"])
    for entry in definition.host_tool_contract:
        assert parse_tool_class(entry.risk) != ToolClass.UNKNOWN
    assert definition.local_mcp_mode == "disable"
    assert definition.local_skills_mode == "disable"
    assert definition.ui is not None
    assert "greeting" in definition.ui


def test_reads_an_object_as_it_reads_the_text_and_keeps_a_copy() -> None:
    source: dict[str, Any] = {"slug": "a", "version": {"instructions": "Hi"}}
    definition = AgentDefinition.from_json(source)
    source["version"]["instructions"] = "changed"
    assert definition.instructions == "Hi"
    assert json.loads(definition.to_json()) == {"slug": "a", "version": {"instructions": "Hi"}}


def test_keeps_the_browser_template_s_server_tools() -> None:
    assert definition_of("browser-assistant").server_tools is not None
    assert "current_time" in cast("tuple[str, ...]", definition_of("browser-assistant").server_tools)


def definition_of(name: str) -> AgentDefinition:
    return AgentDefinition.from_json(template(name))


def test_reads_an_unknown_or_missing_risk_as_unclassified_and_never_raises() -> None:
    definition = AgentDefinition.from_json(
        """{"slug":"a","version":{"host_tool_contract":[
      {"name":"wipe","risk":"catastrophic"},
      {"name":"peek"},
      {"name":"note","risk":"  Write "},
      {"risk":"read"},
      {"name":"","risk":"read"},
      "junk",
      {"name":7,"risk":"read"}
    ]}}"""
    )

    assert [e.name for e in definition.host_tool_contract] == ["wipe", "peek", "note"]
    assert [parse_tool_class(e.risk) for e in definition.host_tool_contract] == [
        ToolClass.UNKNOWN,
        ToolClass.UNKNOWN,
        ToolClass.WRITE,
    ]


def test_keeps_a_contract_entry_s_other_fields_and_leaves_out_a_target_mapping_it_cannot_read() -> None:
    definition = AgentDefinition.from_json(
        {
            "slug": "a",
            "version": {
                "host_tool_contract": [
                    {
                        "name": "open",
                        "risk": "read",
                        "schema_sha256": "ab",
                        "approval": "always",
                        "target_type": "document",
                        "target_argument": "/path",
                    },
                    {"name": "bad", "risk": "read", "target_type": "document", "target_argument": "path"},
                ]
            },
        }
    )

    assert definition.host_tool_contract == (
        ToolContractEntry(
            name="open",
            risk="read",
            schema_sha256="ab",
            approval="always",
            target_type=GrantTargetType.DOCUMENT,
            target_argument="/path",
        ),
        ToolContractEntry(name="bad", risk="read"),
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ('"allow"', "allow"),
        ('"ALLOW"', "allow"),
        ('" allow "', "allow"),
        ('"disable"', "disable"),
        ('"developer"', "disable"),
        ("1", "disable"),
        ("null", "disable"),
        ("true", "disable"),
    ],
)
def test_reads_the_mode(value: str, expected: str) -> None:
    definition = AgentDefinition.from_json(f'{{"slug":"a","version":{{"local_mcp_mode":{value},"local_skills_mode":{value}}}}}')
    assert definition.local_mcp_mode == expected
    assert definition.local_skills_mode == expected


def test_reads_a_definition_without_the_skills_mode_as_the_apps_ship_it_as_disable() -> None:
    definition = AgentDefinition.from_json('{"slug":"a","version":{"local_mcp_mode":"allow"}}')
    assert definition.local_mcp_mode == "allow"
    assert definition.local_skills_mode == "disable"


def test_keeps_unknown_fields_writes_them_back_whole_and_ignores_model_alias() -> None:
    text = """{"slug":"helper","name":"Helper","future":{"x":1},"version":{"instructions":"Be brief.","model_alias":"big",
      "ui":{"greeting":"Hi","languages":{"de":{"greeting":"Hallo"}},"reasoning":{"default":"low"},"delegates":["word-assistant"]},
      "next_field":[1,2]}}"""

    definition = AgentDefinition.from_json(text)

    assert json.loads(definition.to_json()) == json.loads(text)
    assert definition.json["future"] == {"x": 1}
    assert definition.ui is not None
    assert cast("dict[str, Any]", definition.ui["languages"])["de"]["greeting"] == "Hallo"
    assert "reasoning" in definition.ui
    assert "delegates" in definition.ui
    assert definition.instructions == "Be brief."
    assert not hasattr(definition, "model_alias")


def test_stands_in_the_slug_for_a_name_and_nothing_for_the_rest() -> None:
    definition = AgentDefinition.from_json('{"slug":"bare"}')
    assert definition.name == "bare"
    assert definition.instructions == ""
    assert definition.host_tool_contract == ()
    assert definition.ui is None
    assert definition.server_tools is None


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        '"word-assistant"',
        "{}",
        '{"slug":""}',
        '{"slug":"Word"}',
        '{"slug":"-word"}',
        '{"slug":"word-"}',
        '{"slug":"../word"}',
        '{"slug":7}',
        "not json",
        "null",
        "7",
        '{"slug":"a\\n"}',
        '{"slug":"a b"}',
    ],
)
def test_refuses_the_text_no_valid_slug(text: str) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        AgentDefinition.from_json(text)


def test_takes_a_slug_of_64_characters_and_no_more() -> None:
    assert len(AgentDefinition.from_json({"slug": "a" * 64}).slug) == 64
    with pytest.raises(ValueError):  # noqa: PT011
        AgentDefinition.from_json({"slug": "a" * 65})


def test_refuses_what_is_no_object_as_an_object() -> None:
    with pytest.raises(TypeError):
        AgentDefinition.from_json(cast("Any", []))
    with pytest.raises(TypeError):
        AgentDefinition.from_json(cast("Any", None))


def test_keeps_a_proto_key_as_a_plain_field() -> None:
    definition = AgentDefinition.from_json('{"slug":"a","__proto__":{"polluted":true},"version":{"ui":{"__proto__":{"x":1}}}}')
    assert definition.json["__proto__"] == {"polluted": True}
    assert definition.slug == "a"
    assert definition.ui == {"__proto__": {"x": 1}}


# Added for the port.


def test_the_mode_is_a_local_mode_and_the_definition_is_frozen() -> None:
    definition = AgentDefinition.from_json('{"slug":"a","version":{"local_mcp_mode":"allow"}}')
    assert definition.local_mcp_mode is LocalMode.ALLOW
    assert definition.local_skills_mode is LocalMode.DISABLE
    with pytest.raises(AttributeError):
        definition.slug = "b"  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]


def test_a_name_and_a_description_are_kept_and_an_empty_name_stays_empty() -> None:
    named = AgentDefinition.from_json({"slug": "a", "name": "Name", "description": "About"})
    assert (named.name, named.description) == ("Name", "About")
    empty = AgentDefinition.from_json({"slug": "a", "name": ""})
    assert empty.name == ""
    wrong = AgentDefinition.from_json({"slug": "a", "name": 3, "description": 4})
    assert (wrong.name, wrong.description) == ("a", None)


def test_the_server_tools_keep_only_the_strings_and_a_non_list_is_none() -> None:
    assert AgentDefinition.from_json({"slug": "a", "version": {"server_tools": ["x", 1, None, "y"]}}).server_tools == ("x", "y")
    assert AgentDefinition.from_json({"slug": "a", "version": {"server_tools": "x"}}).server_tools is None
    assert AgentDefinition.from_json({"slug": "a", "version": {"server_tools": []}}).server_tools == ()


def test_a_version_that_is_no_object_reads_as_no_version() -> None:
    definition = AgentDefinition.from_json({"slug": "a", "version": ["x"]})
    assert definition.instructions == ""
    assert definition.ui is None
    assert definition.host_tool_contract == ()


def test_the_ui_is_a_copy_and_a_ui_that_is_no_object_is_none() -> None:
    source: dict[str, Any] = {"slug": "a", "version": {"ui": {"greeting": ["Hi"]}}}
    definition = AgentDefinition.from_json(source)
    source["version"]["ui"]["greeting"].append("changed")
    assert definition.ui == {"greeting": ["Hi"]}
    assert AgentDefinition.from_json({"slug": "a", "version": {"ui": [1]}}).ui is None


def test_text_that_holds_not_a_number_is_not_json() -> None:
    with pytest.raises(ValueError, match="not valid JSON"):
        AgentDefinition.from_json('{"slug":"a","x":NaN}')


def test_to_json_is_compact_and_keeps_non_ascii() -> None:
    assert AgentDefinition.from_json({"slug": "a", "name": "Café"}).to_json() == '{"slug":"a","name":"Café"}'
