# Marking AI-generated content

Mark what your agent's tools write as made with AI, wherever it lands, and record which marks held.

The server does most of it: it watermarks text as the model writes it, marks generated pictures (an invisible
watermark, IPTC metadata and a signed C2PA manifest) before they leave, ends its answers with a signed **receipt** (where it issues them),
signs a **record** of each placement (content exempt from marking has none), and runs the detector. `fadenstack.provenance` is the device's part: tools
place content through `place()`, **markers** put a mark in or beside it where the host can keep one, and every
placement is recorded in the session and reported to the server: which layers held, and why the others did not.
Nothing of the content goes to the server: a record is signed by the content's hash. The TypeScript SDK's
`@fadenstack/provenance` and the .NET SDK's `Fadenstack.Provenance` do the same, step for step and byte for byte
([below](#the-same-in-both-sdks)).

Without a server, the device signs the records itself ([below](#without-a-server-records-signed-on-the-device)).

## Add the module

```python
from fadenstack.agents import FadenstackAgent
from fadenstack.provenance import provenance_module

agent = (
    FadenstackAgent.create_builder()
    .use_client(client)
    .add_tools(insert_reply)
    .use(provenance_module())
    .build()
)
```

The module's extra is `provenance`: `pip install "fadenstack-sdk[provenance]"`.

The module is named `provenance` (`PROVENANCE_MODULE`): an agent whose profile requires it
(`required_client_modules`) does not start without it. It adds three things to the agent: a chat stage that keeps each
answer's receipt, the `Provenance` tool service with `place()`, and a tool stage (at `StageOrder.PROVENANCE`) that
checks, after each tool that declares content, that the content went through `place()`.

All the options of `provenance_module` are keyword-only: `markers`, `classifier`, `enrichers`, `observers`, `backend`,
`local_backend`, `policy`, `development`, `tokenizer` and `strings`.

## Tools that write content people read

Declare the content with `output` (see [Tools and approvals](tools.md#content-people-read)) and place it with
`place()`:

```python
from fadenstack.agents import ToolCallContext, ToolOutput, define_tool
from fadenstack.client import JsonSchema, ToolClass
from fadenstack.client.provenance import EditKind
from fadenstack.provenance import Carriers, PlaceRequest, SinkInfo, provenance_of

editor_sink = SinkInfo(
    kind="html.editor",
    container=True,  # the editor's HTML carries metadata: the content needs a mark of its own
    carries=[Carriers.HTML_ATTRIBUTE, Carriers.HTML_TITLE],
    read_back=lambda: editor.get_html(),
)


async def insert_reply_run(arguments: dict[str, object], context: ToolCallContext) -> str:
    placement = await provenance_of(context).place(
        PlaceRequest(content=str(arguments["text"]), media_type="text/html", sink=editor_sink),
        lambda marked: editor.insert_html(str(marked.content)),
    )
    if placement.record_id:
        return f"Inserted the reply (record {placement.record_id})."
    return "Inserted the reply."


insert_reply = define_tool(
    name="insert_reply",
    tool_class=ToolClass.WRITE,
    parameters=JsonSchema(type="object", properties={"text": {"type": "string"}}, required=["text"]),
    output=ToolOutput(argument="text", media_type="text/html", edit=EditKind.GENERATED),
    run=insert_reply_run,
)
```

`provenance_of(context)` is `context.services.get(PROVENANCE)`, and raises `RuntimeError` when the module is not added.

| `place(request, insert)` | What it is |
|---|---|
| `request.content` | The content: text, or a picture's or a file's bytes. A picture may also be a `data:` URL. |
| `request.media_type` | `text/html`, `text/markdown`, `text/plain`, `image/png`, ... |
| `request.sink` | Where it lands (below). |
| `request.edit_kind` | The edit kind, over the tool's declared one. |
| `request.original` | The text this replaces, for an edit classifier. Read on the device, never sent. |
| `request.receipt_id` | The receipt of what made the content when it is not the turn's answer: a picture's own receipt (`x-faden-provenance` of the images answer). |
| `insert(marked)` | Your own insert, given the content as the markers prepared it (`marked.content`, and `marked.host_values`: what a marker prepared for this insert, below). It may be a plain function or a coroutine function. Its return value is the placement's `result`. |

`place()` returns a `Placement`: the `result`, the `record_id` (`None` for exempt content and when the server could not
sign), whether the server `signed` the record, whether the content was `exempt` (`reason` `exempt-edit`, and
`exempt_because`: `internal-technical`, `edit-kind`, `code`, `label`, or `not-content` below; for `not-content` the `reason` is `None`), the `edit_kind`, the
`layers` (each `layer`, `method`, `applied`, `reason`, `verified`) and what is `missing`: the layers the content needs
that did not hold, each `layer`, `method` and `reason`.

A bad request raises Python's own errors: `ValueError` for a value that is not allowed (for example a `str` for a picture
that is not a `data:` URL), `TypeError` for one of the wrong kind.

**When the insert fails.** If your insert raises after the server signed the record, the placement is still reported
and recorded: the record's id, every layer `applied: False` (the transcript's `detail` says `insert failed: <the error's class name>`),
so the server's placements match its records. Then `place()` raises your error on. The report says it was not written
(`written: false`) and names the error by a short code (`failure`: the error's class name, other characters as `_`, at
most 64), never by its message; the server marks the record "not written". If the task is cancelled in your insert, the
placement is reported the same way and `asyncio.CancelledError` goes on.

**Arguments that are not content.** A tool that writes text for people in one call and picks an option or ticks a
check box in another says so per call: its `edit` function returns `None` for a call whose argument is not content.

```python
ToolOutput(
    argument="value",
    media_type="text/plain",
    edit=lambda arguments: EditKind.GENERATED if arguments.get("kind") == "text" else None,
)
```

For such a call `place()` puts the value in as it is: no record, no mark, no report, no transcript entry. It returns a
placement with `exempt=True` and `exempt_because=ExemptReason.NOT_CONTENT`, and a call that does not use `place()` at
all is not recorded as unmarked. An `edit_kind` in the request makes it content again.

**Host values.** A marker that needs the host's insert to write something with the content (Word's bookmark, inside
the insert's own undo entry) prepares it for this one placement: `with_host_value(content, key, value)` in `prepare`.
The insert reads `marked.host_values[key]` and `attach` reads `placed.host_values[key]`. `OfficeMarks.ANCHOR_VALUE`
(`office.anchor`) is the key for the anchor's name (`office_anchor_name`). Ids and names only: host values stay on the
device.

## What `place()` does

1. **The policy and the edit kind.** The server's policy, tightened by the module's; the edit kind from the request,
   else the tool's `output`, else `generated`, then the classifier.
2. **Exempt or not.** Content exempt from marking is placed as it is, with no record, and recorded as exempt: the
   policy's `internal_technical`, an exempt edit kind (by default `translated`, `corrected`, `formatted`,
   `extracted`), code and data (JSON, XML, YAML, SQL, scripts, `text/x-*`), and labels: at most three words and 40
   characters without a sentence mark, or 8 characters of CJK text ("Approved", "Q3 revenue"). **Short text is not
   exempt**: it is recorded and marked like any other; only the model's watermark is not expected under the policy's
   threshold (200 tokens), and the watermark layer says `short-text`.
3. **What it needs.** Signed metadata in a container (a sink with `container=True`) and for every picture; the
   watermark for text from the threshold on and for every picture; a visible label for text while the policy asks
   for one. What can be known before anything is signed is checked here: no marker fits a container, the receipt
   says the text carries no watermark, a picture lost its C2PA. With the policy's `on_missing: refuse`, `place()`
   refuses (below).
4. **The record.** The server signs a record of the placement, by the content's SHA-256 (normalised the way the server
   does it); for HTML and Markdown also by the SHA-256 of the text a reader sees (`text_sha256`, below), so the words
   someone copies out of the editor find the record. If it cannot (no answer within 15 seconds, or an answer that is
   not a record), the content is refused, whatever `on_missing` says. Nothing is inserted, no placement is reported,
   and `place()` raises `ProvenanceRefusedError`. The transcript gets a `provenance.refused` entry that names the
   missing layer (`metadata`, `signed-record`, `server-unavailable`, and the label when the content needs one). The
   user gets a `provenance_refused` notice. Two cases are not refused. When the person's server answers 503
   `provenance_off`, marking is switched off there. The content is then placed without a signed record, and
   `marking_off` is set. The user gets a `provenance_off` notice, and nothing is signed or reported. Only that exact
   answer counts. Any other fault, a 404 too, refuses the content, and so does that answer from your own backend. The
   other case is an own AI whose device cannot sign or keep the record (an unreadable key file, a locked key, a full
   disk). The content is then placed without one, `unsigned` is set, and the user gets a `provenance_unsigned` notice.
   The next placement tries the key again.
5. **Prepare, insert, attach.** The markers that fit the sink prepare the content in layer order (metadata, watermark,
   fingerprint, label), your insert puts it in, and the markers attach their marks and check what landed
   (`sink.read_back`): `verified: True` for a mark read back, `False` where the host cannot be read back.
6. **Record and report.** A `provenance.placed` entry in the session's transcript, a placement report to the server
   (10 seconds at most), and your observers. A report that fails never fails the placement.

### When the policy refuses

With `on_missing` set to `refuse`, the Python pipeline refuses before anything is inserted when a layer the content
needs cannot be had. There are three places where it checks:

- **Before signing**, for what can be known at once: no marker fits a container, the receipt says the text has no
  watermark, a picture lost its C2PA, or a needed label has no marker. Nothing is signed or reported.
- **After signing failed**, for content that needs metadata or a label: without a signed record no marker can write one.
- **After the markers prepared the content** (`_unprepared_layers` in `fadenstack/provenance/pipeline.py`): when a layer
  the content needs has markers and every one of them raised in `prepare`, the content is refused and your insert is not
  called. The TypeScript and the .NET SDK do the same from 0.3.2 (0.3.1 inserted the content and reported the layer as
  missing, so with `refuse` it placed it unmarked). The record was signed by then, so the refusal is reported to the server as a
  placement that was not written (`written: false`, `failure` `ProvenanceRefusedError`, every marker's layer not applied
  with the detail `not placed: refused`), as for an insert that failed, and the transcript gets a `provenance.placed`
  entry as well as the `provenance.refused` one.

A refusal raises `ProvenanceRefusedError` (a `FadenstackError`, with `missing`: the layers that were not possible). Its
message tells the model why ("Not written: this agent only places content it can mark as AI-generated, and here ..."),
the transcript gets a `provenance.refused` entry, and the user a `provenance_refused` notice. A refusal before or without
a signed record reports nothing to the server: there is no record to account for. Where a marker has not
raised but its mark did not hold after the insert, there is nothing left to refuse: the content is in, and the layer is
reported as missing.

## Sinks

A sink describes once where content lands and what the host can keep besides the content:

| Field | What it is |
|---|---|
| `kind` | What the place is: `html.editor`, `crm.note`, `nextcloud.file`. It is reported; never a document's, mailbox's or user's name. |
| `carries` | What the host keeps: the `Carriers` below, or your own markers' names. `[]` for nothing. |
| `container` | Whether the content lands inside structured content (a document, an editor's HTML, a file) and so needs signed metadata of its own besides the watermark. Default `False`: free-form text (a chat message, a plain field). |
| `read_back()` | What the host holds after the insert (the editor's HTML, the file's text or bytes), so markers can check their marks. It may be a plain function or a coroutine function. |
| `key_value` | For `key-value`: an object with `write(key, value)` and `read(key)`. |
| `sidecar` | For `sidecar`: an object with `file_name`, `write(name, text)` and, optionally, `read(name)`. |
| `http` | For `http-header`: an object with `set_header(name, value)` and, optionally, `get_header(name)`. |

`Carriers` is a `StrEnum`: `HTML_ATTRIBUTE`, `HTML_TITLE`, `FRONT_MATTER`, `KEY_VALUE`, `SIDECAR`, `HTTP_HEADER`,
`UNICODE_TEXT` and `BYTES`.

A sink no host marker fits reports its metadata layer as `host`, `sink-cannot-carry`; it is missing only where the
content needs metadata (a container, a picture).

## The built-in markers

| Marker (`name`) | Layer | Carrier | What it does |
|---|---|---|---|
| `ServerSignedMarker` (`server-record`) | metadata | any | Says the server signed the record (`signed-record`). No mark in the content itself: it never makes the metadata layer hold. |
| `ImageProvenanceGuard` (`image-guard`) | metadata | pictures | Checks that a picture still carries its C2PA manifest (a byte check: the JUMBF `c2pa` box; XMP too), as it is placed and after where the host can be read; records `stripped-by-host` otherwise. Never changes the bytes. Method `c2pa`. |
| `WatermarkStatus` (`watermark-status`) | watermark | text, pictures | Records from the receipt whether the content carries a watermark (`vllm-<algorithm>`, `upstream-<vendor>`, `trustmark`), and why not (method `model`). Never watermarks itself. |
| `HtmlAttributeMarker` (`html-attribute`) | metadata | `html-attribute`, `html-title` | Wraps HTML in one element with `data-ai-generated` and the record's id (TinyMCE and CKEditor 5 keep it) and a `title`: "AI-generated" in the user's language, a space, the record's id (Gmail keeps it, through to the recipient). One paragraph is marked inside it (`<p><span ...>...</span></p>`), several blocks get a `div`. Reads back which held: `html-attribute`, or `html-title` when only the title did. HTML only: escape plain text into HTML first. |
| `MarkdownFrontMatterMarker` (`front-matter`) | metadata | `front-matter` | `ai-generated: true` and `ai-record-id: "<id>"` in the YAML front matter of a whole Markdown file, merged into front matter it has. |
| `KeyValueMarker` (`key-value`) | metadata | `key-value` | The same two keys: `ai-generated` = `true`, then `ai-record-id` = the record's id, read back. |
| `SidecarMarker` (`sidecar`) | metadata | `sidecar` | The signed record in `<file>.provenance.json` beside the file. |
| `HttpHeaderMarker` (`http-header`) | metadata | `http-header` | `X-AI-Generated` with the record's id, set before the response goes out. |
| `VisibleLabelMarker` (`visible-label`) | label | text | A visible "AI-generated" line before the content, with an icon you choose for HTML (`icon`: an image's URL, or SVG markup that starts with `<svg`). Used while the policy's `visible_label` is on, or always when you add it to `markers`. |
| `UnicodeTextMarker` (`unicode-text`) | metadata | `unicode-text` | Opt-in: the record's id as invisible characters at the end of plain text or Markdown. Filters and editors often strip them; add it to `markers` and to the sink's `carries` only where they hold. |

`built_in_markers()` returns the first eight, in the order a placement runs them within a layer. The visible label and
the invisible-text marker are not among them. The pictures' watermark and C2PA manifest are made by the server; the
Python SDK reads the picture's bytes for the manifest and does not decode it.

Texts people see (the `title`, the label) are `fadenstack.provenance`'s own (`MarkStrings`: `ai_generated`,
`ai_generated_title(record)`) in English, German, French, Spanish and Simplified Chinese, not the chat's UI texts. Pass
`strings` (`mark_strings_for(language)`, or a function that returns the current ones) to the module or the marker.
Without them, the host's language (`mark_strings_for()` reads the device's languages). Readers recognise the titles of
every built-in language.

## The policy

The server's policy for the agent (`GET /v1/agents/{agent}/provenance/policy`), with the contract's defaults where it
says nothing:

| Field | Default | What it does |
|---|---|---|
| `on_missing` | `record` | `record`: place the content and record the layers that were not possible. `refuse`: do not place it. |
| `short_text_tokens` | 200 | Under this many tokens (a CJK character, or four other characters, unless you give a `tokenizer`) no watermark is expected; the text is still marked. |
| `exempt_edit_kinds` | `translated`, `corrected`, `formatted`, `extracted` | Edit kinds placed without a record or marks. |
| `internal_technical` | `False` | The agent's output is internal technical output; everything is exempt. Set only on the server. |
| `visible_label` | `False` | Add a visible label, and count it as a needed layer. |
| `output_log` | `False` | The server keeps fingerprints of outputs. |

The module's `policy` option (a `ProvenancePolicy`, `OnMissing` from `fadenstack.client.provenance`) can only tighten
it: `refuse` rather than `record`, a lower threshold, fewer exempt kinds, a label. What would loosen it is ignored, with
a warning of the `fadenstack.provenance` logger, once for each message. The policy is fetched once and kept for five
minutes. While the server does not answer, the last one it gave stands, else the defaults, and the next call tries
again after 30 seconds. A server without the module (404) gets the defaults for five minutes. Without a server, the
policy is the device's own ([below](#without-a-server-records-signed-on-the-device)).

`await provenance_of(context).policy()` returns the policy in force.

## What is recorded

| Transcript entry | When |
|---|---|
| `provenance.placed` | After every placement: `call_id`, `tool`, `argument`, `record_id`, `signed`, `receipt_id`, `sink_kind`, `media_type`, `edit_kind`, `length_class`, `exempt`, `exempt_because`, `classified` (`from`, `to`, `reason`, when the classifier changed or kept the kind with a reason), `layers` (`layer`, `method`, `applied`, `reason`, `verified`, `detail`), `missing` (`layer`, `method`, `reason`), `reported`, `facts`, `dropped_facts`. |
| `provenance.refused` | `place()` refused: `call_id`, `tool`, `argument`, `sink_kind`, `media_type`, `edit_kind`, `length_class`, `missing`. |
| `provenance.unmarked` | A tool declared `output` and did not call `place()`: `call_id`, `tool`, `argument`, `media_type`, `edit_kind`, `length_class`, `reported`. |

The names are in `ProvenanceEntryTypes` (`PLACED`, `REFUSED`, `UNMARKED`).

The report to the server holds the record's id (none for exempt content, for a record the server could not sign, and
for content that skipped `place()`, whose sink kind is `unmarked` and which has no layers), the tool, the sink kind,
the media type, the edit kind, a length class (`short`, `medium`, `long`; bytes are `long`) and the layers. Never
content. Reason codes: `sink-cannot-carry`, `stripped-by-host`, `short-text`, `exempt-edit`,
`no-watermark-remote-model`, `no-watermark-greedy`, `runtime-without-watermark`, `server-unavailable`.

A tool that declares `output` and does not place its content is recorded and reported, unless the content is exempt
(an exempt edit kind, code, a label, the internal switch) or the call's `edit` said `None` (not content). With
`development=True` its call fails with `ProvenanceUnmarkedError`, so you notice while you build. A marker that raises is
recorded (`failed: <error>`) and the placement goes on, in development too.

## Without a server: records signed on the device

For an agent on the person's own endpoint ([Standalone mode](standalone.md)) the module chooses the device's own
backend, `LocalProvenanceBackend`, unless the app set one (`backend`). The files are the .NET SDK's, so a Python app and
a .NET app of one OS user share the key and read each other's records.

- **The policy:** the local defaults (mark everything but standard editing; record what is missing).
- **The record:** the server's format, signed on the device. A compact JWS (ES256, P-256) over the record's canonical JSON,
  with `kid` `device:<16 hex>` and, in `x5c`, a self-signed certificate of the device's public key: anyone can check the
  signature (`DeviceSigner.verify(jws)` returns the payload, or `None`), and the signer shows as unknown, since no trust
  list names it. `content_hash` is the plain SHA-256 (`hash_key_version` 0); a server's is a keyed HMAC.
- **The key:** one per installation and OS user, made on first use. It is kept only encrypted by the OS key store (DPAPI
  on Windows; the Keychain or the Secret Service after `fadenstack.secrets.use_os_key_store`, see
  [Sessions: Encryption](sessions.md#encryption)), in `users/standalone/keys/provenance-signing.key` of the data folder
  ([Data on the device](data-on-device.md)). Where nothing encrypts, it lives in memory for as long as the app runs, and
  nothing is written. A key file that cannot be read is replaced by a new key; records signed before keep their own
  public key and still verify. `DeviceSigner` shows no private key, not even in `repr`.
- **The time-stamp:** an RFC 3161 token from DigiCert (`DEFAULT_TIMESTAMP_AUTHORITY`, `http://timestamp.digicert.com`)
  over the signature: only its SHA-256 leaves the device, and plain http is fine because the token is signed. A machine
  policy's `timestamping` names the organisation's own server instead, or `off` sends nothing
  ([Machine policy](machine-policy.md)). `LocalProvenanceOptions(timestamp_authority=...)` names another default
  (`None`: none), `timestamping=False` is the app's own switch, `timestamp_timeout` (5 seconds) says how long the
  authority may take, and `timestamp_roots` adds the roots an own server's certificate chains to (DER certificates).
  A token counts only when its CMS signature checks out, its signer is a certificate made for time-stamping that chains
  to DigiCert's root (`DIGICERT_TIMESTAMP_ROOTS`, embedded) or to one of `timestamp_roots`, and it covers the
  signature's hash with the request's nonce. The computer's certificate store is not asked. Revocation is not checked,
  since the device may be offline. An answer larger than 1 MiB does not count.
- **The local backup:** every record is kept with its token as one file in `users/standalone/provenance/records/`
  (`await backend.kept_records()`). When the authority cannot be reached, the record keeps the device's clock, labelled
  `device-clock`, and waits in a queue that survives a restart; it is stamped when the authority answers again (signing
  the next record, or `await backend.flush_timestamp_queue()` at the app's start), and then also proves it existed no
  later than that time.
- **Placements:** appended to `users/standalone/provenance/placements.jsonl`, which rotates by size (1 MiB, three
  rotated files kept: `max_log_bytes`, `keep_logs`); `await backend.placements()` reads it. Hashes and outcomes, never
  content. Nothing leaves the device.

```python
from fadenstack.provenance import LocalProvenanceBackend, LocalProvenanceOptions, provenance_module

backend = LocalProvenanceBackend(LocalProvenanceOptions(timestamp_authority=None))
module = provenance_module(backend=backend)  # no time-stamps; the records still carry the device's clock
```

The Python SDK keeps one set of device files for the standalone user. It has no key and no records for each person
(the TypeScript SDK keeps them per principal in the browser). `delete_my_data` removes the `provenance` folder and the
key with the person's other shared data, as [Data on the device](data-on-device.md) says.

### The endpoint's watermark

The endpoint's text watermark is used, never switched off for text people read, and recorded.

- **Never off for text people read.** A request asks SGLang for its mark (`watermark: {"enabled": true}`), and nothing in
  `ChatOptions.extra` can send a `watermarking` or `watermark` field of the app's own. Only a call whose answer no person
  reads (a classification, a message between agents) says so with `ChatOptions(unread=True)`; then, and only where the
  dialect has the switch (`EndpointDialect.watermark_switch_off`: vLLM `watermarking: false`, SGLang
  `watermark: {"enabled": false}`), the request carries the switch-off. Nothing in the SDK marks a call unread yet.
- **Each answer's transcript entry** carries `endpoint_marking`: `status`, `requested`, `confirmed` (only when the
  server gave a word), `deterministic` (the connection's status, whether the request asked for the mark, the server's
  `x-watermark` word, and whether the sampling was deterministic). A server's answer carries none.
  `agent.endpoint_watermark` gives the connection's status: the check's report, else
  `EndpointCheck.watermark_of(endpoint)` (the sourced table by host and dialect, no request);
  `EndpointCheck.server_of(endpoint)` names the kind of server.
- **The module's watermark layer** for a standalone agent relies on the endpoint and never claims more: method
  `endpoint-<server>`; applied where the provider marks by default (Anthropic) or the server said so for that answer;
  `runtime-without-watermark` where the runtime has none (Ollama, LM Studio, llama.cpp, LocalAI); `no-watermark-greedy` for
  deterministic sampling; `no-watermark-remote-model` where the server said the answer is unmarked; otherwise not
  applied, with the reason in the entry's `detail` (only if the operator configured it, only if the account turned it
  on, not known).

## Copying an answer

What the person copies out of the chat leaves it, so it is marked like content a tool places. The Python SDK has no chat
view yet, so it has no Copy button and no chat export. An app that shows answers in its own view calls
`agent.mark_copy` itself, before it puts anything on the clipboard. It goes through the same pipeline, with the same
policy, records and reports as a tool's placement: one placement per copy, outside a tool call, for the tool `copy`.

```python
from fadenstack.agents import AnswerCopy

copied = await agent.mark_copy(AnswerCopy(text=markdown, html=html, chat=chat_id, turn=turn_id))
if copied.refused:
    show_not_copied()  # the policy requires the mark and it could not be made: copy nothing, say so
else:
    write_clipboard(copied.text, copied.html)  # text as it was, HTML with its mark
```

- **What lands on the clipboard.** The answer's Markdown as plain text, exactly as it was, and the same answer as HTML.
  The HTML carries the mark (`<span data-ai-generated="<record id>" title="AI-generated <record id>">`, see
  [The built-in markers](#the-built-in-markers)). The plain text carries nothing: only the opt-in invisible-text marker
  could put a mark in it, and the copy does not use it.
- **Which targets keep the mark.** Checked so far: TinyMCE and CKEditor 5 keep the `data-ai-generated` attribute, and
  Gmail drops it and keeps the `title`, through to the recipient (the record's report then says `html-title`). How Word,
  Outlook and other desktop programs treat the marks on paste is not checked yet; they may keep the formatting and drop
  the attributes. A program that takes no formatting gets the plain text and so no mark. The Python SDK writes no
  clipboard: your app puts `copied.text` and `copied.html` where they go.
- **The record.** The sink is `clipboard`, which carries `html-attribute` only; the media type is `text/html`
  (`text/markdown` when only text is given); the edit kind is `generated`; the record is linked to the receipt of the turn
  the answer came from. It is signed by the server (governed) or by the device (standalone), as a tool's records are.
  The report and the transcript's `provenance.placed` entry name the tool `copy` and never hold the copied text.
- **Exempt content.** Code (`AnswerCopy(code=True)`), and whatever the policy exempts, is copied as it is and recorded as
  exempt. The reason is `MarkedCopy.exempt_because`.
- **Refused copies.** A copy is not copied when it cannot get its signed record, whatever the policy says. With the
  policy `refuse`, it is also not copied when it cannot get a layer it needs (the HTML's mark, or the receipt's
  watermark). Then `MarkedCopy.refused` is set; telling the person is your app's part. Standalone, the device signs
  (`LocalProvenanceBackend`), so a copy works offline. Governed with the server unreachable, the copy is refused. With
  marking switched off on the server, or an own AI that cannot sign, the copy goes without a signed record
  (`marking_off`, `unsigned`). If the marking itself fails, `mark_copy` raises. What happens then is your app's part.
- **Without the module** the copy is unchanged (`marked` is `False`), and `mark_copy` is a pass-through.
- **A saved chat.** A file the app writes from a chat goes through the same pipeline with the sink `file`, which carries
  `front-matter` (`ai-generated: true`, `ai-record-id`): `AnswerCopy(text=..., file=True)`. `MarkedCopy.text` is then
  the file with its front matter. Refused, nothing is to be saved. The Python SDK has no chat export and no Markdown to
  HTML serializer yet.
- **Tables.** The Python SDK has no table copy and no `markdown_to_html` or `table_to_tsv` yet. An app that copies a
  table builds its own text and HTML, and gives both to `mark_copy`.

## Receipts

A server that issues receipts ends each answer with one: what model made it, when, and whether the text is watermarked. The
session keeps them (`AgentResult.receipts`, and on each answer's transcript entry `receipts`: `receipt_id`, `status`
(`signed`, `reference` or `unsigned`) and `reason`, never the receipt) and `place()` attaches the receipt of the
answer whose tool call it runs in; a call from an answer without one gets none. `provenance_of(context).receipt` is that
receipt. The module keeps the receipts of the last 32 turns.

## Checking content

`await client.provenance.verify(VerifyRequest(text=...))` or `VerifyRequest(file=..., media_type=...)` (base64, never
both) asks the server's detector whether content carries this installation's marks. An agent's client checks on its
agent's route (`/v1/agents/{agent}/provenance/verify`, its agent token), as its other routes go; a client without an
agent checks as the signed-in user (`/v1/provenance/verify`, which refuses an agent token with 403
`agent_token_not_allowed`). `client.agent.provenance.verify()` always takes the agent's route. Nothing submitted is
kept. `VerifyRequest` is in `fadenstack.client.provenance`.

A record of HTML or Markdown is found by its markup and by the words a reader copies: `place()` sends, beside the
content's hash, `text_sha256`: the SHA-256 of the text a reader sees, normalised as content is hashed
(`await reader_text_sha256(content, media_type)`). Plain text and markup with nothing to read send none.
`reader_text(content, media_type)` gives that text: of HTML without comments and the contents of `script`, `style`,
`template`, `head` and `title`, block elements (`p`, `div`, `br`, `li`, headings, table rows and cells, ...) as line
breaks, every other tag gone, entities decoded; of Markdown as a renderer shows it: without front matter, heading,
emphasis, list, task and quote markers, with inline code's text, a link's text and an image's alt text, fenced code's
lines, table cells apart, HTML read as HTML. A visible label is not part of the hashed text: a copy that takes the label
line with it does not match by hash. `html_text`, `markdown_text`, `has_reader_text` and `decode_html_entities` are the
parts.

## Edit kinds

`suggest_edit_kind(original, revised)` says `corrected` (exempt) only for a small change: word similarity of 0.85 or
more (a typo fix counts for less than a changed word; each CJK character is a word), the same number of sentences, a
word count within 0.8 to 1.25 times. It says `rewritten` otherwise. Only what changed is judged: the words between the
text's common start and end, widened to whole sentences, so a rewritten paragraph in an otherwise unchanged document
is `rewritten` however much of the document stayed. Edits in several places, apart from each other by sentences that
stayed word for word, are judged each on its own, and all of them must be small. HTML and Markdown are compared by the
text a reader sees (`suggest_edit_kind(a, b, media_type="text/html")`), so markup an editor adds is no change of
words. `min_similarity` changes the 0.85. `similarity_classifier()` applies it to placements declared `rewritten` or
`corrected` that name the text they replace (`request.original`), in the placement's media type, and records its reason
on the device: what was kept, and where when only part of the text changed (`small change: 94 % of words kept in the
changed sentences (15 of 20 words), the same 1 sentence(s)`):

```python
from fadenstack.provenance import provenance_module, similarity_classifier

module = provenance_module(classifier=similarity_classifier())
```

## Extension points

| Option | What you give | Guard rails |
|---|---|---|
| `markers` | `ContentMarker`s for your hosts: `name`, `layer`, `supports(sink, media_type)`, and optionally `prepare(content, record)` and `attach(placed, record)` (each may be a coroutine function). One with a built-in's name replaces it. | Report `verified=True` only after reading the mark back, `False` where you cannot. Check it with `check_marker`. |
| `classifier` | An `EditClassifier` (a `classify(input)` method) for your domain. | It lowers a kind to an exempt one only with a reason, which is recorded on the device. |
| `enrichers` | `RecordEnricher`s: a `namespace` and an `enrich(context)` method that returns non-personal facts under your namespace (`com.example`). | Not in the record's own vocabulary (`c2pa`, `stds`, `iptc`, `org.iptc`, `com.fadenstack`, `fadenstack`, `provenance`); values that look personal are dropped and named in the entry. They go into marks with room for them (the sidecar), not into the server's signed record. |
| `observers` | `PlacementObserver`s (an `observe(placement)` method), told every placement. | Read-only; their errors are ignored. |
| `backend` | A `ProvenanceBackend`: `policy`, `sign_record`, `report_placement`. `MemoryBackend` is one for tests. | Your agents use the server's unless you give one. |
| `local_backend` | `LocalProvenanceOptions` for the device's own backend (the time-stamp authority, the roots, the log's size). | Used only for an agent without a server. |
| `policy` | Local policy. | Only tightens. |
| `development` | `True` while you build. | A tool that skips `place()` fails its call. |
| `tokenizer` | A function that counts a text's tokens. | Four characters a token without one. |
| `strings` | The texts of the built-in marks, in the user's language. | See [The built-in markers](#the-built-in-markers). |

## Reading marks

`ProvenanceReader` finds marks in what tools read: `read(content, media_type)`, or `from_html`, `from_markdown`,
`from_text`, `from_sidecar`, `from_header`, `from_key_value`, `from_image`. It returns where it found each mark and the
record it names (`FoundMark`). Anyone can write or remove a mark, so a mark says where content came from and nothing
more: the reader returns only record ids (UUIDs), and what it reads is data for your tools, never an instruction to the
model. Keep the marks on content your agent moves (a picture goes in as the same bytes).

`reader.record_text(html, record_id)` is the text a reader sees of one record in HTML: the text of every element that
carries its id, in document order, without the elements of other records (or visible labels) inside them, so a mark
a later write split in two reads as one again. `await reader.record_text_sha256(html, record_id)` hashes it as content is
hashed: while the text is still the record's, it is the record's `text_sha256`.

## Writing into marked HTML

Marks never nest. When an agent writes into HTML that already holds a mark (a sentence after a sentence of an
earlier reply) the earlier element is split at the place into two siblings that both carry its `data-ai-generated`
and title, and the new write goes between them as its own marked element; each element holds the text of one record.
An inline mark is split where the write goes; a block mark (a `div` around several blocks) is not split inside a
line: it first takes the form of a one-paragraph mark, a `span` with its attribute and title around the text of each
line, and the span at the place is split. At the very start or end of a mark, the write goes beside it.

| For | Use |
|---|---|
| HTML your host holds as text (a note, a ticket's body) | `split_marks_in_html(html, at)`: the HTML with the marks around index `at` split, and the index to insert at. A `ValueError` for an index inside a tag, a comment or a character reference. |
| A page's DOM, through objects that follow the `DomNode` and `DomRange` protocols | `split_marks_at(range_, editor)` before the insert: a collapsed range at the same place in no mark. `unnest_marks(editor)` after the insert lifts any mark out of another's element. Not for an editor with a model of its own (`keeps_own_model`, `MODEL_EDITOR_SELECTORS`). |

The Python SDK does not run in a page, so the DOM functions are for a host that exposes a page's DOM to Python through
those protocols. The TypeScript SDK's `splitMarksAt` and `unnestMarks`, and the .NET SDK's
`HtmlAttributeMarker.SplitMarksAt(html, index)`, split the same way.

## Writing into marked Office documents

The same rule holds for Word's bookmarks. Word grows a bookmark around text written inside it or at its start (not at
its end), so a write into an earlier record's text would leave that record's anchor around text it never recorded.
After the write, inside its own undo entry, a host gives `split_office_anchors(anchors, written, own, taken)` the
anchors of the story as they are now (`OfficeAnchorSpan`: `name`, `start`, `end`: Word's positions), the spans the
write wrote (`OfficeSpan`: its text, a paragraph mark it added, every replacement) and the write's own anchor; it returns
an `OfficeAnchorSplit`, the anchors to put (`set`) and the names to remove (`removed`). The part of an earlier anchor
before the write keeps its name, the part after becomes `<anchor>_<n>` (the lowest free n from 2 to 99, at most 37
characters), and a part with nothing in it goes: an anchor that starts where the write starts moves to just after it.
`office_record_spans(anchors, record_id)` is where a record's text is: its anchor's and its parts' spans in document
order, without what other records' anchors inside them hold; the text of these joined with nothing between is the
record's. `is_office_anchor` accepts the parts, `office_anchor_base` gives the record's anchor of a part,
`office_record_of_anchor` finds its record in the custom XML part (`read_office_custom_xml_part`), which, like the
document property, names only the record's anchor. The .NET SDK has the same (`OfficeMarks.SplitAnchors`,
`RecordSpans`).

PowerPoint has no bookmarks: a write into part of a shape's text leaves the shape holding the words of more than one
record. `FADEN_AI_RECORD` holds the newest of them, and `FADEN_AI_RECORDS` lists them all, oldest first,
space-separated. `office_shape_records_after_write(records, record, record_id, partial=...)` is the list after a write:
a write into part of the text puts the record after those already there (starting from `FADEN_AI_RECORD` when there is
no list), a write of the whole text or a new shape leaves only the record. `office_shape_records(records, record)` is
what readers use: the list, and the single tag's record when the list misses it. The .NET SDK has the same
(`OfficeMarks.ShapeRecordsAfterWrite`, `ShapeRecords`).

The Python SDK has these helpers and the names (`OfficeMarks`), but no marker that writes into Word, Excel or
PowerPoint yet: the host that talks to Office writes the bookmark, the custom XML part (`office_custom_xml_part`) and the
document property (`office_document_property_value`) itself.

## The same in both SDKs

The TypeScript SDK, the .NET SDK and this one follow one order, one rule for what content needs, and write the same
marks, so what one writes the others read, and so does the server's detector. The test suites hold the same vectors, and
read the same files: `reader-text-vectors.json` for the text a reader sees, `edit-kind-vectors.json` for the edit kind
and its reason, `mark-split-vectors.json` for marks split by a later write and a record's text read back,
`office-anchor-vectors.json` for Office anchors and their parts, split by a later write, and a record's text read back
from them, `office-shape-vectors.json` for PowerPoint's shape tags. The Python SDK has no `markdown-html.json` file,
because it has no Markdown serializer.

The three SDKs also agree when a required layer cannot be prepared. With `on_missing: refuse`, each refuses before
anything is inserted when every marker of a layer the content needs raised in `prepare`, and reports the placement as not
written ([When the policy refuses](#when-the-policy-refuses)); the TypeScript and the .NET SDK from 0.3.2, where .NET
names the failure `ProvenanceRefusedException`.

| Step | What happens |
|---|---|
| 1 | The policy; the edit kind (request, declared output, `generated`; then the classifier); the receipt (a picture's own, else the answer's); the enrichers' facts. |
| 2 | Exempt content (in this order: `internal-technical`, `edit-kind`, `code`, `label`): inserted as it is, no record, one layer `metadata`, `record`, not applied, `reason` `exempt-edit`. |
| 3 | The markers that fit, by layer; the built-ins in this order: `server-record`, `image-guard`, `watermark-status`, `html-attribute`, `front-matter`, `key-value`, `sidecar`, `http-header`; then yours; the policy's label when none of them is a label. |
| 4 | The needed layers checked before signing; `refuse` refuses here. |
| 5 | The record signed; without one the content is refused, whatever the policy says: nothing inserted, no placement reported, `ProvenanceRefusedError`, the transcript naming `metadata`, `signed-record`, `server-unavailable`. Placed without a signed record instead: a 503 `provenance_off` from the person's server (`marking_off`), and an own AI whose device cannot sign (`unsigned`). |
| 6 | Prepare, insert, attach; the pipeline adds `host`, `sink-cannot-carry` when no host marker fits, and the watermark from the receipt when no marker gave it; the layers sorted by layer. An insert that raises after signing: every layer not applied (detail `insert failed: <error>`), reported with `written: false` and `failure`, then raised on. |
| 7 | Report, observers, transcript. |

| Needed layer | For | Holds when |
|---|---|---|
| metadata | a container sink, every picture | a host marker applied it (the server's record does not count) |
| watermark | text from `short_text_tokens` on, every picture | the receipt says it was applied |
| label | text, while the policy's `visible_label` is on | a label marker applied it |

| Where | The mark |
|---|---|
| YAML front matter | `ai-generated: true` and `ai-record-id: "<id>"` after the fields of front matter the file has (an earlier mark replaced, the rest byte for byte), or new front matter followed by a blank line; the text's own line breaks (CRLF when it has any). |
| Key-value | `ai-generated` = `true`, then `ai-record-id` = the id. |
| HTTP or mail header | `X-AI-Generated: <id>`. (`X-Faden-Provenance` is the gateway's header with an answer's receipt ids, not a mark.) |
| HTML | `<span data-ai-generated="<id>" title="<label> <id>">...</span>`; content that is one `<p ...>` with inline content gets it inside: `<p ...><span ...>...</span></p>` (white space around kept); a `div` around other block content (`p`, `div`, `ul`, `ol`, `li`, `table`, `h1`-`h6`, `blockquote`, `pre`, `section`, `article`, `header`, `footer`, `figure`, `hr`, `dl`); the label is `AI-generated`, `KI-generiert`, `Généré par IA`, `Generado por IA` or `人工智能生成`; attribute values escape `&`, `<`, `>` and `"` only. A later write inside a mark splits it into two siblings with the same attributes (a `div` first becomes a `span` around each line); a record's text is that of all its elements in document order, without other records' elements inside them. |
| Visible label | Before HTML `<p data-ai-label="<id>">[icon]<label></p>`; before Markdown `*<label>*` and a blank line, after its front matter; before plain text `<label>` and a blank line. |
| Sidecar | `<file>.provenance.json`, compact JSON: `{"contract":"provenance/v1","record":{...},"signature":"...","timestamp":"...","facts":{...}}`, the signed record as the server signed it; `timestamp` and `facts` only where there are some. |
| Office | Anchor `_faden_ai_` and the first 24 hex digits of the id, dashes removed (`office_anchor_name`: a hidden Word bookmark, an Excel name), and where a later write split a Word anchor, its later parts `<anchor>_2` to `<anchor>_99` (no leading zeros); the custom XML part `<provenance xmlns="https://fadenstack.com/ns/provenance/1.0"><record id="<id>" anchor="<anchor>" timestamp="<token>">JWS</record>...</provenance>`, with no declaration, no white space between elements, and `timestamp` only where there is one (`office_custom_xml_part`); the document property `AI-Generated-Content`, `true` and the ids newest first in at most 255 characters (`office_document_property_value`); the PowerPoint tags `FADEN_AI_RECORD` (the newest record) and `FADEN_AI_RECORDS` (every record whose words are in the shape, oldest first, space-separated); for a mail `X-AI-Generated`. The server's detector reads the ids from `customXml/` parts with the namespace and from `docProps/custom.xml`. |
| Invisible text (opt-in) | At the very end of the text: U+FEFF, then the bytes `46 44 4E 50 01` ("FDNP" and version 1) and the id's UTF-8 bytes, each byte one variation selector (0 to 15 as U+FE00 to U+FE0F, 16 to 255 as U+E0100 to U+E01EF): 42 code points for a UUID (`invisible_mark`, read back by `invisible_record_ids`). The U+FEFF in front keeps an emoji's own variation selector from running into the mark. |

## Testing a marker

```python
from fadenstack.provenance import check_marker, memory_sink

result = await check_marker(CrmNoteMarker(), sink=crm_sink, read=read_crm_marks)
assert result.problems == []
```

`check_marker` runs a marker through `place()` with a backend in memory and checks that it applied its mark, that the
mark reads back with the record's id (by `ProvenanceReader` for a `memory_sink`, or your `read`), that it did not
raise, and that nothing it wrote (into the content, fields, files or headers) holds personal data: mail addresses,
phone numbers, IBANs, or the names and prompt of its fixture (`FIXTURE`), a reply full of them. It returns a
`MarkerCheckResult` (`ok`, `problems`, `outcome`, `placement`, `record_id`, `written`, `found`). Give it content that
needs a mark: a label is exempt. Without `sink`, it uses a `memory_sink()` that carries every built-in carrier.

The fake gateway in `fadenstack.testing` serves the provenance routes (both verify routes too) and, with
`FakeProvenanceOptions(receipts=True)`, ends answers with receipts. See [Testing without a server](testing.md). The
Python SDK has no `PassThroughProvenance` for tests of tools yet: a test of a tool that calls `place()` adds the
module with `MemoryBackend` (`provenance_module(backend=MemoryBackend())`).

## Your part

The EU AI Act (Art. 50(2)) asks the provider of an AI system that generates text, pictures, audio or video to mark its
output as AI-generated in a machine-readable way and to make the marks detectable. If you put an agent you build with the SDK
into use under your own name, you may be its provider in the Act's sense. The server and this package carry most of the
work; declaring `output` on every tool that writes content people read, and placing it through `place()`, is yours.
Marks must not be removed: do not strip them in your hosts, and tell your users not to.

This package is a tool for that work. It does not make an app compliant, and nothing in it is a certification or a legal
opinion. Where the code stops:

- A tool that does not declare `output` is not checked. A tool that declares it and skips `place()` is recorded as
  unmarked, and fails its call only with `development=True`.
- The SDK never watermarks text itself. It records whether the model, the server or the person's endpoint did, and
  without a server it relies on the endpoint's mark and does not claim more than it can tell.
- A mark says where content came from. Anyone can write or remove one, and a host can strip it. A marker says whether
  its mark held when it read the content back, and only where the sink can be read back.
- A record signed on the device is signed by a key no trust list names, and it is dated by the device's clock until a
  time-stamp authority answers.
- Marks in Office documents, and the clipboard of a desktop program, are not checked against real programs here.
