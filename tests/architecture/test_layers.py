"""References point down only (fadenstack-dev sdk/52 §4, the .NET SDK's `Fadenstack.Architecture.Tests` A1 and A4):
`client` uses nothing above it, `agents` uses `client`, a module uses `client` and `agents` but never another module, and
no part of the SDK imports the test fakes. Read from the source with `ast`, so a lazy import inside a function counts too.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "fadenstack"

# Each part and the parts it may import (besides itself and `fadenstack._version`).
ALLOWED: dict[str, set[str]] = {
    "secrets": set(),
    "client": {"secrets"},
    "agents": {"client", "secrets"},
    "mcp": {"client", "secrets", "agents"},
    "skills": {"client", "secrets", "agents"},
    "provenance": {"client", "secrets", "agents"},
    "maf": {"client", "secrets", "agents"},
    "testing": {"client", "secrets", "agents", "mcp", "skills", "provenance"},
}


def part_of(module: str) -> str | None:
    """`fadenstack.agents.session` -> `agents`; None for the package root and `_version`."""
    pieces = module.split(".")
    if pieces[0] != "fadenstack" or len(pieces) < 2 or pieces[1].startswith("_"):
        return None
    return pieces[1]


def imports_of(path: Path) -> set[str]:
    """Every `fadenstack.*` module the file imports, relative imports resolved."""
    package = ".".join(path.relative_to(SRC.parent).with_suffix("").parts)
    package = package.removesuffix(".__init__") if path.name == "__init__.py" else package.rsplit(".", 1)[0]
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")[: len(package.split(".")) - (node.level - 1)]
                found.add(".".join(base + ([node.module] if node.module else [])))
            elif node.module:
                found.add(node.module)
    return {name for name in found if name == "fadenstack" or name.startswith("fadenstack.")}


SOURCES = sorted(p for p in SRC.rglob("*.py") if part_of(".".join(p.relative_to(SRC.parent).with_suffix("").parts)))


def test_every_part_is_known() -> None:
    parts = {p.name for p in SRC.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))}
    assert parts <= set(ALLOWED), f"add the new part to ALLOWED: {sorted(parts - set(ALLOWED))}"


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.relative_to(SRC).as_posix())
def test_references_point_down_only(path: Path) -> None:
    own = part_of(".".join(path.relative_to(SRC.parent).with_suffix("").parts))
    assert own is not None
    wrong = sorted(
        name for name in imports_of(path) if (other := part_of(name)) is not None and other != own and other not in ALLOWED[own]
    )
    assert not wrong, f"{own} must not import {wrong}"
