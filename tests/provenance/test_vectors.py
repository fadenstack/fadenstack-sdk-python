"""The marks byte for byte, with fixed inputs: the .NET SDK's tests (`SharedVectorTests`) hold the same strings, so both SDKs
write one format. The fixtures are the TypeScript SDK's, unchanged (`tests/provenance/fixtures`). TypeScript:
`@fadenstack/provenance` `vectors.test.ts`.

Not yet ported: none.
Not portable: none. Where TypeScript expects a `TypeError` or `RangeError` for a bad value, the Python SDK raises
`ValueError` (PORTING.md section 5): `office_anchor_name("rec-1")`, `office_shape_records_after_write(..., "rec-1", ...)` and the
refused places of `split_marks_in_html`. The vectors hold no character outside the Basic Multilingual Plane, so the code-point
offsets here are TypeScript's UTF-16 ones.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from fadenstack.client import PLACEMENT_FAILURE, EditKind, normalize_text, placement_failure, text_sha256
from fadenstack.provenance.content import is_code, is_label, tokens_of
from fadenstack.provenance.edit_kind import similarity_classifier, suggest_edit_kind
from fadenstack.provenance.markers.html_attribute import wrap_html
from fadenstack.provenance.markers.html_nesting import record_text, record_text_sha256, split_marks_in_html
from fadenstack.provenance.markers.markdown_front_matter import with_front_matter
from fadenstack.provenance.markers.unicode_text import invisible_mark, invisible_record_ids
from fadenstack.provenance.office import (
    OfficeAnchorSpan,
    OfficeAnchorSplit,
    OfficeMarks,
    OfficeRecord,
    OfficeSpan,
    is_office_anchor,
    office_anchor_base,
    office_anchor_name,
    office_anchor_part,
    office_custom_xml_part,
    office_document_property_value,
    office_record_of_anchor,
    office_record_spans,
    office_shape_records,
    office_shape_records_after_write,
    read_office_custom_xml_part,
    split_office_anchors,
)
from fadenstack.provenance.reader_text import has_reader_text, reader_text, reader_text_sha256
from fadenstack.provenance.strings import built_in_mark_strings
from fadenstack.provenance.types import EditClassification, EditDecision

FIXTURES = Path(__file__).parent / "fixtures"
ENGLISH = built_in_mark_strings["en"]
GERMAN = built_in_mark_strings["de"]
ID = "5a0e2b5c-7f3e-4a51-9a40-6a1c55e1d3f1"


def _load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _named(items: list[dict[str, Any]]) -> list[Any]:
    return [pytest.param(v, id=v["name"]) for v in items]


# -- shared vectors ---------------------------------------------------------------------------------------------------------


def test_invisible_text_is_feff_then_fdnp_01_and_the_ids_bytes_as_variation_selectors() -> None:
    expected = (
        "\ufeff\U000e0136\U000e0134\U000e013e\U000e0140\ufe01\U000e0125\U000e0151\U000e0120\U000e0155\U000e0122\U000e0152"
        "\U000e0125\U000e0153\U000e011d\U000e0127\U000e0156\U000e0123\U000e0155\U000e011d\U000e0124\U000e0151\U000e0125\U000e0121"
        "\U000e011d\U000e0129\U000e0151\U000e0124\U000e0120\U000e011d\U000e0126\U000e0151\U000e0121\U000e0153\U000e0125\U000e0125"
        "\U000e0155\U000e0121\U000e0154\U000e0123\U000e0156\U000e0121"
    )
    assert invisible_mark(ID) == expected
    assert len(expected) == 42
    # An emoji's own variation selector just before the mark does not run into it.
    assert invisible_record_ids(f"Thanks \u2764\ufe0f{expected}") == [ID]


def test_html_one_element_with_data_ai_generated_and_the_title_the_label_and_the_id() -> None:
    en = ENGLISH.ai_generated_title(ID)
    assert wrap_html("Hello", ID, en) == f'<span data-ai-generated="{ID}" title="AI-generated {ID}">Hello</span>'
    assert (
        wrap_html("<p>Hallo</p>", ID, GERMAN.ai_generated_title(ID))
        == f'<p><span data-ai-generated="{ID}" title="KI-generiert {ID}">Hallo</span></p>'
    )
    assert (
        wrap_html('\n<P class="lead">Hi <b>there</b></P>\n', ID, en)
        == f'\n<p class="lead"><span data-ai-generated="{ID}" title="AI-generated {ID}">Hi <b>there</b></span></p>\n'
    )
    assert (
        wrap_html("<p>One.</p><p>Two.</p>", ID, en)
        == f'<div data-ai-generated="{ID}" title="AI-generated {ID}"><p>One.</p><p>Two.</p></div>'
    )
    assert (
        wrap_html("<p>One.</p><ul><li>Two</li></ul>", ID, en)
        == f'<div data-ai-generated="{ID}" title="AI-generated {ID}"><p>One.</p><ul><li>Two</li></ul></div>'
    )
    assert wrap_html("<pre>x</pre>", ID, en) == f'<div data-ai-generated="{ID}" title="AI-generated {ID}"><pre>x</pre></div>'


def test_front_matter_the_two_keys_the_id_quoted_a_blank_line_before_a_body_without_front_matter() -> None:
    assert with_front_matter("# Title\n", ID) == f'---\nai-generated: true\nai-record-id: "{ID}"\n---\n\n# Title\n'
    assert (
        with_front_matter("---\ntitle: T\n---\nBody", ID) == f'---\ntitle: T\nai-generated: true\nai-record-id: "{ID}"\n---\nBody'
    )


def test_office_the_anchor_the_custom_xml_part_and_the_document_property() -> None:
    anchor = office_anchor_name(ID)
    assert anchor == "_faden_ai_5a0e2b5c7f3e4a519a406a1c"
    assert is_office_anchor(anchor)
    part = office_custom_xml_part(
        [OfficeRecord(record_id=ID, anchor=anchor, signature="eyJhbGciOiJFUzI1NiJ9.e30.c2ln", timestamp="MIIBAQ==")]
    )
    assert part == (
        '<provenance xmlns="https://fadenstack.com/ns/provenance/1.0">'
        f'<record id="{ID}" anchor="_faden_ai_5a0e2b5c7f3e4a519a406a1c" timestamp="MIIBAQ==">'
        "eyJhbGciOiJFUzI1NiJ9.e30.c2ln</record>"
        "</provenance>"
    )
    assert read_office_custom_xml_part(part) == [
        OfficeRecord(record_id=ID, anchor=anchor, signature="eyJhbGciOiJFUzI1NiJ9.e30.c2ln", timestamp="MIIBAQ==")
    ]
    assert office_custom_xml_part([]) == '<provenance xmlns="https://fadenstack.com/ns/provenance/1.0" />'
    other = "0b6f9a3e-1c2d-4e5f-8a9b-0c1d2e3f4a5b"
    assert office_document_property_value([ID, other]) == f"true {other} {ID}"
    with pytest.raises(ValueError, match="A record id"):  # TypeScript: TypeError (a bad value is ValueError here)
        office_anchor_name("rec-1")


def test_what_needs_no_mark_labels_code_and_how_tokens_are_counted() -> None:
    for label in ["Approved", "Q3 revenue", "Due in March", "\u5df2\u6279\u51c6", ""]:
        assert is_label(label)
    for text in [
        "Approved.",
        "One two three four",
        "a" * 41,
        "\u8fd9\u662f\u4e00\u4e2a\u5f88\u957f\u7684\u4e2d\u6587\u53e5\u5b50\u5185\u5bb9",
        "Ok; next",
    ]:
        assert not is_label(text)
    for media_type in ["application/json", "text/x-python", "application/ld+json", "image/svg+xml; x=1", "text/csv"]:
        assert is_code(media_type) == (media_type not in ("image/svg+xml; x=1", "text/csv"))
    assert not is_code("text/x-markdown")
    assert not is_code("application/xhtml+xml")
    assert tokens_of("abcdefghi") == 3
    assert tokens_of("\u4eba\u5de5\u667a\u80fd abc") == 5  # four CJK characters and four others


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("RangeError", "RangeError"),
        ("InvalidOperationException", "InvalidOperationException"),
        ("InsertFailedException`1", "InsertFailedException_1"),
        ("Host error: field gone!", "Host_error:_field_gone_"),
        ("Fehler.beim-Einf\u00fcgen", "Fehler.beim-Einf_gen"),
        ("\U0001f4ceError", "__Error"),
        ("A" * 70, "A" * 64),
        ("", "Error"),
        (None, "Error"),
    ],
)
def test_a_failed_placements_code_is_the_errors_name_with_underscore_for_each_other_utf16_unit_64_at_most_error_for_none(
    name: str | None, code: str
) -> None:
    assert placement_failure(name) == code
    assert PLACEMENT_FAILURE.fullmatch(code) is not None


# -- the text a reader sees -------------------------------------------------------------------------------------------------

_READER_TEXT = _load("reader-text-vectors.json")


def test_reader_text_has_the_cases() -> None:
    assert len(_READER_TEXT) >= 15


@pytest.mark.parametrize("v", _named(_READER_TEXT))
async def test_the_text_a_reader_sees(v: dict[str, Any]) -> None:
    text = normalize_text(reader_text(v["input"], v["media_type"])) if has_reader_text(v["media_type"]) else None
    assert (None if text == "" else text) == v["text"]
    assert await reader_text_sha256(v["input"], v["media_type"]) == v["sha256"]


# -- the edit kind of a revision --------------------------------------------------------------------------------------------

_EDIT_KIND = _load("edit-kind-vectors.json")


def test_edit_kind_has_the_cases() -> None:
    assert len(_EDIT_KIND) >= 13


@pytest.mark.parametrize("v", _named(_EDIT_KIND))
def test_the_edit_kind_of_a_revision(v: dict[str, Any]) -> None:
    classified = similarity_classifier().classify(
        EditClassification(
            tool="t", declared=EditKind.REWRITTEN, media_type=v["media_type"], content=v["revised"], original=v["original"]
        )
    )
    decided = cast("EditDecision | None", classified)  # this classifier answers at once
    assert decided is not None
    assert (decided.kind, decided.reason) == (v["kind"], v["reason"])
    assert suggest_edit_kind(v["original"], v["revised"], media_type=v["media_type"]) == v["kind"]


# -- marks split for a later write, and a record's text read back -----------------------------------------------------------

_MARK_SPLIT = _load("mark-split-vectors.json")
R1 = "5a0e2b5c-7f3e-4a51-9a40-6a1c55e1d3f1"
R2 = "0b6f9a3e-1c2d-4e5f-8a9b-0c1d2e3f4a5b"
# What the agent writes later, marked as R2 (`wrap_html`).
LATER = wrap_html("We are sorry for the trouble.", R2, ENGLISH.ai_generated_title(R2))


def test_mark_split_has_the_cases() -> None:
    assert len(_MARK_SPLIT["split"]) >= 11
    assert len(_MARK_SPLIT["record_text"]) >= 7


@pytest.mark.parametrize("v", _named(_MARK_SPLIT["split"]))
async def test_split(v: dict[str, Any]) -> None:
    html = v["html"].replace("|", "", 1)
    split = split_marks_in_html(html, v["html"].index("|"))
    assert f"{split.html[: split.at]}|{split.html[split.at :]}" == v["split"]
    # R1's text is still its record's -- before the later write, and after it, with R2's own beside it.
    recorded = await reader_text_sha256(v["record"], "text/html")
    assert await record_text_sha256(html, R1) == recorded
    assert await record_text_sha256(split.html, R1) == recorded
    written = split.html[: split.at] + LATER + split.html[split.at :]
    assert await record_text_sha256(written, R1) == recorded
    assert await record_text_sha256(written, R2) == await text_sha256("We are sorry for the trouble.")


def test_split_a_place_inside_a_tag_a_comment_or_a_character_reference_is_refused() -> None:
    # TypeScript: RangeError.
    with pytest.raises(ValueError):  # noqa: PT011
        split_marks_in_html("<p>a</p>", 2)
    with pytest.raises(ValueError):  # noqa: PT011
        split_marks_in_html("a<!-- b -->c", 4)
    with pytest.raises(ValueError):  # noqa: PT011
        split_marks_in_html("a&amp;b", 3)
    with pytest.raises(ValueError):  # noqa: PT011
        split_marks_in_html("ab", 3)
    split = split_marks_in_html("a&amp;b", 6)
    assert (split.html, split.at) == ("a&amp;b", 6)


@pytest.mark.parametrize("v", _named(_MARK_SPLIT["record_text"]))
async def test_record_text(v: dict[str, Any]) -> None:
    assert (normalize_text(record_text(v["html"], v["record_id"])) or None) == v["text"]
    expected = None if v["text"] is None else await text_sha256(v["text"])
    assert await record_text_sha256(v["html"], v["record_id"]) == expected


# -- Office anchors ---------------------------------------------------------------------------------------------------------

_ANCHORS = _load("office-anchor-vectors.json")


def _spans(items: list[dict[str, Any]]) -> list[OfficeAnchorSpan]:
    return [OfficeAnchorSpan(name=a["name"], start=a["start"], end=a["end"]) for a in items]


def _plain(items: list[dict[str, Any]]) -> list[OfficeSpan]:
    return [OfficeSpan(start=a["start"], end=a["end"]) for a in items]


def _text_of(text: str, spans: list[OfficeSpan]) -> str | None:
    return "".join(text[s.start : s.end] for s in spans) if spans else None


def test_office_anchors_have_the_cases() -> None:
    assert len(_ANCHORS["names"]) >= 20
    assert len(_ANCHORS["parts"]) >= 6
    assert len(_ANCHORS["split"]) >= 14
    assert len(_ANCHORS["record_spans"]) >= 10


@pytest.mark.parametrize("v", _named(_ANCHORS["names"]))
def test_office_anchor_name(v: dict[str, Any]) -> None:
    assert office_anchor_base(v["anchor"]) == v["base"]
    assert is_office_anchor(v["anchor"]) == (v["base"] is not None)
    if v["base"] is not None:
        assert len(v["anchor"]) <= OfficeMarks.ANCHOR_MAX_LENGTH


@pytest.mark.parametrize("v", _named(_ANCHORS["parts"]))
def test_office_anchor_part(v: dict[str, Any]) -> None:
    if v["result"] is None:
        with pytest.raises(ValueError):  # noqa: PT011
            office_anchor_part(v["anchor"], v["part"])
    else:
        assert office_anchor_part(v["anchor"], v["part"]) == v["result"]


@pytest.mark.parametrize("v", _named(_ANCHORS["split"]))
def test_office_anchor_split(v: dict[str, Any]) -> None:
    anchors = _spans(v["anchors"])
    written = _plain(v["written"])
    done = split_office_anchors(anchors, written, v["own"], v["taken"])
    now = {a.name: a for a in anchors}
    for name in done.removed:
        del now[name]
    for a in done.set:
        now[a.name] = a
    after = sorted((a.name, a.start, a.end) for a in now.values())
    assert after == sorted((a["name"], a["start"], a["end"]) for a in v["after"])
    for record, text in v["records"].items():
        assert _text_of(v["text"], office_record_spans(list(now.values()), record)) == text
    # Done again, nothing changes: what it left holds nothing written of another record's.
    assert split_office_anchors(list(now.values()), written, v["own"], v["taken"]) == OfficeAnchorSplit(set=[], removed=[])


@pytest.mark.parametrize("v", _named(_ANCHORS["record_spans"]))
def test_office_record_spans(v: dict[str, Any]) -> None:
    assert _text_of(v["text"], office_record_spans(_spans(v["anchors"]), v["record"])) == v["record_text"]


def test_every_part_number_taken_the_text_after_the_write_stays_without_an_anchor() -> None:
    r1 = office_anchor_name(ID)
    r2 = office_anchor_name("0b6f9a3e-1c2d-4e5f-8a9b-0c1d2e3f4a5b")
    taken = [office_anchor_part(r1, i + 2) for i in range(98)]
    split = split_office_anchors(
        [OfficeAnchorSpan(name=r1, start=0, end=20), OfficeAnchorSpan(name=r2, start=5, end=10)],
        [OfficeSpan(start=5, end=10)],
        r2,
        taken,
    )
    assert split == OfficeAnchorSplit(set=[OfficeAnchorSpan(name=r1, start=0, end=5)], removed=[])


def test_a_part_maps_to_its_record_in_the_custom_xml_part() -> None:
    other = "0b6f9a3e-1c2d-4e5f-8a9b-0c1d2e3f4a5b"
    records = read_office_custom_xml_part(
        office_custom_xml_part(
            [
                OfficeRecord(record_id=ID, anchor=office_anchor_name(ID), signature="eyJ.e30.a"),
                OfficeRecord(record_id=other, anchor="", signature="eyJ.e30.b"),  # no anchor written: the id's
            ]
        )
    )
    found = office_record_of_anchor(records, office_anchor_part(office_anchor_name(ID), 7))
    assert found is not None
    assert found.record_id == ID
    found = office_record_of_anchor(records, office_anchor_name(ID).upper().replace("_FADEN_AI_", "_faden_ai_"))
    assert found is not None
    assert found.record_id == ID
    found = office_record_of_anchor(records, f"{office_anchor_name(other)}_2")
    assert found is not None
    assert found.record_id == other
    assert office_record_of_anchor(records, "_faden_ai_7d1e8f203a4b4c5d9e6fa0b1") is None
    assert office_record_of_anchor(records, "_Toc1") is None


# -- PowerPoint's shape tags ------------------------------------------------------------------------------------------------

_SHAPES = _load("office-shape-vectors.json")


def test_shape_tags_have_the_cases() -> None:
    assert OfficeMarks.SHAPE_RECORDS_TAG == "FADEN_AI_RECORDS"
    assert len(_SHAPES["read"]) >= 8
    assert len(_SHAPES["after_write"]) >= 8


@pytest.mark.parametrize("v", _named(_SHAPES["read"]))
def test_shape_records_read(v: dict[str, Any]) -> None:
    assert office_shape_records(v["records"], v["record"]) == v["ids"]


@pytest.mark.parametrize("v", _named(_SHAPES["after_write"]))
def test_shape_records_after_a_write(v: dict[str, Any]) -> None:
    value = office_shape_records_after_write(v["records"], v["record"], v["record_id"], partial=cast("bool", v["partial"]))
    assert value == v["value"]
    # Read back with FADEN_AI_RECORD set to the record: the list as written, the record last.
    assert office_shape_records(value, v["record_id"]) == value.split(" ")


def test_a_write_needs_a_record_id() -> None:
    with pytest.raises(ValueError, match="A record id"):  # TypeScript: TypeError
        office_shape_records_after_write(None, None, "rec-1", partial=True)
