"""The file token store keeps an agent's sign-in between runs, the way the .NET SDK's does, and lets one process at a time
renew it. .NET: `AuthTests` (the file store), `TokenStoreFailureTests`, `TokenRenewalAcrossProcessesTests`, `PairingTests` (a
stored token set without a user) and `SecretProtectionUseTests` (a store created after `use_protector` takes it).

Adaptations: the first two renewal cases give the provider the store as its `locks`; a `FadenstackError` stands for .NET's
`FadenstackException`; a file another process holds without sharing is a Windows thing, so that case is skipped elsewhere (on
Unix the lock is advisory and a read goes through).

Not ported: `The_memory_store_lets_one_holder_at_a_time_renew_a_sign_in` (it tests `MemoryTokenStore`, not this store), the other
`SecretProtectionUseTests` cases (they test `use_protector` itself), and the net48 and OS key store cases.

Added here, Windows only: the compatibility cases at the end load the .NET SDK's own assembly in PowerShell 7 and prove that a
sign-in this store wrote is read by `Fadenstack.Auth.FileTokenStore`, that one it wrote is read here (and its protected JSON is
this store's, byte for byte), and that the two take the same lock file. They need a built `Fadenstack.Client.dll` of the .NET SDK
(the sibling `fadenstack-sdk-dotnet` checkout, or the folder named in `FADENSTACK_SDK_DOTNET`) and are skipped without one.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import httpx2
import pytest

from fadenstack.client.auth.file_token_store import FileTokenStore, TokenStoreLock, _encode, _try_lock
from fadenstack.client.auth.tokens import AgentTokenProvider, LockManagerLike, SignedInUser, TokenSet
from fadenstack.client.errors import FadenstackError
from fadenstack.client.logging import LogEvent
from fadenstack.client.storage import paths
from fadenstack.secrets import SecretProtectionError, default_protector, use_protector
from fadenstack.secrets.secret_protection import reset_for_tests

from .clock import body_of, json_response

KEY = "https://faden.test/|docs"
AGENT = "docs-assistant"
USER_ID = "3f2c1d4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f"


def fits(store: FileTokenStore) -> tuple[TokenStoreLock, LockManagerLike]:
    """A store is a lock, and fits where the provider asks for one (`pyright` checks it)."""
    return store, store


REFRESH_EXPIRES_AT = datetime.now(UTC).replace(microsecond=0) + timedelta(days=1)
"""Read once: two calls of `tokens()` either side of a second would otherwise differ."""


def tokens() -> TokenSet:
    return TokenSet(
        access_token="SECRET-A",
        access_expires_at=datetime(2026, 10, 30, 10, 0, tzinfo=UTC),
        refresh_token="SECRET-R",
        refresh_expires_at=REFRESH_EXPIRES_AT,
        device_id="d",
        agent_id="a-1",
        agent="docs",
    )


def files(folder: Path) -> list[Path]:
    return sorted(folder.iterdir())


class Capture:
    """A logger that keeps what it is given."""

    def __init__(self) -> None:
        self.entries: list[LogEvent] = []

    def log(self, event: LogEvent) -> None:
        self.entries.append(event)


class FailingProtector:
    encrypts = True

    def protect(self, data: bytes) -> bytes:
        return data

    def unprotect(self, data: bytes) -> bytes:
        raise SecretProtectionError("not this user's")


class ReversingProtector:
    """A protector that is none of the defaults: it turns the bytes around and encodes them."""

    encrypts = True

    def protect(self, data: bytes) -> bytes:
        return base64.b64encode(data[::-1])

    def unprotect(self, data: bytes) -> bytes:
        return base64.b64decode(data)[::-1]


# ---- AuthTests ---------------------------------------------------------------------------------------------------------


async def test_the_file_store_keeps_the_sign_in_for_its_owner_only(tmp_path: Path) -> None:
    folder = tmp_path / "tokens"
    store = FileTokenStore(folder)
    kept = tokens()
    await store.save(KEY, kept)
    assert await FileTokenStore(folder).load(KEY) == kept
    (file,) = files(folder)
    assert "docs" not in file.name
    if sys.platform != "win32":
        assert stat.S_IMODE(file.stat().st_mode) == stat.S_IRUSR | stat.S_IWUSR
    await store.delete(KEY)
    assert await store.load(KEY) is None
    await store.delete(KEY)  # nothing kept: nothing to say


async def test_the_file_is_named_after_the_first_16_bytes_of_the_keys_sha_256_and_nothing_else_is_left_beside_it(
    tmp_path: Path,
) -> None:
    store = FileTokenStore(tmp_path)
    await store.save(KEY, tokens())
    await store.save(KEY, tokens())
    expected = hashlib.sha256(KEY.encode("utf-8")).hexdigest()[:32] + ".token"
    assert [file.name for file in files(tmp_path)] == [expected]
    assert len(expected) == 32 + len(".token")


async def test_the_folder_is_the_data_roots_tokens_by_default(tmp_path: Path) -> None:
    with paths.use_root_for_tests(tmp_path):
        await FileTokenStore().save(KEY, tokens())
        assert len(files(Path(paths.data_root()) / "tokens")) == 1
        assert await FileTokenStore().load(KEY) == tokens()


# ---- TokenStoreFailureTests --------------------------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="a file another process holds without sharing is a Windows thing")
async def test_a_sign_in_another_process_holds_locked_reads_as_signed_out_and_the_kind_is_logged(tmp_path: Path) -> None:
    logs = Capture()
    store = FileTokenStore(tmp_path, logger=logs)
    await store.save(KEY, tokens())
    (file,) = files(tmp_path)

    # Another process (an antivirus scanner, a backup) holds the file and shares nothing.
    release = _try_lock(str(file))
    assert release is not None
    try:
        assert await store.load(KEY) is None
    finally:
        release()

    (entry,) = logs.entries
    assert entry.event_id == 1040
    assert entry.event_name == "KeptSignInUnreadable"
    assert entry.category == "Fadenstack.Client"
    assert isinstance(entry.fields["Kind"], str)
    assert entry.fields["Kind"]
    for text in (entry.message, *(str(value) for value in entry.fields.values())):
        assert str(tmp_path) not in text
        assert "SECRET" not in text
        assert "docs" not in text

    # Once the file is free again, the sign-in is there.
    loaded = await store.load(KEY)
    assert loaded is not None
    assert loaded.access_token == "SECRET-A"


async def test_a_damaged_sign_in_reads_as_signed_out(tmp_path: Path) -> None:
    logs = Capture()
    store = FileTokenStore(tmp_path, protector=FailingProtector(), logger=logs)
    await store.save(KEY, tokens())

    assert await store.load(KEY) is None
    assert [entry.fields["Kind"] for entry in logs.entries] == ["SecretProtectionError"]


async def test_a_file_that_is_not_json_reads_as_signed_out(tmp_path: Path) -> None:
    store = FileTokenStore(tmp_path)
    await store.save(KEY, tokens())
    (file,) = files(tmp_path)
    file.write_bytes(default_protector().protect(b"not json"))

    assert await store.load(KEY) is None


async def test_a_folder_deleted_meanwhile_reads_as_signed_out(tmp_path: Path) -> None:
    folder = tmp_path / "tokens"
    store = FileTokenStore(folder)
    shutil.rmtree(folder)  # the user's data was deleted while the app ran

    assert await store.load(KEY) is None


# ---- PairingTests: the store ------------------------------------------------------------------------------------------


async def test_a_stored_token_set_without_a_user_still_loads_and_one_with_a_user_round_trips(tmp_path: Path) -> None:
    protector = default_protector()
    store = FileTokenStore(tmp_path, protector=protector)
    # exactly what an earlier version wrote: no "user" at all
    old = (
        '{"access_token":"a","access_expires_at":"2026-10-30T10:00:00+00:00","refresh_token":"r",\n'
        ' "refresh_expires_at":"2026-11-30T10:00:00+00:00","device_id":"d","agent_id":"a-1","agent":"docs"}'
    )
    await FileTokenStore(tmp_path, protector=protector).save("k", tokens())
    (file,) = files(tmp_path)
    file.write_bytes(protector.protect(old.encode("utf-8")))
    loaded = await store.load("k")
    assert loaded is not None
    assert (loaded.access_token, loaded.refresh_token, loaded.agent) == ("a", "r", "docs")
    assert loaded.access_expires_at == datetime(2026, 10, 30, 10, 0, tzinfo=UTC)
    assert loaded.user is None

    with_user = replace(loaded, user=SignedInUser(USER_ID, "anna@example.com", None))
    await store.save("k", with_user)
    assert await FileTokenStore(tmp_path, protector=protector).load("k") == with_user


async def test_the_user_and_the_times_are_written_as_the_net_sdk_writes_them(tmp_path: Path) -> None:
    kept = TokenSet(
        access_token="a+b<c>&'é" + chr(0x60),
        access_expires_at=datetime(2026, 10, 30, 10, 0, 0, 120000, tzinfo=UTC),
        refresh_token="r",
        refresh_expires_at=datetime(2026, 11, 30, 10, 0, tzinfo=UTC),
        device_id="d",
        agent_id="a-1",
        agent="docs",
        user=SignedInUser(USER_ID.upper(), "anna@example.com", "Anna"),
    )
    assert _encode(kept).decode("ascii") == (
        '{"access_token":"a\\u002Bb\\u003Cc\\u003E\\u0026\\u0027\\u00E9\\u0060",'
        '"access_expires_at":"2026-10-30T10:00:00.12+00:00","refresh_token":"r",'
        '"refresh_expires_at":"2026-11-30T10:00:00+00:00","device_id":"d","agent_id":"a-1","agent":"docs",'
        f'"user":{{"id":"{USER_ID}","email":"anna@example.com","display_name":"Anna"}}}}'
    )
    store = FileTokenStore(tmp_path, protector=ReversingProtector())
    await store.save("k", kept)
    loaded = await store.load("k")
    assert loaded == replace(kept, user=SignedInUser(USER_ID, "anna@example.com", "Anna"))


# ---- SecretProtectionUseTests ------------------------------------------------------------------------------------------


@pytest.fixture
def fresh_default() -> Iterator[None]:
    reset_for_tests()
    yield
    reset_for_tests()


async def test_use_sets_the_default_and_stores_created_afterwards_take_it(tmp_path: Path, fresh_default: None) -> None:
    use_protector(ReversingProtector())
    store = FileTokenStore(tmp_path / "use")
    await store.save("k", tokens())
    on_disk = next((tmp_path / "use").iterdir()).read_bytes()
    assert b"SECRET-A" not in on_disk
    loaded = await store.load("k")
    assert loaded is not None
    assert loaded.access_token == "SECRET-A"


# ---- TokenRenewalAcrossProcessesTests ----------------------------------------------------------------------------------


class RotatingServer:
    """The backend's refresh route: each refresh token works once; one that comes back ends the sign-in."""

    def __init__(self, takes: timedelta) -> None:
        self.takes = takes
        self.valid: str | None = "refresh-1"
        self.issued = 1
        self.renewals = 0
        self.reused = 0
        self.transport = httpx2.MockTransport(self.handle)

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/agent-tokens/refresh"
        presented = body_of(request)["refresh_token"]
        await asyncio.sleep(self.takes.total_seconds())  # long enough for the other process to try meanwhile
        if presented is None or presented != self.valid:
            self.reused += 1
            self.valid = None  # reuse detection: the whole sign-in ends
            return json_response(401, {"detail": {"code": "refresh_reused", "message": "Signed out."}})
        self.renewals += 1
        self.issued += 1
        self.valid = f"refresh-{self.issued}"
        return json_response(
            200,
            {
                "access_token": f"access-{self.issued}",
                "expires_in": 600,
                "refresh_token": self.valid,
                "refresh_expires_in": 86400,
                "device_id": "device-1",
                "agent_id": "agent-1",
                "agent": AGENT,
            },
        )


RENEWAL_KEY = AgentTokenProvider.store_key("https://faden.test", AGENT)


async def keep_expired_sign_in(folder: Path) -> None:
    """A sign-in whose access token has expired and whose refresh token is still good."""
    now = datetime.now(UTC)
    await FileTokenStore(folder).save(
        RENEWAL_KEY,
        TokenSet(
            access_token="access-1",
            access_expires_at=now - timedelta(minutes=1),
            refresh_token="refresh-1",
            refresh_expires_at=now + timedelta(days=1),
            device_id="device-1",
            agent_id="agent-1",
            agent=AGENT,
        ),
    )


def a_process(folder: Path, server: RotatingServer) -> AgentTokenProvider:
    """A process: its own store object over the shared folder, its own provider."""
    store = FileTokenStore(folder)
    return AgentTokenProvider(api_url="https://faden.test", agent=AGENT, store=store, transport=server.transport, locks=store)


async def test_two_processes_renewing_at_the_same_moment_renew_once_and_both_keep_the_sign_in(tmp_path: Path) -> None:
    await keep_expired_sign_in(tmp_path)
    server = RotatingServer(timedelta(milliseconds=300))
    first = a_process(tmp_path, server)
    second = a_process(tmp_path, server)

    got = await asyncio.gather(first.get_access_token(), second.get_access_token())

    assert server.renewals == 1
    assert got == ["access-2", "access-2"]
    kept = await FileTokenStore(tmp_path).load(RENEWAL_KEY)
    assert kept is not None
    assert kept.refresh_token == "refresh-2"


async def test_a_process_whose_kept_token_another_process_renewed_takes_the_renewed_one(tmp_path: Path) -> None:
    await keep_expired_sign_in(tmp_path)
    server = RotatingServer(timedelta(0))
    first = a_process(tmp_path, server)
    second = a_process(tmp_path, server)
    assert await second.is_signed_in()  # the second process has read the old sign-in

    assert await first.get_access_token() == "access-2"
    assert await second.get_access_token() == "access-2"

    assert server.renewals == 1
    assert server.reused == 0


async def test_the_store_lets_one_holder_at_a_time_renew_a_sign_in(tmp_path: Path) -> None:
    store = FileTokenStore(tmp_path)
    other = FileTokenStore(tmp_path)  # another process's

    held = store.lock(KEY)
    await held.__aenter__()
    waiting = asyncio.ensure_future(other.lock(KEY).__aenter__())
    await asyncio.sleep(0.2)
    assert not waiting.done()

    await held.__aexit__(None, None, None)
    await asyncio.wait_for(waiting, 5)
    async with other.lock(AgentTokenProvider.store_key("https://faden.test", "another-agent")):  # per sign-in
        pass
    assert (tmp_path / (hashlib.sha256(KEY.encode("utf-8")).hexdigest()[:32] + ".token.lock")).stat().st_size == 0


async def test_a_lock_given_a_provider_name_is_the_lock_of_the_key(tmp_path: Path) -> None:
    store = FileTokenStore(tmp_path)
    async with store.lock(f"fadenstack.renewal:{KEY}"):
        names = [file.name for file in files(tmp_path)]
    assert names == [hashlib.sha256(KEY.encode("utf-8")).hexdigest()[:32] + ".token.lock"]


async def test_a_lock_another_holder_keeps_gives_up_after_the_wait_with_an_error_that_names_no_key(tmp_path: Path) -> None:
    store = FileTokenStore(tmp_path, lock_wait=timedelta(milliseconds=300))
    async with store.lock(KEY):
        started = time.monotonic()
        with pytest.raises(FadenstackError) as refused:
            async with FileTokenStore(tmp_path, lock_wait=timedelta(milliseconds=300)).lock(KEY):
                pass
        assert time.monotonic() - started >= 0.3
    assert KEY not in str(refused.value)
    assert str(refused.value) == "Another process has been renewing this sign-in for 0 s; try again."
    async with store.lock(KEY):  # released: free again
        pass


# ---- compatibility with the .NET SDK, proved by the .NET SDK itself -------------------------------------------------

_DEPENDENCIES = (
    "Microsoft.Extensions.Logging.Abstractions",
    "Microsoft.Extensions.DependencyInjection.Abstractions",
    "Microsoft.Extensions.AI.Abstractions",
    "System.Security.Cryptography.ProtectedData",
)

_MIRROR = r"""
#nullable enable
using System;
namespace Mirror
{
    public sealed record SignedInUser(Guid Id, string Email, string? DisplayName = null);

    public sealed record TokenSet
    {
        public string AccessToken { get; init; } = "";
        public DateTimeOffset AccessExpiresAt { get; init; }
        public string RefreshToken { get; init; } = "";
        public DateTimeOffset RefreshExpiresAt { get; init; }
        public string DeviceId { get; init; } = "";
        public string AgentId { get; init; } = "";
        public string Agent { get; init; } = "";
        public SignedInUser? User { get; init; }

        public static TokenSet Make(string a, DateTimeOffset ae, string r, DateTimeOffset re, string d, string ai, string ag,
            SignedInUser? u) =>
            new() { AccessToken = a, AccessExpiresAt = ae, RefreshToken = r, RefreshExpiresAt = re, DeviceId = d,
                AgentId = ai, Agent = ag, User = u };
    }
}
"""
"""The current .NET `TokenSet` and `SignedInUser` (`TokenSet.cs`), for the cases whose built assembly is older than them and
has no `User`: compiled in PowerShell and serialised with the assembly's own `FadenstackJson.Options` and `SecretProtection`."""

_SCRIPT = r"""
param([string]$Mode, [string]$Dll, [string]$Deps, [string]$Request, [string]$Dir, [string]$Path, [double]$Seconds)
$ErrorActionPreference = 'Stop'
function Open-Assembly {
    foreach ($name in @('__DEPENDENCIES__')) { Add-Type -Path (Join-Path $Deps "$name.dll") }
    Add-Type -Path $Dll
}
function Open-Mirror {
    Open-Assembly
    Add-Type -TypeDefinition @'
__MIRROR__
'@ -Language CSharp
}
function Read-Input { [System.Text.Json.JsonDocument]::Parse([System.IO.File]::ReadAllText($Request)).RootElement }
function Find-Member($element, [string]$name) {
    foreach ($member in $element.EnumerateObject()) { if ($member.Name -eq $name) { return $member.Value } }
    return $null
}
function Get-Text($element, [string]$name) { $element.GetProperty($name).GetString() }
function Get-Time($element, [string]$name) {
    [DateTimeOffset]::Parse((Get-Text $element $name), [System.Globalization.CultureInfo]::InvariantCulture)
}
function Open-Lock([string]$file) {
    $mode = [System.IO.FileMode]::OpenOrCreate
    [System.IO.FileStream]::new($file, $mode, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
}
function Show-Time([DateTimeOffset]$value) { $value.ToString('o', [System.Globalization.CultureInfo]::InvariantCulture) }
function Show-Set($t) {
    if ($null -eq $t) { return 'null' }
    $out = [ordered]@{
        access_token = $t.AccessToken; access_expires_at = Show-Time $t.AccessExpiresAt
        refresh_token = $t.RefreshToken; refresh_expires_at = Show-Time $t.RefreshExpiresAt
        device_id = $t.DeviceId; agent_id = $t.AgentId; agent = $t.Agent; user = $null
    }
    if ($t.PSObject.Properties.Name -contains 'User' -and $null -ne $t.User) {
        $out.user = [ordered]@{ id = $t.User.Id.ToString(); email = $t.User.Email; display_name = $t.User.DisplayName }
    }
    $out | ConvertTo-Json -Compress -Depth 4 -EscapeHandling EscapeNonAscii
}
function Make-Set($in, $type) {
    $user = $null
    $found = Find-Member $in 'user'
    if ($null -ne $found) {
        $shown = Find-Member $found 'display_name'
        $display = if ($null -ne $shown) { $shown.GetString() } else { [NullString]::Value }
        $user = [Mirror.SignedInUser]::new([guid](Get-Text $found 'id'), (Get-Text $found 'email'), $display)
    }
    if ($type -eq 'mirror') {
        return [Mirror.TokenSet]::Make(
            (Get-Text $in 'access_token'), (Get-Time $in 'access_expires_at'),
            (Get-Text $in 'refresh_token'), (Get-Time $in 'refresh_expires_at'),
            (Get-Text $in 'device_id'), (Get-Text $in 'agent_id'), (Get-Text $in 'agent'), $user)
    }
    $set = [Fadenstack.Auth.TokenSet]::new()
    $set.AccessToken = Get-Text $in 'access_token'
    $set.AccessExpiresAt = Get-Time $in 'access_expires_at'
    $set.RefreshToken = Get-Text $in 'refresh_token'
    $set.RefreshExpiresAt = Get-Time $in 'refresh_expires_at'
    $set.DeviceId = Get-Text $in 'device_id'
    $set.AgentId = Get-Text $in 'agent_id'
    $set.Agent = Get-Text $in 'agent'
    return $set
}

if ($Mode -eq 'load') {
    # the assembly's own FileTokenStore reads the folder
    Open-Assembly
    $in = Read-Input
    $store = [Fadenstack.Auth.FileTokenStore]::new($Dir)
    Write-Output (Show-Set $store.LoadAsync((Get-Text $in 'key')).GetAwaiter().GetResult())
}
elseif ($Mode -eq 'save') {
    # the assembly's own FileTokenStore writes the folder
    Open-Mirror
    $in = Read-Input
    $store = [Fadenstack.Auth.FileTokenStore]::new($Dir)
    $store.SaveAsync((Get-Text $in 'key'), (Make-Set $in 'assembly')).GetAwaiter().GetResult() | Out-Null
    Write-Output 'saved'
}
elseif ($Mode -eq 'decode') {
    # the assembly's SecretProtection and FadenstackJson.Options read the file, into the current TokenSet
    Open-Mirror
    $plain = [Fadenstack.Auth.SecretProtection]::Default.Unprotect([System.IO.File]::ReadAllBytes($Path))
    $text = [System.Text.Encoding]::UTF8.GetString($plain)
    $options = [Fadenstack.Http.FadenstackJson]::Options
    Write-Output (Show-Set ([System.Text.Json.JsonSerializer]::Deserialize($text, [Mirror.TokenSet], $options)))
}
elseif ($Mode -eq 'encode') {
    # the assembly's FadenstackJson.Options and SecretProtection write the file, from the current TokenSet
    Open-Mirror
    $in = Read-Input
    $options = [Fadenstack.Http.FadenstackJson]::Options
    $text = [System.Text.Json.JsonSerializer]::Serialize((Make-Set $in 'mirror'), [Mirror.TokenSet], $options)
    $protected = [Fadenstack.Auth.SecretProtection]::Default.Protect([System.Text.Encoding]::UTF8.GetBytes($text))
    [System.IO.File]::WriteAllBytes($Path, $protected)
    Write-Output 'written'
}
elseif ($Mode -eq 'hold') {
    # what FileTokenStore.LockAsync does: FileShare.None on <file>.lock
    $stream = Open-Lock $Path
    Write-Output 'held'
    [Console]::Out.Flush()
    Start-Sleep -Milliseconds ([int]($Seconds * 1000))
    $stream.Dispose()
    Write-Output 'released'
}
elseif ($Mode -eq 'try') {
    try {
        $stream = Open-Lock $Path
        $stream.Dispose()
        Write-Output 'acquired'
    }
    catch [System.IO.IOException] { Write-Output 'IOException' }
}
""".replace("__DEPENDENCIES__", "', '".join(_DEPENDENCIES)).replace("__MIRROR__", _MIRROR.strip("\n"))


def _dotnet_repo() -> Path:
    named = os.environ.get("FADENSTACK_SDK_DOTNET")
    return Path(named) if named else Path(__file__).resolve().parents[3] / "fadenstack-sdk-dotnet"


def _find_assembly() -> tuple[Path, Path] | None:
    """The built `Fadenstack.Client.dll` (net8.0 first, then netstandard2.0) and a folder holding the assemblies it needs."""
    repo = _dotnet_repo()
    built = [
        candidate
        for framework in ("net8.0", "netstandard2.0")
        for configuration in ("Release", "Debug")
        if (
            candidate := repo / "src" / "Fadenstack.Client" / "bin" / configuration / framework / "Fadenstack.Client.dll"
        ).is_file()
    ]
    # the newest net8.0 build, else the newest netstandard2.0 one
    dll = max((c for c in built if c.parent.name == "net8.0"), key=lambda c: c.stat().st_mtime, default=None) or max(
        built, key=lambda c: c.stat().st_mtime, default=None
    )
    deps = next(
        (
            folder
            for folder in sorted((repo / "samples").glob("*/bin/*/net*"))
            if all((folder / f"{name}.dll").is_file() for name in _DEPENDENCIES)
        ),
        None,
    )
    return (dll, deps) if dll is not None and deps is not None else None


_PWSH = shutil.which("pwsh")
_ASSEMBLY = _find_assembly() if sys.platform == "win32" else None

needs_dotnet = pytest.mark.skipif(
    sys.platform != "win32" or _PWSH is None or _ASSEMBLY is None,
    reason="needs Windows, PowerShell 7 and a built Fadenstack.Client.dll of the .NET SDK",
)


def _pwsh(script: Path, *arguments: str) -> subprocess.Popen[str]:
    assert _PWSH is not None
    return subprocess.Popen(  # noqa: S603
        [_PWSH, "-NoProfile", "-NonInteractive", "-File", str(script), *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )


def _run(script: Path, *arguments: str) -> str:
    process = _pwsh(script, *arguments)
    out, error = process.communicate(timeout=120)
    assert process.returncode == 0, error
    return out.strip()


def _dotnet(script: Path, mode: str, folder: Path, payload: dict[str, object], work: Path, *, file: Path | None = None) -> str:
    assert sys.platform == "win32"  # for the type checker: the tests that call this are skipped elsewhere
    assert _ASSEMBLY is not None
    dll, deps = _ASSEMBLY
    work.mkdir(exist_ok=True)
    request = work / f"request-{uuid.uuid4().hex}.json"
    request.write_text(json.dumps(payload), encoding="utf-8")
    where = ("-Path", str(file)) if file is not None else ()
    return _run(
        script, "-Mode", mode, "-Dll", str(dll), "-Deps", str(deps), "-Request", str(request), "-Dir", str(folder), *where
    )


@pytest.fixture(scope="module")
def script(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("dotnet") / "FileTokenStore.ps1"
    path.write_text(_SCRIPT, encoding="utf-8")
    return path


def _wire(kept: TokenSet) -> dict[str, object]:
    return cast("dict[str, object]", json.loads(_encode(kept)))


def _compat_sets() -> list[TokenSet]:
    plain = TokenSet(
        access_token="a",
        access_expires_at=datetime(2026, 10, 30, 10, 0, tzinfo=UTC),
        refresh_token="r",
        refresh_expires_at=datetime(2026, 11, 30, 10, 0, 0, 123456, tzinfo=UTC),
        device_id="d",
        agent_id="a-1",
        agent="docs",
    )
    return [
        plain,
        replace(
            plain,
            access_token='a+b<c>&\'é中 "q" \\ /',
            access_expires_at=datetime(2026, 10, 30, 10, 0, 0, 120000, tzinfo=UTC),
            user=SignedInUser(USER_ID, "anna@example.com", "Anna Wéber"),
        ),
        replace(plain, user=SignedInUser(USER_ID, "anna@example.com", None)),
    ]


def assert_same(read: dict[str, object], kept: TokenSet) -> None:
    """What the .NET SDK read is what was kept (times compared as instants: .NET's round-trip format has seven digits)."""
    assert read["access_token"] == kept.access_token
    assert read["refresh_token"] == kept.refresh_token
    assert (read["device_id"], read["agent_id"], read["agent"]) == (kept.device_id, kept.agent_id, kept.agent)
    assert datetime.fromisoformat(cast("str", read["access_expires_at"])) == kept.access_expires_at
    assert datetime.fromisoformat(cast("str", read["refresh_expires_at"])) == kept.refresh_expires_at
    if kept.user is None:
        assert read["user"] is None
    else:
        assert read["user"] == {"id": kept.user.id, "email": kept.user.email, "display_name": kept.user.display_name}


@needs_dotnet
@pytest.mark.parametrize("kept", _compat_sets(), ids=["plain", "special-characters-and-user", "user-without-a-name"])
async def test_a_sign_in_this_store_wrote_is_read_by_the_net_sdks_file_token_store(
    tmp_path: Path, script: Path, kept: TokenSet
) -> None:
    key = "https://faden.test/|über-agent"
    folder = tmp_path / "tokens"
    await FileTokenStore(folder).save(key, kept)
    (file,) = files(folder)
    assert file.name == hashlib.sha256(key.encode("utf-8")).hexdigest()[:32] + ".token"

    # the built assembly's own store (its token set has no user yet; a file that has one still loads)
    read = json.loads(_dotnet(script, "load", folder, {"key": key}, tmp_path))
    assert read is not None, "the .NET SDK found no sign-in under the key"
    assert_same(read, replace(kept, user=None))

    # the current token set, with the assembly's own JSON options and protection
    assert_same(json.loads(_dotnet(script, "decode", folder, {}, tmp_path, file=file)), kept)


@needs_dotnet
@pytest.mark.parametrize("kept", _compat_sets(), ids=["plain", "special-characters-and-user", "user-without-a-name"])
async def test_a_sign_in_the_net_sdk_wrote_is_read_here_and_its_protected_json_is_the_one_written_here(
    tmp_path: Path, script: Path, kept: TokenSet
) -> None:
    key = "https://faden.test/|über-agent"
    name = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32] + ".token"

    # the built assembly's own store writes the folder
    folder = tmp_path / "by-store"
    without_user = replace(kept, user=None)
    assert _dotnet(script, "save", folder, {"key": key, **_wire(without_user)}, tmp_path) == "saved"
    assert [file.name for file in files(folder)] == [name]
    assert await FileTokenStore(folder).load(key) == without_user
    assert default_protector().unprotect((folder / name).read_bytes()) == _encode(without_user)

    # the current token set, with the assembly's own JSON options and protection
    by_options = tmp_path / "by-options"
    by_options.mkdir()
    assert _dotnet(script, "encode", by_options, {"key": key, **_wire(kept)}, tmp_path, file=by_options / name) == "written"
    assert await FileTokenStore(by_options).load(key) == kept
    assert default_protector().unprotect((by_options / name).read_bytes()) == _encode(kept)


@needs_dotnet
async def test_a_python_process_waits_for_a_net_process_that_holds_the_renewal_lock_and_then_takes_it(
    tmp_path: Path, script: Path
) -> None:
    store = FileTokenStore(tmp_path)
    lock_file = tmp_path / (hashlib.sha256(KEY.encode("utf-8")).hexdigest()[:32] + ".token.lock")
    process = _pwsh(script, "-Mode", "hold", "-Path", str(lock_file), "-Seconds", "2")
    try:
        assert process.stdout is not None
        assert await asyncio.to_thread(process.stdout.readline) == "held\n"
        started = time.monotonic()
        async with store.lock(KEY):
            waited = time.monotonic() - started
        assert 1.0 < waited < 10
    finally:
        process.communicate(timeout=60)


@needs_dotnet
async def test_a_net_process_cannot_take_the_renewal_lock_a_python_process_holds(tmp_path: Path, script: Path) -> None:
    store = FileTokenStore(tmp_path)
    lock_file = tmp_path / (hashlib.sha256(KEY.encode("utf-8")).hexdigest()[:32] + ".token.lock")
    async with store.lock(KEY):
        assert await asyncio.to_thread(_run, script, "-Mode", "try", "-Path", str(lock_file)) == "IOException"
    assert await asyncio.to_thread(_run, script, "-Mode", "try", "-Path", str(lock_file)) == "acquired"
