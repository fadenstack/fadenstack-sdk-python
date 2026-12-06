"""The person's own endpoint as a chat streamer, and its transport rules. TypeScript: `test/endpointClient.test.ts`.

Ported: the group `the URLs`. Not yet ported (they need `DirectChatClient`, `EndpointCheck`, `EndpointDialect`, the endpoint
transport, `StreamAssembler`, `OpenAiFake` and `StaticTokenProvider`): the groups `the request`, `what a plain endpoint does that
the gateway does not`, `the dialects`, `the transport rules`, `the errors` and `the watermark as an answer reports it (F03 item 8,
F10)`.
"""

import pytest

from fadenstack.client.endpoints.endpoint_url import (
    endpoint_base,
    endpoint_chat_completions,
    endpoint_models,
    endpoint_root,
)


@pytest.mark.parametrize(
    ("base_url", "chat", "root"),
    [
        ("http://localhost:11434/v1", "http://localhost:11434/v1/chat/completions", "http://localhost:11434/api/show"),
        ("http://localhost:11434/v1/", "http://localhost:11434/v1/chat/completions", "http://localhost:11434/api/show"),
        (
            "https://res.openai.azure.com/openai/v1",
            "https://res.openai.azure.com/openai/v1/chat/completions",
            "https://res.openai.azure.com/openai/api/show",
        ),
        ("https://openrouter.ai/api/v1/", "https://openrouter.ai/api/v1/chat/completions", "https://openrouter.ai/api/api/show"),
        ("http://[::1]:8000/v1", "http://[::1]:8000/v1/chat/completions", "http://[::1]:8000/api/show"),
        ("https://llm.example/proxy", "https://llm.example/proxy/chat/completions", "https://llm.example/proxy/api/show"),
    ],
)
def test_a_base_resolves_with_or_without_a_slash(base_url: str, chat: str, root: str) -> None:
    assert str(endpoint_chat_completions(base_url)) == chat
    assert str(endpoint_models(base_url)) == chat.replace("chat/completions", "models")
    assert str(endpoint_root(base_url, "api/show")) == root


@pytest.mark.parametrize(
    "base_url",
    ["https://host/v1?api-version=1", "https://host/v1#x", "https://user:secret@host/v1", "ftp://host/v1"],
)
def test_a_base_with_a_query_fragment_user_info_or_another_scheme_is_refused(base_url: str) -> None:
    with pytest.raises(ValueError, match="endpoint's address"):
        endpoint_base(base_url)
