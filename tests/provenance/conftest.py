"""The provenance tests run in English, whatever language the computer is set to (the TypeScript tests run where the host's
language is English)."""

from __future__ import annotations

import pytest

from fadenstack.provenance import strings


@pytest.fixture(autouse=True)
def _english_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(strings, "host_languages", lambda: ["en"])


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "timing: checks that untrusted input is read in linear time; the bounds are generous")
