"""Where the person's own skills are kept. TypeScript: `@fadenstack/skills` `store.ts`. .NET:
`Fadenstack.Skills/SkillFolderStore.cs` (the folders), `SkillsModule.OwnFolder` (whose they are).

A small API to add, list and remove a skill. Every change tells the listeners, and the module reads the skills again at the
start of the agent's next turn.

PARITY: TypeScript keeps the person's skills in an IndexedDB database (`IndexedDbSkillStore`, one database per principal). A
browser's database has no counterpart on a device, so `FolderSkillStore` is the .NET folder store, with its folders, file names
and formats, so that a Python app and a .NET app on one device share a person's skills: `users/<user>/skills/<name>/SKILL.md`
(the six standard fields as frontmatter, then the instructions), `faden.yaml` beside it when the skill has one, and the resource
files under their relative names. A write is atomic: the skill is built in `skills.staging/<id>` next to the folder, then moved
into place; an existing one is moved aside first and put back if the move fails. Links are never followed or written, hidden
folders are not skills, a name that is not `[a-z0-9]+(-[a-z0-9]+)*` never reaches the file system, and the depth (8), the size of
a file and of all of them, and the count of files are limited as `SkillLimits` says. `IndexedDbSkillStore` is `FolderSkillStore`
here; `IndexedDbSkillStoreOptions` has no counterpart (keyword-only parameters).

PARITY: what a folder holds can be what no `SkillDefinition` is (a SKILL.md that cannot be read, a key beyond the six, a name that
is not the folder's). TypeScript's database holds whatever was put in it, and `list` hands that back for the module to skip and
log; so does this one: such a folder is a mapping with the fields it has (`{"name": <folder>}` for a SKILL.md that cannot be read;
the extra key as a field). A resource that is not text (a binary file) is not in `resources`: `SkillDefinition.resources` is
text, as in TypeScript. A body is kept without the empty lines around it (SKILL.md writes the instructions that way).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import stat
import threading
import uuid
from collections.abc import Callable, Mapping
from typing import Final, Protocol, runtime_checkable

from fadenstack.agents.skill_authoring import (
    SkillDocument,
    SkillFile,
    SkillLimits,
    skill_file_from_text,
    skill_file_text,
)
from fadenstack.agents.skill_markdown import SkillMarkdownParseOk, parse_skill_markdown, write_skill_markdown
from fadenstack.agents.user_data import STANDALONE_PRINCIPAL, StorePrincipal
from fadenstack.client.storage import paths
from fadenstack.skills.faden_yaml import MAX_YAML_BYTES
from fadenstack.skills.skill_rules import SkillDefinition, SkillRecord, SkillRuleError, check_skill, fields_of
from fadenstack.skills.skill_validator import path_problem

__all__ = ["FolderSkillStore", "MemorySkillStore", "SkillStore", "StorePrincipal", "open_skill_store"]

_NAME_FORM: Final = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_MAX_DEPTH: Final = 8


@runtime_checkable
class SkillStore(Protocol):
    """Where the person's own skills are kept: a small API to add, list and remove a skill. Every change tells the listeners,
    and the module reads the skills again at the start of the agent's next turn. A store may also have `save(skill,
    previous_name=None)`: it keeps the skill and, when it was renamed (`previous_name`, another name), removes the skill it came
    from, in one step, both or neither; a store without it is written with `add` and then `remove`."""

    async def list(self) -> list[SkillRecord]:
        """The skills kept, as they were stored (a skill that breaks the rule is still listed: the module skips it when it
        reads), by name."""
        ...

    async def get(self, name: str) -> SkillRecord | None: ...

    async def add(self, skill: SkillDefinition) -> None:
        """Keeps the skill, replacing one of the same name. Raises `SkillRuleError` for a skill that breaks the six-field
        rule."""
        ...

    async def remove(self, name: str) -> bool:
        """Removes the skill; whether there was one."""
        ...

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Calls `listener` after a change; returns the unsubscribe. TypeScript: `onChanged`."""
        ...

    def close(self) -> None:
        """Releases what the store holds open."""
        ...


def _checked(skill: object) -> SkillDefinition:
    name = skill.name if isinstance(skill, SkillDefinition) else None
    problem = check_skill(skill, name)
    if problem is not None or not isinstance(skill, SkillDefinition):
        raise SkillRuleError(f"The skill is not kept: {problem or 'it is not a skill record'}.")
    for path in skill.resources or {}:
        if path_problem(path) is not None:
            # .NET refuses the save (`SkillValidator.PathProblem` in `Write`): a resource named SKILL.md would replace it.
            raise SkillRuleError("The skill is not kept: a resource path is not safe.")
    return skill


class _Observable:
    def __init__(self) -> None:
        self._listeners: list[Callable[[], None]] = []

    def on_changed(self, listener: Callable[[], None]) -> Callable[[], None]:
        entry = listener
        self._listeners.append(entry)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(entry)

        return unsubscribe

    def _changed(self) -> None:
        for listener in list(self._listeners):
            with contextlib.suppress(Exception):  # a listener that fails never fails the change
                listener()


class MemorySkillStore(_Observable):
    """The skills in memory: for tests and a host that keeps nothing."""

    def __init__(self) -> None:
        super().__init__()
        self._skills: dict[str, SkillDefinition] = {}

    async def list(self) -> list[SkillRecord]:
        return [self._skills[name] for name in sorted(self._skills)]

    async def get(self, name: str) -> SkillRecord | None:
        return self._skills.get(name)

    async def add(self, skill: SkillDefinition) -> None:
        kept = _checked(skill)
        self._skills[kept.name] = kept
        self._changed()

    async def save(self, skill: SkillDefinition, previous_name: str | None = None) -> None:
        """Keeps the skill and, when it was renamed, removes the one it came from, in one step."""
        kept = _checked(skill)
        if previous_name is not None and previous_name != kept.name:
            self._skills.pop(previous_name, None)
        self._skills[kept.name] = kept
        self._changed()

    async def remove(self, name: str) -> bool:
        had = self._skills.pop(name, None) is not None
        if had:
            self._changed()
        return had

    def close(self) -> None:
        """Nothing is held open."""


def valid_folder_name(name: str | None) -> bool:
    """`[a-z0-9]+(-[a-z0-9]+)*`, up to 64 characters: what may name a skill folder. .NET: `SkillFolderStore.ValidName`."""
    return name is not None and 0 < len(name) <= SkillLimits.NAME_MAX and _NAME_FORM.fullmatch(name) is not None


_REPARSE_POINT: Final = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT: a symbolic link, a junction or another reparse point


def _is_link(path: str) -> bool:
    """A link of any kind, a Windows junction included (`os.path.islink` misses one before Python 3.12). .NET: `IsLink`,
    the `ReparsePoint` attribute."""
    try:
        status = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(status.st_mode) or bool(getattr(status, "st_file_attributes", 0) & _REPARSE_POINT)


class FolderSkillStore(_Observable):
    """The person's skills in their folder, `users/<user>/skills/<name>/SKILL.md` and the files beside it (see the module's
    PARITY note). `principal` says whose they are (a function is asked on every use; none: the standalone person's); `folder`
    is the folder of the skills instead (tests, a host's own place). Nothing is created until a skill is written. .NET:
    `SkillFolderStore`. TypeScript: `IndexedDbSkillStore`."""

    def __init__(
        self,
        *,
        principal: StorePrincipal | Callable[[], StorePrincipal | None] | None = None,
        folder: str | os.PathLike[str] | None = None,
    ) -> None:
        super().__init__()
        self._principal = principal
        self._folder = None if folder is None else os.path.abspath(folder)
        self._gate = threading.Lock()

    @property
    def folder(self) -> str:
        """The folder the skills are read from now (it need not exist)."""
        if self._folder is not None:
            return self._folder
        return os.path.join(paths.user_folder(self._user_id()), "skills")

    def _user_id(self) -> str:
        principal = self._principal
        resolved = principal() if callable(principal) else principal
        return (resolved or STANDALONE_PRINCIPAL).user_id

    def _writable_folder(self) -> str:
        if self._folder is not None:
            os.makedirs(self._folder, exist_ok=True)
            return self._folder
        return paths.user(self._user_id(), "skills")

    # -- reading ---------------------------------------------------------------------------------------------------------

    async def list(self) -> list[SkillRecord]:
        return await asyncio.to_thread(self._list)

    async def get(self, name: str) -> SkillRecord | None:
        return await asyncio.to_thread(self._get, name)

    def _list(self) -> list[SkillRecord]:
        with self._gate:
            root = self.folder
            return [self._read(root, name) for name in _names(root)]

    def _get(self, name: str) -> SkillRecord | None:
        with self._gate:
            root = self.folder
            if not valid_folder_name(name) or name not in _names(root):
                return None
            return self._read(root, name)

    @staticmethod
    def _read(root: str, name: str) -> SkillRecord:
        directory = os.path.join(root, name)
        skill_md = os.path.join(directory, "SKILL.md")
        if _is_link(skill_md):
            return {"name": name}  # never read through a link (.NET: `ReadHead`)
        try:
            with open(skill_md, "rb") as stream:
                raw = stream.read(SkillLimits.FILE_MAX_BYTES + 1)
            if len(raw) > SkillLimits.FILE_MAX_BYTES:
                return {"name": name}
            parsed = parse_skill_markdown(raw.decode("utf-8", errors="replace"))
        except OSError:
            return {"name": name}
        if not isinstance(parsed, SkillMarkdownParseOk):
            return {"name": name}
        document = parsed.document
        record: dict[str, object] = {"name": document.name, "description": document.description, "body": document.instructions}
        if document.license:
            record["license"] = document.license
        if document.compatibility:
            record["compatibility"] = document.compatibility
        if document.metadata:
            record["metadata"] = dict(document.metadata)
        if document.allowed_tools:
            record["allowed_tools"] = document.allowed_tools
        for key in document.unknown_keys:
            record[key] = ""
        yaml_path = os.path.join(directory, "faden.yaml")
        try:
            if os.path.isfile(yaml_path) and not _is_link(yaml_path) and os.path.getsize(yaml_path) <= MAX_YAML_BYTES + 3:
                with open(yaml_path, "rb") as stream:
                    record["faden_yaml"] = stream.read().decode("utf-8", errors="replace")
        except OSError:
            pass
        resources = _read_resources(directory)
        if resources:
            record["resources"] = resources
        return record

    # -- writing ---------------------------------------------------------------------------------------------------------

    async def add(self, skill: SkillDefinition) -> None:
        kept = _checked(skill)
        await asyncio.to_thread(self._write, kept, None)
        self._changed()

    async def save(self, skill: SkillDefinition, previous_name: str | None = None) -> None:
        """Keeps the skill and, when it was renamed, removes the folder it came from, after the new one is in place."""
        kept = _checked(skill)
        await asyncio.to_thread(self._write, kept, previous_name)
        self._changed()

    async def remove(self, name: str) -> bool:
        had = await asyncio.to_thread(self._remove, name)
        if had:
            self._changed()
        return had

    def close(self) -> None:
        """Nothing is held open."""

    def _write(self, skill: SkillDefinition, previous_name: str | None) -> None:
        if not valid_folder_name(skill.name):
            raise SkillRuleError("The skill is not kept: its name is not lowercase letters, digits and single hyphens.")
        with self._gate:
            root = self._writable_folder()
            staging = root + ".staging"
            target = os.path.join(root, skill.name)
            if os.path.lexists(target) and _is_link(target):
                raise SkillRuleError("The skill is not kept: its folder is a link.")
            identifier = uuid.uuid4().hex
            stage = os.path.join(staging, identifier)
            aside = os.path.join(staging, identifier + ".old")
            try:
                os.makedirs(stage)
                document = SkillDocument(
                    name=skill.name,
                    description=skill.description,
                    license=skill.license or "",
                    compatibility=skill.compatibility or "",
                    metadata=skill.metadata or {},
                    allowed_tools=skill.allowed_tools or "",
                    instructions=skill.body,
                )
                _write_text(os.path.join(stage, "SKILL.md"), write_skill_markdown(document))
                if skill.faden_yaml is not None:
                    _write_text(os.path.join(stage, "faden.yaml"), skill.faden_yaml)
                within = os.path.abspath(stage) + os.sep
                for path, text in (skill.resources or {}).items():
                    destination = os.path.abspath(os.path.join(stage, *path.split("/")))
                    if not destination.startswith(within):
                        raise SkillRuleError("The skill is not kept: a resource path is not safe.")  # would leave the folder
                    os.makedirs(os.path.dirname(destination), exist_ok=True)
                    with open(destination, "wb") as stream:
                        stream.write(skill_file_from_text(path, text).bytes)
                moved_aside = False
                if os.path.lexists(target):
                    os.rename(target, aside)
                    moved_aside = True
                try:
                    os.rename(stage, target)
                except OSError:
                    if moved_aside:
                        os.rename(aside, target)  # the old skill stays as it was
                    raise
                if moved_aside:
                    shutil.rmtree(aside, ignore_errors=True)
                if previous_name is not None and previous_name != skill.name and valid_folder_name(previous_name):
                    old = os.path.join(root, previous_name)
                    if os.path.isdir(old) and not _is_link(old):
                        shutil.rmtree(old, ignore_errors=True)
            finally:
                shutil.rmtree(stage, ignore_errors=True)
                with contextlib.suppress(OSError):
                    os.rmdir(staging)

    def _remove(self, name: str) -> bool:
        if not valid_folder_name(name):
            return False
        with self._gate:
            directory = os.path.join(self.folder, name)
            if not os.path.isdir(directory) or _is_link(directory):
                return False
            try:
                shutil.rmtree(directory)
            except OSError:
                return False
            return True


def _write_text(path: str, text: str) -> None:
    with open(path, "wb") as stream:
        stream.write(text.encode("utf-8"))


def _names(root: str) -> list[str]:
    """The skill folders under `root` (one level), links and hidden folders left out, by name. .NET: `Names`."""
    try:
        if not os.path.isdir(root):
            return []
        names = [
            entry
            for entry in os.listdir(root)
            if not entry.startswith(".")
            and not _is_link(os.path.join(root, entry))
            and os.path.isdir(os.path.join(root, entry))
            and os.path.isfile(os.path.join(root, entry, "SKILL.md"))
        ]
    except OSError:
        return []
    return sorted(names, key=lambda n: n.encode("utf-16-le"))


def _read_resources(directory: str) -> dict[str, str]:
    """The text files beside SKILL.md and faden.yaml, never through a link, within the limits (`SkillLimits`)."""
    files: dict[str, str] = {}
    total = 0

    def walk(folder: str, prefix: str, depth: int) -> bool:
        nonlocal total
        if depth > _MAX_DEPTH:
            return True
        try:
            entries = sorted(os.listdir(folder))
        except OSError:
            return True
        for entry in entries:
            full = os.path.join(folder, entry)
            relative = prefix + entry
            if _is_link(full):
                continue
            if os.path.isdir(full):
                if not walk(full, relative + "/", depth + 1):
                    return False
                continue
            if depth == 0 and entry in ("SKILL.md", "faden.yaml"):
                continue
            if not os.path.isfile(full):
                continue  # a pipe or a device is no file of a skill, and reading one could block
            if len(files) >= SkillLimits.FILES_MAX:
                return False
            try:
                length = os.path.getsize(full)
                if length > SkillLimits.FILE_MAX_BYTES:
                    continue
                total += length
                if total > SkillLimits.TOTAL_MAX_BYTES:
                    return False
                with open(full, "rb") as stream:
                    content = stream.read()
            except OSError:
                continue
            text = skill_file_text(SkillFile(relative, content))
            if text is not None:
                files[relative] = text
        return True

    walk(directory, "", 0)
    return files


def open_skill_store(
    *,
    principal: StorePrincipal | Callable[[], StorePrincipal | None] | None = None,
    folder: str | os.PathLike[str] | None = None,
) -> SkillStore:
    """The person's skills in their folder. TypeScript: `openSkillStore`, which picks IndexedDB where there is one and memory
    where there is not; a device always has files, so this gives the folder store."""
    return FolderSkillStore(principal=principal, folder=folder)


def record_name(record: SkillRecord) -> str | None:
    """The `name` of a record, when it has a text one."""
    fields = fields_of(record)
    name = None if fields is None else fields.get("name")
    return name if isinstance(name, str) else None


_ = Mapping
