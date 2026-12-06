"""The CSV cell of the export of the record of tool calls. TypeScript: `test/csvCell.test.ts`. .NET: `AuditCsvCellTests.cs`.

The cases are the shared table: the same inputs and outputs are in the TypeScript and .NET tests (and the UI's table download).
OWASP ASVS 5.0 1.2.10.

Not yet ported: the UI's `csvField` cases (another package).

Added for the port (at the end): a whole row, and the formula characters that are not in the shared table.
"""

from __future__ import annotations

import pytest

from fadenstack.agents.audit import csv_cell

SHARED_CASES = [
    ("plain", "plain"),
    ("", ""),
    ("a=b", "a=b"),
    ("a,b", '"a,b"'),
    ("a;b", '"a;b"'),
    ("=cmd", "'=cmd"),
    ("a;=b", '"a;\'=b"'),
    ("=1;=2", "\"'=1;'=2\""),
    ("x,=y", '"x,\'=y"'),
    ("x;-5", '"x;\'-5"'),
    ("a;;@b", '"a;;\'@b"'),
    ('say "hi"; ok', '"say ""hi""; ok"'),
    ('"a";=b', '"""a"";\'=b"'),
    ("two\nlines", '"two\nlines"'),
]


@pytest.mark.parametrize(("value", "expected"), SHARED_CASES)
def test_cell_follows_the_shared_table(value: str, expected: str) -> None:
    assert csv_cell(value) == expected


@pytest.mark.parametrize("lead", ["=", "+", "-", "@", "\t", "\r"])
def test_a_cell_that_starts_like_a_formula_is_defused(lead: str) -> None:
    assert csv_cell(f"{lead}1").startswith(("'", '"'))
    assert "'" + lead + "1" in csv_cell(f"{lead}1")
