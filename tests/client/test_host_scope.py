"""The plain-http rule's host sorting (D3). Literals are sorted by their range, as TypeScript's `test/hostScope.test.ts` and
.NET's `NetworkAddress` do; a name is sorted as .NET's `NetworkAddress.OfHostAsync` does, by the addresses it resolves to,
through a resolver the test gives (no test reaches real DNS).

Changed from TypeScript's test: its cases for names (`nas`, `nas.local`, `gpu.lan`, `example.com`, ... sorted by how they are
written, which is what a browser must do because it cannot resolve names) now give the name an address to resolve to and expect
what .NET expects of that address. `lan` and the empty host are no longer private or public by their spelling: `lan` resolves like
any name, and the empty host is public.
"""

import asyncio
import socket

import pytest

from fadenstack.client.endpoints.host_scope import AddressScope, host_scope, resolve_host

from .clock import never_resolves, resolving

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
        ("", PUBLIC),
    ],
)
async def test_host_is_scope_without_asking_the_resolver(host: str, scope: AddressScope) -> None:
    assert await host_scope(host, never_resolves) == scope


@pytest.mark.parametrize(
    ("host", "addresses", "scope"),
    [
        ("nas", ["192.168.1.5"], PRIVATE),
        ("nas.local", ["192.168.1.5"], PRIVATE),
        ("gpu.lan", ["10.0.0.7"], PRIVATE),
        ("gpu.home.arpa", ["fd12:3456::7"], PRIVATE),
        ("gpu.corp.internal", ["172.20.0.3"], PRIVATE),
        ("lan", ["192.168.1.1"], PRIVATE),
        ("model-box", ["127.0.0.1"], LOOPBACK),
        ("model-box", ["::1"], LOOPBACK),
        ("example.com", ["93.184.216.34"], PUBLIC),
        ("api.openai.com", ["2606:4700::6810:84e5"], PUBLIC),
        ("local.example.com", ["100.64.0.1"], PUBLIC),
        ("nas.local", ["203.0.113.5"], PUBLIC),  # a name that looks local but points outside is outside
        ("nas", ["fe80::1%eth0"], PRIVATE),
        ("nas", [" 192.168.1.5 "], PRIVATE),
    ],
)
async def test_a_name_is_the_scope_of_the_address_it_resolves_to(host: str, addresses: list[str], scope: AddressScope) -> None:
    assert await host_scope(host, resolving({host: addresses})) == scope


@pytest.mark.parametrize(
    ("addresses", "scope"),
    [
        (["127.0.0.1", "192.168.1.9"], PRIVATE),
        (["192.168.1.9", "127.0.0.1"], PRIVATE),
        (["127.0.0.1", "8.8.8.8"], PUBLIC),
        (["10.0.0.5", "8.8.8.8"], PUBLIC),
        (["::1", "127.0.0.1"], LOOPBACK),
        (["10.0.0.5", "10.0.0.6"], PRIVATE),
        (["127.0.0.1", "not an address"], PUBLIC),
    ],
)
async def test_a_name_takes_the_widest_scope_of_all_its_addresses(addresses: list[str], scope: AddressScope) -> None:
    assert await host_scope("llm.example", resolving({"llm.example": addresses})) == scope


@pytest.mark.parametrize("answer", [[], None])
async def test_a_name_that_does_not_resolve_or_resolves_to_nothing_is_public(answer: list[str] | None) -> None:
    table = {} if answer is None else {"llm.example": answer}
    assert await host_scope("llm.example", resolving(table)) == PUBLIC


async def test_a_name_with_a_character_the_resolver_cannot_encode_is_public() -> None:
    async def refuse(host: str) -> list[str]:
        raise UnicodeError("label too long")

    assert await host_scope("llm.example", refuse) == PUBLIC


async def test_the_resolver_gets_the_name_in_lower_case_without_brackets_or_the_trailing_dot() -> None:
    asked: list[str] = []

    async def resolve(host: str) -> list[str]:
        asked.append(host)
        return ["10.0.0.5"]

    assert await host_scope(" NAS.Local. ", resolve) == PRIVATE
    assert asked == ["nas.local"]


async def test_an_error_of_the_resolvers_own_is_not_hidden() -> None:
    async def broken(host: str) -> list[str]:
        raise RuntimeError("resolver broke")

    with pytest.raises(RuntimeError, match="resolver broke"):
        await host_scope("llm.example", broken)


async def test_the_default_resolver_asks_the_event_loop_not_the_thread_that_runs_it() -> None:
    loop = asyncio.get_running_loop()
    asked: list[str] = []

    async def fake_getaddrinfo(host: str, port: object, **options: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        asked.append(host)
        assert options == {"type": socket.SOCK_STREAM}
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.5", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.5", 0)),
        ]

    original = loop.getaddrinfo
    loop.getaddrinfo = fake_getaddrinfo  # type: ignore[method-assign,assignment]  # pyright: ignore[reportAttributeAccessIssue]
    try:
        assert await resolve_host("nas.example") == ["192.168.1.5"]
        assert await host_scope("nas.example") == PRIVATE
    finally:
        loop.getaddrinfo = original  # type: ignore[method-assign]  # pyright: ignore[reportAttributeAccessIssue]
    assert asked == ["nas.example", "nas.example"]
