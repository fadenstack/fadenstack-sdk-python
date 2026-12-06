"""The skill editor's side of the module. TypeScript: `@fadenstack/skills` `skillWorkshop.ts`. .NET:
`Fadenstack.Skills/SkillWorkshop.cs`.

The person's skills in the module's store, the bundled skills (read only), the organisation's (governed mode: read only, never
their instructions), the on/off switches, the checks, import and export as a zip, and the test step over the module's own
pre-selection. It writes only when the editor calls `save`, `commit_import`, `delete` or `set_enabled`, which the person started;
nothing here saves on its own, and no skill text changes a tool's class, a mode or a grant. A skill is one record, so a save is
atomic: the record is replaced whole, or not at all.

Python adaptations: `SkillWorkshopOptions` is keyword-only parameters of `StoreSkillWorkshop`; there is no `signal`. A record the
store holds is a `SkillDefinition` or a mapping with its fields in `snake_case` (see `skill_rules`), and the workshop reads it as
TypeScript reads an object.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Final

from fadenstack.agents.skill_authoring import (
    ImportAnalysis,
    OrganisationSkills,
    SkillCheck,
    SkillDocument,
    SkillEntry,
    SkillExtensionParse,
    SkillFile,
    SkillIssue,
    SkillIssueCode,
    SkillOrigin,
    SkillReadResult,
    SkillSaveResult,
    SkillSaveStatus,
    SkillSeverity,
    SkillTestMatch,
    SkillTestResult,
    create_extension_fields,
    create_skill_document,
    create_skill_entry,
    skill_file_from_text,
    skill_file_text,
    skill_issue,
    skill_save_result,
)
from fadenstack.agents.skill_markdown import write_extension_yaml
from fadenstack.skills.faden_yaml import FadenYamlError, parse_faden_yaml
from fadenstack.skills.skill_extension import SkillExtension
from fadenstack.skills.skill_import import ImportServices, analyze_zip, skill_to_zip
from fadenstack.skills.skill_resolver import SkillCandidate, SkillRequest, select
from fadenstack.skills.skill_rules import SkillDefinition, SkillRecord, check_skill, fields_of
from fadenstack.skills.skill_switches import MemorySkillSwitches, SkillSwitches
from fadenstack.skills.skill_validator import check_skill_document, valid_name
from fadenstack.skills.store import SkillStore

if TYPE_CHECKING:
    from fadenstack.skills.module import BundledSkill

__all__ = ["StoreSkillWorkshop", "to_definition"]

_KNOWN_YAML_KEYS: Final = frozenset(
    [
        "title",
        "tags",
        "priority",
        "activation",
        "trigger_rules",
        "preferred_tools",
        "allowed_tools",
        "forbidden_tools",
        "knowledge_sources",
    ]
)
_RECORD_KEYS: Final = frozenset(
    ["name", "description", "body", "resources", "faden_yaml", "license", "compatibility", "metadata", "allowed_tools"]
)
_MAX_QUERY: Final = 20000
_SPLIT: Final = re.compile(r"[,\s]+")


def _short(key: str) -> str:
    return key[:40] if len(key) > 40 else key


def _ordinal(text: str) -> bytes:
    """JavaScript's order of strings: by UTF-16 code unit."""
    return text.encode("utf-16-be", "surrogatepass")


class StoreSkillWorkshop:
    """The skill editor's side of the module (see the module docstring). `SkillsModule.workshop()` fills the parameters from the
    module's own, so the two agree. .NET: `SkillWorkshop`. TypeScript: `StoreSkillWorkshop`."""

    def __init__(
        self,
        *,
        store: SkillStore | None,
        bundled: Sequence[BundledSkill] = (),
        switches: SkillSwitches | None = None,
        organisation: OrganisationSkills | None = None,
        changed: Callable[[], None] | None = None,
        max_matched: int | None = None,
        max_named: int | None = None,
        max_preloaded: int | None = None,
    ) -> None:
        """`bundled`: the bundled skills: read only, and their names are not the person's to take. `store`: the person's skills;
        without one the workshop lists only the bundled ones and refuses to save. `switches`: the on/off switches; in memory by
        default. `organisation`: the organisation's skills in governed mode (the agent's `list_skills`); without it none are
        listed. `changed`: called after a skill was saved, deleted or switched, so that the module reads the skills again
        (`SkillsModule.refresh`)."""
        self._store = store
        self._bundled = bundled
        self._organisation = organisation
        self._changed = changed
        self._max_matched = max_matched
        self._max_named = max_named
        self._max_preloaded = max_preloaded
        self._reserved: frozenset[str] = frozenset(name for name in (_text_field(b, "name") for b in bundled) if name is not None)
        self._switches: SkillSwitches = switches if switches is not None else MemorySkillSwitches()

    async def list(self) -> Sequence[SkillEntry]:
        """The bundled, own and (governed mode) organisation skills."""
        off = await self._off()
        entries: list[SkillEntry] = []
        for bundled in sorted(self._bundled, key=lambda b: _ordinal(_text_field(b, "name") or "")):
            name = _text_field(bundled, "name") or ""
            entries.append(
                create_skill_entry(name, _text_field(bundled, "description") or "", SkillOrigin.BUNDLED, name not in off)
            )
        for row in await self._rows():
            fields = fields_of(row)
            name = _text_of(fields.get("name")) if fields is not None else ""
            if fields is None or len(name) == 0:
                continue
            problem = check_skill(row, name)
            broken = problem is not None or name in self._reserved
            reason: SkillIssue | None = None
            if problem is not None:
                reason = skill_issue(SkillIssueCode.SKILL_MD_UNREADABLE, SkillSeverity.ERROR, "SKILL.md", detail=problem)
            elif broken:
                reason = skill_issue(SkillIssueCode.NAME_RESERVED, SkillSeverity.ERROR, name)
            if not broken:
                head = dataclasses.replace(
                    _record_to_document(row, name), instructions="", extension=create_extension_fields(), resources=()
                )
                check = self.check(head, name)
                broken = check.has_errors
                reason = next((i for i in check.issues if i.is_error), None)
            description = fields.get("description")
            entries.append(
                create_skill_entry(
                    name, description if isinstance(description, str) else "", SkillOrigin.OWN, name not in off, broken, reason
                )
            )
        if self._organisation is not None:
            try:
                listed = await self._organisation()
                for skill in sorted(listed, key=lambda s: _ordinal(s.name)):
                    slug = skill.slug if len(skill.slug) > 0 else skill.name
                    entries.append(create_skill_entry(slug, skill.description, SkillOrigin.ORGANISATION, True))
            except Exception:  # noqa: S110
                pass
        return entries

    async def read(self, name: str) -> SkillReadResult:
        bundled = next((b for b in self._bundled if _text_field(b, "name") == name), None)
        if bundled is not None:
            fields = fields_of(bundled) or {}
            resources = fields.get("resources")
            yaml = fields.get("faden_yaml")
            metadata = fields.get("metadata")
            document = create_skill_document(
                name=_text_of(fields.get("name")),
                description=_text_of(fields.get("description")),
                instructions=_text_of(fields.get("body")),
                license=_text_of(fields.get("license")),
                compatibility=_text_of(fields.get("compatibility")),
                metadata=_strings(metadata),
                allowed_tools=_text_of(fields.get("allowed_tools")),
                resources=tuple(skill_file_from_text(p, t) for p, t in _strings(resources).items()),
                extension=(self.parse_extension(yaml).fields or create_extension_fields())
                if isinstance(yaml, str)
                else create_extension_fields(),
            )
            return SkillReadResult(document, SkillOrigin.BUNDLED, ())
        row: SkillRecord | None
        try:
            row = await self._store.get(name) if self._store is not None and valid_name(name) else None
        except Exception:
            row = None
        fields = fields_of(row) if row is not None else None
        if row is None or fields is None:
            return SkillReadResult(None, SkillOrigin.OWN, (skill_issue(SkillIssueCode.READ_FAILED, SkillSeverity.ERROR, name),))
        issues: list[SkillIssue] = []
        extension = create_extension_fields()
        yaml_text = fields.get("faden_yaml")
        if isinstance(yaml_text, str):
            parsed = self.parse_extension(yaml_text)
            if parsed.fields is not None:
                extension = parsed.fields
            # An unreadable faden.yaml is ignored by the module (the skill still works); a Save would replace it, so it is said.
            issues.extend(dataclasses.replace(i, severity=SkillSeverity.WARNING) for i in parsed.issues)
        document = dataclasses.replace(_record_to_document(row, name), extension=extension)
        issues.extend(self.check(document, name).issues)
        return SkillReadResult(document, SkillOrigin.OWN, tuple(issues))

    def check(self, document: SkillDocument, folder_name: str | None = None) -> SkillCheck:
        """The checks before saving. `folder_name`: the name the skill is kept under, when it already is."""
        return check_skill_document(document, folder_name, self._reserved)

    async def save(
        self, document: SkillDocument, previous_name: str | None = None, replace_existing: bool = False
    ) -> SkillSaveResult:
        """Checks, then writes the skill as one record. `previous_name`: the skill it was renamed from."""
        if previous_name is not None and previous_name in self._reserved:
            return skill_save_result(SkillSaveStatus.NOT_ALLOWED, [], document.name)
        store = self._store
        if store is None:
            return skill_save_result(SkillSaveStatus.NOT_ALLOWED, [], document.name)
        check = self.check(document)
        if check.has_errors:
            return skill_save_result(SkillSaveStatus.REFUSED, check.issues, document.name)
        origin = previous_name if previous_name is not None and valid_name(previous_name) else None
        try:
            exists = await store.get(document.name) is not None
            if exists and origin != document.name and not replace_existing:
                return skill_save_result(SkillSaveStatus.EXISTS, check.issues, document.name)
            definition = to_definition(document)
            renamed = origin if origin is not None and origin != document.name else None
            keeper = getattr(store, "save", None)
            if keeper is not None:
                await keeper(definition, renamed)
            else:
                await store.add(definition)
                if renamed is not None:
                    await store.remove(renamed)
        except Exception:
            return skill_save_result(SkillSaveStatus.FAILED, [], document.name)
        if origin is not None and origin != document.name and not await self._is_enabled(origin):
            await self._switch(origin, True)  # the switch follows the skill
            await self._switch(document.name, False)
        if self._changed is not None:
            self._changed()
        return skill_save_result(SkillSaveStatus.SAVED, check.issues, document.name)

    async def delete(self, name: str) -> bool:
        """Deletes an own skill; `False` when there is none or it is not the person's."""
        store = self._store
        if name in self._reserved or store is None or not valid_name(name):
            return False
        try:
            removed = await store.remove(name)
        except Exception:
            return False
        if not removed:
            return False
        await self._switch(name, True)
        if self._changed is not None:
            self._changed()
        return True

    async def set_enabled(self, name: str, enabled: bool) -> None:
        """Switches a bundled or own skill on or off in the person's settings; the module does not list an off skill. TypeScript:
        `setEnabled`."""
        known = name in self._reserved
        if not known and valid_name(name) and self._store is not None:
            try:
                known = await self._store.get(name) is not None
            except Exception:
                known = False
        if known and await self._switch(name, enabled) and self._changed is not None:
            self._changed()

    async def analyze_zip(self, zip: bytes, source: str) -> ImportAnalysis:
        """Reads and checks a zip; writes nothing."""
        store = self._store

        async def exists(name: str) -> bool:
            try:
                return store is not None and await store.get(name) is not None
            except Exception:
                return False

        services = ImportServices(extension=self.parse_extension, exists=exists, reserved=self._reserved)
        return await analyze_zip(zip, source, services)

    async def commit_import(self, analysis: ImportAnalysis, replace_existing: bool) -> SkillSaveResult:
        """Writes what `analyze_zip` found, checking it again; an existing skill of the name is replaced only when
        `replace_existing`. TypeScript: `commitImport`."""
        # An analysis that found an error (an unreadable faden.yaml, say) is refused whole: its document is not what the person
        # was shown.
        if analysis is None or analysis.document is None or not analysis.ok:  # pyright: ignore[reportUnnecessaryComparison]
            return skill_save_result(SkillSaveStatus.REFUSED, () if analysis is None else analysis.issues)  # pyright: ignore[reportUnnecessaryComparison]
        # The analysis is checked again: what is written is what passes now, not what a caller says passed.
        return await self.save(analysis.document, None, replace_existing)

    async def export_zip(self, name: str) -> bytes | None:
        """One skill as a zip (`<name>/SKILL.md`, `faden.yaml` and the resources); `None` when there is none. TypeScript:
        `exportZip`."""
        read = await self.read(name)
        if read.document is not None and not check_skill_document(read.document, None).has_errors:
            return await skill_to_zip(read.document)
        return None

    def parse_extension(self, text: str) -> SkillExtensionParse:
        """Reads the text of a `faden.yaml` into fields. TypeScript: `parseExtension`."""
        try:
            extension = SkillExtension.parse(text)
        except FadenYamlError as error:
            return SkillExtensionParse(
                None, (skill_issue(SkillIssueCode.FADEN_YAML_UNREADABLE, SkillSeverity.ERROR, "faden.yaml", detail=str(error)),)
            )
        unknown: list[str] = []
        allowed: list[str] = []
        forbidden: list[str] = []
        sources: list[str] = []
        data = parse_faden_yaml(text)
        if isinstance(data, dict):
            unknown.extend(_short(key) for key in data if key not in _KNOWN_YAML_KEYS)
            allowed = _string_list(data, "allowed_tools")
            forbidden = _string_list(data, "forbidden_tools")
            sources = _string_list(data, "knowledge_sources")
            rules = data.get("trigger_rules")
            if isinstance(rules, dict):
                unknown.extend("trigger_rules." + _short(key) for key in rules if key not in ("keywords", "file_types"))
        fields = create_extension_fields(
            title=extension.title or "",
            tags=extension.tags,
            priority=extension.priority,
            activation=str(extension.activation),
            keywords=extension.keywords,
            file_types=extension.file_types,
            preferred_tools=extension.preferred_tools,
            allowed_tools=tuple(allowed),
            forbidden_tools=tuple(forbidden),
            knowledge_sources=tuple(sources),
            unknown_keys=tuple(unknown),
        )
        return SkillExtensionParse(
            fields,
            tuple(
                skill_issue(SkillIssueCode.FADEN_YAML_UNKNOWN_KEY, SkillSeverity.WARNING, "faden.yaml", detail=k) for k in unknown
            ),
        )

    async def test(self, prompt: str, edited: SkillDocument | None = None, edited_from: str | None = None) -> SkillTestResult:
        """For a prompt: which skills the pre-selection lists and pre-loads, with `edited` in place of the saved skill it came
        from (`edited_from`, when it was renamed)."""
        from fadenstack.skills.module import render  # noqa: PLC0415  (the module imports this one)

        off = await self._off()
        candidates: list[SkillCandidate] = []
        for bundled in self._bundled:
            name = _text_field(bundled, "name") or ""
            if name in off:
                continue
            yaml = (fields_of(bundled) or {}).get("faden_yaml")
            candidates.append(
                SkillCandidate(
                    name, _text_field(bundled, "description") or "", _extension_of(yaml if isinstance(yaml, str) else None)
                )
            )
        for row in await self._rows():
            fields = fields_of(row)
            name = _text_of(fields.get("name")) if fields is not None else ""
            if fields is None or len(name) == 0 or name in off or name in self._reserved:
                continue
            head = dataclasses.replace(
                _record_to_document(row, name), instructions="x", extension=create_extension_fields(), resources=()
            )
            if check_skill(row, name) is None and not self.check(head, name).has_errors:
                yaml = fields.get("faden_yaml")
                candidates.append(SkillCandidate(name, head.description, _extension_of(yaml if isinstance(yaml, str) else None)))
        edited_listed = False
        if edited is not None:
            # The edited skill stands in for the saved one it came from (and for itself under the same name).
            candidates = [
                c for c in candidates if not (c.name == edited.name or (edited_from is not None and c.name == edited_from))
            ]
            if len(edited.name) > 0 and edited.name not in self._reserved:
                candidates.append(
                    SkillCandidate(edited.name, edited.description, _extension_of(write_extension_yaml(edited.extension)))
                )
                edited_listed = True
        query = prompt[:_MAX_QUERY] if len(prompt) > _MAX_QUERY else prompt
        selection = select(candidates, SkillRequest(query=query), self._max_matched, self._max_named, self._max_preloaded)
        listed = tuple(s.name for s in selection.listed)
        return SkillTestResult(
            listed=listed,
            matches=tuple(SkillTestMatch(m.skill.name, str(m.matched_by), m.score) for m in selection.matches),
            preloaded=tuple(m.skill.name for m in selection.preloaded),
            model_instructions=render(selection, []),
            edited_listed=edited_listed and edited is not None and edited.name in listed,
        )

    async def _off(self) -> Collection[str]:
        try:
            return await self._switches.disabled()
        except Exception:
            return frozenset()

    async def _is_enabled(self, name: str) -> bool:
        try:
            return await self._switches.is_enabled(name)
        except Exception:
            return True

    async def _switch(self, name: str, enabled: bool) -> bool:
        try:
            return await self._switches.set(name, enabled)
        except Exception:
            return False

    async def _rows(self) -> list[SkillRecord]:
        try:
            rows = list(await self._store.list()) if self._store is not None else []
        except Exception:
            return []
        return sorted(rows, key=lambda r: _ordinal(str((fields_of(r) or {}).get("name"))))


def _text_of(value: object) -> str:
    return value if isinstance(value, str) else ""


def _text_field(record: object, key: str) -> str | None:
    fields = fields_of(record)
    value = None if fields is None else fields.get(key)
    return value if isinstance(value, str) else None


def _strings(value: object) -> dict[str, str]:
    """The text-to-text members of a map; none for what is no map."""
    if not isinstance(value, Mapping):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, str)}  # pyright: ignore[reportUnknownVariableType]


def _extension_of(yaml: str | None) -> SkillExtension | None:
    from fadenstack.agents.approvals import js_trim  # noqa: PLC0415

    if yaml is None or len(js_trim(yaml)) == 0:
        return None
    try:
        return SkillExtension.parse(yaml)
    except FadenYamlError:
        return None  # the module ignores a file it cannot read, and the skill still works


def _string_list(data: Mapping[str, object], key: str) -> list[str]:
    """core's `_string_list`, as the editor lists it: a string split at commas and white space, or the strings of a list."""
    from fadenstack.agents.approvals import js_trim  # noqa: PLC0415

    value = data.get(key)
    if isinstance(value, str):
        return [p for p in _SPLIT.split(value) if len(p) > 0]
    if isinstance(value, list):
        return [t for t in (js_trim(v) for v in value if isinstance(v, str)) if len(t) > 0]  # pyright: ignore[reportUnknownVariableType]
    return []


def _record_to_document(row: SkillRecord, name: str) -> SkillDocument:
    """A stored record as the editor's document, whatever the record holds (a record that breaks a rule is still shown, to fix or
    delete)."""
    fields = fields_of(row) or {}
    resources = _strings(fields.get("resources"))
    return create_skill_document(
        name=_text_of(fields.get("name")) or name,
        description=_text_of(fields.get("description")),
        license=_text_of(fields.get("license")),
        compatibility=_text_of(fields.get("compatibility")),
        metadata=_strings(fields.get("metadata")),
        allowed_tools=_text_of(fields.get("allowed_tools")),
        instructions=_text_of(fields.get("body")),
        resources=tuple(skill_file_from_text(p, v) for p, v in resources.items()),
        unknown_keys=tuple(_short(k) for k in fields if k not in _RECORD_KEYS),
    )


def to_definition(document: SkillDocument) -> SkillDefinition:
    """The document as the record the store keeps: the six fields, the body, the resources (text) and the `faden.yaml` text.
    TypeScript: `toDefinition`."""
    body = document.instructions.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    resources = {f.path: skill_file_text(f) or "" for f in document.resources} if document.resources else None
    return SkillDefinition(
        name=document.name,
        description=document.description,
        body=body,
        resources=resources,
        faden_yaml=write_extension_yaml(document.extension),
        license=document.license or None,
        compatibility=document.compatibility or None,
        metadata=dict(document.metadata) if len(document.metadata) > 0 else None,
        allowed_tools=document.allowed_tools or None,
    )


_ = SkillFile
