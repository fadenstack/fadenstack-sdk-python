# Porting to Python

This SDK is the Fadenstack TypeScript SDK in Python, with the .NET SDK's behaviour where a desktop or server differs from
a browser. Keeping the three the same is what keeps them maintainable, so these rules are strict.

## 1. Where a file goes

- One Python module per TypeScript source file, same folder, name in `snake_case`:
  `packages/client/src/endpoints/endpointCheck.ts` → `src/fadenstack/client/endpoints/endpoint_check.py`;
  `packages/agents/src/approvalFloor.ts` → `src/fadenstack/agents/approval_floor.py`.
- A package's `__init__.py` exports what the TypeScript package's `index.ts` exports, under the Python names (§3), and
  lists them in `__all__`.
- Where TypeScript does what a browser does (IndexedDB, WebCrypto, `chrome.storage`, no programs started), port the
  .NET SDK's file instead, with its folders, file names and formats, so a Python app and a .NET app on one device share
  their data. Today: the session store, preference files, secret protection (DPAPI on Windows), the log files, the
  machine policy, person folders, and the device agent registry.
- Never name an internal planning document, a private repository or a lab address in this repository: it is public.
- Tests: `packages/client/test/routeTemplate.test.ts` → `tests/client/test_route_template.py`.

## 2. What a module looks like

- The module docstring says what the module is and names its sources: `TypeScript: @fadenstack/client errors.ts. .NET:
  Fadenstack.Client/Errors.cs.` (the .NET name as the TypeScript comments give it).
- Keep the TypeScript JSDoc text as the docstring, sentence for sentence, in British English. Where the Python name
  differs from TypeScript's, add `TypeScript: name.`; keep the `.NET: Name` references the TypeScript comments carry.
- Keep every OWASP ASVS reference and every limit (sizes, counts, timeouts) exactly as in TypeScript.
- `from __future__ import annotations` at the top; `__all__` lists the public names.
- `src/fadenstack/client/errors.py`, `governance.py` and `http/route_template.py` are the reference ports.

## 3. Names

| Kind | TypeScript | Python |
| --- | --- | --- |
| Types, classes, errors | `AgentBuilder`, `FadenstackApiError` | the same |
| Functions, methods, fields | `startSession`, `retryAfterMs` | `start_session`, `retry_after` (see durations) |
| Constants | `ErrorCodes.imagesDisabled` | `ErrorCodes.IMAGES_DISABLED` |
| Interfaces | `TokenStore` | `TokenStore` as a `typing.Protocol` |
| String unions | `"read" \| "write"` | a `StrEnum` with the same values (`ToolClass.READ = "read"`), or `str` where TypeScript keeps it open |
| Options objects | `forAgent({ serverUrl, agent })` | keyword-only parameters: `for_agent(*, server_url, agent)` |
| A Python keyword | `from`, `class` | `from_`, `class_` |
| A builtin's name | `type`, `id`, `format` | kept (`type`, `id`): they are the wire's names |

## 4. Types

- **Wire models** (JSON the server sends or takes): pydantic v2 `BaseModel` with
  `model_config = ConfigDict(extra="allow", populate_by_name=True)`. Fields in `snake_case`; an `alias` only where the
  wire's name is not `snake_case`. Unknown fields are kept, as the other SDKs keep them.
- **SDK values**: `@dataclass(frozen=True, slots=True)`; optional TypeScript fields become fields with a default of None.
- **Readers**: where TypeScript reads the wire by hand (`toAgentProfile`, `toAgentGrant`, `readNotice`), port the
  reader with its narrowing rules (missing versus null, wrong types dropped) and return a frozen dataclass; do not
  replace it with pydantic validation, which would accept or refuse different input. Pydantic models are for the
  contracts TypeScript types directly (the provenance contract, the chat messages).
- **Defaults are immutable**: what TypeScript freezes (`Object.freeze`) is a frozen dataclass or a frozen model here.
- **Durations**: `datetime.timedelta`, named without the unit (`retryAfterMs` → `retry_after`). **Points in time**: aware
  `datetime` in UTC.
- **Bytes**: `bytes` where TypeScript has `Uint8Array`.
- **Tagged unions** (`{ type: "text"; ... } | { type: "notice"; ... }`): one `@dataclass(frozen=True, slots=True,
  kw_only=True)` per member, named as the .NET SDK names its record (`TextDelta`, `NoticeRaised`), with a field
  `type: Literal["text"] = "text"` that keeps TypeScript's tag; the union is a type alias of the classes
  (`AgentEvent = TurnStarted | TextDelta | ...`). Where .NET has no record, name the member after its tag.
- **Lengths**: TypeScript's and .NET's `.length` count UTF-16 units; `len()` counts code points. They differ only
  outside the Basic Multilingual Plane (most emoji). Limits keep their numbers and count code points here, and a cut
  never splits a character; say so in the docstring where a limit is cut to.
- **Interfaces with methods** (`EventSink`, `ProfileSource`) are `typing.Protocol`s; type-only imports that would
  make a cycle (`import type` in TypeScript) go under `if TYPE_CHECKING:`.
- The package passes `pyright --strict`: no `Any` leaking out of a public signature, `cast` after a runtime check.

## 5. Async and I/O

- What returns a `Promise` in TypeScript is `async def` in Python, under the same name. Streams are async iterators.
- No `signal` parameters: Python cancels the task (`asyncio.CancelledError`). TypeScript `isAbortError` →
  `is_cancelled_error`.
- TypeScript's `fetch` option → `transport: httpx2.AsyncBaseTransport | None = None`. The SDK builds its own
  `httpx2.AsyncClient` around it, so timeouts, redirects and headers stay the SDK's. Tests pass an `httpx2.MockTransport`.
- Bad arguments: TypeScript throws `TypeError` (or `RangeError`) for any of them. Here a bad value (an address that is
  not one, a duration that is not positive, unreadable saved data, an empty or repeated name) is `ValueError`; a
  missing argument or one of the wrong kind is `TypeError`. A message that names an option names the Python
  parameter (`allow_insecure_http`, not `allowInsecureHttp`).
- A failed request: `httpx2.TransportError` is unreachable (`is_network_failure`); anything else from the app's own
  transport is `host_transport_error(...)`, as TypeScript's `hostFetchError`.
- Listeners: a method that registers a callback and returns a function that removes it, as in TypeScript.

## 6. Texts and logs

- Every sentence a person or a log can see (notices, refusals, error messages, log templates) is the TypeScript string,
  byte for byte. Two exceptions, each said in the docstring with a `PARITY:` note: a browser word that has no meaning
  here (`fetch` → `transport`), and a name of the TypeScript API, which becomes the Python name (`@fadenstack/provenance`
  → `fadenstack.provenance`, `provenanceModule()` → `provenance_module()`), as option names do (§5).
- Log events keep TypeScript's category, numeric id, name and level (`defineLog(...)` in `log.ts` files).

## 7. Tests

- Port the TypeScript test file case for case. `it("keeps plain words")` → `def test_keeps_plain_words()`; `it.each` →
  `pytest.mark.parametrize` with the same cases. Keep the file's opening comment as the module docstring.
- A case that needs a part not ported yet stays out, and the module docstring lists it under "Not yet ported", with what
  it needs.
- Before handing over: `uv run ruff check src tests`, `uv run ruff format --check src tests`, `uv run pyright` (0 errors)
  and `uv run pytest` all pass.

## 8. When TypeScript and .NET differ

Port TypeScript. If the difference is in behaviour, not in platform (a different limit, a different refusal), do not
choose: write it down in the hand-over and leave a `# PARITY:` comment at the place.
