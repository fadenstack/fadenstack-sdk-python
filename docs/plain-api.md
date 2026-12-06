# Plain chat completions

Call the gateway's chat completions directly, without an agent, with an API token.

An agent is usually what you want: the server owns its instructions, model and tool contract, and the SDK runs its
tools. Without an agent, the client calls the plain `/v1/chat/completions` route. You pick the model, write the
messages, and run any tool calls yourself. The server's policies still apply, and a refusal arrives as part of the
answer. See [Chat completions](../../api/chat-completions.md) for the API itself.

## The client without an agent

Create a `FadenstackClient` with an API token and a model:

```python
import os

from fadenstack.client import FadenstackClient, StaticTokenProvider

client = FadenstackClient(
    server_url="https://ai.example.internal",
    credentials=StaticTokenProvider(os.environ["FADEN_API_TOKEN"]),
    model="my-model",  # a model the server offers
)
```

`StaticTokenProvider` sends the same token with every request. It raises a `TypeError` for an empty token.

| Option | What it is |
|---|---|
| `server_url` | The Fadenstack server. Required. |
| `credentials` | Where access tokens come from: a `StaticTokenProvider` with an API token, or an agent sign-in. |
| `model` | The model for the plain routes. An agent's model is the agent's, whatever this says. |
| `agent` | The agent's slug or id. With it, chat goes to the agent's route instead; `FadenstackClient.for_agent` sets it. |
| `tool_mode` | The tool mode sent with each request, unless a request says otherwise. Default `ask`. |
| `gateway_events` | Whether to ask the gateway for its events: tool rounds, approvals, notices. Default on. |
| `api_url` | Where the server's `/api` routes are, when they are not under `server_url`. |
| `transport` | The `httpx2` transport to use, for example a mock in a test. The client never closes one you pass in. |
| `timeout` | How long one request may take, a `timedelta`. The default is five minutes. For a streamed answer it is the wait for the headers. |
| `stream_idle_timeout` | How long a streamed answer may send nothing at all before it is given up, a `timedelta`. The default is five minutes; `None` turns it off. |
| `allow_insecure_http` | Allows an `http://` address. Only for a development server on your own machine. |
| `logger` | Where the client logs the method, route, status and time of each request. It never logs content or a token. |

Close the client when your application is done with it: `await client.aclose()`, or use `async with`. That closes the connections the client opened.

`await client.get_features()` returns the server's edition and features (`GET /v1/features`, on a server 0.4.2 or
later).

## A whole answer

`await client.chat.complete(messages, options)` returns the whole answer at once:

```python
import asyncio
import os

from fadenstack.client import FadenstackClient, StaticTokenProvider
from fadenstack.client.chat import ChatMessage, SystemMessage, UserMessage


async def main() -> None:
    async with FadenstackClient(
        server_url="https://ai.example.internal",
        credentials=StaticTokenProvider(os.environ["FADEN_API_TOKEN"]),
        model="my-model",
    ) as client:
        messages: list[ChatMessage] = [
            SystemMessage(role="system", content="Answer in one sentence."),
            UserMessage(role="user", content="What does a heat exchanger do?"),
        ]
        response = await client.chat.complete(messages)

        if response.refused:
            print(f"Refused: {response.refused.message}")
        else:
            print(response.text)


asyncio.run(main())
```

The `ChatResponse`:

| Field | What it is |
|---|---|
| `text` | The answer. |
| `reasoning` | The model's reasoning, for models that report it. Empty otherwise. |
| `tool_calls` | The tool calls the model made. |
| `finish_reason` | `stop`, `length`, `tool_calls`, `content_filter`, or another value the model gives. |
| `usage` | `prompt_tokens`, `completion_tokens`, `total_tokens`, and `cached_prompt_tokens` when the server reports it. |
| `events` | The gateway's events for the request. |
| `receipts` | What the server said made the answer: the receipt ids its `x-faden-provenance` header names (`status` `"reference"`), one per picture for an answer with pictures. Empty from a server that sends none. |
| `refused` | Set when the gateway refused the prompt or stopped the answer: a notice with the `outcome` and the `message` to show. |
| `id`, `model` | The response's id and the model that answered. |

A refusal is an answer, not an error: `refused` is set and `finish_reason` is `content_filter`. Only real failures
raise. See [Outcomes and errors](outcomes.md#errors).

## A streamed answer

`client.chat.stream(messages, options)` yields the answer as it streams. Each update has a `type` that names it:

```python
import contextlib

from fadenstack.client.chat import FinishUpdate, RefusedUpdate, TextUpdate


async def ask(client, messages) -> None:
    async with contextlib.aclosing(client.chat.stream(messages)) as updates:
        async for update in updates:
            if isinstance(update, TextUpdate):
                print(update.text, end="", flush=True)
            elif isinstance(update, RefusedUpdate):
                print(f"\nRefused: {update.notice.message}")
            elif isinstance(update, FinishUpdate):
                print(f"\n({update.reason})")
```

| `type` | Class and fields | What it is |
|---|---|---|
| `text` | `TextUpdate`: `text` | A piece of the answer. |
| `reasoning` | `ReasoningUpdate`: `text` | A piece of the model's reasoning. |
| `tool_calls` | `ToolCallsUpdate`: `calls` | The tool calls, whole, once the model has written them. |
| `usage` | `UsageUpdate`: `usage` | The tokens used. |
| `event` | `EventUpdate`: `event` | One of the gateway's events. |
| `refused` | `RefusedUpdate`: `notice` | The gateway refused the prompt or stopped the answer. |
| `finish` | `FinishUpdate`: `reason`, `response_id`, `model` | The answer ended. |
| `receipt` | `ReceiptUpdate`: `receipt` | What the server said made the answer: the signed receipt as the stream closes (`status` `"signed"`, from the `faden.provenance` event, which also comes as an `event`), or `unsigned` with the `reason`. The ids the `x-faden-provenance` header names come first, as `reference` receipts. |
| `endpoint_marking` | `EndpointMarkingUpdate`: `marking` | Only from a person's own endpoint (`DirectChatClient`), never from the gateway: what the answer says about its text watermark. |

## Request options

Both methods take `ChatOptions`, with keyword-only fields. The option and update classes are in `fadenstack.client.chat`:

| Option | What it is |
|---|---|
| `model` | The model for this request, instead of the client's. |
| `temperature`, `top_p`, `max_tokens`, `seed`, `stop` | Sent as the request fields `temperature`, `top_p`, `max_tokens`, `seed` and `stop`. |
| `reasoning_effort` | How much a reasoning model thinks first: `ReasoningEffort.NONE`, `MINIMAL`, `LOW`, `MEDIUM`, `HIGH` or `XHIGH`. `NONE` answers at once. |
| `response_format` | `JsonObjectResponseFormat()`, or `JsonSchemaResponseFormat(schema=..., name=...)` for an answer in a given shape. |
| `tools` | Tools the model may call: `ToolDefinition(name, description, parameters)`, with `parameters` as a `JsonSchema`. |
| `tool_choice` | `ToolChoiceMode.AUTO`, `NONE` or `REQUIRED`, or `NamedToolChoice(name)` for one tool. |
| `tool_mode` | The tool mode for this request. |
| `conversation_id` | Groups usage per conversation, without the server keeping the conversation. |
| `turn_id` | An id for the turn. |
| `session_id` | A server session, for the plain routes. |
| `skills` | Skills picked by slug for this message. |
| `instructions` | A system message put in front of the messages. The gateway has its own system prompt, so this does not change what the gateway client sends. |
| `unread` | Marks a request whose answer no person reads. It matters only to a person's own endpoint, and the gateway's client ignores it. |
| `extra` | More request fields, sent as they are. |

There is no `signal` option: cancel the task instead, and `asyncio.CancelledError` reaches the code that waits.

## Tool calls

The client gives you the model's tool calls whole: each `ToolCall` has an `id`, a `name`, the arguments as the model
wrote them (`arguments_json`), and the parsed `arguments`, or `arguments_error` when they are not a JSON object. Running
the tools and sending their results back is up to you: add the model's message with its `tool_calls`, a `tool`
message per result, and call the model again.

An agent does all of this for you, with tool classes, tool modes and approvals. See [Build an agent](agent.md).

## Other routes

`client.transport` makes authenticated requests to other routes, with the same tokens and typed errors:

```python
from fadenstack.client import FadenstackClient


async def features(client: FadenstackClient) -> object:
    return await client.transport.get(client.transport.gateway("v1/features"))
```

`gateway(path)` builds an address under the server, `api(path)` one under the backend. `get`, `post`, `patch`,
`delete` and `json` send JSON and raise a `FadenstackApiError` for an error status.
