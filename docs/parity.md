# Parity with the TypeScript and .NET SDKs

This page lists the features of the three SDKs side by side: one row per feature, with the name in the TypeScript SDK, in the .NET SDK and in the Python SDK. All three talk to the server on the same wire, and keep the same transcript format and the same event names, ids and fields in their logs. A Python app and a .NET app of one operating-system user also share the files the .NET SDK keeps (the sign-in, the sessions, the MCP servers, the skills), so an application behaves the same in each.

The table is for Python SDK 0.3.2, against Fadenstack server 0.7.1 and 0.7.2. The last column says what the Python SDK has:
- **yes:** the feature is there, and works as the other SDKs' does. The name follows if it is not the obvious one.
- **differs:** the feature is there and works another way. The text says how.
- **not yet:** the other SDKs have it, and the Python SDK is without it for now.
- **no:** the feature does not belong in a Python program, or the SDK has no such thing and does not plan one here. The text says why.

Python names are snake_case and use no `Async` suffix. Most options are keyword-only. Durations are `timedelta`s, where TypeScript has milliseconds and .NET has `TimeSpan`. There is no `signal` or `CancellationToken`: cancel the task.

## Client

| Feature | TypeScript | .NET | Python |
|---|---|---|---|
| A client for one agent | `FadenstackClient.forAgent({ serverUrl, agent, store })`, returns `{ client, tokens }` | `FadenstackClient.ForAgent(serverUrl, agent, out tokens, store)` | yes: `FadenstackClient.for_agent(server_url=..., agent=..., store=...)` returns `(client, tokens)` |
| Sign in with a login token | `AgentTokenProvider`, `signIn(loginToken, deviceLabel)` | `AgentTokenProvider`, `SignInAsync` | yes: `AgentTokenProvider.sign_in` |
| A login token from a password | `loginWithPassword` | `PasswordLogin.LoginAsync` | yes: `login_with_password` |
| Where the sign-in is kept | `MemoryTokenStore`, your own `TokenStore` | `FileTokenStore` (DPAPI on Windows), `MemoryTokenStore` | yes: `FileTokenStore` (`fadenstack.client.auth`, the .NET SDK's files), `MemoryTokenStore` (the default) |
| Sign in by pairing | `AgentPairing`: `start`, `wait`, `redeem` | `AgentPairing`: `StartAsync`, `WaitAsync`, `RedeemAsync` | yes: `AgentPairing` |
| Several agents with one approval | `PairingStart.agents`, `FadenstackPairingAgentError` | `PairingStart.Agents`, `FadenstackPairingAgentException` | yes |
| The sign-in page must be the server's own | `FadenstackPairingPageElsewhereError` | `FadenstackPairingPageElsewhereException` | yes: `FadenstackPairingPageElsewhereError` |
| Denied, expired, server too old | `FadenstackPairingDeniedError`, `...ExpiredError`, `...UnsupportedError` | the same ending in `Exception` | yes: the same names ending in `Error` |
| Is it a Fadenstack server | `checkServer({ server, fetch, signal, allowInsecureHttp })` | `ServerCheck.CheckAsync(server, http, allowInsecureHttp, trustedCaCertificate)` | differs: `check_server(server=..., transport=..., allow_insecure_http=...)`; no `trusted_ca_certificate` ([Connecting an agent](connecting.md)) |
| The connection wizard's view model | `ConnectionWizardViewModel` | `ConnectionWizardViewModel` | not yet: an app does the steps itself ([Connecting an agent](connecting.md)) |
| Plain chat completions | `FadenstackClient` without an agent | `FadenstackClient` without an agent | yes: `client.chat.complete`, `client.chat.stream` ([Plain chat completions](plain-api.md)) |
| The client's transport | `client.transport`, `FadenstackTransport` | `client.Transport`, `FadenstackTransport` | yes |
| No cookies, no redirects | The client sends no cookies and follows no redirect | The same | yes |

## Agents

| Feature | TypeScript | .NET | Python |
|---|---|---|---|
| The builder | `FadenstackAgent.createBuilder()` | `FadenstackAgent.CreateBuilder()` | yes: `FadenstackAgent.create_builder()` |
| Dependency injection | None | `AddFadenstackAgent` | no: there is no container; create the agent where the program starts ([Hosting](hosting.md)) |
| A turn | `startSession`, `openSession`, `stream`, `send` | `StartSessionAsync`, `OpenSessionAsync`, `StreamAsync`, `SendAsync` | yes: `start_session`, `open_session`, `session.stream`, `session.send` |
| Events of a turn | `{ type: "text" }`, `{ type: "tool_started" }`... | `TextDelta`, `ToolCallStarted`... | yes: `TextDelta`, `ToolCallStarted`... in `fadenstack.agents.events`, with a `type` as well |
| The request was made smaller | `context_trimmed` | `ContextTrimmed` | yes: `ContextTrimmed` |
| Stopping a turn | An `AbortSignal` | A `CancellationToken` | differs: cancel the task, or call `session.stop()` |
| Attachments, pictures, skills | `MessageAttachment`, `SendOptions` | `MessageAttachment`, `SendOptions` | differs: `MessageAttachment`, and the keyword options `attachments` and `skills` of `send` and `stream` |
| Model rounds, history budget | `useMaxRounds`, `useHistoryBudget` | `UseMaxRounds`, `UseHistoryBudget` | yes: `use_max_rounds`, `use_history_budget` |
| Reporting to the server | `useEventReporting`, `describeApp` | `UseEventReporting`, `DescribeApp` | yes: `use_event_reporting`, `describe_app` |
| What the app reports about the device | `describePlugins`, `ManifestDevice`, `DEVICE_LIMITS`; no MCP programs | `DescribePlugins`, `ManifestDevice`, `ManifestMcpProgram`, `DeviceLimits` | yes: `describe_plugins`, `ManifestDevice`, `ManifestMcpProgram`, `DEVICE_LIMITS` |
| Outcomes, notices and errors | `AgentResult`, `FadenstackError` | `AgentResult`, `FadenstackException` | yes: `AgentResult`, `FadenstackError` ([Outcomes and errors](outcomes.md)) |
| The user's language | `agent.setUserLanguage(tag)` | `agent.SetUserLanguageAsync(tag)` | yes: `await agent.set_user_language(tag)` |
| How long the agent thinks | `useReasoning(effort)`: `none`, `minimal`, `low`, `medium`, `high`, `xhigh` | `UseReasoning(ReasoningEffort)`: `None`, `Low`, `Medium`, `High`, `ExtraHigh` | yes: `use_reasoning`, `ReasoningEffort` with `MINIMAL`, sent as set |
| The levels a person picks | `ReasoningLevel`, `agent.reasoningChoices`, `setReasoning` | `ReasoningLevel`, `agent.ReasoningChoices`, `SetReasoningAsync` | yes: `ReasoningLevel`, `agent.reasoning_choices`, `set_reasoning`; the pick is the .NET SDK's file |
| The server's cap, `ui.reasoning.max` | `minimal` caps at none, `max` sets no cap | The same | yes |
| Stop everything | `agent.stopAll()`, `FadenstackAgent.stopAll(agents)` | `agent.StopAllAsync()`, `FadenstackAgent.StopAllAsync(agents)` | yes: `agent.stop_all()`, `FadenstackAgent.stop_all_agents(agents)` ([Stop everything](stop-everything.md)) |
| The off-switch | `turnedOff`, `onTurnedOffChange`, `checkAgain()`, `ErrorCodes.agentDisabled` | `TurnedOff`, `TurnedOffChanged`, `CheckAgainAsync()`, `ErrorCodes.AgentDisabled` | yes: `agent.turned_off`, `on_turned_off_change`, `check_again()`, `ErrorCodes.AGENT_DISABLED` |
| Stages | `addChatStage`, `addToolStage`, `StageOrder` | `AddChatStage`, `AddToolStage`, `StageOrder` | yes: a chat stage wraps a `ChatStreamer` ([Extending](extending.md)) |
| Modules | `FadenstackModule`, `use` | `IFadenstackModule`, `Use` | yes: a `Protocol`, `use` |
| Required client modules | `required_client_modules` | `required_client_modules` | yes |
| Tool services | `addToolService(key, factory)`, `context.services.get(key)` | `AddToolService<T>(factory)`, `GetService<T>()` | yes: `add_tool_service(key, factory)`, `context.services.get(key)`; a typed key, `tool_service_key` |
| Renderers | `AgentEventRenderer`, `partRenderers` | None | no: there is no chat panel ([The chat panel](chat-panel.md)) |
| Hosting | None | The host builder | differs: scripts, services and desktop programs ([Hosting](hosting.md)) |

## Tools and approvals

| Feature | TypeScript | .NET | Python |
|---|---|---|---|
| Host tools | `defineTool({ ..., toolClass })`, `addTools` | `[AgentTool(ToolClass.Read)]`, `AddTools` | differs: `define_tool(..., tool_class=...)`, `add_tools`; no attribute on a method |
| Tool classes and modes | `ToolClass`, `ToolMode` | `ToolClass`, `ToolMode` | yes: `ToolClass`, `ToolMode` (`off`, `read_only`, `ask`, `auto`, `bypass`) |
| Approvals | `ApprovalHandler`, `ApprovalDecision` | `IApprovalHandler`, `ApprovalDecision` | yes: `use_approvals(handler)`, `ApprovalDecision` |
| The request names its session | `ApprovalRequest.sessionId` | `ApprovalRequest.SessionId` | yes: `session_id` |
| Allow always | `ApprovalStore`: `IndexedDbApprovalStore`, `MemoryApprovalStore` | `IApprovalStore`, `FileApprovalStore` | yes: `FileApprovalStore` (the .NET SDK's files), `MemoryApprovalStore` |
| Approvals keyed by source, sealed | `StoredApproval.source`, `server`; IndexedDB seals with a WebCrypto key | `StoredApproval.Source`, `Server`; an HMAC | yes: sealed with an HMAC, as .NET |
| A grant for a time | `ApprovalDecision.approveFor(duration)` | `ApprovalDecision.ApproveFor(duration)` | yes: `approve_for(duration)` |
| A grant for a stretch of work | `session.offerWork(places)`, `GrantPlace` | `session.OfferWorkAsync(places)`, `GrantPlace` | yes: `session.offer_work(places, reason)`; the SDK has no built-in place resolver ([Hosting](hosting.md)) |
| Grants the server holds | `agent.grants` | `agent.Grants` | yes: `agent.grants` |
| Bypass | `session.startBypass()`, `usePermissionMode("bypass")` | `session.StartBypassAsync()`, `UsePermissionMode` | yes: `session.start_bypass()`, `use_permission_mode` |
| The second sign-in | `useStepUpHandler`, `browserStepUp()` | `UseStepUpHandler`, `IStepUpHandler` | yes: `use_step_up_handler`, `StepUpHandler` |
| Keeping a grant from running unattended | `GrantLifecycle` | `GrantLifecycle` | yes |
| The approval floor | `ApprovalFloor` | `ApprovalFloor` | yes: `ApprovalFloor` ([Approvals](approvals.md)) |
| A reason for declining | `ApprovalDecision.deny(reason)`, `MAX_REASON_CHARS` | `ApprovalDecision.Deny(reason)`, `MaxReasonChars` | yes |
| The approval broker | `ApprovalBroker` | `ApprovalBroker` | no: there is no chat panel; your handler routes requests ([Tools and approvals](tools.md)) |
| Host commands | `invokeTool`, `streamTool` | `InvokeToolAsync`, `StreamToolAsync` | yes: `session.invoke_tool`, `session.stream_tool` ([Host commands](host-commands.md)) |
| Fresh policy for host calls | `requireHostToolPolicyChecks`, `checkHostTool` | `RequireHostToolPolicyChecks`, `CheckHostToolAsync` | differs: `require_host_tool_policy_checks`; the wire call is `client.agent.check_host_tool`, not a method of the agent |
| The organisation's tools | `listTools` | `ListToolsAsync` | yes: `agent.list_server_tools()` |
| Tool sources that change | `ChangingToolSource` | `IChangingToolSource` | yes: `ChangingToolSource` |
| Tools in scope per conversation | `ToolScope` | `IToolScope` | yes: `ToolScope` |
| Tools on request, `find_tool` | `OnRequestTools` | `LocalMcpModule` | yes: `OnRequestTools` ([Local tools](local-tools.md)) |
| The SDK's own tool names | `RESERVED_TOOL_NAMES` (six: `find_tool`, `load_skill`, `read_skill_resource`, `run_skill_script`, `web_search`, `read_result`); refused with `TypeError` | `AgentTool.ReservedNames`; refused with `ArgumentException` | yes: `RESERVED_TOOL_NAMES`, the same six; refused with `ValueError` |
| A source's tool whose name is taken | Left out, logged (event 2017) | The same | yes: event 2017 (a reserved name is event 2016) |
| Open-world calls ask below Auto | `decideTool`, `OPEN_WORLD_ENFORCED` | `ToolModes.Decide`, `OpenWorldEnforced` | yes: `decide_tool`, `OPEN_WORLD_ENFORCED` |
| Tools that make pictures | `makesPictures`, `agent.imagesAvailable` | `MakesPictures`, `ImagesAvailable` | yes: `makes_pictures`, `agent.images_available` |
| The web search tool | `webSearchModule`, `IndexedDbWebSearchStore`, `MemoryWebSearchStore` | `WebSearchModule`, `WebSearchStore` | yes: `web_search_module`, `FileWebSearchStore`, `MemoryWebSearchStore` ([Pictures and web search](web-search.md)) |
| Fencing content you did not write | `fenceUntrusted`, `cleanUntrusted` | `UntrustedContent.Fence`, `Clean` | yes: `fence_untrusted`, `clean_untrusted` |
| Ids for empty or repeated call ids | `fs-{turn}-{round}-{index}` | The same | yes |
| Delegation between agents on one device | None | `Fadenstack.Agents.Delegation` (a preview) | no: the Python SDK has no delegation |
| Reading back a tool result | `read_result` | `read_result` | yes |
| The record of tool calls | `agent.verifyAudit()`, `exportAudit("csv" or "html")` | `agent.VerifyAuditAsync()`, `ExportAuditAsync(format, stream)` | yes: `agent.verify_audit()`, `agent.export_audit(...)`, `use_audit_log` ([Record of tool calls](audit-log.md)) |

## MCP servers

| Feature | TypeScript | .NET | Python |
|---|---|---|---|
| The module | `mcpModule(options)` (`mcp.local`) | `LocalMcpModule`, `AddLocalMcp` | yes: `mcp_module(...)`, `McpModule` (`mcp.local`), the extra `mcp` ([Local MCP servers](local-mcp.md)) |
| Servers over HTTP | Streamable HTTP, MCP 2026-07-28, falling back to 2025-11-25 | `LocalMcpServer.Http` | yes: `McpAppServer`, `module.add` |
| Servers that start a program | No: a browser starts no program | `LocalMcpServer.Stdio` | yes: `module.add_program` |
| Other transports | None | `LocalMcpServer.FromTransport` | no: HTTP and programs only |
| The hint rule | `toolClassFor` | `McpToolHints` | yes: `tool_class_for`, `McpToolHints` |
| The person's servers | `McpServerStore` in IndexedDB | `McpServerStore` in a file | yes: `FileMcpServerStore` in the .NET SDK's file, `MemoryMcpServerStore` |
| Import a pasted configuration | `importConfig`, `parseMcpConfig`: programs are listed as not possible | The desktop's `McpImport` | differs: `import_config`, `parse_mcp_config`; a program comes in off, as in .NET |
| Import other apps' files | None | `McpImporter` | yes: `McpImporter` |
| The scan | None | `McpScanner` | yes: `McpScanner` (loopback only; see [The scan](local-mcp.md#the-scan)) |
| Plain http to the local network | A name decides by its form | The addresses a name resolves to decide | differs: as .NET, a name is resolved; the connection is not held to the checked address |
| The plain-http switch and its audit log | `setPlainHttpInLan`, `store.audit()` | `McpHost.SetPlainHttpInLanAsync`, `McpHost.AuditLog` | yes: `set_plain_http_in_lan`, `store.audit()` |
| How a program starts | None | `McpStart`: no shell; `.cmd` and `.bat` refuse a shell character | differs: the same rules; the batch file's path is checked too, and `cmd.exe` runs without `/d` |
| The program is pinned | None | `McpProgramPin`, "Use the new program" | yes: `McpProgramPin`, `confirm_new_program`; a test of a changed server starts nothing |
| Programs in the manifest | None | `ManifestMcpProgram` | yes: `module.mcp_programs()` |
| The person's list shared by several apps | A `BroadcastChannel` in one origin | A lock file and a watcher | yes: a lock file; the module follows the file |
| The Tools view's contract | `LocalToolsCatalog`, `McpToolsCatalog` | `ILocalToolsCatalog`, `McpToolsCatalog` | yes: `LocalToolsCatalog`, `McpToolsCatalog` |
| The Tools page | `ToolsPage` | `ToolsView` | not yet: there is no UI package; your app draws the page over `McpToolsCatalog` |
| Retries of a stopped program | None | At most three | yes: `MAX_RECONNECTS` |
| An MCP server's questions | The client declares no elicitation | Passed to the app | no: the Python client declares no elicitation, so a server cannot ask ([Approvals](approvals.md)) |
| Roots | None | `McpRootsSource` | not yet: `McpHost` keeps the folders, but no program is told them |

## Skills

| Feature | TypeScript | .NET | Python |
|---|---|---|---|
| The module | `skillsModule`, `@fadenstack/skills` | `SkillsModule`, `Fadenstack.Skills` | yes: `skills_module`, `SkillsModule` ([Skills](skills.md)) |
| The loader | The SDK's own | Microsoft Agent Framework's `AgentSkillsProvider` | differs: the SDK's own, with the same two tools, arguments and answers |
| The person's skills | In a store in IndexedDB | In folders in the person's folder | yes: `FolderSkillStore`, the same folders as .NET |
| Bundled skills | `SkillsOptions` | `SkillsOptions` | yes: `bundled=[...]` |
| Further folders of skills | None | `SkillsOptions.Folders` | not yet |
| The local skills policy | `LocalSkillsPolicy` | `ILocalSkillsPolicy` | yes: `LocalSkillsPolicy` |
| The skill workshop | `SkillWorkshop` | `SkillWorkshop` | yes: `skills.workshop()` |
| Import and export as a zip | A zip only: a browser has no folder | A folder or a zip | differs: a zip only, as in the TypeScript SDK |
| The skill editor's view models | `SkillLibraryViewModel`, `SkillEditorViewModel` | The same in `Fadenstack.UI.Skills` | not yet: there is no UI package |
| Draft a skill from a chat | `SkillDraftViewModel` | `SkillDraftViewModel` | not yet |
| Scripts | Never run | Never run | yes: never run |

## Provenance

| Feature | TypeScript | .NET | Python |
|---|---|---|---|
| The module | `@fadenstack/provenance` | `Fadenstack.Provenance` | yes: `provenance_module` in `fadenstack.provenance` ([Marking AI-generated content](provenance.md)) |
| Tools that write content people read | `output` on a tool, `provenanceOf(context).place()` | `[Emits]`, `IProvenance.PlaceAsync` | yes: `output=ToolOutput(...)` on a tool, `place()` |
| Sinks and built-in markers | `html-attribute`, `front-matter`, `unicode-text`... | The same | yes: the same markers; `HtmlAttributeMarker` |
| Records signed on the device | `LocalProvenanceBackend`, `DeviceSigner`: a WebCrypto key | `LocalProvenanceBackend`, `DeviceSigner`: the OS key store | yes: `LocalProvenanceBackend`, `DeviceSigner` (the .NET SDK's key and log) |
| The endpoint's watermark | `report.watermark`, `endpointMarking` | `report.Watermark`, `EndpointMarking` | yes: `TextWatermark`, `EndpointMarking` |
| Copying an answer | `agent.markCopy` | `agent.MarkCopyAsync` | yes: `agent.mark_copy`, `AnswerCopyMarker` |
| A saved chat | The chat export carries front matter | None | not yet: there is no chat export |
| Table copy | `markdownToHtml`, `tableToTsv` (`@fadenstack/ui`) | `MarkdownSerializer.MarkdownToHtml`, `TableToTsv` | not yet: an app builds its own text and HTML for `mark_copy` |
| Receipts | `AgentResult.receipts` | `AgentResult.Receipts` | yes |
| Reading marks and Office anchors | Yes | Yes | yes ([Provenance](provenance.md#reading-marks)) |
| A test stand-in for a tool that places content | `PassThroughProvenance`, `provenanceServices` | `PassThroughProvenance` | not yet: a test adds the mark itself ([Testing without a server](testing.md)) |

## Standalone mode

| Feature | TypeScript | .NET | Python |
|---|---|---|---|
| The person's own endpoint | `useEndpoint(endpoint, report?)` | `UseEndpoint(ModelEndpoint, EndpointReport?)` | yes: `use_endpoint` ([Standalone mode](standalone.md)) |
| Any chat client as the model | `useChatStreamer(streamer)` | `UseChatClient(IChatClient)` | yes: `use_chat_streamer(streamer)` |
| The agent's definition | `useLocalProfile(AgentDefinition.fromJson(json), ...)` | `UseLocalProfile(...)` | yes: `use_local_profile(definition, ...)`, `AgentDefinition.from_json` |
| The agent as a Microsoft Agent Framework agent | None | `FadenstackAgent : AIAgent` | yes: `as_maf_agent` in `fadenstack.maf` ([Interop](interop.md#microsoft-agent-framework)) |
| The machine policy | `MachinePolicy.from`, `fromJson` | `MachinePolicy.Load`, `FromJson` | yes: `MachinePolicy.load`, `from_json`, `from_`; `use_machine_policy` ([Machine policy](machine-policy.md)) |
| How the agent is connected | `agent.connection`, `serverClient`, `endpointUrl` | `agent.Connection`, `ServerClient`, `EndpointUrl` | yes: `agent.connection`, `server_client`, `endpoint_url` |
| The endpoint and its dialect | `ModelEndpoint`, `EndpointDialect`, `EndpointPreset` | The same | yes |
| The endpoint as a chat client | `DirectChatClient` | `DirectChatClient` | yes |
| The endpoint check and its report | `EndpointCheck.run`, `EndpointReport` | `EndpointCheck.RunAsync`, `EndpointReport` | yes: `EndpointCheck.run`, `EndpointReport` |
| Looking for local servers | None | `EndpointCheck.FindLocalAsync` | not yet: the check covers the one address it is given |
| Plain http in the local network | `allowPlainHttpInLan`; a name decides by its form | `AllowPlainHttpInLan`; the addresses decide | differs: `allow_plain_http_in_lan`; the addresses a name resolves to decide, as .NET |
| Where an endpoint points | `EndpointCheck.placeOf(url)` | `EndpointCheck.PlaceOfAsync` | yes: `EndpointCheck.place_of` |
| Redirects | One to the same origin is followed, at most three (Node) | The same | yes: no cookies and no automatic redirects; one to the same origin is followed, at most three; any other is refused with the code `redirect` ([Standalone mode](standalone.md)) |
| Errors | `EndpointKeyRejectedError`... | `EndpointKeyRejectedException`... | yes: the names ending in `Error` |
| Endpoint watermarks, no server | `ChatOptions.unread`, `agent.endpointWatermark` | `FadenstackChatOptions.Unread`, `EndpointWatermark` | yes: `ChatOptions.unread`, `agent.endpoint_watermark` |

## Device data

| Feature | TypeScript | .NET | Python |
|---|---|---|---|
| Session store | `IndexedDbSessionStore`, `MemorySessionStore` | `ISessionStore`: files per user | yes: `FileSessionStore`, `MemorySessionStore`; the .NET SDK's files ([Sessions on the device](sessions.md)) |
| Encryption | A WebCrypto key, one per user | DPAPI or the OS key store | yes: DPAPI on Windows; owner-only files elsewhere, or the OS key store with `use_os_key_store` |
| Retention | `SessionRetention`, `useSessionRetention` | `SessionRetention`, `UseSessionRetention` | yes: `SessionRetention`, `use_session_retention` |
| Chat retention, the person's choice | `ChatRetentionSettingsViewModel` | `ChatRetentionSettingsViewModel` | differs: `agent.chat_retention`, `set_chat_retention`; no view model |
| The record of tool calls on disk | `IndexedDbAuditLog`, `MemoryAuditLog` | `FileAuditLog`, `MemoryAuditLog` | yes: `FileAuditLog`, `MemoryAuditLog` |
| Export my data | `exportMyData({ scope })`, an object | `ExportMyDataAsync(stream, scope)`, a ZIP | differs: a ZIP written to a file object, as .NET |
| Delete my data | `deleteMyData({ scope })` | `DeleteMyDataAsync(scope)` | yes: `await agent.delete_my_data(MyDataOptions(...))` |
| Per-app data rights | `scope: "thisApp"` or `"allApps"`, `myDataApps()` | `DataScope`, `MyDataAppsAsync()` | yes: `DataScope`, `my_data_apps()` |
| Folders of its own in the person's folder | None: a browser has no folders | `UsePersonFolders` | not yet: `use_person_folders`; `use_host_data` and `use_host_data_removal` are there for stores the SDK does not keep |
| A write lease on a document | None | `leases/` | not yet |
| The device agent registry | None | `DeviceAgentRegistry` | yes: `DeviceAgentRegistry` in `fadenstack.agents.registry` |
| Content logging for a time | `startContentLogging(ms)` | `StartContentLogging(TimeSpan)` | yes: `agent.start_content_logging(timedelta)` ([Interop](interop.md#content-logging)) |
| A program's pin | None | `McpServerEntry.ProgramPin` | yes ([Local MCP servers](local-mcp.md#the-program-is-pinned)) |
| Content-free logs | `useLogging(FadenstackLogger)` | `UseLogging(ILoggerFactory)` | yes: `use_logging`; the same event ids and fields |
| A log on the device | `useBrowserLog`, IndexedDB | `FadenstackFileLoggerProvider` | differs: `use_browser_log(FileLog(...))`, rolling files in the .NET SDK's log folder |
| Traces and metrics | None | `FadenstackTelemetry` | not yet |
| Everything kept on the device | [Data on the device](../typescript/data-on-device.md) | [Data on the device](../dotnet/data-on-device.md) | yes: [Data on the device](data-on-device.md) |

## UI

| Feature | TypeScript | .NET | Python |
|---|---|---|---|
| The chat view model | `AgentChatViewModel` in `@fadenstack/ui` | `AgentChatViewModel` in `Fadenstack.UI` | no: there is no UI package ([The chat panel](chat-panel.md)) |
| The skins | `@fadenstack/ui-react`, `@fadenstack/ui-vue`, `@fadenstack/ui-web` | `Fadenstack.UI.Wpf`, `Fadenstack.UI.Avalonia` | no |
| The connection wizard | `ConnectionWizardViewModel` | `ConnectionWizardViewModel` | not yet |
| Host commands in the panel | `invokeTool`, `beforeCommand`, `afterCommand` | `InvokeToolAsync`, `BeforeCommand`, `AfterCommand` | no: wrap `session.invoke_tool` ([Host commands](host-commands.md)) |
| A gate on running turns | `turnGate` | `AgentChatOptions.TurnGate` | no: limit running turns in your own code |
| Answers without an AI mark | `showUnmarkedNotice` | `TellUnmarked` | no: the app draws its own notice |
| The "Your data" control | `MyDataSettingsViewModel` | `MyDataSettingsViewModel` | not yet: the calls are there, the control is not |
| The stop-everything button | `StopEverythingViewModel` | `StopEverythingViewModel` | not yet: the calls are there, the control is not |
| The web search settings | `WebSearchSettingsViewModel` | `WebSearchSettingsViewModel` | not yet |
| Content logging's band and settings | `ContentLoggingSettingsViewModel` | `ContentLoggingSettingsViewModel` | not yet: `agent.content_logging` is there |
| Report a problem | `chat.openReportProblem()` | The sheet over the chat | no: `is_support_email` and the machine policy's `support_email` are there |
| Languages | English, German, French, Spanish, Simplified Chinese | The same | no: the SDK ships no panel texts; the provenance marks' titles are in the built-in languages |

## Interop

| Feature | TypeScript | .NET | Python |
|---|---|---|---|
| AG-UI events | `agUiEvents`, `agUiJson` | `AgUiEvents.From`, `AgUiJson` | yes: `ag_ui_events`, `ag_ui_json`; the same JSON ([Interop](interop.md#ag-ui-events)) |
| Hooks | `AgentHooks`, `addHooks(hooks, order)`, `toolHook` | `IAgentHooks`, `AddHooks`, `ToolHookVerdict` | yes: `AgentHooks`, `add_hooks(hooks, order)`, `ToolHook` |
| Hooks: the approval card | `approvalRequested`, `approvalDecided` | `IAgentApprovalHooks` | yes: `approval_requested`, `approval_decided` |
| Model-call hooks see content | `useHookContent()` | `UseHookContent()` | yes: `use_hook_content()`, only while content logging is on |
| OpenTelemetry | Later | `UseOpenTelemetry(...)`, opt-in | not yet |
| Microsoft Agent Framework | None | `FadenstackAgent : AIAgent`, `ContextProviderAdapter` | yes: `as_maf_agent`, `ContextProviderAdapter` in `fadenstack.maf` |
| The injection suite | `packages/agents/test/injection` | `Category=Injection` | yes: `tests/agents/injection`, the same corpus; no image check, as there is no chat panel ([Testing without a server](testing.md#the-injection-suite)) |

## Tests and samples

| Feature | TypeScript | .NET | Python |
|---|---|---|---|
| A fake server | `@fadenstack/testing`: `FakeGateway` | None | yes: `fadenstack.testing`: `FakeGateway` ([Testing without a server](testing.md)) |
| The live check | `samples/livecheck.mjs` | `Fadenstack.Samples.LiveCheck` | see [Samples](samples.md) |
| Console and panel samples | None | `Fadenstack.Samples.Console`, `Fadenstack.Samples.Wpf` | see [Samples](samples.md) |
