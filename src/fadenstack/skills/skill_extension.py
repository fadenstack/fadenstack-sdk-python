"""What a skill's `faden.yaml` says, read by the rules of core's bundle reader. TypeScript: `@fadenstack/skills`
`skillExtension.ts`. .NET: `Fadenstack.Skills/SkillExtension.cs` (`SkillExtension`).

The fields (read by the rules of core's `skills/faden_skills/services/bundle.py`: `split_extension`, `normalize_manifest`):
`title`, `tags`, `priority` (a whole number from 0 to 100, default 50), `activation` (`always`, `auto`, `manual`; default `auto`),
`trigger_rules` with `keywords`, `file_types` and `intents`, and `preferred_tools`. `allowed_tools`, `forbidden_tools` and
`knowledge_sources` are checked as core checks them and then left alone: a skill's text never changes a tool's class, a mode or a
grant, so no field narrows or widens the tools. A field of the wrong type refuses the whole file (as core refuses the bundle).

Python adaptations: TypeScript's `WORD` (a regular expression class) is `is_word_character`, and a keyword matcher is a
`KeywordMatcher` with `test`, because Python's `re` has no `\\p{L}`; `escapeRegex` has no use then and is left out. A keyword
is matched as text, never as a pattern, as in TypeScript. Lengths count code points.
"""

from __future__ import annotations

import re
import unicodedata
from enum import StrEnum
from typing import ClassVar, Final

from fadenstack.agents.approvals import js_trim
from fadenstack.skills.faden_yaml import FadenYamlError, YamlValue, parse_faden_yaml

__all__ = [
    "DEFAULT_PRIORITY",
    "MAX_KEYWORDS",
    "MAX_KEYWORD_LENGTH",
    "TITLE_MAX",
    "Activation",
    "KeywordMatcher",
    "SkillExtension",
    "is_word_character",
]

DEFAULT_PRIORITY: Final = 50
TITLE_MAX: Final = 255
MAX_KEYWORDS: Final = 200
"""More than core has, for a file that is read on every turn: a keyword list a person writes is a few dozen words."""
MAX_KEYWORD_LENGTH: Final = 100

_WORD_CATEGORIES: Final = frozenset({"Lu", "Ll", "Lt", "Lm", "Lo", "Mn", "Nd", "Pc"})
_SPLIT: Final = re.compile(r"[,\s]+")


class Activation(StrEnum):
    """When a skill is given to the model. TypeScript: `Activation` (`"always" | "auto" | "manual"`)."""

    ALWAYS = "always"
    AUTO = "auto"
    MANUAL = "manual"


def is_word_character(character: str) -> bool:
    """What .NET's `\\w` is: letters, non-spacing marks, decimal digits and connector punctuation (underscore). TypeScript:
    `WORD`, the same set as a regular expression class."""
    return unicodedata.category(character) in _WORD_CATEGORIES


class KeywordMatcher:
    """A keyword as a whole word or phrase, any case: the keyword is escaped text, the characters beside it are not word
    characters. TypeScript: the `RegExp` of `keywordMatchers` (`(?<![WORD])keyword(?![WORD])`, flags `iu`)."""

    __slots__ = ("_pattern",)

    def __init__(self, keyword: str) -> None:
        self._pattern = re.compile(re.escape(keyword), re.IGNORECASE)

    def test(self, text: str) -> bool:
        """Whether `text` holds the keyword as a whole word or phrase."""
        start = 0
        while True:
            found = self._pattern.search(text, start)
            if found is None:
                return False
            before = text[found.start() - 1] if found.start() > 0 else ""
            after = text[found.end()] if found.end() < len(text) else ""
            if not (before and is_word_character(before)) and not (after and is_word_character(after)):
                return True
            start = found.start() + 1


class SkillExtension:
    """What a skill's `faden.yaml` says (`title`, `tags`, `priority`, `activation`, the trigger rules and the preferred tools),
    read by the rules of core's `bundle.py`. `SkillExtension.EMPTY` says nothing. .NET: `SkillExtension`."""

    EMPTY: ClassVar[SkillExtension]
    """What a skill without a `faden.yaml` says. TypeScript: `SkillExtension.empty`."""

    __slots__ = ("activation", "file_types", "keyword_matchers", "keywords", "preferred_tools", "priority", "tags", "title")

    def __init__(self) -> None:
        self.title: str | None = None
        self.tags: tuple[str, ...] = ()
        self.priority: int = DEFAULT_PRIORITY
        self.activation: Activation = Activation.AUTO
        self.keywords: tuple[str, ...] = ()
        self.file_types: tuple[str, ...] = ()
        """TypeScript: `fileTypes`."""
        self.preferred_tools: tuple[str, ...] = ()
        """TypeScript: `preferredTools`."""
        self.keyword_matchers: tuple[KeywordMatcher, ...] = ()
        """One matcher per keyword (built once, with the file): the keyword as a whole word or phrase, any case. A keyword is
        escaped text. TypeScript: `keywordMatchers`."""

    @staticmethod
    def parse(text: str) -> SkillExtension:
        """Reads the text of a `faden.yaml`; raises `FadenYamlError` when it is not accepted."""
        data = parse_faden_yaml(text)
        if data is None:
            return SkillExtension.EMPTY
        if not isinstance(data, dict):
            raise FadenYamlError("faden.yaml must be a mapping of fields.")
        extension = SkillExtension()
        for key in ("allowed_tools", "forbidden_tools", "knowledge_sources"):
            value = _value_of(data, key)
            if value is not None and _truthy(value):
                _string_list(value, key)  # checked, never used
        preferred = _value_of(data, "preferred_tools")
        if preferred is not None and _truthy(preferred):
            extension.preferred_tools = tuple(_string_list(preferred, "preferred_tools"))
        rules = _value_of(data, "trigger_rules")
        if rules is not None and _truthy(rules):
            if not isinstance(rules, dict):
                raise FadenYamlError("trigger_rules is a mapping (keywords, file_types).")
            for key in ("keywords", "file_types", "intents"):
                value = _value_of(rules, key)
                if value is not None and _truthy(value):
                    items = _string_list(value, "trigger_rules." + key)
                    if key == "keywords":
                        extension.keywords = tuple(items)
                    elif key == "file_types":
                        extension.file_types = tuple(items)
        title = _value_of(data, "title")
        if title is not None:
            trimmed = js_trim(_text_of(title))
            extension.title = trimmed[:TITLE_MAX] if len(trimmed) > TITLE_MAX else trimmed
        tags = _value_of(data, "tags")
        if tags is not None:
            extension.tags = tuple(_string_list(tags, "tags"))
        priority = _value_of(data, "priority")
        if priority is not None:
            if isinstance(priority, bool) or not isinstance(priority, int) or priority < 0 or priority > 100:
                raise FadenYamlError("priority is a whole number from 0 to 100.")
            extension.priority = priority
        activation = _value_of(data, "activation")
        if activation is not None:
            name = js_trim(_text_of(activation))
            if name not in ("always", "auto", "manual"):
                raise FadenYamlError("activation is one of always, auto, manual.")
            extension.activation = Activation(name)
        if len(extension.keywords) > MAX_KEYWORDS or any(len(k) > MAX_KEYWORD_LENGTH for k in extension.keywords):
            raise FadenYamlError(f"keywords are at most {MAX_KEYWORDS} words of {MAX_KEYWORD_LENGTH} characters.")
        extension.keyword_matchers = tuple(KeywordMatcher(k) for k in extension.keywords)
        return extension


SkillExtension.EMPTY = SkillExtension()


def _value_of(mapping: dict[str, YamlValue], key: str) -> YamlValue:
    return mapping.get(key)


def _truthy(value: YamlValue) -> bool:
    """Python's truth: what `if manifest.get(key)` skips."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    if isinstance(value, str):
        return len(value) > 0
    if isinstance(value, list):
        return len(value) > 0
    if isinstance(value, dict):
        return len(value) > 0
    return True


def _text_of(value: YamlValue) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, int):
        return str(value)
    return ""  # a list or a map is no title and no activation


def _string_list(value: YamlValue, what: str) -> list[str]:
    """core's `_string_list`: a list of strings, or one string split at commas and white space; each stripped, empties dropped."""
    if isinstance(value, str):
        return [p for p in _SPLIT.split(value) if len(p) > 0]
    if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
        raise FadenYamlError(f"{what} is a list of strings.")
    return [v for v in (js_trim(str(item)) for item in value) if len(v) > 0]
