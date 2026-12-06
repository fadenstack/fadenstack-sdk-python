# Sessions on the device

Conversations are kept on the device, in a session store you can choose or replace.

A session is an append-only transcript. Each request to the server is built from it on the device; the server keeps
usage and events (tool names, durations, outcomes, approval decisions), never the content.

## Where sessions live

The builder picks a store unless you pass one with `use_session_store`:

| Where the agent runs | Default store | Kept |
|---|---|---|
| A device where the data can be encrypted at rest | `FileSessionStore` | In the person's own folder, until deleted or past the retention limits |
| A device where it cannot (see [Encryption](#encryption)) | `MemorySessionStore` | In memory, until the process ends. The agent logs one warning, event 2040. |

### Files on the device

`FileSessionStore` keeps one append-only file per session, per agent, in the folder of the signed-in Fadenstack user,
inside the operating system user's own data folder:

```text
<data folder>/users/<user>/sessions/<agent>/<session id>.jsonl
```

The data folder is `%LOCALAPPDATA%\Fadenstack` on Windows, `~/Library/Application Support/Fadenstack` on macOS and
`$XDG_DATA_HOME/Fadenstack` (default `~/.local/share/Fadenstack`) on Linux. `<user>` is the user id the server names in
the agent's profile, made safe as a folder name, or `standalone` for the person's own AI. So two people who use one
operating system account each have their own sessions and "Allow always" approvals (in `users/<user>/approvals`). A
server that names no user gets the shared `sessions` and `approvals` folders directly under the data folder, as an
older SDK kept them; the first user the SDK learns of adopts them. [Data on the device](data-on-device.md) lists
everything else the SDK keeps there. A Python app and a .NET app of one OS user read and write the same files.

Each line of the file is one transcript entry, as JSON, protected on its own and written as Base64. A line is never
rewritten: a session grows by appends. A turn that was stopped is still recorded, as stopped. A line that cannot be
read (torn by a crash, another user's, damaged) costs that line only; the log gives counts and kinds, never contents.
On macOS and Linux the files can be read by their owner only (mode 0600) and the agent folders are 0700.

What this protects, and what it does not:

- The files are in the OS user's own folder. Another OS user cannot read them; the same OS user, and any program that
  runs as that user, can open the files, and can ask the key store for the key. On Windows that is DPAPI for the
  current user; on macOS and Linux it is the data key in the Keychain or the Secret Service.
- The sessions are encrypted (see [Encryption](#encryption)): a copy of the disk, a backup of it, or a file found on
  disk holds ciphertext only.
- Deleting the person's data (see [Export and delete my data](#export-and-delete-my-data)) deletes the sessions.

### Encryption

A transcript is personal data, so the default store writes it to disk only when the line can be encrypted. The SDK's
secret protector does that (`fadenstack.secrets`; the .NET SDK's `ISecretProtector`):

| System | What encrypts the lines |
|---|---|
| Windows | DPAPI, for the current user: only that user on that machine can read them. |
| macOS and Linux, after `use_os_key_store` | AES-256-GCM, with the data key in the Keychain (macOS) or the Secret Service (GNOME Keyring, KWallet on Linux). A fresh random 12-byte nonce for every line. |
| macOS and Linux without it, or a headless Linux without a Secret Service | Nothing. The agent keeps the transcript in memory (`MemorySessionStore`) and logs one warning, event 2040. |

To encrypt on macOS and Linux, call this once at start-up, before any store, token store or agent is created:

```python
from fadenstack.client.storage import data_root
from fadenstack.secrets import use_os_key_store

encrypted = use_os_key_store(data_root=data_root())  # True when data is now encrypted at rest
```

It returns `False`, and changes nothing, on a Linux without a Secret Service. Data written earlier without encryption
is moved once, and encrypted; plain data is not read after that. Sign-in tokens and "Allow always" approvals use the
same protection; without a key store they stay in files that only their owner may read. A store you create yourself
with `FileSessionStore()` writes through the same protector, so on macOS and Linux without a key store its files are
readable by their owner and not encrypted. Data that one protector wrote, another cannot read, which is why the choice
is made once, before the first store exists: `use_protector` raises `RuntimeError` when the default was already chosen.

A host that keeps its own key store passes a protector of its own, and a handler for records that do not decrypt:

```python
from fadenstack.agents import FadenstackAgent

class MyProtector:
    encrypts = True

    def protect(self, data: bytes) -> bytes:
        return my_key_store.seal(data)

    def unprotect(self, data: bytes) -> bytes:
        return my_key_store.open(data)  # raises when it is not this key's data


agent = (
    FadenstackAgent.create_builder()
    .use_client(client)
    .use_secret_protector(MyProtector())
    .use_store_problem_handler(lambda problem: print(problem.store, problem.kind))  # no contents
    .build()
)
```

A line that does not decrypt is treated as absent and reported through `use_store_problem_handler`; it is never raised
at the person. The report names the store and the kind (`undecryptable`, `unreadable` or `migration`), never contents.
A protector used for the stores is one the person's data depends on: data one protector wrote another cannot read.

## Export and delete my data

An access request (GDPR Art. 15 and 20) and an erasure request (Art. 17) for what this device holds. .NET:
`ExportMyDataAsync` and `DeleteMyDataAsync`.

```python
from fadenstack.agents import DataScope, MyDataOptions

with open("my-data.zip", "wb") as file:
    counts = await agent.export_my_data(file)  # a ZIP, decrypted (this app's data; DataScope.ALL_APPS for all)
result = await agent.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))  # a DataDeletion
apps = await agent.my_data_apps()  # the apps that use the person's data; what ALL_APPS affects
```

Both default to this app's data (`DataScope.THIS_APP`); the person's shared data goes only when no other app uses it
([Data on the device](data-on-device.md#export-and-delete)).

Both start the agent first if it has not started, so the signed-in user is known. `DataDeletion`, `DataScope` and
`MyDataOptions` are in `fadenstack.agents`.

`export_my_data(destination)` writes a ZIP to a binary file or stream and leaves it open. It returns the counts of what
went in (`ExportCounts`: `agents`, `sessions`, `approvals`, `unreadable`, `files`, `audit_entries`, `audit_intact`).
The Python SDK writes the .NET SDK's ZIP, so that a Python app and a .NET app export the same thing. The TypeScript
SDK hands back a JSON document instead; `fadenstack.agents.data_rights.build_export` builds that document from a store
if your app wants it, but the agent does not return it.

| In the ZIP | What it is |
|---|---|
| `README.txt` | What is in it, what stayed and for which apps, and any file it does not know. |
| `sessions/<agent>/<session>.json` | One file per session, decrypted: all its entries. |
| `approvals/<agent>.json` | Per agent, the tools allowed always. |
| `preferences`, skills, MCP servers, provenance records | The person's other files, by an allowlist: the preferences, the language, the skills and their switches, the MCP servers without their header values (and the address without user, password, query and fragment) and their audit log, the provenance records and the placement log (never the key). |
| `audit/tool-calls.csv` | The record of tool calls. |

A session file that cannot be read, because it is damaged or belongs to another user, is left out, and the README counts
it. Sign-in tokens, keys and secret values are never exported, and neither is what the server keeps; the README says so.
A store you passed yourself is read for this agent only (it cannot name its agents).
[Data on the device](data-on-device.md#export-and-delete) lists what the export and the deletion leave.

`delete_my_data()` deletes this app's agents' sessions, "Allow always" and thinking levels, and the app's record. The
person's shared data (skills, the MCP list, keys, provenance records, the other preferences) goes only when no other
Fadenstack app on the device uses the person's data; then the whole folder goes, as with `DataScope.ALL_APPS`. An agent
another app also uses keeps its data. `DataScope.ALL_APPS` deletes the signed-in user's folder with everything in it
**and their data key**, so that a copy restored later can never be read. Afterwards the stores start empty. It does not
sign out (sign-in tokens stay; that is the host's call) and it does not touch the server: what the server keeps is for
its operator to erase. From a gateway that names no user it takes the shared folders of an older SDK. The result:

| `DataDeletion` | What it is |
|---|---|
| `folders_removed` | How many of the SDK's folders and files existed and were removed. The TypeScript SDK reports databases (`storesCleared`). |
| `host_session_store_left`, `host_approval_store_left` | A store you passed with `use_session_store` / `use_approval_store` is **not** deleted: it may hold other people's data. The flag says it was left. |
| `host_stores_left` | Either of them: the person's data may still be in a store the host keeps. Delete their part there. |
| `scope`, `other_apps`, `shared_data_kept`, `agents_kept` | What was removed, and what stayed because another app uses it. |
| `log_files_removed`, `log_files_left` | The app's own log files that went, and those a process still held open. |

Check `host_stores_left` before you tell the person their data is gone. When it is true, the SDK emptied its own folders
only, and the person's sessions or approvals may still be in the store you passed. A store of the host's own reasoning
pick (`use_reasoning_store`) stays the host's as well.

When a folder cannot be deleted, the call raises the operating system's error after it has written a warning.

### Retention

By default the SDK keeps the newest 50 chats of each agent on the device, and none older than 90 days. Who decides depends
on how the agent is connected:

| Connection | Who decides | What the person sees |
|---|---|---|
| Standalone | The person, in the app's settings: automatic deletion on or off, and the limits. Defaults: on, 90 days, 50 chats (or the app's `use_session_retention` limits). The machine policy may fix it (`chat_retention`, see [Machine policy](machine-policy.md)). | A switch and two limits; read only, with "Set by your organisation's policy on this computer", when the policy fixes it. |
| Governed | The server: the stricter of the app's limits and the profile's `local_retention`. The person's stored choice is ignored. | No setting: "Your organisation keeps at most N chats for D days on this device", or, when the server sets none, "This device keeps at most N chats for D days" (the app's limits, which still apply). |

**When it runs.** Pruning runs when the agent starts (after the profile is known, for this agent's chats, so an idle profile
ages out too), when a new chat is created, and at once when the person turns automatic deletion on or lowers a limit. A chat
that is open (one the agent gave out with `start_session` or `open_session` that your app still holds) is never deleted, and
counts among the chats kept. With automatic deletion off nothing is deleted: chats stay until the person deletes them
(`delete_session`). Only the store the SDK keeps is pruned, not one you passed.

**The person's choice** is kept per person, in `users/<user>/preferences/retention.json` (see
[Data on the device](data-on-device.md)), beside the thinking level; it belongs to the person, not to one agent. Read and
change it with:

```python
from fadenstack.agents import ChatRetentionChoice

state = agent.chat_retention  # control: ChatRetentionControl.PERSON, ORGANISATION or MACHINE_POLICY; auto_delete, max_age_days, max_sessions, can_change
# A settings page, standalone only. Limits are whole numbers: days 1 to 3650, chats 1 to 10000 (a ValueError otherwise).
state = await agent.set_chat_retention(ChatRetentionChoice(auto_delete=True, max_age_days=30, max_sessions=100))
```

`set_chat_retention` returns the state in force. In governed mode, or when the machine policy fixes the setting, it keeps
nothing and returns the state as it is. Before `start`, `chat_retention` shows the app's defaults.

The Python SDK has no settings control for this yet (no `ChatRetentionSettingsViewModel`, and no UI package). An app draws
its own switch and two limits over `chat_retention` and `set_chat_retention`; `state.can_change` says whether the person
may change them.

To change the default limits of the store the SDK keeps (the standalone person's starting point, and the app's limit in
governed mode), use `use_session_retention`; to change the limits of a store you create yourself, pass your own:

```python
from fadenstack.agents import FadenstackAgent, FileSessionStore, SessionRetention

retention = SessionRetention(max_sessions=20, max_age_days=30)
agent = FadenstackAgent.create_builder().use_client(client).use_session_retention(retention).build()

sessions = FileSessionStore(retention=retention)
own = FadenstackAgent.create_builder().use_client(client).use_session_store(sessions).build()
```

**The server's limits.** A server may set `local_retention` in the agent's profile (`max_sessions`, `max_age_days`; only
positive whole numbers count). The SDK takes the stricter of the app's limits and the server's for each; a limit the
server leaves out stays the app's, and the server cannot raise a limit above the app's. It applies to governed agents, to
the store the SDK keeps, not to one you passed.

| `FileSessionStore` parameter | What it is |
|---|---|
| `directory` | The folder. Default: the data folder's `sessions`. The agent's own store uses the person's `users/<user>/sessions`. |
| `protector` | How each line is protected. Default: the SDK's (`default_protector()`). |
| `retention` | `SessionRetention(max_sessions, max_age_days)`, per agent. Default 50 sessions, 90 days. `set_retention(None)` turns pruning off; `prune(agent, keep)` deletes beyond the limits now, never the chats in `keep`. |
| `logger` | Where lines and files that cannot be read are logged (counts and kinds only). |
| `on_problem` | Told of the same (the store and the kind, never a record). |

`MemorySessionStore` has no limits: its sessions last as long as the process.

## Continue a session

```python
sessions = await agent.list_sessions()  # newest first
if sessions:
    session = await agent.open_session(sessions[0].id)
    await session.send("And what about page 8?")
```

`list_sessions()` returns `SessionInfo` items for the agent:

| Field | What it is |
|---|---|
| `id` | The session's id. |
| `agent` | The agent, by the slug or id you gave the builder. |
| `started` | When the session started, in ISO 8601. |
| `last_activity` | When it was last used, in ISO 8601. |
| `title` | The first message, on one line and shortened to 60 characters. `None` before the first message. |

`open_session(id)` continues a session in the tool mode it was last in. What the user allowed for that chat ended with it:
those tools ask again. What they allowed always still holds. A session that was in Bypass opens in Bypass only while its
grant is still live on the server; without one it does not. It raises `KeyError` when the store has no session with that
id. `delete_session(id)` deletes one.

An open session gives you its record:

| Property | What it is |
|---|---|
| `session.id` | The session's id. |
| `session.transcript` | The entries, as kept on the device. |
| `session.history` | The messages the next request would carry. |
| `session.approved_for_session` | The tools the user approved for the rest of the session, while this object lives. |

## What a request carries

Each request carries the session's history, built from the transcript on the device:

- a turn that holds a `user.command` entry (a host tool the person started, see [Host commands](host-commands.md)) is left
  out entirely: it is local tool activity, not a conversation with the model;
- a turn whose prompt was refused, a turn that failed (also one that was rate limited or over budget), and a turn
  that was stopped are left out entirely;
- of a turn whose answer the server stopped, only the question stays;
- when the history passes the budget (`use_history_budget`, 24,000 tokens by default), the oldest turns are left out. The
  newest turn is always sent.

When the model's window is known (`AgentProfile.context_length`: the server's `context_length`, or the endpoint check's in
standalone mode), the budget follows it and is never more than `use_history_budget`. Each tool result is cut to a quarter
of the budget, with a footer that says how to read on. Past the budget the oldest whole turns go together, and a note at
the end of the person's newest message tells the model so; the transcript keeps the message as written. The agent then also
offers the `read_result` tool, which reads an earlier result of the same conversation by its call's id (an offset and a
length, or `find` for a page, a heading or a term); once a turn has ended, its results longer than 8,000 characters go in
later requests as an 800-character preview with their id, except the three newest. A request the model refuses as too long
is built again once, at 75%. The `ContextTrimmed` event carries the counts, so an app can tell the person; log events 2095
and 2096.

## The transcript

The transcript is a list of `TranscriptEntry` objects:

| Field | What it is |
|---|---|
| `id` | The entry's id. |
| `parent_id` | The previous entry's id, or `None` for the first. |
| `timestamp` | When it was written, in ISO 8601. |
| `type` | One of the entry types below. |
| `turn_id` | The turn it belongs to, or `None`. |
| `status` | For a turn's end: `ok`, `prompt_blocked`, `response_blocked`, `error` or `cancelled` (`TurnStatus`). Otherwise `None`. |
| `data` | The entry's content, with snake_case keys. |

The entry types, as `EntryTypes` names them:

| Type | Entry |
|---|---|
| `session.start` | The session started: the agent, its version, the tool mode. |
| `user.message` | The user's message and its attachments. |
| `user.command` | A host tool the person started, without a model. |
| `assistant.turn_start` | A turn started: the tool mode it runs in. |
| `assistant.message` | A model's answer: its text and tool calls. |
| `tool.execution_start` | A tool started. |
| `tool.execution_complete` | A tool ended: its result and outcome. |
| `approval.decision` | How a call that needed approval was decided: `approved`, what let it through (`scope`: `once`, `chat`, `always` or `grant`), whether the user was `asked`, whether an administrator's `rule` asked, `timed_out`, `wait_ms`. |
| `governance.notice` | A refusal or a limit. |
| `compaction` | The history was compacted. This SDK does not write such entries. |
| `assistant.turn_end` | The turn ended: its status, outcome and usage. |

The entry types and the `data` keys are the same as in the .NET and TypeScript SDKs.

## Your own store

To keep sessions somewhere else, for example in a project file of the host application, implement `SessionStore`, a
`typing.Protocol`:

```python
from typing import Protocol

from fadenstack.agents import SessionInfo, TranscriptEntry


class SessionStore(Protocol):
    async def append(self, agent: str, session_id: str, entry: TranscriptEntry) -> None: ...
    async def read(self, agent: str, session_id: str) -> list[TranscriptEntry]: ...
    async def list(self, agent: str) -> list[SessionInfo]: ...  # newest first
    async def delete(self, agent: str, session_id: str) -> None: ...
```

- `append` is called for each entry as it is written, and the agent waits for it. If it raises, the turn fails.
- `read` returns the entries in the order they were appended, or an empty list for a session it does not have.
- `list` returns the agent's sessions, newest activity first. `session_info(agent, id, entries)` builds an item from
  the entries.
- `delete` removes the session.

Protect what you store: the transcript holds the conversation, tool arguments and tool results. A store you pass is used
as it is, and it is yours to keep apart for each person.

This store keeps each session as a file of JSON lines, in a folder per agent. It writes plain text: use it for a test, or
protect each line the way `FileSessionStore` does.

```python
import asyncio
import dataclasses
import json
from pathlib import Path

from fadenstack.agents import SessionInfo, TranscriptEntry, session_info


class PlainFileSessionStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    def _file(self, agent: str, session_id: str) -> Path:
        return self._root / agent / f"{session_id}.jsonl"

    async def append(self, agent: str, session_id: str, entry: TranscriptEntry) -> None:
        def write() -> None:
            path = self._file(agent, session_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8", newline="\n") as file:
                file.write(json.dumps(dataclasses.asdict(entry)) + "\n")

        await asyncio.to_thread(write)

    async def read(self, agent: str, session_id: str) -> list[TranscriptEntry]:
        def load() -> list[TranscriptEntry]:
            path = self._file(agent, session_id)
            if not path.exists():
                return []
            lines = path.read_text(encoding="utf-8").splitlines()
            return [TranscriptEntry(**json.loads(line)) for line in lines if line]

        return await asyncio.to_thread(load)

    async def list(self, agent: str) -> list[SessionInfo]:
        folder = self._root / agent
        names = [p.stem for p in folder.glob("*.jsonl")] if folder.exists() else []
        sessions: list[SessionInfo] = []
        for name in names:
            entries = await self.read(agent, name)
            if entries:
                sessions.append(session_info(agent, name, entries))
        return sorted(sessions, key=lambda s: s.last_activity, reverse=True)

    async def delete(self, agent: str, session_id: str) -> None:
        await asyncio.to_thread(self._file(agent, session_id).unlink, missing_ok=True)
```

Retention is up to your store: with a store of your own, the SDK deletes a session only when you call
`delete_session`.
