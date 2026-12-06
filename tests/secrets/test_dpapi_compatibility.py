"""Windows only: what Python protects, .NET unprotects, and the other way round. Proves that a Python app and a .NET app on one
device read each other's DPAPI-protected files. The .NET side is `System.Security.Cryptography.ProtectedData` driven through
Windows PowerShell 5.1 (the .NET Framework one, whose `ProtectedData` the SDK's DPAPI protector calls) with the same entropy
(`Fadenstack SDK v1`, UTF-8) and `DataProtectionScope.CurrentUser`.

Written for the port; the .NET repository has no such test.
"""

from __future__ import annotations

import base64
import shutil
import subprocess
import sys

import pytest

from fadenstack.secrets import DpapiSecretProtector, SecretProtectionError

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="DPAPI is Windows only")

PAYLOAD = b'{"secret":"transcript","n":1}\x00\xff\xfe'

_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Security
$scope = [System.Security.Cryptography.DataProtectionScope]::CurrentUser
$data = [System.Security.Cryptography.ProtectedData]
$entropy = [System.Text.Encoding]::UTF8.GetBytes('Fadenstack SDK v1')
$in = [Convert]::FromBase64String('%(data)s')
if ('%(mode)s' -eq 'protect') {
  $out = $data::Protect($in, $entropy, $scope)
} else {
  $out = $data::Unprotect($in, $entropy, $scope)
}
[Console]::Out.Write([Convert]::ToBase64String($out))
"""


def _dotnet(mode: str, data: bytes) -> bytes:
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if shell is None:
        pytest.skip("no PowerShell")
    script = _SCRIPT % {"mode": mode, "data": base64.b64encode(data).decode("ascii")}
    done = subprocess.run(  # noqa: S603
        [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr.decode(errors="replace")
    return base64.b64decode(done.stdout.strip())


def test_what_python_protects_dotnet_unprotects() -> None:
    protected = DpapiSecretProtector().protect(PAYLOAD)
    assert PAYLOAD not in protected
    assert _dotnet("unprotect", protected) == PAYLOAD


def test_what_dotnet_protects_python_unprotects() -> None:
    protected = _dotnet("protect", PAYLOAD)
    assert DpapiSecretProtector().unprotect(protected) == PAYLOAD


def test_the_entropy_is_part_of_the_key() -> None:
    # Data protected without the SDK's entropy is not readable by the SDK's protector.
    script = _SCRIPT.replace("'Fadenstack SDK v1'", "'another entropy'")
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if shell is None:
        pytest.skip("no PowerShell")
    done = subprocess.run(  # noqa: S603
        [
            shell,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            script % {"mode": "protect", "data": base64.b64encode(PAYLOAD).decode("ascii")},
        ],
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0
    with pytest.raises(SecretProtectionError, match="could not be unprotected"):
        DpapiSecretProtector().unprotect(base64.b64decode(done.stdout.strip()))


def test_empty_and_unrelated_data() -> None:
    protector = DpapiSecretProtector()
    assert protector.unprotect(protector.protect(b"")) == b""
    with pytest.raises(SecretProtectionError):
        protector.unprotect(b"not a DPAPI blob")
