"""Marks never nest. TypeScript: `@fadenstack/provenance` `markers/htmlNesting.ts`. .NET: `HtmlAttributeMarker.SplitMarksAt`.

Marks never nest. What an agent writes later into HTML that holds an earlier mark goes beside that mark, not into it: the earlier
element is split at the place into two siblings that both carry its `data-ai-generated` and title, and the new write goes between
them as its own marked element. Every element then holds the text of exactly one record, and a record's text is read from all the
elements that carry its id (`record_text`).

An inline mark (a `span`) is split where the write goes. A block mark (a `div` around several blocks) is not split inside a line,
which would break the line in two: it first takes the form of a one-paragraph mark -- a `span` with its attribute and title around
the text of each line, the `div` left without them -- and the span at the place is split. A half with nothing in it goes, so a
write at the very start or end of a mark goes beside it.

`split_marks_in_html` does this to HTML text, as the .NET SDK's `HtmlAttributeMarker.SplitMarksAt` does
(`mark-split-vectors.json` is the test); `split_marks_at` does it to a page's DOM, and `unnest_marks` lifts a mark out of another
that an editor put it in all the same (Chrome puts what it inserts at the edge of an element inside it).

Not in an editor that draws its DOM from a model of its own (`keeps_own_model`): it redraws from the model, and what was done to
its DOM is undone, or worse, the earlier mark goes (CKEditor 5 dropped it in a live run). There a write goes in through the
editor, a mark may hold another, and a record's text is still read right: `record_text` leaves out what other records' elements
inside hold.

PARITY: the page's DOM is a browser's. `split_marks_at`, `unnest_marks` and `keeps_own_model` work on any object that has the
small surface of `DomNode`, `DomElement`, `DomText`, `DomRange` and `DomDocument` below (the W3C DOM's members, in `snake_case`),
so a host that has a DOM in Python (an HTML editor's, a test's) can use them; there is no DOM in the standard library. A text's
`length` and a range's offsets count what that DOM counts. In `split_marks_in_html`, `at` is an index into the Python string, so
it counts code points where TypeScript counts UTF-16 units; they differ only for characters outside the Basic Multilingual Plane
(most emoji), and the shared vectors have none. A place that is no place is `ValueError` (TypeScript: `RangeError`), with the same
message. The tree is walked recursively, as in TypeScript, so HTML nested deeper than Python's recursion limit (about a thousand
elements) fails with `RecursionError`.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Protocol, TypeAlias, TypeVar, cast

from fadenstack.client import normalize_text, text_sha256
from fadenstack.provenance.content import JS_SPACE
from fadenstack.provenance.markers.html_attribute import (
    AI_GENERATED_ATTRIBUTE,
    TagAttribute,
    VisibleLabelKind,
    mark_of,
    tag_attributes,
)
from fadenstack.provenance.reader_text import DROPPED, VOID, HtmlPiece, is_block_element, scan_html, text_of_html
from fadenstack.provenance.titles import TitleTemplate, record_id_in_title, title_templates

__all__ = [
    "MODEL_EDITOR_SELECTORS",
    "DomAttribute",
    "DomDocument",
    "DomElement",
    "DomNode",
    "DomRange",
    "DomText",
    "SplitHtml",
    "keeps_own_model",
    "record_text",
    "record_text_sha256",
    "split_marks_at",
    "split_marks_in_html",
    "unnest_marks",
]

MODEL_EDITOR_SELECTORS: Final = (
    ".ck-editor__editable, .ProseMirror, .ql-editor, [data-lexical-editor], [data-slate-editor], .public-DraftEditor-content"
)
"""Editors that draw their DOM from a model of their own: CKEditor 5, ProseMirror (and Tiptap, built on it), Quill, Lexical, Slate
and Draft.js. The Chrome extension found them on the editors' demo pages (19 October 2026)."""

_BOM: Final = "\ufeff"

_REPLACED: Final = frozenset(
    {
        "audio",
        "button",
        "canvas",
        "embed",
        "iframe",
        "img",
        "input",
        "math",
        "meter",
        "object",
        "picture",
        "progress",
        "select",
        "svg",
        "textarea",
        "video",
    }
)
"""Elements people see that hold no text: a half or a line with one of them is not empty."""

_ELEMENT_NODE: Final = 1
_TEXT_NODE: Final = 3
_DOCUMENT_NODE: Final = 9
_FRAGMENT_NODE: Final = 11


# -- a page's DOM, as far as the rule needs it -----------------------------------------------------


class DomAttribute(Protocol):
    """An attribute of a DOM element."""

    @property
    def name(self) -> str: ...

    @property
    def value(self) -> str: ...


class DomNode(Protocol):
    """A node of a page's DOM: the W3C `Node`'s members the rule uses, in `snake_case`."""

    @property
    def node_type(self) -> int:
        """1 for an element, 3 for text, 9 for a document, 11 for a fragment. TypeScript: `nodeType`."""
        ...

    @property
    def parent_node(self) -> DomNode | None: ...

    @property
    def child_nodes(self) -> Sequence[DomNode]: ...

    @property
    def first_child(self) -> DomNode | None: ...

    @property
    def next_sibling(self) -> DomNode | None: ...

    @property
    def owner_document(self) -> DomDocument | None: ...

    def insert_before(self, node: DomNode, child: DomNode | None) -> DomNode: ...

    def remove_child(self, child: DomNode) -> DomNode: ...

    def clone_node(self, deep: bool = False) -> DomNode: ...

    def contains(self, other: DomNode | None) -> bool:
        """Whether `other` is this node or inside it."""
        ...


class DomElement(DomNode, Protocol):
    """An element."""

    @property
    def local_name(self) -> str: ...

    @property
    def attributes(self) -> Sequence[DomAttribute]: ...

    def remove_attribute(self, name: str) -> None: ...

    def set_attribute(self, name: str, value: str) -> None: ...

    def closest(self, selector: str) -> DomElement | None:
        """The nearest element, this one or above, that matches the CSS selector."""
        ...

    def query_selector_all(self, selector: str) -> Sequence[DomElement]: ...


class DomText(DomNode, Protocol):
    """A text node."""

    @property
    def data(self) -> str: ...

    @property
    def length(self) -> int: ...

    def split_text(self, offset: int) -> DomText: ...


class DomDocument(DomNode, Protocol):
    """A document."""

    def create_element(self, name: str) -> DomElement: ...

    def create_text_node(self, data: str) -> DomText: ...


class DomRange(Protocol):
    """A range in a page's DOM."""

    @property
    def start_container(self) -> DomNode: ...

    @property
    def start_offset(self) -> int: ...

    def clone_range(self) -> DomRange: ...

    def collapse(self, to_start: bool = False) -> None: ...

    def set_start_before(self, node: DomNode) -> None: ...


def keeps_own_model(el: DomElement) -> bool:
    """Whether `el` is, or is inside, an editor with a model of its own: not one to split or unnest marks in."""
    return el.closest(MODEL_EDITOR_SELECTORS) is not None


# -- reading ---------------------------------------------------------------------------------------

_Mark: TypeAlias = str | VisibleLabelKind | None
"""The record an element's mark names; `VISIBLE_LABEL` for a visible label; None for anything else."""


@dataclass(slots=True)
class _Open:
    name: str
    record: _Mark


class _RecordTextHook:
    """The open elements and the record whose text each holds: its own mark's, none for a label, else its parent's."""

    def __init__(self, record_id: str, templates: Sequence[TitleTemplate]) -> None:
        self._record_id = record_id
        self._templates = templates
        self._open: list[_Open] = []

    @property
    def keeping(self) -> bool:
        return bool(self._open) and self._open[-1].record == self._record_id

    def tag(self, name: str, closing: bool, attributes: str, self_closing: bool) -> None:
        opened = self._open
        if closing:
            for k in range(len(opened) - 1, -1, -1):
                if opened[k].name == name:
                    del opened[k:]
                    break
        elif not self_closing and name not in VOID:
            mark = mark_of(tag_attributes(attributes), self._templates)
            opened.append(_Open(name, (opened[-1].record if opened else None) if mark is None else mark))


def record_text(html: str, record_id: str, templates: Sequence[TitleTemplate] | None = None) -> str:
    """The text a reader sees of one record in HTML: the text of every element that carries its id (`data-ai-generated`, or a
    title of ours), in document order, without what elements of other records and visible labels inside them hold. A mark split
    in two by a later write reads as its record's text again. Block elements are line breaks wherever they are, as in `html_text`:
    white space, which hashing makes one space."""
    known = title_templates() if templates is None else templates
    return text_of_html(html[1:] if html.startswith(_BOM) else html, _RecordTextHook(record_id, known))


async def record_text_sha256(html: str, record_id: str, templates: Sequence[TitleTemplate] | None = None) -> str | None:
    """SHA-256 of a record's text in HTML (`record_text`), normalised as content is hashed, hex: the record's `text_sha256` when
    the text is still the record's. None when the HTML holds none of its text."""
    text = normalize_text(record_text(html, record_id, templates))
    return await text_sha256(text) if text else None


# -- the rule, on a page's DOM and on HTML text alike ----------------------------------------------

N = TypeVar("N")


class _Tree(Protocol[N]):
    """What the rule does to a tree of HTML, as a page's DOM and the tree of an HTML text both do it."""

    def parent(self, node: N) -> N | None: ...

    def children(self, node: N) -> list[N]:
        """A copy: the rule changes the tree while it goes through the list."""
        ...

    def element(self, node: N) -> str | None:
        """An element's name in lower case; None for anything else."""
        ...

    def text(self, node: N) -> str | None:
        """A text's characters (the place's marker is an empty one); None for anything else (a comment)."""
        ...

    def mark(self, node: N) -> _Mark:
        """The record an element's mark names; `VISIBLE_LABEL` for a visible label; None for anything else."""
        ...

    def insert_before(self, parent: N, node: N, before: N | None) -> None: ...

    def remove(self, node: N) -> None: ...

    def clone(self, node: N) -> N:
        """A copy of an element without its children, and without its `id` (an id names one element)."""
        ...

    def marked_span(self, marked: N) -> N:
        """A `span` with the mark of `marked` (its `data-ai-generated`, and its title when it is ours)."""
        ...

    def unmark(self, node: N) -> None:
        """Takes an element's mark off it."""
        ...


def _index_of(nodes: Sequence[N], node: N) -> int:
    """Where `node` is in `nodes`, by identity (a node is the same node, not an equal one)."""
    for i, candidate in enumerate(nodes):
        if candidate is node:
            return i
    return -1


def _next_sibling(t: _Tree[N], node: N) -> N | None:
    parent = t.parent(node)
    if parent is None:
        raise ValueError("A node without a parent has no sibling.")
    siblings = t.children(parent)
    at = _index_of(siblings, node) + 1
    return siblings[at] if at < len(siblings) else None


def _has_content(t: _Tree[N], node: N) -> bool:
    """Whether a half of a split keeps anything: text (white space too), an element people see, a comment."""
    text = t.text(node)
    if text is not None:
        return len(text) > 0
    name = t.element(node)
    if name is None:
        return True
    return name in VOID or name in _REPLACED or any(_has_content(t, c) for c in t.children(node))


_NOT_WHITE_SPACE: Final = re.compile(r"[^ \t\n\f\r]")


def _visible(t: _Tree[N], node: N) -> bool:
    """Whether a run of a line is worth a mark: text other than white space, or an element people see."""
    text = t.text(node)
    if text is not None:
        return _NOT_WHITE_SPACE.search(text) is not None
    name = t.element(node)
    if name is None or name in DROPPED:
        return False
    return name in _REPLACED or any(_visible(t, c) for c in t.children(node))


def _holds_block(t: _Tree[N], node: N) -> bool:
    for c in t.children(node):
        name = t.element(c)
        if name is not None and (is_block_element(name) or _holds_block(t, c)):
            return True
    return False


def _in_run(t: _Tree[N], node: N) -> bool:
    """Whether a node is part of a line's run: text, a comment, an inline element with no block in it that is no mark."""
    name = t.element(node)
    if name is None:
        return True
    return not is_block_element(name) and name not in DROPPED and t.mark(node) is None and not _holds_block(t, node)


def _demote(t: _Tree[N], marked: N) -> None:
    """A mark's text in the form of a one-paragraph mark: a span with its mark around each run of a line in it, and the mark taken
    off it."""

    def wrap(element: N) -> None:
        run: list[N] = []

        def flush() -> None:
            if any(_visible(t, n) for n in run):
                span = t.marked_span(marked)
                t.insert_before(element, span, run[0])
                for n in run:
                    t.insert_before(span, n, None)
            run.clear()

        for child in t.children(element):
            if _in_run(t, child):
                run.append(child)
                continue
            flush()
            name = t.element(child)
            # Another record's mark and a label keep what they hold; dropped and void elements hold no line.
            if name is not None and name not in DROPPED and name not in VOID and t.mark(child) is None:
                wrap(child)
        flush()

    wrap(marked)
    t.unmark(marked)


def _split_at(t: _Tree[N], marker: N, marked: N) -> None:
    """Splits the inline mark `marked` at `marker`: what follows it goes into a copy after it, the marker between the two."""
    path: list[N] = []
    copies: list[N] = []
    child = marker
    right: N | None = None
    while True:
        parent = t.parent(child)
        if parent is None:
            raise ValueError("The marker is not inside the mark.")
        copy = t.clone(parent)
        if right is not None:
            t.insert_before(copy, right, None)
        siblings = t.children(parent)
        for sibling in siblings[_index_of(siblings, child) + 1 :]:
            t.insert_before(copy, sibling, None)
        path.append(parent)
        copies.append(copy)
        right = copy
        if parent is marked:
            break
        child = parent
    after = _next_sibling(t, marked)
    above = t.parent(marked)
    if above is None:
        raise ValueError("The mark has no parent.")
    t.insert_before(above, marker, after)
    t.insert_before(above, right, after)
    # The elements the place was in, on either side, inside out: one with nothing left goes.
    for node in [*path, *copies]:
        if not _has_content(t, node):
            t.remove(node)


def _mark_around(t: _Tree[N], node: N, root: N) -> N | None:
    """The innermost mark of a record around `node`, below `root`."""
    at = t.parent(node)
    while at is not None and at is not root:
        if isinstance(t.mark(at), str):
            return at
        at = t.parent(at)
    return None


def _split_marks(t: _Tree[N], marker: N, root: N) -> None:
    """Splits every mark around `marker` below `root` (see the module's notes), so that the marker is in none."""
    marked = _mark_around(t, marker, root)
    while marked is not None:
        block_between = False
        at = t.parent(marker)
        while at is not None and at is not marked:
            name = t.element(at)
            block_between = block_between or (name is not None and is_block_element(name))
            at = t.parent(at)
        marked_name = t.element(marked)
        if block_between or (marked_name is not None and is_block_element(marked_name)):
            _demote(t, marked)
        else:
            _split_at(t, marker, marked)
        marked = _mark_around(t, marker, root)


# -- HTML text -------------------------------------------------------------------------------------


@dataclass(eq=False, slots=True)
class _TreeElement:
    name: str
    start: str
    """The start tag as written, or as written again without some attributes."""
    end: str
    """The end tag as written; "" for an element without one (void, self-closing, never closed, dropped)."""
    attributes: list[TagAttribute]
    children: list[_TreeNode]
    parent: _TreeElement | None


@dataclass(eq=False, slots=True)
class _TreeLeaf:
    kind: str
    """`text` or `comment`."""
    text: str
    parent: _TreeElement | None


_TreeNode: TypeAlias = _TreeElement | _TreeLeaf

_START_NAME: Final = re.compile(rf"<([^{JS_SPACE}/>]+)")


def _start_tag(element: _TreeElement, attributes: Sequence[TagAttribute]) -> str:
    """A start tag written again with only `attributes`."""
    found = _START_NAME.match(element.start)
    name = found.group(1) if found else element.name
    return f"<{name}{''.join(f' {a.written}' for a in attributes)}>"


def _mark_attributes(attributes: Sequence[TagAttribute], templates: Sequence[TitleTemplate]) -> list[TagAttribute]:
    return [
        a
        for a in attributes
        if a.name == AI_GENERATED_ATTRIBUTE or (a.name == "title" and record_id_in_title(a.value, templates) is not None)
    ]


class _TextTree:
    """The rule's tree of an HTML text."""

    def __init__(self, templates: Sequence[TitleTemplate]) -> None:
        self._templates = templates

    def parent(self, node: _TreeNode) -> _TreeNode | None:
        return node.parent

    def children(self, node: _TreeNode) -> list[_TreeNode]:
        return [] if isinstance(node, _TreeLeaf) else list(node.children)

    def element(self, node: _TreeNode) -> str | None:
        return None if isinstance(node, _TreeLeaf) else node.name

    def text(self, node: _TreeNode) -> str | None:
        return node.text if isinstance(node, _TreeLeaf) and node.kind == "text" else None

    def mark(self, node: _TreeNode) -> _Mark:
        return None if isinstance(node, _TreeLeaf) else mark_of(node.attributes, self._templates)

    def insert_before(self, parent: _TreeNode, node: _TreeNode, before: _TreeNode | None) -> None:
        if node.parent is not None:
            node.parent.children.pop(_index_of(node.parent.children, node))
        target = cast("_TreeElement", parent)
        target.children.insert(len(target.children) if before is None else _index_of(target.children, before), node)
        node.parent = target

    def remove(self, node: _TreeNode) -> None:
        if node.parent is not None:
            node.parent.children.pop(_index_of(node.parent.children, node))
        node.parent = None

    def clone(self, node: _TreeNode) -> _TreeNode:
        e = cast("_TreeElement", node)
        attributes = [a for a in e.attributes if a.name != "id"]
        start = e.start if len(attributes) == len(e.attributes) else _start_tag(e, attributes)
        return _TreeElement(name=e.name, start=start, end=e.end, attributes=attributes, children=[], parent=None)

    def marked_span(self, marked: _TreeNode) -> _TreeNode:
        attributes = _mark_attributes(cast("_TreeElement", marked).attributes, self._templates)
        start = f"<span{''.join(f' {a.written}' for a in attributes)}>"
        return _TreeElement(name="span", start=start, end="</span>", attributes=attributes, children=[], parent=None)

    def unmark(self, node: _TreeNode) -> None:
        e = cast("_TreeElement", node)
        marks = {id(a) for a in _mark_attributes(e.attributes, self._templates)}
        kept = [a for a in e.attributes if id(a) not in marks]
        e.start = _start_tag(e, kept)
        e.attributes = kept


_IN_REFERENCE: Final = re.compile(r"&(?:#[0-9]*|#[xX][0-9a-fA-F]*|[A-Za-z][A-Za-z0-9]*)\Z")
"""A character reference cut at `at`: `&am|p;`."""
_REFERENCE_REST: Final = re.compile(r"[0-9A-Za-z]*;")


def _parse(html: str, at: int) -> tuple[_TreeElement, _TreeLeaf]:  # noqa: PLR0915
    """HTML as a tree, with an empty text at `at` (the place); a `ValueError` for a place inside a tag, a comment or a character
    reference."""
    if not isinstance(at, int) or isinstance(at, bool) or at < 0 or at > len(html):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise ValueError(f"{at} is no place in the HTML")
    root = _TreeElement(name="#root", start="", end="", attributes=[], children=[], parent=None)
    current = root
    place: _TreeLeaf | None = None

    def add(node: _TreeNode) -> None:
        node.parent = current
        current.children.append(node)

    def text(start: int, end: int) -> None:
        if start < end:
            add(_TreeLeaf(kind="text", text=html[start:end], parent=None))

    def mark() -> None:
        nonlocal place
        place = _TreeLeaf(kind="text", text="", parent=None)
        add(place)

    def visit(piece: HtmlPiece) -> None:
        nonlocal current
        if place is None and at == piece.start:
            mark()
        inside = place is None and piece.start < at < piece.end
        if piece.kind == "text":
            if not inside:
                text(piece.start, piece.end)
                return
            if _IN_REFERENCE.search(html[piece.start : at]) and _REFERENCE_REST.match(html[at : piece.end]):
                raise ValueError(f"{at} is inside a character reference")
            text(piece.start, at)
            mark()
            text(at, piece.end)
            return
        if inside:
            raise ValueError(f"{at} is inside a tag or a comment")
        written = html[piece.start : piece.end]
        if piece.kind == "comment":
            add(_TreeLeaf(kind="comment", text=written, parent=None))
            return
        if piece.kind == "dropped":
            add(_TreeElement(name=piece.name, start=written, end="", attributes=[], children=[], parent=None))
            return
        if piece.closing:
            # The open element it ends, and every one opened inside it; an end tag that ends none stays as it is.
            e: _TreeElement | None = current
            while e is not None and e is not root:
                if e.name == piece.name:
                    e.end = written
                    if e.parent is None:
                        raise ValueError("An open element has a parent.")
                    current = e.parent
                    return
                e = e.parent
            add(_TreeLeaf(kind="comment", text=written, parent=None))
            return
        element = _TreeElement(
            name=piece.name, start=written, end="", attributes=tag_attributes(piece.attributes), children=[], parent=None
        )
        add(element)
        if not piece.self_closing and piece.name not in VOID:
            current = element

    scan_html(html, visit)
    if place is None:
        mark()
    if place is None:
        raise ValueError(f"{at} is no place in the HTML")
    return root, place


def _serialize(node: _TreeNode, place: _TreeLeaf, out: list[str], at: list[int]) -> None:
    """Writes `node` as HTML into `out` (pieces) and sets `at[0]` to the length written when `place` is reached."""
    if node is place:
        at[0] = sum(len(piece) for piece in out)
    if isinstance(node, _TreeLeaf):
        out.append(node.text)
        return
    out.append(node.start)
    for child in node.children:
        _serialize(child, place, out, at)
    out.append(node.end)


@dataclass(frozen=True, slots=True)
class SplitHtml:
    """HTML with the marks around a place split, and where the place is in it now."""

    html: str
    at: int
    """The index in `html` where a host inserts what it writes."""


def split_marks_in_html(html: str, at: int, templates: Sequence[TitleTemplate] | None = None) -> SplitHtml:
    """HTML with the marks around `at` split, so that what a host inserts at the returned index is in no mark (see the module's
    notes): `at` is an index into `html`, in its text or between its tags; a `ValueError` for one inside a tag, a comment or a
    character reference. Everything else stays as written. The .NET SDK's `HtmlAttributeMarker.SplitMarksAt` gives the same."""
    known = title_templates() if templates is None else templates
    root, place = _parse(html, at)
    _split_marks(_TextTree(known), cast("_TreeNode", place), cast("_TreeNode", root))
    out: list[str] = []
    where = [0]
    _serialize(root, place, out, where)
    return SplitHtml(html="".join(out), at=where[0])


# -- a page's DOM ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Attribute:
    name: str
    value: str


class _DomTree:
    """The rule's tree of a page's DOM."""

    def __init__(self, doc: DomDocument, templates: Sequence[TitleTemplate]) -> None:
        self._doc = doc
        self._templates = templates

    def _is_ours(self, a: DomAttribute) -> bool:
        return a.name == AI_GENERATED_ATTRIBUTE or (
            a.name == "title" and record_id_in_title(a.value, self._templates) is not None
        )

    def parent(self, node: DomNode) -> DomNode | None:
        return node.parent_node

    def children(self, node: DomNode) -> list[DomNode]:
        return list(node.child_nodes)

    def element(self, node: DomNode) -> str | None:
        return cast("DomElement", node).local_name.lower() if node.node_type == _ELEMENT_NODE else None

    def text(self, node: DomNode) -> str | None:
        return cast("DomText", node).data if node.node_type == _TEXT_NODE else None

    def mark(self, node: DomNode) -> _Mark:
        if node.node_type != _ELEMENT_NODE:
            return None
        attributes = [_Attribute(a.name.lower(), a.value.strip(JS_SPACE)) for a in cast("DomElement", node).attributes]
        return mark_of(attributes, self._templates)

    def insert_before(self, parent: DomNode, node: DomNode, before: DomNode | None) -> None:
        parent.insert_before(node, before)

    def remove(self, node: DomNode) -> None:
        above = node.parent_node
        if above is not None:
            above.remove_child(node)

    def clone(self, node: DomNode) -> DomNode:
        copy = cast("DomElement", node.clone_node(False))
        copy.remove_attribute("id")
        return copy

    def marked_span(self, marked: DomNode) -> DomNode:
        span = self._doc.create_element("span")
        for a in list(cast("DomElement", marked).attributes):
            if self._is_ours(a):
                span.set_attribute(a.name, a.value)
        return span

    def unmark(self, node: DomNode) -> None:
        element = cast("DomElement", node)
        for a in list(element.attributes):
            if self._is_ours(a):
                element.remove_attribute(a.name)


def _document_of(root: DomNode) -> DomDocument:
    return root.owner_document or cast("DomDocument", root)


def split_marks_at(range_: DomRange, root: DomNode, templates: Sequence[TitleTemplate] | None = None) -> DomRange:
    """Where to insert content into `root` (an editor) at `range_`'s start without nesting marks: when the place is inside an
    element of an earlier mark, that element is split there (see the module's notes) and the range returned lies between the two
    halves, in no mark; elsewhere the editor's DOM stays as it is and the range returned is `range_`'s start. Either way a new,
    collapsed range; `range_` itself is left alone. Not for an editor with a model of its own (`keeps_own_model`). TypeScript:
    `splitMarksAt`."""
    known = title_templates() if templates is None else templates
    doc = _document_of(root)
    t = _DomTree(doc, known)
    out = range_.clone_range()
    out.collapse(True)
    container = out.start_container
    in_mark = False
    at: DomNode | None = container
    while at is not None and at is not root and not in_mark:
        in_mark = isinstance(t.mark(at), str)
        at = at.parent_node
    if not in_mark or not root.contains(container):
        return out
    marker = doc.create_text_node("")
    if container.node_type == _TEXT_NODE:
        text = cast("DomText", container)
        above = text.parent_node
        if above is None:
            raise ValueError("A text in a mark has a parent.")
        if out.start_offset >= text.length:
            above.insert_before(marker, text.next_sibling)
        elif out.start_offset == 0:
            above.insert_before(marker, text)
        else:
            above.insert_before(marker, text.split_text(out.start_offset))
    else:
        children = container.child_nodes
        container.insert_before(marker, children[out.start_offset] if out.start_offset < len(children) else None)
    _split_marks(t, cast("DomNode", marker), root)
    out.set_start_before(marker)
    out.collapse(True)
    if marker.parent_node is not None:
        marker.parent_node.remove_child(marker)
    return out


def unnest_marks(root: DomNode, templates: Sequence[TitleTemplate] | None = None) -> int:
    """Lifts every mark in `root` that is inside an element of another record's mark out of it: the other element is split around
    it (see the module's notes), so each holds one record's text again. For an editor that put what it inserted inside a mark
    although the place given was beside it. Returns how many marks were lifted. Not for an editor with a model of its own
    (`keeps_own_model`). TypeScript: `unnestMarks`."""
    known = title_templates() if templates is None else templates
    doc = _document_of(root)
    t = _DomTree(doc, known)

    def nested_mark() -> DomElement | None:
        if root.node_type not in (_ELEMENT_NODE, _DOCUMENT_NODE, _FRAGMENT_NODE):
            return None
        for el in list(cast("DomElement", root).query_selector_all(f"[{AI_GENERATED_ATTRIBUTE}], [title]")):
            own = t.mark(el)
            if not isinstance(own, str):
                continue
            at = el.parent_node
            while at is not None and at is not root:
                around = t.mark(at)
                if isinstance(around, str) and around != own:
                    return el
                at = at.parent_node
        return None

    lifted = 0
    el = nested_mark()
    while el is not None and lifted <= 1000:
        own = t.mark(el)
        for side in ("before", "after"):
            marker = doc.create_text_node("")
            above = el.parent_node
            if above is None:
                raise ValueError("A mark in a mark has a parent.")
            above.insert_before(marker, el if side == "before" else el.next_sibling)
            _split_marks(t, cast("DomNode", marker), root)
            if marker.parent_node is not None:
                marker.parent_node.remove_child(marker)
        # Each mark of another record still around it now holds it alone (and copies of the elements between): it goes.
        at = el.parent_node
        while at is not None and at is not root:
            up = at.parent_node
            around = t.mark(at)
            if isinstance(around, str) and around != own and up is not None:
                while at.first_child is not None:
                    up.insert_before(at.first_child, at)
                up.remove_child(at)
            at = up
        lifted += 1
        el = nested_mark()
    return lifted
