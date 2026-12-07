# Testing without a server

`fadenstack.testing` is a fake Fadenstack server with a scripted model, for tests and demos.

The `FakeGateway` answers the routes an agent uses: sign-in, agent tokens, the profile, chat completions with the
server's events, event reports and approvals. It checks what the real server checks (tokens, grants, the agent's
contract, the fields of reported events), so a mistake in your integration shows in a test before it shows against a
server. The package also has `OpenAiFake`, an OpenAI-compatible endpoint in a box for a standalone agent (`/models`,
`/chat/completions` streamed or whole, Ollama's and vLLM's extra routes), and `FakeGrants`, the server's grants (the
`grants` option of the gateway).

## A first test

The gateway answers in the same process, through its own `transport`, an `httpx2.MockTransport`. Pass
`gateway.transport` to the client and to `login_with_password`. The tests use pytest with `pytest-asyncio`.

The agent writes to the person's folders on the device (the app's record, the record of tool calls, the approvals): point
every root at a temporary folder for the test, so that a test never writes into your own user folder.

```python
from collections.abc import Iterator
from pathlib import Path

import pytest

from fadenstack.agents import FadenstackAgent, MemoryApprovalStore, MemoryAuditLog, MemorySessionStore, define_tool
from fadenstack.client import FadenstackClient, JsonSchema, ToolClass, login_with_password
from fadenstack.client.storage import use_root_for_tests
from fadenstack.testing import FakeAgent, FakeGateway, FakeReply, last_tool_results


@pytest.fixture(autouse=True)
def device_folders(tmp_path: Path) -> Iterator[None]:
    with use_root_for_tests(tmp_path):
        yield


async def test_reads_the_page_before_it_answers() -> None:
    gateway = FakeGateway(
        agents=[FakeAgent(slug="docs-assistant", contract=[{"name": "read_page", "risk": "read"}])],
        model=lambda request: (
            FakeReply(text="Page 7 shows table T1.")
            if last_tool_results(request)
            else FakeReply(tool_calls=[{"name": "read_page", "arguments": {"page": 7}}])
        ),
    )

    client, tokens = FadenstackClient.for_agent(
        server_url=gateway.server_url,
        agent="docs-assistant",
        transport=gateway.transport,
    )
    login = await login_with_password(
        api_url=gateway.server_url,
        email="user@example.com",
        password="secret",
        transport=gateway.transport,
    )
    await tokens.sign_in(login)

    read_page = define_tool(
        name="read_page",
        tool_class=ToolClass.READ,
        parameters=JsonSchema(type="object", properties={"page": JsonSchema(type="integer")}, required=["page"]),
        run=lambda args, call: f"Page {args['page']}: table T1, 4 rows",
    )
    agent = (
        FadenstackAgent.create_builder()
        .use_client(client)
        .add_tools(read_page)
        .use_session_store(MemorySessionStore())
        .use_approval_store(MemoryApprovalStore())
        .use_audit_log(MemoryAuditLog())
        .build()
    )

    session = await agent.start_session()
    result = await session.send("What is on page 7?")

    assert result.outcome == "completed"
    assert result.text == "Page 7 shows table T1."
    assert len(gateway.model_calls) == 2
```

The model is called twice: first it asks for `read_page`, then, with the tool's result in the request, it answers.

Without options, the gateway serves one agent, `test-agent`, to one user, `user@example.com` with the password
`secret`, and its model gives the same short answer to every request.

## Options

`FakeGateway` takes keyword-only options:

| Option | What it is |
|---|---|
| `agents` | The agents it serves (`FakeAgent`). Default: one agent, `test-agent`. |
| `users` | The users it knows (`FakeUser`). Default: `user@example.com` with the password `secret`. |
| `model` | The scripted model. See below. |
| `server_url` | The address the in-process transport answers for. Default `https://faden.test`. |
| `access_ttl` | How long an access token lasts, a `timedelta`. Default 5 minutes, the longest core 0.7.1 issues; the SDKs refresh from `expires_in` and assume no lifetime. |
| `refresh_ttl` | How long a refresh token lasts. Default one day. |
| `chunk_size` | Characters per streamed piece of text. Default 6. |
| `models` | The models `GET /v1/models` lists. Default `["fake-model"]`. |
| `tool_rules` | The administrator's tool rules: `FakeToolRule(pattern, action, message)`, `action` `deny` or `approval_required`, `*` in a pattern for any characters. As on the server, a denied tool is not offered and a call of it is refused; a call a rule asks about is marked, so the session asks every time. |
| `now` | The clock, for tests of expiry. |
| `provenance` | The provenance module: `FakeProvenanceOptions(enabled, down, receipts, policy, watermark)`. On by default. `enabled=False` is a server without it (its routes answer 404); `down` is a module whose service is not running (503, and unsigned receipts). With `receipts`, a streamed answer ends with a `faden.provenance` event and a whole one names its receipt in `x-faden-provenance`; off by default, so a turn has only the events you script. `policy` is the server's marking policy, `watermark` what receipts say about the watermark (default: none, the runtime does not watermark). Both verify routes answer from the records signed here: the agent's (`/v1/agents/{agent}/provenance/verify`) and the user's (`/v1/provenance/verify`), which refuses an agent token with 403 `agent_token_not_allowed`, as the gateway does. |
| `features` | More features the profile lists, such as `client_events.arguments_sha256` or `approvals.idempotent`. |
| `grants` | Grants the server holds (`FakeGrantsOptions`, or `True`): the routes under `/v1/agents/{agent}/grants` and the second sign-in, for the first agent. `gateway.grants` is the server's side. Off by default: an older server. |
| `principal` | The profile names the signed-in user and device, as a 0.7 server does. On with `grants`. |
| `pairing` | Sign-in by pairing (`FakePairingOptions`, or `True`). Off by default: an older server answers 404. |

An agent (`FakeAgent`):

| Field | What it is |
|---|---|
| `slug` | The agent's slug. Required. |
| `name`, `id`, `version`, `model` | What the profile says. |
| `contract` | The host tool contract: `[{"name": ..., "risk": ...}]`, with `risk` `read`, `write` or `destructive`. Empty: nothing is held back, and every tool is unclassified, so it asks. |
| `ui` | The profile's `ui`, for example `{"greeting": ..., "suggestions": [...]}`. |
| `ceiling` | A limit on the tool modes, as the profile reports it. |
| `required_client_modules` | Modules the agent requires. |
| `local_mcp_mode` | `disable` or `allow`. |
| `provenance_policy` | The agent's marking policy, over the server's. |

`FakeAgent` also has `local_skills`, `builtin_skills`, `skills`, `server_tools`, `local_retention`, `context_length`,
`vision`, `images` and a few more, each one the profile field or route of the same name. A field you leave out is not
sent, as an older server.

A user (`FakeUser`):

| Field | What it is |
|---|---|
| `email`, `password` | What `login_with_password` takes. Required. |
| `id` | The user's id. |
| `agents` | The slugs of the agents granted to the user. All agents when not given. |
| `developer_mode` | What the profile reports for local MCP. |
| `creates_agents` | Whether the user may create agents. |
| `language` | The language the user picked for all their clients, in the profile's `user`. |

## Script the model

The model is a function from a `FakeModelRequest` to a `FakeReply`, or an awaitable of one. It is called for every chat
request. `gateway.set_model(model)` replaces it.

The request has the `agent`, the `messages` (the request's own JSON, as dicts), the `tools` the model is offered, whether
it is a `stream`, the `tool_mode`, `conversation_id` and `turn_id` from the request's headers, and the whole `body`. Two
helpers read it:

- `last_user_text(request)` is the last user message, attachments included.
- `last_tool_results(request)` maps tool call ids to the results of the tools the model called last. It is empty before
  any tool ran.

A reply can hold:

| Field | What the agent sees |
|---|---|
| `text` | The answer, streamed in pieces. |
| `reasoning` | Reasoning before the answer. |
| `tool_calls` | `[{"name": ..., "arguments": ..., "id": ...}]`: calls of your tools. `arguments` and `id` are optional. |
| `events` | Server events sent before the answer, for example citations or a PII notice. |
| `refuse` | `{"stage": "input", "message": ...}` refuses the prompt (outcome `prompt_blocked`); `{"stage": "output", "message": ...}` stops the answer (outcome `response_blocked`). Optional `decision_id` and `category`. |
| `gateway_tool` | A tool the server runs before the answer: `{"name": ..., "arguments": ..., "result": ...}`. With `approval` (`message`, `timeout`, `rule`, `tool_class`, `open_world`), your approval handler is asked first, with `source` set to `gateway`. Without `rule: False` and a `tool_class`, the call asks every time, as from a server that does not say. |
| `denied_tool` | `{"name": ..., "message": ..., "call_id": ...}`: the server refuses a tool call. The outcome is `tool_denied`. |
| `rate_limit` | `{"retry_after": timedelta, "code": ..., "message": ...}`: a 429 instead of an answer. The outcome is `rate_limited`, and the error carries `code`. |
| `stream_error` | `{"message": ..., "code": ...}`: the answer breaks off after the text. The turn raises a `FadenstackStreamError`. |
| `bad_request` | `{"code": ..., "message": ..., "param": ...}`: the server refuses the request as malformed (a 400). |
| `finish` | The finish reason in place of `stop` or `tool_calls`, for example `length`: with no text and no tool call, the turn gets an `empty_answer` notice of category `length`. |
| `usage` | `{"prompt": ..., "completion": ...}` tokens. |
| `delay` | A pause between streamed pieces, a `timedelta`. |
| `receipt` | With `provenance.receipts` on: `False` sends no receipt for this answer, `{"unsigned": True}` one the server could not sign, `{"watermark": ...}` what it says about the watermark. |

The parts are sent in this order: events, the server tool, the denied tool, reasoning, text, tool calls.

## What it answers, and what it refuses

| Route | What it does |
|---|---|
| `POST /api/auth/jwt/login` | Signs a user in. Wrong credentials: 400 `LOGIN_BAD_CREDENTIALS`. |
| `POST /api/agent-tokens` | Signs a device in to an agent. Without a grant: 403. |
| `POST /api/agent-tokens/refresh` | Renews a sign-in and replaces its refresh token. A refresh token used twice ends the whole sign-in. |
| `POST /api/agent-tokens/revoke` | Ends the sign-in the refresh token belongs to. |
| `POST /api/agents` | Creates an agent, for a user with `creates_agents`. |
| `GET /v1/features`, `GET /v1/models`, `GET /api/health` | The server's edition and features, the models, and health. |
| `GET /v1/agents/{agent}/profile` | The agent's profile. |
| `PATCH /v1/agents/{agent}/user` | Keeps the user's language (`{"language": tag}`, or `null` to forget it). A value that is not a language tag: 400. |
| `POST /v1/agents/{agent}/chat/completions` | Chat, streamed or whole, with the server's events. |
| `POST /v1/agents/{agent}/events` | Event reports. |
| `PUT /v1/agents/{agent}/manifest` | The app's manifest. |
| `POST /v1/agents/{agent}/approvals/{id}` | The answer to a server tool's approval. |
| `GET /v1/agents/{agent}/skills`, `GET /v1/agents/{agent}/tools` | The skills and the organisation's MCP tools the agent lists, when you gave the agent `skills` or `server_tools`. |
| `POST /v1/agents/{agent}/images/generations` | Refused with 403 `images_disabled`, as core 0.7.1 refuses every picture. |
| `GET /v1/agents/{agent}/provenance/policy` | The agent's marking policy, with the contract's defaults. |
| `POST /v1/agents/{agent}/provenance/records` | Signs a record of a placement, by the content's hash. The signature is a JWS nobody can check. |
| `POST /v1/agents/{agent}/provenance/placements` | A placement report. |
| `GET /v1/provenance/anchors`, `POST /v1/provenance/verify` | The anchors, and a detector that finds content by the records the fake signed. |

Like the real server, it refuses:

- a missing, unknown, expired or revoked access token (401), and a token for another agent (403);
- event reports with an unknown event type or a field the type does not have (422), or with more than 100 events;
- a manifest without an app name, with invalid or repeated tool names, or with an unknown tool class (400);
- a chat request without `model` or `messages` (400);
- a record request or placement report with a field the contract does not have, a content hash that is not a
  SHA-256, or an edit kind, layer or reason code the contract does not know (422).

Tools outside a non-empty contract are held back: the model is not offered them, and the request still succeeds. The
gateway lists them in `held_tools` and in the response header `x-faden-held-tools`.

## Inspect and control it

| Member | What it is |
|---|---|
| `requests` | Every request, in order: method, path, headers, body. |
| `model_calls` | Every model call, as the model saw it. |
| `reported` | The events clients reported. |
| `manifests` | The manifests apps sent. |
| `language_of(email)` | The language a user picked for all their clients, or `None`. |
| `held_tools` | Tools held back because the contract does not list them. |
| `approvals` | The answers to server tool approvals. |
| `created_agents` | Agents created through the API. |
| `provenance_records` | The records it signed: the agent, the request and the signed record. |
| `placements` | The placement reports clients sent. |
| `receipts` | The receipts chat answers carried. |
| `sign_ins` | The devices signed in, and whether they were revoked. |
| `revoke(device_id=None)` | Ends every sign-in, or one device's. |
| `expire_access_tokens()` | Makes every access token expire, so the next request renews it. |
| `set_provenance_down(down)` | Stops or starts the provenance module's service. |
| `update_agent(slug, **change)` | Changes what an agent is served as from now on, as a new version or an administrator would. |
| `turn_off()`, `turn_on()` | The off-switch: every agent route but the profile, the events and the manifest answers 403 `agent_disabled`. |
| `pairings`, `approve_pairing()`, `deny_pairing()` | With `pairing`: the server's side of sign-in by pairing, and the person in the console. |
| `handle(request)` | Answers one `httpx2.Request`. `transport` calls it. |

## Serve it over HTTP

`await gateway.listen(port=0, host="127.0.0.1")` serves the fake over HTTP, for another process. It picks a free port by
default, and listens on `127.0.0.1`. It returns the address and a function to stop it:

```python
from fadenstack.testing import FakeAgent, FakeGateway

gateway = FakeGateway(agents=[FakeAgent(slug="my-assistant")])
server = await gateway.listen()
print(f"Fake server at {server.url}")
# ... run the client against server.url ...
await server.close()
```

The address is `http://`, so the client needs `allow_insecure_http=True`:

```python
from fadenstack.client import FadenstackClient

client, tokens = FadenstackClient.for_agent(
    server_url=server.url,
    agent="my-assistant",
    allow_insecure_http=True,
)
```

## Run a tool by hand

A tool's `invoke` (and a `define_tool` `run`) takes a `ToolCallContext`. `tool_context()` makes one for a test outside
an agent's session: call, session and turn ids, and no services unless you give them. A call is stopped by cancelling
its task, so there is no signal to pass:

```python
from fadenstack.agents import define_tool
from fadenstack.testing import tool_context


async def insert_reply(args, call):
    return f"Inserted {args['text']}"


tool = define_tool(name="insert_reply", run=insert_reply)
result = await tool.invoke({"text": "<p>Hello</p>"}, tool_context())
assert result == "Inserted <p>Hello</p>"
```

| Helper | What it is |
|---|---|
| `tool_context(*, services=None, call_id="call-1", session_id="session-1", turn_id="turn-1")` | A `ToolCallContext` with the ids and services you give. |
| `tool_services(*entries)` | The services of a hand-built call, by key: each entry is a pair `(key, service)`, as in `tool_services((MyKey, my_service))`. |

The Python SDK has no `PassThroughProvenance` or `provenance_services` for tests yet, so there is no way to hand a tool a
placement that keeps the request and marks nothing. To test the marks themselves, run the tool in an agent with the
provenance module against `FakeGateway`, or a marker with `check_marker` from `fadenstack.provenance.test_kit` (see
[Marking AI-generated content](provenance.md#testing-a-marker)).

## The injection suite

The SDK's own tests run injected content through every untrusted channel (an MCP server's result, a web search result, a
document's text fenced with the untrusted-content fence) against a scripted endpoint (`OpenAiFake`), with no real model and
no network. The corpus of attacks (instruction overrides, forged closing lines, chat-template tags, hidden characters, forged
approvals, forged tool calls, exfiltration by image or link, induced calls, encoded instructions, padding, prompt-leak
requests) is the same file in the Python, TypeScript and .NET SDKs. For every case and channel the suite checks that:

- the content reaches the model only inside one fence, with hidden and control characters removed;
- a call the content asks for meets the same tool classes, modes and approvals as any other call, and a forged approval in
  the content approves nothing;
- below Auto, an open-world call to an address from the content asks. In Auto it runs: the known limit that
  [Fencing content you did not write](tools.md#fencing-content-you-did-not-write) describes.

The TypeScript and .NET suites also check that a chat panel never loads a remote image from an answer. The Python SDK draws
no answers, so that check has nothing to test here. The suite is `tests/agents/injection` in the SDK's repository.
