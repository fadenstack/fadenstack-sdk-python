"""The text a reader sees of HTML and Markdown -- what someone copies out of the editor, the mail or the rendered page -- so a
record of markup is found by the words people copy (`RecordRequest.text_sha256`) and an edit is judged by its words, not its
tags. Both SDKs extract it the same way; `reader-text-vectors.json` is the test.

HTML: comments and the contents of `script`, `style`, `template`, `head` and `title` go; block elements (`p`, `div`, `br`,
`li`, headings, table rows and cells, ...) become line breaks; every other tag goes without a trace; entities are decoded
(HTML 4's named entities and `&apos;`, decimal and hex references; an unknown one stays as it is).

Markdown, as a renderer shows it: front matter goes; fenced code keeps its lines and loses its fences; heading, emphasis
(`*`, `_`, `~`, matched as pairs), list, task and quote markers go; inline code keeps its text; a link keeps its text and an
image its alt text; reference definitions, thematic breaks and table delimiter rows go, table cells are separated by white
space; backslash escapes are resolved; HTML inside is read as HTML is. Lines are read one by one: emphasis across a line
break, indented code and HTML blocks are read as plain lines.

TypeScript: @fadenstack/provenance readerText.ts. .NET: ReaderText.

PARITY: positions (`HtmlPiece.start` and `end`) and the Markdown scanner's indexes count code points here and UTF-16 units in
TypeScript; the two agree for text inside the Basic Multilingual Plane, which the shared vectors are. A Markdown delimiter run
next to a character outside it is classified by its code point here (TypeScript sees a surrogate half). `\\p{P}` is
`unicodedata`'s category P*, which can lag or lead JavaScript's Unicode version by a release.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from itertools import accumulate
from typing import Final, Literal, Protocol, cast

from fadenstack.client import normalize_text, text_sha256
from fadenstack.provenance.content import bare_type
from fadenstack.provenance.linear_scan import is_delimiter_row, strip_heading_close

__all__ = [
    "DROPPED",
    "VOID",
    "HtmlPiece",
    "HtmlTagHook",
    "decode_html_entities",
    "has_reader_text",
    "html_text",
    "is_block_element",
    "markdown_text",
    "reader_text",
    "reader_text_sha256",
    "scan_html",
    "text_of_html",
]

_BOM: Final = "\ufeff"
_HTML_TYPES: Final = frozenset({"text/html", "application/xhtml+xml"})
_MARKDOWN_TYPES: Final = frozenset({"text/markdown", "text/x-markdown"})


def has_reader_text(media_type: str) -> bool:
    """Whether content of this media type has a reader's text other than itself: HTML, XHTML and Markdown."""
    kind = bare_type(media_type)
    return kind in _HTML_TYPES or kind in _MARKDOWN_TYPES


MAX_READER_TEXT_LENGTH: Final = 1_000_000
"""The longest markup read for its reader's text, in UTF-16 code units (TypeScript's `length`): a longer text is not read, so a
text's size bounds the time it takes (Compliance's blind review, 22 Dec). Every SDK uses the same number."""


def _utf16_length(text: str) -> int:
    """How many UTF-16 code units `text` has: a character outside the Basic Multilingual Plane counts two, as in TypeScript."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _too_long(text: str) -> bool:
    """Whether markup is longer than `MAX_READER_TEXT_LENGTH` UTF-16 code units (and so is not read)."""
    if len(text) > MAX_READER_TEXT_LENGTH:
        return True
    return len(text) * 2 > MAX_READER_TEXT_LENGTH and _utf16_length(text) > MAX_READER_TEXT_LENGTH


def reader_text(text: str, media_type: str) -> str:
    """The text a reader sees of `text`: of HTML and Markdown as `html_text` and `markdown_text` read it, anything else as it
    is. Markup longer than a million UTF-16 code units is not read: it comes back as it is."""
    if _too_long(text):
        return text
    kind = bare_type(media_type)
    if kind in _HTML_TYPES:
        return html_text(text)
    if kind in _MARKDOWN_TYPES:
        return markdown_text(text)
    return text


async def reader_text_sha256(text: str, media_type: str) -> str | None:
    """For HTML and Markdown: SHA-256 of the text a reader sees, normalised as content is hashed (`text_sha256`), hex -- the
    record request's `text_sha256`. None for any other media type, and for markup with no text to read or longer than a million
    UTF-16 code units (it is not read)."""
    if not has_reader_text(media_type) or _too_long(text):
        return None
    plain = normalize_text(reader_text(text, media_type))
    return await text_sha256(plain) if plain else None


# -- HTML -----------------------------------------------------------------------------------------------------------------

DROPPED: Final = frozenset({"script", "style", "template", "head", "title"})
"""Elements whose content no reader sees."""

VOID: Final = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)
"""Elements that never have content or an end tag."""

_BLOCKS: Final = frozenset(
    {
        "address", "article", "aside", "blockquote", "body", "br", "caption", "center", "dd", "details", "dialog", "dir", "div",
        "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hgroup",
        "hr", "html", "legend", "li", "main", "menu", "nav", "ol", "option", "p", "pre", "section", "summary", "table", "tbody",
        "td", "tfoot", "th", "thead", "tr", "ul",
    }
)  # fmt: skip
"""Elements that start a line of their own."""


def is_block_element(name: str) -> bool:
    """Whether an element (by its name in lower case) is a block: it starts a line of its own and holds lines. `br` is a line
    break, not a block."""
    return name in _BLOCKS and name != "br"


def html_text(html: str) -> str:
    """The plain text of HTML: what a reader sees, with a line break for each block element (see the module's notes)."""
    return text_of_html(html[1:] if html.startswith(_BOM) else html)


class HtmlTagHook(Protocol):
    """Told each tag `text_of_html` reads (but those of dropped elements): to follow which element the text is in."""

    @property
    def keeping(self) -> bool:
        """Whether the text from here to the next tag is kept."""
        ...

    def tag(self, name: str, closing: bool, attributes: str, self_closing: bool) -> None:
        """A tag: its name in lower case, whether it is an end tag, its attributes as written, whether it closes itself
        (`/>`)."""
        ...


@dataclass(frozen=True, slots=True)
class HtmlPiece:
    """A piece of HTML as `scan_html` reads it, from `start` to `end`: text, a comment (or a doctype, CDATA, a processing
    instruction), an element's start or end tag (its name in lower case, its attributes as written), or a dropped element
    whole (`script`, `style`, ...: its start tag to its end tag). `name` is set for `dropped` and `tag`; `closing`,
    `attributes` and `self_closing` for `tag`."""

    kind: Literal["text", "comment", "dropped", "tag"]
    start: int
    end: int
    name: str = ""
    closing: bool = False
    attributes: str = ""
    self_closing: bool = False


def text_of_html(html: str, hook: HtmlTagHook | None = None) -> str:
    """The reader's text of HTML; with a `hook`, only the text it keeps (line breaks for blocks always: they are white
    space)."""
    out: list[str] = []

    def visit(piece: HtmlPiece) -> None:
        if piece.kind == "text":
            if hook is None or hook.keeping:
                out.append(decode_html_entities(html[piece.start : piece.end]))
        elif piece.kind == "tag":
            if hook is not None:
                hook.tag(piece.name, piece.closing, piece.attributes, piece.self_closing)
            if piece.name in _BLOCKS:
                out.append("\n")

    scan_html(html, visit)
    return "".join(out)


_LOWER: Final = {c: c + 32 for c in range(0x41, 0x5B)}


def _ascii_lower(name: str) -> str:
    """A tag name in lower case: ASCII letters only, so both SDKs agree on every name."""
    return name.translate(_LOWER)


def _is_ascii_letter(c: str) -> bool:
    return ("A" <= c <= "Z") or ("a" <= c <= "z")


def _is_html_space(c: str) -> bool:
    """HTML's white space: tab, line feed, form feed, carriage return, space."""
    return c in ("\t", "\n", "\f", "\r", " ")


def _ends_tag_name(c: str) -> bool:
    return _is_html_space(c) or c in ("/", ">")


def _tag_end(html: str, start: int) -> int:
    """Just after the `>` of a tag whose attributes start at `start` (a `>` in a quoted value does not end it); -1 for none."""
    quote = ""
    equals = False
    for k in range(start, len(html)):
        c = html[k]
        if quote:
            if c == quote:
                quote = ""
        elif c == ">":
            return k + 1
        elif c == "=":
            equals = True
        elif equals and c in ('"', "'"):
            quote = c
            equals = False
        elif not _is_html_space(c):
            equals = False
    return -1


def _tag_ends(html: str) -> list[int]:
    """`_tag_end` for every start at once, read from the end: element k is `_tag_end(html, k)`. The scan's state at a place (in a
    quote, or after an `=`) decides the rest, so each state's answer at k follows from the answers at k + 1."""
    n = len(html)
    plain = [-1] * (n + 1)  # no quote open and no "=" before: the state `_tag_end` starts in
    after_equals = in_double = in_single = -1  # the other states' answers, at k + 1
    for k in range(n - 1, -1, -1):
        c = html[k]
        following = plain[k + 1]
        if c == ">":
            p = e = k + 1
        elif c == "=":
            p = e = after_equals
        elif c == '"':
            p, e, in_double = following, in_double, following
        elif c == "'":
            p, e, in_single = following, in_single, following
        elif c in _HTML_SPACES:
            p, e = following, after_equals
        else:
            p = e = following
        after_equals = e
        plain[k] = p
    return plain


_HTML_SPACES: Final = frozenset("\t\n\f\r ")
_TAG_NAME_END: Final = re.compile(r"[\t\n\f\r />]")


def _after_end_tag(html: str, name: str, start: int) -> int:
    """Just after the end tag `</name ...>` from `start` on, ignoring ASCII case; the text's end when there is none."""
    k = html.find("</", start)
    while k >= 0:
        at = k + 2 + len(name)
        if _ascii_lower(html[k + 2 : at]) == name and (at >= len(html) or _ends_tag_name(html[at])):
            gt = html.find(">", at)
            return len(html) if gt < 0 else gt + 1
        k = html.find("</", k + 2)
    return len(html)


def scan_html(html: str, visit: Callable[[HtmlPiece], None]) -> None:  # noqa: PLR0915
    """HTML in pieces, in order and covering all of it, as the reader's text reads it."""
    n = len(html)
    text = 0  # where the text not yet visited starts
    # Each "<" that is not a tag would otherwise read on to the end again: `last_gt` ends the search for a ">" at once,
    # `name_from` and `name_to` keep where the last tag name read ends (a "<" inside it ends there too), and `ends` gives where
    # each tag closes once one was never closed. The TypeScript and .NET SDKs read tags the same way.
    last_gt = html.rfind(">")
    name_from = name_to = -1
    ends: list[int] | None = None

    def flush(end: int) -> None:
        if end > text:
            visit(HtmlPiece("text", text, end))

    i = html.find("<")
    while i >= 0:
        if html.startswith("<!--", i):
            flush(i)
            close = html.find("-->", i + 4)
            end = n if close < 0 else close + 3
            visit(HtmlPiece("comment", i, end))
            i = text = end
            i = html.find("<", i)
            continue
        following = html[i + 1] if i + 1 < n else ""
        if following in ("!", "?"):
            # <!DOCTYPE ...>, <![CDATA[...]]>, <?xml ...?>: to the next ">"
            close = -1 if i + 2 > last_gt else html.find(">", i + 2)
            if close < 0:
                i = html.find("<", i + 1)
                continue
            flush(i)
            visit(HtmlPiece("comment", i, close + 1))
            i = text = close + 1
            i = html.find("<", i)
            continue
        closing = following == "/"
        name_at = i + 2 if closing else i + 1
        if name_at >= n or not _is_ascii_letter(html[name_at]):
            i = html.find("<", i + 1)  # a "<" in the text
            continue
        if name_from < name_at < name_to:
            j = name_to
        else:
            found = _TAG_NAME_END.search(html, name_at)
            j = n if found is None else found.start()
            name_from, name_to = name_at, j
        close = _tag_end(html, j) if ends is None else ends[j]
        if close < 0:
            if ends is None:
                ends = _tag_ends(html)
            i = html.find("<", i + 1)  # never closed: text
            continue
        flush(i)
        name = _ascii_lower(html[name_at:j])
        self_closing = html[close - 2] == "/"
        if not closing and name in DROPPED and not self_closing:
            end = _after_end_tag(html, name, close)
            visit(HtmlPiece("dropped", i, end, name=name))
            i = text = end
            i = html.find("<", i)
            continue
        visit(HtmlPiece("tag", i, close, name=name, closing=closing, attributes=html[j : close - 1], self_closing=self_closing))
        i = text = close
        i = html.find("<", i)
    flush(n)


_ENTITY_TABLE: Final = (
    "quot 34 amp 38 apos 39 lt 60 gt 62 nbsp 160 iexcl 161 cent 162 pound 163 curren 164 yen 165 brvbar 166 sect 167 uml 168 "
    "copy 169 ordf 170 laquo 171 not 172 shy 173 reg 174 macr 175 deg 176 plusmn 177 sup2 178 sup3 179 acute 180 micro 181 "
    "para 182 middot 183 cedil 184 sup1 185 ordm 186 raquo 187 frac14 188 frac12 189 frac34 190 iquest 191 Agrave 192 "
    "Aacute 193 Acirc 194 Atilde 195 Auml 196 Aring 197 AElig 198 Ccedil 199 Egrave 200 Eacute 201 Ecirc 202 Euml 203 "
    "Igrave 204 Iacute 205 Icirc 206 Iuml 207 ETH 208 Ntilde 209 Ograve 210 Oacute 211 Ocirc 212 Otilde 213 Ouml 214 "
    "times 215 Oslash 216 Ugrave 217 Uacute 218 Ucirc 219 Uuml 220 Yacute 221 THORN 222 szlig 223 agrave 224 aacute 225 "
    "acirc 226 atilde 227 auml 228 aring 229 aelig 230 ccedil 231 egrave 232 eacute 233 ecirc 234 euml 235 igrave 236 "
    "iacute 237 icirc 238 iuml 239 eth 240 ntilde 241 ograve 242 oacute 243 ocirc 244 otilde 245 ouml 246 divide 247 "
    "oslash 248 ugrave 249 uacute 250 ucirc 251 uuml 252 yacute 253 thorn 254 yuml 255 OElig 338 oelig 339 Scaron 352 "
    "scaron 353 Yuml 376 fnof 402 circ 710 tilde 732 Alpha 913 Beta 914 Gamma 915 Delta 916 Epsilon 917 Zeta 918 Eta 919 "
    "Theta 920 Iota 921 Kappa 922 Lambda 923 Mu 924 Nu 925 Xi 926 Omicron 927 Pi 928 Rho 929 Sigma 931 Tau 932 Upsilon 933 "
    "Phi 934 Chi 935 Psi 936 Omega 937 alpha 945 beta 946 gamma 947 delta 948 epsilon 949 zeta 950 eta 951 theta 952 "
    "iota 953 kappa 954 lambda 955 mu 956 nu 957 xi 958 omicron 959 pi 960 rho 961 sigmaf 962 sigma 963 tau 964 "
    "upsilon 965 phi 966 chi 967 psi 968 omega 969 thetasym 977 upsih 978 piv 982 ensp 8194 emsp 8195 thinsp 8201 "
    "zwnj 8204 zwj 8205 lrm 8206 rlm 8207 ndash 8211 mdash 8212 lsquo 8216 rsquo 8217 sbquo 8218 ldquo 8220 rdquo 8221 "
    "bdquo 8222 dagger 8224 Dagger 8225 bull 8226 hellip 8230 permil 8240 prime 8242 Prime 8243 lsaquo 8249 rsaquo 8250 "
    "oline 8254 frasl 8260 euro 8364 image 8465 weierp 8472 real 8476 trade 8482 alefsym 8501 larr 8592 uarr 8593 "
    "rarr 8594 darr 8595 harr 8596 crarr 8629 lArr 8656 uArr 8657 rArr 8658 dArr 8659 hArr 8660 forall 8704 part 8706 "
    "exist 8707 empty 8709 nabla 8711 isin 8712 notin 8713 ni 8715 prod 8719 sum 8721 minus 8722 lowast 8727 radic 8730 "
    "prop 8733 infin 8734 ang 8736 and 8743 or 8744 cap 8745 cup 8746 int 8747 there4 8756 sim 8764 cong 8773 asymp 8776 "
    "ne 8800 equiv 8801 le 8804 ge 8805 sub 8834 sup 8835 nsub 8836 sube 8838 supe 8839 oplus 8853 otimes 8855 perp 8869 "
    "sdot 8901 lceil 8968 rceil 8969 lfloor 8970 rfloor 8971 lang 9001 rang 9002 loz 9674 spades 9824 clubs 9827 "
    "hearts 9829 diams 9830"
)
"""HTML 4's named entities and `apos`, by name and code point; the .NET SDK has the same table."""


@cache
def _named_entities() -> dict[str, str]:
    parts = _ENTITY_TABLE.split(" ")
    return {parts[k]: chr(int(parts[k + 1])) for k in range(0, len(parts), 2)}


_ENTITY: Final = re.compile(r"&(?:#([0-9]{1,7})|#[xX]([0-9a-fA-F]{1,6})|([A-Za-z][A-Za-z0-9]{0,31}));")


def _entity(found: re.Match[str]) -> str:
    whole = found.group(0)
    name = found.group(3)
    if name is not None:
        return _named_entities().get(name, whole)
    dec = found.group(1)
    code = int(dec, 10) if dec is not None else int(found.group(2), 16)
    return chr(code) if 0 < code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF else whole


def decode_html_entities(text: str) -> str:
    """Text with its character references decoded: the named ones of HTML 4 (and `&apos;`, case as written), decimal and hex
    ones up to U+10FFFF but surrogates and U+0000. Anything else stays as it is."""
    if "&" not in text:
        return text
    return _ENTITY.sub(_entity, text)


# -- Markdown -------------------------------------------------------------------------------------------------------------

_LINE_BREAK: Final = re.compile(r"\r\n|\r|\n")
_BLANK: Final = re.compile(r"[ \t]*")  # fullmatch
_QUOTE: Final = re.compile(r" {0,3}> ?")
_FENCE: Final = re.compile(r"[ \t]*(`{3,}|~{3,})(.*)\Z", re.DOTALL)
_DEFINITION: Final = re.compile(
    r" {0,3}\[([^\]^][^\]]*)\]:[ \t]*[^ \t]+(?:[ \t]+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?[ \t]*"
)  # fullmatch
_THEMATIC_BREAK: Final = re.compile(r" {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*")  # fullmatch
_SETEXT_UNDERLINE: Final = re.compile(r" {0,3}=+[ \t]*")  # fullmatch
_HEADING: Final = re.compile(r" {0,3}#{1,6}(?:[ \t]+|\Z)")
_BULLET: Final = re.compile(r"[ \t]*[-*+](?:[ \t]+|\Z)")
_ORDERED: Final = re.compile(r"[ \t]*([0-9]{1,9})[.)](?:[ \t]+|\Z)")
_TASK: Final = re.compile(r"\[[ xX]\](?:[ \t]+|\Z)")
_INDENTED: Final = re.compile(r"[ \t]")

_LineKind = Literal["text", "code", "drop", "row"]
_LineState = Literal["start", "blank", "paragraph", "list", "other"]
"""What the line before was, for the rules that depend on it (an underline, an ordered list after a paragraph)."""


@dataclass(frozen=True, slots=True)
class _Segment:
    """A piece of the text: markup is read as HTML afterwards, a literal (code, an escaped character) stays as it is."""

    literal: bool
    text: str


_NEWLINE: Final = _Segment(literal=False, text="\n")
_CELL: Final = _Segment(literal=False, text="\t")


@dataclass(slots=True)
class _Fence:
    char: str
    length: int
    depth: int


def markdown_text(markdown: str) -> str:  # noqa: PLR0915
    """The plain text of Markdown, as a renderer shows it (see the module's notes)."""
    lines = _LINE_BREAK.split(markdown[1:] if markdown.startswith(_BOM) else markdown)
    if lines[0] == "---":
        close = next((k for k, line in enumerate(lines) if k > 0 and line in ("---", "...")), -1)
        if close > 0:
            lines = lines[close + 1 :]
    kinds: list[_LineKind] = ["text"] * len(lines)
    bodies: list[str] = []
    definitions: set[str] = set()

    # Quotes, fenced code and reference definitions.
    fence: _Fence | None = None
    for k, raw in enumerate(lines):
        line = raw
        if fence is not None:
            # The markers are read in place, so a line of many is not copied once per marker (Compliance's blind review, 22 Dec).
            d = inside = 0
            q = _QUOTE.match(line)
            while d < fence.depth and q is not None:
                inside = q.end()
                d += 1
                q = _QUOTE.match(line, inside)
            line = line[inside:]
            close_fence = _FENCE.match(line)
            if (
                close_fence is not None
                and close_fence.group(1)[0] == fence.char
                and len(close_fence.group(1)) >= fence.length
                and _BLANK.fullmatch(close_fence.group(2))
            ):
                kinds[k] = "drop"
                fence = None
            else:
                kinds[k] = "code"
            bodies.append(line)
            continue
        depth = at = 0
        q = _QUOTE.match(line)
        while q is not None:
            at = q.end()
            depth += 1
            q = _QUOTE.match(line, at)
        line = line[at:]
        bodies.append(line)
        opening = _FENCE.match(line)
        if opening is not None and not (opening.group(1)[0] == "`" and "`" in opening.group(2)):
            kinds[k] = "drop"
            fence = _Fence(opening.group(1)[0], len(opening.group(1)), depth)
            continue
        definition = _DEFINITION.fullmatch(line)
        if definition is not None:
            kinds[k] = "drop"
            definitions.add(_label_of(definition.group(1)))

    # Tables: a header row, a delimiter row, and the rows after it.
    for k in range(1, len(lines)):
        if kinds[k] != "text" or kinds[k - 1] != "text":
            continue
        if not is_delimiter_row(bodies[k]) or "|" not in bodies[k] or not _has_pipe(bodies[k - 1]):
            continue
        kinds[k - 1] = "row"
        kinds[k] = "drop"
        r = k + 1
        while r < len(lines) and kinds[r] == "text" and not _BLANK.fullmatch(bodies[r]) and _has_pipe(bodies[r]):
            kinds[r] = "row"
            r += 1

    defined = _Definitions(definitions)
    segments: list[_Segment] = []
    previous = cast("_LineState", "start")
    for k in range(len(lines)):
        body = bodies[k]
        kind = kinds[k]
        if kind == "code":
            segments.extend((_Segment(literal=True, text=body), _NEWLINE))
            previous = "other"
            continue
        if kind == "drop":
            previous = "other"
            continue
        if kind == "row":
            for cell in _table_cells(body):
                _inline(cell, defined, segments)
                segments.append(_CELL)
            segments.append(_NEWLINE)
            previous = "other"
            continue
        if _BLANK.fullmatch(body):
            segments.append(_NEWLINE)
            previous = "blank"
            continue
        if _THEMATIC_BREAK.fullmatch(body) or (_SETEXT_UNDERLINE.fullmatch(body) and previous == "paragraph"):
            previous = "other"
            continue
        now: _LineState = "list" if previous == "list" and _INDENTED.match(body) else "paragraph"
        heading = _HEADING.match(body)
        if heading is not None:
            body = strip_heading_close(body[heading.end() :])
            now = "other"
        else:
            bullet = _BULLET.match(body)
            ordered = None if bullet is not None else _ORDERED.match(body)
            marker = bullet
            if marker is None and ordered is not None and (int(ordered.group(1)) == 1 or previous != "paragraph"):
                marker = ordered
            if marker is not None:
                body = body[marker.end() :]
                task = _TASK.match(body)
                if task is not None:
                    body = body[task.end() :]
                now = "list"
        _inline(body, defined, segments)
        segments.append(_NEWLINE)
        previous = now

    out: list[str] = []
    markup: list[str] = []
    for segment in segments:
        if segment.literal:
            out.append(text_of_html("".join(markup)) + segment.text)
            markup = []
        else:
            markup.append(segment.text)
    return "".join(out) + text_of_html("".join(markup))


def _label_of(label: str) -> str:
    """A reference label as definitions and references are matched: white space runs one space, trimmed, in lower case."""
    return re.sub(r"^ | \Z", "", re.sub(r"[ \t]+", " ", label)).lower()


def _has_pipe(line: str) -> bool:
    """Whether a line has a `|` that is not escaped."""
    return any(c == "|" and (i == 0 or line[i - 1] != "\\") for i, c in enumerate(line))


def _table_cells(row: str) -> list[str]:
    """A table row's cells, as GFM splits them: the outer pipes go, every other `|` that is not escaped separates two cells
    (inside code too), and `\\|` is a `|` in its cell."""
    s = row.strip(" \t")
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells: list[str] = []
    cell: list[str] = []
    i = 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            cell.append("|")
            i += 1
        elif s[i] == "|":
            cells.append("".join(cell))
            cell = []
        else:
            cell.append(s[i])
        i += 1
    cells.append("".join(cell))
    return cells


@dataclass(slots=True)
class _TextToken:
    text: str


@dataclass(slots=True)
class _LiteralToken:
    text: str


@dataclass(slots=True)
class _Delimiter:
    char: str
    length: int
    open: bool
    close: bool
    matched: bool = False
    place: int = 0
    """An open run's place in the list of open runs (`_pair_emphasis`)."""
    gone: bool = False
    """An open run that a closer before it took away (`_pair_emphasis`)."""


_Token = _TextToken | _LiteralToken | _Delimiter

_ASCII_PUNCTUATION: Final = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
_SPACES: Final = frozenset(
    {
        0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x1C, 0x1D, 0x1E, 0x1F, 0x20, 0x85, 0xA0, 0x1680, 0x2000, 0x2001, 0x2002, 0x2003, 0x2004,
        0x2005, 0x2006, 0x2007, 0x2008, 0x2009, 0x200A, 0x2028, 0x2029, 0x202F, 0x205F, 0x3000,
    }
)  # fmt: skip
_AUTOLINK: Final = re.compile(r"<([A-Za-z][A-Za-z0-9+.-]{1,31}:[^\x00-\x20<>]*)>")
_EMAIL_AUTOLINK: Final = re.compile(
    r"<([A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*)>"
)


def _is_punctuation(c: str) -> bool:
    return c in _ASCII_PUNCTUATION or unicodedata.category(c).startswith("P")


def _is_space(c: str) -> bool:
    """White space as hashing counts it."""
    return ord(c) in _SPACES


def _inline(line: str, definitions: _Definitions, segments: list[_Segment]) -> None:
    """One line's inline Markdown, as segments: emphasis that pairs goes, code and escapes stay as they are."""
    tokens = _tokenize(_Reading(line), 0, len(line), definitions, 0)
    _pair_emphasis(tokens)
    for t in tokens:
        if isinstance(t, _LiteralToken):
            segments.append(_Segment(literal=True, text=t.text))
        elif isinstance(t, _TextToken):
            segments.append(_Segment(literal=False, text=t.text))
        elif not t.matched:
            segments.append(_Segment(literal=False, text=t.char * t.length))


def _pair_emphasis(tokens: list[_Token]) -> None:
    """Emphasis: a closing run takes the nearest opening run of its character, and the openers after that one go; runs that pair
    go, the others stay text. Each character keeps its own stack of open runs, so a closer finds its opener without passing the
    other characters' runs (many "*" openers and then many "_" closers took time growing with the product of their numbers)."""
    openers: list[_Delimiter] = []  # the open runs, in order; `gone` once a closer took one before them
    by_char: dict[str, list[_Delimiter]] = {}
    for t in tokens:
        if not isinstance(t, _Delimiter):
            continue
        if t.close:
            stack = by_char.get(t.char)
            while stack and stack[-1].gone:
                stack.pop()
            if stack:
                opener = stack.pop()
                opener.matched = True
                t.matched = True
                for gone in openers[opener.place :]:
                    gone.gone = True
                del openers[opener.place :]
                continue
        if t.open:
            t.place = len(openers)
            openers.append(t)
            by_char.setdefault(t.char, []).append(t)


@dataclass(slots=True)
class _Definitions:
    """The labels of a text's reference definitions, and the length of the longest."""

    labels: set[str]
    longest: int = 0

    def __post_init__(self) -> None:
        self.longest = max(map(len, self.labels), default=0)


_BACKTICK_RUN: Final = re.compile(r"`+")


class _Reading:
    """One text as `_tokenize` reads it, with what one pass over it found, so that no search reads the text again and again
    (Compliance's blind review, 22 Dec): where each run of backticks is, the brackets' pairs, and the characters other than
    spaces and tabs before each place."""

    __slots__ = ("_pairs", "_runs", "_solid", "text")

    def __init__(self, text: str) -> None:
        self.text = text
        self._runs: dict[int, list[int]] | None = None
        self._pairs: dict[str, dict[int, int]] = {}
        self._solid: list[int] | None = None

    def backticks(self, start: int, length: int, stop: int) -> int:
        """Where the next run of exactly `length` backticks from `start` (and before `stop`) starts, or -1. `start` is never
        inside a run: it is just after the opening run."""
        if self._runs is None:
            runs: dict[int, list[int]] = {}
            for run in _BACKTICK_RUN.finditer(self.text):
                runs.setdefault(run.end() - run.start(), []).append(run.start())
            self._runs = runs
        starts = self._runs.get(length)
        if not starts:
            return -1
        k = bisect_left(starts, start)
        return starts[k] if k < len(starts) and starts[k] < stop else -1

    def matching(self, at: int, opener: str, closer: str) -> int:
        """The `closer` that closes the `opener` at `at`, nested pairs and escaped characters skipped; -1 for none."""
        s = self.text
        run = 0
        while at - run - 1 >= 0 and s[at - run - 1] == "\\":
            run += 1
        if run % 2 == 1:
            return _scan(s, at, opener, closer)
        pairs = self._pairs.get(opener)
        if pairs is None:
            pairs = self._pairs[opener] = _pairs(s, opener, closer)
        return pairs.get(at, -1)

    def solid(self, start: int, stop: int) -> int:
        """How many characters other than spaces and tabs the text has from `start` to `stop`."""
        if self._solid is None:
            self._solid = [0, *accumulate(0 if c in (" ", "\t") else 1 for c in self.text)]
        return self._solid[stop] - self._solid[start]


MAX_LINK_DEPTH: Final = 32
"""How deep link text is read for links inside it; deeper link text is read as text (and the stack stays small)."""


_INLINE: Final = re.compile(r"[\\`<!\[*_~]")
"""The characters inline Markdown can start at; the text between them is read as it is."""


def _tokenize(reading: _Reading, start: int, stop: int, definitions: _Definitions, depth: int) -> list[_Token]:  # noqa: PLR0915
    """The inline Markdown of the reading's text from `start` to `stop`, as tokens. A link's text is read in place, as a part of
    its own that its brackets end, so nested links copy no text and one reading's tables serve every part."""
    s = reading.text
    tokens: list[_Token] = []
    text: list[str] = []

    def push() -> None:
        if text:
            tokens.append(_TextToken("".join(text)))
        text.clear()

    i = start
    while i < stop:
        special = _INLINE.search(s, i, stop)
        if special is None:
            text.append(s[i:stop])
            break
        if special.start() > i:
            text.append(s[i : special.start()])
            i = special.start()
        c = s[i]
        if c == "\\" and i + 1 < stop and s[i + 1] in _ASCII_PUNCTUATION:
            push()
            tokens.append(_LiteralToken(s[i + 1]))
            i += 2
            continue
        if c == "`":
            run = _run_of(s, i, "`", stop)
            close = reading.backticks(i + run, run, stop)
            if close < 0:
                text.append(s[i : i + run])
                i += run
                continue
            code = s[i + run : close]
            if len(code) >= 2 and code[0] == " " and code[-1] == " " and not re.fullmatch(" +", code):
                code = code[1:-1]
            push()
            tokens.append(_LiteralToken(code))
            i = close + run
            continue
        if c == "<":
            link = _AUTOLINK.match(s, i, stop) or _EMAIL_AUTOLINK.match(s, i, stop)
            if link is not None:
                push()
                tokens.append(_LiteralToken(link.group(1)))
                i += len(link.group(0))
                continue
        image = c == "!" and i + 1 < stop and s[i + 1] == "["
        if c == "[" or image:
            opening = i + 1 if image else i
            found = _link_at(reading, opening, stop, definitions)
            if found is not None:
                push()
                if depth < MAX_LINK_DEPTH:
                    tokens.extend(_tokenize(reading, opening + 1, found[0], definitions, depth + 1))
                else:
                    tokens.append(_TextToken(s[opening + 1 : found[0]]))
                i = found[1]
                continue
        if c in ("*", "_", "~"):
            run = _run_of(s, i, c, stop)
            before = s[i - 1] if i > start else " "
            after = s[i + run] if i + run < stop else " "
            left = not _is_space(after) and (not _is_punctuation(after) or _is_space(before) or _is_punctuation(before))
            right = not _is_space(before) and (not _is_punctuation(before) or _is_space(after) or _is_punctuation(after))
            push()
            tokens.append(
                _Delimiter(
                    char=c,
                    length=run,
                    open=(left and (not right or _is_punctuation(before))) if c == "_" else left,
                    close=(right and (not left or _is_punctuation(after))) if c == "_" else right,
                )
            )
            i += run
            continue
        text.append(c)
        i += 1
    push()
    return tokens


def _run_of(s: str, at: int, c: str, stop: int | None = None) -> int:
    """How many `c` in a row from `at` (to `stop`)."""
    end = len(s) if stop is None else stop
    k = at
    while k < end and s[k] == c:
        k += 1
    return k - at


def _link_at(reading: _Reading, opening: int, stop: int, definitions: _Definitions) -> tuple[int, int] | None:
    """A link at `opening` (its `[`) that ends before `stop`: inline `[text](...)`, a reference `[text][ref]` or `[text][]`,
    or `[text]` that is defined. Where its text ends (its `]`) and where the link ends."""
    s = reading.text
    close = reading.matching(opening, "[", "]")
    if close < 0 or close >= stop:
        return None
    following = s[close + 1] if close + 1 < stop else ""
    if following == "(":
        end = reading.matching(close + 1, "(", ")")
        return None if end < 0 or end >= stop else (close, end + 1)
    if following == "[":
        end = reading.matching(close + 1, "[", "]")
        if end < 0 or end >= stop:
            return None
        label = (opening + 1, close) if end == close + 2 else (close + 2, end)
        return (close, end + 1) if _defined(reading, *label, definitions) else None
    return (close, close + 1) if _defined(reading, opening + 1, close, definitions) else None


MAX_LABEL_LENGTH: Final = 999
"""The longest text that names a definition, in UTF-16 code units, as CommonMark's 999 characters of a link label: a longer one
names none, so no label is read longer than that, however long a defined label is. Every SDK uses the same number."""


def _defined(reading: _Reading, start: int, stop: int, definitions: _Definitions) -> bool:
    """Whether the reading's text from `start` to `stop` is a defined reference label. A label is never shorter than its
    characters other than spaces and tabs, so a text with more of them than the longest label is not compared: nested brackets
    would otherwise make each label copy the rest of the line; nor is a text longer than `MAX_LABEL_LENGTH`, nor one with a `]`
    (a definition's label has none, so only innermost brackets are compared, and they never overlap). The TypeScript and .NET
    SDKs read labels the same way."""
    if not definitions.labels or stop - start > MAX_LABEL_LENGTH or reading.text.find("]", start, stop) >= 0:
        return False
    if stop - start > MAX_LABEL_LENGTH // 2 and _utf16_length(reading.text[start:stop]) > MAX_LABEL_LENGTH:
        return False
    if reading.solid(start, stop) > definitions.longest:
        return False
    return _label_of(reading.text[start:stop]) in definitions.labels


def _pairs(s: str, opener: str, closer: str) -> dict[int, int]:
    """Every unescaped `opener` of `s` mapped to the `closer` that closes it, in one pass. Unclosed openers are absent."""
    pairs: dict[int, int] = {}
    stack: list[int] = []
    k = 0
    while k < len(s):
        c = s[k]
        if c == "\\":
            k += 1
        elif c == opener:
            stack.append(k)
        elif c == closer and stack:
            pairs[stack.pop()] = k
        k += 1
    return pairs


def _scan(s: str, at: int, opener: str, closer: str) -> int:
    depth = 0
    k = at
    while k < len(s):
        c = s[k]
        if c == "\\":
            k += 1
        elif c == opener:
            depth += 1
        elif c == closer:
            depth -= 1
            if depth == 0:
                return k
        k += 1
    return -1
