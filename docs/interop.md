# Interop

How a Fadenstack agent talks to the rest of the ecosystem: AG-UI-shaped events for AG-UI clients, hooks that watch (and can tighten) model calls and tool calls, and the Microsoft Agent Framework. OpenTelemetry is not in the Python SDK yet.

## AG-UI events

[AG-UI](https://docs.ag-ui.com) is the open protocol agent front ends speak. The SDK's own code keeps using the native `AgentEvent`s; `ag_ui_events` is an adapter over that stream, so a third-party AG-UI client can render a Fadenstack agent. The event types are the SDK's own and follow AG-UI 1.0.4 (`AgUiEvent`, in `fadenstack.agents`); the package has no runtime dependency on an AG-UI library. The Python SDK writes the same JSON as the TypeScript and .NET SDKs for the same events.

```python
from fadenstack.agents import ag_ui_events, ag_ui_json

session = await agent.start_session()
async for event in ag_ui_events(session.stream("Delete page 8"), thread_id=session.id):
    response.write(f"data: {ag_ui_json(event)}\n\n")  # one AG-UI event per SSE message
```

`ag_ui_json(event)` is the event's JSON: compact, `type` first (`RUN_STARTED`, `TEXT_MESSAGE_CONTENT`, ...), camelCase keys, `metadata` last, non-ASCII text as it is. The `clock` parameter of `ag_ui_events` gives each event's `timestamp` (milliseconds since the Unix epoch) in place of the system clock, for tests. A run that stops on an approval looks like this:

```json
{"type":"RUN_STARTED","timestamp":1700000000000,"threadId":"thread-1","runId":"turn-1","metadata":{"toolMode":"ask"}}
{"type":"TOOL_CALL_START","timestamp":1700000000001,"toolCallId":"call-2","toolCallName":"delete_page","metadata":{"toolClass":"destructive","source":"host"}}
{"type":"TOOL_CALL_ARGS","timestamp":1700000000002,"toolCallId":"call-2","delta":"{\"page\":8}"}
{"type":"TOOL_CALL_END","timestamp":1700000000003,"toolCallId":"call-2"}
{"type":"RUN_FINISHED","timestamp":1700000000004,"threadId":"thread-1","runId":"turn-1","outcome":{"type":"interrupt","interrupts":[{"id":"call-2","reason":"approval_required","message":"Deleting cannot be undone.","toolCallId":"call-2","metadata":{"toolName":"delete_page","toolClass":"destructive","source":"host"}}]}}
```

### The mapping

| Fadenstack event | AG-UI event |
|---|---|
| a turn starts | `RUN_STARTED` (`threadId`, `runId`; `metadata.toolMode`) |
| a turn completes | `RUN_FINISHED`, outcome `success`; `result.outcome` says how the turn ended (`completed`, `prompt_blocked`, `response_blocked`, `tool_denied`, `rate_limited`, `agent_disabled`); `usage` has the token counts when the model reported them |
| the stream fails (a stopped turn) | `RUN_ERROR` (`message`); a cancellation is raised on instead |
| a text delta | `TEXT_MESSAGE_START` (once), `TEXT_MESSAGE_CONTENT` per delta, `TEXT_MESSAGE_END` when anything else comes |
| a reasoning delta | `REASONING_START`, `REASONING_MESSAGE_START`, `REASONING_MESSAGE_CONTENT` per delta, `REASONING_MESSAGE_END`, `REASONING_END` |
| a tool call starts | `TOOL_CALL_START` (`metadata.toolClass`, `metadata.source`), `TOOL_CALL_ARGS` (the arguments as one JSON text), `TOOL_CALL_END` |
| a tool call ends | `TOOL_CALL_RESULT` (`content` is the result text; `metadata.outcome` is `ok`, `error`, `denied` or `cancelled`, `metadata.durationMs`) |
| a call waits for the user (the approval card) | `RUN_FINISHED` with outcome `interrupt`: one interrupt, `id` and `toolCallId` are the call's id, `reason` is `approval_required`, `message` is the reason the card shows |
| the user answers | the next event opens a new run on the same thread: `RUN_STARTED` with `runId` `{turnId}.2` and `metadata.resumes` (`interruptId`, `approved`); a denied call ends with a `TOOL_CALL_RESULT` whose `metadata.outcome` is `denied` |
| a governance notice (a refusal, a limit) | `CUSTOM` `faden.notice` |
| citations, a PII notice, a left-out attachment, the provenance mark (gateway words) | `CUSTOM` `faden.citations`, `faden.pii`, `faden.pii_pictures_unchecked`, `faden.attachment_left_out`, `faden.provenance`, with the gateway's value |

Details that matter to a client:

- **Interrupt.** AG-UI 1.0 models a pause as a `RUN_FINISHED` event with an `interrupt` outcome, and the answer as a new run. The adapter follows it, so an off-the-shelf client shows the approval as an interrupt, and the events after the answer belong to the run `{turnId}.2`. The native stream itself keeps going in one turn; only the AG-UI view splits it.
- **Session state.** The SDK has no session state to send, so `STATE_SNAPSHOT` and `STATE_DELTA` are not produced.
- **Not sent.** The gateway round (the history the SDK keeps for the next request), the pictures a tool returns, the `ContextTrimmed` counts, and any header or secret. Tool arguments and results go as the native events carry them.
- **Ids.** `messageId` is `{turnId}-m1`, `{turnId}-m2`, ... for text and reasoning, and `{turnId}-result-{callId}` for a tool result. `threadId` is the one you pass, else the first turn's id.

## Hooks

Hooks are the app's own code that runs before and after each model call and each tool call. Use them to audit, to keep your own log, to annotate a call, or to make a tool call stricter than the policy made it. They are documented and stable; they build on `add_chat_stage` and `add_tool_stage`. The .NET SDK has the same hooks (`IAgentHooks`, `AgentHooks`, `AddHooks`) with the same semantics, and the TypeScript SDK has them as `AgentHooks` too.

```python
from datetime import timedelta

from fadenstack.agents import FadenstackAgent, ToolCallHookContext, ToolCallHookResult, ToolHook


class Audit:
    name = "audit"

    def before_tool_call(self, call: ToolCallHookContext):
        # Our own tool "export_report" is always shown to the person, even where the policy would run it.
        if call.source == "host" and call.tool_name == "export_report":
            return ToolHook.ask("Exports leave the building.", {"audit": "export asked"})
        return None

    def after_tool_call(self, result: ToolCallHookResult) -> None:
        took = result.duration / timedelta(milliseconds=1)
        print(f"{result.tool_name} {result.outcome} in {took:.0f} ms")


agent = (
    FadenstackAgent.create_builder()
    .use_client(client)
    .add_hooks(Audit(), 0)
    .build()
)
```

`AgentHooks` is a `Protocol`: give `add_hooks` any object with the methods you want, or subclass `AgentHooks` and override them. Every method is optional and may be a plain function or a coroutine function. A `before_tool_call` that returns nothing goes on as the policy decided. There is no `signal` parameter: cancelling the task cancels the turn.

### The four points

| Point | Method | What the hook sees |
|---|---|---|
| Before a model call | `before_model_call(context)` | `agent_name`, `session_id`, `turn_id`, `round`, `model`, `message_count`, `tool_count`. |
| After a model call | `after_model_call(result)` | The same ids, `outcome` (`HookOutcome.OK`, `ERROR`, `DENIED`, `CANCELLED`), `duration` (a `timedelta`), `input_tokens` and `output_tokens` when the model said, `tool_call_count`. |
| Before a tool call | `before_tool_call(context)` | `tool_name`, `source` (`host`, `mcp`, `gateway`, `skills`, ...), `server`, `tool_class`, `call_id`, `arguments` (a frozen copy), `arguments_sha256` (their hash, as the card and the record of tool calls have it), and `decision`: what the policy decided (`ToolPolicyDecision.RUNS`, `ASKS`, `REFUSED`). It may return a verdict. |
| After a tool call | `after_tool_call(result)` | The same, except `arguments` and `arguments_sha256`, which it does not carry, plus `outcome` (`HookOutcome.OK`, `ERROR`, `DENIED`, `CANCELLED`), `duration` (without the time the person took to answer a card) and `result_text` for the app's own (`host`) tools only. |

A model hook sees no prompt and no answer text. If your app wants to be able to show them, offer it once with `builder.use_hook_content()`: `messages` and `text` are then filled, but only while [content logging](#content-logging) is on. They are `None` otherwise, and always `None` after a restart until the person switches it on again.

## Content logging

Prompts, answers, tool arguments and tool results are the person's data. The rule (ASVS 5.0 V16, security logging): content is **off by default**, switching it on is **the person's choice**, it **ends at a set time**, and it is **visible while it is on**.

- **`use_hook_content()` offers, it does not switch on.** The model hooks see message and answer text only while `agent.content_logging.is_on`.
- **The person switches it on for a time.** `agent.start_content_logging(duration)` takes a `timedelta` of 15 minutes to 24 hours (`CONTENT_LOGGING_MIN`, `CONTENT_LOGGING_MAX`; an app's settings should offer 1 hour, 4 hours and 24 hours, 1 hour first: `CONTENT_LOGGING_DEFAULT`); `agent.stop_content_logging()` ends it at once. It ends by itself at `content_logging.until` (an aware UTC `datetime`): a timer ends it, and every check also compares the clock, so a machine that slept cannot overrun it. It is not kept across restarts: a new agent starts with it off. `content_logging.on_changed(listener)` is called when it goes on or off, also when it ends by itself, and returns a function that stops the listener.
- **It can be refused.** `start_content_logging` raises `ContentLoggingError` (`reason` is `ContentLoggingRefusal.NOT_OFFERED` or `FORBIDDEN_BY_POLICY`) when the app did not offer content logging, or the [machine policy](machine-policy.md) says `contentLogging: "forbidden"`. `content_logging.can_start` says whether it can be started, so an app shows its control only then. A duration outside the bounds raises a `ValueError`.
- **A development setup calls `start_content_logging` itself**, for example right after `build()`.
- **Each start and stop is logged** (event ids 2083 and 2084, level `information`) with the time it was set to end, and with no content. It is only a local log entry: core has no client event for it, so nothing is sent to a server.
- **What the person sees.** The Python SDK has no chat panel, so it draws no band. Your app must show one while content logging is on, for example: "Content logging is on until 14:30. Prompts and answers are written to the app's logs." with a *Stop* button, using `until` in the person's locale, and put a choice of 1 hour, 4 hours or 24 hours with *Start* and *Stop* in its settings, shown only when `can_start` is true. Say what is logged, and that it ends by itself.
- **Content that was written stays.** The SDK cannot know where a host's own logger writes. Prompts and answers written while content logging was on stay in the host's logs until the host deletes them: keep them no longer than the logs' retention, and delete them with "Remove my data" (`agent.delete_my_data`). The SDK's own logs never hold content, so it has nothing to delete here.

A tool call that the policy refused (the tool mode hides it, the gateway or the server's check denies it) is still shown to the hooks with `decision` `ToolPolicyDecision.REFUSED`, so they can audit it, and their answer is dropped. A tool the model made up, a call with invalid arguments and a person's own host command are not hooked.

### The rule that keeps the floor

`before_tool_call` runs **after** the policy decided (OWASP ASVS 5.0 V8: authorization is enforced in a trusted layer, and app code cannot widen it). Its answer can only be:

- `ToolHook.continue_()` (or nothing): go on as the policy decided.
- `ToolHook.ask(reason)`: ask the person about this very call, in every tool mode. The approval card shows with the reason (cut to 500 characters) and offers allow once and deny only. Nothing standing answers it: no earlier "allow for this chat" or "allow always", no grant for a time, a stretch of work or Bypass. With no approval handler (headless) the call is declined.
- `ToolHook.deny(reason)`: refuse. The reason is cut to 500 characters and reaches the model as a declined call (`'name' was declined by the app (reason).`). The turn ends as `tool_denied`.

There is no answer that approves a call the policy would ask about or refuse. A verdict is a `ContinueVerdict`, an `AskVerdict` or a `DenyVerdict`, and the SDK reads only `ask` and `deny` as changes; any other value counts as "go on". The context a hook gets is frozen, so a hook cannot lower or change a tool's class or the policy's decision. A destructive or unclassified call still shows its card after any hook; a hook that raises counts as "go on".

### The approval card

Two more optional points tell a hook when the person is asked about a call the hooks saw, and how they answered, with the ids of that call:

| Point | Method | What the hook sees |
|---|---|---|
| The person is asked | `approval_requested(context)` | `agent_name`, `session_id`, `turn_id`, `tool_name`, `source`, `server`, `tool_class`, `call_id` (the one `before_tool_call` saw), `arguments_sha256` (the same hash `before_tool_call` saw), `asked_by_hook` (a hook's `ask` made this card: allow once or deny only). No arguments, no target, no reason. |
| The card was decided | `approval_decided(result)` | The same, plus `outcome` (`ApprovalOutcome.ALLOWED`, `DENIED`, `TIMED_OUT`, `CANCELLED`) and, for an allowed call, `scope` (`once`, `chat`, `always`, `grant`). |

- **Which call.** A tool's `describe` gets the arguments alone, so two chats making the identical call cannot be told apart by it. Use `session_id` and `call_id` together: a call's id is unique only within its session.
- **Order.** A call that asks goes: `before_tool_call`, the tool's `describe`, `approval_requested`, the approval handler (the card), `approval_decided`, the tool (only when the outcome is `allowed`), `after_tool_call`. `approval_requested` runs in the before-hooks' order, `approval_decided` in the after-hooks' order.
- **When.** Only when the person is asked: a call that runs unasked, or that a standing approval or a grant answers, gets neither. A hook's `ask` always gets both. Every `approval_requested` is followed by exactly one `approval_decided`, and a hook hears how a card ended only if the card reached it (a turn stopped while the hooks are being told of a card leaves the hooks after that point without either); `CANCELLED` means the asking ended without an answer (the turn was stopped, or the approval handler failed), `DENIED` includes the SDK's own handler when the app set none. A call the gateway holds for the person (a gateway tool) and a person's own command are not hooked.
- **They only watch.** What they return is ignored. One that raises is logged (2060, as below) and changes nothing: the person's answer stands, a call they did not allow does not run, and the run goes on.

```python
from fadenstack.agents import ApprovalOutcome, ToolApprovalHookContext, ToolApprovalHookResult

shown: set[tuple[str, str]] = set()


class Lane:
    def approval_requested(self, card: ToolApprovalHookContext) -> None:
        shown.add((card.session_id, card.call_id))

    def approval_decided(self, card: ToolApprovalHookResult) -> None:
        if card.outcome != ApprovalOutcome.ALLOWED:
            shown.discard((card.session_id, card.call_id))
```

### Notes

A verdict can carry short notes: `ToolHook.continue_({"ticket": "T-42"})`. They are kept in the `notes` field of the call's `tool.execution_complete` entry in the transcript, on the device, and never sent to the server. A call keeps at most 8 notes (all hooks together); a key is cut to 64 characters and a value to 200.

### Order

Before-hooks run in ascending `order`, then in the order they were added. After-hooks run in the reverse order. The first hook that denies ends the line: later before-hooks are not asked (they still get their after-call).

### A hook that raises

A hook that raises never breaks the run. The SDK logs warning 2060 with the hook's name (its `name` attribute, else its class's name) and the error's type, never the message or any content (ASVS 5.0 V16), and treats the hook as having said "go on as the policy decided".

## Microsoft Agent Framework

The extra `maf` (`pip install "fadenstack-sdk[maf]"`) adds `fadenstack.maf`, which makes a `FadenstackAgent` an agent of the Microsoft Agent Framework (`agent-framework-core`), so the framework's workflows and hosting can run it. The .NET SDK has the same bridge, as `FadenstackAgent` implementing `AIAgent`. Importing `fadenstack.maf` without the extra raises an `ImportError`, and `fadenstack.agents` never imports the framework.

```python
from fadenstack.maf import as_maf_agent

maf_agent = as_maf_agent(agent)
session = await maf_agent.start_session()
response = await maf_agent.run("Summarise the open document.", session=session)
print(response.text)

async for update in maf_agent.run("And the next page?", stream=True, session=session):
    print(update.text, end="")
```

What the bridge is:
- **A face, not a new loop.** A run is one turn of a `ChatSession`, with the same tools, approvals, policy and local transcript as a native one. Give the agent an approval handler (`use_approvals`) before you run it this way: without one, every call that needs a person is declined.
- **`FadenstackMafAgent`** is a framework `BaseAgent`. Its id is the agent's slug; its name is the profile's name once the agent started (`await maf_agent.start()`, or a run).
- **Sessions.** `create_session()` hands out a session that starts one of the agent's own sessions at its first run; `start_session()` does it at once. `serialize_session(session)` and `restore_session(serialized)` hold only the session's id, under the key `SESSION_ID_KEY`: the transcript stays in the device's encrypted store and never enters the framework's state. A session this device does not have raises.
- **What a run takes.** The text and the pictures of the user messages. The agent keeps its own history and instructions, so other roles are not taken, and the framework's per-run options are not used: the agent's own policy decides. Cancelling the task cancels the turn.
- **What comes back.** A whole answer, or updates as the turn goes on: text, reasoning, the tool calls (marked as informational: the agent runs its tools itself, so the caller never runs them again), their results, and at the end the usage and the finish reason. The turn's outcome and whole result are in the response's `additional_properties` under `OUTCOME_PROPERTY` (the outcome's value, such as `completed`) and `RESULT_PROPERTY`.
- **`ContextProviderAdapter`** calls a framework `ContextProvider` from the agent's own loop, before a turn (`before_turn`) and after it (`after_turn`). A turn that failed is not told to the provider.

## OpenTelemetry

The Python SDK has no OpenTelemetry integration yet. The .NET SDK has it as an opt-in (`UseOpenTelemetry`): see its `docs/interop.md`. Until the Python SDK has it, the [hooks](#hooks) give an app the same facts to export itself: a model call's and a tool call's outcome, duration and token counts, with no content unless the person switched [content logging](#content-logging) on.
