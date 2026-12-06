# Samples

Open source (Apache-2.0): the SDK's showcase. The package is in development and not released, so run the samples from a
checkout of this repository, after `uv sync --all-extras`. Every command below is run from the repository's root.

| Sample | What it shows |
|---|---|
| `console.py` | An agent in a console, with a server or on your own model: a tool that asks before it writes, your own skills, a local MCP server, content marking, Stop everything and the record of tool calls. The Python counterpart of the .NET console sample. |
| `standalone/` | A script that runs on your own model, with no server and no account: choosing and checking the endpoint, a tool that asks before it writes, content marking, Stop everything and "Your data on this device". The counterpart of the TypeScript SDK's web-standalone page, for a console. |
| `livecheck.py` | Checks an SDK setup against a running Fadenstack server, check by check: sign-in (also by pairing), profile, chat, a host tool that reads, one that asks first, the read-only mode, renewing a token and reporting events. |
| `livecheck_fake.py` | Runs `livecheck.py` against the SDK's own fake server on this computer: proves the live check itself before you point it at a real server. |
| `livecheck_phases.py` | The .NET SDK's LiveCheck in Python: 32 named checks, run in phases with the steps on the server between them. |

Where the samples keep things: the SDK keeps its sign-in, sessions, approvals, the record of tool calls and the marking records in
the person's own per-user data folder, as a real app's does: `%LOCALAPPDATA%\Fadenstack` on Windows, `~/Library/Application
Support/Fadenstack` on macOS, `$XDG_DATA_HOME/Fadenstack` (or `~/.local/share/Fadenstack`) on Linux. `console.py` and
`standalone/main.py` write there, so they leave files you can delete with `/forget` (standalone) or by removing the folder. The
checks keep out of it: `livecheck.py` keeps everything in memory and its folders in a temporary one, `livecheck_phases.py` keeps
everything in its `--data` folder, and `standalone/main.py --demo`
uses a temporary folder.

## The console agent on your own model

No server and no account: the agent talks to a model on your computer. A key never goes on the command line; name the environment
variable that holds it with `--key-env`.

**Ollama.** Start Ollama, pull a model that calls tools (`ollama pull qwen3:14b`), then:

```bash
uv run python samples/console.py --endpoint http://localhost:11434/v1 --model qwen3:14b --dialect ollama --check
```

**LM Studio.** Load a model in LM Studio and start its local server (Developer tab, default port 1234), then:

```bash
uv run python samples/console.py --endpoint http://localhost:1234/v1 --model <the model's id in LM Studio> --dialect lm-studio --check
```

At the start the sample prints the endpoint, the model, the dialect, what `--check` found, and a notice that you are talking to an
AI model. Try:

- "Add a comment to page 2": `add_comment` is a write tool, so in ask mode the sample asks first (`y` runs it once, `s` allows it
  for the session). "Delete page 2" asks every time.
- `--skills <folder>` loads your own skills (a folder holding folders with a `SKILL.md`); `/skills` lists them.
- `--mcp "notes=notes-mcp --db notes.db"` starts a local MCP server over stdio, where the agent's definition allows it; each of its tools asks until you allow it.
- `/copy` marks the last answer as AI-generated, as a chat's Copy does, and, when it was marked, prints the record's id (a console has no clipboard).
  In standalone mode the record is signed on this device.
- `/stop` is Stop everything. `/record` checks the record of tool calls and prints its line. Ctrl+C stops a running turn.

## The console agent on a server

```bash
uv run python samples/console.py --server https://ai.example.internal --agent docs-assistant
```

The first time, the sample signs in by pairing: it prints a code, opens the server's console page and waits for you to approve
the code there, where you sign in as you always do. The sample never sees a password. Later runs find the sign-in again.
`--allow-http` allows plain http to another machine, for a development server only.

## The standalone sample

```bash
uv run python samples/standalone/main.py --preset ollama --model qwen3:14b --check
uv run python samples/standalone/main.py --demo
```

The sample picks your endpoint (a preset or an address), says where your questions go and whether that is this computer, your
network or the internet, and checks the endpoint if you ask it to. Plain http works to this computer; to another machine on your
network it needs `--allow-plain-http-in-lan`, and the sample prints a warning about it. Then try "Save a note: buy milk".
`save_note` is a write tool, so the sample asks first; the note lands in the sample's own list only after you allow it. `/copy`
marks the last answer as AI-generated, `/stop` is Stop everything, `/export` writes what this app's agent keeps for you on this
device to a ZIP file, and `/forget` removes it, after you confirm.

`--demo` runs the whole thing once against a fake endpoint on this computer, with no model and no input.

## The live check

Against your own server (use an agent whose host tool contract has `read_context` as a read tool and `fill_field` as a write
tool, granted to the user; the user signs in with the two environment variables, and the password never goes on the command line):

```bash
FADEN_USER_EMAIL=... FADEN_USER_PASSWORD=... uv run python samples/livecheck.py --server https://faden.example --agent browser-assistant
```

Over https only, or plain http to this computer; `--allow-http` allows plain http to another machine (a development server): the
password and the tokens then cross the network readable. `--pair` adds a sign-in by pairing, which you approve in the console;
`--images-off` checks that image generation is off, as it is from core 0.7.1 (leave it out on an older core). The exit code is 0
when every check passed and 1 when one failed.

To try the check itself first, with no server:

```bash
uv run python samples/livecheck_fake.py
```

The fake runs on this computer's loopback on a free port and approves the pairing itself; nothing leaves the computer.

## The live check in phases

`livecheck_phases.py` runs the same 32 checks as the .NET SDK's LiveCheck, under the same names. Each run is a phase; the steps on
the server between phases (publishing a version, granting the agent, tool rules) are yours, and the phases share `--data`:

```bash
FADEN_USER_EMAIL=... FADEN_USER_PASSWORD=... uv run python samples/livecheck_phases.py --server https://faden.example \
    --ca ca.crt --agent sdk-livecheck --checks signin,profile,chat --phase base --data ./livecheck-data
```

The exit code is the number of checks that failed; [docs/samples.md](../docs/samples.md) has the options and what the checks need.
