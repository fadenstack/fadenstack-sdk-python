# Extending

This page covers the SDK's extension points: modules, stages and their fixed order, tool services, tool sources, the client's transport, and renderers for the chat panel.

## Modules

A module is an object that plugs into the builder. It is a `FadenstackModule`, a protocol with a `name` and a `configure` method:

```python
class FadenstackModule(Protocol):
    @property
    def name(self) -> str | None: ...
    def configure(self, builder: AgentBuilder) -> None: ...
```

`builder.use(module)` calls `configure`, where the module adds its stages, tool sources, tool services or tools. `fadenstack.provenance`, `fadenstack.skills`, `fadenstack.mcp` and `fadenstack.maf` plug in this way. A module is active only when it is added to the builder, never just by being installed.

### Required client modules

An agent's profile on the server can list client modules the agent needs (`required_client_modules`). When the agent starts, every listed name must be the `name` of a module added with `use`. Otherwise `start()` raises a `FadenstackError` that names the missing modules ("needs the module(s) ... add them to the builder"), and no session starts. The profile is checked again when it is read again.

A module without a `name` can be added, but it cannot satisfy a requirement.

```python
from fadenstack.agents import AgentBuilder, StageOrder, ToolInvocation, ToolInvoker


class ToolLogStage:
    async def invoke(self, invocation: ToolInvocation, next: ToolInvoker) -> object:
        print(f"{invocation.tool.name} ({invocation.tool_class}) starts.")
        try:
            return await next(invocation)
        finally:
            print(f"{invocation.tool.name} ended.")


class AuditModule:
    name = "example.audit"

    def configure(self, builder: AgentBuilder) -> None:
        builder.add_tool_stage(StageOrder.CUSTOM, ToolLogStage())
```

```python
builder.use(AuditModule())
```

## Stages

Stages wrap the agent's work. There are two kinds:

- `add_chat_stage(order, wrap)` wraps the `ChatStreamer` that carries the agent's requests to the gateway. `wrap` gets the inner streamer and returns the one that wraps it.
- `add_tool_stage(order, stage)` wraps each tool call. A `ToolStage` has an `invoke(invocation, next)` method that sees the call before the tool runs and the result after.

### The order is fixed

Stages run in the order of their `order` value, whatever order they are added in. A module picks its slot, not its position in the builder chain. `StageOrder` names the slots:

| Constant | Value | Slot |
|---|---|---|
| `StageOrder.CONTEXT` | 100 | Context added to a request. |
| `StageOrder.PII` | 200 | Personal data masked on the device. |
| `StageOrder.PROVENANCE` | 300 | Content marking: the turn's receipts, and the check that tools mark what they place. |
| `StageOrder.CUSTOM` | 500 | Your own stages. |

A lower value sits further from the transport. A request passes the stages from the lowest value to the highest and then goes to the gateway: context first, then masking, then custom stages. A tool call passes them in the same order on the way to the tool, and the result comes back through them in reverse. Give each of your stages its own value when their order matters.

Tool stages run after the approval: the agent decides first whether a call may run, and only calls that run reach the stages.

### A tool stage

```python
from fadenstack.agents import ToolInvocation, ToolInvoker


class ToolLogStage:
    async def invoke(self, invocation: ToolInvocation, next: ToolInvoker) -> object:
        print(f"{invocation.tool.name} ({invocation.tool_class}) starts.")
        try:
            return await next(invocation)
        finally:
            print(f"{invocation.tool.name} ended.")
```

A `ToolInvocation` carries the `tool`, the `arguments` the tool gets, the tool's `tool_class`, the `context` (`call_id`, `session_id`, `turn_id` and `services`) and `arguments_sha256`, the hash of the arguments as the model sent them. A `ToolInvocation` is a frozen value. A stage that changes the arguments, for example to put masked values back, passes `dataclasses.replace(invocation, arguments=...)` to `next`. Call `next` to go on to the next stage and finally the tool; what you return is the tool's result.

### A chat stage

```python
import time
from collections.abc import AsyncIterator, Sequence

from fadenstack.agents import StageOrder
from fadenstack.client import ChatOptions, ChatStreamer
from fadenstack.client.chat import ChatMessage, ChatUpdate


class Timing:
    def __init__(self, inner: ChatStreamer) -> None:
        self._inner = inner

    async def stream(self, messages: Sequence[ChatMessage], options: ChatOptions | None = None) -> AsyncIterator[ChatUpdate]:
        started = time.perf_counter()
        async for update in self._inner.stream(messages, options):
            yield update
        print(f"Model call took {round((time.perf_counter() - started) * 1000)} ms.")


builder.add_chat_stage(StageOrder.CUSTOM, Timing)
```

A `ChatStreamer` has one method, `stream(messages, options=None)`, that returns the updates as an async iterator. It is what the client's `chat` is, and what a stage returns. A stage is any callable from the inner streamer to the one that wraps it, so a class that takes the inner streamer works.

**A stage that narrows the tools** (`options.tools`, for example to an app's scope) keeps `read_result`: it reads only
this chat's own transcript, so a scope loses nothing by keeping it. The SDK's other tools (`find_tool`, `web_search`, the skill tools)
reach beyond a scope, so keeping them is the app's call. A guard under every stage sees whether `read_result` reaches the transport:
the history shortens earlier results to previews and points to `read_result` only once a request of the session carried it there. If
a stage drops it, the history keeps results whole or cut as without read-back, the guard rewords any read-back text of that request,
and agent event 2097 is logged once; the SDK never puts the tool back. The Python guard finds out through the flow of the call, not
through the options: send the request from the same task that your stage was called in. A stage that sends it from a thread or a new
context of its own leaves read-back off.

## Tool services

A module can give tools a service for each call. A key identifies the service, and the module adds a factory for it:

```python
from fadenstack.agents import tool_service_key

AUDIT = tool_service_key("audit")  # a ToolServiceKey[AuditLog]

builder.add_tool_service(AUDIT, lambda call: AuditLog(call.session_id, call.call_id))
```

A tool reads it with `context.services.get(AUDIT)`; the factory runs on the first `get` in a call, and it runs once per call. It returns `None` when no module gives that service. Keys are compared by identity, so two modules cannot take each other's service by its name. A second factory for the same key raises a `RuntimeError`. A blank name for the key is a `ValueError`.

The factory gets the call (`ToolServiceCall`): the tool, its class, its arguments, the ids of the call, session and turn, and the running agent (`agent`), with its `client` and `profile`. It also has two methods for the module's work on the call, both asynchronous:

- `await call.record(type, data)` adds an entry of the module's own type, such as `provenance.placed`, to the session's transcript. The SDK's own entry types are refused, since they make the history the model gets; keep content out of the data. A module's entries are not sent to the model.
- `await call.notice(notice)` raises a notice on the turn for the user: it goes into the turn's notices and the transcript.

A stage reaches the same service through `invocation.context.services`.

## Tool sources

A `ToolSource` adds tools once the agent's profile is known, for example tools that depend on the agent's policy:

```python
class ToolSource(Protocol):
    async def get_tools(self, context: AgentContext) -> Sequence[AgentTool]: ...
```

A source may also have `declared()` and `dispose()`. Python cannot leave a method out of one protocol, so these are protocols of their own, `DeclaringToolSource` and `DisposableToolSource`, that a source may satisfy as well. `declared()` returns the tools the source brings before the agent's contract settles them, so the app manifest can report them. `dispose()` is a plain function or a coroutine function.

Add one with `builder.add_tool_source(source)`. The `AgentContext` gives the source the `client`, the agent's `profile` and `await report(event)`, which reports an event to the server (names and counts, never content). An agent without a server, in [standalone mode](standalone.md), has no `client`: use `server_client`, which is `None` there. A host tool wins over a source's tool of the same name. A source with `dispose()` is disposed with the agent. There is no `signal` parameter: cancel the task instead.

A source whose tools change while the agent runs is a `ChangingToolSource`, which also has `on_changed(listener)`; one that offers its tools per conversation sets a `scope` on them. `OnRequestTools` is both. See [Tools from other sources](tools.md#tools-from-other-sources) and [Local tools](local-tools.md).

An `AgentTool` has a `source`, `host` for tools your application defines and `mcp` for tools a source brings from an MCP server, and a `server` label for an MCP tool. The SDK brings `mcp` tools itself through `fadenstack.mcp`: see [Local MCP servers](local-mcp.md).

## The client's transport

`client.transport` makes authenticated requests to the server with the client's tokens and typed errors. Use it to add requests the SDK does not cover yet, without copying the plumbing. (`client.get_features()` already makes this one; it shows the pattern.)

```python
from fadenstack.client import FadenstackClient


async def edition(client: FadenstackClient) -> object:
    transport = client.transport
    return await transport.get(transport.gateway("v1/features"))
```

| Member | Meaning |
|---|---|
| `gateway(relative)`, `api(relative)` | The URL of a gateway route (`/v1`) or a backend route (`/api`). |
| `get`, `post`, `patch`, `delete`, `json(method, url, body)` | JSON in, JSON out, errors as typed exceptions. |
| `request(build)`, `open(build)` | Any request. `build` returns the request; it is called again for the one retry after a 401. They do not raise for an error status: read the status of the answer. |
| `server_url`, `api_url`, `timeout`, `stream_idle_timeout`, `transport` | The client's settings. `timeout` and `stream_idle_timeout` are `timedelta` values, and `transport` is the `httpx2` transport your app gave, if any. |
| `logger`, `use_logger(logger)` | Where the client logs. See [Logging](agent.md#logging). |

Requests carry the bearer token. When the server answers 401, the transport gets a fresh token and retries once, except for a 401 that asks for a fresher sign-in (a step-up challenge).

## Renderers

The Python SDK has no chat panel, so it has no renderers. A renderer turns what the agent does into parts of a conversation on screen; your own application does that with the events of a turn. See [The chat panel](chat-panel.md) for what to use instead.
