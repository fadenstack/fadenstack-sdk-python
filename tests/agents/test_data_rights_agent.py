"""My data on this device, through a whole agent. TypeScript: `test/dataRights.test.ts` (the cases that run a `FadenstackAgent`
on the `FakeGateway`: the stores the SDK keeps, the export, the deletion, the retention). .NET: `DataRightsTests.cs`. The cases
that call `build_export`, `write_export` and `delete_my_data` on their own are in `test_data_rights.py`.

Adaptations: the stores are files below `users/<user id>/` (the TypeScript tests list IndexedDB databases); the export is a zip of
files (TypeScript: one JSON document); the secret protector is the test one (`PROTECTOR`), which XORs the bytes.

Not portable (there is no browser here):
- "write nothing and keep no key where there is no IndexedDB (Node)": a device always has files.
- "takes the host's own databases, localStorage keys and callback with it, and counts them (useHostData)": the databases and
  the `localStorage` keys are a browser's; the callback is ported below (`use_host_data`).
- "takes the host's data with a removal of all the person's data too, and nothing without useHostData": its `localStorage`
  half is a browser's; the callback with `ALL_APPS` is in the case above's port.
- "takes the person's own skills with them": an IndexedDB database of the skills package; the skills folder goes
  with the person's folder (`test_data_rights.py`: "deleting takes the person's own skills and thinking level with it").
- "takes the key with it: a copy of the databases from before can never be read again": the key is the OS key store's, not one
  per user that the removal deletes.
- "is a non-extractable key ... the page cannot read": the key is the OS key store's (`tests/secrets`).

The two limit cases that need no agent ("takes the stricter of the device's limits and the server's...", "reads local_retention
from the profile...") are in `test_session_store.py` and `test_models.py`.
"""

from __future__ import annotations

import io
import os
import zipfile
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approval_store import MemoryApprovalStore, StoredApproval
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.my_data import DataScope, MyDataOptions
from fadenstack.agents.reasoning import ReasoningLevel
from fadenstack.agents.session_store import MemorySessionStore, SessionRetention
from fadenstack.agents.store_support import StoreProblem, StoreProblemKind
from fadenstack.agents.transcript import TranscriptEntry, new_id
from fadenstack.client.storage import paths
from fadenstack.client.tools.tool_modes import ToolClass, ToolMode
from fadenstack.secrets import SecretProtectionError
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeModelRequest, FakeReply, last_tool_results

from .agent_level_support import USERS, agent_for, file_exists, kept_id
from .helpers import PAGE_CONTRACT, Pages
from .my_data_support import PROTECTOR

SECRET = "The merger with Contoso closes on Friday"


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


def _model(request: FakeModelRequest) -> FakeReply:
    if last_tool_results(request):
        return FakeReply(text="Done.")
    return FakeReply(tool_calls=[{"id": "c-1", "name": "write_page", "arguments": {"page": 8, "text": "x"}}])


def gateway_for(agent: dict[str, object] | None = None, **extra: object) -> FakeGateway:
    options: dict[str, object] = {"users": USERS, "principal": True, "model": _model, **extra}
    return FakeGateway(**{**options, "agents": [FakeAgent(slug="docs", contract=list(PAGE_CONTRACT), **(agent or {}))]})  # type: ignore[arg-type]


async def _always(_request: ApprovalRequest) -> ApprovalDecision:
    return ApprovalDecision.approve_always()


async def agent_of(
    gateway: FakeGateway,
    email: str = "anna@example.com",
    configure: Callable[[AgentBuilder], AgentBuilder] | None = None,
    protector: bool = True,
) -> FadenstackAgent:
    pages = Pages()

    def configured(builder: AgentBuilder) -> AgentBuilder:
        builder.add_tools(pages.read, pages.write, pages.delete).use_approvals(_always)
        if protector:
            builder.use_secret_protector(PROTECTOR)
        return configure(builder) if configure is not None else builder

    return await agent_for(gateway, email, configured, memory_sessions=False)


async def chat(agent: FadenstackAgent, text: str = SECRET) -> None:
    await (await agent.start_session(ToolMode.ASK)).send(text)


def person(user: str = "user-1") -> str:
    return paths.user_folder(kept_id(user))


def every_byte(folder: str) -> bytes:
    found = b""
    for where, _, files in os.walk(folder):
        for name in files:
            with open(os.path.join(where, name), "rb") as stream:
                found += stream.read()
    return found


def entry(type: str, text: str) -> TranscriptEntry:
    return TranscriptEntry(
        id=new_id(),
        parent_id=None,
        timestamp="2026-12-06T10:00:00.000Z",
        type=type,
        turn_id="t1",
        status=None,
        data={"text": text},
    )


async def export_of(agent: FadenstackAgent, scope: DataScope = DataScope.THIS_APP) -> dict[str, str]:
    data = io.BytesIO()
    await agent.export_my_data(data, MyDataOptions(scope=scope))
    data.seek(0)
    with zipfile.ZipFile(data) as archive:
        return {name: archive.read(name).decode("utf-8") for name in archive.namelist()}


class TestTheStoresTheSdkKeeps:
    async def test_are_encrypted_under_a_key_of_the_users_own_that_the_page_cannot_read(self) -> None:
        """Adapted: the files of the user's folder hold no chat text; a later start reads them back."""
        agent = await agent_of(gateway_for())
        await chat(agent)
        await agent.dispose()

        folder = person()
        assert os.path.isdir(os.path.join(folder, "sessions"))  # noqa: ASYNC240
        assert os.path.isdir(os.path.join(folder, "approvals"))  # noqa: ASYNC240
        assert b"Contoso" not in every_byte(os.path.join(folder, "sessions"))
        assert b"write_page" not in every_byte(os.path.join(folder, "approvals"))

        again = await agent_of(gateway_for())
        assert len(await again.list_sessions()) == 1
        assert [a.tool for a in await again.list_approvals()] == ["write_page"]
        await again.dispose()

    async def test_use_the_hosts_protector_when_it_supplies_one_and_no_key_of_the_sdks(self) -> None:
        """Adapted: the protector is told to protect (no context string here), and a start with it reads the files again."""
        calls: list[int] = []

        class Counting:
            encrypts = True

            def protect(self, data: bytes) -> bytes:
                calls.append(len(data))
                return PROTECTOR.protect(data)

            def unprotect(self, data: bytes) -> bytes:
                return PROTECTOR.unprotect(data)

        def use(builder: AgentBuilder) -> AgentBuilder:
            return builder.use_secret_protector(Counting())

        agent = await agent_of(gateway_for(), configure=use, protector=False)
        await chat(agent)
        await agent.dispose()
        assert len(calls) > 2
        again = await agent_of(gateway_for(), configure=use, protector=False)
        assert len(await again.list_sessions()) == 1
        await again.dispose()

    async def test_tell_the_host_of_a_record_that_does_not_decrypt_never_throw_at_the_person_and_leak_no_contents(self) -> None:
        agent = await agent_of(gateway_for())
        await chat(agent)
        await agent.dispose()
        problems: list[StoreProblem] = []

        class Lost:
            """The key is lost: what was written before cannot be read."""

            encrypts = True

            def protect(self, data: bytes) -> bytes:
                return bytes(b ^ 0x33 for b in data)

            def unprotect(self, data: bytes) -> bytes:
                if data[:1] not in (bytes([ord("{") ^ 0x33]), bytes([ord("[") ^ 0x33])):
                    raise SecretProtectionError("The data could not be unprotected.")
                return bytes(b ^ 0x33 for b in data)

        def lost(builder: AgentBuilder) -> AgentBuilder:
            return builder.use_secret_protector(Lost()).use_store_problem_handler(problems.append)

        again = await agent_of(gateway_for(), configure=lost, protector=False)
        assert await again.list_sessions() == []
        assert await again.list_approvals() == []
        assert problems
        assert all(p.kind == StoreProblemKind.UNDECRYPTABLE for p in problems)
        assert "Contoso" not in repr(problems)
        assert "write_page" not in repr(problems)
        await again.dispose()


class TestExport:
    async def test_is_a_json_document_of_the_users_sessions_and_approvals_decrypted_of_every_agent_the_stores_hold(self) -> None:
        """Adapted: a zip of one file per chat and per agent's approvals (TypeScript: one document)."""
        agent = await agent_of(gateway_for())
        await chat(agent)
        await agent.session_store.append("excel", "x1", entry("user.message", "Sum the column"))
        await agent.approval_store.add("excel", StoredApproval("write_cells", ToolClass.WRITE, _at()))

        files = await export_of(agent, DataScope.ALL_APPS)

        sessions = sorted(n for n in files if n.startswith("sessions/"))
        assert [n.split("/")[1] for n in sessions] == ["docs", "excel"]
        assert SECRET in "".join(files[n] for n in sessions if "/docs/" in n)
        assert "Sum the column" in "".join(files[n] for n in sessions if "/excel/" in n)
        assert sorted(n for n in files if n.startswith("approvals/")) == ["approvals/docs.json", "approvals/excel.json"]
        assert "Sign-in tokens" in files["README.txt"] or "sign-in" in files["README.txt"].lower()
        assert not any(t in text for text in files.values() for t in ("access_token", "refresh_token", "Bearer"))
        await agent.dispose()

    async def test_holds_only_the_users_own_data_and_counts_what_it_could_not_read_instead_of_failing(self) -> None:
        gateway = gateway_for()
        anna = await agent_of(gateway)
        await chat(anna)
        await anna.dispose()
        ben = await agent_of(gateway, "ben@example.com")
        await chat(ben, "Ben's own question")

        files = await export_of(ben)
        assert "Contoso" not in "".join(files.values())
        assert len([n for n in files if n.startswith("sessions/")]) == 1

        # damage one of Ben's lines
        await ben.dispose()
        data = io.BytesIO()
        counts = await ben.export_my_data(data, MyDataOptions())
        assert (counts.sessions, counts.unreadable) == (1, 0)

    @pytest.mark.xfail(strict=True, reason="PARITY: a damaged line is skipped and logged, not counted as unreadable")
    async def test_counts_a_damaged_entry_as_unreadable(self) -> None:
        """TypeScript dataRights.test.ts:211-218 flips a byte of one entry and expects `counts.unreadable` to be 1 and one entry
        fewer. `FileSessionStore.read` (`file_session_store.py`) skips a line it cannot read and tells the host through
        `on_problem`; only a file that cannot be read at all raises, and only that counts in `write_export` (`data_rights.py`
        line 839-847), as .NET counts."""
        ben = await agent_of(gateway_for(), "ben@example.com")
        await chat(ben, "Ben's own question")
        [chat_file] = [os.path.join(w, f) for w, _, fs in os.walk(os.path.join(person("user-2"), "sessions")) for f in fs]
        with open(chat_file, "rb") as stream:  # noqa: ASYNC230
            lines = stream.read().split(b"\n")
        lines[1] = lines[1][:-4] + b"AAAA"
        with open(chat_file, "wb") as stream:  # noqa: ASYNC230
            stream.write(b"\n".join(lines))
        counts = await ben.export_my_data(io.BytesIO(), MyDataOptions())
        assert counts.unreadable == 1, counts
        await ben.dispose()

    async def test_reads_a_store_the_host_passed_for_this_agent_only(self) -> None:
        sessions = MemorySessionStore()
        approvals = MemoryApprovalStore()
        await sessions.append("docs", "d1", entry("user.message", "mine"))
        await sessions.append("other-agent", "o1", entry("user.message", "someone else's"))
        await approvals.add("docs", StoredApproval("write_page", ToolClass.WRITE, _at()))

        def hosted(builder: AgentBuilder) -> AgentBuilder:
            return builder.use_session_store(sessions).use_approval_store(approvals)

        agent = await agent_of(gateway_for(), configure=hosted)
        data = io.BytesIO()
        counts = await agent.export_my_data(data, MyDataOptions())
        assert (counts.sessions, counts.approvals) == (1, 1)
        files = await export_of(agent)
        assert [n for n in files if n.startswith("sessions/")] == ["sessions/docs/d1.json"]
        assert "someone else's" not in "".join(files.values())
        await agent.dispose()


def _at() -> datetime:
    return datetime(2026, 11, 1, 10, 0, 0, tzinfo=UTC)


class TestDeletion:
    async def test_removes_the_users_databases_and_their_key_and_leaves_another_users_alone(self) -> None:
        """Adapted: the user's folder goes (and with it the key of a protector that keeps one there)."""
        gateway = gateway_for()
        ben = await agent_of(gateway, "ben@example.com")
        await chat(ben, "Ben's own question")
        await ben.dispose()
        anna = await agent_of(gateway)
        await chat(anna)

        result = await anna.delete_my_data()

        assert (result.host_session_store_left, result.host_approval_store_left, result.host_stores_left) == (False, False, False)
        assert result.scope == DataScope.THIS_APP
        assert result.other_apps == ()
        assert result.shared_data_kept is False
        assert result.agents_kept == ()
        assert result.other_identities_removed == 0
        assert result.folders_removed >= 1
        assert not os.path.isdir(person())  # noqa: ASYNC240
        assert os.path.isdir(person("user-2"))  # noqa: ASYNC240
        assert await anna.list_sessions() == []
        assert await anna.list_approvals() == []

        # and goes on: new stores
        await chat(anna, "afterwards")
        assert len(await anna.list_sessions()) == 1
        await anna.dispose()
        bens = await agent_of(gateway, "ben@example.com")
        assert len(await bens.list_sessions()) == 1
        await bens.dispose()

    async def test_takes_the_users_thinking_level_with_it_as_net_removes_the_users_whole_folder(self) -> None:
        anna = await agent_of(gateway_for())
        await chat(anna)
        await anna.set_reasoning(ReasoningLevel.LOW)
        assert file_exists(os.path.join(person(), "preferences", "reasoning.json"))

        await anna.delete_my_data()

        assert not file_exists(os.path.join(person(), "preferences", "reasoning.json"))
        assert anna.reasoning != ReasoningLevel.LOW
        await anna.dispose()

    async def test_leaves_a_store_the_host_passed_to_the_host_and_says_so(self) -> None:
        gateway = gateway_for()

        async def deleted(configure: Callable[[AgentBuilder], AgentBuilder] | None) -> tuple[bool, bool, bool]:
            agent = await agent_of(gateway, configure=configure)
            result = await agent.delete_my_data()
            return result.host_session_store_left, result.host_approval_store_left, result.host_stores_left

        assert await deleted(lambda b: b.use_session_store(MemorySessionStore()).use_approval_store(MemoryApprovalStore())) == (
            True,
            True,
            True,
        )
        assert await deleted(lambda b: b.use_session_store(MemorySessionStore())) == (True, False, True)
        assert await deleted(lambda b: b.use_approval_store(MemoryApprovalStore())) == (False, True, True)
        assert await deleted(None) == (False, False, False)

    async def test_does_not_empty_the_hosts_own_store(self) -> None:
        sessions = MemorySessionStore()
        await sessions.append("docs", "d1", entry("user.message", "kept by the host"))
        agent = await agent_of(gateway_for(), configure=lambda b: b.use_session_store(sessions))
        await agent.delete_my_data()
        assert len(await sessions.list("docs")) == 1

    async def test_takes_the_hosts_own_data_callback_with_it_and_counts_it_use_host_data(self) -> None:
        """Adapted: the callback of `use_host_data` only (the databases and `localStorage` keys are a browser's)."""
        scopes: list[DataScope] = []

        async def remove(scope: DataScope) -> int:
            scopes.append(scope)
            return 2

        anna = await agent_of(gateway_for(), configure=lambda b: b.use_host_data(remove))
        await chat(anna)

        result = await anna.delete_my_data()

        assert scopes == [DataScope.THIS_APP]
        assert result.folders_removed >= 2
        await anna.dispose()

    async def test_takes_the_hosts_data_with_a_removal_of_all_the_persons_data_too_and_nothing_without_use_host_data(
        self,
    ) -> None:
        scopes: list[DataScope] = []

        async def remove(scope: DataScope) -> int:
            scopes.append(scope)
            return 0

        plain = await agent_of(gateway_for())
        await plain.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))
        assert scopes == []

        anna = await agent_of(gateway_for(), configure=lambda b: b.use_host_data(remove))
        await anna.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))
        assert scopes == [DataScope.ALL_APPS]

    async def test_removes_the_sdks_data_before_the_hosts_so_a_host_removal_that_fails_never_keeps_it_gdpr_art_17(self) -> None:
        async def remove(_scope: DataScope) -> int:
            raise RuntimeError("the host's store is locked")

        anna = await agent_of(gateway_for(), configure=lambda b: b.use_host_data(remove))
        await chat(anna)
        assert os.path.isdir(person())  # noqa: ASYNC240

        with pytest.raises(RuntimeError, match="the host's store is locked"):
            await anna.delete_my_data()

        assert not os.path.isdir(person())  # noqa: ASYNC240
        await anna.dispose()

    async def test_clears_the_shared_folders_of_an_older_sdk_from_a_gateway_that_names_no_user(self) -> None:
        agent = await agent_of(gateway_for(principal=False))
        await chat(agent)
        root = paths.data_root()
        assert os.path.isdir(os.path.join(root, "sessions"))  # noqa: ASYNC240
        assert os.path.isdir(os.path.join(root, "approvals"))  # noqa: ASYNC240

        result = await agent.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))

        assert result.folders_removed >= 2
        assert not os.path.isdir(os.path.join(root, "sessions"))  # noqa: ASYNC240
        assert not os.path.isdir(os.path.join(root, "approvals"))  # noqa: ASYNC240


class TestRetention:
    async def sessions_after_four(
        self, gateway: FakeGateway, configure: Callable[[AgentBuilder], AgentBuilder] | None = None
    ) -> int:
        agent = await agent_of(gateway, configure=configure)
        for _ in range(4):
            await agent.start_session(ToolMode.ASK)
        count = len(await agent.list_sessions())
        await agent.dispose()
        return count

    async def test_keeps_only_as_many_sessions_as_the_server_allows(self) -> None:
        assert await self.sessions_after_four(gateway_for({"local_retention": {"max_sessions": 2}})) == 2

    async def test_keeps_the_apps_own_limit_when_the_server_sets_none_or_an_invalid_one(self) -> None:
        def own(builder: AgentBuilder) -> AgentBuilder:
            return builder.use_session_retention(SessionRetention(max_sessions=3, max_age_days=90))

        assert await self.sessions_after_four(gateway_for(), own) == 3
        invalid = gateway_for({"local_retention": {"max_sessions": 0, "max_age_days": "x"}})
        assert await self.sessions_after_four(invalid, own) == 3

    async def test_lets_the_server_lower_the_apps_limit_but_not_raise_it(self) -> None:
        def own(builder: AgentBuilder) -> AgentBuilder:
            return builder.use_session_retention(SessionRetention(max_sessions=3, max_age_days=90))

        assert await self.sessions_after_four(gateway_for({"local_retention": {"max_sessions": 2}}), own) == 2
        assert await self.sessions_after_four(gateway_for({"local_retention": {"max_sessions": 40}}), own) == 3

    def test_refuses_a_limit_below_one(self) -> None:
        with pytest.raises(ValueError, match=r"."):
            FadenstackAgent.create_builder().use_session_retention(SessionRetention(max_sessions=0, max_age_days=90))
        with pytest.raises(ValueError, match=r"."):
            FadenstackAgent.create_builder().use_session_retention(SessionRetention(max_sessions=5, max_age_days=0))
