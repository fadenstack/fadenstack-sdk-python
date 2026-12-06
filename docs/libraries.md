# Libraries

This page covers the SDK's eight packages: what each is for, what it needs, and which extras to install for what you build. All of them ship in one distribution, `fadenstack-sdk`, with one version. You import it as `fadenstack`. The SDK is not on PyPI yet; see [Install](index.md#install).

## What each package is for

| Package | Use it to | Main exports |
|---|---|---|
| `fadenstack.client` | Talk to the server without an agent loop: plain chat completions, signing in, the agent's profile and events, typed errors. The base of the others. | `FadenstackClient`, `AgentTokenProvider`, `AgentPairing`, `login_with_password`, `FadenstackError` and its subclasses, `FadenstackLogger`, `AgentResource` |
| `fadenstack.agents` | Run an agent on the device: the builder, the tool loop, tool classes and modes, approvals, grants, sessions, outcomes, stages and modules. | `FadenstackAgent`, `AgentBuilder`, `ChatSession`, `define_tool`, `ApprovalDecision`, `StageOrder`, `FileSessionStore`, `OnRequestTools` |
| `fadenstack.secrets` | Keep secrets on the device: the Windows data protection API, the macOS Keychain, the Linux Secret Service, or owner-only files. The agent's stores use it. | `SecretProtector`, `use_os_key_store`, `default_protector` |
| `fadenstack.testing` | Test an agent without a server: a fake server with a scripted model, a fake for grants, an OpenAI-compatible fake endpoint, helpers to run a tool by hand. Use it in your tests. | `FakeGateway`, `FakeGrants`, `OpenAiFake`, `tool_context` |
| `fadenstack.provenance` | Mark what the agent's tools write as made with AI: `place()`, markers for the places the content lands, signed records, placement reports. Added to the builder as a module. | `provenance_module`, `Provenance`, `provenance_of`, `ProvenanceReader` |
| `fadenstack.skills` | Give the agent the person's own skills and the app's bundled ones: `load_skill` and `read_skill_resource`, the person's skills in files. Added to the builder as a module. See [Skills](skills.md). | `skills_module`, `FolderSkillStore`, `MemorySkillStore` |
| `fadenstack.mcp` | Let the person attach their own MCP servers, over HTTP or as programs the SDK starts, under the SDK's rules. Added to the builder as a module. See [Local MCP servers](local-mcp.md). | `mcp_module`, `McpModule`, `McpToolsCatalog`, `FileMcpServerStore` |
| `fadenstack.maf` | Use the agent as a Microsoft Agent Framework agent, or call it from a framework context provider. See [Interop](interop.md). | `as_maf_agent`, `FadenstackMafAgent`, `ContextProviderAdapter` |

[Testing without a server](testing.md) covers `fadenstack.testing`, and [Marking AI-generated content](provenance.md)
covers `fadenstack.provenance`.

## What depends on what

- `agents` builds on `client` and `secrets`.
- `provenance`, `skills` and `mcp` build on `agents` and `client`.
- `testing` builds on `client`, and on `agents` for its tool helpers.
- `maf` builds on `agents`.
- `mcp` also needs the `mcp` package, and `maf` needs the Microsoft Agent Framework. Install them with the extras `mcp` and `maf`. Importing `fadenstack.maf` without its extra raises an `ImportError`.

The extra `testing` adds nothing: `fadenstack.testing` needs no more than the core install.

## What the SDK installs

These are the packages the SDK's code imports, with their licences, from the installed packages' metadata. Each brings dependencies of its own, which keep their own licences. The SDK itself is Apache-2.0. The file `THIRD-PARTY-NOTICES` in the repository lists the packages with their versions and copyright lines.

| Package | Used for | Licence | Installed |
|---|---|---|---|
| `httpx2` | HTTP: the client, sign-in, local MCP servers over HTTP | BSD-3-Clause | Always |
| `pydantic` | The wire models | MIT | Always |
| `cryptography` | Encrypting files, signatures for records | Apache-2.0 OR BSD-3-Clause | Always |
| `secretstorage` | The Linux Secret Service, after `use_os_key_store` | BSD-3-Clause | On Linux only |
| `mcp` | Talking to MCP servers | MIT | With the extra `mcp` |
| `agent-framework-core` | The Microsoft Agent Framework | MIT | With the extra `maf` |

On Windows the SDK uses the system's own data protection API, and on macOS the system's Keychain, with no package of its own for them.

## Which to add

| You build | Install | Import |
|---|---|---|
| A script or a service that chats with an agent | `fadenstack-sdk` | `fadenstack.client`, `fadenstack.agents` |
| An agent whose tools write content people read | `fadenstack-sdk` | and `fadenstack.provenance` |
| An agent that uses the person's own skills | `fadenstack-sdk` | and `fadenstack.skills` |
| An agent that uses the person's own MCP servers | `fadenstack-sdk[mcp]` | and `fadenstack.mcp` |
| An agent inside a Microsoft Agent Framework application | `fadenstack-sdk[maf]` | and `fadenstack.maf` |
| An agent on the person's own AI server, with no Fadenstack server | `fadenstack-sdk` | `fadenstack.client`, `fadenstack.agents`; see [Standalone mode](standalone.md) |
| Tests | `fadenstack-sdk` | `fadenstack.testing` |
| Plain chat completions without an agent | `fadenstack-sdk` | `fadenstack.client` only; see [Plain chat completions](plain-api.md) |

There is no chat panel, view model or connection wizard package: see [The chat panel](chat-panel.md).

## Building a library on the SDK

A library that builds on the SDK, such as a shared set of host tools or a module, is a package of its own:

- Depend on `fadenstack-sdk`, with the extras you use, and let the application's own install choose the version, so the application and your library share one copy.
- A module is an object with a `name` and a `configure(builder)` method; see [Extending](extending.md).
- The SDK's types are annotated and ship with a `py.typed` marker. Do the same, so type checkers read your library's types.
- The SDK runs on Python 3.11 or later on Windows, macOS and Linux, and is asynchronous. A library that hands out tools should write them as plain functions or coroutine functions, which the agent runs either way.

The .NET SDK has to target `netstandard2.0` and `net8.0` for a library; the Python package has no such split, so
there is nothing to match.
