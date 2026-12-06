"""The provenance contract's JSON Schemas, as this repository keeps a copy of them, and a small checker for the keywords the
contract uses. TypeScript: `test/jsonSchema.ts`."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast

CONTRACT_DIR = Path(__file__).resolve().parents[2] / "contracts" / "provenance" / "v1"
"""The contract's JSON Schemas, as this repository keeps a copy of them."""

Schema = dict[str, Any]


def contract_schema(name: str) -> Schema:
    """One schema of the copy, by its file name without `.schema.json` (`signed-record`)."""
    return cast("Schema", json.loads((CONTRACT_DIR / f"{name}.schema.json").read_text(encoding="utf-8")))


def contract_schema_names() -> list[str]:
    return sorted(p.name.removesuffix(".schema.json") for p in CONTRACT_DIR.iterdir() if p.name.endswith(".schema.json"))


def validate(schema: Schema, value: object, root: Schema | None = None, path: str = "$") -> list[str]:
    """What is wrong with `value` for `schema`: the keywords the contract uses (type, properties, required,
    additionalProperties, items, enum, const, pattern, anyOf, local $ref). Formats and defaults are not checked."""
    root = schema if root is None else root
    ref = schema.get("$ref")
    if ref is not None:
        name = str(ref).replace("#/$defs/", "", 1)
        target = root.get("$defs", {}).get(name)
        return validate(target, value, root, path) if target is not None else [f"{path}: unknown $ref {ref}"]
    any_of = schema.get("anyOf")
    if any_of is not None:
        fits = any(len(validate(option, value, root, path)) == 0 for option in any_of)
        return [] if fits else [f"{path}: fits none of anyOf"]
    problems: list[str] = []
    if "const" in schema and value != schema["const"]:
        problems.append(f"{path}: is not {json.dumps(schema['const'])}")
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path}: {json.dumps(value)} is not one of the enum")
    declared = schema.get("type")
    types: list[str] = (
        [] if declared is None else (cast("list[str]", declared) if isinstance(declared, list) else [str(declared)])
    )
    if types and not any(_is_type(value, t) for t in types):
        return [*problems, f"{path}: is not {' or '.join(types)}"]
    pattern = schema.get("pattern")
    if isinstance(value, str) and pattern is not None and re.search(pattern, value) is None:
        problems.append(f"{path}: does not match {pattern}")
    items = schema.get("items")
    if isinstance(value, list) and items is not None:
        for i, item in enumerate(cast("list[object]", value)):
            problems.extend(validate(items, item, root, f"{path}[{i}]"))
    if isinstance(value, dict):
        obj = cast("dict[str, object]", value)
        for key in schema.get("required", []):
            if key not in obj:
                problems.append(f"{path}: '{key}' is required")
        properties = schema.get("properties", {})
        for key, item in obj.items():
            if key in properties:
                problems.extend(validate(properties[key], item, root, f"{path}.{key}"))
            elif schema.get("additionalProperties") is False:
                problems.append(f"{path}: '{key}' is not allowed")
    return problems


def _is_type(value: object, kind: str) -> bool:
    if kind == "string":
        return isinstance(value, str)
    if kind == "integer":
        return not isinstance(value, bool) and (isinstance(value, int) or (isinstance(value, float) and value.is_integer()))
    if kind == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "array":
        return isinstance(value, list)
    if kind == "object":
        return isinstance(value, dict)
    if kind == "null":
        return value is None
    return True
