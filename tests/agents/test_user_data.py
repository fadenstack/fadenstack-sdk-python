"""Whose data the stores keep: the person's store names and the move of an older SDK's shared data into the user's folder. The
person's own AI (standalone) and a governed server's user `standalone` must not share a store. OWASP ASVS 5.0 V8 (data
separation). TypeScript: `test/standaloneKeys.test.ts`. .NET: `UserStorageTests.cs` and `StandaloneFolderTests.cs`.

Not ported: the two `standaloneKeys.test.ts` cases that keep `localStorage` entries apart (`personalLocalEntries` and
`deletePersonalLocalEntries` are the browser's, see `fadenstack.agents.user_data`). The `UserStorageTests.cs` cases that build an
agent (`With_a_principal_sessions_and_approvals_go_to_the_users_folder`,
`Two_users_on_one_device_never_share_what_they_allowed_always`,
`Without_a_principal_they_stay_in_the_shared_folders_of_an_older_sdk`, `A_store_the_host_passed_is_used_as_it_is`) and
`The_first_user_adopts_what_an_older_sdk_kept` as an agent start need the agent; the move itself is tested here. In
`standaloneKeys.test.ts` the assertion that a user `standalone` of another tenant keeps the id `standalone` is not ported: the
.NET SDK marks that user too (`governed_user_id`), and `to_agent_principal` follows TypeScript; the name function is tested
with the pair given by hand.

Added for the port: `user_store_name`, `user_local_key`, `user_data_folder`, and what the move logs.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents.log import AgentLog
from fadenstack.agents.user_data import (
    STANDALONE_PRINCIPAL,
    PrincipalIds,
    adopt_user_data,
    user_data_folder,
    user_local_key,
    user_store_name,
)
from fadenstack.client.logging import LogEvent
from fadenstack.client.models import AgentPrincipal, to_agent_principal
from fadenstack.client.storage import paths


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path):
        yield


class ListLogger:
    def __init__(self) -> None:
        self.events: list[LogEvent] = []

    def log(self, event: LogEvent) -> None:
        self.events.append(event)


def governed(tenant: str, user: str) -> AgentPrincipal:
    principal = to_agent_principal({"tenant_id": tenant, "user_id": user, "agent_id": "a-1"})
    assert principal is not None
    return principal


def data(tmp_path: Path, *parts: str) -> Path:
    return Path(tmp_path, "data", *parts)


def users(tmp_path: Path, *parts: str) -> Path:
    return data(tmp_path, "users", *parts)


# -- standaloneKeys.test.ts ----------------------------------------------------------------------------------------------


def test_the_standalone_persons_stores_keep_their_names() -> None:
    assert user_store_name("fadenstack-sessions", STANDALONE_PRINCIPAL) == "fadenstack-sessions:standalone:standalone"
    assert user_local_key("language", STANDALONE_PRINCIPAL) == "fadenstack.language:standalone:standalone"


def test_the_standalone_persons_stores_are_not_the_stores_of_a_governed_user_named_standalone_in_a_tenant_named_standalone() -> (
    None
):
    person = governed("standalone", "standalone")
    assert person.user_id == "governed:standalone"
    name = user_store_name("fadenstack-sessions", person)
    assert name == "fadenstack-sessions:standalone:governed:standalone"
    assert name != user_store_name("fadenstack-sessions", STANDALONE_PRINCIPAL)
    assert user_store_name("fadenstack-sessions", governed("standalone", "standalone")) == name  # deterministic


def test_the_standalone_persons_stores_cannot_be_reached_by_an_id_that_escapes_to_the_same_text() -> None:
    # encodeURIComponent escapes a colon, so no id makes `governed:standalone` unescaped but this one.
    marked = user_store_name("b", governed("standalone", "standalone"))
    assert user_store_name("b", PrincipalIds("standalone", "governed%3Astandalone")) != marked
    assert user_store_name("b", PrincipalIds("standalone", "governed standalone")) != marked


def test_the_names_are_kept_for_other_ids_a_user_standalone_in_another_tenant_standalone_in_capitals_and_any_other_id() -> None:
    assert user_store_name("b", PrincipalIds("acme", "standalone")) == "b:acme:standalone"
    # PARITY: TypeScript keeps `Standalone` as it is (its store names carry the tenant); the device's folders here are .NET's,
    # without the tenant, so `Standalone` in any case is marked as .NET marks it (`governed_user_id`).
    assert governed("standalone", "Standalone").user_id == "governed:Standalone"
    assert user_store_name("b", governed("standalone", "Standalone")) != user_store_name("b", STANDALONE_PRINCIPAL)
    assert user_store_name("b", governed("t-1", "u 1")) == "b:t-1:u%201"


# -- the names -----------------------------------------------------------------------------------------------------------


def test_a_server_that_names_no_user_gets_the_shared_name() -> None:
    assert user_store_name("fadenstack-sessions", None) == "fadenstack-sessions"
    assert user_local_key("prompts", None) == "fadenstack.prompts"


def test_the_names_escape_as_encode_uri_component_does() -> None:
    # letters, digits and - _ . ! ~ * ' ( ) stay; everything else is percent-escaped as UTF-8, a colon included
    assert user_store_name("b", PrincipalIds("a:b/c", "x y")) == "b:a%3Ab%2Fc:x%20y"
    assert user_store_name("b", PrincipalIds("t.1", "Zoë")) == "b:t.1:Zo%C3%AB"
    assert user_store_name("b", PrincipalIds("t", "a-b_c!~*'()")) == "b:t:a-b_c!~*'()"
    assert user_store_name("b", PrincipalIds("t", "\U0001f600")) == "b:t:%F0%9F%98%80"


def test_a_governed_users_marker_keeps_its_colon_and_the_rest_is_escaped() -> None:
    assert user_store_name("b", PrincipalIds("t", "governed:a b")) == "b:t:governed:a%20b"
    assert user_store_name("b", PrincipalIds("t", "governed:a:b")) == "b:t:governed:a%3Ab"


def test_the_stores_folder_is_the_users_own_or_the_shared_one(tmp_path: Path) -> None:
    assert user_data_folder("sessions", None) == str(data(tmp_path, "sessions"))
    assert user_data_folder("preferences", PrincipalIds("t-1", "u-1")) == str(users(tmp_path, "u-1", "preferences"))
    assert user_data_folder("preferences", governed("standalone", "standalone")) == str(
        users(tmp_path, "governed.standalone", "preferences")
    )
    assert users(tmp_path, "u-1", "preferences").is_dir()  # created, as `FadenstackPaths.User` does


# -- UserStorageTests.cs: the move ---------------------------------------------------------------------------------------


def test_the_first_user_adopts_what_an_older_sdk_kept(tmp_path: Path) -> None:
    Path(paths.data("sessions", "docs-assistant"), "s1.jsonl").write_text("x")
    Path(paths.data("approvals"), "a.json").write_text("x")
    Path(paths.data("preferences"), "reasoning.json").write_text("{}")
    logs = ListLogger()

    adopt_user_data("u-1", logs)

    assert users(tmp_path, "u-1", "sessions", "docs-assistant", "s1.jsonl").is_file()
    assert users(tmp_path, "u-1", "approvals", "a.json").is_file()
    assert users(tmp_path, "u-1", "preferences", "reasoning.json").is_file()  # the thinking level goes with them
    assert not data(tmp_path, "sessions").exists()
    assert not data(tmp_path, "approvals").exists()
    assert not data(tmp_path, "preferences").exists()
    (event,) = logs.events
    assert (event.event_id, event.event_name, event.level, event.fields["Folders"]) == (2004, "DataAdopted", "information", 3)
    assert event.message == "The earlier sessions and approvals (3 folders) moved into the user's own folder"
    assert AgentLog.DATA_ADOPTED.event_id == 2004


def test_nothing_moves_once_any_user_has_a_folder(tmp_path: Path) -> None:
    paths.user("someone-else")
    Path(paths.data("sessions"), "s1.jsonl").write_text("x")
    adopt_user_data("u-1", ListLogger())
    assert data(tmp_path, "sessions", "s1.jsonl").is_file()
    assert not users(tmp_path, "u-1").exists()


def test_nothing_happens_without_older_data(tmp_path: Path) -> None:
    logs = ListLogger()
    adopt_user_data("u-1", logs)
    assert not users(tmp_path).exists()
    assert logs.events == []


def test_only_the_folders_there_are_moved_and_counted(tmp_path: Path) -> None:
    Path(paths.data("preferences"), "reasoning.json").write_text("{}")
    logs = ListLogger()
    adopt_user_data("u-1", logs)
    assert users(tmp_path, "u-1", "preferences", "reasoning.json").is_file()
    assert logs.events[0].fields["Folders"] == 1


def test_a_move_that_the_system_refuses_is_logged_by_kind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Path(paths.data("sessions"), "s1.jsonl").write_text("x")

    def refuse(source: str, target: str) -> None:
        raise PermissionError(f"{source} -> {target}")

    monkeypatch.setattr(os, "rename", refuse)
    logs = ListLogger()
    adopt_user_data("u-1", logs)
    (event,) = logs.events
    assert (event.event_id, event.event_name, event.level) == (2005, "DataAdoptionFailed", "warning")
    assert event.fields["ErrorType"] == "UnauthorizedAccessException"
    assert str(tmp_path) not in event.message
    assert AgentLog.DATA_ADOPTION_FAILED.event_id == 2005
    assert data(tmp_path, "sessions", "s1.jsonl").is_file()


# -- StandaloneFolderTests.cs --------------------------------------------------------------------------------------------


def test_standalone_keeps_its_folder(tmp_path: Path) -> None:
    assert paths.user_folder(paths.STANDALONE_USER_ID) == str(users(tmp_path, "standalone"))
    assert paths.user(paths.STANDALONE_USER_ID) == str(users(tmp_path, "standalone"))
    assert paths.user(paths.STANDALONE_USER_ID, "keys") == str(users(tmp_path, "standalone", "keys"))


@pytest.mark.parametrize("user", ["standalone", "Standalone", "STANDALONE"])
def test_a_governed_user_named_standalone_lands_elsewhere(tmp_path: Path, user: str) -> None:
    user_id = paths.governed_user_id(user)
    folder = paths.user_folder(user_id)
    assert str(users(tmp_path, "standalone")).casefold() != folder.casefold()
    assert folder == str(users(tmp_path, paths.user_segment(user_id)))
    assert folder == paths.user_folder(paths.governed_user_id(user))  # deterministic
    assert paths.user(user_id, "sessions") == os.path.join(folder, "sessions")
    assert not users(tmp_path, "standalone").exists()


@pytest.mark.parametrize("user", ["standalone ", "standalone.", "stand/alone", "u-1"])
def test_another_user_id_keeps_its_safe_name(tmp_path: Path, user: str) -> None:
    assert paths.governed_user_id(user) == user
    assert paths.user_folder(paths.governed_user_id(user)) == str(users(tmp_path, paths.user_segment(user)))
    assert str(users(tmp_path, "standalone")).casefold() != paths.user_folder(user).casefold()


def test_a_server_id_that_starts_with_the_marker_never_gets_the_governed_standalone_folder(tmp_path: Path) -> None:
    # A server id literally "governed:standalone" got users/governed.standalone/, the folder of the governed person named
    # "standalone". It gets the marker once more, so its folder is its own.
    literal = paths.governed_user_id("governed:standalone")
    assert literal == "governed:governed:standalone"
    assert paths.user_folder(literal) == str(users(tmp_path, paths.user_segment(literal)))
    assert os.path.basename(paths.user_folder(literal)).startswith("governed.h.")
    assert paths.user_folder(paths.governed_user_id("standalone")) != paths.user_folder(literal)
    assert paths.user_folder(paths.governed_user_id("standalone")) == str(users(tmp_path, "governed.standalone"))  # unchanged
    assert paths.user_folder(paths.governed_user_id("Governed:x")) == str(
        users(tmp_path, paths.user_segment("Governed:x"))
    )  # another case: no marker


def test_no_safe_name_can_equal_the_governed_folder() -> None:
    # safe_name turns every dot into an underscore, so a folder name with a dot comes from no id's safe name.
    assert "." not in paths.safe_name("governed.standalone")


def test_deleting_the_governed_standalone_user_leaves_the_persons_own_folder(tmp_path: Path) -> None:
    Path(paths.user("standalone", "keys"), "k").write_text("own")
    governed_folder = paths.user(paths.governed_user_id("standalone"), "sessions")
    assert paths.delete_under_data(os.path.dirname(governed_folder))
    assert users(tmp_path, "standalone", "keys", "k").is_file()


def test_the_folder_standalone_still_does_not_count_as_a_person_for_the_move_from_before_0_3_0(tmp_path: Path) -> None:
    paths.user("standalone")
    Path(paths.data("sessions"), "s1.jsonl").write_text("x")
    adopt_user_data(paths.governed_user_id("standalone"), ListLogger())
    assert users(tmp_path, "governed.standalone", "sessions", "s1.jsonl").is_file()  # the governed person adopts them
    assert not users(tmp_path, "standalone", "sessions").exists()


def test_a_standalone_start_never_takes_the_older_data(tmp_path: Path) -> None:
    Path(paths.data("sessions"), "s1.jsonl").write_text("x")
    adopt_user_data(paths.STANDALONE_USER_ID, ListLogger())
    assert data(tmp_path, "sessions", "s1.jsonl").is_file()


def test_a_governed_folder_counts_as_a_person_so_nothing_moves_again(tmp_path: Path) -> None:
    paths.user(paths.governed_user_id("standalone"))
    Path(paths.data("sessions"), "s1.jsonl").write_text("x")
    adopt_user_data("u-1", ListLogger())
    assert data(tmp_path, "sessions", "s1.jsonl").is_file()


# -- UserStorageTests.cs: the principal ----------------------------------------------------------------------------------


def test_a_principal_counts_only_with_a_tenant_a_user_and_an_agent() -> None:
    principal = to_agent_principal({"tenant_id": "t-1", "user_id": "u-1", "agent_id": "a-1", "device_id": None})
    assert principal is not None
    assert principal.user_id == "u-1"
    assert to_agent_principal({"tenant_id": "t-1", "user_id": "", "agent_id": "a-1"}) is None
    assert to_agent_principal(None) is None
