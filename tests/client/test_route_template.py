"""The route a request is logged with (0.3.1): plain words stay, every other segment is `{id}`, as the other SDKs do.
TypeScript: `packages/client/test/routeTemplate.test.ts` (the same cases); .NET:
`LoggingTests.A_route_keeps_plain_words_and_hides_the_rest`. The logged route must never carry an id, a file name or a key
in an endpoint's base path.

Not yet ported: "an endpoint whose base path holds a key logs the template, never the key" (needs DirectChatClient and
OpenAiFake).
"""

import httpx2
import pytest

from fadenstack.client.http import route_template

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
