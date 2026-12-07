# Local MCP servers

This page covers how an agent uses the person's own MCP servers with `fadenstack.mcp`:
- adding them, programs included;
- where they may be reached;
- when they are attached;
- the class of their tools;
- how a program starts, and how it is pinned;
- importing, and scanning for, servers;
- the Tools view.

The TypeScript SDK has the same module for servers over HTTP, `@fadenstack/mcp` ([TypeScript: Local MCP servers](../typescript/local-mcp.md)). The .NET SDK has the same module with programs, `Fadenstack.Mcp` ([.NET: Local MCP servers](../dotnet/local-mcp.md)). The Python module follows .NET where a device can start a program, and it keeps the .NET SDK's file, so a Python app and a .NET app of one operating-system user share one list.

## Servers over HTTP and programs

The module speaks to MCP servers in two ways:
- **Over HTTP** (Streamable HTTP; MCP 2026-07-28, falling back to 2025-11-25). The old SSE transport is not supported.
- **As a program** it starts, over standard input and output. The module starts the program itself, with no shell, under the rules in [How a program starts](#how-a-program-starts).

The module needs the optional extra `mcp` (`pip install "fadenstack-sdk[mcp]"`). Importing `fadenstack.mcp` without it raises an `ImportError`.

A server that the app brings itself (`McpAppServer`) is an address, never a program. A program is always one of the person's own, kept in their list.

## Add the module

```python
from fadenstack.agents import FadenstackAgent
from fadenstack.mcp import McpAppServer, mcp_module

mcp = mcp_module(
    servers=[McpAppServer(label="Docs", url="https://mcp.example.com/mcp")],  # the app's own, always on, never stored
)
agent = FadenstackAgent.create_builder().use_client(client).use(mcp).build()
```

`mcp_module` takes keyword-only options:

| Option | Meaning |
|---|---|
| `servers` | The app's own servers, `McpAppServer(label, url, headers, trusted, call_timeout)`. They are always on and never stored. |
| `store` | The person's list: a `McpServerStore` (`FileMcpServerStore`, `MemoryMcpServerStore`), `False` for none, or `None` for the default (below). |
| `protector` | The `SecretProtector` that seals the default file. The SDK's own by default. |
| `policy` | The `LocalMcpPolicy` that decides which servers may be attached (`CORE_LOCAL_MCP_POLICY` by default; see [When servers are attached](#when-servers-are-attached)). Replace it only to make the decision stricter. |
| `trusted_servers` | Governed mode: the labels the administrator marked trusted. Standalone: ignored. |
| `prefix_tool_names` | Names tools `label_tool`, for servers whose tool names clash. Off by default. |
| `connect_timeout` | How long a server gets to answer and list its tools (a `timedelta`; 30 seconds by default). |
| `call_timeout` | The longest one call may take when the server's entry does not say (120 seconds by default, at most 600). |
| `transport` | The `httpx2.AsyncBaseTransport` the connections use. For tests and for a host with its own. |
| `resolve` | How a host name is turned into addresses, for the plain-http rules. |
| `logger` | Where the module logs: labels, kinds and counts only. |

**The person's own servers** live in the .NET SDK's file, `users/<id>/mcp/servers.dat`, one list per signed-in person (standalone: `users/standalone/mcp`). The file is sealed whole with the SDK's `SecretProtector`; header and environment values are never written in the clear. Where the protector does not encrypt (macOS and Linux, until the host turns on the operating system's key store), the list lives in memory only. `delete_my_data` removes the list with the person's other data, and [Data on the device](data-on-device.md) lists the file with the SDK's others.

**One list in several apps.** Every app of one operating-system user reads and writes the same file. Each change reads the file again first, under a lock on `servers.dat.lock` beside it, and is made to the list as it then is, so no app's change is lost to another's save. The module follows the file: a server added elsewhere joins at the next turn.

The person's list (`McpModule`):

| Member | Meaning |
|---|---|
| `await servers()` | The servers as kept. |
| `await add(label, url, ...)` | Adds or replaces a server over HTTP. `check_server` raises `McpConfigError` for one that breaks a rule. The server starts off unless you pass `enabled=True`. |
| `await add_program(label, command, ...)` | Adds or replaces a server that starts a program: `arguments`, `working_folder`, `environment`. It is checked as `validate` checks it (the label and timeout, then `validate_program`), pinned when saved, and starts off. Nothing is started here. |
| `await remove(label)` | Removes a server. |
| `await set_enabled(label, on)` | Switches a server on or off. Switching it on is the person's review: an imported server arrives off. |
| `await set_trusted(label, trusted)` | The person's word that the server's hints are true (see below). |
| `await set_tool_class(label, tool, raised)` | The person raises one tool to `RaisedClass.READ` or `WRITE`, or takes the raise back (`None`). |
| `await set_plain_http_in_lan(label, on, warning_version)` | The switch "Allow plain http on the local network" (see below). |
| `await confirm_new_program(label)` | "Use the new program" (see [The program is pinned](#the-program-is-pinned)). |
| `await restart(label)` | Drops the connection to a server; it is made again at the next turn. |
| `await import_config(text)` | Reads a pasted configuration (see below). |
| `await test_server(server, context)` | Connects to a server for a moment, under the same rules, and says what it found. A program whose pin differs is not started. |
| `statuses`, `status_of(label)` | What runs, what failed and what was refused, with the reason (`McpServerStatus`). |
| `on_changed(listener)`, `on_status_changed(listener)`, `on_program_checked(listener)` | Each returns a function that stops the listener. |
| `await dispose()` | Closes the connections and stops the programs. |

The person's list reaches the agent at the start of its next turn.

## Where a server may be reached

- **https** goes anywhere.
- **Plain http to this computer** (`localhost`, 127.0.0.0/8, `::1`) is fine. A header value goes over plain http only to `localhost`, `127.0.0.1` or `::1` exactly, as for an endpoint's key ([Standalone mode](standalone.md#the-endpoint)).
- **Plain http to the local network** goes only when all of these hold:
  - the server's switch "Allow plain http on the local network" is on;
  - the agent's profile says `local_mcp.plain_http: allow` (absent or anything else is deny, and developer mode does not override it);
  - this computer's policy does not say `plainHttp: forbidden`;
  - the server is sent no header value.
- **Anything else** is refused before anything is sent.

A name is resolved, as in the .NET SDK, and every address it stands for must be on the local network: an RFC 1918, link-local or fc00::/7 address. A name that does not resolve within the connect timeout counts as one outside it. The connection is then made by name, so a name that changes its answer between the check and the connect is not caught; the .NET SDK holds the connection to the checked address. Use https for any server you do not control.

**A refusal** is in the server's status: `McpServerState.NOT_ALLOWED`, with `plain_http` set to one of these:
- `McpPlainHttpRefusal.NO_OPT_IN`: the switch is off;
- `NOT_LOCAL`: the host is not on the local network;
- `SECRET`: a header value;
- `NOT_ALLOWED`: the profile or the policy, shown as "Plain http is not allowed here".

It is not retried. The rule is checked again at every turn, so a connection it no longer allows stops at the next turn.

**`check_server`** keeps a plain-http server on the local network with the switch off, to wait for it. It refuses one with a header value (`McpConfigError.problem` is `McpConfigProblem.PLAIN_HTTP_WITH_HEADERS`) or one outside the local network (`PLAIN_HTTP_NOT_LOCAL`).

### The switch

`set_plain_http_in_lan(label, True, warning_version)` needs the version of the warning the person confirmed just before. Without one it raises `McpConfigError`. The app shows the warning, and the Tools view you build does it for you. Turning it off needs no warning.

Every change goes into the device's audit log, which never leaves the device. It is kept with the person's servers (`audit.jsonl` beside the list, rotated at 1 MiB with three older files kept; `await store.audit()` gives the newest 500; deleted with their data). Each line holds:
- the event `local_mcp.plain_http`;
- the time;
- the server's origin only (no path, query or token);
- on or off;
- the warning's version;
- the person.

In governed mode the change goes to the server as `local_mcp.plain_http {source, state}`. That happens only where the profile's `features` list `client_events.local_mcp_plain_http` (`PLAIN_HTTP_EVENT_FEATURE`), because an older core refuses a batch with a type it does not know. Standalone sends nothing.

## When servers are attached

A server is attached at the start of a turn when its policy allows it (`CORE_LOCAL_MCP_POLICY` by default):
- **Governed:** the agent's `local_mcp.mode` is `allow`, or the person has developer mode.
- **Standalone:** the person's setting (`LocalProfileOptions.local_mcp`, off by default), under this computer's policy. The policy's `mcp` key forbids local MCP servers, or lists the sources allowed. A source is the server's address or origin, or for a program the file that will start, its file name, or its file name without an extension. It is never the label, which is the person's own word ([Machine policy](machine-policy.md)).

A server that cannot be reached, or does not list its tools within the connect timeout, is skipped. The agent runs without it. A server that is off is not contacted and not started.

A program that stops is started again, at most three times (`MAX_RECONNECTS`), after a wait of one second (`reconnect_delay`). One that stayed up for five minutes starts counting from zero again. The agent asks the module again at the start of the next turn, so a changed list reaches the model then, not in the middle of a turn.

## The class of a tool

- **An MCP tool arrives unclassified, so it asks** every time in `ask` and `auto`; it is hidden in `read_only` and `off`.
- **A `destructiveHint` from any server makes the tool destructive,** and nothing lowers that.
- **A `readOnlyHint` counts only from a trusted server.**
  - Standalone: the person marks it (`set_trusted`).
  - Governed: the administrator's list (`trusted_servers`) decides, and the person's mark means nothing.
- **The person may raise a single tool** to read or write (`set_tool_class`), never below a destructive hint.

`tool_class_for(hints, trusted=..., raised=...)` is the rule as a function. In governed mode the agent's contract then makes the class of a tool it lists stricter; a tool it does not list keeps its own class, as the server, with local MCP allowed, holds back no tool for the contract and treats such a tool as unclassified.

## Tools on request

While a server is attached, the model gets one tool, `find_tool`, whose description lists the servers. A search switches the best matches on for the rest of that conversation. Results are fenced as untrusted data (`fence_mcp_result`). A tool of a server under one of the names the SDK keeps (`find_tool`, `load_skill`, `read_skill_resource`, `run_skill_script`, `web_search`, `read_result`; see [Tools](tools.md#names-the-sdk-keeps)) is left out, and so is the second of two tools with one name. A host tool wins over a server's tool of the same name. [Local tools](local-tools.md) describes tools on request.

## How a program starts

A program is started as one resolved file, with its arguments as a list. No shell reads them, except for a batch file on Windows, as below.

1. **The command is resolved once**, before the start, to an absolute file. A command with a folder in it is that file (a relative one from the working folder, else from the app's). Any other is looked for in the folders of the entry's `PATH` (or this process's) and, on Windows, with the extensions of `PATHEXT`. A bare name is never looked up in the working folder, so a `node.cmd` planted there does not run. A command that is not found is not started.
2. **The policy and the pin judge that file.** The machine policy's `mcp` list matches the resolved file's full path or file name (see [Machine policy](machine-policy.md)). The pin hashes the same file, from the same resolution as the start.
3. **Windows `.exe` and `.com`:** started directly, with no `cmd.exe`. The arguments are quoted by the Windows rules, so `&`, `|`, `%` and the like are only text there.
4. **Windows `.cmd` and `.bat`:** Windows runs these only through `cmd.exe`. The SDK does not start the server when an argument holds one of `& | < > ^ % ! " ( )` or a control character such as a line break. It does not start it either when the file's own path holds one of `% ! "`, a control character, or one of `& | < > ^ ( )` in a path without a space or a tab (a quoted path is safe from those). The status is `NOT_ALLOWED` with `start_refusal` set to `McpStartRefusal.SHELL_CHARACTER`, and nothing ran. The message and the log name no argument. This is not the policy: an app with its own Tools page checks `start_refusal` first, so it does not say the organisation has not allowed the server. To use such a value, point the entry at the program itself (`node.exe server.js ...`) instead of its `.cmd` wrapper. A command that names `cmd.exe` or a script shell itself is that shell's program: its arguments are its commands, and the policy sees `cmd`. Python starts the batch file as the file itself, so `cmd.exe` runs without `/d` (the .NET SDK adds it).
5. **Linux and macOS:** no shell is involved. The resolved absolute path starts with the arguments as a list.

The environment is the whole environment of this process, with the entry's variables set over it. For a batch file `NoDefaultCurrentDirectoryInExePath=1` is added, so `cmd.exe` looks for a bare command on the path only and not in the working folder. The program's standard error goes to the null device: it could hold secrets. Stopping a program closes its input, waits two seconds for it to end by itself, then ends the whole process tree: a Job Object on Windows, the process group on Linux and macOS. On Linux and macOS a process the program started and left running is ended also when the program ended by itself; a process that left the group on purpose (a daemon) is not.

## The program is pinned

A server that starts a program is pinned to the file the person added (`McpServerRecord.program_pin`, `McpProgramPin`: the full path, the SHA-256, and, when the first argument is a file such as `server.py` or `index.js`, that script's path and SHA-256 too, with the time it was pinned). The command is resolved the way the module starts it ([How a program starts](#how-a-program-starts)). The start hashes and runs that one resolution.

- **When it is pinned.** When the person adds a program, or saves a changed command, first argument or working folder (`add_program`, import and scan too). An edit that leaves the program alone keeps its pin.
- **Before every start,** the module hashes the files again (this includes the start after a crash). A different hash, another resolved path or a missing file means the server does not start. Its status is `McpServerState.PROGRAM_CHANGED` (`program_change` is `McpProgramChange.HASH`, `PATH` or `MISSING`) with the reason "The program of {label} changed since you added it.". It stays that way until the person acts, and the person's switch is not touched. A test (`test_server`) of a changed server starts nothing either.
- **The way out is the person's.** `confirm_new_program(label)` ("Use the new program") pins the file as it is now, and the server starts with it at the next turn. Or they remove the server.
- **The audit log** (`audit.jsonl` beside the list, as the plain-http switch) records `local_mcp.program_changed` (`hash`, `path` or `missing`), `local_mcp.program_confirmed` and `local_mcp.program_pinned`. The line names the server by its label and the kind of change, never a path, an argument or an environment value. `on_program_checked` tells your app too (`McpProgramEvent`).
- **Entries from before pins** (another app's, or one edited by hand) have no pin. They are pinned at their next successful start, once, and not switched off. That first start is trusted as it is.
- **A runner can only be checked as a runner.** `npx`, `uvx`, `node`, `python`, `docker` and the like are pinned (the runner, and a script among the arguments), but a package name (`npx @scope/server`) or an image is fetched by the runner and cannot be pinned: the SDK does not hash package caches. `only_runner_checked(entry)` says when that is so, for a Tools view to tell the person. A server whose command is a local file (`server.exe`, or `node` with `index.js`) is checked in full.
- **The machine policy** still names a program by its path or file name ([Machine policy](machine-policy.md)), and judges the resolved file. It cannot name a SHA-256. The pin is the person's own guard.
- **What the check cannot do.** It hashes the files just before the start. It cannot close the moment between that and the operating system starting the program, and it does not watch a program that already runs. It stops a program that changed on disk, not one that was built to change after it started.
- A server over HTTP has no program and no pin.

The manifest the agent sends at start carries, per enabled program server that has a pin, its label, the program's file name (never its folder) and the pinned SHA-256, in the `device` block ([What your app reports about the device](tools.md#what-your-app-reports-about-the-device)). An HTTP server is not listed there.

Stored entries are checked again before every start: a program that breaks the rules of `validate_program` is not started and shows `McpServerState.FAILED`, and an address is checked by `check_server` before any connection.

## Import a configuration

`import_config(text)` reads a pasted configuration:
- `mcpServers`, as Claude Desktop, Cursor and others write it;
- VS Code's `servers`, or the `mcp.servers` of its settings.

Text over 256 Ki characters is refused (`McpConfigError`), and only the first 100 servers are read. **Servers come in off and not reviewed.** A program comes in as the person's list holds it, with its command, arguments and environment as written, and nothing is started until the person switches it on. `import_config` saves each server at once, and the store then looks the program up and hashes it to pin it (a program it does not find stays unpinned until its first start); `McpImporter` and `parse_mcp_config` look nothing up. **Left out, each with its reason (`McpImportSkipKind`):**
- one on the old SSE transport (`SSE`);
- one on plain http beyond this computer (`PLAIN_HTTP`; the person adds it by hand and turns its switch on);
- one that breaks a rule, a program's command included (`INVALID`).

An import never sets the switch or the trust mark. A header value that is a placeholder (`${...}`) is left out, with a note. A label the list already has is left as it is (`existing`). `parse_mcp_config(text)` is the same reading without the list.

## Import other apps' files

`McpImporter` reads the server list of another app from its file into candidates for the person to tick. It reads Claude Desktop, VS Code, Cursor, Windsurf, Claude Code, Gemini CLI and LM Studio, and a `.mcp.json` the person picks (`McpImportSource`).

```python
from fadenstack.mcp import McpImporter, McpImportLocations, McpImportSource

importer = McpImporter(McpImportLocations.for_this_computer())
path = importer.find_file(McpImportSource.CURSOR)  # None when this computer has no such file
if path is not None:
    result = await importer.read(McpImportSource.CURSOR, path, taken=[])
    for candidate in result.servers:
        print(candidate.entry.label, candidate.notes)
```

Run only when the person asks. It reads the file and nothing else: it starts nothing, hashes nothing and looks nothing up. Every candidate arrives off and not reviewed. A server on another computer is left out (`McpSkipReason.NETWORK_SERVER`): those files often carry a token in the address, and such servers mostly need a sign-in the person does themselves. A file that is missing, not JSON or too large is a `problem` on the result, not an exception. The importer adds nothing to the list: your app adds the ticked ones with `add` and `add_program`.

## The scan

`McpScanner` looks for servers in other apps' settings and on this computer's ports. It runs only when the person asks, and only when your app calls `scan`.

```python
from fadenstack.mcp import McpScanner, McpScanOptions

scanner = McpScanner.for_this_computer()
result = await scanner.scan(McpScanOptions(other_apps=True, this_computer=True), current=await mcp.servers())
for finding in result.findings:
    print(finding.label, finding.found_in, finding.state)
```

What it does:
- **Other apps:** it reads each app's file with the importer (the list above, without the `.mcp.json` file).
- **This computer:** it takes the ports the operating system lists as listening on loopback or on every address (where it cannot list them, it tries a TCP connect to each port). By default it looks at ports 3000 to 3999 and 8000 to 8999 (`DEFAULT_PORTS`; `McpScanOptions.ports` names others, at most 2000 ports in all).
- **A handshake on each listening port.** Only a port that is listening gets one: an MCP handshake without credentials, tried at `/mcp`, `/mcp/` and `/sse` in that order until one answers (over Streamable HTTP, a POST; at `/sse`, the old transport's request). **Other local services on those ports see these requests.** A service that is not an MCP server gets a request it does not expect, and a service that acts on an unauthenticated POST acts on it. Scan only when the person has asked, and name narrower port ranges where you can.
- **Loopback only.** A request to any address that is not loopback is refused before it is sent. The scan follows no redirect and sends nothing off this computer.
- **It caps what a port answers.** The answer of one probe is cut off at 1 MiB, and a port that sends more is treated as no MCP server.
- **It never starts a program,** and never writes a secret's value into a finding's text or the log. Findings carry the names. The values travel only inside `McpFinding.entry`, whose `repr` prints none of them.

The scan keeps to time limits (`McpScanTimings`: 300 ms to connect, 2 seconds for one handshake, 30 seconds in all; a scan that runs out returns what it found, with `cut_short`). Cancelling the task that awaits `scan` is the person's Cancel. A finding is `NEW`, `ALREADY_ADDED`, `NETWORK_LATER`, `NEEDS_VALUE` or `NOT_UNDERSTOOD`. <!-- scrub: ok -->

## The Tools view

The Python SDK has no UI skin and no Tools page. It has the contract and an implementation for yours:

```python
from fadenstack.mcp import McpScanner, McpToolsCatalog, agent_tools_view

catalog = McpToolsCatalog(mcp, agent_tools_view(agent), scanner=McpScanner.for_this_computer())
```

`LocalToolsCatalog` (`fadenstack.agents`) is the contract your page reads and changes. `McpToolsCatalog` implements it over the module. The snapshot is kept up to date: `await catalog.refresh()` makes it current, and `on_changed` tells when it moved. Without a `scanner`, your page has no Scan to offer.

**One page, up to three tabs**, in this order, if you build it as the other SDKs do:
- "In this app": the tools the app itself gives the assistant (its own `host` tools, not MCP, server or SDK built-in tools), read only: name, class and a short description (`catalog.app_tools`);
- "On this computer" (the default): the person's servers. Add, import, scan and the policy chip belong to it;
- "On your server": the organisation's tools, read only. It exists in governed mode only (`catalog.governed`). Standalone, or while the connection is not known, there is no such tab and the cloud tools are not loaded.

**What the catalog gives for a server:**
- the policy;
- the person's servers, with status, on/off and "not reviewed";
- the details: the trust mark, each tool's class and the person's raise, the program check (and, for a program that changed, the reason and `confirm_new_program`), and the plain-http switch where `plain_http_permitted` is true;
- the draft of an entry, with secret values as names and "kept" marks only: a saved value is never given back;
- the paste import, `read_import_file` for another app's file, and `scan`.

**The switch** should show only where it applies and is allowed. Turning it on needs the version of your app's warning (any non-empty text, which the SDK records and does not check), and nothing changes until the person confirms. Each refusal has its own words in your language.

## What the server learns

In governed mode the server learns the switch's changes as above, and each attached server once per connection as `local_mcp.attached`: its label, its program's command as written in the entry, or its address without a user, password, query or fragment, and its tools' names, as the .NET SDK sends it. A program's arguments are never reported, because they can hold secrets. Standalone, nothing goes anywhere. A header or environment value is never reported or logged; the log has labels, kinds and counts only.

OWASP ASVS 5.0: V1 (injection, the start), V12 (secure communication), V13 (configuration and secrets), V15 (secure coding, the pin).
