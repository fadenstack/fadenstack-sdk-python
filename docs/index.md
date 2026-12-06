# Python SDK

Build agents that run on a device: a script, a service or a desktop program. They are governed by a Fadenstack server, or run on the person's own AI server in [standalone mode](standalone.md).

!!! note "Server version"
    This version of the SDK (0.3.2rc1) is built against Fadenstack server 0.7.1 and 0.7.2; from 0.7.2 the profile carries the model's window, which [the history budget](sessions.md#what-a-request-carries) then follows. The TypeScript SDK states that agents need a server 0.4.2 or later; the Python SDK does not check the version itself.
    Where a server lacks a route that a newer feature uses, the SDK says so where it can:
    `list_server_tools()` answers `None`, signing in by pairing raises a `FadenstackPairingUnsupportedError`, and an agent built
    with `require_host_tool_policy_checks()` refuses to start.

## What the SDK does

The SDK runs the agent loop on the device. It sends the conversation to the server, runs the tools your application
provides, asks the user before a tool changes something, and keeps the conversation on the device.

The server owns the parts that should not live in your application: the agent's instructions, its model and its
knowledge. It also handles personal data (PII), rate limits and the audit record.

You register an agent on the server first, and your application then signs in to it on behalf of a user. See
[Agents](../../concepts/agents.md) for what the server keeps about an agent, and
[Your first agent](../../get-started/first-agent.md) to register one.

The Python SDK is a port of the [TypeScript SDK](../typescript/index.md), with the behaviour of the [.NET SDK](../dotnet/index.md) on a device: the same files under the person's data folder, the same sign-in store and the same machine policy file.

## Packages

All packages ship in one distribution, `fadenstack-sdk`. You import it as `fadenstack`.

| Package | What it is | .NET |
|---|---|---|
| `fadenstack.client` | The server connection: the gateway's chat completions (streamed, with the gateway's events), agent sign-in, the agent resource (profile, event reports, approvals), tool classes and modes, typed errors | `Fadenstack.Client` |
| `fadenstack.agents` | The agent: the builder, the tool loop, tool classes and modes, approvals, sessions on the device, outcomes, stages and modules | `Fadenstack.Agents` |
| `fadenstack.secrets` | Where the SDK keeps secrets on the device: the Windows data protection API, the macOS Keychain, the Linux Secret Service, or owner-only files | `Fadenstack.Secrets` |
| `fadenstack.testing` | A fake Fadenstack server for tests and demos | — |
| `fadenstack.provenance` | Marks content the agent's tools place as made with AI: markers for the hosts, signed records and placement reports | `Fadenstack.Provenance` |
| `fadenstack.skills` | Agent Skills on the device: `load_skill` and `read_skill_resource`, the person's own skills in files, the `faden.yaml` pre-selection | `Fadenstack.Skills` |
| `fadenstack.mcp` | Local MCP servers: the person's servers in files, the hint rule, import and the policy | `Fadenstack.Mcp` |
| `fadenstack.maf` | An adapter for the Microsoft Agent Framework | `Fadenstack.Maf` |

The Python SDK has no UI packages yet: no chat panel, no view models and no connection wizard. The [parity table](parity.md) lists the features of the SDKs side by side.

The packages follow the [.NET SDK](../dotnet/index.md): the same concepts, the same tool classes and modes, and the
same transcript format for sessions. [Libraries](libraries.md) says what each package is for.

## Runtimes

- Python 3.11 or later, on Windows, macOS and Linux.

The SDK is asynchronous: it uses `asyncio`, with `async` and `await`. Its types are annotated and ship with a `py.typed` marker. Options are keyword-only and use snake_case names. A duration is a `datetime.timedelta`. A bad value raises `ValueError`, a value of the wrong kind raises `TypeError`.

The client talks to a server over HTTPS. It refuses an `http://` address unless you set `allow_insecure_http`, which is
meant for a development server on your own machine. Sign-in, `login_with_password`, `list_models` and `create_agent`
send a password or a token: they refuse `http://` to another machine unless you set `allow_insecure_http` for them
too, and allow it to this machine (`localhost`, `127.0.0.0/8`, `::1`).

A task that is cancelled stops its work. The SDK has no `signal` parameter: cancel the task and `asyncio.CancelledError` reaches the code that waits. `is_cancelled_error` tells it apart from other errors.

## Dependencies

| Package | Depends on |
|---|---|
| `fadenstack.client` | `httpx2` and `pydantic` |
| `fadenstack.agents` | `fadenstack.client` and `fadenstack.secrets` |
| `fadenstack.secrets` | `cryptography`, and `secretstorage` on Linux |
| `fadenstack.testing` | `fadenstack.client`, and `fadenstack.agents` for its tool helpers |
| `fadenstack.provenance` | `fadenstack.agents`, `fadenstack.client`, and `cryptography` (a core dependency) |
| `fadenstack.skills` | `fadenstack.agents`, `fadenstack.client` |
| `fadenstack.mcp` | `fadenstack.agents`, `fadenstack.client`, and the `mcp` extra (`mcp`) |
| `fadenstack.maf` | `fadenstack.agents`, and the `maf` extra (`agent-framework-core`) |

The extras are `mcp`, `provenance`, `maf` and `testing`. Only `mcp` and `maf` add packages; `provenance` and `testing` add nothing.

## Install

Version 0.3.2rc1 is on PyPI as a pre-release. Install it by its version, with the extras you need:

```bash
pip install "fadenstack-sdk[mcp]==0.3.2rc1"
# or, in a uv project
uv add "fadenstack-sdk[mcp]==0.3.2rc1"
```

### From source

To try the SDK, get the repository and add it to your project. You need Python 3.11 or later and git:

```bash
git clone https://github.com/fadenstack/fadenstack-sdk-python.git
cd fadenstack-sdk-python
```

Then add it to your project, in one of two ways.

=== "Installed copy"

    Install the folder. Your project gets its own copy.

    ```bash
    # in your project
    pip install "../fadenstack-sdk-python[mcp]"
    ```

    Leave out `[mcp]` if you do not need local MCP servers. Name the other extras the same way, for example `[mcp,provenance]`.

=== "Editable"

    Install the folder in editable mode, so your project picks up changes in the SDK without installing again.

    ```bash
    # in your project
    pip install -e ../fadenstack-sdk-python
    ```

    To work on the SDK itself, run `uv sync` in `fadenstack-sdk-python`.

## A complete example

This script signs in to the agent `my-assistant`, gives it one tool, and prints the answer as it streams. It
reads the user's e-mail and password from the environment.

```python
import asyncio
import contextlib
import os

from fadenstack.agents import FadenstackAgent, define_tool
from fadenstack.agents.events import TextDelta, TurnCompleted
from fadenstack.client import FadenstackClient, JsonSchema, ToolClass, login_with_password

SERVER_URL = "https://ai.example.internal"

# A host tool: something your application can do for the agent.
read_ticket = define_tool(
    name="read_ticket",
    description="Reads a support ticket by its id.",
    tool_class=ToolClass.READ,
    parameters=JsonSchema(
        type="object",
        properties={"id": {"type": "string", "description": "The ticket id, e.g. T-1042."}},
        required=["id"],
    ),
    run=lambda args, context: f"Ticket {args['id']}: the printer on floor 2 jams on A3 paper.",
)


async def main() -> None:
    # A client for one agent. Here the sign-in is kept in memory, for as long as the process runs.
    client, tokens = FadenstackClient.for_agent(server_url=SERVER_URL, agent="my-assistant")
    if not await tokens.is_signed_in():
        login = await login_with_password(
            api_url=SERVER_URL,
            email=os.environ.get("FADEN_EMAIL", ""),
            password=os.environ.get("FADEN_PASSWORD", ""),
        )
        await tokens.sign_in(login, "Ticket script")

    agent = FadenstackAgent.create_builder().use_client(client).add_tools(read_ticket).build()

    session = await agent.start_session()
    async with contextlib.aclosing(session.stream("What is ticket T-1042 about?")) as events:
        async for event in events:
            if isinstance(event, TextDelta):
                print(event.text, end="", flush=True)
            elif isinstance(event, TurnCompleted):
                print(f"\n({event.result.outcome})")


asyncio.run(main())
```

`read_ticket` only reads, so it runs without asking. A tool that changes something asks first, and without an
approval handler the SDK declines it. See [Tools and approvals](tools.md).

## Where next

- [Build an agent](agent.md): the client, signing in, the builder, sessions and streaming.
- [Tools and approvals](tools.md): host tools, tool classes, tool modes and approvals.
- [Approvals](approvals.md): the levels, standing approvals, the never-skip list, restarts and reasons.
- [Host commands and central policy](host-commands.md): host tools the person starts, and the fresh policy check
  around every host tool call.
- [Outcomes and errors](outcomes.md): how a turn ends, and what is raised.
- [Sessions on the device](sessions.md): where conversations are kept, and for how long.
- [Data on the device](data-on-device.md): every file the SDK writes, how long it keeps it, and what the server
  keeps.
- [Connecting an agent](connecting.md): to a server or the person's own AI, and the machine policy.
- [Standalone mode](standalone.md): the person's own AI server, with no Fadenstack server.
- [The machine policy](machine-policy.md): the file IT puts on a device, and its keys.
- [Stop everything](stop-everything.md): one call that ends running turns, grants and chat approvals, and the off-switch.
- [Server grants](server-grants.md): a grant for a time, a stretch of work, and Bypass.
- [Skills](skills.md): skills on the device and the rules that pick them.
- [Testing without a server](testing.md): the fake server in `fadenstack.testing`.
- [Plain chat completions](plain-api.md): the gateway's chat without an agent.
- [Extending](extending.md): modules, stages, tool sources and tool services.
- [Local MCP servers](local-mcp.md): the person's own MCP servers.
- [Libraries](libraries.md): what each package is for.
- [Parity](parity.md): each feature, by its name in the SDKs.
