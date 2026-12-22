"""What the export holds beyond sessions and approvals, through a whole agent. TypeScript: `test/personalExport.test.ts` (the
cases run `exportMyData` over IndexedDB databases). .NET: `DataRightsTests.cs` (the export). The reader of the person's files on
its own is in `test_personal_data.py`; the same files on `write_export` in `test_data_rights.py`.

Adaptations: the person's other data is files in `users/user-1/` (`preferences`, `skills`, `mcp`, `provenance`, `keys`), and the
export is a zip; a row that is not plain data is a file that is not valid JSON.

Not portable: "deleteMyData removes the person's localStorage keys and counts them, and leaves another person's" (a browser's
`localStorage`; the person's folder goes whole, in `test_data_rights_agent.py`).
"""

from __future__ import annotations

import io
import os
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents import data_rights
from fadenstack.agents.agent import FadenstackAgent
from fadenstack.agents.approvals import ApprovalDecision, ApprovalRequest
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.my_data import MyDataOptions
from fadenstack.client.storage import paths
from fadenstack.testing import FakeAgent, FakeGateway
from fadenstack.testing.fake_gateway import FakeReply

from .agent_level_support import USERS, agent_for, kept_id
from .my_data_support import PROTECTOR, folder_of, write
from .test_data_rights import seed_persons_files

SECRETS = ("s3cret-header", "s3cret-query", "s3cret-pw", "s3cret-unknown", "s3cret-user", "s3cret-env", "s3cret-arg")


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> Iterator[None]:
    with paths.use_root_for_tests(tmp_path / "root"):
        yield


@pytest.fixture(autouse=True)
def _protector(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(data_rights, "default_protector", lambda: PROTECTOR)


def gateway() -> FakeGateway:
    return FakeGateway(users=USERS, principal=True, model=lambda _request: FakeReply(text="Hi."), agents=[FakeAgent(slug="docs")])


async def _approve(_request: ApprovalRequest) -> ApprovalDecision:
    return ApprovalDecision.approve()


async def anna() -> FadenstackAgent:
    def configure(builder: AgentBuilder) -> AgentBuilder:
        return builder.use_approvals(_approve).use_secret_protector(PROTECTOR)

    return await agent_for(gateway(), "anna@example.com", configure, memory_sessions=False)


async def exported(agent: FadenstackAgent) -> dict[str, str]:
    data = io.BytesIO()
    await agent.export_my_data(data, MyDataOptions())
    data.seek(0)
    with zipfile.ZipFile(data) as archive:
        return {name: archive.read(name).decode("utf-8") for name in archive.namelist()}


async def test_hands_over_every_database_of_the_person_without_a_secret_and_without_key_material() -> None:
    seed_persons_files(kept_id("user-1"))
    seed_persons_files(kept_id("user-2"))
    write(folder_of(kept_id("user-1")), "preferences/reasoning.json", '{"docs":"high-anna"}')
    write(folder_of(kept_id("user-2")), "preferences/reasoning.json", '{"docs":"high-ben"}')
    agent = await anna()

    files = await exported(agent)

    everything = "\n".join(files.values())
    for secret in SECRETS:
        assert secret not in everything
    assert "s3cret-signing-key" not in everything  # the key material of the provenance
    assert "-ben" not in everything
    assert "high-anna" in everything
    assert "Keeps notes." in everything  # the person's own skill
    assert "r1" in everything  # a provenance record
    assert "https://mcp.example.com/mcp" in everything  # the server, as an address without user, password, query or fragment
    assert "README.txt" in files
    assert "key" in files["README.txt"].lower()
    await agent.dispose()


async def test_skips_a_database_that_does_not_exist_and_makes_none() -> None:
    write(folder_of(kept_id("user-1")), "skills/only/SKILL.md", "---\nname: only\ndescription: Only one.\n---\n")
    agent = await anna()

    files = await exported(agent)

    assert any("only" in name for name in files)
    assert not os.path.exists(os.path.join(folder_of(kept_id("user-1")), "mcp"))  # noqa: ASYNC240
    assert not os.path.exists(os.path.join(folder_of(kept_id("user-1")), "provenance"))  # noqa: ASYNC240
    await agent.dispose()


async def test_hands_over_the_web_search_settings_and_never_the_sealed_brave_key_and_deleting_removes_them() -> None:
    folder = folder_of(kept_id("user-1"))
    write(folder, "preferences/web-search.json", '{"provider":"searxng","searxngUrl":"https://searx.example.org/"}')
    write(folder, "keys/web-search-brave.key", "SEALED-BRAVE-KEY")
    agent = await anna()

    files = await exported(agent)

    assert "searx.example.org" in "\n".join(files.values())
    assert "SEALED-BRAVE-KEY" not in "\n".join(files.values())
    await agent.delete_my_data()
    assert not os.path.exists(os.path.join(folder, "preferences", "web-search.json"))  # noqa: ASYNC240
    assert not os.path.exists(os.path.join(folder, "keys", "web-search-brave.key"))  # noqa: ASYNC240
    await agent.dispose()


@pytest.mark.xfail(
    strict=True, reason="PARITY: the export copies a person's file as it is; only read_personal_databases checks plain data"
)
async def test_counts_a_row_that_is_not_plain_data_instead_of_throwing_and_never_hands_it_over() -> None:
    """TypeScript personalExport.test.ts:157-167 counts a row that is not plain data (`counts.unreadable` is 2) and leaves it out
    of the document. `_PersonsFiles.add_folder` (`data_rights.py` line 650) copies the files of `preferences` as they are, as
    .NET's export does (`DataRights.cs`); the plain-data check and the count belong to `read_personal_databases`
    (`personal_data.py`), which `build_export` uses for the export document only (`test_personal_data.py` has the case there)."""
    folder = folder_of(kept_id("user-1"))
    write(folder, "preferences/reasoning.json", '{"docs":"high"}')
    write(folder, "preferences/damaged.json", "{not json BLOBTEXT")
    write(folder, "preferences/nan.json", '{"a":NaN}')
    agent = await anna()
    data = io.BytesIO()

    counts = await agent.export_my_data(data, MyDataOptions())

    assert counts.unreadable >= 2
    assert "BLOBTEXT" not in "\n".join((await exported(agent)).values())
    await agent.dispose()
