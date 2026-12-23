# Data on the device

This page lists everything the SDK keeps on a device, in one place: every folder and file it writes, what each holds, how it is protected, how long it is kept, and how a person exports or deletes it. It also says what the server keeps in governed mode. The other pages link here instead of repeating it. The .NET SDK keeps the same data in the same folders ([.NET: Data on the device](../dotnet/data-on-device.md)), so a Python app and a .NET app of one OS user share it. The TypeScript SDK keeps its data in the browser instead ([TypeScript: Data on the device](../typescript/data-on-device.md)).

## Where the SDK writes

The SDK keeps everything in the operating system user's own folders, never in a machine-wide one. `fadenstack.client.storage` knows them (`data_root()`, `settings_root()`, `log_root()`):

| Folder | Windows | macOS | Linux |
|---|---|---|---|
| The data folder | `%LOCALAPPDATA%\Fadenstack` (local, never roamed) | `~/Library/Application Support/Fadenstack` | `$XDG_DATA_HOME/Fadenstack` (default `~/.local/share/Fadenstack`) |
| The settings folder | the data folder | the data folder | `$XDG_CONFIG_HOME/Fadenstack` (default `~/.config/Fadenstack`) |
| The log folder | `logs` in the data folder | `~/Library/Logs/Fadenstack` | `$XDG_STATE_HOME/Fadenstack/logs` (default `~/.local/state/Fadenstack/logs`) |

An XDG variable counts only when it is an absolute path. On macOS and Linux the SDK creates the folders in the data folder and the log folder so that only their owner may open them (mode 0700), and writes its protected files with mode 0600, the file log's files included (`FileLog` creates them 0600; a file that cannot be made owner-only is not written, its entries are dropped and counted, and a log folder that stays wider than 0700 gets one warning entry); on Windows the user profile's permissions apply. No setting moves a folder: a store you create yourself takes another folder (`FileSessionStore(directory)`, `FileTokenStore(directory)` and so on). A log folder you give a `FileLog` must be the log folder or lie below it.

The settings folder is the data folder on Windows too, where the .NET SDK has so far kept it in the roaming folder (`%APPDATA%\Fadenstack`). The Python SDK writes nothing there yet: it has no chat panel, so no shared `preferences.json` of the panel's choices.

What the SDK writes, by folder (shown with `/`; Windows uses `\`):

```text
<data folder>
  users/
    standalone/                       the person's own AI (standalone mode)
      owner.sha256
      sessions/<agent>/<session id>.jsonl
      approvals/<agent>.json
      approvals/approvals-seal.key
      preferences/reasoning.json
      preferences/retention.json
      audit/audit.jsonl                 the record of tool calls (every app of the person writes to it)
      audit/audit-seal.key
      audit/audit-anchor.json
      audit/audit-head.json
      audit/audit.lock
      apps/<app>.json
      language
      skills/<skill>/SKILL.md
      preferences/skills.json
      preferences/web-search.json
      keys/web-search-brave.key
      mcp/servers.dat
      mcp/servers.dat.lock
      mcp/audit.jsonl
      keys/provenance-signing.key
      provenance/records/<record id>.json
      provenance/placements.jsonl
    s.<server key>.<user id>/         each person a server names (governed mode; an earlier folder keeps <user>/)
      owner.sha256
      sessions/<agent>/<session id>.jsonl
      approvals/<agent>.json
      approvals/approvals-seal.key
      preferences/reasoning.json
      audit/audit.jsonl                 the record of tool calls (every app of the person writes to it)
      audit/audit-seal.key
      audit/audit-anchor.json
      audit/audit-head.json
      audit/audit.lock
      apps/<app>.json
      skills/<skill>/SKILL.md
      preferences/skills.json
      preferences/web-search.json
      keys/web-search-brave.key
      mcp/servers.dat
      mcp/servers.dat.lock
      mcp/audit.jsonl
      provenance/policies.json
      notices/earlier-data-set-aside
      notices/earlier-data-other-address
      notices/told/<app>/<flag>
    <earlier folder>/shared-folder.marker   in a folder two ids may have shared
  tokens/<hash>.token                 shared by everyone on the OS account (only with a FileTokenStore)
  keystore/plain-files-moved          macOS and Linux, after use_os_key_store: a marker
  agents/<agent>-<process>-<instance>-<window>.json   shared
  logs/                               Windows; on macOS and Linux in the log folder
```

## A person's folder

`users/<user>/` holds what belongs to one person, so two people who use one OS account never see each other's chats:

- **Standalone** (`use_endpoint`, `use_chat_streamer`): `users/standalone/`, apart from any governed person's. A server's user id that looks like `standalone` gets a folder of its own; see "Folder names" below.
- **Governed:** the user id the server names in the agent's profile (`AgentProfile.principal.user_id`). Each exact id has a folder of its own; see "Folder names" below. From 0.3.4 the folder is `users/s.<server key>.<user id>/`; see "Kept apart by server" below.
- **A server that names no user:** `sessions`, `approvals` and `preferences` directly in the data folder, shared, as an older SDK kept them.

In the table, "owner-only" means that on macOS and Linux only the owner may open the file (mode 0600). On Windows the
user profile's permissions apply; see [Where the SDK writes](#where-the-sdk-writes).

| In the folder | What it holds | How it is protected | How long it is kept | Export and delete |
|---|---|---|---|---|
| `sessions/<agent>/<session id>.jsonl` | The chats: one append-only file per session, one transcript entry per line, with the messages, attachments, tool calls and results, approval decisions and notices ([The transcript](sessions.md#the-transcript)). | Every line encrypted: DPAPI for the current user on Windows; AES-256-GCM on macOS and Linux after `use_os_key_store`, the data key in the Keychain or the Secret Service. Without either, nothing is written: the chat stays in memory (event 2040). | By default the newest 50 sessions per agent, none older than 90 days; the others go when the agent starts, when a new session starts, and when the person turns deletion on or lowers a limit. In standalone the person can change the limits or turn deletion off (`preferences/retention.json`, below), and the machine policy can fix them; in governed mode the server's `local_retention` and `use_session_retention` decide ([Retention](sessions.md#retention)). | Exported, decrypted; deleted. |
| `approvals/<agent>.json` | "Allow always": each tool, its class, its source and server, when it was allowed, and its seal ([Host tools](tools.md#allow-always)). | Encrypted as above; without a key store, a file only its owner may read. | Until the person resets them (`reset_approvals`). | Exported; deleted. |
| `approvals/approvals-seal.key` | The key that seals the approvals beside it: 32 random bytes. | Encrypted as the approvals. | As long as the approvals. | Never exported; deleted. |
| `preferences/reasoning.json` | How long the person lets each agent think. | Plain JSON. | Until the person changes it. | Exported; deleted. |
| `preferences/retention.json` | The person's choice for old chats in standalone mode: `autoDelete` (true or false), `maxAgeDays` (1 to 3650) and `maxSessions` (1 to 10000), for example `{"autoDelete":true,"maxAgeDays":90,"maxSessions":50}`. Not read in governed mode, where the server decides, nor where the machine policy fixes the setting. No chat text. | Plain JSON. A damaged or out-of-range file counts as no choice (the defaults). | Until the person changes it. | Exported; deleted. |
| `skills/<skill>/` | The person's own skills (`SKILL.md` and its files), as the skill workshop writes them; the skills module reads them for the person the profile names ([Skills](skills.md)). | Plain files. | Until the person deletes the skill in the editor. | Exported as the files (the workshop also exports one skill as a zip); deleted. |
| `preferences/skills.json` | The names of the skills the person turned off. | Plain JSON. | Until the person changes it. | Exported; deleted. |
| `preferences/web-search.json` | The person's web search provider (Brave or SearXNG) and the SearXNG address; no key ([Pictures and web search](web-search.md)). | Plain JSON, owner-only. | Until the person changes it. | Exported; deleted. |
| `keys/web-search-brave.key` | The person's Brave Search API key. | Encrypted as the sessions. Without a key store it is not written: the key stays in memory. | Until the person removes it. | Never exported; deleted. |
| `language` (standalone) | The language the person picked, a BCP 47 tag. In governed mode the server keeps it. An app that passes a `LocalLanguageStore` keeps it there instead. | Plain text. | Until the person changes it. | Exported; deleted. |
| `mcp/servers.dat` | The person's own MCP servers: the program or address, its environment values and headers, on or off, the trust mark and the local-network switch ([Local MCP servers](local-mcp.md)). | Encrypted as the sessions. Without a key store it is not written: the list stays in memory. | Until the person removes a server. | Exported as `mcp/servers.json`, without what can hold a secret: the label, the program or the address without a user, password, query or fragment, the settings, the number of arguments, and the names of the environment variables and headers, never their values; deleted. |
| `mcp/servers.dat.lock` | Nothing: an empty file whose lock keeps two apps' changes to the list apart. | Owner-only. | As long as the list. | Deleted. |
| `mcp/audit.jsonl` | The device's audit log of the switch "Allow plain http on the local network": the time, the server's origin, on or off, the warning's version and the person. | Not encrypted. | Rotates at 1 MiB; three old files kept. | Exported, with the old files; deleted. |
| `keys/provenance-signing.key` (standalone) | The device's key that signs provenance records ([Marking AI-generated content](provenance.md)). | Encrypted by DPAPI or the OS key store. Without either it is never written: a new key lives in memory for the run. | Until deleted. | Never exported; deleted. |
| `provenance/records/<record id>.json` (standalone) | Each signed provenance record with its time-stamp: hashes, the media type and the kind of edit, never the content. | A file only its owner may read; not encrypted. The id is a GUID: a file whose record has any other id is skipped when read, so an id read from disk never becomes a path. | No limit. | Exported; deleted. |
| `provenance/placements.jsonl` (standalone) | Where tools placed marked content: hashes and outcomes. | Not encrypted. | Rotates at a size limit; old files are numbered and the oldest go. | Exported, with the old files; deleted. |
| `audit/audit.jsonl` | The record of tool calls: one entry per tool call, with the tool's name and class, who or what let it run, the outcome and a hash of the arguments, never the prompt, the answer, the arguments or the result ([The record of tool calls](audit-log.md)). Every Fadenstack app of the person on the device appends to the same file; each entry links to the one before by a hash. | Every line encrypted as the approvals are; sealed with the key below. | 180 days by default, or the machine policy's `auditRetentionDays` (30 to 3650); older entries go at the start and at most once a day, and the last removed one stays in the anchor. | Exported as `audit/tool-calls.csv` with its verification on top, and by `export_audit` as a CSV or a web page. Shared data: deleted with "Remove all", or with this app's data when no other app uses the person's data. |
| `audit/audit-seal.key`, `audit/audit-anchor.json`, `audit/audit-head.json` | The seal key of the record (32 random bytes), the sealed mark a prune leaves (the last removed entry's number and hash) and the sealed head (the last entry's number and hash, so a cut-off end is found). | The key encrypted as the approvals; the anchor sealed with it. | As long as the record. | Never exported; deleted with the record. |
| `audit/audit.lock` | Nothing: an empty file whose lock keeps two apps' appends apart. | Owner-only. | As long as the record. | Deleted with it. |
| `apps/<app>.json` | Which apps use the person's data on this device: the app's name (what it described with `describe_app`, else the agent's slug), its display names in the panel's languages when it gave them (`display_names`: `en`, `de`, `fr`, `es`, `zh-Hans`), its agents, when it was first and last seen. It also names the server: `server` is the address the app connects to: its `api_url`, else its `server_url` (0.3.2). `gateway` is the client's `server_url`, which keys the person's folder (0.3.4). Only an http or https address is kept. From 0.3.4 each is kept without a user name, password, query or fragment, and an earlier record is read the same way. The own AI's record has neither. Written at each agent start; no content. | A file only its owner may read. | As long as the app's data. | Exported, with the addresses as kept; deleted with the app's data. |
| `provenance/policies.json` (0.3.4) | The last marking rule each server gave, by server address and agent. A newer rule from the same server replaces the earlier one. | Plain JSON, owner-only; not encrypted. | At most 64 rules; the earliest go first. | Exported. Shared data: deleted with "Remove all", or with this app's data when no other app uses the person's data. |
| `owner.sha256` (0.3.4) | The SHA-256 of the folder's id, 64 hex characters, so the SDK can recognise whose folder it is. In a server's folder the id is `s.<server key>.<user id>`; in an earlier folder still in use, it is the user id. In the own AI's folder the id is the word `standalone`, so the file says nothing about the person. | Plain text, owner-only; not encrypted. | Written at the first start that uses the folder, and never changed. It goes with the folder. | Exported as a copy, with its file time; the export's README says what it is. Deleted with the folder. |
| `notices/earlier-data-set-aside`, `notices/earlier-data-other-address` (0.3.4) | Empty flags, one for each kind of earlier data (see "Earlier data" below). Once that data is gone, the flag stays and its notice stops. | Empty files; not encrypted. | As long as the person's folder. | Exported as copies, with their file times; the README says what they mean. Deleted with the person's folder: with "Remove all", or with this app's data when no other app uses the person's data. |
| `notices/told/<app>/<flag>` (0.3.4) | Empty marks, one per app and notice: written when the app calls `earlier_data_shown()` or acknowledges the notice. The `<app>` part is the app's name, made safe for a file name. | Empty files; not encrypted. | As long as the person's folder. | Exported as the flags. Deleted with the flags. |
| `shared-folder.marker` (in an earlier folder only, 0.3.4) | Written at the first start of an id whose earlier folder two ids may have shared, before the id's new folder exists. Such a folder is named after an id that is not plain (see "Folder names" below). Its text names nobody: "This folder may hold data of more than one identity. The Fadenstack SDK leaves it unopened." | Plain text, owner-only. | The next start of an id with that folder sets the folder aside, with the marker in it (see "Earlier data" below). | Never exported: the SDK does not open that folder. Deleted with it when the person ticks it in "Remove my data…". |

In governed mode the server signs and keeps the provenance records. From 0.3.4 the person's folder holds `provenance/policies.json`.

### Folder names (0.3.4)

A plain id is the folder name as it is. Plain means 1 to 64 characters of `a-z`, `0-9`, `-` and `_`. A Fadenstack
server's user ids are UUIDs, so they stay plain and keep their folders.

Any other id gets `h.` and 20 hex characters of the SHA-256 of the exact id. Then come a dot and its safe name
(`paths.safe_name`), cut to 64 characters. So each exact id has a folder of its own. The person's log folder is named the same
way.

A server's user id `standalone`, in any letter case, gets `governed:` in front of it. So does an id with letters some
file systems fold, such as a long s. Exactly `standalone` then gets `users/governed.standalone/`. Any other such id gets
`users/governed.h.<20 hex>.<name>/`. Either way, the folder is not the own AI's.

### Kept apart by server (0.3.4)

A person on a server has the folder `users/s.<server key>.<name>/`. `<name>` is the server's user id, named as in
"Folder names" above. The server key is the first 24 hex characters of the SHA-256 of the server's gateway address
(`server_url`). The API address (`api_url`) does not change it. So each server's chats, "Allow always", thinking levels,
app records, provenance records and key are kept apart. The own AI's folder, `users/standalone/`, keeps its name and place.

An app record counts as this server's when its `server` or its `gateway` names it. So an app without `api_url` keeps the
person's folder once an app with `api_url` has started on 0.3.4. That app must start first.

### Earlier data (0.3.4)

Before 0.3.4, a person on a server had the folder `users/<user id>/`. Two ids could also share one folder on
Windows and macOS. That happened when they differed only in letter case, or in a character the safe name replaces (such
as `.` against `_`).

At the first start on 0.3.4, the SDK reads the app records in the earlier folder (`apps/<app>.json`):

- **All name this server:** the person goes on using it under its old name, so an app on an earlier SDK finds it too.
- **They name only other servers:** the folder is left untouched, and `earlier_data_other_address` is true. So is a
  folder of the same id under another server key.
- **Anything else:** the SDK renames the whole folder to `users/aside.<UTC time>.<id>/`, unopened, and
  `earlier_data_set_aside` is true. The person starts with a fresh folder.

"Anything else" means no record, a record without a server, records of this and another server, or a folder marked as
shared by two ids. An earlier id that starts with `s.` is never kept. Once a folder with the `s.` name exists, that one
wins at the next start.

### Telling the person (0.3.4)

The SDK shows nothing by itself. Your app reads `earlier_data_set_aside` and `earlier_data_other_address` after start
and tells the person. Right after it has drawn the notices, it calls `earlier_data_shown()`. That records, for this app
only, that they were shown. A new start of this app then shows a notice only for data found since. Other apps
still show theirs. A notice stops once its data is gone.

When the person says OK, call `acknowledge_earlier_data_set_aside()` or `acknowledge_earlier_data_other_address()`.
Acknowledging also counts as shown. Both kinds of earlier data stay until the person removes them with "Remove my data"
(see "The other identities of this OS account" below). The set-aside folder is in the data folder's `users` folder, and
its name starts with `aside.`.

## Shared by the OS user

These folders belong to the OS user, not to one person: everyone who uses the SDK under that account shares them.

| Where | What it holds | How it is protected | How long it is kept | Export and delete |
|---|---|---|---|---|
| `tokens/<hash>.token` | The sign-in for one server and agent: the access and refresh tokens and the device id. The name is a hash of the server and the agent; a `.lock` file sits beside it. Written only when your app passes a `FileTokenStore`: the SDK's default keeps the sign-in in memory. | DPAPI or the OS key store; without either, a file only its owner may read. | Until sign-out. A second sign-in to the same server and agent replaces the first. | Never exported. `sign_out()` revokes the sign-in and deletes the file; `delete_my_data` keeps it. |
| `keystore/plain-files-moved` | Only on macOS and Linux, once `use_os_key_store` has made the OS key store the protector: a marker that the files written in the clear before it were encrypted. The data key itself, 32 random bytes and one per OS user, is in the Keychain or the Secret Service. The Python SDK writes no key store library file here. | The folder's. | As long as the OS account. | Never exported. Removing the key store's entry makes every file it encrypted unreadable. |
| `agents/<...>.json` | The device agent registry: which agents run, in which process, with a heartbeat, so the desktop agent and the add-ins find each other. | A file only its owner may read. | Removed when its process ends or its heartbeat stops. | No personal content. |
| The log folder: `<app>-<yyyyMMdd>.log` | Only when the app adds the SDK's file log (`FileLog`, with `use_browser_log`): the SDK's events, with names, ids, counts and durations; never prompts, answers, tool arguments or results, tokens, or who the user is. What the app logs through the same logger is written as it is ([Logging](agent.md#logging)). | The folder's. | 5 MB per file, 14 days, 50 MB in all per app. | Not exported. "Remove my data" deletes this app's files (every `FileLog` alive in the process: `<app>-*.log` and the numbered parts) and logging goes on in a new file; what was queued is dropped. With `DataScope.ALL_APPS` every other file in the log folder and the per-user folders below it goes too (other apps' logs are the person's data). A file another process holds open goes where the OS allows it; the rest is counted in `DataDeletion.log_files_left` and logged as event 2093. `DataDeletion.log_files_removed` counts the files. The report of the removal (events 2092 and 2093) goes to the app's other loggers, not into these files; what the app logs afterwards starts a new file. |

The Python SDK has no write lease on a document (the .NET SDK's `leases/` folder) and no shared panel preferences file yet.

## The move from before 0.3.0

Before 0.3.0 the .NET SDK kept `sessions`, `approvals` and `preferences` (the thinking level) directly in the data folder, for everyone on the OS account. The first time a governed agent learns of a user on a device where no person has a folder yet (`users/standalone/` does not count), the Python SDK moves those three folders into that user's folder, once. After that nothing moves again, because one person's data must never go to another:

- a standalone start never takes them, so a governed person who signs in later still gets their older chats;
- a move that fails is logged with the kind of failure only, and the folders not moved yet stay where they were (`preferences` goes last, so the chats and approvals move first);
- a server that names no user goes on using the shared folders.

## Export and delete

A person can ask for the data a device holds about them (GDPR Art. 15 and 20) and for its deletion (Art. 17). [Export and delete my data](sessions.md#export-and-delete-my-data) shows the calls.

Several Fadenstack apps may use one person's folder: the Word add-in, the desktop agent, Excel. The calls work per app (`DataScope`):

- **This app** (`DataScope.THIS_APP`, the default): the sessions and "Allow always" of the app's agents, their thinking levels, and the app's record (`apps/<app>.json`). An agent that another app's record names too keeps its data (`DataDeletion.agents_kept`).
- **The shared data**, which no single app owns: skills and the skills turned off, the MCP list and its audit log, the record of tool calls, keys, provenance records and log, the web search and old-chats settings, the standalone language, the approvals' seal key. It goes with this app's data only when no other app uses the person's data: no other app's record, and no data of an agent that no record names (an app on an older SDK writes no record, so its data stands for it, which keeps the shared data). Otherwise it stays, and `DataDeletion.other_apps` names the apps it stays for. When nothing is left, the person's folder goes as a whole. The seal key goes with the last "Allow always".
- **All apps** (`DataScope.ALL_APPS`): the person's whole folder, every app's data and the shared data. `await agent.my_data_apps()` lists the apps it affects first, this app first (`MyDataApp.recorded` false for an app known only by its data, named by its agent).

The Python SDK has no settings control for this yet: there is no `MyDataSettingsViewModel`, and no UI package. An app draws its own "Your data on this device" screen over the calls below. It should do what the other SDKs' controls do, because a person has to see what a removal covers before it runs:

- Offer "Export my data" and "Export all" (the same scopes as the export calls), "Remove my data" and, quieter, "Remove all my Fadenstack data on this device". Neither removal should run at once.
- For "Remove my data", read `my_data_apps()`. When other apps use the person's data, say that this app's chats, approvals and preferences go and that the shared data (skills, the MCP list, keys, provenance records) stays for those apps, and name them. When no other app does, say that everything of the person's on this device goes. For "Remove all", list every app it affects, this app marked.
- Show the result: what was removed and what stayed (`DataDeletion.other_apps`, `agents_kept`, `host_stores_left`). Say a failure in one sentence, with no exception text and nothing from the data.
- Where an export is saved is your app's choice: `export_my_data` writes to the binary file or stream you give it.
- A line about the person's record of tool calls ("12 entries since 01.08.2026, intact", or "damaged at entry 8") and an export of it as a web page come from `export_audit` and `agent.audit` ([The record of tool calls](audit-log.md)).

This follows OWASP ASVS 5.0 V14 (data protection): the person can see what a removal covers before it runs, a removal does not reach data another app still uses unless the person asks for all of it, and the export covers what the removal covers. Earlier data is the exception: data set aside unopened, and data for another address of the server. "Remove my data" can remove it, but the export leaves it out, as it may belong to another sign-in.

| Call | What it covers | What it leaves |
|---|---|---|
| `agent.export_my_data(file)`, `(file, MyDataOptions(scope=DataScope.THIS_APP))` | A ZIP with what this app's removal takes: its agents' sessions, decrypted, their "Allow always" approvals, their thinking levels and its record; with the shared data when no other app uses the person's data. The README names the scope and, when other apps use the data, what stayed and for which apps. | What other apps use; tokens, keys and secret values; earlier data (see above); what the server keeps. |
| `agent.export_my_data(file, MyDataOptions(scope=DataScope.ALL_APPS))` | A ZIP with all the person's data on this device: every app's sessions, decrypted, and "Allow always" approvals, the apps' records, the preferences (the thinking levels, the skills turned off), the standalone language, skills, the MCP servers without what can hold a secret and their audit log, the standalone provenance records and log, the record of tool calls as `audit/tool-calls.csv` (with its verification on top), and a README. A file the export does not know is named in the README, not exported. From a server that names no user: the shared folders, `preferences` too. | Tokens, the provenance signing key and secret values (MCP arguments, environment and header values), which are never exported; the shared folders; earlier data (see above); what the server keeps. |
| `agent.delete_my_data()`, `(MyDataOptions(scope=DataScope.THIS_APP))` | This app's data, as above; the shared data and the folder only when no other app uses the person's data. From a server that names no user: this agent's sessions and "Allow always" in the shared folders. | Other apps' data and, while they use it, the shared data (`other_apps`, `agents_kept`); the sign-in; another person's folder; a store your app passed (`host_stores_left`); what the server keeps. |
| `agent.delete_my_data(MyDataOptions(scope=DataScope.ALL_APPS))` | The person's whole folder, `users/<user>/`, with everything in it. From a server that names no user: the shared `sessions`, `approvals` and `preferences` folders. | The sign-in (sign out for that); the shared folders; another person's folder (deleting a governed person's data leaves `users/standalone/`, and the other way round); a store your app passed (`host_stores_left`); what the server keeps. |
| `tokens.sign_out()` | Revokes the sign-in on the server where it can be reached, and deletes the token file. | The person's folder. |
| `agent.delete_session(id)`, `agent.reset_approvals()` | One session; this agent's "Allow always". | |

### The other identities of this OS account

One OS account may hold more than one identity: the person's own AI (`users/standalone/`) and one or more accounts on servers, each in a folder of its own (`users/<id>/`). A removal takes only the identity in use, so the others' chats would stay. Both confirmations should list the **other identities with data in the scope** (`DataScope.THIS_APP`: those where this app ran or its agent has data; `DataScope.ALL_APPS`: every folder with anything in it), and the person ticks the ones whose data goes too. **None is ticked**: the device cannot tell whether another identity is the same person, and nothing of it goes without its tick.

- **Listed** (`await agent.my_data_identities(scope)`): the folders below `users/`, never the identity in use, never a link (a reparse point), never an empty folder. Each `MyDataIdentity` says `is_own_ai`, `server` (from this app's record there; `None` for the own AI and for data from before the address was recorded), `chats` (the sessions of this app's agents, or of every agent for `ALL_APPS`, counted as files; nothing is decrypted), `last_seen` (this app's record, else the folder's last write), `agents` (this app's agents its records name and those with data there) and `shares_sign_in_with_current` (below). The own AI comes first, then the newest used first.
- **Names, never ids:** say "Your own AI", the server's host (and port, when not the default) or "An earlier server connection" (no address was recorded), with the number of chats and when it was last used, in the person's regional format. A `MyDataIdentity` exposes no folder name or user id: the folder stays inside the SDK, and only an identity the SDK listed can be passed back. The app record keeps `server` (`apps/<app>.json`): the address the agent's sign-in is kept under; none for the own AI. From 0.3.4 it also keeps `gateway`, the server's gateway address (`server_url`).
- **Removed** (`await agent.delete_my_data(MyDataOptions(scope=scope, also_for=ticked))`): each identity must be one a **fresh listing** in the same scope still holds, never the identity in use, or the call raises a `ValueError` (a `TypeError` for an object that is not a `MyDataIdentity`) before anything is deleted. Then the same scope's data of each goes as for the identity in use: `ALL_APPS`, its whole folder; `THIS_APP`, the same plan from its own records (its agents' sessions, "Allow always", thinking levels and its record; the shared data and the folder only when no other app uses them there). The folder is checked again just before it goes (its name, that it exists, that it is no link). The result says `DataDeletion.other_identities_removed`.
- **What stays:** every identity that was not ticked; another app's data of a ticked identity (`THIS_APP`); what the server keeps; a kept sign-in (below).
- **Hosts:** `AgentBuilder.use_host_data_removal(...)` is told the scope and `removal.other_identities` (empty for a plain removal), so a host that keeps something per identity removes it too. A sign-in kept in a token store is the host's: `forget_sign_in(store, server, agent)` (`fadenstack.client`) deletes the device's copy under the key the provider keeps it under (the server ends a sign-in when it expires), for each of the identity's `agents`. A kept sign-in is keyed by server and agent, not by person, so an identity on the server in use is marked `shares_sign_in_with_current`: skip its sign-ins, or the person is signed out of the identity in use. `use_host_data_removal` and `use_host_data` replace each other; the last call wins.

This follows OWASP ASVS 5.0 V14 (data protection): the person sees each identity a removal could reach before it runs, nothing of another identity goes without its tick, and an identity is accepted back only as the SDK listed it, so no path or id from a caller reaches the file system.

## What your app keeps

- **A store you pass** (`use_session_store`, `use_approval_store`, `use_reasoning_store`, your own `SecretProtector`) is yours: the SDK neither exports nor deletes it, and `DataDeletion.host_stores_left` says so.
- **The sign-in.** The SDK keeps it in memory only by default. To keep it longer, your app passes a `FileTokenStore` or a `TokenStore` of its own.
- **The connection wizard.** The Python SDK has no connection wizard yet, so it keeps nothing for one. Your app keeps the connection (the server or the endpoint, never a key or token) and the endpoint's key.
- **Folders of its own in the person's folder.** The Python SDK has no `use_person_folders` yet: an app that keeps files for a person in their folder cannot declare them, so "Remove my data" does not take them. An app keeps such files elsewhere, or removes them itself with `use_host_data`.
- **The standalone language.** The SDK keeps it in `users/standalone/language`; your app passes a `language_store` in `LocalProfileOptions` to keep it elsewhere. In governed mode the server keeps it.
- **The machine policy** is a file the app or IT puts in place; the SDK reads it and never writes it ([Machine policy](machine-policy.md)).
- **Logs** go to your logger ([Logging](agent.md#logging)); the SDK keeps its own entries on the device only when your app turns on the file log (`use_browser_log`).
- **A host app** may keep its own settings in the settings folder. The app's own documentation describes them.

## What the server keeps in governed mode

The conversation stays on the device. The server keeps usage and governance data, never the conversation's content:

- **Model requests** pass through the server's gateway on their way to the model, where the organisation's policies apply ([Personal data](../../concepts/personal-data.md)), and are counted for usage.
- **The agent's events,** with the session's id where there is one: `tool.executed` (the tool, its source, its duration and outcome), `approval.decided` (the tool, the decision, how long the person took, what let it through), `local_mcp.attached` (the server's label, its program or its address without a user, password, query or fragment, and its tools' names), `local_mcp.plain_http` (an MCP server's origin, and whether its local-network switch is on, where the profile's features list `client_events.local_mcp_plain_http`), `session.stats` (counts, and the retention in force) and `agent.delegated`.
- **The app manifest:** the app's name and version, the SDK's version, the host tools with their classes, and the context and greeting the app describes ([The app manifest](tools.md#the-app-manifest)).
- **The person's settings,** such as their language, and the device's sign-in with its label, until it is revoked.
- **Server-held grants,** with their time limits ([Server-held grants and Bypass](server-grants.md)).
- **Provenance records:** what the server signs for content a tool places (content hashes, the media type, the kind of edit and the receipt, never the content) and the placement reports ([Marking AI-generated content](provenance.md)).

`use_event_reporting(False)` stops the events and the manifest. What the server keeps is for its operator to export or erase: the SDK's export and deletion cover the device only. [Sessions](../../concepts/sessions.md) explains what the server keeps.

In standalone mode no Fadenstack server takes part. The chat goes to the endpoint the person chose and a tool call to its tool; where the machine policy allows it, a provenance record's signature hash goes to the time-stamp authority. Nothing else leaves the device.

## No long-term memory yet

The agent keeps no memory of the person beyond the chat itself: nothing from one session reaches another, on the device or on the server, and each request carries its own session's history only.

OWASP ASVS 5.0: V11 (cryptography), V14 (data protection), V16 (security logging).
