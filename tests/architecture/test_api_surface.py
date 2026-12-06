"""Each package exports every TypeScript name under its Python name (PORTING.md section 3), or `tools/renames.toml` says why
not. Added for the port: `tools/api_surface.py` run as a test. It needs the TypeScript SDK checked out next to this repository
(`../fadenstack-sdk-typescript`) and is skipped where it is not.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TYPESCRIPT = ROOT.parent / "fadenstack-sdk-typescript" / "packages"

sys.path.insert(0, str(ROOT / "tools"))
import api_surface  # noqa: E402  (a script of this repository, not a package)


@pytest.mark.parametrize(
    ("package", "module"),
    [
        ("client", "fadenstack.client"),
        ("agents", "fadenstack.agents"),
        ("testing", "fadenstack.testing"),
        ("skills", "fadenstack.skills"),
        ("mcp", "fadenstack.mcp"),
        ("provenance", "fadenstack.provenance"),
    ],
)
def test_every_typescript_name_has_its_python_name(package: str, module: str) -> None:
    index = TYPESCRIPT / package / "src" / "index.ts"
    if not index.is_file():
        pytest.skip("the TypeScript SDK is not checked out next to this repository")

    missing, not_yet, _extras, matched = api_surface.compare(
        index, module, api_surface.load_renames(ROOT / "tools" / "renames.toml")
    )

    assert missing == []
    assert not_yet == []
    assert matched > 0
