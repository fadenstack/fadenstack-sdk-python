# Standalone mode

In standalone mode an agent has no Fadenstack server. It talks to the person's own AI server, any server that speaks the
OpenAI chat completions API (Ollama, LM Studio, vLLM, SGLang, llama.cpp, LiteLLM, OpenRouter, an OpenAI-compatible cloud).
The agent's definition, its tools, its approvals and its chats all stay on the device. The TypeScript and .NET SDKs have the same mode
([Parity](parity.md#standalone-mode)).

```python
from fadenstack.agents import AgentDefinition, FadenstackAgent
from fadenstack.client import EndpointDialect, ModelEndpoint

agent = (
    FadenstackAgent.create_builder()
    .use_endpoint(
        ModelEndpoint(
            base_url="http://localhost:11434/v1",
            model="qwen3:14b",
            dialect=EndpointDialect.OLLAMA,
            # key: a TokenProvider over the app's own key store; leave it out for a server without a key
        )
    )
    .use_local_profile(AgentDefinition.from_json(definition_json))
    .build()
)
```

The Python SDK has no connection wizard yet, so an application does the steps below itself. [Connecting an agent](connecting.md) says which
parts of the SDK to use.

## The model

- `use_endpoint(endpoint, report=None)` makes the person's endpoint the model. `report` is the endpoint check's result, if the
  app kept one: it says whether the model sees pictures.
- `use_chat_streamer(streamer)` makes any `ChatStreamer` the model instead, for an app that has its own client. The agent
  does not close it. A machine policy that lists endpoints refuses it, because it names none.
- Both need `use_local_profile`, and neither goes with `use_server` or `use_client`. `build()` raises a `RuntimeError` if you mix them.
- The [machine policy](machine-policy.md) can forbid standalone (`standalone`), allow only listed endpoints
  (`endpoints`) and forbid plain http in the local network (`plain_http`). `build()` raises `MachinePolicyError` for what it
  forbids.

## The agent's definition

`AgentDefinition.from_json(json)` reads the app's own definition, in the shape of the server's agent body. It takes the text, or a mapping that you have parsed already. It stands in
for the server's profile:

| Field | Meaning |
|---|---|
| `slug` | Required: lower-case letters, digits and inner hyphens, at most 64 characters. The agent's data is kept under it. |
| `name`, `description` | The agent's name (the slug when there is none) and a description. |
| `version.instructions` | The agent's own instructions. The person's own instructions, if any, come after them. |
| `version.host_tool_contract` | The host tools the agent may offer, each with its class (`risk`). A tool with no `risk`, or an unknown one, is unclassified and asks every time. |
| `version.local_mcp_mode`, `version.local_skills_mode` | `allow` or `disable`. Anything else is `disable`. They apply only with a server. Without a server, `LocalProfileOptions.local_mcp` (off by default) and `local_skills` (on by default) decide. |
| `version.ui` | The greeting, suggestions and the rest of the interface settings. |

`model_alias` is ignored. Every other field is kept, so a definition from a newer app reads and writes back whole.

`use_local_profile(definition, own_instructions=None, options=None)` takes the person's settings as `LocalProfileOptions`:
`local_mcp` (off by default), `local_skills` (on by default), `vision` (the person's word on pictures) and `language_store`.
The machine policy narrows them.

## The endpoint

A `ModelEndpoint` has these options, all keyword-only:

| Field | Meaning |
|---|---|
| `base_url` | The base, with `/v1`: `http://localhost:11434/v1`. It has no query, fragment, user name or password. |
| `model` | The model's id on that server. `ChatOptions.model` overrides it per request. |
| `key` | A `TokenProvider` that gives the key when a request needs it, for example `StaticTokenProvider`. The SDK does not store a key. |
| `dialect` | What the server expects where servers differ. The default is `EndpointDialect.OPEN_AI_COMPATIBLE`. |
| `allow_plain_http_in_lan` | The person's opt-in for plain http to the local network (see below). |
| `plain_http_forbidden` | Set by the machine policy when it forbids plain http. `use_machine_policy` sets it for you. |
| `timeout`, `stream_idle_timeout` | How long a request may take, and how long a stream may send nothing, as `timedelta`s. Both default to 5 minutes. |
| `transport`, `logger` | Your own `httpx2.AsyncBaseTransport` (tests, a proxy) and a logger. The logger sees the method, route, status and duration, never content or the key. |
| `resolve` | How a host name is turned into addresses, for the plain-http rules. The system resolver by default; tests pass their own. |

**Dialects.** An `EndpointDialect` says how a request is written: the length field (`max_tokens` or
`max_completion_tokens`), the thinking switch, whether a stream asks for usage figures, the header for the key
(`Authorization: Bearer` or `api-key`), and how the server's text watermark is asked for or switched off. Built in:
`OPEN_AI_COMPATIBLE`, `OPEN_AI`, `AZURE_OPEN_AI`, `OLLAMA`, `LM_STUDIO`, `VLLM`, `SGLANG`, `LLAMA_CPP`, `LITE_LLM`, `OPEN_ROUTER`
and `MISTRAL`. `EndpointDialect.named(name)` finds one; a dialect is a frozen dataclass, so
`dataclasses.replace(EndpointDialect.SGLANG, request_watermark=False)` makes a variant.

**Presets.** An `EndpointPreset` is a ready-made endpoint: an id, the usual base, the dialect, and whether it needs a key
(`EndpointPreset.ALL`, `EndpointPreset.named(id)`). The ids are `openai`, `azure-openai`, `ollama`, `lm-studio`, `vllm`, `sglang`, `llama.cpp`,
`litellm`, `openrouter` and `mistral`.

## The check

`await EndpointCheck(endpoint).run(options)` finds out what the endpoint can do and returns an `EndpointReport`. It asks the
endpoint's own origin and nowhere else:

1. `/models`: is it reachable, is the key accepted, which models are listed, and does the chosen one exist.
2. A one-token streamed chat: does it answer, and does the stream carry usage figures.
3. A tool probe: does the model call a tool. If not, `report.chat_only` is true and the agent can only talk.
4. A picture probe, when `probe_vision` is set: the model has to name the colour of a small green picture. A model that
   says what it takes in, through `/models`, is not asked.
5. The context length: the person's own (`context_length`), else what the server says it runs with.
6. The text watermark status, from a table of what each kind of server is documented to do.

```python
from fadenstack.client import EndpointCheck, EndpointCheckOptions

report = await EndpointCheck(endpoint).run(EndpointCheckOptions(probe_vision=True, required_context_tokens=8000))
if not report.usable:
    show(report.problems)
```

`EndpointCheckOptions` also takes `context_length`, the person's own setting, and `required_context_tokens`, about how many tokens the instructions, tools and history need: below that, the check warns.

The report keeps what it found: `reachable`, `key_accepted`, `models`, `chat`, `usage`, `tool_calls`, `vision`,
`context_length`, `watermark` and a tuple of `problems` the app can say in plain words (`UNREACHABLE`, `KEY_REJECTED`,
`NOT_COMPATIBLE`, `MODEL_NOT_FOUND`, `NO_TOOL_CALLS`, `CONTEXT_TOO_SHORT` and others, as an `EndpointProblem`). `report.usable` says that the agent can be
used. `to_json()` and `EndpointReport.from_json(json)` keep it with the connection; the JSON is the .NET SDK's.

`await EndpointCheck.place_of(url)` says where an address points: `THIS_COMPUTER`, `LOCAL_NETWORK` or `INTERNET`. Like the .NET SDK, it resolves a host name to its addresses
and decides by those. There is no search for local servers yet: the Python SDK has no `FindLocal`, so the check covers the one address it is given.

## Text watermark status

`report.watermark` says whether text from this server carries the server's own mark: `MARKS`, `IF_ACCOUNT_ENABLED`,
`IF_OPERATOR_CONFIGURED`, `NEVER` or `UNKNOWN` (a `TextWatermark`), with the source the status rests on and the date it was read. Where a server
has a per-request switch, the dialect asks for the mark on text people read and switches it off only for calls no person
reads. `agent.endpoint_watermark` gives the status for the agent in force, and `EndpointCheck.watermark_of(endpoint)` gives
it with no request. The records the [provenance package](provenance.md) signs cite it. The table was last checked on 2026-11-14 (`TextWatermarks.CHECKED`).

## Keys

- The key goes into a store that your application keeps, never into settings, logs or the address. The Python SDK has no key store for endpoint keys
  yet: it takes a `TokenProvider` and asks it for the key. Keep the key encrypted on the device, for example in the operating system's key store.
- The SDK asks the provider for the key at each request. A 401 is tried once more if the provider gives a different key.
- A key goes over plain http only to this computer, and only when the host is written `localhost`, `127.0.0.1` or `::1`. The check reports it as
  `KEY_UNENCRYPTED_ON_THIS_COMPUTER`. A machine policy with `plain_http` set to forbidden refuses even that.

## Transport rules

Every request follows these rules before anything is sent (OWASP ASVS 5.0 V12, V13):

- **https goes anywhere.** Plain http goes to this computer, and to the local network only after the person's opt-in for
  this endpoint (`allow_plain_http_in_lan`) and without a key.
- **The key's host is decided by its spelling.** With a key, only `localhost`, `127.0.0.1` and `::1` count as this computer: not `127.0.0.2`, not
  a name that ends in `.localhost`, and not a name that resolves to a loopback address. The .NET SDK resolves the name there; the Python SDK takes the stricter rule of the
  TypeScript SDK.
- **Without a key, the addresses decide.** The SDK resolves the host name. A loopback address counts as this computer, and an address in a private range (10/8, 172.16/12,
  192.168/16, link-local, fc00::/7) counts as the local network. Anything else counts as the internet, where only https goes.
- **A refusal is typed.** `EndpointPlainHttpRefusedError` has a `reason`, a `PlainHttpRefusal`: `NOT_LOCAL`, `NO_OPT_IN`, `KEY_OVER_PLAIN_HTTP` or
  `FORBIDDEN_BY_POLICY`.
- **No redirect leaves the origin.** Requests are sent with no cookies and no automatic redirects. A redirect to the same origin is followed, at most three times; any other is refused with
  an error that has the code `redirect`.
- **Errors are typed:** `EndpointKeyRejectedError`, `EndpointOriginRefusedError` (a local server that admits only some
  origins, as Ollama does with `OLLAMA_ORIGINS`), `EndpointModelNotFoundError`, `EndpointContextLengthError`,
  `EndpointNotCompatibleError` (usually a wrong base: it includes `/v1`), `EndpointUnreachableError`,
  `ServerCertificateError` and `EndpointPlainHttpRefusedError`. A 429 is a `FadenstackRateLimitedError`. A server whose certificate the device does not trust gives
  a `ServerCertificateError`; the Python SDK has no option for a CA of its own, so the organisation puts that CA in the device's trust store.
- **Answers are capped.** A body read whole is at most 32 Mi (33 554 432) characters.

## What is different from governed mode

- The agent reads its definition from the app, not its profile from a server. There is no server to report to, no grants
  and no organisation's tools or rules.
- The chats and the person's approvals are kept under the standalone person's own folder, `users/standalone` in the data folder, apart from any governed person's
  ([Data on the device](data-on-device.md)).
- The SDK offers no picture tools in standalone mode: `report.pictures` is always false ([Pictures and web search](web-search.md)).
- Content marking uses the device's own signing, where the app adds `fadenstack.provenance` ([Marking AI-generated
  content](provenance.md)).
