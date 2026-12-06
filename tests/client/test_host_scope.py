"""The plain-http rule's host sorting (D3). Literals are sorted like .NET's NetworkAddress; names by how they are written (a
browser cannot resolve them), which is the TypeScript-only part. TypeScript: `test/hostScope.test.ts`."""

import pytest

from fadenstack.client.endpoints.host_scope import AddressScope, host_scope

LOOPBACK, PRIVATE, PUBLIC = AddressScope.LOOPBACK, AddressScope.PRIVATE, AddressScope.PUBLIC


@pytest.mark.parametrize(
    ("host", "scope"),
    [
        ("127.0.0.1", LOOPBACK),
        ("127.9.9.9", LOOPBACK),
        ("[::1]", LOOPBACK),
        ("::1", LOOPBACK),
        ("[::ffff:127.0.0.1]", LOOPBACK),
        ("[::ffff:7f00:1]", LOOPBACK),
        ("10.1.2.3", PRIVATE),
        ("172.16.0.1", PRIVATE),
        ("172.31.255.255", PRIVATE),
        ("192.168.0.1", PRIVATE),
        ("169.254.1.1", PRIVATE),
        ("[fe80::1]", PRIVATE),
        ("[febf::1]", PRIVATE),
        ("[fc00::1]", PRIVATE),
        ("[fd12:3456::7]", PRIVATE),
        ("[::ffff:192.168.1.5]", PRIVATE),
        ("172.15.0.1", PUBLIC),
        ("172.32.0.1", PUBLIC),
        ("100.64.0.1", PUBLIC),
        ("8.8.8.8", PUBLIC),
        ("[fec0::1]", PUBLIC),
        ("[2001:db8::1]", PUBLIC),
        ("[::ffff:8.8.8.8]", PUBLIC),
        ("localhost", LOOPBACK),
        ("LOCALHOST", LOOPBACK),
        ("app.localhost", LOOPBACK),
        ("localhost.", LOOPBACK),
        ("nas", PRIVATE),
        ("nas.local", PRIVATE),
        ("gpu.lan", PRIVATE),
        ("gpu.home.arpa", PRIVATE),
        ("gpu.corp.internal", PRIVATE),
        ("example.com", PUBLIC),
        ("api.openai.com", PUBLIC),
        ("local.example.com", PUBLIC),
        ("lan", PRIVATE),
        ("", PUBLIC),
    ],
)
def test_host_is_scope(host: str, scope: AddressScope) -> None:
    assert host_scope(host) == scope
