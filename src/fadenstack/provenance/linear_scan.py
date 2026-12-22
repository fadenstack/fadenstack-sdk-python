"""Small scanners that read a text once, from left to right. Each returns what the pattern named in its summary returned, for
every input; `tests/provenance/test_linear_scan.py` compares the two on generated strings. TypeScript: `linearScan.ts`."""

from __future__ import annotations

from typing import Final

__all__ = ["attributes_and_comments", "is_delimiter_row", "replace_tags", "strip_heading_close"]

_JS_SPACE: Final = frozenset(
    "\t\n\u000b\u000c\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
"""What `\\s` matches in a JavaScript pattern."""


def replace_tags(text: str, replacement: str) -> str:
    """`re.sub("<[^>]*>", replacement, text)`: every `<` up to the next `>` becomes `replacement`; an unclosed `<` stays."""
    parts: list[str] = []
    start = 0
    while True:
        opening = text.find("<", start)
        if opening < 0:
            break
        closing = text.find(">", opening + 1)
        if closing < 0:
            break
        parts.append(text[start:opening])
        parts.append(replacement)
        start = closing + 1
    if not parts:
        return text
    parts.append(text[start:])
    return "".join(parts)


def _skip_blank(text: str, at: int) -> int:
    while at < len(text) and text[at] in " \t":
        at += 1
    return at


def _cell(text: str, at: int) -> int:
    """The end of a delimiter cell (`:?-+:?`) that starts at `at`, else -1."""
    if text.startswith(":", at):
        at += 1
    dashes = at
    while text.startswith("-", at):
        at += 1
    if at == dashes:
        return -1
    if text.startswith(":", at):
        at += 1
    return at


def is_delimiter_row(line: str) -> bool:
    """`re.fullmatch(r"[ \\t]*\\|?[ \\t]*:?-+:?[ \\t]*(?:\\|[ \\t]*:?-+:?[ \\t]*)*\\|?[ \\t]*", line)`: a table's delimiter
    row, such as `| --- | :-: |`."""
    n = len(line)
    i = _skip_blank(line, 0)
    if line.startswith("|", i):
        i += 1
    i = _skip_blank(line, i)
    end = _cell(line, i)
    if end < 0:
        return False
    i = _skip_blank(line, end)
    while True:
        if i == n:
            return True
        if line[i] != "|":
            return False
        following = _skip_blank(line, i + 1)
        if following == n:
            return True
        end = _cell(line, following)
        if end < 0:
            return False
        i = _skip_blank(line, end)


def strip_heading_close(text: str) -> str:
    """`re.sub(r"(?:^|[ \\t]+)#+[ \\t]*\\Z", "", text, count=1)`: the closing `#` marks of a heading go, with the blanks before
    them."""
    end = len(text)
    while end > 0 and text[end - 1] in " \t":
        end -= 1
    marks = end
    while marks > 0 and text[marks - 1] == "#":
        marks -= 1
    if marks == end:
        return text
    if marks == 0:
        return ""
    start = marks
    while start > 0 and text[start - 1] in " \t":
        start -= 1
    return text[:start] if start < marks else text


def attributes_and_comments(html: str) -> list[str]:
    """What `re.finditer(r"=[<js space>]*(\\"[^\\"]*\\"|'[^']*')|<!--(.*?)-->", html, re.DOTALL)` finds, as `m.group(1) or
    m.group(2) or ""` for each match: a quoted value after `=` (with its quotes) or the inside of a comment."""
    n = len(html)
    found: list[str] = []
    comments = True
    at = 0
    while at < n:
        c = html[at]
        if c == "=":
            k = at + 1
            while k < n and html[k] in _JS_SPACE:
                k += 1
            if k < n and html[k] in "\"'":
                close = html.find(html[k], k + 1)
                if close >= 0:
                    found.append(html[k : close + 1])
                    at = close + 1
                    continue
        elif c == "<" and comments and html.startswith("<!--", at):
            close = html.find("-->", at + 4)
            if close >= 0:
                found.append(html[at + 4 : close])
                at = close + 3
                continue
            comments = False
        at += 1
    return found
