# The chat panel

The Python SDK has no chat panel. This page says what it has instead, so an application draws its own chat from the same parts.

The TypeScript SDK has a ready-made chat for React and Vue: view models (`@fadenstack/ui`), a shared look (`@fadenstack/ui-web`) and two skins. The .NET SDK has the same view models for WPF and Avalonia (`Fadenstack.UI`). The Python SDK is a library for programs: scripts, services and desktop programs. It has no window, no view model, no stylesheet, no panel texts and no skin. It makes no claim about a screen: whatever your application draws, it draws.

What the panel does for a person is still yours to do. The sections below name each job and the SDK part that gives you what you need.

## What Python has instead

| The panel's job | What to use |
|---|---|
| Show an answer as it arrives, with the tools it used | The events of a turn: `session.stream(...)` ([Stream a turn](agent.md#stream-a-turn)). |
| Ask the person before a tool runs | An approval handler: `builder.use_approvals(handler)` ([Tools and approvals](tools.md#approvals)). |
| Speak to a web front end that already knows AG-UI | `ag_ui_events` and `ag_ui_json` ([Interop](interop.md#ag-ui-events)). |
| Run a command the person chose, outside the model's turn | `session.invoke_tool` ([Host commands](host-commands.md)). |
| Show the record of what the agent did | The transcript and the record of tool calls ([Sessions on the device](sessions.md), [Record of tool calls](audit-log.md)). |
| Mark AI-generated content | The provenance module ([Marking AI-generated content](provenance.md)). |
| Tell the person that content logging is on | `agent.content_logging` ([Interop](interop.md#content-logging)). |
| Let the person manage local tools | `McpToolsCatalog` ([Local MCP servers](local-mcp.md#the-tools-view)). |

## Draw a conversation from events

A turn is a stream of events, in order: the turn starts, text and reasoning arrive in pieces, tools start and end, an approval is asked and decided, a notice is raised, and the turn completes. Every event has a `turn_id`. The classes are in `fadenstack.agents.events`.

```python
import contextlib

from fadenstack.agents.events import (
    ApprovalRequested,
    NoticeRaised,
    ReasoningDelta,
    TextDelta,
    ToolCallCompleted,
    ToolCallStarted,
    TurnCompleted,
)

async with contextlib.aclosing(session.stream("What is on page 7?")) as events:
    async for e in events:
        if isinstance(e, TextDelta):
            screen.append_answer(e.text)
        elif isinstance(e, ReasoningDelta):
            screen.append_thinking(e.text)
        elif isinstance(e, ToolCallStarted):
            screen.show_tool(e.call_id, e.name, e.tool_class, e.source)
        elif isinstance(e, ToolCallCompleted):
            screen.finish_tool(e.call_id, e.outcome, e.duration)
        elif isinstance(e, NoticeRaised):
            screen.show_notice(e.notice.message)
        elif isinstance(e, TurnCompleted):
            screen.finish(e.result.outcome)
```

`screen` stands for your own code. The table of events, with their fields, is in [Stream a turn](agent.md#stream-a-turn). Three points are worth drawing:
- **The tool's class and source.** `ToolCallStarted` carries them. Show a tool of a server (`source` is `gateway`) and a tool of an MCP server on this device (`mcp`) in a way that tells the person where it runs.
- **Notices.** A refusal or a limit comes as a notice with a message to show on the turn ([Outcomes and errors](outcomes.md#notices)). The message of a policy is the administrator's own.
- **A turn that stops.** A stopped or failed turn yields no `TurnCompleted`: the stream raises, and your screen ends the turn there.

## Approval cards

A tool that asks does not run until your handler answers. Draw a card from the `ApprovalRequest`: the tool's name, its class, where it comes from, why it asks (`reason`), what it acts on (`target`), and for an MCP tool the server's label. Offer only the answers the request allows (`can_allow_for_session`, `can_allow_always`, `grant_durations`). The fields, and what each answer holds, are in [Tools and approvals](tools.md#approvals) and [Approvals](approvals.md).

The handler is called once for each card, and its answer is the person's. A handler that waits for a person can wait; the turn waits with it. Without a handler, every call that asks is declined.

The events `ApprovalRequested` and `ApprovalDecided` tell your screen that a card is open and how it ended. They are for drawing: the answer goes through the handler.

## Use an AG-UI front end

If your front end already speaks [AG-UI](https://docs.ag-ui.com) (a CopilotKit or assistant-ui chat, for instance), you do not need to draw anything from native events. Translate the stream, and send each event to the page over server-sent events:

```python
from fadenstack.agents import ag_ui_events, ag_ui_json

async for event in ag_ui_events(session.stream(message), thread_id=session.id):
    await send(f"data: {ag_ui_json(event)}\n\n")
```

An approval ends the AG-UI run with an `interrupt`, and the person's answer opens the next run on the same thread. [Interop](interop.md#ag-ui-events) has the whole mapping. Your server still owns the approval handler: the browser answers it, and your handler returns what the browser said.

## Show what the person must see

Some things a person should always be able to see are not in a stream of text. Each has a part of the SDK behind it, and the screen is yours:
- **That content logging is on, and until when.** `agent.content_logging.is_on` and `until`. Show a band while it is on, with a way to stop it ([Content logging](interop.md#content-logging)).
- **What a mark means.** When the provenance module marks content, the mark and its record are in [Marking AI-generated content](provenance.md).
- **Which mode the chat is in.** `session.tool_mode` and `session.effective_tool_mode` (a chat set to Bypass without its server grant runs in Auto). Let the person change it by setting `session.tool_mode` (the next turn runs in it) and show the one that is in force ([Approvals](approvals.md#the-levels)).
- **That the agent was turned off.** The outcome `agent_disabled` and its notice ([Stop everything and the off-switch](stop-everything.md)).

Texts are your own. The SDK ships no panel texts, so write them in the languages your application supports. The server's messages (a policy's refusal, a limit) arrive in the server's words, and `agent.profile.user.language` is the language the person picked for all their clients.

## Host commands

A person's own command (a button, a slash command) runs through `session.invoke_tool`, not through the model. It has no `beforeCommand` option and no chat view model; the example in [Host commands](host-commands.md) wraps `invoke_tool` instead. Hooks do not see a person's own command ([Interop](interop.md#hooks)).

## Other frameworks

There is nothing to bind: the events are plain Python objects, so any toolkit can draw them. A web application keeps the UI in the browser and the agent on the server; a desktop toolkit (Qt, Tk, a web view) runs the stream in its own event loop. If the toolkit has its own loop, run the SDK's tasks on an asyncio loop in a thread of their own, and hand each event to the toolkit's thread the way the toolkit asks. Cancel a turn by cancelling its task, or with `session.stop()`.
