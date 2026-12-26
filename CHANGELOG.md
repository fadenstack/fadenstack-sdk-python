# Changelog

All notable changes to the Fadenstack Python SDK (the `fadenstack-sdk` package). The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the package follows [Semantic Versioning](https://semver.org/):
before 1.0, a minor version may break the API, and this file says where it does.

## [0.3.5] - 2026-12-26

### New

- **Machine policy `acceptCertificates`.** The SDK reads the key, so one policy file serves every app. Default
  `allowed`, but `forbidden` where the policy names a `server`. An unknown value or an unreadable policy means
  `forbidden`.
- A rate limit's notice (429) now has the server's or the endpoint's own `code`, if it is a plain token of at most 64
  characters.

### Fixed

- A policy file in a folder this user may not open no longer counts as no policy. It now counts as unreadable, so the
  policy forbids.
- After Stop, the next request keeps the question and the text so far. The stopped turn's tool calls and results stay
  out.
- **On Linux and macOS, only root's policy file counts.** A file that root does not own, or whose folders are not
  root's, is now ignored. `load_reporting` says why (`ignored`).
- Low, Medium and High thinking on vLLM, SGLang and llama.cpp now also send `reasoning_effort`, for models that read it,
  such as gpt-oss.
- The connection check now says when a 404 may mean a retired model.

## [0.3.4] - 2026-12-24

### Security fixes

- **A sign-in's folder on the device (affects 0.3.2rc1 to 0.3.3).** The SDK now chooses each sign-in's device folder
  from its server and its exact user id. This fixes three security flaws. An advisory with details follows. Update
  now. Tell the person: see New.
- **Slow text handling on crafted input (affects `fadenstack-sdk` 0.3.2rc1 to 0.3.3).** Some patterns took up to 105
  seconds on 50 KB. This hit reading marked HTML and Markdown, removing tags and trimming text. They now run in one
  pass: the worst takes about 5 seconds on 999,000 characters with Python 3.11. Update.
- **Characters that hide text could reach the AI (affects 0.3.2rc1 to 0.3.3).** The list for fenced content now
  covers variation selectors and other such characters. Attachment titles, kinds, sources, references and content, and
  an older tool result's preview, fenced or not, are now cleaned with it. A lone surrogate half is removed too.
  Update.

### New

- Each server's data now has its own folders: `users/s.<server key>.<user id>`, keyed by `server_url`, not `api_url`.
- Each person's folder gets `owner.sha256`: the SHA-256 of its id. That is `s.<server key>.<user id>`, or the user id
  in an earlier folder still in use. The own AI's id is the word `standalone`.
- An earlier folder `users/<user id>` stays in use when all its app records name this server. If they name only other
  servers, it is left untouched, and `earlier_data_other_address` is true.
- Any other earlier folder is set aside unopened as `users/aside.<UTC time>.<id>`, and `earlier_data_set_aside` is true.
  So is a folder that two ids may have shared.
- Your app then tells the person and calls `earlier_data_shown()` after drawing the notices. Each app shows them until
  the person says OK there, or until the data is gone. On OK, call `acknowledge_earlier_data_set_aside()` or `acknowledge_earlier_data_other_address()`.
- An app record now also keeps `gateway`. It counts as this server's when its `server` or `gateway` names it.
  `provenance/policies.json` keeps each server's last marking rule; "Export my data" copies it.
- `AnswerCopy.media_type`: a file that is not Markdown, such as a table as CSV, is saved as it is and signed by its
  hash.

### Fixed

- Answers the SDK reads whole are now limited to 32 MiB. A larger one raises `BodyTooLargeError`, a `FadenstackError`.
  MCP connections over HTTP are not covered.
- An app record's `server` and `gateway` addresses are now kept without a user name, password, query or fragment.
  The export copies the cleaned record, and an earlier record is read cleaned.
- With a server, content whose signed record cannot be made is now refused, whatever `on_missing` says. Up to 0.3.3,
  with `record`, the default, it was placed without its signed record or label.
- The refusal covers a tool's write (`ProvenanceRefusedError`, notice `provenance_refused`), a copy, a saved chat
  (`MarkedCopy.refused`) and a CSV file. Handle it in your app. `on_missing` still decides the watermark, a carrier and
  the label.
- Marking switched off on the person's server (503 `provenance_off`) lets content go without a signed record, with
  the notice `provenance_off` (`marking_off`). So does an own AI whose device cannot sign, with the notice
  `provenance_unsigned` (`unsigned`).
- A machine policy's `server` that is not an http(s) address is still ignored. Now `standalone`, `mcp`, `skills`
  and `webSearch` are forbidden by default, as with a valid one. From 0.3.2rc1 to 0.3.3 they were allowed.

### Known limitations

- An app without `api_url` keeps the person's folder only once an app with `api_url` has started on 0.3.4. Start that
  app first.
- If the server's API address holds a user name or a query, sign out before Remove my data; the kept sign-in is not forgotten otherwise.
- For markup over 1,000,000 UTF-16 code units, the reader text is the markup itself. Its record has no text hash but
  is still signed and can be checked by its content hash.
- An earlier folder used with two servers before 0.3.4 stays with the last server its record names.
- Where ids that differ only in case shared a folder in 0.3.2rc1 to 0.3.3, the first to start keeps it without
  notice.

## [0.3.3] - 2026-12-21

0.3.3 fixes thinking levels on Ollama models without them, such as qwen3, and keeps long tool results in their
fence. No breaking change.

### Security fixes

None.

### New

- **The check tries the thinking level `low`**, with one token. Its result, `EndpointReport.effort_levels`, is `True`
  when the server took it, `False` when Ollama refused it, and `None` otherwise. Also new:
  `EndpointDialect.effort_levels` and `DirectChatClient.effort_levels_refused`.

### Fixed

- **Low, Medium and High no longer make chats fail on Ollama models without thinking levels**, such as qwen3.
  They now send no `reasoning_effort`, and a standalone agent's profile lists only Auto and Off.
- **When Ollama refuses a level the model lacks, the SDK sends the request once more without it**, and no level from
  that client after that. Other errors stay errors. Nothing is generated twice.
- **With thinking Off, qwen3:4b on Ollama no longer puts its reasoning into the answer.** The check marks it
  `thinks_when_off`, and Off sends no field.
- **The standalone page now says when two agent settings apply** (`docs/standalone.md`). The agent definition's
  `local_mcp_mode` and `local_skills_mode` apply only with a server. Without a server, `LocalProfileOptions` decides.
  Behaviour is unchanged.
- **The SBOM follows no named standard.** Earlier GitHub release pages should not have named one. It lists the
  package's own files, not the packages it depends on.
- **A fenced tool result now stays inside its fence when cut, previewed or read with `read_result`.** The SDK's cut
  note follows outside it.

### Known limitations

- **A machine policy's `server` that is not an http(s) address is ignored, with a warning** (`docs/machine-policy.md`).
  Then `standalone`, `mcp`, `skills` and `webSearch` are `allowed`, unless the policy sets them. Check
  `policy.warnings` after loading a policy.
- There is no UI package. An app draws its own interface. [docs/parity.md](docs/parity.md) lists every feature the
  Python SDK does not have.
- No option to trust one more certificate authority. For a server the operating system does not trust, pass an
  `httpx2` transport that trusts it (`transport=`), as `samples/livecheck_phases.py` does with `--ca`.
- The key store on macOS (the login keychain) has not been tested on a Mac.

Report a vulnerability to security@fadenstack.com, never in a public issue. Help: <https://fadenstack.com/support/> (German:
<https://fadenstack.com/de/support/>).

## [0.3.2] - 2026-12-07

The first release of the Python SDK, at the version of the TypeScript and .NET SDKs 0.3.2. It is 0.3.2rc2 with changes to
the documentation and more tests: no API, data field or default changes. Install it with `pip install fadenstack-sdk`.

### Security fixes

None.

### New

- The injection suite, in the SDK's own tests (`tests/agents/injection`): the corpus of attacks the TypeScript and .NET SDKs
  use, run through an MCP server's result, a web search result and a fenced document. It checks that the content stays
  fenced and that a call it asks for meets the same rules as any other call. It found nothing to fix. See
  [docs/testing.md](docs/testing.md#the-injection-suite).

The modules are listed under 0.3.2rc2 below.

### Fixed

None in the package. The documentation now says that the three SDKs agree under `on_missing: refuse`: content is refused,
before anything is inserted, when every marker of a layer it needs fails to prepare. The Python SDK did so from 0.3.2rc2; the
TypeScript and .NET SDKs do from 0.3.2. A test now checks that content is placed when another marker of the layer prepared it.

### Known limitations

- There is no UI package. The chat panel, the connection wizard, the Tools page, the skill editor and the settings controls of
  the other SDKs are not in it: an app draws its own over the same calls. [docs/parity.md](docs/parity.md) lists every feature
  the Python SDK does not have yet.
- No option to trust one more certificate authority (the .NET SDK's `TrustedCaCertificate`). The SDK trusts the operating
  system's certificates; for a server whose authority is not installed there, pass an `httpx2` transport that trusts it
  (`transport=`), as `samples/livecheck_phases.py` does with `--ca`.
- The key store on macOS (the login keychain) is not yet tested on a Mac.

Report a vulnerability to security@fadenstack.com, never in a public issue. Help: <https://fadenstack.com/support/> (German:
<https://fadenstack.com/de/support/>).

## [0.3.2rc2] - 2026-12-06

The first published version of the Python SDK: a pre-release, built against Fadenstack server 0.7.1 and 0.7.2. Install it by
its version (`pip install fadenstack-sdk==0.3.2rc2`). Names and behaviour may still change before 0.3.2. The tag v0.3.2rc1
exists, but its release stopped at a check of the build before anything was published: there is no 0.3.2rc1 package.

### Security fixes

None: this is the first published version.

### New

The package's modules:

- `fadenstack.client`: the connection to a Fadenstack server (`FadenstackClient`), sign-in with a password or by pairing,
  agent tokens and their stores, the chat client, the connection to your own model endpoint (`ModelEndpoint`, `EndpointCheck`),
  errors, governance notices and logging.
- `fadenstack.agents`: the governed agent runtime. The builder, sessions and the turn loop, host tools, tool modes and
  approvals, grants, the record of tool calls, local sessions, your data on the device (export and removal), Stop everything,
  and standalone mode on your own endpoint.
- `fadenstack.secrets` and the storage paths (`fadenstack.client.storage.paths`): protected storage of keys and sign-ins on the
  device, and the person's own folders for data, settings and logs.
- `fadenstack.skills`: Agent Skills on the device, the person's own and bundled ones.
- `fadenstack.mcp`: local MCP servers as tools, over HTTP and as programs the SDK starts, with the person's list, their policy
  and the checks on a program that changed.
- `fadenstack.provenance`: content marking, with the device's own signing in standalone mode.
- `fadenstack.maf`: the bridge to the Microsoft Agent Framework (`as_maf_agent`; needs the `maf` extra).
- `fadenstack.testing`: a fake Fadenstack server and a fake model endpoint, for tests.
- `samples/`: a console agent, a script on your own model, a short live check with the fake it runs against, and the .NET
  SDK's 32 live checks in phases (`livecheck_phases.py`).

### Fixed

None: this is the first published version.

### Known limitations

- A pre-release: names and behaviour may still change before 0.3.2.
- There is no UI package. The chat panel, the connection wizard, the Tools page, the skill editor and the settings controls of
  the other SDKs are not in it: an app draws its own over the same calls. [docs/parity.md](docs/parity.md) lists every feature
  the Python SDK does not have yet.
- No option to trust one more certificate authority (the .NET SDK's `TrustedCaCertificate`). The SDK trusts the operating
  system's certificates; for a server whose authority is not installed there, pass an `httpx2` transport that trusts it
  (`transport=`), as `samples/livecheck_phases.py` does with `--ca`.
- The key store on macOS (the login keychain) is not yet tested on a Mac.

Report a vulnerability to security@fadenstack.com, never in a public issue. Help: <https://fadenstack.com/support/> (German:
<https://fadenstack.com/de/support/>).
