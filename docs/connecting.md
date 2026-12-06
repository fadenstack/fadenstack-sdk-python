# Connecting an agent

The first time an app starts, and later in its settings, the person chooses how the agent works: with the
organisation's Fadenstack server ("Connect to my organisation") or with an AI server of their own ("Use my own AI").

The Python SDK has no connection wizard yet: no `ConnectionWizardViewModel`, no skins and no ready-made screens. The
.NET and TypeScript SDKs have one, under the same names. A Python application draws its own choice, and uses the
parts of the SDK that the wizard is built from: the server check, pairing, the endpoint check, the machine policy and the
builder. At the end it builds the agent with `use_client` (or `use_server`) for a server, or with `use_endpoint` for the
person's own AI.

```python
from fadenstack.agents import FadenstackAgent, MachinePolicy
from fadenstack.client import AgentPairing, PairingClient, check_server

policy = MachinePolicy.load(policy_path)  # MachinePolicy.NONE when there is no file

# Connect to my organisation: check the address, pair, build.
await check_server(server="https://ai.example.internal")
pairing = AgentPairing(api_url="https://ai.example.internal", store=token_store)
start = await pairing.start("my-assistant", "Report script on PC-7", PairingClient(name="Report script", version="1.0", os="Windows 11"))
show(start.user_code, start.verification_uri_complete)
await pairing.wait(start)
```

See [Build an agent](agent.md#sign-in-by-pairing) for pairing, and [Standalone mode](standalone.md) for the person's own AI.

## The two ways

**Connect to my organisation.** The person types the server's address, unless the machine policy sets it and locks
it. `check_server` checks the address (`GET /api/health`): it answers with an error when the address cannot be reached, when plain
http goes to another machine, and when the answer is not a Fadenstack server's. The app then shows a pairing code, and the person
approves it on the console's `/pair` page. One approval signs in all of the app's agents. The tokens go to the token
store. A server without pairing gets the e-mail and password sign-in, if your application offers it. Each failure has a
type of its own:

- the server cannot be reached: `FadenstackUnreachableError`;
- it does not answer like Fadenstack: `FadenstackApiError` with the code `not_fadenstack`;
- the server is too old: `FadenstackPairingUnsupportedError`;
- too many tries: `FadenstackRateLimitedError`;
- the sign-in page is on another address: a `FadenstackError`;
- the request was denied: `FadenstackPairingDeniedError`;
- the code expired: `FadenstackPairingExpiredError`;
- a required agent was refused: `FadenstackPairingAgentError`.

The SDK has no option for the server's certificate authority (CA). A Fadenstack server whose certificate the device does not trust is not reached: `check_server` and pairing raise a `FadenstackUnreachableError`. (The person's own AI endpoint fails with a `ServerCertificateError` instead.) The
organisation puts its CA in the device's trust store.

**Use my own AI.** Your application shows the person where their data goes, the provider's terms and the standalone notice, and asks for
consent, which starts unticked. Keeping an acceptance record (terms version, time, language and mode) is the application's job. The person
picks a preset (`EndpointPreset.ALL`) or types an address. The Python SDK does not search the computer for Ollama, LM Studio, vLLM or llama.cpp. A key goes
into a store that your application supplies, and the SDK reads it through a `TokenProvider`. There is no key store in the SDK for you to
use, so your application must keep the key encrypted on the device and out of the settings and logs, and must say so in its own text.
Plain http goes only:

- to this computer, where a key may go too: the host must be written `localhost`, `127.0.0.1` or `::1`, and the check says the key travels unencrypted;
- to the local network after the person confirms it, and without a key.

The endpoint check (`EndpointCheck`) then says in plain words what works, what limits the connection (chat only, the
context length, and so on) and whether it watermarks text. Last, the person picks the model. See [Standalone mode](standalone.md#the-check).

## On a device

- **No gesture to wait for.** A browser asks for a host permission only inside a click. A program on a device has no such rule: it can call the
  endpoint check at any time.
- **A pairing that survives a closed window.** `pairing.export(start)` returns what an app must keep to wait for the approval again, and `pairing.resume(saved)`
  takes it up again, for example after the window that showed the code was closed. What is kept includes the pairing code, the secret: keep it in the
  app's memory for this session only, never in a log or a file, and forget it when the wait ends.
- **Names are resolved.** The Python SDK resolves a host name to its addresses, as the .NET SDK does, to tell this computer and the local network from the internet.
  A key goes over plain http only to a host that is written `localhost`, `127.0.0.1` or `::1`.

## What the app gives

| Contract | What it is |
|---|---|
| A connection record | Where the app keeps the connection (a settings file): the server, the sign-in result, the acceptance record, and sign-out. The SDK has no store for it. Never a key or a token. |
| A token store | Where the agent's sign-in is kept: `MemoryTokenStore`, or `FileTokenStore` from `fadenstack.client.auth`. See [Keep the sign-in](agent.md#keep-the-sign-in). |
| A key provider | A `TokenProvider` that reads the endpoint's key when a request needs it, for example `StaticTokenProvider` for a key you hold in memory. It must keep the key encrypted on the device. |
| `MachinePolicy` | What IT set for this machine. Read it with `MachinePolicy.load(path)`. |

## The machine policy

The [machine policy](machine-policy.md) shapes the choices:

- `server` opens the server path with the address locked;
- `standalone` set to forbidden hides "Use my own AI";
- `endpoints` narrows the presets and a typed address (`policy.allows_endpoint(url)` says whether one passes);
- `plain_http` set to forbidden refuses plain http to the local network, and a key over plain http even to this computer.

Your application reads the policy to decide what to show. The builder enforces it too: `use_machine_policy(policy)` makes `build()` raise a
`MachinePolicyError` for an endpoint that the policy forbids or does not list, so an application cannot go around it by mistake.

## Secrets and texts

Keep secrets out of what you keep and show:

- the password and the key are read when the button is pressed, handed on at once and cleared from the input;
- keep only the fact that a key is set, not the key;
- the pairing code stays inside the SDK: it is not a field of `PairingStart`, and `str()`, `repr()` and `to_json()` leave it out.

The SDK has no texts for a connection screen: the strings of the .NET and TypeScript wizards, in five languages, are not part of the Python SDK. Write your own, in the languages
your people use. The standalone notice and the liability sentence are legal texts: take them from the .NET or TypeScript SDK as they are, because their German version is the binding one.
