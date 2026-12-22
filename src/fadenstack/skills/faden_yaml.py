"""The reader of a skill's `faden.yaml`: a small YAML reader for untrusted input. TypeScript: `@fadenstack/skills`
`fadenYaml.ts`. .NET: `Fadenstack.Skills/FadenYaml.cs` (`FadenYaml.Parse`).

The YAML of a skill's `faden.yaml` is not accepted when it is too large, too deep, or uses something a skill may not use
(`FadenYamlError`).

What the reader gives back (`YamlValue`): `None`, a boolean, an integer (a 64-bit signed one, as .NET's `long`), a string, a list
or a dict (a repeated key: the last wins, as in PyYAML). Lengths and positions count code points here, where TypeScript counts
UTF-16 units; they differ only for characters outside the Basic Multilingual Plane, which no rule of this reader singles out.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Final, TypeAlias

from fadenstack.agents.untrusted_content import is_hidden

__all__ = ["MAX_YAML_BYTES", "MAX_YAML_DEPTH", "FadenYamlError", "YamlValue", "parse_faden_yaml"]


class FadenYamlError(Exception):
    """The YAML of a skill's `faden.yaml` is not accepted: it is too large, too deep, or uses something a skill may not use.
    TypeScript: `FadenYamlError`."""


YamlValue: TypeAlias = "bool | int | str | list[YamlValue] | dict[str, YamlValue] | None"
"""What the reader gives back: null, a boolean, an integer (a 64-bit signed one as .NET's `long`), a string, a list or a map (a
repeated key: the last wins, as in PyYAML). A dict, so that a key such as `__proto__` is only a key. TypeScript: `YamlValue`
(`bigint` is `int` here, `Map` is `dict`)."""

MAX_YAML_BYTES: Final = 32 * 1024
MAX_YAML_DEPTH: Final = 8

_TRUE: Final = frozenset(["true", "True", "TRUE", "yes", "Yes", "YES", "on", "On", "ON"])
_FALSE: Final = frozenset(["false", "False", "FALSE", "no", "No", "NO", "off", "Off", "OFF"])
_LONG_MAX: Final = (1 << 63) - 1
_LONG_DIGITS: Final = len(str(_LONG_MAX))
_HEX: Final = re.compile(r"[0-9a-fA-F]+")
_HEX_LONG: Final = re.compile(r"[0-9a-fA-F]{1,16}")
_DECIMAL: Final = re.compile(r"[0-9]+")

# What JavaScript's `String.prototype.trimEnd` removes (Python's `str.rstrip` removes a slightly different set).
_JS_WHITESPACE: Final = "\u0009\u000a\u000b\u000c\u000d \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"  # noqa: E501


def parse_faden_yaml(text: str) -> YamlValue:
    """Reads the YAML in `text`; raises `FadenYamlError` when it is not accepted.

    A small reader for `faden.yaml`, which comes from whoever wrote the skill (untrusted input). It holds the limits of core's
    `skills/faden_skills/services/safe_yaml.py`: at most 32 KiB, nesting at most 8 levels (scalars count as a level, as the
    parser's nodes do there), and no anchors (`&a`), aliases (`*a`) or tags (`!t`) -- without references a document cannot grow
    past its own size. Beyond core it refuses what a skill never needs and a hand-written reader would get wrong: block scalars
    (`|`, `>`), a second document, tabs in the indentation, multi-line plain or quoted scalars, complex keys, and control or
    invisible characters. It reads block maps and lists, flow lists and maps, plain, single- and double-quoted scalars and
    comments. Plain scalars resolve like PyYAML's safe loader does (YAML 1.1: `yes`/`no`/`on`/`off` are booleans, integers,
    `null`/`~`), so a file reads to the same types here and in core; everything else is a string. .NET: `FadenYaml.Parse`.
    TypeScript: `parseFadenYaml`."""
    if len(text.encode("utf-8", "surrogatepass")) > MAX_YAML_BYTES:
        raise FadenYamlError("The YAML is larger than 32 KiB.")
    _check_characters(text)
    return _Reader(_lines(text)).document()


def _deep() -> FadenYamlError:
    return FadenYamlError(f"The YAML nests more than {MAX_YAML_DEPTH} levels deep.")


def _check_characters(text: str) -> None:
    """Refuses control characters (tab and line breaks kept), the SDK's hidden characters (`is_hidden`) and the zero-width
    non-joiner and joiner. A byte order mark at the start, and an emoji's presentation selector (U+FE0E, U+FE0F) right after a
    character that is seen (not a space), are kept. TypeScript: `checkCharacters`."""
    previous: int | None = None
    for i, ch in enumerate(text):
        c = ord(ch)
        if _is_control_or_hidden(c, previous) and not (c == 0xFEFF and i == 0):
            raise FadenYamlError("The YAML holds a control or invisible character.")
        previous = c


def _is_control_or_hidden(c: int, previous: int | None) -> bool:
    if c in (0xFE0E, 0xFE0F) and previous is not None and previous > 0x20 and not _is_control_or_hidden(previous, None):
        return False
    return (c < 0x20 and c not in (0x09, 0x0A, 0x0D)) or c == 0x7F or 0x80 <= c <= 0x9F or is_hidden(c) or c in (0x200C, 0x200D)


_Line: TypeAlias = tuple[int, str]
"""A line without its comment: its indent (spaces) and its text."""


def _lines(text: str) -> list[_Line]:
    result: list[_Line] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        indent = 0
        while indent < len(raw) and raw[indent] == " ":
            indent += 1
        if indent < len(raw) and raw[indent] == "\t":
            raise FadenYamlError("The YAML indents with a tab.")
        content = _strip_comment(raw[indent:]).rstrip(_JS_WHITESPACE)
        if len(content) > 0:
            result.append((indent, content))
    return result


def _strip_comment(text: str) -> str:
    """The text before a comment: a `#` at the start or after a space, outside quotes."""
    quote = ""
    previous = ""  # the last character that is not a space
    i = 0
    while i < len(text):
        c = text[i]
        if quote != "":
            if quote == '"' and c == "\\":
                i += 1
            elif c == quote:
                quote = ""
            i += 1
            continue
        if c in ('"', "'") and previous in ("", ":", "-", "[", ",", "{"):
            quote = c
        elif c == "#" and (i == 0 or text[i - 1] in (" ", "\t")):
            return text[:i]
        if c not in (" ", "\t"):
            previous = c
        i += 1
    return text


def _is_item(text: str) -> bool:
    return text == "-" or text.startswith("- ")


class _Reader:
    def __init__(self, lines: list[_Line]) -> None:
        self._lines = lines
        self._pos = 0

    def document(self) -> YamlValue:
        if len(self._lines) > 0 and self._lines[0][1] == "---":
            self._pos = 1
        if self._pos >= len(self._lines):
            return None
        for indent, text in self._lines[self._pos :]:
            if indent == 0 and (text in ("---", "...") or text.startswith("--- ")):
                raise FadenYamlError("The YAML holds more than one document.")
        value = self._block(self._lines[self._pos][0], 1)
        if self._pos < len(self._lines):
            raise FadenYamlError("The YAML is not laid out as a map or a list.")
        return value

    def _block(self, indent: int, depth: int) -> YamlValue:
        if depth > MAX_YAML_DEPTH:
            raise _deep()
        text = self._lines[self._pos][1]
        if _is_item(text):
            return self._list(indent, depth)
        if _key_of(text) is not None:
            return self._map(indent, depth)
        # A lone scalar document.
        self._pos += 1
        scalar = self._inline(text, depth)
        if self._pos < len(self._lines):
            raise FadenYamlError("The YAML holds a scalar that goes over several lines.")
        return scalar

    def _map(self, indent: int, depth: int) -> dict[str, YamlValue]:
        if depth + 1 > MAX_YAML_DEPTH:
            raise _deep()  # the keys are nodes too
        result: dict[str, YamlValue] = {}
        while self._pos < len(self._lines):
            line_indent, text = self._lines[self._pos]
            if line_indent != indent:
                break
            entry = _key_of(text)
            if entry is None:
                break
            name, tail = entry
            self._pos += 1
            result[name] = self._nested(indent, depth) if len(tail) == 0 else self._inline(tail, depth + 1)
        self._finish(indent, True)
        return result

    def _nested(self, indent: int, depth: int) -> YamlValue:
        """The value on the lines after `key:`: a block indented further (or a list at the key's own indent), else null."""
        if self._pos < len(self._lines):
            next_indent, next_text = self._lines[self._pos]
            if next_indent > indent or (next_indent == indent and _is_item(next_text)):
                return self._block(next_indent, depth + 1)
        return None

    def _list(self, indent: int, depth: int) -> list[YamlValue]:
        result: list[YamlValue] = []
        while self._pos < len(self._lines):
            line_indent, text = self._lines[self._pos]
            if line_indent != indent or not _is_item(text):
                break
            rest = text[1:].lstrip(_JS_WHITESPACE)
            inner = indent + (len(text) - len(rest))
            if len(rest) == 0:
                self._pos += 1
                result.append(self._nested(indent, depth))
            elif _is_item(rest) or _key_of(rest) is not None:
                # "- key: value" or "- - x": the rest is the first line of a block that starts further in.
                self._lines[self._pos] = (inner, rest)
                result.append(self._block(inner, depth + 1))
            else:
                self._pos += 1
                result.append(self._inline(rest, depth + 1))
        self._finish(indent, False)
        return result

    def _finish(self, indent: int, is_map: bool) -> None:
        """A block ends at a line that is less indented; a map also ends at a line of its own indent that is a key, and a list
        at one that is not an item (the map around it goes on)."""
        if self._pos < len(self._lines):
            line_indent = self._lines[self._pos][0]
            if line_indent > indent or (is_map and line_indent == indent):
                raise FadenYamlError("The YAML is not laid out as a map or a list.")

    def _inline(self, text: str, depth: int) -> YamlValue:
        """The value written on a line after its key or list dash."""
        if depth > MAX_YAML_DEPTH:
            raise _deep()
        if text[0] in ("[", "{"):
            # A flow value may go on over the next lines; it takes them as it needs them, each after a space, and reads
            # nothing twice. (Starting over with each added line took quadratic time.) `ends`: where the line text and each
            # added line end.
            ends = [len(text)]
            following = self._pos

            def more() -> str | None:
                nonlocal following
                if following >= len(self._lines):
                    return None
                line = self._lines[following][1]
                following += 1
                ends.append(ends[-1] + 1 + len(line))
                return line

            flow = _Flow(text, more)
            try:
                value = flow.value(depth)
            except _EndOfFlow:
                raise FadenYamlError("A bracket in the YAML is not closed.") from None
            # The value ends on the line where its bracket closes: that line takes nothing after it, and the lines read past
            # it are not used.
            line = 0
            while ends[line] < flow.position:
                line += 1
            flow.end(ends[line])
            self._pos += line
            return value
        if text[0] in ('"', "'"):
            end = _quote_end(text, 0)
            if end < 0:
                raise FadenYamlError("A quoted value in the YAML is not closed on its line.")
            if len(text[end + 1 :].strip(_JS_WHITESPACE)) > 0:
                raise FadenYamlError("A quoted value in the YAML is followed by more text.")
            return _quoted(text[: end + 1])
        _indicator(text)
        if ": " in text or text.endswith(":"):
            raise FadenYamlError("The YAML holds a map where a value is expected.")
        return _plain(text)


def _key_of(text: str) -> tuple[str, str] | None:
    """The key and the rest of a `key: rest` line; None when the line is not one (a flow value, a list item, a scalar)."""
    if text[0] in ("[", "{") or _is_item(text):
        return None
    if text[0] in ('"', "'"):
        end = _quote_end(text, 0)
        if end < 0:
            return None
        key = _quoted(text[: end + 1])
        after = end + 1
        while after < len(text) and text[after] == " ":
            after += 1
        if after >= len(text) or text[after] != ":" or (after + 1 < len(text) and text[after + 1] != " "):
            return None
    else:
        after = -1
        for i, c in enumerate(text):
            if c == ":" and (i + 1 == len(text) or text[i + 1] == " "):
                after = i
                break
        if after <= 0:
            return None
        plain_key = text[:after].rstrip(_JS_WHITESPACE)
        _indicator(plain_key)
        key = plain_key
    return key, text[after + 1 :].strip(_JS_WHITESPACE)


def _indicator(text: str) -> None:
    """The characters a plain scalar may not start with, each with the reason."""
    first = text[0] if len(text) > 0 else ""
    if first == "&":
        raise FadenYamlError("YAML anchors (&name) are not allowed.")
    if first == "*":
        raise FadenYamlError("YAML aliases (*name) are not allowed.")
    if first == "!":
        raise FadenYamlError("YAML tags (!tag) are not allowed.")
    if first in ("|", ">"):
        raise FadenYamlError("YAML block scalars (| and >) are not read; write the value on one line.")
    if first == "?" and (len(text) == 1 or text[1] == " "):
        raise FadenYamlError("YAML complex keys are not allowed.")
    if first in ("%", "@", "`"):
        raise FadenYamlError("The YAML holds a character that may not start a value.")


def _quote_end(text: str, start: int) -> int:
    """The index of the quote that closes the one at `start`; -1 when there is none."""
    return _quote_scan(text, start, start + 1)[0]


def _quote_scan(text: str, start: int, from_: int) -> tuple[int, int]:
    """Looks for the end of the quoted scalar that starts at `start`, from `from_` on: the first is its closing quote, or -1 when
    the text ends first; the second is where to go on once more text is added (past an escaped character, so nothing is read
    twice)."""
    quote = text[start]
    i = from_
    while i < len(text):
        if quote == '"' and text[i] == "\\":
            i += 1
        elif text[i] == quote:
            if quote == "'" and i + 1 < len(text) and text[i + 1] == "'":
                i += 2  # '' is a quote in a single-quoted scalar
                continue
            return i, i + 1
        i += 1
    return -1, i


def _quoted(token: str) -> str:
    inner = token[1:-1]
    if token[0] == "'":
        return inner.replace("''", "'")
    result: list[str] = []
    i = 0
    while i < len(inner):
        c = inner[i]
        if c != "\\":
            result.append(c)
            i += 1
            continue
        i += 1
        if i >= len(inner):
            raise FadenYamlError("A quoted value in the YAML ends in a backslash.")
        e = inner[i]
        simple = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"', "\\": "\\", "/": "/", " ": " "}
        if e in simple:
            result.append(simple[e])
        elif e in ("x", "u"):
            digits = 2 if e == "x" else 4
            decoded = _hex_escape(inner, i, digits)
            if decoded is None:
                raise FadenYamlError("A quoted value in the YAML holds an escape that is not read.")
            result.append(decoded)
            i += digits
        else:
            raise FadenYamlError("A quoted value in the YAML holds an escape that is not read.")
        i += 1
    # PARITY: TypeScript's `\u` escapes are UTF-16 code units: a pair is one character there, and so here; a lone surrogate,
    # which a JavaScript string keeps and its UTF-8 encoder writes as U+FFFD, is U+FFFD here at once.
    text = "".join(result).encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    _check_characters(text)
    return text


def _hex_escape(text: str, index: int, digits: int) -> str | None:
    """The character `digits` hex digits after the `x` or `u` at `index` stand for; None when they are not there or not hex."""
    if index + digits >= len(text):
        return None
    hex_digits = text[index + 1 : index + 1 + digits]
    if _HEX.fullmatch(hex_digits) is None:
        return None
    return chr(int(hex_digits, 16))


def _plain(text: str) -> YamlValue:
    """A plain scalar as PyYAML's safe loader resolves it (YAML 1.1): null, a boolean, an integer, else the text."""
    if text in ("~", "null", "Null", "NULL"):
        return None
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    number = _integer(text)
    return number if number is not None else text


def _integer(text: str) -> int | None:
    s = text.replace("_", "")
    if len(s) == 0 or text[0] == "_" or text[-1] == "_":
        return None
    negative = s[0] == "-"
    digits = s[1:] if s[0] in ("-", "+") else s
    if len(digits) == 0:
        return None
    if len(digits) > 2 and digits[0] == "0" and digits[1] in ("x", "X"):
        hex_digits = digits[2:]
        # .NET's hexadecimal parse of a long: up to 16 digits, the top bit is the sign.
        if _HEX_LONG.fullmatch(hex_digits) is None:
            return None
        value = int(hex_digits, 16)
        value = ((value + (1 << 63)) % (1 << 64)) - (1 << 63)
    elif len(digits) > 1 and digits[0] == "0":
        # Octal, as YAML 1.1 reads a leading zero; 09 is not a number there.
        value = 0
        for c in digits:
            if c < "0" or c > "7" or value > _LONG_MAX // 8 - 1:
                return None
            value = value * 8 + (ord(c) - 48)
    else:
        if _DECIMAL.fullmatch(digits) is None or len(digits) > _LONG_DIGITS:
            return None  # longer than a long (and Python's int() refuses very long texts): the text stays text
        value = int(digits)
        if value > _LONG_MAX:
            return None
    return -value if negative else value


class _EndOfFlow(Exception):  # noqa: N818 - TypeScript's `EndOfFlow`
    """A flow value ran into the end of its text: it may go on in the next line."""


class _Flow:
    """A flow collection (`[a, b]`, `{k: v}`). Where its text ends inside it, `more` gives the next line, which comes after a
    space; None: there is none. The text read so far is never read again."""

    def __init__(self, text: str, more: Callable[[], str | None] | None = None) -> None:
        self._text = text
        self._at = 0
        self._more = more

    @property
    def position(self) -> int:
        """Where the value read so far ends."""
        return self._at

    def end(self, limit: int | None = None) -> None:
        """Nothing but spaces and tabs may follow the value up to `limit` (the end of its line; default: of the text)."""
        self._space()
        if self._at < (len(self._text) if limit is None else limit):
            raise FadenYamlError("A flow value in the YAML is followed by more text.")

    def _grow(self) -> bool:
        """Adds the next lines, at least as much text as there is already (so the text is copied a bounded number of times), or
        all that are left; False when none is left."""
        if self._more is None:
            return False
        added: list[str] = []
        size = 0
        want = max(len(self._text), 64)
        while size < want:
            line = self._more()
            if line is None:
                break
            added.append(" " + line)
            size += 1 + len(line)
        if size == 0:
            return False
        self._text += "".join(added)
        return True

    def _space_or_more(self) -> bool:
        """Skips spaces and tabs; at the end of the text it adds lines first. Then False when the text has ended."""
        self._space()
        while self._at >= len(self._text):
            if not self._grow():
                return False
            self._space()
        return True

    def _space(self) -> None:
        while self._at < len(self._text) and self._text[self._at] in (" ", "\t"):
            self._at += 1

    def value(self, depth: int) -> YamlValue:  # noqa: PLR0915
        if depth > MAX_YAML_DEPTH:
            raise _deep()
        if not self._space_or_more():
            raise _EndOfFlow
        c = self._text[self._at]
        if c == "[":
            self._at += 1
            items: list[YamlValue] = []
            while True:
                if not self._space_or_more():
                    raise _EndOfFlow
                if self._text[self._at] == "]":
                    self._at += 1
                    return items
                items.append(self.value(depth + 1))
                self._separator("]")
        if c == "{":
            self._at += 1
            mapping: dict[str, YamlValue] = {}
            while True:
                if not self._space_or_more():
                    raise _EndOfFlow
                if self._text[self._at] == "}":
                    self._at += 1
                    return mapping
                key = self.value(depth + 1)
                if not isinstance(key, str):
                    raise FadenYamlError("A key in a flow map of the YAML is not text.")
                if self._space_or_more() and self._text[self._at] == ":":
                    self._at += 1
                    mapping[key] = self.value(depth + 1)
                else:
                    mapping[key] = None
                self._separator("}")
        if c in ('"', "'"):
            end, following = _quote_scan(self._text, self._at, self._at + 1)
            while end < 0:
                if not self._grow():
                    raise _EndOfFlow
                end, following = _quote_scan(self._text, self._at, following)
            token = self._text[self._at : end + 1]
            self._at = end + 1
            return _quoted(token)
        start = self._at
        while True:
            text = self._text
            while self._at < len(text) and text[self._at] not in (",", "]", "}"):
                if text[self._at] == ":" and (self._at + 1 == len(text) or text[self._at + 1] in (" ", ",", "]", "}")):
                    break
                self._at += 1
            # a scalar at the end of the text goes on in the next line (a ":" there ends it: the next line comes after a space)
            if self._at < len(self._text) or not self._grow():
                break
        scalar = self._text[start : self._at].strip(_JS_WHITESPACE)
        if len(scalar) == 0:
            return None
        _indicator(scalar)
        return _plain(scalar)

    def _separator(self, close: str) -> None:
        if not self._space_or_more():
            raise _EndOfFlow
        if self._text[self._at] == ",":
            self._at += 1
        elif self._text[self._at] != close:
            raise FadenYamlError("A flow value in the YAML is not laid out as a list or a map.")
