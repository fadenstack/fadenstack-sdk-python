"""A small DOM for the tests of `split_marks_at`, `unnest_marks` and `keeps_own_model`, which work on a page's DOM.

TypeScript runs `dom.test.ts` on jsdom. There is no browser DOM in Python, so this module holds just what those tests use: nodes
(elements, texts, a document), the W3C members of `DomNode` in `snake_case`, a parser for the well-formed HTML the tests hold
(`html.parser`), the serialisation a browser gives (`inner_html`: `&`, `<`, `>` and no-break spaces escaped in text; `&`, `"` and
no-break spaces in attribute values; no end tag for void elements), `closest` and `query_selector_all` for the selectors the
tests use (`tag`, `.class`, `[attribute]`, `[attribute=value]`, a list of them), and a range with a start only.

It does not do what a browser's parser does to HTML that is not well formed (implicit end tags, table repair), and its ranges are
not live: a mutation does not move a range, which the tests never need.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Final, cast

from fadenstack.provenance.markers.html_nesting import DomNode

__all__ = ["FakeAttribute", "FakeDocument", "FakeElement", "FakeNode", "FakeRange", "FakeText", "text_nodes"]

_VOID: Final = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)
_NBSP: Final = "\u00a0"


@dataclass(slots=True)
class FakeAttribute:
    name: str
    value: str


class FakeNode:
    """A node: what elements and texts share."""

    node_type: int = 0

    def __init__(self, document: FakeDocument | None) -> None:
        self.parent_node: FakeNode | None = None
        self.child_nodes: list[FakeNode] = []
        self._document = document

    @property
    def owner_document(self) -> FakeDocument | None:
        return self._document

    @property
    def first_child(self) -> FakeNode | None:
        return self.child_nodes[0] if self.child_nodes else None

    @property
    def next_sibling(self) -> FakeNode | None:
        if self.parent_node is None:
            return None
        siblings = self.parent_node.child_nodes
        at = _index(siblings, self) + 1
        return siblings[at] if at < len(siblings) else None

    @property
    def parent_element(self) -> FakeElement | None:
        return self.parent_node if isinstance(self.parent_node, FakeElement) else None

    def insert_before(self, node: DomNode, child: DomNode | None) -> DomNode:
        moved = _fake(node)
        if moved.parent_node is not None:
            moved.parent_node.child_nodes.pop(_index(moved.parent_node.child_nodes, moved))
        at = len(self.child_nodes) if child is None else _index(self.child_nodes, _fake(child))
        if at < 0:
            raise ValueError("The child is not in this node.")
        self.child_nodes.insert(at, moved)
        moved.parent_node = self
        return moved

    def remove_child(self, child: DomNode) -> DomNode:
        removed = _fake(child)
        at = _index(self.child_nodes, removed)
        if at < 0:
            raise ValueError("The child is not in this node.")
        self.child_nodes.pop(at)
        removed.parent_node = None
        return removed

    def append_child(self, node: FakeNode) -> FakeNode:
        self.insert_before(node, None)
        return node

    def remove(self) -> None:
        if self.parent_node is not None:
            self.parent_node.remove_child(self)

    def clone_node(self, deep: bool = False) -> FakeNode:
        raise NotImplementedError

    def contains(self, other: DomNode | None) -> bool:
        at: FakeNode | None = None if other is None else _fake(other)
        while at is not None:
            if at is self:
                return True
            at = at.parent_node
        return False


def _index(nodes: Sequence[FakeNode], node: FakeNode) -> int:
    for i, candidate in enumerate(nodes):
        if candidate is node:
            return i
    return -1


def _fake(node: DomNode) -> FakeNode:
    if not isinstance(node, FakeNode):
        raise TypeError("This DOM holds its own nodes only.")
    return node


class FakeText(FakeNode):
    node_type = 3

    def __init__(self, document: FakeDocument | None, data: str) -> None:
        super().__init__(document)
        self.data = data

    @property
    def length(self) -> int:
        return len(self.data)

    def split_text(self, offset: int) -> FakeText:
        """The text from `offset` on, in a new node after this one; this one keeps what comes before."""
        tail = FakeText(self._document, self.data[offset:])
        self.data = self.data[:offset]
        if self.parent_node is not None:
            self.parent_node.insert_before(tail, self.next_sibling)
        return tail

    def clone_node(self, deep: bool = False) -> FakeText:
        return FakeText(self._document, self.data)


class FakeElement(FakeNode):
    node_type = 1

    def __init__(self, document: FakeDocument | None, name: str) -> None:
        super().__init__(document)
        self.local_name = name.lower()
        self.attributes: list[FakeAttribute] = []

    def get_attribute(self, name: str) -> str | None:
        return next((a.value for a in self.attributes if a.name == name), None)

    def has_attribute(self, name: str) -> bool:
        return self.get_attribute(name) is not None

    def set_attribute(self, name: str, value: str) -> None:
        for a in self.attributes:
            if a.name == name:
                a.value = value
                return
        self.attributes.append(FakeAttribute(name, value))

    def remove_attribute(self, name: str) -> None:
        self.attributes = [a for a in self.attributes if a.name != name]

    def clone_node(self, deep: bool = False) -> FakeElement:
        copy = FakeElement(self._document, self.local_name)
        copy.attributes = [FakeAttribute(a.name, a.value) for a in self.attributes]
        if deep:
            for child in self.child_nodes:
                copy.append_child(child.clone_node(True))
        return copy

    def matches(self, selector: str) -> bool:
        """Whether the element matches a list of simple selectors: `tag`, `.class`, `[attribute]`, `[attribute=value]`."""
        return any(self._matches_one(part.strip()) for part in selector.split(","))

    def _matches_one(self, selector: str) -> bool:
        if selector.startswith("."):
            return selector[1:] in (self.get_attribute("class") or "").split()
        found = re.fullmatch(r"\[([^=\]]+)(?:=\"?([^\"\]]*)\"?)?\]", selector)
        if found:
            value = self.get_attribute(found.group(1))
            return value is not None and (found.group(2) is None or value == found.group(2))
        return self.local_name == selector.lower()

    def closest(self, selector: str) -> FakeElement | None:
        at: FakeNode | None = self
        while at is not None:
            if isinstance(at, FakeElement) and at.matches(selector):
                return at
            at = at.parent_node
        return None

    def descendants(self) -> Iterator[FakeNode]:
        for child in self.child_nodes:
            yield child
            if isinstance(child, FakeElement):
                yield from child.descendants()

    def query_selector_all(self, selector: str) -> list[FakeElement]:
        return [n for n in self.descendants() if isinstance(n, FakeElement) and n.matches(selector)]

    @property
    def inner_html(self) -> str:
        return "".join(_serialize(child) for child in self.child_nodes)

    @inner_html.setter
    def inner_html(self, markup: str) -> None:
        for child in list(self.child_nodes):
            self.remove_child(child)
        for child in parse_fragment(self._document, markup):
            self.append_child(child)

    def replace_children(self, *nodes: FakeNode) -> None:
        for child in list(self.child_nodes):
            self.remove_child(child)
        for node in nodes:
            self.append_child(node)


def _escape_text(text: str) -> str:
    return text.replace("&", "&amp;").replace(_NBSP, "&nbsp;").replace("<", "&lt;").replace(">", "&gt;")


def _escape_value(text: str) -> str:
    return text.replace("&", "&amp;").replace(_NBSP, "&nbsp;").replace('"', "&quot;")


def _serialize(node: FakeNode) -> str:
    if isinstance(node, FakeText):
        return _escape_text(node.data)
    element = cast("FakeElement", node)
    attributes = "".join(f' {a.name}="{_escape_value(a.value)}"' for a in element.attributes)
    if element.local_name in _VOID:
        return f"<{element.local_name}{attributes}>"
    return f"<{element.local_name}{attributes}>{element.inner_html}</{element.local_name}>"


class _Parser(HTMLParser):
    def __init__(self, document: FakeDocument | None) -> None:
        super().__init__(convert_charrefs=True)
        self._document = document
        self.top = FakeElement(document, "#fragment")
        self._open: list[FakeElement] = [self.top]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        element = FakeElement(self._document, tag)
        for name, value in attrs:
            element.set_attribute(name, value or "")
        self._open[-1].append_child(element)
        if tag not in _VOID:
            self._open.append(element)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        element = FakeElement(self._document, tag)
        for name, value in attrs:
            element.set_attribute(name, value or "")
        self._open[-1].append_child(element)

    def handle_endtag(self, tag: str) -> None:
        for k in range(len(self._open) - 1, 0, -1):
            if self._open[k].local_name == tag:
                del self._open[k:]
                return

    def handle_data(self, data: str) -> None:
        parent = self._open[-1]
        last = parent.child_nodes[-1] if parent.child_nodes else None
        if isinstance(last, FakeText):
            last.data += data
        else:
            parent.append_child(FakeText(self._document, data))


def parse_fragment(document: FakeDocument | None, markup: str) -> list[FakeNode]:
    """The nodes of well-formed HTML `markup`."""
    parser = _Parser(document)
    parser.feed(markup)
    parser.close()
    return list(parser.top.child_nodes)


class FakeDocument(FakeNode):
    node_type = 9

    def __init__(self) -> None:
        super().__init__(None)
        self._document = self
        self.body = FakeElement(self, "body")
        self.append_child(self.body)

    def create_element(self, name: str) -> FakeElement:
        return FakeElement(self, name)

    def create_text_node(self, data: str) -> FakeText:
        return FakeText(self, data)

    def create_range(self) -> FakeRange:
        return FakeRange(self.body, 0)

    def get_element_by_id(self, identifier: str) -> FakeElement | None:
        for node in self.body.descendants():
            if isinstance(node, FakeElement) and node.get_attribute("id") == identifier:
                return node
        return None

    def clone_node(self, deep: bool = False) -> FakeDocument:
        raise NotImplementedError


class FakeRange:
    """A range with a start only, which is all the rule reads."""

    def __init__(self, container: FakeNode, offset: int) -> None:
        self.start_container = container
        self.start_offset = offset

    @property
    def collapsed(self) -> bool:
        return True

    def clone_range(self) -> FakeRange:
        return FakeRange(self.start_container, self.start_offset)

    def collapse(self, to_start: bool = False) -> None:
        """The range has no end: it is always collapsed to its start."""

    def set_start(self, container: FakeNode, offset: int) -> None:
        self.start_container = container
        self.start_offset = offset

    def set_start_before(self, node: DomNode) -> None:
        fake = _fake(node)
        if fake.parent_node is None:
            raise ValueError("The node has no parent.")
        self.start_container = fake.parent_node
        self.start_offset = _index(fake.parent_node.child_nodes, fake)

    def insert_node(self, *nodes: FakeNode) -> None:
        """Puts `nodes` (in order) at the start, splitting a text there, as `Range.insertNode` does."""
        container = self.start_container
        if isinstance(container, FakeText):
            above = container.parent_node
            if above is None:
                raise ValueError("The text has no parent.")
            reference: FakeNode | None = container.split_text(self.start_offset)
            target: FakeNode = above
        else:
            target = container
            reference = container.child_nodes[self.start_offset] if self.start_offset < len(container.child_nodes) else None
        for node in nodes:
            target.insert_before(node, reference)


def text_nodes(root: FakeNode) -> list[FakeText]:
    """The texts below `root`, in document order (`createTreeWalker(root, SHOW_TEXT)`)."""
    found: list[FakeText] = []
    if isinstance(root, FakeElement):
        for node in root.descendants():
            if isinstance(node, FakeText):
                found.append(node)
    return found
