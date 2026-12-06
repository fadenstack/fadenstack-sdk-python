# Samples

This page covers the samples in the SDK's repository: a console agent that talks to a server or to the person's own model, a script that runs on the person's own model, a script that checks an SDK setup against a server, and the same script run against the fake server. The repository has no chat panel, so the samples are consoles; [Build an agent](agent.md) has the code to start from.

The package is in development and not released, so run the samples from a checkout of the repository's root with Python 3.11 or later and [uv](https://docs.astral.sh/uv/), after `uv sync --all-extras`. Every command below is run from the repository's root.

Where the samples keep things: as in a real app, the SDK keeps its sign-in, sessions, approvals, the record of tool calls and the marking records in the person's own per-user data folder: `%LOCALAPPDATA%\Fadenstack` on Windows, `~/Library/Application Support/Fadenstack` on macOS, `$XDG_DATA_HOME/Fadenstack` (or `~/.local/share/Fadenstack`) on Linux. Standalone, the person's files are in its `users/standalone` folder. `console.py` and `standalone/main.py` write there. The checks keep out of it: `livecheck.py` keeps everything in memory and its folders in a temporary one, `livecheck_phases.py` keeps everything in its `--data` folder, and `standalone/main.py --demo` uses a temporary folder. An app does not do that.

## Console agent

`samples/console.py` is an agent in a console, in one file you can read from top to bottom. It is the Python counterpart of the .NET SDK's console sample. It has host tools of different classes (`read_page` reads, `add_comment` writes, `delete_page` is destructive, `stamp_page` has no class), and the session's tool mode decides what asks first.

With a server, the first run signs in by pairing: the sample prints a code, opens the server's console page and waits for you to approve it there. It never sees a password. Later runs find the sign-in again.

```bash
uv run python samples/console.py --server https://ai.example.internal --agent docs-assistant
```

On your own model, with no server and no account (see [standalone mode](standalone.md)):

```bash
uv run python samples/console.py --endpoint http://localhost:11434/v1 --model qwen3:14b --dialect ollama --check
```

| Option | Meaning |
|---|---|
| `--server`, `--agent` | The server and the agent's slug (or `FADEN_SERVER`, `FADEN_AGENT`). `--api` names the backend when it is not the server's own address. |
| `--allow-http` | Allows plain `http://` to another machine, for a development server only. |
| `--endpoint`, `--model` | Your own endpoint and its model (or `FADEN_ENDPOINT`, `FADEN_MODEL`). |
| `--dialect` | A preset's id (`ollama`, `lm-studio`, ...) or a dialect's name. |
| `--key-env` | On your own model: the name of the environment variable that holds the endpoint's key. A key never goes on the command line, and the sample never stores or prints one. |
| `--check` | On your own model: runs the endpoint check first and prints what it found. |
| `--definition`, `--instructions` | On your own model: another agent definition (a JSON file), and your own instructions after the definition's. |
| `--skills <folder>` | Loads your own skills (folders that hold a `SKILL.md`). `/skills` lists them. |
| `--mcp "label=command arg ..."` | Starts one local MCP server over stdio, where the agent's definition allows it. Its tools ask until you allow them. |
| `--session <id>` | Goes on with a session on this device. |

Content marking is on: on your own model, the records are signed on this device. The commands are `/mode off|read_only|ask|auto`, `/sessions`, `/skills`, `/copy` (marks the last answer as AI-generated and, when it was marked, prints the record's id, as a console has no clipboard), `/stop` (Stop everything), `/record` (checks the record of tool calls) and `/quit`. Anything else is sent to the agent. In ask mode `add_comment` asks first: `y` runs it once, `s` allows it for the session. Ctrl+C stops a running turn.

## Standalone script on your own model

`samples/standalone/` is a script that runs on your own model endpoint with [standalone mode](standalone.md), for a console instead of a browser. It is open source and meant to be read: `notes_agent.py` builds the agent, `main.py` is the console.

```bash
uv run python samples/standalone/main.py --preset ollama --model qwen3:14b --check
uv run python samples/standalone/main.py --demo
```

The person picks their endpoint with `--preset` (the SDK's `EndpointPreset` list) or `--endpoint`, then gets a chat with one harmless app tool, `save_note`, which saves a note into the script's own list and asks first. Before the chat the script says where the questions go (this computer, the local network or the internet), prints the endpoint check's findings if `--check` was given, and notes that the person is talking to an AI model. Plain `http://` works to this computer; to another machine on the network it needs `--allow-plain-http-in-lan`, and the script prints a warning about it. A key comes from the environment variable named by `--key-env` and nowhere else.

Content marking is on (the records are signed on the device). The commands are `/notes`, `/copy` (marks the last answer as AI-generated), `/stop` (Stop everything), `/export [file]` (what this app's agent keeps for the person on this device, as a ZIP file), `/forget` (removes it, after you confirm) and `/quit`.

`--demo` runs the whole thing once against the SDK's fake endpoint on this computer, with no model and no input: it asks the agent to save a note, allows it, copies the answer, exports the data and removes it. It uses a temporary folder and a throwaway signing key, so it leaves nothing behind.

## LiveCheck

`samples/livecheck.py` drives the SDK against a running server and reports, check by check, what works. It is the Python counterpart of the TypeScript SDK's `livecheck.mjs`; the counterpart of the .NET SDK's LiveCheck is [`livecheck_phases.py`](#livecheck-in-phases). Use it to check an SDK setup against your server. The server's address is always given on the command line (or in `FADEN_SERVER`); there is no default.

```bash
FADEN_USER_EMAIL=user@example.com FADEN_USER_PASSWORD=... \
  uv run python samples/livecheck.py --server https://ai.example.internal --agent browser-assistant
```

| Option | Meaning |
|---|---|
| `--server` | The Fadenstack server. Or set `FADEN_SERVER`. |
| `--agent` | The agent's slug. `browser-assistant` by default. |
| `--allow-http` | Allows plain `http://` to another machine, for a development server. The password and the tokens then cross the network readable. Plain `http://` to this machine (`localhost`, `127.0.0.1`, `::1`) is allowed without it. |
| `--pair` | Adds a sign-in by pairing: the script prints a code and waits for you to approve it in the server's console. |
| `--images-off` | Adds the check that image generation is off, as it is from core 0.7.1. Leave it out on an older core, where the check would ask the image model for a picture. |
| `--data-dir` | A folder for whatever the SDK may still keep. A temporary one by default. |

The user's e-mail and password come from the environment (`FADEN_USER_EMAIL`, `FADEN_USER_PASSWORD`), never from the command line; the script prints a usage line and ends with exit code 2 when the server or either of them is missing.

The agent must be granted to the user, and its host tool contract must list the two tools the script defines: `read_context` (class `read`) and `fill_field` (class `write`). These are the browser agent's tools.

The checks run in this order, each printed as `PASS` or `FAIL` with its time:

| Check | What it does |
|---|---|
| `signin` | Signs in with the password and exchanges the login token for the agent sign-in. |
| `pairing` | With `--pair`: signs in by pairing into a store of its own, and reads the profile with that sign-in. |
| `profile` | Starts the agent and reads its profile: name, version, model and the tools with their classes. |
| `images-off` | With `--images-off`: checks that the profile says no images, that the agent offers no picture tool and that the picture route refuses with status 403 and `images_disabled`. |
| `chat` | Asks for a short answer and expects text back. |
| `host-read` | Asks about a page that only `read_context` can read, and checks that the tool ran and the answer holds the value. |
| `ask-approve` | In `ask` mode, asks for `fill_field`, and checks that an approval was recorded and the tool ran. |
| `read-only-hides-writes` | In `read_only` mode, asks for `fill_field`, and checks that it did not run. |
| `refresh` | Invalidates the access token, checks that a new one is issued, and uses it. |
| `events` | Sends the agent's reports and checks that none failed (`agent.last_report_error`). |

At the end it prints how many checks passed and exits with code 1 if any failed, 0 if all passed. The script keeps its sessions, approvals and record of tool calls in memory and the sign-in in a `MemoryTokenStore`, so it leaves nothing on the machine, except the folder you name with `--data-dir`, which is kept. It approves every tool call itself, so run it against a test agent, not one with real data behind its tools.

## LiveCheck against the fake server

`samples/livecheck_fake.py` runs `livecheck.py` against a `FakeGateway` from [`fadenstack.testing`](testing.md), served over HTTP on this computer's loopback on a free port, with a scripted model. It proves the live check itself before you point it at a real server.

```bash
uv run python samples/livecheck_fake.py
```

The fake has one agent, `browser-assistant`, with the two tools' contract, and one user it creates itself. It approves the pairing in place of a person, and runs the live check with `--pair` and `--images-off`. It takes no options, needs nothing else to be checked out, and nothing leaves the computer.

## LiveCheck in phases

`samples/livecheck_phases.py` is the Python counterpart of the .NET SDK's LiveCheck: the same 32 checks under the same names, run in the order you give them. One run is a phase, and each phase is a process of its own. The steps on the server between phases are yours: publishing a version of the agent, granting it to the user, adding or clearing tool rules, revoking the grant. The phases share `--data`, which holds the sign-in, the sessions, the approvals and the record of tool calls, so a later phase finds what an earlier one left.

```bash
FADEN_USER_EMAIL=user@example.com FADEN_USER_PASSWORD=... \
  uv run python samples/livecheck_phases.py --server https://ai.example.internal --ca ca.crt --agent sdk-livecheck \
  --checks signin,profile,chat,host-read --phase base --data ./livecheck-data
```

| Option | Meaning |
|---|---|
| `--server` | The server. Or set `FADEN_SERVER`. |
| `--ca` | A PEM file with the one certificate authority to trust, for a server with a private one. Or set `FADEN_CA`. The SDK has no option of its own for this; the script passes an `httpx2` transport (`transport=`). |
| `--agent` | The agent's slug. Or set `FADEN_AGENT`. `sdk-livecheck` by default. |
| `--checks` | The checks, comma-separated, in order. `signin,profile,chat` by default. |
| `--phase` | The phase's name, in the output and in `results-<phase>.json`. `run` by default. |
| `--data` | The folder the phases share. A temporary one by default. The script writes nothing outside it. |
| `--mcp` | The command line of the local MCP server for the `local-mcp-*` and `held-arguments` checks. By default the time server under `uvx`, pinned to one version. |
| `--no-thinking` | Asks Qwen-style models to answer without thinking first. |
| `--expect-model` | The check `profile` also expects this model. |

The agent's host tool contract lists the three tools the script defines: `read_page` (read), `add_comment` (write) and `delete_page` (destructive). The names of the checks are in the script's docstring. Many need a step on the server first: `denied-before-grant` runs before the grant, `profile-v2` and `local-mcp-allowed` after a version that allows local MCP servers, `tool-rule-deny` and `gateway-approval` after tool rules, and `revoked` after the grant is revoked.

Each check prints `PASS` or `FAIL` with its time, and the phase ends with the count. The results also go to `<data>/results-<phase>.json`, and the exit code is the number of checks that failed. The script decides the approvals itself, so run it against a test agent and a test user, not one with real data behind its tools. The checks `signin` and `sessions` look for plain text in the stored files and expect Windows, where the SDK encrypts them; on macOS and Linux the files are readable by their owner only and not encrypted, and the two checks say so.
