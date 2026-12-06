# Approvals

This page is for app developers: what asks the person, what no level skips, and what survives a restart. [Tools and approvals](tools.md#approvals) has the details of the handler and the decision order, and [Server-held grants and Bypass](server-grants.md) has the grants.

It follows OWASP ASVS 5.0 chapter V8 (authorization is decided in a trusted layer, not by the model) and OWASP Top 10 for LLM Applications 2025, LLM06 (excessive agency: a person approves high-impact actions).

## The levels

The person picks a level for each conversation (`session.tool_mode`). The level decides, per tool class, whether a call runs, asks or is hidden. [Tools and approvals](tools.md#tool-modes) has the rest.

| Level | Read | Write | Destructive and unclassified | What it is |
|---|---|---|---|---|
| Read only (`ToolMode.READ_ONLY`) | runs | hidden | hidden | The model can look, not change. |
| Ask (`ToolMode.ASK`) | runs | asks | asks | The default; sessions start here unless the agent's author or `use_default_tool_mode` set another. |
| Auto (`ToolMode.AUTO`) | runs | runs | asks | Changes run; the risky ones still ask. |
| Bypass (`ToolMode.BYPASS`) | runs | runs | runs where the gateway covers the call | The server's grant for one conversation, after a second sign-in. |

Below Auto, a call to an open-world tool asks too. A chat set to `BYPASS` without its server grant runs in `AUTO` (`session.effective_tool_mode` says which).

## Standing approvals

A standing approval spares a question the level would ask. The request offers only the ones that apply (`ApprovalRequest.can_allow_for_session`, `can_allow_always`).

| Kind | Covers | Held |
|---|---|---|
| Once (`ApprovalDecision.approve()`) | This call. | Nowhere. |
| For this chat (`approve_for_session()`) | One tool, this conversation. | The session object's memory; a chat opened again asks again. |
| Always (`approve_always()`) | One tool, on this device. | An `ApprovalStore`: by default `FileApprovalStore`, a file at `users/<user>/approvals/<agent>.json` in the data folder, sealed with an HMAC-SHA256 under the key in `approvals-seal.key` (the same sealing the .NET SDK uses; the TypeScript SDK seals with AES-GCM in a browser). Each record keeps the tool's source and server, so a new MCP server bringing a tool of the same name inherits no "always". A record that fails to open answers nothing and the person is asked again. |
| For a time (`ApprovalDecision.approve_for(duration)`) | One tool, a chosen time. | A server grant. |
| For a stretch of work (`session.offer_work(places, reason)`) | Named places and classes, for a time. | A server grant. |

A server grant is read from the server for each covered call and once more as the call goes out, so a grant that ended meanwhile runs nothing. A time or work grant does not cover a call on the never-skip list below, nor a destructive or unclassified one.

## The never-skip list

These ask, or are refused, at every level, Bypass included. Bypass skips questions, not rules. The list is in code as `ApprovalFloor` (`ApprovalFloor.NEVER_SKIPPED`, in this order, exported from `fadenstack.agents`) and is tested at ask, auto and bypass.

| Id | What | Where it is decided |
|---|---|---|
| `refused` | Deny rules, and hidden or refused tools. | The call does not run and nobody is asked; the turn's outcome is `tool_denied`. |
| `ask_first_rule` | An administrator's "Ask first" rule. | The gateway marks the call `rule: true`; `ApprovalRequest.required_by_rule` is set. The person's "for this chat" or "always" does not answer it. |
| `author_always` | The author's `approval: always` in the tool contract. | Asks every time, like a rule. (`never` and `ask` are not on the list: `ask` can be answered by the person's "for this chat" or "always".) |
| `physical` | A tool that acts in the physical world. | See the note below. |
| `open_world_tainted` | An open-world tool in a turn that read untrusted content. | See the note below. |
| `mcp_server_question` | A question an MCP server asks the person itself (elicitation). | The Python SDK's MCP client declares no elicitation, so a server cannot ask, and nothing answers for the person. A question would have to go to the person. |
| `gateway_held` | A call the gateway holds for the person (a gateway tool's approval). | The person is asked and the SDK sends their answer. Bypass does not answer the gateway: only the server may skip its own question. |

**Not marked yet.** Neither the SDK nor the gateway has a marker for `physical` and `open_world_tainted` (`ApprovalFloor.NOT_MARKED_YET`). Until they do, a tool of that kind needs `approval: always` in its contract or an administrator's "Ask first" rule to be held to the floor.

**The app's own hook.** A hook that answers `ToolHook.ask(reason)` ([Hooks](interop.md#hooks)) makes the call ask like a rule, at every level: the card carries the hook's reason, offers allow once and deny only (`required_by_rule` is set), and nothing standing answers it, no "for this chat", no "always", no grant for a time, a stretch of work or Bypass. It is the app's rule, not on the list.

**Destructive and unclassified calls** (`destructive_or_unclassified`, `ApprovalFloor.DESTRUCTIVE_OR_UNCLASSIFIED`; not on the list) ask at every level except Bypass. Bypass covers them only where the tenant allows it, after the second sign-in ([Bypass](server-grants.md#bypass)), and only the calls the gateway says the conversation's grant covers; the rest still ask.

## The arguments of a call the gateway holds

From core 0.7.1 the event of a call the gateway holds for the person carries the call's `arguments` text (cut at 8000 characters), `argumentsTruncated` when it was cut, and `argumentsSha256`. The SDK fills `ApprovalRequest.arguments` from it, so your card can show them as it does for the app's own calls: when the text is a complete JSON object, its members; when it was cut or is not a JSON object, the text as one read-only value, and `ApprovalRequest.arguments_shortened` is true, for a note such as "The arguments are shortened." The Python SDK has no card of its own, so it ships no such text. An older gateway sends none, and `arguments` is empty. The record of tool calls takes the hash from the same event. .NET: `ApprovalRequest.Arguments`, `ArgumentsShortened`.

## After a restart

Neither SDK stores a pending approval card. When the process ends or restarts, the turn ends and the person asks again. What survives a restart is "Allow always", sealed as above. A Bypass grant is the server's; `agent.grants.pause_bypass()` and `resume_bypass()` carry it across a restart ([Bypass](server-grants.md#bypass)).

## The person's reason

A person who declines can say why ("Say why"). Pass it as `ApprovalDecision.deny(reason)`. The SDK cleans it with `clean_reason` (control characters and invisible marks out, trimmed) and cuts it to 500 characters (`MAX_REASON_CHARS`). The cleaned text reaches the model's next turn as part of the tool result and is kept in the transcript's `approval.decision` entry as `reason`. It is the person's own text, so it is not fenced like untrusted data.

## Delegation

This SDK has no delegation between agents on a device, so there is no "for this task" answer to protect. In the .NET SDK a call the other agent asks about every time (`DelegationApprovalRequest.AsksEveryTime`) is never answered from "for this task" ([Parity](parity.md)).
