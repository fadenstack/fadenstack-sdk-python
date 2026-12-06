"""Explicit host-command input is strict JSON, copied before review and never retargeted after it. TypeScript:
`@fadenstack/agents` `commands.ts`. .NET: `Fadenstack.Agents/HostCommands.cs`."""

from __future__ import annotations

import hashlib
import json
import math
from decimal import Decimal
from typing import cast

__all__ = ["command_json", "command_schema_hash"]


def _js_number(value: int | float) -> str:
    """A number as JavaScript writes it (`String(1.0)` is `1`, `String(1e21)` is `1e+21`)."""
    if isinstance(value, int):
        if abs(value) < 10**21:
            return str(value)
        value = float(value)
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    parts = Decimal(repr(abs(value))).as_tuple()
    all_digits = "".join(str(d) for d in parts.digits)
    digits = all_digits.rstrip("0") or "0"
    n = len(all_digits) + int(parts.exponent)  # value = 0.DIGITS x 10^n
    k = len(digits)
    if k <= n <= 21:
        return sign + digits + "0" * (n - k)
    if 0 < n <= 21:
        return f"{sign}{digits[:n]}.{digits[n:]}"
    if -6 < n <= 0:
        return f"{sign}0.{'0' * -n}{digits}"
    e = n - 1
    exp = f"e{'+' if e >= 0 else '-'}{abs(e)}"
    return f"{sign}{digits}{exp}" if k == 1 else f"{sign}{digits[0]}.{digits[1:]}{exp}"


def command_json(value: object) -> str:
    """Explicit host-command input as strict JSON text: object keys sorted (by UTF-16 code unit, as JavaScript sorts them),
    compact, only JSON values (None, booleans, strings, finite numbers, lists and dicts). Raises `TypeError` for anything else.
    TypeScript: `commandJson`."""
    if value is None or isinstance(value, (bool, str)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise TypeError("Command arguments must contain only JSON values.")
        return _js_number(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(command_json(item) for item in cast("list[object] | tuple[object, ...]", value)) + "]"
    if isinstance(value, dict):
        members = cast("dict[object, object]", value)
        if not all(isinstance(key, str) for key in members):
            raise TypeError("Command arguments must contain only JSON values.")
        keys = sorted(cast("list[str]", list(members)), key=lambda key: key.encode("utf-16-be", "surrogatepass"))
        return "{" + ",".join(f"{json.dumps(key, ensure_ascii=False)}:{command_json(members[key])}" for key in keys) + "}"
    raise TypeError("Command arguments must contain only JSON values.")


async def command_schema_hash(schema: object) -> str:
    """The SHA-256 (lower-case hex) of the schema's `command_json` text, as UTF-8. TypeScript: `commandSchemaHash`."""
    return hashlib.sha256(command_json(schema).encode("utf-8")).hexdigest()
