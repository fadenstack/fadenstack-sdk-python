# Machine policy

An organisation that manages its computers can set, for every app built on the SDK, whether its agents may use the
person's own model, which endpoints, and whether local MCP servers, local skills, the app's built-in skills, web search
and plain http in the local network are allowed. The app reads the file from its managed location; the SDK enforces it.
The file is the same one the .NET SDK reads, so an administrator writes one file for a Python app and a .NET app. A browser has no policy
file: the TypeScript SDK takes the object from a Chrome extension's managed storage instead.

```python
from fadenstack.agents import FadenstackAgent, MachinePolicy

policy = MachinePolicy.load(r"C:\ProgramData\Fadenstack\Reports\policy.json")  # MachinePolicy.NONE when there is none
agent = (
    FadenstackAgent.create_builder()
    .use_endpoint(endpoint)
    .use_local_profile(definition)
    .use_machine_policy(policy)  # build() refuses what the policy forbids
    .build()
)
```

Where the file lives is the app's choice. On Windows a folder under `%ProgramData%` is usual. On macOS and Linux use a folder that only
root can write to, for example under `/etc`. The keys in the file keep their JSON names (`plainHttp`, `webSearch`); the policy object has
snake_case names (`policy.plain_http`, `policy.web_search`).

## Keys

| Key | Values | Default |
|---|---|---|
| `server` | the organisation's server; the app enrols, and the person signs in at the next start | none |
| `standalone` | `allowed`, `forbidden` | `forbidden` when `server` is set, else `allowed` |
| `endpoints` | a list of allowed bases or origins (`https://llm.example`, `http://localhost:11434`) | any |
| `plainHttp` | `allowed`, `forbidden`: plain http in the local network (this computer stays allowed) | `allowed` |
| `acceptCertificates` | `allowed`, `forbidden`: whether an app's connection wizard may offer to trust a server's certificate. The SDK only reads it (`policy.accept_certificates`), so one policy file serves every app. | `forbidden` when `server` is set, else `allowed` |
| `mcp` | `allowed`, `forbidden`, or a list of allowed local MCP sources | like `standalone` |
| `skills` | `allowed`, `forbidden`, or a list of allowed skill folders | like `standalone` |
| `webSearch` | `allowed`, `forbidden` | like `standalone` |
| `builtinSkills` | `allowed`, `forbidden`: the skills the app ships with. `forbidden` keeps them out of every turn, with a server and on the person's own AI, and sets the profile's `builtin_skills.mode` to `disable`; the person's switch per skill still counts. Anything else is `forbidden`. See [Skills](skills.md#where-skills-come-from-and-who-decides). | `allowed`, also with `server` |
| `chatRetention` | An object that fixes how long a standalone agent keeps old chats: `{ "autoDelete": true, "maxAgeDays": 30, "maxSessions": 100 }`. `autoDelete` is true or false (default true), `maxAgeDays` a whole number from 1 to 3650 (default 90), `maxSessions` from 1 to 10000 (default 50). The person sees the values in their settings and cannot change them. A governed agent ignores it: the server decides. | the person chooses |
| `contentLogging` | `allowed`, `forbidden`: whether an app can switch prompts and answers into its logs, even for a time. `forbidden` makes `agent.start_content_logging` raise `ContentLoggingError`; anything else is `forbidden` | `allowed` |
| `auditRetentionDays` | A whole number from 30 to 3650: how many days entries of the person's [record of tool calls](audit-log.md#keeping-and-removing-it) are kept, in governed and standalone mode. A value out of bounds, or not a whole number, is reported in `policy.warnings` and the default applies. It is `policy.audit_retention_days` (`None` when the key is absent) and `agent.audit_retention_days` says the number in force. | 180 |
| `supportEmail` | One plain mail address (at most 254 characters): where an app's "Report a problem" writes to, in governed and in standalone mode. Anything else (a `?`, `&`, `%`, `,`, a space, a line break, two addresses) is reported in `policy.warnings` (the key, never the value) and counts as absent. It is `policy.support_email`; `None` when absent. The Python SDK has no panel that uses it: your application reads it. | none |
| `timestamping` | `on` (DigiCert), `off`, or the address of the organisation's own time-stamp server: RFC 3161 time-stamps for records signed on the device (only a hash leaves); anything else is `off` | `on` |
| `app` | An object of the app's own keys, whose names and meanings the app defines: see [An app's own keys](#an-apps-own-keys). The TypeScript SDK has no such section. | none |

## An app's own keys

An app can keep its own admin-only switches in the same file, under `app`, so they hold as the SDK's keys do: against the
person's settings, against a server's empty tool list, and without a server. The SDK checks the form only (names of 1 to 64
of `A-Z a-z 0-9 _ . -`, at most 64 keys, 16 KB a value; another name is reported and ignored) and hands the keys to the app:

```python
policy = MachinePolicy.load(path)       # before any agent exists
policy.app_access("lanes.browser")      # PolicyAccess | None: ALLOWED, FORBIDDEN, or None when the key is not set
policy.app_value("some.list")           # the value as the file gives it, or None
```

`app_access` reads `"allowed"` or `true` as allowed and anything else as forbidden (`"forbidden"`, `"off"`, `false`, a value it does
not know, a value too large, a key given twice). Every key reads as forbidden when the file could not be read
(`MachinePolicy.UNREADABLE`), and when `app` is not an object or holds more than 64 keys (`policy.app_closed`, with a warning). So a
mistake beside a lock never lifts it. `policy.locked` names `app` when the file sets it; the SDK locks nothing for it,
the app locks its own controls.

`policy.warnings` reports what is wrong with the section's form, never a value. The SDK does not know the app's key names, so it
cannot report a mistyped one: `policy.app.keys()` lists the names the file gives, for the app to report one it does not know.

For all of them the policy holds a function off, never on: `allowed` or no key decides nothing, and the person's switch counts.

## Rules

- **Only IT's file counts (Windows).** Every user may create files in `%ProgramData%`, so another user of a shared computer
  could write an app's `policy.json` there. `MachinePolicy.load` reads a file below `%ProgramData%` only when it and each folder above it up to
  `%ProgramData%` are owned by SYSTEM, the Administrators or TrustedInstaller and nobody else may change, delete or
  re-permission them. Any other file is ignored, as if there were none, rather than read as a policy
  that forbids, which would let that user switch the person's own AI off. `MachinePolicy.load_reporting(path)` returns a `PolicyLoad` whose `ignored` says why,
  for the app's log. A deployment by an administrator, Intune or a group policy passes.
- **Only root's file counts (Linux and macOS).** The file counts only when root owns it and each folder above it up to
  `/`. Neither group nor others may write to any of them.
  - The SDK walks the path one name at a time and judges each link as itself. A link a user controls anywhere refuses.
  - The file must be a regular file. A path that is not absolute is not IT's.
  - On macOS, an ACL entry that lets somebody write, add, delete or change permissions or owner refuses the object too.
  - Any other file is ignored as not IT's. `MachinePolicy.load_reporting(path)` says why (`ignored`), as on Windows.
  - IT's file that this user cannot read forbids. A path through a user's folder to no file is no policy.
- **Unknown keys and values.** An unknown key is ignored and reported in `policy.warnings`. An unknown value of
  `standalone`, `plainHttp`, `mcp`, `skills`, `webSearch`, `builtinSkills`, `contentLogging` or `acceptCertificates`
  narrows to `forbidden`.
- **A `server` that is not an http(s) address** is not used, and `policy.warnings` reports it. The defaults stay as with a
  valid `server`: `standalone`, `mcp`, `skills`, `webSearch` and `acceptCertificates` are `forbidden`, unless the
  policy sets them.
- **An `endpoints` value that is not a list** is read as an empty list and reported in `policy.warnings`. Then no
  endpoint is allowed, and `build()` refuses a standalone agent with `MachinePolicyError`.
- **List entries.** In `endpoints`, `mcp` and `skills`, an entry that is not text, or is empty, is left out and reported.
- **A file the SDK cannot parse or open** forbids standalone, local MCP, local skills, built-in skills, web search,
  plain http and content logging. It also forbids trusting a server's certificate in the wizard and turns time-stamps
  off.
- **Comments and trailing commas** may be in the file, as the .NET SDK allows. For text that is not JSON,
  `MachinePolicy.from_json` raises a `ValueError`. `load` catches it and forbids.
- **Check `policy.warnings` after loading a policy.** A warning names the key, never the value.
- **A source that fails:** a host that reads its policy from somewhere else (the registry, a managed store) and cannot
  read it uses `MachinePolicy.UNREADABLE`, not `MachinePolicy.NONE`. It forbids the same, fixes `chatRetention` at the
  defaults (old chats are deleted after 90 days, at most 50 kept), locks those keys, and leaves `server` open, so the
  person can still sign in to their organisation's server. `MachinePolicy.from_(obj)` builds a policy from an object that you have already read.
- **The policy wins over the person's settings**, and with a server it narrows what the server allows (a server's
  `local_mcp` allow is off when the policy forbids local MCP); it never turns on what they left off.
- **Enforced in the SDK:** `build()` raises `MachinePolicyError` (with its `key`) for an agent on an endpoint the
  policy forbids or does not list; with only listed endpoints, a host's own streamer is refused, since it names none.
  Plain http forbidden takes the endpoint's LAN opt-in away (`EndpointPlainHttpRefusedError`, reason `FORBIDDEN_BY_POLICY`).
- **`chatRetention` is read as a whole:** a value that is not understood (not an object, `autoDelete` not true or false, a limit that is not a whole number within its bounds, an unknown member) is reported in `policy.warnings` and the default for it applies (on, 90 days, 50 chats), so chats are never kept longer than the default because of a typo. It is `policy.chat_retention` (a `ChatRetentionChoice`; `None` when the key is absent) and shows in `agent.chat_retention` with `control` set to the machine policy. See [Sessions: Retention](sessions.md#retention).
- **Content logging:** `contentLogging` is `policy.content_logging` (`PolicyAccess`). A policy that cannot be read forbids it. See [Interop: Content logging](interop.md#content-logging).
- **Time-stamps:** the provenance module's device backend asks the policy's own server where `timestamping` names one,
  and sends no RFC 3161 request where it is `off`.
- **Lists are the modules' to apply:** `agent.machine_policy` gives a module the listed MCP sources and skill folders. For a program source the module matches the file that will really start (the command resolved through the search path), by its full path or its file name ([Local MCP servers](local-mcp.md#how-a-program-starts)).
- **Locked values:** `policy.locked` names the keys the policy set; the app locks them in its UI and never writes them into
  the person's settings file.
- **Enrolment keeps data apart:** an agent on the person's own endpoint keeps its chats under `users/standalone/`, never
  uploaded, and its "Allow always" decisions do not carry over to the organisation's agent ([Data on the device](data-on-device.md)).
