# Build an agent

Connect to the server, sign in to an agent, build it with your tools, and run turns in a session.

## The client

A `FadenstackClient` is the connection to a Fadenstack server. For an agent, create it with `FadenstackClient.for_agent`, which
returns the client and the sign-in that goes with it:

```python
from fadenstack.client import FadenstackClient

client, tokens = FadenstackClient.for_agent(
    server_url="https://ai.example.internal",
    agent="docs-assistant",
)
```

One client works for one agent. Its chat goes to that agent's endpoint, `/v1/agents/{agent}/chat/completions`. To
work with two agents, create two clients.

| Option | What it does |
|---|---|
| `server_url` | The Fadenstack server. Required. |
| `agent` | The agent's slug or id. Required. |
| `store` | Where the sign-in is kept between runs (a `TokenStore`). In memory by default. |
| `api_url` | Where the server's `/api` routes are, when they are not under `server_url`. |
| `transport` | The `httpx2.AsyncBaseTransport` to send requests with. The default is httpx2's own. |
| `timeout` | How long one request may take, as a `timedelta`. The default is five minutes. A streamed answer that has started is not cut off by it. |
| `stream_idle_timeout` | How long a streamed answer may stay silent before the SDK gives up. The default is five minutes. |
| `allow_insecure_http` | Allows an `http://` address. Only for a development server on your own machine. |
| `logger` | Where the client logs. See [Logging](#logging). |

The client also takes the options described in [Plain chat completions](plain-api.md#the-client-without-an-agent).

The client sends no cookies and follows no redirects. If the user is also signed in to the Fadenstack console in a
browser on the same machine, that session never acts in place of your application's sign-in.

## Sign in to the agent

An agent sign-in belongs to one user on one device. You get it in two steps:

1. Get the user's login token: from `login_with_password`, or from your organisation's single sign-on.
2. Exchange it for the agent sign-in with `await tokens.sign_in(login_token, device_label)`.

```python
from fadenstack.client import login_with_password

if not await tokens.is_signed_in():
    login = await login_with_password(api_url="https://ai.example.internal", email=email, password=password)
    await tokens.sign_in(login, "Viewer on PC-7")  # the login token is not kept
```

`login_with_password(*, api_url, email, password, transport=None, allow_insecure_http=False)` returns the user's login
token. Wrong credentials raise a `FadenstackApiError` with the code `LOGIN_BAD_CREDENTIALS`.

`sign_in(login_token, device_label=None)` creates the sign-in for this device and keeps it in the token store. The
login token itself is not kept: hold it only as long as the sign-in takes. The server refuses the sign-in with a
`FadenstackPermissionError` (403) when the user has no grant for the agent.

The device label is what administrators see in the agent's list of sign-ins, for example the application and the
computer. It is cut to 200 characters. After signing in, `tokens.device_id` is the id the server lists and revokes the
sign-in by, and `tokens.signed_in_user` is who signed in, when the server says.

The sign-in is a short-lived access token and a refresh token. The SDK renews the access token before it expires, and
the server replaces the refresh token on every renewal. Requests that need a token at the same time share one renewal.
When the server refuses the renewal (the sign-in was revoked, its refresh token was used twice, or the user lost access
to the agent), the SDK forgets the sign-in and raises a `FadenstackSignInRequiredError`. Sign in again.

| Method | What it does |
|---|---|
| `await is_signed_in()` | Whether a sign-in is kept that can still be renewed. |
| `await sign_in(login_token, device_label=None)` | Signs in this device and keeps the sign-in. Returns the `TokenSet`. |
| `await sign_out()` | Asks the server to end the sign-in, and then forgets it on this device. The request is made on a best effort: when the server cannot be reached, the sign-in is still forgotten here, and an administrator can end it among the agent's sign-ins in the console. |
| `await get_access_token()` | A valid access token, renewed if needed. The client calls this for you. |

See [Your first agent](../../get-started/first-agent.md) for registering the agent and granting it to users.

## Sign in by pairing

An app that cannot ask for a password (single sign-on, an add-in, a program with no keyboard) signs in by pairing. It shows a
short code, the person approves it in the web console, and the app receives the same tokens a sign-in issues.

```python
from fadenstack.client import AgentPairing, PairingClient

pairing = AgentPairing(api_url="https://ai.example.internal", store=store)
app = PairingClient(name="Viewer", version="1.0", os="Windows 11")  # what the approval page shows as the app's own word
start = await pairing.start("docs", "Viewer on PC-7", app)
show(start.user_code, start.verification_uri_complete)
await pairing.wait(start, on_progress=on_progress)  # saved in the store for "docs"
```

`wait` polls until the person approves, and returns a `PairingResult` (`agent_slug`, `device_id`, `signed_in_user`, and
`ignored_agents` when there are any). It raises a `FadenstackPairingDeniedError` when the person denies the pairing and
a `FadenstackPairingExpiredError` when the code expires; `start` raises a `FadenstackRateLimitedError` when too many
pairings were started from one address. Open `verification_uri_complete` in the person's browser, for example with
`open_in_browser` from `fadenstack.agents`: opening it approves nothing. To stop waiting, cancel the task that waits.

### The page is on the server's own address

The page the person opens (`verification_uri` and `verification_uri_complete`) must be on the origin of `api_url`. The
server may name it with a relative address, which is resolved against `api_url`. A page on another origin, or with a
user name or password in its address, is refused with a `FadenstackError` before anything is shown or opened. The
pairing code the SDK polls with stays inside the `PairingStart`: it is not a field, and `str()`, `repr()` and `to_json()`
leave it out.

### A server that is too old

A server without the pairing routes answers 404, or 405 from core 0.7.0. `start`, `wait` and `redeem` then raise a
`FadenstackPairingUnsupportedError`. Fall back to the password for that server:

```python
from fadenstack.client import FadenstackPairingUnsupportedError, login_with_password

try:
    start = await pairing.start("docs", "Viewer on PC-7", app)
    show(start.user_code, start.verification_uri_complete)
    await pairing.wait(start)
except FadenstackPairingUnsupportedError:
    login = await login_with_password(api_url="https://ai.example.internal", email=email, password=password)
    await tokens.sign_in(login, "Viewer on PC-7")
```

### One approval for several agents

An app suite with several agents pairs once. `start` takes the further agents after the first, as `agents=` (at most 8 agents in all,
no repeats; more is refused before any request). The person sees every agent in the console and approves them together.
`wait` returns the tokens of the first agent, or of `agent`; `redeem` collects each other agent's tokens after the
approval, without waiting. Each agent can be collected once, and each is a sign-in of its own, saved in the store under
that agent.

```python
start = await pairing.start("word", "Office on PC-7", app, agents=["excel", "outlook"])
show(start.user_code, start.verification_uri_complete)
await pairing.wait(start)                  # the approval; tokens for "word"
await pairing.redeem(start, "excel")       # one request each, no waiting
await pairing.redeem(start, "outlook")
```

- `start.agents` lists the agents as the server stored them. A server that ignores `agents` (older than this) stores only
  the first: `start.agents` is empty, `start.ignored_agents` names the others, and `redeem` or `wait` for them raise a
  `FadenstackPairingAgentError` with `reason` set to `PairingAgentReason.NOT_OFFERED` (import it from `fadenstack.client.auth.pairing`) before sending anything. Pair for those agents separately.
- A person may lack the right to use some of the agents. The approval skips those; collecting one raises a
  `FadenstackPairingAgentError` with `reason` set to `NOT_APPROVED_OR_REDEEMED` (the same for an agent collected already).
  Before the approval it has `PENDING`.
- A pairing with one agent sends exactly what it always did.
- `pairing.export(start)` gives a pairing that is still open in a form you can keep, and `pairing.resume(saved)` takes it up again, for an app that restarts while the person approves.

## Keep the sign-in

A `TokenStore` keeps the sign-in between runs. The default `MemoryTokenStore` keeps it only as long as the process
lives, so the user signs in again next time. To keep it longer, pass your own store, or the file store of the SDK:

```python
from typing import Protocol

from fadenstack.client import TokenSet


class TokenStore(Protocol):
    async def load(self, key: str) -> TokenSet | None: ...
    async def save(self, key: str, tokens: TokenSet) -> None: ...
    async def delete(self, key: str) -> None: ...
```

The key names the backend and the agent, so one store can hold several sign-ins. The `TokenSet` holds the refresh
token: treat what the store keeps as a secret.

### On a device

`FileTokenStore` keeps the sign-in in a file that only the user can read. It is the .NET SDK's store: one file for each server and agent
under `tokens` in the data folder, so a Python app and a .NET app of the same user share the sign-in. A `.lock` file next to
it lets one process at a time renew a sign-in, because the server ends a sign-in whose old refresh token comes back.

```python
from fadenstack.client import FadenstackClient
from fadenstack.client.auth import FileTokenStore

client, tokens = FadenstackClient.for_agent(
    server_url="https://ai.example.internal",
    agent="docs-assistant",
    store=FileTokenStore(),
)
```

- **The data folder** is `%LOCALAPPDATA%\Fadenstack` on Windows, `~/Library/Application Support/Fadenstack` on macOS, and the user's XDG data folder on Linux (`$XDG_DATA_HOME/Fadenstack`, which is `~/.local/share/Fadenstack` unless you set it). Pass a `directory` to `FileTokenStore` to keep the files elsewhere.
- **The files are encrypted** with the Windows data protection API (DPAPI) on Windows, so only the same Windows user can read them. On macOS and Linux the files are readable by the owner only. To keep the secrets in the macOS Keychain or the Linux Secret Service instead, call `use_os_key_store(data_root=...)` from `fadenstack.secrets` once, with the data folder, before you build the store.
- **A sign-in that cannot be read** (locked by another process for too long, another user's, or damaged) loads as no sign-in: the user signs in again. The log names the kind of failure, never the content.

`FileTokenStore` is not exported from `fadenstack.client`; import it from `fadenstack.client.auth`.

## Build the agent

`FadenstackAgent.create_builder()` puts an agent together. The builder takes the client, your tools, who approves tool
calls, and where sessions live:

```python
from fadenstack.agents import FadenstackAgent

agent = (
    FadenstackAgent.create_builder()
    .use_client(client)
    .add_tools(read_page, delete_page)
    .use_approvals(ask_the_user)  # an async function (request) -> ApprovalDecision; without it: declined
    .build()
)
```

| Method | What it does |
|---|---|
| `use_client(client)` | The client from `FadenstackClient.for_agent`. The agent is the client's agent. |
| `use_server(server_url, credentials, *, api_url=None, model=None, ...)` | Instead of `use_client`: the builder creates the client, with a `TokenProvider` for the credentials. Needs `use_agent`. |
| `use_agent(slug)` | The agent's slug or id. Not needed with `use_client`. |
| `add_tools(*tools)` | Host tools, from `define_tool`. See [Tools and approvals](tools.md). |
| `add_tool_source(source)` | Tools that are added once the agent's profile is known. A source that can change its tools while the agent runs is a `ChangingToolSource`. See [Tools from other sources](tools.md#tools-from-other-sources). |
| `use_approvals(handler)` | Who decides on tool calls that need approval: an async function, or an object with an async `request` method. Without one, every such call is declined. |
| `use_session_store(store)` | Where sessions live. By default files under the signed-in user's own folder on the device. See [Sessions on the device](sessions.md). |
| `use_approval_store(store)` | Where "Allow always" is kept. By default a sealed file under the signed-in user's own folder. See [Tools and approvals](tools.md#allow-always). |
| `use_host_data(remove)` | Your own data that "Remove my data" (`delete_my_data`) takes too: a callback `remove(scope)` that returns how many things it removed. `folders_removed` counts them. Without it, what your application keeps itself stays. See [Data on the device](data-on-device.md#what-your-app-keeps). |
| `use_session_retention(SessionRetention(max_sessions, max_age_days))` | How many sessions, and how old, the default store keeps (50 and 90 days); the server's `local_retention` can only lower them. See [Retention](sessions.md#retention). |
| `use_secret_protector(protector)` | What encrypts the default stores: DPAPI on Windows by default. On macOS and Linux the default stores are encrypted only after `use_os_key_store`; without an encrypting protector the default session store is replaced by one in memory, and the SDK logs `TranscriptsNotKept`. See [Encryption](sessions.md#encryption). |
| `use_store_problem_handler(handler)` | Told of a stored record that does not decrypt (the store and the kind, never contents). |
| `use_step_up_handler(handler)` | Who opens the second sign-in the server's Bypass needs: the verification page in the system browser (`browser_step_up()`). An approval handler with `open` and `report` is used when none is given. **Bypass is announced to the server, and so offered, only with one.** See [Server-held grants and Bypass](server-grants.md#bypass). |
| `use_grant_handler(handler)` | Who draws the grant card (the Bypass confirmation, the work card): `request_grant(offer)`. An approval handler that has it is used when none is given. |
| `use_grant_place_resolver(resolver)` | Native, canonical resolution of the places a work grant covers; without it work grants cover nothing. The Python SDK has no resolver of its own: your application supplies it. See [Server-held grants and Bypass](server-grants.md#a-grant-for-a-stretch-of-work). |
| `use_permission_mode(mode)` | `PermissionMode.ASK` (the default), or `BYPASS`, which asks for the server's Bypass in your code: no card, the same second sign-in and grant. Where Bypass cannot be had, such sessions run in `auto` instead of `ask`. See [Tools and approvals](tools.md#bypass-mode). |
| `use_default_tool_mode(mode)` | A cap on the mode new sessions start in (the agent's default level from the server). It narrows, never widens. |
| `use_max_rounds(rounds)` | Model calls per turn before the loop stops. Default 16. At the limit the model is asked once more, without tools, for a short account (see [Outcomes](outcomes.md)). |
| `use_history_budget(tokens)` | About how many tokens of history a request carries. Older turns are left out. Default 24 000. With the model's window known, the budget follows it and `read_result` is offered (see [What a request carries](sessions.md#what-a-request-carries)). |
| `use_reasoning(effort)` | How much a reasoning model thinks before it answers, when the person has not picked: a `ReasoningEffort` (`NONE`, `MINIMAL`, `LOW`, `MEDIUM`, `HIGH` or `XHIGH`). Models without the setting ignore it. See [How long the agent thinks](#how-long-the-agent-thinks). |
| `use_reasoning_store(store)` | Where the level of thinking a person picked is kept, per person and agent. By default `FileReasoningStore`, a file under the signed-in user's own folder. |
| `use_event_reporting(enabled)` | Whether the agent reports its tool runs, approvals and the app's manifest to the server. Default on. |
| `use_logging(logger)` | Where the SDK logs: a `FadenstackLogger`. Names, ids, counts and durations, never content. Nowhere by default. See [Logging](#logging). |
| `use_browser_log(log)` | Also writes the SDK's own log entries to a `FileLog`. See [A log on the device](#a-log-on-the-device). |
| `require_host_tool_policy_checks()` | Refuses to start against a server that does not offer the fresh policy check for host tools. See [Host commands and central policy](host-commands.md#requiring-the-check). |
| `use_machine_policy(policy)` | The machine policy that applies to this agent. See [The machine policy](connecting.md#the-machine-policy). |
| `describe_app(app)` | The application the agent runs in, for the manifest: an `AppDescription(name, display_names, version, context, ui)`. `name` stays English for the manifest, the records and the record of tool calls; `display_names` is the name a UI says in each language. See [Tools and approvals](tools.md#the-app-manifest). |
| `describe_plugins(plugins)` | The plugins the app has loaded (a `ManifestPlugin` with name, version and SHA-256), for the device report. See [What your app reports about the device](tools.md#what-your-app-reports-about-the-device). |
| `add_chat_stage(order, wrap)` | Wraps the chat, for example to mask what goes out. |
| `add_tool_stage(order, stage)` | Wraps each tool call: sees the arguments before and the result after. |
| `add_tool_service(key, factory)` | A service tools get per call by its key (`context.services.get(key)`), made by `factory` on the call's first use. One factory per key. |
| `use(module)` | Adds a module, which configures the builder. |

Stages sit at a `StageOrder` slot: `CONTEXT` (100), `PII` (200), `PROVENANCE` (300) and `CUSTOM` (500). A lower number
is further from the server: a tool call passes the PII stage before the provenance stage, so the provenance stage
sees the arguments the tool gets.

A tool service's factory gets the call (`ToolServiceCall`): the tool, its class, its arguments, the ids of the call,
session and turn, the agent's client and profile, and `record(type, data)`, which adds an entry of
the module's own type (`provenance.placed`) to the session's transcript. A module's entries hold ids, names and
counts, never content; they are not sent to the model, and the SDK's own entry types are refused. `notice(notice)`
raises a notice on the turn for the user (the provenance module's `provenance_refused`): it goes into the turn's
notices and the transcript, as the .NET SDK's `ToolInvocation.NoticeAsync` does.

`build()` raises a `RuntimeError` when the agent or the client is missing, when the client is for another agent, when you set both a server and an endpoint, and when two tools
have the same name. It raises a `MachinePolicyError` when the machine policy refuses what you set.

### Start the agent

The agent starts the first time you open a session, or when you call `await agent.start()`. Starting:

- loads the agent's profile from the server: its name, version, model, host tool contract and tool modes, but never
  its instructions;
- checks that the builder has every module the profile requires, and raises a `FadenstackError` if not;
- settles the tools: host tools outside a non-empty contract are dropped, the others run under the stricter of your
  class and the contract's; without a contract, or for an entry without a `risk`, a tool is `unknown` and asks;
- warns once, in the log, when the app set bypass mode and the server does not offer Bypass for the agent, or the app opens
  no second sign-in (`use_step_up_handler`);
- reports the app's manifest to the server, with the `device` block ([what your app reports about the device](tools.md#what-your-app-reports-about-the-device)), unless event reporting is off.

After that, `agent.profile` is the `AgentProfile` and `agent.tools` lists the tools with the classes they run under.
When a new version of the agent is published, `await agent.restart()` loads the profile again. `agent.profile.user.language` is the language the user picked for all their clients and the console, or `None`; `await agent.set_user_language(tag)` keeps a new one (`None` forgets it). The Python SDK has no chat panel: your application draws its own texts.

## Sessions

A session is one conversation, kept on the device:

```python
session = await agent.start_session()            # the agent's default level: "ask" unless set otherwise
again = await agent.open_session(session.id)     # a session from this device's store
```

A session starts and opens with a profile no older than a minute: it is read again when it is older, so a ceiling an
administrator lowered reaches the next session without a restart. A chat whose Bypass grant still lives opens in
Bypass (`session.bypass` is the grant, with its time left); see [Server-held grants and Bypass](server-grants.md#bypass).
`agent.list_sessions()`, `agent.list_approvals()` and `agent.reset_approvals()` are the signed-in user's own.

| Method | What it does |
|---|---|
| `await agent.start_session(tool_mode=None)` | A new session, in the agent's default tool mode unless you give one. |
| `await agent.open_session(session_id)` | A session from the store, to continue in the mode it was last in. |
| `await agent.list_sessions()` | This agent's sessions on the device, newest first. |
| `await agent.delete_session(session_id)` | Deletes a session from the store. |
| `await agent.export_my_data(destination, options=None)` | Everything on this device that `delete_my_data` removes (this app's data by default, `DataScope.ALL_APPS` for all), without secrets, as one ZIP file written to `destination`, a binary file object that you open and close: the signed-in user's sessions (decrypted), approvals, preferences, skills, provenance records and MCP servers (no header values). See [Export and delete my data](sessions.md#export-and-delete-my-data). The TypeScript SDK writes one JSON document instead. |
| `await agent.delete_my_data(options=None)` | Deletes this app's data (`DataScope.THIS_APP`, the default) or all of the user's (`ALL_APPS`: their files and key); the shared data goes with `THIS_APP` only when no other app uses it; says when a store you passed was left. Pass `MyDataOptions(scope=...)`. `await agent.my_data_apps()` lists the apps. [Data on the device](data-on-device.md) lists the files. |

A session runs one turn at a time. Starting a second turn while one runs raises a `RuntimeError`; `session.is_running` says whether a
turn is running. See [Sessions on the device](sessions.md) for where sessions are kept and for how long.

## Stream a turn

`session.stream(message, *, attachments=(), skills=())` sends a message and yields what happens, in order, until the turn ends. It is an
asynchronous generator. Close it with `contextlib.aclosing` so that a loop you leave early stops the turn:

```python
import contextlib

from fadenstack.agents.events import NoticeRaised, TextDelta, ToolCallStarted, TurnCompleted

async with contextlib.aclosing(session.stream("What is on page 7?")) as events:
    async for e in events:
        if isinstance(e, TextDelta):
            append(e.text)
        elif isinstance(e, ToolCallStarted):
            show_tool(e.name, e.source)
        elif isinstance(e, NoticeRaised):
            show_notice(e.notice.message)
        elif isinstance(e, TurnCompleted):
            done(e.result.outcome)
```

The event classes are in `fadenstack.agents.events`. Every event has a `type` and the `turn_id` of its turn:

| `type` | Class and fields | When |
|---|---|---|
| `turn_started` | `TurnStarted`: `tool_mode` | The turn begins. `tool_mode` is the mode it runs in. |
| `text` | `TextDelta`: `text` | A piece of the answer. |
| `reasoning` | `ReasoningDelta`: `text` | A piece of the model's reasoning, for models that report it. |
| `tool_started` | `ToolCallStarted`: `call_id`, `name`, `tool_class`, `source`, `arguments` | A tool starts. `source` is `host` for your tools, `mcp` for a tool from an MCP server, or `gateway` for a tool the server runs. For a server tool, `arguments` is empty: the server keeps them. |
| `tool_completed` | `ToolCallCompleted`: `call_id`, `name`, `source`, `outcome`, `result`, `duration` | A tool ended. `outcome` is a `ToolOutcome`: `OK`, `ERROR`, `DENIED` or `CANCELLED`. `duration` is a `timedelta` and leaves out the time spent waiting for an approval. |
| `approval_requested` | `ApprovalRequested`: `request` | A tool call waits for the user. Your approval handler is asked right after. |
| `approval_decided` | `ApprovalDecided`: `request`, `decision` | The user decided, or no answer came in time. Calls that an approval for this chat, an approval kept always, or a grant let through are not asked, and send neither event. |
| `notice` | `NoticeRaised`: `notice` | A refusal or a limit, to show on the turn. See [Outcomes and errors](outcomes.md#notices). |
| `gateway_event` | `GatewayEvent`: `event` | An event from the server, as it arrived: citations, a PII notice, and others. |
| `context_trimmed` | `ContextTrimmed`: `turns_dropped`, `results_cut`, `results_stubbed`, `retried` | The request was made smaller to fit the model's window. The TypeScript SDK has the same event. |
| `turn_completed` | `TurnCompleted`: `result` | The turn ended. `result` is the `AgentResult`. |

`gateway_event` carries every event the server sent during the turn, including those the SDK acts on itself. Use it
for events the other types do not cover. Its `event` has the server's `type` (`TOOL_CALL_START`, `TOOL_CALL_END` or
`CUSTOM`), a `name` for a custom event (for example `faden.citations` or `faden.pii`), a `value`, and the whole event
as `raw`.

A turn that fails or is stopped yields no `turn_completed`: the stream raises instead. See
[Outcomes and errors](outcomes.md).

## Wait for the whole turn

`await session.send(message, *, attachments=(), skills=())` runs the turn and returns its `AgentResult` once it has ended:

```python
result = await session.send("Which pages show table T1?")
print(result.outcome, result.text)
```

It takes the same options as `stream` and raises the same errors.

## Stop a turn

Cancel the task that runs the turn, or call `session.stop()` from another task:

```python
import asyncio

from fadenstack.client import is_cancelled_error

turn = asyncio.create_task(session.send("Summarise every page."))
# ... later, for example from a button or a signal handler:
turn.cancel()

try:
    result = await turn
    done(result.outcome)
except asyncio.CancelledError as error:
    if not is_cancelled_error(error):
        raise
    # Stopped. The turn is recorded as cancelled.
```

When the task is cancelled, the request to the server is cancelled, a tool that is waiting sees `asyncio.CancelledError`
inside its `await`, and a waiting approval is given up. The turn is recorded as cancelled and is left out of later requests. `stream` and `send`
raise `asyncio.CancelledError`; `is_cancelled_error` tells it apart from a failure.

`session.stop()` stops the running turn and returns `True` when there was one. The stream or `send` that reads it then raises `asyncio.CancelledError`.

Leaving an `async for` loop over `stream` early, with `break` or `return`, also stops the turn and records it as
cancelled when the generator is closed. Nothing is raised then. Use `contextlib.aclosing` so that the generator closes at once, not whenever Python gets to it.

## Send context with a message

The user can attach context to a message: a selection, the page, a range of cells. Pass it as `attachments`:

```python
from fadenstack.agents import MessageAttachment

result = await session.send(
    "Check this paragraph for errors.",
    attachments=[MessageAttachment(title="Selection", kind="selection", content=selected_text)],
)
```

| Field | What it is |
|---|---|
| `title` | What the user sees, for example "Selection" or "example.com/pricing". |
| `content` | The text the model gets. Markdown by default. |
| `source` | Where it comes from, for example `page`. Optional. |
| `kind` | What it is: `selection`, `page`, `range`, `slide`, `document`. Optional. |
| `reference` | An id your tools can read the content by again, for example the rest of a truncated page. Optional. |
| `media_type` | The content's media type. Default `text/markdown`. |

Attachments are sent with the message, ahead of its text, and kept with it in the session, so later turns still see
what the question was about.

## How long the agent thinks

An application can let the person pick how long the agent thinks before it
answers. The levels are `ReasoningLevel`: `AUTO`, `OFF`, `LOW`, `MEDIUM` and `HIGH`. `OFF` goes on the wire as `none`.
The pick is kept per person and per agent on the device, in `preferences/reasoning.json` under the signed-in user's own folder
(see [Data on the device](data-on-device.md)), and a change applies from the next message. The Python SDK has no chat panel and so no "thinking" pill: your application draws the choice.

In code:

```python
agent.reasoning_choices.levels   # the levels the agent offers, in menu order
agent.reasoning_choices.max      # the most the server allows, or None
agent.reasoning                  # the level new messages think at
await agent.set_reasoning(ReasoningLevel.LOW)  # keeps the pick; None forgets it; a level the agent does not offer is ignored
session.reasoning = ReasoningLevel.HIGH        # this chat only, from the next message; a level above the maximum sends the maximum
```

`ReasoningLevel` comes from `fadenstack.agents`.

### The server's maximum

The server can only set a maximum, in the agent version's `ui`:

```json
{ "reasoning": { "max": "low" } }
```

`max` is optional and is one of the gateway's names: `none`, `minimal`, `low`, `medium`, `high`, `xhigh` or `max`.
Anything else is ignored, and the agent offers every level.

- An application should hide the levels above the maximum. Off is always offered.
- `minimal` lies between none and low. The SDK has no level there, so `minimal` caps at `none`: the agent offers Auto
  and Off.
- `max` is the top of the gateway's scale. It sets no cap.
- With a maximum, Auto means the maximum, and it is sent. Without one, Auto sends no field.
- A pick above a later, lower maximum shows and sends the maximum. The profile is read again at the start of a session
  once it is a minute old, so a maximum an administrator lowers reaches the next message.
- The order is: the person's pick, then `use_reasoning`, then Auto, each lowered to the maximum.

`use_reasoning` goes out as the app set it, so `XHIGH` stays `xhigh`, unless the maximum is lower. `max` is not a value for `use_reasoning`; it only names a server maximum.

A server can also set `"offered": false` in `ui.reasoning`, for a model that has no switch for thinking. The agent then offers no level at all.

The turn's start entry in the session records `reasoning_effort`: the effort the request carried, or `auto` when it
carried none.

## Logging

`use_logging(logger)` gives the agent a place to write what it does. A `FadenstackLogger` has one method,
`log(event: LogEvent)`:

```python
from fadenstack.client import console_logger
from fadenstack.client.logging import LogLevel

agent = (
    FadenstackAgent.create_builder()
    .use_client(client)
    .use_logging(console_logger(LogLevel.INFORMATION))  # or any object with a log(event) method
    .build()
)
```

A `LogEvent` has a `category`, an `event_id`, an `event_name`, a `level` (`DEBUG`, `INFORMATION`, `WARNING` or `ERROR`),
the `message` with its fields put in, the `fields` as a mapping, and the `scope` (`ConversationId`, `TurnId`) of a
turn's entries. The ids, names and field names are the .NET SDK's, so one dashboard reads both. `console_logger(minimum, sink)` writes them to
standard error by default, for development. A logger that raises never fails a turn or a request. The default is no logging. To
write to a file, see [A log on the device](#a-log-on-the-device).

**Logs hold no content.** The SDK writes names, ids, counts, durations and outcomes. It does not write a prompt, an
answer, reasoning, attachment text, tool arguments or results, a token or a secret, or who the user is. A field is a
string, a number, a boolean or `None`: a structure is cut to its type name, and text is cut at 200 characters. The name of
a tool the model made up is logged as `(unknown)`.

The client gets the logger too, unless it has one: `use_logging` reaches a client made elsewhere. A client made with
`for_agent` or `FadenstackClient(...)` can take a `logger` option of its own.

| Category | Id | Event | Level |
|---|---|---|---|
| `Fadenstack.Client` | 1000, 1001 | `Request`, `RequestFailed` | information, warning |
| | 1010-1013 | `TokenRefreshed`, `TokenRefreshFailed`, `SignedOut`, `SignOutRevokeFailed` | information, warning |
| | 1020 | `EventSkipped` | warning |
| | 1030-1033 | `PairingStarted`, `PairingSlowedDown`, `PairingRetrying`, `PairingEnded` | information, warning |
| `Fadenstack.Agents` | 2000-2003 | `ProfileLoaded`, `ToolsSettled`, `ToolDropped`, `BypassMode` | information, warning |
| | 2004-2008 | `DataAdopted`, `DataAdoptionFailed`, `DataExported`, `DataDeleted`, `DataDeletionFailed` | information, warning |
| | 2009 | `ProfileRereadFailed` | warning |
| | 2010-2012 | `TurnStarted`, `TurnEnded`, `ModelRequest` | information, debug |
| | 2013, 2014 | `ToolsRefreshed`, `ToolsRefreshFailed` | information, warning |
| | 2020, 2021 | `ToolCall`, `Approval` | information |
| | 2030 | `Notice` | information |
| | 2040 | `TranscriptsNotKept` | warning |
| | 2053 | `ApprovalAnswerRetried` | warning |

The agent has more events than these, up to 2099, for example for the audit file, the off-switch and a request that was made smaller. The agent's events are the `AgentLog` entries of `fadenstack.agents`; the client's are `ClientLog` in
`fadenstack.client`.

## A log on the device

A desktop program has a folder for logs. `FileLog` keeps the SDK's own log entries there, in rolling files in the signed-in person's own account, so a person or a support desk can read what the SDK did when something went wrong:

```python
from datetime import timedelta

from fadenstack.agents import FileLog

log = FileLog("my-app", max_age=timedelta(days=7))
builder = FadenstackAgent.create_builder().use_client(client).use_browser_log(log)
agent = builder.build()
# later, for a support page:
entries = await builder.browser_log.entries()  # StoredLogEntry objects: at, level, category, event_id, message
```

`use_browser_log` has the TypeScript name, but it takes a `FileLog` that you make yourself.

- **Where.** The log root: `%LOCALAPPDATA%\Fadenstack\logs` on Windows, `~/Library/Logs/Fadenstack` on macOS, and `$XDG_STATE_HOME/Fadenstack/logs` on Linux (`~/.local/state` unless you set it). The files are `<app>-<yyyyMMdd>.log`, and the same files a .NET app of that user writes. A `folder` you pass must be the log root or a folder below it.
- **Bounded.** A file is closed and numbered once it would pass `max_file_bytes` (5 MB). Files older than `max_age` (14 days) go, and so do the oldest ones beyond `max_total_bytes` (50 MB). `min_level` (default `INFORMATION`) leaves out the lower levels.
- **Content-free.** An entry is a line with the time, the level, the category, the event id and the message. Nothing else: the SDK's events hold names, ids, counts, durations and outcomes, never a prompt, an answer, an argument or a result, and the log adds nothing to them. Content logging does not write to it. The event's name, fields and scope are not in the file, unlike the TypeScript SDK's database.
- **Cheap and safe.** Entries are queued and written by a thread of their own. When the queue (`queue_capacity`, 4096) is full, an entry is dropped and counted (`dropped`); the log never blocks or fails a turn or a request. On macOS and Linux a file has mode 0600 and the folder 0700; a file that cannot be made owner-only is not written.
- **Beside your own logger.** The log is the agent's and the client's logger. A logger set with `use_logging` gets every entry too.
- **Removal.** "Remove my data" deletes this app's files. Only this app's files are touched: other apps share the folder.

`FileLog` has `entries()`, `clear()` and `flush()` (all three are `async`), `close()` and `dropped`. `close()` writes what is queued, and so does leaving a `with` block. `mask_user_paths(text)`, from `fadenstack.agents.file_log`, hides the user's name in a path, for a text that a person copies out of the app to send to someone.

## What the agent reports

With event reporting on, the agent tells the server what happened on the device: tool runs, approval decisions and
session counts. A report holds names, durations, outcomes and counts, never arguments, results or messages. Reports go
out after each turn. A report that fails is dropped and never fails the turn; `agent.last_report_error` holds the
last failure. Each approval is reported with what let the call through (`scope`: `once`, `chat`, `always` or
`grant`, which a grant for a time, a stretch of work or Bypass is), also when nobody was asked.

| Method | What it does |
|---|---|
| `await session.close()` | Reports the session's counts and sends what is waiting. |
| `await agent.flush()` | Sends what is waiting. |
| `await agent.dispose()` | Sends what is waiting and disposes the tool sources. |

See [Sessions](../../concepts/sessions.md) for what the server keeps.
