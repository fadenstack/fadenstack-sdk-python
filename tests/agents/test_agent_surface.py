"""Added for the port: the parts of `agent.ts` and `builder.ts` that are not classes (TypeScript has no test of them): the
profile's age limit, the name of an undescribed app, and the app's description as a frozen value."""

from dataclasses import FrozenInstanceError
from datetime import timedelta

import pytest

from fadenstack.agents.agent import PROFILE_MAX_AGE, FadenstackAgent
from fadenstack.agents.builder import UNDESCRIBED_APP_NAME, AgentBuilder, AppDescription


def test_the_profile_is_read_again_after_a_minute() -> None:
    assert timedelta(seconds=60) == PROFILE_MAX_AGE


def test_an_app_without_a_description_has_the_sdk_name() -> None:
    assert UNDESCRIBED_APP_NAME == "Fadenstack SDK app"


def test_an_app_description_keeps_what_it_was_given_and_is_frozen() -> None:
    app = AppDescription(name="Word add-in", version="1.2")
    assert (app.name, app.version, app.display_names, app.context, app.ui) == ("Word add-in", "1.2", None, None, None)
    with pytest.raises(FrozenInstanceError):
        app.name = "other"  # type: ignore[misc]


def test_create_builder_gives_a_new_builder_each_time() -> None:
    first, second = FadenstackAgent.create_builder(), FadenstackAgent.create_builder()
    assert isinstance(first, AgentBuilder)
    assert first is not second
