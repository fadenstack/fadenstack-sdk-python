"""The words the module's marks show: the same in all five languages as before they moved out of the UI package, the title is
the label, a space and the record id, and the reader knows every language's title. TypeScript: `@fadenstack/provenance`
`strings.test.ts`.

Not yet ported: "are read back in every built-in language" needs `ProvenanceReader` (`reader.py`), see the test.
Not portable: none (the host's languages come from `host_languages`, which the test replaces where TypeScript stubs
`navigator`).
"""

from __future__ import annotations

import pytest

from fadenstack.provenance import strings
from fadenstack.provenance.strings import built_in_mark_strings, mark_strings_for

ID = "0193b5d2-7c4e-7a10-8f00-000000000001"


@pytest.mark.parametrize(
    ("tag", "label"),
    [
        ("en", "AI-generated"),
        ("de", "KI-generiert"),
        ("fr", "G\u00e9n\u00e9r\u00e9 par IA"),
        ("es", "Generado por IA"),
        ("zh-Hans", "\u4eba\u5de5\u667a\u80fd\u751f\u6210"),
    ],
)
def test_the_mark_texts_are_the_same_words_in(tag: str, label: str) -> None:
    assert built_in_mark_strings[tag].ai_generated == label
    assert built_in_mark_strings[tag].ai_generated_title(ID) == f"{label} {ID}"
    assert mark_strings_for(tag).ai_generated == label


def test_the_mark_texts_find_a_regional_languages_a_scripts_and_english_when_none_fits() -> None:
    assert mark_strings_for("de-AT").ai_generated == "KI-generiert"
    assert mark_strings_for("zh-CN").ai_generated == "\u4eba\u5de5\u667a\u80fd\u751f\u6210"
    assert mark_strings_for("zh-TW").ai_generated == "AI-generated"  # Traditional is another script
    assert mark_strings_for(["ja", "fr-CA"]).ai_generated == "G\u00e9n\u00e9r\u00e9 par IA"
    assert mark_strings_for("not a language!").ai_generated == "AI-generated"


def test_the_mark_texts_follow_the_hosts_languages_without_one_given(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(strings, "host_languages", lambda: ["ja", "es-MX"])
    assert mark_strings_for().ai_generated == "Generado por IA"


def test_the_mark_texts_are_read_back_in_every_built_in_language() -> None:
    assert list(built_in_mark_strings) == ["en", "de", "fr", "es", "zh-Hans"]
    reader = pytest.importorskip("fadenstack.provenance.reader")
    reader_of = reader.ProvenanceReader()
    for texts in built_in_mark_strings.values():
        found = reader_of.from_html(f'<span title="{texts.ai_generated_title(ID)}">x</span>')
        assert [(f.carrier, f.record_id) for f in found] == [("html-title", ID)]
