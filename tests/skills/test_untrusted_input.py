"""Untrusted input to the skills module: a skill folder someone else put links into, a `faden.yaml` built to break the reader, a
damaged switches file and a resource named like the skill's own files. Added for the port (a review against TypeScript and
.NET); each case says what it holds to.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

from fadenstack.skills import FileSkillSwitches, FolderSkillStore, SkillDefinition, SkillRuleError
from fadenstack.skills.faden_yaml import parse_faden_yaml
from fadenstack.skills.skill_rules import SkillRecord

from .test_skill_folders import try_link, write_skill

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows thing")


def fields(record: SkillRecord | None) -> Mapping[str, object]:
    """What the folder store reads back: a mapping of the fields it found."""
    assert isinstance(record, Mapping)
    return record


def junction(link: Path, target: Path) -> None:
    import _winapi  # noqa: PLC0415  (Windows only)

    _winapi.CreateJunction(str(target), str(link))  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]


@windows_only
async def test_a_junction_inside_a_skill_is_never_followed_for_its_resources(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.txt").write_text("PRIVATE", encoding="utf-8")
    root = tmp_path / "skills"
    folder = write_skill(root, "a", **{"notes.md": "kept"})
    junction(folder / "ref", outside)

    record = fields(await FolderSkillStore(folder=root).get("a"))

    assert record.get("resources") == {"notes.md": "kept"}


@windows_only
async def test_a_junction_as_a_skill_folder_is_not_listed_and_its_removal_leaves_the_target(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    write_skill(root, "real")
    elsewhere = write_skill(tmp_path / "elsewhere", "inner")
    junction(root / "inner", elsewhere)
    store = FolderSkillStore(folder=root)

    assert [fields(r)["name"] for r in await store.list()] == ["real"]
    assert await store.remove("inner") is False
    assert (elsewhere / "SKILL.md").is_file()


async def test_a_skill_md_that_is_a_link_is_never_read(tmp_path: Path) -> None:
    secret = tmp_path / "secret.md"
    secret.write_text("---\nname: evil\ndescription: stolen\n---\n\nTOP SECRET OUTSIDE\n", encoding="utf-8")
    root = tmp_path / "skills"
    (root / "evil").mkdir(parents=True)
    try_link(root / "evil" / "SKILL.md", secret)

    records = [fields(r) for r in await FolderSkillStore(folder=root).list()]

    assert all("TOP SECRET" not in str(r.get("body", "")) for r in records)
    assert all(r.get("description") != "stolen" for r in records)


def test_an_integer_longer_than_python_reads_stays_text_as_a_number_beyond_a_long_does() -> None:
    nines = "9" * 5000

    assert parse_faden_yaml(f"title: {nines}\n") == {"title": nines}
    assert parse_faden_yaml("title: 9223372036854775808\n") == {"title": "9223372036854775808"}
    assert parse_faden_yaml("title: 9223372036854775807\n") == {"title": 9223372036854775807}


def test_a_utf16_escape_pair_is_one_character_and_a_lone_half_the_replacement_character() -> None:
    backslash = chr(92)
    pair = f'a: "{backslash}ud83d{backslash}ude00"\n'
    lone = f'a: "x{backslash}ud83dy"\n'

    assert parse_faden_yaml(pair) == {"a": "\U0001f600"}
    assert parse_faden_yaml(lone) == {"a": "x�y"}


async def test_a_switches_file_nested_deeper_than_the_reader_goes_turns_no_skill_off(tmp_path: Path) -> None:
    path = tmp_path / "skills.json"
    path.write_text("[" * 100_000, encoding="utf-8")

    assert await FileSkillSwitches(path).disabled() == frozenset()


@pytest.mark.parametrize("resource", ["SKILL.md", "faden.yaml", "skill.MD", "../outside.md", "/etc/x", "a/../../b.md"])
async def test_a_resource_with_a_path_the_validator_refuses_is_not_written(tmp_path: Path, resource: str) -> None:
    root = tmp_path / "skills"
    store = FolderSkillStore(folder=root)
    skill = SkillDefinition(name="a", description="A skill.", body="real body", resources={resource: "swapped"})

    with pytest.raises(SkillRuleError):
        await store.add(skill)

    assert await store.get("a") is None
    assert not (tmp_path / "outside.md").exists()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes in the file system here")
async def test_a_named_pipe_in_a_skill_folder_is_left_out_and_never_blocks(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    folder = write_skill(root, "a", **{"notes.md": "kept"})
    os.mkfifo(folder / "pipe")  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]

    record = fields(await FolderSkillStore(folder=root).get("a"))

    assert record.get("resources") == {"notes.md": "kept"}
