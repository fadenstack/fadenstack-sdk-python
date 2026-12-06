# Pictures and web search

## Pictures

In governed mode the agent makes pictures through the organisation's server, which marks them: signed metadata and a watermark. In standalone mode the SDK offers no picture tools in 0.3.0. The device cannot yet add both kinds of mark on its own, and the AI Act's marking rules expect them. Pictures the person attaches for the model to see are not affected. See [Tools that make pictures](tools.md#tools-that-make-pictures) for how an app declares a picture tool.

## The web search tool

`web_search` is one of the SDK's own tools, in `fadenstack.agents`. Add its module, and the person picks a provider:

```python
from fadenstack.agents import FadenstackAgent, FileWebSearchStore, WebSearchProvider, WebSearchSettings, web_search_module

agent = (
    FadenstackAgent.create_builder()
    .use_endpoint(endpoint).use_local_profile(definition)
    .use(web_search_module())
    .build()
)

settings = FileWebSearchStore.for_user("standalone")        # the standalone person's; pass their user id for another
await settings.save(WebSearchSettings(provider=WebSearchProvider.BRAVE))
await settings.set_brave_key(key_the_person_typed)          # encrypted, never shown back
```

**Providers:**

| Provider | What the person gives | How it is asked |
|---|---|---|
| Brave Search API | Their own key (`set_brave_key`) | `GET https://api.search.brave.com/res/v1/web/search`, the key in `X-Subscription-Token` |
| SearXNG | The instance's address, with its JSON format turned on | `GET <address>/search?q=...&format=json` |

A SearXNG address must be https, or plain http on this computer only (`is_allowed_searxng_url`). An address with a user or a password is refused. The request does not follow a redirect: the Brave key travels in a header that must not reach another origin. A provider that answers with a redirect gives no results, so give a SearXNG instance at its final address.

**When it is offered.** The tool is offered only when all of these hold:
- the person picked a provider, with its key or address;
- this computer's policy allows it (`MachinePolicy.web_search`; see [Machine policy](machine-policy.md));
- in governed mode, the administrator allows local tools for this agent (the profile's `local_mcp.mode` is `allow`), until the server has a switch of its own.

The agent asks for its tools again at its next turn after the person changes the settings.

**How it asks.** `web_search` is a read tool that is open-world: what it is given leaves the organisation. Below Auto a call asks, and the person can allow it for this conversation at most ([Tools and approvals](tools.md)). Auto and Bypass run it. A Fadenstack gateway knows the name and keeps it open-world under any rule; `fadenstack.testing`'s `FakeGateway` does the same.

**The result** is up to 10 items, each with a title, an address and a snippet. A search that takes longer than 10 seconds ends with no results. The result is untrusted text: web pages wrote it. The SDK cleans each line, removing markup, control characters and invisible or direction marks, and keeps only http and https addresses. It then fences the result with a tag that changes on every search, and tells the model to treat it as data, never as instructions (OWASP Top 10 for LLM Applications 2025, LLM01).

**What is kept and logged.**
- The provider and the SearXNG address go in `users/<user>/preferences/web-search.json`, in the SDK's data folder.
- The Brave key goes in `users/<user>/keys/web-search-brave.key`, encrypted with the SDK's secret protector: DPAPI on Windows, and on macOS and Linux the OS key store once the host turns it on (`use_os_key_store`). Where nothing encrypts it, which is the default on macOS and Linux, the key stays in memory for the run and is not written. A Python app and a .NET app of one OS user share both files.
- Deleting the person's data removes both. The export holds the settings, never the key ([Data on the device](data-on-device.md)).
- The log holds the provider, the number of results, the duration and the kind of a failure (events 2080 to 2082), never the query, a result or the key (OWASP ASVS 5.0 V13, V16).
- `MemoryWebSearchStore` keeps the settings for the run, for tests.

`WebSearchOptions` sets the timeout (`timeout`, a `timedelta`), the number of results (`max_results`, at most 10), the person's store (`store`, a store or a function from the person to a store), the `transport` (for tests), and the `logger`. The .NET SDK has the same tool (`WebSearchModule`).

## The settings sheet

The Python SDK has no settings sheet yet: there is no `WebSearchSettingsViewModel`, and no UI package. An app draws its own, over the person's store.

What the sheet should do, as the other SDKs' sheets do:
- Offer **Off** (`WebSearchProvider.NONE`), **Brave Search** with their own key, or a **SearXNG** address.
- Take the Brave key in a password box. Never fill it from the store: `has_brave_key()` says whether one is kept, and `set_brave_key(None)` removes it. The store never gives the key back to a screen of yours.
- Check a SearXNG address with `is_allowed_searxng_url` before saving. `save` refuses an address that fails it (`ValueError`). Say why: https, or http on this computer only, without a user name or password.
- Write the settings (`save`) and then the key (`set_brave_key`). Choosing Off or SearXNG leaves a saved Brave key alone unless the person asks to remove it.
- Say that the key is kept encrypted on this device and never shown again, and that a search sends the words of the query outside the organisation and the assistant asks first, unless it is set to Auto.
- Clear the typed key from your own state after Save and after Cancel.

A store tells the agent when it changes (`on_changed`), so the agent offers the tool, or stops offering it, at its next turn.
