"""The off-switch's client part (core 0.7.1): the 403 `agent_disabled` told from other refusals, and the profile's `enabled`.
The .NET SDK's AgentDisabledTests. TypeScript: `test/agentDisabled.test.ts`.
"""

import pytest

from fadenstack.client.errors import ErrorCodes, FadenstackApiError, FadenstackError, is_agent_disabled
from fadenstack.client.models import to_agent_profile


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        (403, "agent_disabled", True),
        (403, "agent_not_granted", False),
        (403, "agent_retired", False),
        (403, None, False),
        (400, "agent_disabled", False),
    ],
)
def test_is_told_apart_from_other_errors(status: int, code: str | None, expected: bool) -> None:
    error = FadenstackApiError(status, "No.", code=code, type="permission_error")
    assert error.is_agent_disabled is expected
    assert is_agent_disabled(error) is expected
    wrapper = FadenstackError("wrapped", cause=error)
    assert is_agent_disabled(wrapper) is expected  # also what an error was caused by


def test_has_its_code() -> None:
    assert ErrorCodes.AGENT_DISABLED == "agent_disabled"
    assert is_agent_disabled(None) is False  # TypeScript passes a string, which is no error either


def test_says_false_when_the_server_says_so_and_true_when_the_key_is_missing_as_from_an_older_server() -> None:
    assert to_agent_profile({"id": "a", "slug": "docs", "name": "Docs", "enabled": False}).enabled is False
    assert to_agent_profile({"id": "a", "slug": "docs", "name": "Docs", "enabled": True}).enabled is True
    assert to_agent_profile({"id": "a", "slug": "docs", "name": "Docs"}).enabled is True
