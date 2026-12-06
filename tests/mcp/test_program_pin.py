"""A local server's program is pinned: the path and SHA-256 of the file its command names, and of a script among the arguments.
Before every start it is hashed again; a changed, moved or missing file does not start, says so with the server's label, and waits
for "Use the new program". OWASP ASVS 5.0 V15 (integrity of what is run). .NET: `McpProgramPinTests`.

PARITY: .NET's host keeps the module in step with the store; this module reads the store at the start of every turn, so a test
makes the turn (`boot`) where .NET awaits the host's load. The programs that start are the fake of `stdio_fake.py` (a `.cmd` on
Windows, a shell script elsewhere, that runs the interpreter of the test), so changing "the program" changes a file of the test's
folder. Not ported (the tools catalog's tests): `A_test_of_a_saved_program_that_changed_is_refused_in_the_catalog` and
`Importing_pins_the_program_like_adding_one_does`; the manifest is read from `McpModule.mcp_programs`, which the agent adds to
the device block.
"""

from __future__ import annotations

import hashlib
import os
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fadenstack.mcp import FileMcpServerStore, McpServerState, MemoryMcpServerStore
from fadenstack.mcp.program_pin import (
    McpProgramChange,
    McpProgramPin,
    compare,
    observe,
    only_runner_checked,
    pin_of,
    resolve,
)
from fadenstack.mcp.validator import McpProblem

from .rig import Rig, ask, server, standalone
from .stdio_fake import change_program, write_program
from .test_store import FILE, Reversing, read_file, write_file


def sha(path: Path | str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def put(root: Path, name: str, content: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def program(label: str, command: Path | str, *arguments: str, **more: Any):
    return server(label, "", command=str(command), arguments=arguments, **more)


def new_store(root: Path) -> FileMcpServerStore:
    return FileMcpServerStore(root / "user", Reversing())


async def boot(store: FileMcpServerStore | MemoryMcpServerStore) -> Rig:
    """One run of the app: a module over `store`, and the agent's first turn."""
    rig = standalone(None, mcp={"store": store})
    await ask(rig, "hi")
    return rig


def state_of(rig: Rig, label: str) -> McpServerState:
    status = rig.module.status_of(label)
    assert status is not None
    return status.state


# ---- the pin ----


def test_a_pin_holds_the_full_path_and_hash_of_the_program_and_of_a_script_among_the_arguments(tmp_path: Path) -> None:
    exe = put(tmp_path, "bin/runner.exe", "runner v1")
    script = put(tmp_path, "app/server.py", "print('v1')")

    pin = pin_of(program("notes", exe, str(script), "--flag"))

    assert pin is not None
    assert (pin.path, pin.sha256) == (os.path.abspath(exe), sha(exe))
    assert (pin.script_path, pin.script_sha256) == (os.path.abspath(script), sha(script))
    assert len(pin.sha256) == 64
    assert (datetime.now(UTC) - pin.pinned_at).total_seconds() < 60


def test_a_script_is_looked_for_in_the_working_folder_and_an_argument_that_is_no_file_is_no_script(tmp_path: Path) -> None:
    exe = put(tmp_path, "bin/runner.exe", "runner")
    script = put(tmp_path, "work/index.js", "js")

    pin = pin_of(program("notes", exe, "index.js", "--port=1", working_folder=str(tmp_path / "work")))
    package = pin_of(program("pkg", exe, "@scope/server", "--x"))

    assert pin is not None
    assert (pin.script_path, pin.script_sha256) == (os.path.abspath(script), sha(script))
    assert package is not None
    assert package.script_path is None
    assert package.script_sha256 is None


def test_a_command_that_names_no_file_has_no_pin_and_an_address_has_none_either(tmp_path: Path) -> None:
    assert pin_of(program("x", tmp_path / "not-there.exe")) is None
    assert pin_of(server("local-web", "http://127.0.0.1:8123/mcp")) is None


def test_a_command_without_a_folder_is_looked_for_on_the_path_of_the_entry_and_the_first_hit_counts(tmp_path: Path) -> None:
    first = put(tmp_path, "p1/tool-ab12cd", "one")
    put(tmp_path, "p2/tool-ab12cd", "two")
    path = os.pathsep.join([str(tmp_path / "p1"), str(tmp_path / "p2")])

    pin = pin_of(program("t", "tool-ab12cd", environment={"PATH": path}))

    assert pin is not None
    assert pin.path == os.path.abspath(first)
    assert pin.sha256 == sha(first)


def test_on_windows_the_command_is_found_through_pathext_and_elsewhere_by_its_plain_name(tmp_path: Path) -> None:
    cmd = put(tmp_path, "bin/npx.CMD", "@echo off")
    plain = put(tmp_path, "bin/tool", "x")
    folder = str(tmp_path / "bin")
    ext = ".COM;.EXE;.BAT;.CMD"

    assert resolve("npx", None, folder, path_ext=ext, windows=True) == os.path.abspath(cmd)
    assert resolve("npx.CMD", None, folder, path_ext=ext, windows=True) == os.path.abspath(cmd)
    assert resolve("tool", None, folder, path_ext=ext, windows=True) == os.path.abspath(plain)
    assert resolve("npx", None, folder, path_ext=".EXE", windows=True) is None
    # not on Windows: PATHEXT means nothing
    assert resolve("npx", None, folder, path_ext=".CMD", windows=False) is None
    assert resolve("tool", None, folder, path_ext=".CMD", windows=False) == os.path.abspath(plain)


def test_a_runner_with_a_package_name_says_only_the_runner_is_checked_and_a_runner_with_a_script_does_not(tmp_path: Path) -> None:
    runner = put(tmp_path, "bin/npx.cmd", "x")
    script = put(tmp_path, "app/server.js", "js")
    package = replace(program("pkg", runner, "@scope/server"), program_pin=pin_of(program("pkg", runner, "@scope/server")))
    with_script = replace(program("own", runner, str(script)), program_pin=pin_of(program("own", runner, str(script))))
    other = program("own2", put(tmp_path, "bin/my-server.exe", "x"), "--x")

    assert only_runner_checked(package)
    assert not only_runner_checked(with_script)
    assert not only_runner_checked(other)  # no runner: the file is the program
    assert not only_runner_checked(server("local-web", "http://127.0.0.1:8123/mcp"))


def test_the_comparison_tells_a_changed_file_from_a_moved_one_from_a_missing_one(tmp_path: Path) -> None:
    exe = put(tmp_path, "bin/a.exe", "v1")
    script = put(tmp_path, "app/s.py", "v1")
    pin = pin_of(program("x", exe, str(script)))
    assert pin is not None

    assert compare(pin, replace(pin, pinned_at=datetime.now(UTC))) == McpProgramChange.NONE
    assert compare(pin, replace(pin, sha256="a" * 64)) == McpProgramChange.HASH
    assert compare(pin, replace(pin, script_sha256="b" * 64)) == McpProgramChange.HASH
    assert compare(pin, replace(pin, path=str(tmp_path / "other" / "a.exe"))) == McpProgramChange.PATH
    assert compare(pin, replace(pin, script_path=str(tmp_path / "other" / "s.py"))) == McpProgramChange.PATH
    assert compare(pin, None) == McpProgramChange.MISSING
    assert compare(pin, replace(pin, script_path=None, script_sha256=None)) == McpProgramChange.MISSING
    assert compare(replace(pin, script_path=None, script_sha256=None), pin) == McpProgramChange.PATH


# ---- the store ----


async def test_adding_pins_the_program_whatever_pin_the_entry_came_with_and_the_pin_survives_a_new_store(tmp_path: Path) -> None:
    exe = put(tmp_path, "bin/a.exe", "v1")
    forged = McpProgramPin(path=str(exe), sha256="0" * 64, pinned_at=datetime.now(UTC))
    store = new_store(tmp_path)

    await store.save(replace(program("a", exe), program_pin=forged))
    await store.save(server("local-web", "http://127.0.0.1:8123/mcp"))

    found = await store.get("a")
    assert found is not None
    assert found.program_pin is not None
    assert found.program_pin.sha256 == sha(exe)
    web = await store.get("local-web")
    assert web is not None
    assert web.program_pin is None
    again = await new_store(tmp_path).get("a")
    assert again is not None
    assert again.program_pin == found.program_pin


async def test_an_edit_that_keeps_the_program_keeps_its_pin_and_one_that_changes_the_command_pins_again(tmp_path: Path) -> None:
    one = put(tmp_path, "bin/a.exe", "v1")
    two = put(tmp_path, "bin/b.exe", "v2")
    store = new_store(tmp_path)
    await store.save(program("a", one))
    first = (await store.get("a")).program_pin  # type: ignore[union-attr]  # pyright: ignore[reportOptionalMemberAccess]
    one.write_text("changed behind the app's back", encoding="utf-8")

    saved = await store.get("a")
    assert saved is not None
    await store.save(replace(saved, call_timeout=None, trusted=True))
    kept = await store.get("a")
    assert kept is not None
    assert kept.program_pin == first  # the switch is no word on the program

    await store.save(replace(kept, command=str(two)))
    changed = await store.get("a")
    assert changed is not None
    assert changed.program_pin is not None
    assert changed.program_pin.sha256 == sha(two)


async def test_an_entry_with_a_command_that_names_no_file_yet_is_kept_without_a_pin(tmp_path: Path) -> None:
    store = new_store(tmp_path)

    await store.save(program("a", tmp_path / "later.exe"))

    found = await store.get("a")
    assert found is not None
    assert found.program_pin is None


# ---- the start ----


async def test_a_program_that_is_as_pinned_starts_and_one_with_other_content_does_not(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "prog")
    store = new_store(tmp_path)
    started = tmp_path / "starts"
    await store.save(program("good", launcher, environment={"FAKE_STARTS_FILE": str(started)}))
    first = await boot(store)
    assert state_of(first, "good") == McpServerState.RUNNING
    assert started.read_text(encoding="utf-8").count("x") == 1

    # another run of the app: the file was changed meanwhile
    change_program(launcher)
    second = await boot(store)

    status = second.module.status_of("good")
    assert status is not None
    assert status.state == McpServerState.PROGRAM_CHANGED
    assert status.program_change == McpProgramChange.HASH
    assert status.detail == "The program of good changed since you added it."
    assert started.read_text(encoding="utf-8").count("x") == 1  # nothing was started
    saved = await store.get("good")
    assert saved is not None
    assert saved.enabled  # the person's switch is untouched; the server waits for them
    assert status.tools == []


async def test_a_script_with_other_content_a_moved_program_and_a_missing_one_each_refuse_the_start(tmp_path: Path) -> None:
    exe = put(tmp_path, "bin/a.exe", "v1")
    script = put(tmp_path, "app/s.py", "v1")
    gone = put(tmp_path, "bin/gone.exe", "x")
    scripted = pin_of(program("scripted", exe, str(script)))
    plain = pin_of(program("gone", gone))
    assert scripted is not None
    assert plain is not None
    script.write_text("v2", encoding="utf-8")
    gone.unlink()

    def entry(label: str, command: Path, pin: McpProgramPin, *arguments: str) -> dict[str, Any]:
        return {
            "label": label,
            "enabled": True,
            "command": str(command),
            "arguments": list(arguments),
            "programPin": {
                "path": pin.path,
                "sha256": pin.sha256,
                "scriptPath": pin.script_path,
                "scriptSha256": pin.script_sha256,
                "pinnedAt": "2026-12-01T10:00:00.0000000+00:00",
            },
        }

    moved_pin = replace(scripted, path=str(tmp_path / "elsewhere" / "a.exe"), script_path=None, script_sha256=None)
    write_file(
        tmp_path / "user",
        {
            "version": 1,
            "servers": [
                entry("moved", exe, moved_pin),
                entry("scripted", exe, scripted, str(script)),
                entry("gone", gone, plain),
            ],
        },
    )

    rig = await boot(new_store(tmp_path))

    found = {label: rig.module.status_of(label) for label in ("moved", "scripted", "gone")}
    assert {k: (v.state, v.program_change) for k, v in found.items() if v is not None} == {
        "moved": (McpServerState.PROGRAM_CHANGED, McpProgramChange.PATH),
        "scripted": (McpServerState.PROGRAM_CHANGED, McpProgramChange.HASH),
        "gone": (McpServerState.PROGRAM_CHANGED, McpProgramChange.MISSING),
    }


async def test_using_the_new_program_pins_it_starts_the_server_and_goes_into_the_audit_log_by_label_only(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "prog")
    store = new_store(tmp_path)
    await store.save(program("files", launcher))
    change_program(launcher)
    rig = await boot(store)
    assert state_of(rig, "files") == McpServerState.PROGRAM_CHANGED

    answer = await rig.module.confirm_new_program("files")
    await ask(rig, "again")

    assert answer.is_valid
    saved = await store.get("files")
    assert saved is not None
    assert saved.program_pin is not None
    assert saved.program_pin.sha256 == sha(launcher)
    assert state_of(rig, "files") == McpServerState.RUNNING
    audit = [(a.event, a.source, a.state) for a in await store.audit()]
    assert audit == [("local_mcp.program_changed", "files", "hash"), ("local_mcp.program_confirmed", "files", "confirmed")]
    assert str(tmp_path) not in (Path(store.folder) / "audit.jsonl").read_text(encoding="utf-8")


async def test_using_the_new_program_when_the_file_is_gone_changes_nothing_and_a_label_without_a_program_is_no_program(
    tmp_path: Path,
) -> None:
    launcher = write_program(tmp_path / "prog")
    store = new_store(tmp_path)
    await store.save(program("files", launcher))
    await store.save(server("local-web", "http://127.0.0.1:1/mcp"))
    before = (await store.get("files")).program_pin  # type: ignore[union-attr]  # pyright: ignore[reportOptionalMemberAccess]
    launcher.unlink()
    rig = await boot(store)

    assert (await rig.module.confirm_new_program("files")).problem == McpProblem.COMMAND_INVALID
    assert (await rig.module.confirm_new_program("local-web")).problem == McpProblem.LABEL_MISSING
    assert (await rig.module.confirm_new_program("nothing")).problem == McpProblem.LABEL_MISSING

    after = await store.get("files")
    assert after is not None
    assert after.program_pin == before
    assert state_of(rig, "files") == McpServerState.PROGRAM_CHANGED


async def test_an_entry_kept_before_pins_is_pinned_at_its_next_successful_start_once_and_then_watched(tmp_path: Path) -> None:
    folder = tmp_path / "prog"
    path = folder / ("later.cmd" if sys.platform == "win32" else "later")
    started = tmp_path / "starts"
    store = new_store(tmp_path)
    await store.save(program("old", path, environment={"FAKE_STARTS_FILE": str(started)}))  # no file yet: kept without a pin
    assert (await store.get("old")).program_pin is None  # type: ignore[union-attr]  # pyright: ignore[reportOptionalMemberAccess]
    made = write_program(folder, "later")
    assert made == path

    rig = await boot(store)

    assert state_of(rig, "old") == McpServerState.RUNNING
    pinned = await store.get("old")
    assert pinned is not None
    assert pinned.program_pin is not None
    assert pinned.program_pin.sha256 == sha(path)
    assert [(a.event, a.source, a.state) for a in await store.audit()] == [("local_mcp.program_pinned", "old", "first_start")]
    await ask(rig, "again")
    assert started.read_text(encoding="utf-8").count("x") == 1  # pinning did not restart the running server

    # the same run: the server is watched from now on (a restart checks the file)
    change_program(path)
    await rig.module.set_enabled("old", False)
    await ask(rig, "off")
    await rig.module.set_enabled("old", True)
    await ask(rig, "on")
    assert state_of(rig, "old") == McpServerState.PROGRAM_CHANGED
    events = [a.event for a in await store.audit()]
    assert events.count("local_mcp.program_pinned") == 1  # once


async def test_a_server_over_http_has_no_program_to_pin_or_check(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    await store.save(server("local-web", "http://127.0.0.1:1/mcp"))

    rig = await boot(store)

    saved = await store.get("local-web")
    assert saved is not None
    assert saved.program_pin is None
    assert await store.audit() == []
    assert rig.module.status_of("local-web") is not None


async def test_the_manifests_device_block_names_each_enabled_program_by_file_name_and_pinned_hash_and_no_address_server(
    tmp_path: Path,
) -> None:
    launcher = write_program(tmp_path / "secret-user" / "bin", "server-files")
    store = new_store(tmp_path)
    await store.save(program("files", launcher, "--token=s3cret-arg"))
    await store.save(replace(program("off", put(tmp_path, "bin/other.exe", "v1")), enabled=False))
    await store.save(server("local-web", "http://127.0.0.1:1/mcp"))

    rig = await boot(store)

    [one] = rig.module.mcp_programs()
    assert (one.name, one.program, one.sha256) == ("files", launcher.name, sha(launcher))
    text = repr(rig.module.mcp_programs())
    assert "secret-user" not in text
    assert "s3cret" not in text
    assert str(tmp_path) not in text


async def test_a_program_pinned_at_its_first_start_is_in_the_block_of_that_same_start(tmp_path: Path) -> None:
    folder = tmp_path / "prog"
    path = folder / ("later.cmd" if sys.platform == "win32" else "later")
    store = new_store(tmp_path)
    await store.save(program("old", path))  # kept before pins: no file yet, no pin
    write_program(folder, "later")

    rig = await boot(store)

    [one] = rig.module.mcp_programs()
    assert (one.name, one.program, one.sha256) == ("old", path.name, sha(path))


async def test_the_log_and_the_status_of_a_changed_program_hold_the_label_and_the_kind_never_a_path_or_an_argument(
    tmp_path: Path,
) -> None:
    launcher = write_program(tmp_path / "secret-user" / "bin")
    store = new_store(tmp_path)
    await store.save(program("files", launcher, "--token=s3cret-arg"))
    change_program(launcher)

    rig = await boot(store)

    status = rig.module.status_of("files")
    assert status is not None
    audit = "\n".join(f"{a.event} {a.source} {a.state}" for a in await store.audit())
    seen = "\n".join(line.message for line in rig.logs.lines) + "\n" + (status.detail or "") + "\n" + audit
    assert any("files" in line.message and "Hash" in line.message for line in rig.logs.mcp)
    assert "secret-user" not in seen
    assert "s3cret" not in seen
    assert str(tmp_path) not in seen
    assert read_file(tmp_path / "user" / FILE) is not None


async def test_a_changed_program_is_told_once_not_at_every_turn(tmp_path: Path) -> None:
    launcher = write_program(tmp_path / "prog")
    store = new_store(tmp_path)
    await store.save(program("files", launcher))
    change_program(launcher)
    rig = await boot(store)

    await ask(rig, "again")
    await ask(rig, "and again")

    assert [(a.event, a.state) for a in await store.audit()] == [("local_mcp.program_changed", "hash")]
    assert len([line for line in rig.logs.mcp if line.event_id == 3010 and "files" in line.message]) == 1


def test_observe_gives_none_for_a_command_that_cannot_be_read(tmp_path: Path) -> None:
    assert observe(str(tmp_path), (), None, None) is None  # a folder is no program
