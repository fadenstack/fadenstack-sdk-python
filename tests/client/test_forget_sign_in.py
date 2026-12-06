"""A host whose person removed another identity's data forgets that identity's kept sign-in: the key is the provider's own.
.NET: `AgentTokenProvider.ForgetAsync`. TypeScript: `test/forgetSignIn.test.ts`."""

from datetime import timedelta

import httpx2
import pytest

from fadenstack.client.auth.tokens import AgentTokenProvider, MemoryTokenStore, TokenSet, forget_sign_in

from .clock import EPOCH


def tokens(agent: str) -> TokenSet:
    return TokenSet(
        access_token="a",
        access_expires_at=EPOCH + timedelta(milliseconds=1),
        refresh_token="r",
        refresh_expires_at=EPOCH + timedelta(milliseconds=2),
        device_id="d",
        agent_id="i",
        agent=agent,
    )


async def test_deletes_the_sign_in_kept_for_the_server_and_the_agent_under_the_key_the_provider_keeps_it_and_no_other() -> None:
    store = MemoryTokenStore()
    await store.save(AgentTokenProvider.store_key("https://ai.example.test", "docs"), tokens("docs"))
    await store.save(AgentTokenProvider.store_key("https://ai.example.test", "other"), tokens("other"))
    await store.save(AgentTokenProvider.store_key("https://faden.test", "docs"), tokens("docs"))

    # the address as MyDataIdentity.server names it: with or without the slash
    await forget_sign_in(store, "https://ai.example.test", "docs")

    assert await store.load(AgentTokenProvider.store_key("https://ai.example.test/", "docs")) is None
    assert await store.load(AgentTokenProvider.store_key("https://ai.example.test", "other")) is not None
    assert await store.load(AgentTokenProvider.store_key("https://faden.test", "docs")) is not None
    await forget_sign_in(store, httpx2.URL("https://faden.test/"), "docs")
    assert await store.load(AgentTokenProvider.store_key("https://faden.test", "docs")) is None


async def test_refuses_a_relative_address_and_a_blank_agent_and_deletes_nothing() -> None:
    store = MemoryTokenStore()
    key = AgentTokenProvider.store_key("https://faden.test", "docs")
    await store.save(key, tokens("docs"))

    with pytest.raises(ValueError, match="is not a URL"):
        await forget_sign_in(store, "/relative", "docs")
    with pytest.raises(TypeError):
        await forget_sign_in(store, "https://faden.test", "  ")

    assert await store.load(key) is not None
