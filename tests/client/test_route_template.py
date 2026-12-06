"""The route a request is logged with (0.3.1): plain words stay, every other segment is `{id}`, as the other SDKs do.
TypeScript: `packages/client/test/routeTemplate.test.ts` (the same cases); .NET:
`LoggingTests.A_route_keeps_plain_words_and_hides_the_rest`. The logged route must never carry an id, a file name or a key
in an endpoint's base path.

"an endpoint whose base path holds a key logs the template, never the key" reads the log of a `DirectChatClient`.
"""

import httpx2
import pytest

from fadenstack.client.auth.tokens import StaticTokenProvider
from fadenstack.client.chat.types import ChatOptions, UserMessage
from fadenstack.client.endpoints.direct_chat_client import DirectChatClient
from fadenstack.client.endpoints.endpoint import EndpointDialect, ModelEndpoint
from fadenstack.client.http import route_template
from fadenstack.client.logging import LogEvent
from fadenstack.testing.open_ai_fake import OpenAiFake

CASES = [
    ("https://x.test/v1/agents/docs-assistant/chat/completions?stream=1", "/v1/agents/docs-assistant/chat/completions"),
    ("https://x.test/v1/sessions/0f3a/messages/42", "/v1/sessions/{id}/messages/{id}"),
    ("https://x.test/api/agent-tokens/refresh", "/api/agent-tokens/refresh"),
    ("https://x.test/v1/files/Quarterly%20Report.docx", "/v1/files/{id}"),
    ("https://x.test/", "/"),
    ("https://proxy.example.test/Kx9fQ2abc/v1/chat/completions", "/{id}/v1/chat/completions"),
]


@pytest.mark.parametrize(("url", "template"), CASES)
def test_keeps_plain_words_and_hides_the_rest(url: str, template: str) -> None:
    assert route_template(url) == template
    assert route_template(httpx2.URL(url)) == template


async def test_an_endpoint_whose_base_path_holds_a_key_logs_the_template_never_the_key() -> None:
    fake = OpenAiFake()
    events: list[LogEvent] = []

    class Collector:
        def log(self, event: LogEvent) -> None:
            events.append(event)

    client = DirectChatClient(
        ModelEndpoint(
            base_url="https://proxy.example.test/Kx9fQ2abc/v1",
            model="qwen3:14b",
            dialect=EndpointDialect.OPEN_AI_COMPATIBLE,
            key=StaticTokenProvider("k-123"),
            transport=fake.transport,
            logger=Collector(),
        )
    )

    async for _ in client.stream([UserMessage(role="user", content="Hi")], ChatOptions()):
        pass  # read to the end

    requests = [e for e in events if e.event_name == "Request"]
    assert [e.fields["Route"] for e in requests] == ["/{id}/v1/chat/completions"]
    assert "Kx9fQ2abc" not in repr(events)
    assert fake.requests[0].url.path == "/Kx9fQ2abc/v1/chat/completions"  # the request itself still goes there
