"""An agent's definition as an app ships it (its `contracts/*.json`, core's templates). TypeScript: `@fadenstack/agents`
`definition.ts`. .NET: `Fadenstack.Agents/Definitions` (`AgentDefinition`).

Not the client's `AgentDefinition` (`fadenstack.client.resources.agent_setup`), which is the body `create_agent` sends.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, cast

from fadenstack.client import ToolContractEntry, to_agent_profile

__all__ = ["AgentDefinition", "LocalMode"]

Json = dict[str, object]

_SLUG_PATTERN: Final = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
"""The server's rule for a slug (core `SLUG_PATTERN`): lower case, digits and inner hyphens, 1 to 64. Used with `fullmatch`:
Python's `$` would also match before a final line break."""

_JS_WHITESPACE: Final = (
    "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)


class LocalMode(StrEnum):
    """`allow` or `disable` (anything else, or nothing, is `disable`). TypeScript: the string union `"allow" | "disable"`
    (same values)."""

    ALLOW = "allow"
    DISABLE = "disable"


def _is_object(value: object) -> bool:
    return isinstance(value, dict)


def _text(obj: Mapping[str, object] | None, key: str) -> str | None:
    value = obj.get(key) if obj is not None else None
    return value if isinstance(value, str) else None


def _no_constant(name: str) -> object:
    raise ValueError(f"{name} is not JSON.")


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentDefinition:
    """An agent's definition as an app ships it (its `contracts/*.json`, core's templates): the body the server's
    `POST /api/agents` takes. In standalone mode it stands in for the server's profile: the slug and name, the instructions,
    the host tool contract, the local MCP and skills modes and the greeting. `model_alias` is ignored; every other field is kept
    as it was (`json`), so a definition from a newer app reads and writes back whole.

    Fail closed: a tool whose `risk` is missing or unknown is unclassified, so it asks every time; a mode other than `allow` is
    `disable`. Reading never raises on such a value, only on a body that has no valid slug. Make one with `from_json`. .NET:
    `AgentDefinition`.
    """

    slug: str
    """The agent's slug: its data and sessions are kept under it."""
    name: str
    """The agent's name; its slug when the definition gives none."""
    description: str | None
    instructions: str
    """The agent's own instructions (`version.instructions`); empty when it has none."""
    host_tool_contract: tuple[ToolContractEntry, ...]
    """The host tools the agent may offer, each with its class (`risk`) as written: one that is missing or unknown counts as
    unclassified (`parse_tool_class` reads it as `unknown`), so the tool asks. An entry without a name is left out; a target
    mapping the SDK cannot read is left out of its entry, as in a server's profile. TypeScript: `hostToolContract`."""
    server_tools: tuple[str, ...] | None
    """The server's own tools the agent uses (`version.server_tools`); a server's only, so unused in standalone. TypeScript:
    `serverTools`."""
    local_mcp_mode: LocalMode
    """TypeScript: `localMcpMode`."""
    local_skills_mode: LocalMode
    """TypeScript: `localSkillsMode`."""
    ui: Mapping[str, object] | None
    """The greeting, suggestions, languages and the rest of `version.ui`, as written; None when it has none."""
    json: Mapping[str, object]
    """The whole definition as it was read, unknown fields included."""

    def to_json(self) -> str:
        """The definition as JSON text, as it was read (unknown fields included). TypeScript: `toJson`."""
        return _dumps(self.json)

    @staticmethod
    def from_json(source: str | Mapping[str, object]) -> AgentDefinition:
        """Reads a definition from JSON text or from an object (kept as a copy). Raises `ValueError` when the text is not JSON,
        is not a JSON object, or has no valid slug; `TypeError` when `source` is neither text nor a mapping. TypeScript: a
        `TypeError` for all of these; PORTING.md section 5 splits them. TypeScript: `fromJson`."""
        value: object = source
        if isinstance(source, str):
            try:
                value = json.loads(source, parse_constant=_no_constant)
            except ValueError as error:
                raise ValueError("The agent definition is not valid JSON.") from error
            if not _is_object(value):
                raise ValueError("The agent definition must be a JSON object.")
        elif not isinstance(source, Mapping):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("The agent definition must be a JSON object.")
        fields: Json = copy.deepcopy(dict(cast("Mapping[str, object]", value)))
        slug = _text(fields, "slug")
        if slug is None or _SLUG_PATTERN.fullmatch(slug) is None:
            raise ValueError(
                "The agent definition needs a slug: lower-case letters, digits and inner hyphens, at most 64 characters."
            )
        version_value = fields.get("version")
        version = cast("Json", version_value) if _is_object(version_value) else None
        servers = version.get("server_tools") if version is not None else None
        ui = version.get("ui") if version is not None else None
        return AgentDefinition(
            slug=slug,
            name=_name_or(fields, slug),
            description=_text(fields, "description"),
            instructions=_text(version, "instructions") or "",
            host_tool_contract=_contract_of(version),
            server_tools=tuple(item for item in cast("list[object]", servers) if isinstance(item, str))
            if isinstance(servers, list)
            else None,
            local_mcp_mode=_mode_of(version, "local_mcp_mode"),
            local_skills_mode=_mode_of(version, "local_skills_mode"),
            ui={key: copy.deepcopy(item) for key, item in cast("Json", ui).items()} if _is_object(ui) else None,
            json=fields,
        )


def _name_or(fields: Mapping[str, object], slug: str) -> str:
    """`text(json, "name") ?? slug`: an empty name stays empty."""
    name = _text(fields, "name")
    return slug if name is None else name


def _dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _contract_of(version: Mapping[str, object] | None) -> tuple[ToolContractEntry, ...]:
    contract = version.get("host_tool_contract") if version is not None else None
    if not isinstance(contract, list):
        return ()
    # An entry without a name names no tool. The rest is read as a server's profile reads it (risk kept as written: anything
    # `parse_tool_class` does not know is `unknown`, so the tool asks).
    named = [
        item for item in cast("list[object]", contract) if _is_object(item) and len(_text(cast("Json", item), "name") or "") > 0
    ]
    return tuple(to_agent_profile({"host_tool_contract": named}).host_tool_contract)


def _mode_of(version: Mapping[str, object] | None, key: str) -> LocalMode:
    text = _text(version, key)
    return LocalMode.ALLOW if text is not None and text.strip(_JS_WHITESPACE).lower() == "allow" else LocalMode.DISABLE
