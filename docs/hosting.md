# Hosting

This page covers where an application runs the SDK, a script, a service or a desktop program, and what differs between them. The .NET SDK's page of this name covers registering an agent with the standard host and its service container; the Python SDK has no container, so this page covers the places the code runs instead.

The SDK is asynchronous and uses `asyncio`. It runs on Python 3.11 or later, on Windows, macOS and Linux. It uses `httpx2` for HTTP and, for local MCP servers, the `mcp` package. It needs no browser and no web server.

## What is the same everywhere

- You build the agent the same way: a `FadenstackClient`, a builder, tools, an approval handler. See [Build an agent](agent.md).
- The client never sends cookies, so another sign-in on the same machine never acts in place of your application's.
- The client refuses an `http://` address unless you set `allow_insecure_http`.
- Event reporting, the policy checks and the transcript format are the same.

## What differs

| | Script | Service | Desktop program |
|---|---|---|---|
| Sessions and "Allow always" | Files in the signed-in person's folder. Sessions are encrypted; where they cannot be encrypted they stay in memory only, with one warning (event 2040). "Allow always" is a sealed file, owner-only where nothing encrypts it | The same, in the folder of the operating system account the process runs as. Pass your own stores to keep them elsewhere | The same as a script |
| The sign-in | Memory by default; pass a `FileTokenStore` to keep it | Memory by default; a store of your own, or `FileTokenStore`, keeps it | `FileTokenStore`, so a Python app and a .NET app of the same user share the sign-in |
| Preferences | Yours to keep: the Python SDK has no chat panel, so no preferences file of its own for one | The same | The same |
| Opening the second sign-in or the pairing page | `browser_step_up()` opens the system browser; give your own handler on a machine with none | Give your own handler | `browser_step_up()`, or your own handler |
| Logging | Your logger, or `console_logger` | Your logger; `FileLog` for rolling files | `FileLog`, in the log folder of the person's account |

### A script

Create the client with `FadenstackClient.for_agent`, build the agent, and run a turn. The default stores are the signed-in person's own files under the data folder, so two people who use one operating system account never see each other's chats. See [Sessions on the device](sessions.md#where-sessions-live) for what that protects, and [Data on the device](data-on-device.md) for every file. The default token store keeps the sign-in in memory, so the person signs in again on the next run; pass a `TokenStore` to keep it longer. A script that never prompts passes an approval handler of its own, or the SDK declines every call that needs one.

On macOS and Linux the SDK encrypts its files only after `use_os_key_store` (see [Encryption](sessions.md#encryption)); on a machine without a key store it keeps the transcript in memory.

### A service

A long-running process creates the agent where it starts and passes it to what needs it. The data folder is that of the account the process runs as, so a service that serves several people with one account must not rely on the default folders to tell them apart: pass `use_session_store`, `use_approval_store` and, to encrypt them, `use_secret_protector` over your own store. Because the stores are the host's, `delete_my_data` reports `host_stores_left` and leaves them to you.

The sign-in is kept in memory unless you pass a `TokenStore`. `FileTokenStore` keeps a file that only the user can read; a service with its own secret store implements the three methods of `TokenStore` over it.

`fadenstack.testing` runs a fake server in the same process, and its server can be served over HTTP on `127.0.0.1` for a process that needs a URL. See [Testing without a server](testing.md#serve-it-over-http).

Cancel a turn by cancelling its task; the SDK has no `signal` parameter. Close the client with `await client.aclose()` when the process ends.

### A desktop program

A desktop program has a person at the keyboard and a folder for logs. Use `FileTokenStore` for the sign-in, `FileLog` for the SDK's log entries (see [A log on the device](agent.md#a-log-on-the-device)), and `browser_step_up()` for the second sign-in that Bypass needs. See [Server-held grants and Bypass](server-grants.md#bypass). A program that cannot ask for a password signs in by pairing: see [Sign in by pairing](agent.md#sign-in-by-pairing).

The Python SDK has no chat panel to put in the program's window. A desktop program draws its own, from the events of a turn: see [The chat panel](chat-panel.md).

## What the Python SDK does not have

- **No dependency injection.** There is no `AddFadenstackAgent`. Create the agent where your application starts and pass it to what needs it.
- **No chat panel.** See [The chat panel](chat-panel.md).
- **No built-in grant place resolver.** A host that uses server-held grants for a stretch of work supplies its own; see [Server-held grants and Bypass](server-grants.md).
