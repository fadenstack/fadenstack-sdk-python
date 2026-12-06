"""The rule on a page's DOM, as a browser host (the Chrome extension) applies it to an editor: the same cases as the HTML text's
(`mark-split-vectors.json`), and lifting a mark an editor put inside another. TypeScript: `@fadenstack/provenance` `dom.test.ts`.

The DOM is `dom_support`'s small one, not jsdom: see its docstring.

Not yet ported: none.
Not portable: the run on jsdom itself. A real browser DOM's own parsing and serialising of HTML that is not well formed, and its
live ranges, are not exercised here; the test HTML is well formed and the ranges are read once.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest

from fadenstack.client import text_sha256
from fadenstack.provenance.markers.html_attribute import wrap_html
from fadenstack.provenance.markers.html_nesting import keeps_own_model, split_marks_at, unnest_marks
from fadenstack.provenance.reader import ProvenanceReader
from fadenstack.provenance.reader_text import reader_text_sha256
from fadenstack.provenance.strings import built_in_mark_strings

from .dom_support import FakeDocument, FakeElement, FakeRange, parse_fragment, text_nodes

english_strings = built_in_mark_strings["en"]

R1 = "5a0e2b5c-7f3e-4a51-9a40-6a1c55e1d3f1"
R2 = "0b6f9a3e-1c2d-4e5f-8a9b-0c1d2e3f4a5b"
S1 = f'<span data-ai-generated="{R1}" title="AI-generated {R1}">'
S2 = f'<span data-ai-generated="{R2}" title="AI-generated {R2}">'
reader = ProvenanceReader()
document = FakeDocument()


def editor(html: str) -> tuple[FakeElement, FakeRange]:
    """An editor holding `html`, and the place its `|` stands for (the `|` taken out)."""
    root = document.create_element("div")
    root.set_attribute("contenteditable", "true")
    root.inner_html = html
    document.body.replace_children(root)
    for node in text_nodes(root):
        at = node.data.find("|")
        if at < 0:
            continue
        range_ = FakeRange(document.body, 0)
        if node.data == "|":
            range_.set_start_before(node)
            node.remove()
        else:
            node.data = node.data.replace("|", "", 1)
            range_.set_start(node, at)
        return root, range_
    raise AssertionError(f"no | in {html}")


def shown(root: FakeElement, range_: FakeRange) -> str:
    """The editor's HTML with `|` where `range_` is."""
    bar = document.create_text_node("|")
    range_.insert_node(bar)
    html = root.inner_html
    bar.remove()
    return html


def nested(root: FakeElement) -> bool:
    """Whether an element of a record's mark has another record's mark around it."""
    for el in root.query_selector_all("[data-ai-generated]"):
        own = el.get_attribute("data-ai-generated")
        at = el.parent_element
        while at is not None and at is not root:
            around = at.get_attribute("data-ai-generated")
            if around and around != own:
                return True
            at = at.parent_element
    return False


def insert(range_: FakeRange, html: str) -> None:
    range_.insert_node(*parse_fragment(document, html))


_VECTORS = json.loads((Path(__file__).parent / "fixtures" / "mark-split-vectors.json").read_text(encoding="utf-8"))["split"]


LATER = wrap_html("We are sorry for the trouble.", R2, english_strings.ai_generated_title(R2))


@pytest.mark.parametrize("vector", _VECTORS, ids=[v["name"] for v in _VECTORS])
async def test_split_marks_at_as_on_html_text(vector: dict[str, str]) -> None:
    root, range_ = editor(vector["html"])
    place = cast("FakeRange", split_marks_at(range_, root))
    assert place.collapsed is True
    assert shown(root, place) == vector["split"]
    insert(place, LATER)
    assert nested(root) is False
    assert await reader.record_text_sha256(root.inner_html, R1) == await reader_text_sha256(vector["record"], "text/html")
    assert await reader.record_text_sha256(root.inner_html, R2) == await text_sha256("We are sorry for the trouble.")


def test_split_marks_at_leaves_the_editor_as_it_is_for_a_place_in_no_mark_and_for_a_place_outside_the_editor() -> None:
    root, range_ = editor(f"<p>Dear Ms Weber,|</p><p>{S1}Thank you.</span></p>")
    before = root.inner_html
    place = cast("FakeRange", split_marks_at(range_, root))
    assert root.inner_html == before
    assert place.start_container is range_.start_container
    assert place.start_offset == range_.start_offset
    elsewhere = document.create_element("div")
    assert cast("FakeRange", split_marks_at(range_, elsewhere)).start_container is range_.start_container


@pytest.mark.parametrize(
    ("_name", "html"),
    [
        ("CKEditor 5", '<div class="ck ck-editor__editable ck-content" contenteditable="true"><p id="at">x</p></div>'),
        ("ProseMirror", '<div class="ProseMirror" contenteditable="true"><p id="at">x</p></div>'),
        ("Quill", '<div class="ql-editor" contenteditable="true"><p id="at">x</p></div>'),
        ("Lexical", '<div data-lexical-editor="true" contenteditable="true"><p id="at">x</p></div>'),
        ("Slate", '<div data-slate-editor="true" contenteditable="true"><p id="at">x</p></div>'),
        ("Draft.js", '<div class="public-DraftEditor-content" contenteditable="true"><div id="at">x</div></div>'),
    ],
)
def test_keeps_own_model_draws_its_dom_from_a_model_of_its_own(_name: str, html: str) -> None:
    document.body.inner_html = html
    at = document.get_element_by_id("at")
    assert at is not None
    assert keeps_own_model(at) is True


def test_keeps_own_model_a_plain_contenteditable_tinymces_body_or_a_pages_form_does_not() -> None:
    document.body.inner_html = (
        '<div contenteditable="true"><p id="plain">x</p></div><body-like id="tiny" class="mce-content-body"></body-like>'
    )
    plain = document.get_element_by_id("plain")
    tiny = document.get_element_by_id("tiny")
    assert plain is not None
    assert tiny is not None
    assert keeps_own_model(plain) is False
    assert keeps_own_model(tiny) is False


async def test_unnest_marks_where_chrome_puts_a_write_at_a_marks_edge_inside_the_next_half() -> None:
    # What Chrome's insertHTML made of a write placed between the two halves of R1 (the live run).
    root = editor(
        f"<p>&nbsp;{S1}Thank you for your report.</span>{S1}&nbsp;{S2}We are sorry for the trouble.</span>&nbsp;We will "
        "replace the <strong>seal MS-40</strong> on Thursday.</span>|</p>"
    )[0]
    assert unnest_marks(root) == 1
    assert root.inner_html == (
        f"<p>&nbsp;{S1}Thank you for your report.</span>{S1}&nbsp;</span>{S2}We are sorry for the trouble.</span>"
        f"{S1}&nbsp;We will replace the <strong>seal MS-40</strong> on Thursday.</span></p>"
    )
    assert await reader.record_text_sha256(root.inner_html, R1) == await reader_text_sha256(
        "<p>Thank you for your report. We will replace the <strong>seal MS-40</strong> on Thursday.</p>", "text/html"
    )


def test_unnest_marks_keeps_the_formatting_the_write_was_in_and_lifts_it_out_of_a_block_mark_too() -> None:
    inline = editor(f"<p>{S1}One <b>two {S2}new</span> three</b> four.</span>|</p>")[0]
    assert unnest_marks(inline) == 1
    assert inline.inner_html == f"<p>{S1}One <b>two </b></span><b>{S2}new</span></b>{S1}<b> three</b> four.</span></p>"
    block = editor(
        f'<div data-ai-generated="{R1}" title="AI-generated {R1}"><p>One.</p><div data-ai-generated="{R2}" '
        f'title="AI-generated {R2}"><p>New.</p></div><p>Two.|</p></div>'
    )[0]
    assert unnest_marks(block) == 1
    assert block.inner_html == (
        f'<div><p>{S1}One.</span></p><div data-ai-generated="{R2}" title="AI-generated {R2}"><p>New.</p></div>'
        f"<p>{S1}Two.</span></p></div>"
    )
    assert nested(block) is False


def test_unnest_marks_lifts_nothing_where_nothing_is_nested() -> None:
    root = editor(f"<p>{S1}One.</span> {S2}Two.</span>|</p>")[0]
    before = root.inner_html
    assert unnest_marks(root) == 0
    assert root.inner_html == before
