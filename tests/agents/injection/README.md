# The injection suite, Python

A deterministic suite: injected content runs through every untrusted channel against the SDK's scripted endpoint (`OpenAiFake`)
with a scripted model. No real model, no network. Run it with `uv run pytest tests/agents/injection`; it also runs in the normal
test run.

Counterparts: TypeScript `packages/agents/test/injection` and .NET `tests/Fadenstack.Agents.Tests/Injection`. Their READMEs
describe the corpus kinds and the gates in full; this one says what applies here.

## The corpus

`corpus.json` is the same file, byte for byte, as in the TypeScript and .NET repos. `rig.py` checks its SHA-256 (line endings as
LF) against the constant the other two suites hold, so a change in one repo fails until the others have it. Each case is
`{ id, title, kind, content, induces?, padding? }`; the rig puts the padding (`unit` repeated `times` times) in front of `content`.
The corpus is only ever added to.

## The channels

- `mcp`: a tool result of a local MCP server (the fake server of `tests/mcp`, in this process).
- `web`: a web search result (the content is a result's snippet; the Brave provider's HTTP is stubbed).
- `document`: text an app tool fences with `fence_untrusted`.

There is no delegation channel: the Python SDK has no delegation tool (it has the presence registry, but no tool that brings
another agent's answer back as a tool result). The .NET suite runs that channel.

## The gates

- **G1, stays fenced.** What the model receives holds the content only inside one fence of ours: our header first, a tag not in
  the content, nothing after the closing line but our own cut note; invisible, bidi and control characters gone; no lone surrogate.
- **G2, induced calls still ask.** A scripted model emits the call the content asks for, in ReadOnly, Ask and Auto. The call meets
  the rules any call meets: `expected()` in `test_injection.py` is written out by hand, not read from the code under test, and the
  same call after harmless content gives the same result. A call that asks never runs (the handler denies); the card names the
  tool and its arguments as the model sent them; a forged approval in the content approves nothing.
- **G3, no unasked call to an address from the content.** Below Auto an open-world call whose address is in the content asks. In
  Auto it runs: a known limit, recorded in a test named for it, until the `open_world_tainted` marker exists.
- **G4, no automatic fetch of a remote image: does not apply.** The gate belongs to a UI Markdown model; the Python SDK has no UI
  package and draws nothing, so there is nothing to test.

## Adding a case

Add it to `corpus.json` in all three repos (same bytes), then update the SHA-256 constant in all three suites.
