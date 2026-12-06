"""SKILL.md as text. Reads the frontmatter and the body, and writes them back with the six standard fields only. The
frontmatter is untrusted input, so the reader is small and strict: top-level `key: value` lines, plain, quoted and block
scalars, the `metadata` map and a list for `allowed-tools`; no anchors, aliases or tags, and nothing is expanded. Keys
beyond the six are listed in `SkillDocument.unknown_keys`, never dropped silently. TypeScript: `@fadenstack/agents`
`skillMarkdown.ts`. .NET: `SkillMarkdown.cs`.

The YAML is read and written by hand, as in TypeScript, so the output is byte for byte the same for the same document. The
white space the reader skips is JavaScript's (`String.prototype.trim`), not Python's. Lengths count code points.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from fadenstack.agents.skill_authoring import (
    DEFAULT_SKILL_PRIORITY,
    SkillDocument,
    SkillExtensionFields,
    SkillLimits,
    create_skill_document,
    extension_fields_are_empty,
    merge_surrogates,
)

__all__ = [
    "SkillMarkdownParse",
    "SkillMarkdownParseError",
    "SkillMarkdownParseOk",
    "parse_skill_markdown",
    "slugify_skill_name",
    "write_extension_yaml",
    "write_skill_markdown",
    "yaml_scalar",
]

# JavaScript's white space and line terminators (what `trim` and `\s` take), not Python's.
_JS_WHITESPACE: Final = (
    "\t\n\u000b\u000c\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_NAME_FORM: Final = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_PLAIN_SAFE: Final = re.compile(r"[A-Za-z][A-Za-z0-9 ._,/()+=-]*")
_HEX4: Final = re.compile(r"[0-9a-fA-F]{4}")
_WORDS: Final = frozenset({"true", "false", "yes", "no", "on", "off", "null", "y", "n"})
_KEY_CATEGORIES: Final = frozenset({"Lu", "Ll", "Lt", "Lm", "Lo", "Mn", "Nd", "Pc"})
_LINE_SEPARATORS: Final = "\u2028\u2029"


def _trim(text: str) -> str:
    return text.strip(_JS_WHITESPACE)


def _trim_start(text: str) -> str:
    return text.lstrip(_JS_WHITESPACE)


def _trim_end(text: str) -> str:
    return text.rstrip(_JS_WHITESPACE)


def slugify_skill_name(text: str | None) -> str:
    """A skill name made from any text: lower case, letters and digits with single hyphens, up to 64 characters, else
    `new-skill` (core's `slugify`). TypeScript: `slugifySkillName`."""
    slug = ""
    hyphen = False
    for c in (text or "").lower():
        if ("a" <= c <= "z") or ("0" <= c <= "9"):
            slug += c
            hyphen = False
        elif not hyphen and len(slug) > 0:
            slug += "-"
            hyphen = True
    slug = slug.strip("-")
    if len(slug) > SkillLimits.NAME_MAX:
        slug = slug[: SkillLimits.NAME_MAX].rstrip("-")
    return slug if _NAME_FORM.fullmatch(slug) else "new-skill"


@dataclass(frozen=True, slots=True, kw_only=True)
class SkillMarkdownParseOk:
    """A SKILL.md that was read. TypeScript: `{ ok: true; document }`."""

    ok: Literal[True] = True
    document: SkillDocument


@dataclass(frozen=True, slots=True, kw_only=True)
class SkillMarkdownParseError:
    """A SKILL.md that was not read, and why (English, for the person). TypeScript: `{ ok: false; error }`."""

    ok: Literal[False] = False
    error: str


SkillMarkdownParse = SkillMarkdownParseOk | SkillMarkdownParseError
"""The result of `parse_skill_markdown`. TypeScript: `SkillMarkdownParse`."""


def _shorten(text: str) -> str:
    return text[:40] if len(text) > 40 else text


def _is_blank(line: str) -> bool:
    return len(_trim(line)) == 0


def _starts_with_space(line: str) -> bool:
    return len(line) > 0 and line[0] in _JS_WHITESPACE


def _key_line(line: str) -> tuple[str, str] | None:
    """The key and the rest of a `key: value` line as `KEY` reads it, or `None`: a name of letters, marks, digits and
    connectors (with `.` and `-` after the first), white space, `:`, and the rest of the line (which may not hold a line or
    paragraph separator, as `.` does not match one)."""
    if len(line) == 0 or unicodedata.category(line[0]) not in _KEY_CATEGORIES:
        return None
    end = 1
    while end < len(line) and (unicodedata.category(line[end]) in _KEY_CATEGORIES or line[end] in ".-"):
        end += 1
    after = _trim_start(line[end:])
    if not after.startswith(":"):
        return None
    rest = after[1:]
    value = _trim_start(rest) if _starts_with_space(rest) else rest
    if any(c in value for c in _LINE_SEPARATORS):
        return None
    return line[:end], value


def parse_skill_markdown(input: str | None) -> SkillMarkdownParse:  # noqa: PLR0915
    """Reads a SKILL.md. Not `ok` (with `error`) when there is no frontmatter or it is not readable. TypeScript:
    `parseSkillMarkdown`."""
    text = input or ""
    if len(text) > 0 and ord(text[0]) == 0xFEFF:
        text = text[1:]
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    start = 0
    while start < len(lines) and _is_blank(lines[start]):
        start += 1
    if start >= len(lines) or _trim_end(lines[start]) != "---":
        return SkillMarkdownParseError(error="There is no frontmatter (the file must begin with ---).")
    end = -1
    for i in range(start + 1, len(lines)):
        if _trim_end(lines[i]) == "---":
            end = i
            break
    if end < 0:
        return SkillMarkdownParseError(error="The frontmatter is not closed with ---.")

    name = ""
    description = ""
    license_ = ""
    compatibility = ""
    allowed = ""
    metadata: dict[str, str] = {}
    unknown: list[str] = []
    seen: set[str] = set()
    index = start + 1
    while index < end:
        line = lines[index]
        if _is_blank(line) or _trim_start(line).startswith("#"):
            index += 1
            continue
        match = _key_line(line) if len(line) > 0 and not _starts_with_space(line) else None
        if match is None:
            return SkillMarkdownParseError(error="A line of the frontmatter is not a key: " + _shorten(_trim(line)))
        key = match[0]
        inline = _trim(match[1])
        children: list[str] = []
        index += 1
        while index < end and (_is_blank(lines[index]) or _starts_with_space(lines[index]) or lines[index].startswith("- ")):
            children.append(lines[index])
            index += 1
        if key in seen:
            return SkillMarkdownParseError(error="The key " + _shorten(key) + " is there twice.")
        seen.add(key)
        if key == "metadata":
            if len(inline) > 0 and inline != "{}":
                return SkillMarkdownParseError(error="metadata is a map of text to text.")
            for child in children:
                trimmed = _trim(child)
                if len(trimmed) == 0 or trimmed.startswith("#"):
                    continue
                entry = _key_line(trimmed)
                if entry is None:
                    return SkillMarkdownParseError(error="metadata is a map of text to text.")
                value = _scalar(_trim(entry[1]))
                if value is None:
                    return SkillMarkdownParseError(error="A value in metadata is not readable.")
                metadata[entry[0]] = value
            continue
        read = _read_value(inline, children)
        if isinstance(read, _ReadError):
            return SkillMarkdownParseError(error=read.error)
        if key == "name":
            name = read
        elif key == "description":
            description = read
        elif key == "license":
            license_ = read
        elif key == "compatibility":
            compatibility = read
        elif key == "allowed-tools":
            allowed = read
        else:
            unknown.append(_shorten(key))
    body = "\n".join(lines[end + 1 :])
    document = create_skill_document(
        name=_trim(name),
        description=_trim(description),
        license=_trim(license_),
        compatibility=_trim(compatibility),
        metadata=dict(metadata),
        allowed_tools=_trim(allowed),
        instructions="" if len(body.strip("\n \t")) == 0 else _trim_end(body.lstrip("\n")),
        unknown_keys=tuple(unknown),
    )
    return SkillMarkdownParseOk(document=document)


@dataclass(frozen=True, slots=True)
class _ReadError:
    error: str


def _read_value(inline: str, children: Sequence[str]) -> str | _ReadError:
    """The value of a key: an inline scalar (with continuation lines for a plain one), a block scalar, or a list (joined with
    spaces)."""
    if len(inline) > 0 and inline[0] in "|>" and len(inline[1:].strip("-+ ")) == 0:
        literal = inline[0] == "|"
        paragraphs: list[str] = []
        current: list[str] = []
        for child in children:
            trimmed = _trim(child)
            if len(trimmed) == 0:
                if len(current) > 0:
                    paragraphs.append(("\n" if literal else " ").join(current))
                    current = []
                continue
            current.append(trimmed)
        if len(current) > 0:
            paragraphs.append(("\n" if literal else " ").join(current))
        return ("\n\n" if literal else "\n").join(paragraphs)
    parts: list[str] = []
    if len(inline) > 0:
        parts.append(inline)
    for child in (_trim(c) for c in children):
        if len(child) == 0 or child.startswith("#"):
            continue
        parts.append(_trim(child[2:]) if child.startswith("- ") else child)
    if len(parts) == 0:
        return ""
    if len(inline) > 0 and inline[0] in "\"'":
        if len(parts) > 1:
            return _ReadError("A quoted value runs over several lines.")
        value = _scalar(inline)
        return _ReadError("A quoted value is not closed.") if value is None else value
    items: list[str] = []
    for part in parts:
        item = _scalar(part)
        if item is None:
            return _ReadError("A value is not readable.")
        items.append(item)
    return " ".join(items)


def _rest_is_end(rest: str) -> bool:
    return len(_trim(rest)) == 0 or _trim_start(rest).startswith("#")


def _scalar(text: str) -> str | None:
    """A scalar's text; `None` when a quote is not closed, has something after it, or an escape is not one."""
    if len(text) == 0:
        return ""
    if text[0] == '"':
        value: list[str] = []
        i = 1
        while i < len(text):
            c = text[i]
            if c == '"':
                return merge_surrogates("".join(value)) if _rest_is_end(text[i + 1 :]) else None
            if c != "\\":
                value.append(c)
                i += 1
                continue
            i += 1
            if i >= len(text):
                return None
            e = text[i]
            if e == "n":
                value.append("\n")
            elif e == "t":
                value.append("\t")
            elif e == "r":
                value.append("\r")
            elif e == "0":
                value.append("\0")
            elif e in '"\\/':
                value.append(e)
            elif e == "u":
                hex_digits = text[i + 1 : i + 5]
                if i + 4 < len(text) and _HEX4.fullmatch(hex_digits):
                    value.append(chr(int(hex_digits, 16)))
                    i += 4
                else:
                    return None
            else:
                return None
            i += 1
        return None
    if text[0] == "'":
        quoted: list[str] = []
        i = 1
        while i < len(text):
            if text[i] != "'":
                quoted.append(text[i])
            elif i + 1 < len(text) and text[i + 1] == "'":
                quoted.append("'")
                i += 1
            else:
                return "".join(quoted) if _rest_is_end(text[i + 1 :]) else None
            i += 1
        return None
    hash_at = text.find(" #")
    return _trim(text[:hash_at] if hash_at >= 0 else text)


def _utf16_order(text: str) -> bytes:
    return text.encode("utf-16-be", "surrogatepass")


def write_skill_markdown(document: SkillDocument) -> str:
    """The document as a SKILL.md: the six standard fields (those that are set), then the instructions. Never any other key.
    Metadata keys are in code unit order, as TypeScript sorts them. TypeScript: `writeSkillMarkdown`."""
    out = "---\n"
    out += f"name: {yaml_scalar(document.name)}\n"
    out += f"description: {yaml_scalar(document.description)}\n"
    if len(document.license) > 0:
        out += f"license: {yaml_scalar(document.license)}\n"
    if len(document.compatibility) > 0:
        out += f"compatibility: {yaml_scalar(document.compatibility)}\n"
    if len(document.metadata) > 0:
        out += "metadata:\n"
        for key in sorted(document.metadata, key=_utf16_order):
            out += f"  {yaml_scalar(key)}: {yaml_scalar(document.metadata[key])}\n"
    if len(document.allowed_tools) > 0:
        out += f"allowed-tools: {yaml_scalar(document.allowed_tools)}\n"
    out += "---\n"
    body = (document.instructions or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if len(body) > 0:
        out += f"\n{body}\n"
    return out


def write_extension_yaml(fields: SkillExtensionFields) -> str | None:
    """The `faden.yaml` for the fields; `None` when they say nothing (the file is left out). TypeScript:
    `writeExtensionYaml`."""
    if extension_fields_are_empty(fields):
        return None
    out = ""
    if len(fields.title) > 0:
        out += f"title: {yaml_scalar(fields.title)}\n"
    out += _list("tags", fields.tags, 0)
    if fields.priority != DEFAULT_SKILL_PRIORITY:
        out += f"priority: {fields.priority}\n"
    if fields.activation != "auto":
        out += f"activation: {yaml_scalar(fields.activation)}\n"
    if len(fields.keywords) > 0 or len(fields.file_types) > 0:
        out += "trigger_rules:\n"
        out += _list("keywords", fields.keywords, 2)
        out += _list("file_types", fields.file_types, 2)
    out += _list("preferred_tools", fields.preferred_tools, 0)
    out += _list("allowed_tools", fields.allowed_tools, 0)
    out += _list("forbidden_tools", fields.forbidden_tools, 0)
    out += _list("knowledge_sources", fields.knowledge_sources, 0)
    return out


def _list(key: str, items: Sequence[str], indent: int) -> str:
    if len(items) == 0:
        return ""
    pad = " " * indent
    out = f"{pad}{key}:\n"
    for item in items:
        out += f"{pad}  - {yaml_scalar(item)}\n"
    return out


def yaml_scalar(input: str | None) -> str:
    """A text as a YAML scalar: plain when that reads back as the same text, else double-quoted. TypeScript: `yamlScalar`."""
    text = input or ""
    if (
        0 < len(text) <= 2000
        and _PLAIN_SAFE.fullmatch(text)
        and text == _trim(text)
        and " #" not in text
        and text.lower() not in _WORDS
    ):
        return text
    out = ['"']
    for c in text:
        if c == '"':
            out.append('\\"')
        elif c == "\\":
            out.append("\\\\")
        elif c == "\n":
            out.append("\\n")
        elif c == "\r":
            out.append("\\r")
        elif c == "\t":
            out.append("\\t")
        else:
            code = ord(c)
            if code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F or code in (0x2028, 0x2029):
                out.append(f"\\u{code:04X}")
            else:
                out.append(c)
    out.append('"')
    return "".join(out)
