"""The test suite's start-up: no test ever writes into the OS user's own folders. An agent without stores of its own keeps its
sessions, approvals and record of tool calls in the person's folder; here that folder is a temporary one, fresh for each test.
A test that points the roots elsewhere (`paths.use_root_for_tests`) still can; when it lets go, this one is in force again. .NET:
the test assembly sets `FadenstackPaths.FallbackRootForTests` at its start.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.client.storage import paths

_SUITE_ROOT = tempfile.mkdtemp(prefix="fadenstack-tests-")


def pytest_configure(config: pytest.Config) -> None:
    """Before any test module is imported: whatever resolves a folder at import time gets the suite's temporary one."""
    paths.set_fallback_root_for_tests(_SUITE_ROOT)


def pytest_unconfigure(config: pytest.Config) -> None:
    paths.set_fallback_root_for_tests(None)
    shutil.rmtree(_SUITE_ROOT, ignore_errors=True)


@pytest.fixture(autouse=True)
def _fresh_fallback_root(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """Each test starts with empty folders of its own, so no test reads what another left."""
    root = tmp_path_factory.mktemp("fadenstack-root")
    paths.set_fallback_root_for_tests(str(root))
    try:
        yield root
    finally:
        paths.set_fallback_root_for_tests(_SUITE_ROOT)
