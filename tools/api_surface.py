"""Compares a TypeScript package's public names with the Python package's, by the naming rules of PORTING.md §3.

    uv run python tools/api_surface.py ../fadenstack-sdk-typescript/packages/client/src/index.ts fadenstack.client

A TypeScript name counts as present when the Python package exports the same name, its `snake_case` or `UPPER_SNAKE`
form, or the name `tools/renames.toml` gives it (with the reason). Exit code 1 when a TypeScript name has no Python
counterpart and is not listed as "not yet" in `tools/renames.toml`. Standard library only (Python 3.11+).
"""

from __future__ import annotations

import argparse
import importlib
import re
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
_EXPORT_LIST = re.compile(r"export\s+(?:type\s+)?\{([^}]*)\}\s*(?:from\s*\"([^\"]+)\")?", re.DOTALL)
_EXPORT_STAR = re.compile(r"export\s+\*\s+from\s+\"([^\"]+)\"")
_EXPORT_DECL = re.compile(
    r"^export\s+(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?(?:const|let|function\*?|class|interface|type|enum)\s+([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    return re.sub(r"(?m)//.*$", "", text)


def typescript_exports(index: Path, seen: set[Path] | None = None) -> set[str]:
    """The names a TypeScript module exports, following `export * from` into the package's own files."""
    seen = seen if seen is not None else set()
    if index in seen or not index.is_file():
        return set()
    seen.add(index)
    text = _strip_comments(index.read_text(encoding="utf-8"))
    names: set[str] = set()
    for body, _source in _EXPORT_LIST.findall(text):
        for item in body.split(","):
            item = item.strip()
            if not item:
                continue
            item = re.sub(r"^type\s+", "", item)
            names.add(item.split(" as ")[-1].strip())
    for source in _EXPORT_STAR.findall(text):
        if source.startswith("."):
            target = (index.parent / source).with_suffix(".ts")
            if source.endswith(".js"):
                target = (index.parent / source[:-3]).with_suffix(".ts")
            names |= typescript_exports(target, seen)
    names.update(_EXPORT_DECL.findall(text))
    return {n for n in names if n and n != "default"}


def snake(name: str) -> str:
    """`retryAfterMs` -> `retry_after_ms`; `SSE_GATEWAY_LIMITS` stays; `parseJSON` -> `parse_json`."""
    if name.isupper() or "_" in name and name.upper() == name:
        return name
    step = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    step = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", step)
    return step.lower()


def candidates(name: str) -> list[str]:
    return [name, snake(name), snake(name).upper()]


def load_renames(path: Path) -> dict[str, dict[str, str]]:
    if not path.is_file():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return {str(k): dict(v) for k, v in data.get("rename", {}).items()}


def compare(index: Path, module: str, renames: dict[str, dict[str, str]]) -> tuple[list[str], list[str], list[str], int]:
    """(missing in Python, listed as not yet, Python-only names, matched count)."""
    ts_names = typescript_exports(index)
    package = importlib.import_module(module)
    py_names = set(getattr(package, "__all__", [n for n in dir(package) if not n.startswith("_")]))
    used: set[str] = set()
    missing: list[str] = []
    not_yet: list[str] = []
    matched = 0
    for name in sorted(ts_names):
        rule = renames.get(f"{module}:{name}") or renames.get(name)
        if rule is not None:
            target = rule.get("python", "")
            if target in ("", "-"):
                if rule.get("status") == "not yet":
                    not_yet.append(f"{name} ({rule.get('reason', '')})")
                else:
                    matched += 1  # no Python counterpart by design; the reason is in renames.toml
                continue
            if target in py_names:
                used.add(target)
                matched += 1
                continue
            missing.append(f"{name} -> {target} (renamed, but not exported)")
            continue
        hit = next((c for c in candidates(name) if c in py_names), None)
        if hit is None:
            missing.append(name)
        else:
            used.add(hit)
            matched += 1
    extras = sorted(py_names - used)
    return missing, not_yet, extras, matched


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("index", type=Path, help="the TypeScript package's src/index.ts")
    parser.add_argument("module", help="the Python package, e.g. fadenstack.client")
    parser.add_argument("--renames", type=Path, default=HERE / "renames.toml")
    parser.add_argument("--show-extras", action="store_true", help="also list Python names TypeScript has no export for")
    args = parser.parse_args(argv)
    missing, not_yet, extras, matched = compare(args.index, args.module, load_renames(args.renames))
    print(f"{args.module}: {matched} TypeScript names matched, {len(missing)} missing, {len(not_yet)} not yet, "
          f"{len(extras)} Python-only")
    for name in missing:
        print(f"  missing: {name}")
    for name in not_yet:
        print(f"  not yet: {name}")
    if args.show_extras:
        for name in extras:
            print(f"  python only: {name}")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
