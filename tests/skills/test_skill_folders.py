"""The shared file format: the person's skills in `users/<user>/skills/<name>/SKILL.md` (with `faden.yaml` and the resource files
beside it) and their switches in `users/<user>/preferences/skills.json`, so that a Python app and a .NET app on one device
share them. Not in TypeScript (it keeps both in IndexedDB). .NET: `SkillFolderStore.cs`, `SkillSwitches.cs`; the .NET tests that
pin the format are `OwnSkillsTests` (the person's folder and file), `SkillWorkshopTests` (a saved skill read back whole with no
staging folder left; a saved SKILL.md keeps only the six fields and the extras go to faden.yaml; file switches survive a new
instance; a switch file that cannot be read means every skill is on) and `SkillImportExportTests` (no staging folder left).

PARITY: a resource that is not text (a binary file such as `assets/logo.bin`) is on disk but not in `SkillDefinition.resources`,
which is text as in TypeScript; the .NET read-back keeps its bytes. A body is kept without
the empty lines around it.

Not yet ported: the .NET folder import (`SkillImport.AnalyzeFolder`) and the .NET module's `SkillsOptions.Folders`, which the
Python SDK does not have.
"""

# ruff: noqa: ASYNC240

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from fadenstack.agents.skill_authoring import SkillLimits
from fadenstack.client.storage import paths
from fadenstack.skills import MAX_YAML_BYTES, FileSkillSwitches, FolderSkillStore, SkillDefinition, SkillRuleError, check_skill
from fadenstack.skills.skill_rules import fields_of

from .rig import standard


def write_skill(root: Path, name: str, text: str | None = None, **files: str) -> Path:
    """A skill folder as the .NET editor writes it."""
    folder = root / name
    folder.mkdir(parents=True)
    skill_md = text if text is not None else f"---\nname: {name}\ndescription: A skill.\n---\n\nUse short sentences.\n"
    (folder / "SKILL.md").write_bytes(skill_md.encode("utf-8"))
    for relative, content in files.items():
        target = folder / relative.replace("__", "/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8"))
    return folder


def try_link(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("this account cannot make symbolic links")


# -- the skills ------------------------------------------------------------------------------------------------------------------


async def test_a_saved_skill_is_the_dotnet_folder_with_skill_md_faden_yaml_and_the_resources_and_no_staging_folder_is_left(
    tmp_path: Path,
) -> None:
    root = tmp_path / "skills"
    store = FolderSkillStore(folder=root)
    skill = SkillDefinition(
        name="contract-review",
        description="Reviews a contract clause by clause.",
        body="## Goal\nReview it.\n",
        license="Apache-2.0",
        compatibility="any agent",
        metadata={"author": "tests"},
        allowed_tools="read_page",
        faden_yaml="title: Contract review\nkeywords: []\n",
        resources={"references/tone.md": "Warm."},
    )

    await store.add(skill)

    folder = root / "contract-review"
    skill_md = (folder / "SKILL.md").read_text(encoding="utf-8")
    assert skill_md.startswith("---\nname: contract-review\ndescription: Reviews a contract clause by clause.\n")
    assert "license: Apache-2.0\n" in skill_md
    assert "metadata:\n  author: tests\n" in skill_md
    assert "allowed-tools: read_page\n" in skill_md
    assert skill_md.endswith("---\n\n## Goal\nReview it.\n")
    assert "\r" not in skill_md
    assert (folder / "faden.yaml").read_text(encoding="utf-8") == "title: Contract review\nkeywords: []\n"
    assert (folder / "references" / "tone.md").read_text(encoding="utf-8") == "Warm."
    assert not os.path.exists(str(root) + ".staging")
    assert sorted(os.listdir(root)) == ["contract-review"]


async def test_a_skill_read_back_is_the_skill_that_was_written(tmp_path: Path) -> None:
    store = FolderSkillStore(folder=tmp_path / "skills")
    skill = standard(faden_yaml="activation: always\n")
    await store.add(skill)

    record = await store.get("house-style")

    assert record is not None
    fields = fields_of(record) or {}
    assert fields == {
        "name": "house-style",
        "description": "Writes customer replies in the house style.",
        "body": "# House style\nAlways greet the customer by name, then answer in two short paragraphs.",
        "license": "Apache-2.0",
        "compatibility": "any",
        "metadata": {"author": "tests"},
        "allowed_tools": "read_page",
        "faden_yaml": "activation: always\n",
        "resources": {"references/tone.md": "Keep the tone warm and never use the word 'unfortunately'."},
    }
    assert check_skill(record, "house-style") is None


async def test_a_skill_written_by_hand_in_the_dotnet_form_is_read(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    write_skill(
        root,
        "slide-design",
        "---\nname: slide-design\ndescription: Designs a slide.\nlicense: MIT\n---\n# Slides\nOne idea per slide.\n",
        **{"faden.yaml": "priority: 70\n", "references__layouts.md": "Title, then columns."},
    )

    records = await FolderSkillStore(folder=root).list()

    assert len(records) == 1
    fields = fields_of(records[0]) or {}
    assert (fields["name"], fields["license"], fields["faden_yaml"]) == ("slide-design", "MIT", "priority: 70\n")
    assert fields["resources"] == {"references/layouts.md": "Title, then columns."}
    assert str(fields["body"]).startswith("# Slides\nOne idea per slide.")


async def test_the_skills_are_listed_by_name_and_only_folders_with_a_skill_md_count(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    write_skill(root, "zeta")
    write_skill(root, "alpha")
    (root / "no-skill-md").mkdir()
    (root / "stray.txt").write_text("not a skill", encoding="utf-8")

    records = await FolderSkillStore(folder=root).list()

    assert [(fields_of(r) or {})["name"] for r in records] == ["alpha", "zeta"]


async def test_a_hidden_folder_and_a_link_are_not_skills(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    write_skill(root, "real")
    write_skill(root, ".hidden")
    outside = write_skill(tmp_path / "outside", "elsewhere")
    try_link(root / "linked", outside)

    store = FolderSkillStore(folder=root)

    assert [(fields_of(r) or {})["name"] for r in await store.list()] == ["real"]
    assert await store.get("linked") is None
    assert await store.remove("linked") is False
    assert (outside / "SKILL.md").exists()  # never followed, never deleted through


async def test_a_resource_that_is_a_link_is_never_followed(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    folder = write_skill(root, "linky")
    secret = tmp_path / "secret.txt"
    secret.write_text("secret", encoding="utf-8")
    try_link(folder / "leak.md", secret)

    record = await FolderSkillStore(folder=root).get("linky")

    assert record is not None
    assert "resources" not in (fields_of(record) or {})


@pytest.mark.parametrize(
    "name", ["../evil", "..\\evil", "a/b", "C:evil", "Bad_Name", "-lead", "trail-", "a--b", "", "x" * 65, ".hidden"]
)
async def test_a_name_that_is_not_lowercase_letters_digits_and_single_hyphens_never_reaches_the_file_system(
    name: str, tmp_path: Path
) -> None:
    root = tmp_path / "skills"
    (tmp_path / "evil").mkdir()
    store = FolderSkillStore(folder=root)

    assert await store.get(name) is None
    assert await store.remove(name) is False
    with pytest.raises(SkillRuleError):
        await store.add(SkillDefinition(name=name, description="x", body="y"))

    assert (tmp_path / "evil").exists()
    assert not root.exists()


async def test_a_skill_md_that_cannot_be_read_is_listed_as_a_record_that_breaks_the_rule(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    write_skill(root, "broken", "no frontmatter here\n")
    write_skill(root, "other-key", "---\nname: other-key\ndescription: D.\ncolour: red\n---\nBody.\n")
    write_skill(root, "renamed", "---\nname: another-name\ndescription: D.\n---\nBody.\n")
    store = FolderSkillStore(folder=root)

    problems = {str((fields_of(r) or {})["name"]): check_skill(r, str((fields_of(r) or {})["name"])) for r in await store.list()}

    assert problems["broken"] is not None  # no description
    assert problems["other-key"] is not None
    assert "colour" in str(problems["other-key"])
    assert "another-name" in problems  # the record keeps the name the file says
    assert problems["another-name"] is None  # (the module checks it against the folder it was read from)
    record = await store.get("renamed")
    assert record is not None
    assert check_skill(record, "renamed") is not None  # its name is not the name it is kept under


async def test_a_faden_yaml_over_the_limit_is_not_read(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    write_skill(root, "small", **{"faden.yaml": "x" * (MAX_YAML_BYTES + 3)})
    write_skill(root, "large", **{"faden.yaml": "x" * (MAX_YAML_BYTES + 4)})
    store = FolderSkillStore(folder=root)

    small, large = await store.get("small"), await store.get("large")

    assert small is not None
    assert large is not None
    assert "faden_yaml" in (fields_of(small) or {})
    assert "faden_yaml" not in (fields_of(large) or {})


async def test_a_resource_over_the_file_limit_and_too_many_resources_are_left_out(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    folder = write_skill(root, "big")
    (folder / "huge.md").write_bytes(b"x" * (SkillLimits.FILE_MAX_BYTES + 1))
    (folder / "fine.md").write_bytes(b"ok")
    for index in range(SkillLimits.FILES_MAX + 5):
        (folder / f"f{index:03}.md").write_bytes(b"a")

    record = await FolderSkillStore(folder=root).get("big")

    assert record is not None
    resources = (fields_of(record) or {})["resources"]
    assert isinstance(resources, dict)
    assert "huge.md" not in resources
    assert len(resources) <= SkillLimits.FILES_MAX  # pyright: ignore[reportUnknownArgumentType]


async def test_a_resource_that_is_not_text_is_left_out_of_the_records_resources(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    folder = write_skill(root, "bin", **{"notes.md": "text"})
    (folder / "logo.bin").write_bytes(bytes([0, 1, 2, 255]))

    record = await FolderSkillStore(folder=root).get("bin")

    assert record is not None
    assert (fields_of(record) or {})["resources"] == {"notes.md": "text"}


async def test_a_rename_writes_the_new_folder_and_removes_the_old_one(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    store = FolderSkillStore(folder=root)
    await store.add(standard("old-name"))

    await store.save(standard("new-name"), "old-name")

    assert sorted(os.listdir(root)) == ["new-name"]
    assert not os.path.exists(str(root) + ".staging")


async def test_a_save_over_an_existing_skill_replaces_the_whole_folder(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    store = FolderSkillStore(folder=root)
    await store.add(standard())
    await store.add(SkillDefinition(name="house-style", description="Plain.", body="Plain."))

    assert sorted(os.listdir(root / "house-style")) == ["SKILL.md"]  # the old resource and faden.yaml are gone, not merged
    assert sorted(os.listdir(root)) == ["house-style"]


async def test_a_failed_move_keeps_the_old_skill_and_leaves_no_staging_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "skills"
    store = FolderSkillStore(folder=root)
    await store.add(standard())
    real = os.rename

    def refuse(source: str | os.PathLike[str], destination: str | os.PathLike[str]) -> None:
        if os.path.basename(source) != "house-style.old" and ".staging" in str(source) and not str(source).endswith(".old"):
            raise PermissionError("the move fails")
        real(source, destination)

    monkeypatch.setattr(os, "rename", refuse)

    with pytest.raises(OSError, match="the move fails"):
        await store.add(SkillDefinition(name="house-style", description="New.", body="New."))
    monkeypatch.undo()

    record = await store.get("house-style")
    assert record is not None
    assert (fields_of(record) or {})["description"] == "Writes customer replies in the house style."  # as it was
    assert not os.path.exists(str(root) + ".staging")


async def test_the_default_folder_is_the_persons_users_folder() -> None:
    store = FolderSkillStore()

    await store.add(standard())

    assert os.path.isfile(os.path.join(paths.data_root(), "users", "standalone", "skills", "house-style", "SKILL.md"))
    assert store.folder == os.path.join(paths.data_root(), "users", "standalone", "skills")


async def test_nothing_is_created_by_reading(tmp_path: Path) -> None:
    root = tmp_path / "never"
    store = FolderSkillStore(folder=root)

    assert await store.list() == []
    assert await store.get("x") is None
    assert await store.remove("x") is False
    assert not root.exists()
    assert not os.path.exists(os.path.join(paths.data_root(), "users"))
    assert await FolderSkillStore().list() == []
    assert not os.path.exists(os.path.join(paths.data_root(), "users"))


# -- the switches ----------------------------------------------------------------------------------------------------------------


async def test_the_switches_are_compact_json_with_the_names_in_order(tmp_path: Path) -> None:
    path = tmp_path / "preferences" / "skills.json"
    switches = FileSkillSwitches(path)

    await switches.set("zeta", False)
    await switches.set("alpha", False)
    await switches.set("mid-skill", False)

    assert path.read_text(encoding="utf-8") == '{"disabled":["alpha","mid-skill","zeta"]}'
    await switches.set("mid-skill", True)
    assert json.loads(path.read_text(encoding="utf-8")) == {"disabled": ["alpha", "zeta"]}
    assert sorted(os.listdir(path.parent)) == ["skills.json"]  # no temporary file is left


async def test_a_persons_switches_are_in_their_preferences_folder_beside_their_skills() -> None:
    switches = FileSkillSwitches.for_user("someone")

    assert switches.path == os.path.join(paths.user_folder("someone"), "preferences", "skills.json")
    assert not os.path.exists(switches.path)  # nothing is made until a switch is saved
    await switches.set("a-skill", False)
    assert os.path.isfile(switches.path)


async def test_a_switch_file_that_cannot_be_read_means_every_skill_is_on(tmp_path: Path) -> None:
    path = tmp_path / "skills.json"
    path.write_text("{ not json", encoding="utf-8")

    switches = FileSkillSwitches(path)

    assert await switches.is_enabled("a-skill") is True
    assert len(await switches.disabled()) == 0


@pytest.mark.parametrize(
    "content",
    ['["a-skill"]', '{"disabled":"a-skill"}', '{"other":["a-skill"]}', "null", "", '{"disabled":null}'],
)
async def test_a_switch_file_of_another_shape_means_every_skill_is_on(content: str, tmp_path: Path) -> None:
    path = tmp_path / "skills.json"
    path.write_text(content, encoding="utf-8")

    assert await FileSkillSwitches(path).is_enabled("a-skill") is True


async def test_a_switch_file_keeps_the_names_that_are_text_and_drops_the_rest(tmp_path: Path) -> None:
    path = tmp_path / "skills.json"
    path.write_text('{"disabled":["a-skill",3,null,{"x":1},"b-skill"]}', encoding="utf-8")

    assert sorted(await FileSkillSwitches(path).disabled()) == ["a-skill", "b-skill"]


async def test_a_switch_file_written_by_hand_with_a_byte_order_mark_is_read(tmp_path: Path) -> None:
    path = tmp_path / "skills.json"
    path.write_bytes(b"\xef\xbb\xbf" + b'{"disabled":["a-skill"]}')

    assert await FileSkillSwitches(path).is_enabled("a-skill") is False


async def test_a_switch_file_of_256_kib_or_more_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "skills.json"
    names = ",".join(f'"skill-{i:06}"' for i in range(30000))
    path.write_text('{"disabled":[' + names + "]}", encoding="utf-8")
    assert path.stat().st_size >= 256 * 1024

    switches = FileSkillSwitches(path)

    assert len(await switches.disabled()) == 0
    assert await switches.is_enabled("skill-000001") is True


async def test_a_switch_that_cannot_be_written_is_kept_for_this_run_only(tmp_path: Path) -> None:
    blocker = tmp_path / "preferences"
    blocker.write_text("a file where the folder should be", encoding="utf-8")
    switches = FileSkillSwitches(blocker / "skills.json")

    assert await switches.set("a-skill", False) is True
    assert await switches.is_enabled("a-skill") is False  # kept for this run
    assert await FileSkillSwitches(blocker / "skills.json").is_enabled("a-skill") is True  # but not on disk
    assert await switches.set("a-skill", False) is False


async def test_a_change_another_program_made_to_the_file_is_seen(tmp_path: Path) -> None:
    path = tmp_path / "skills.json"
    switches = FileSkillSwitches(path)
    assert await switches.is_enabled("a-skill") is True

    path.write_text('{"disabled":["a-skill"]}', encoding="utf-8")

    assert await switches.is_enabled("a-skill") is False


async def test_a_switch_set_in_the_persons_own_file_keeps_their_skill_from_the_model_dot_net_form() -> None:
    switches = FileSkillSwitches.for_user("quiet-person")
    await switches.set("quiet-skill", False)

    text = Path(switches.path).read_text(encoding="utf-8")

    assert text == '{"disabled":["quiet-skill"]}'
