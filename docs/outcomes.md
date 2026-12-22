# Outcomes and errors

A turn ends with a typed outcome, refusals included; only real failures raise.

When the server refuses a prompt, stops an answer, or a tool is not allowed, the turn still ends normally: its outcome
says what happened, and its notices say what to tell the user. The session goes on, and the user can send the next
message.

## The result of a turn

`session.send` returns an `AgentResult`, and `session.stream` yields it in the `TurnCompleted` event (its `type` is
`"turn_completed"`):

| Field | What it is |
|---|---|
| `turn_id` | The turn's id. |
| `outcome` | How the turn ended (a `ChatOutcome`). See below. |
| `text` | The answer's text. For an answer the server stopped, what was shown before it stopped. |
| `notices` | The notices to show, in order. |
| `usage` | The tokens the turn used, summed over its model calls: `prompt_tokens`, `completion_tokens`, `total_tokens`. `None` when the server reported none. |
| `receipts` | What the server said made the turn's answers, in order: a signed receipt per model call (`status == "signed"`), or `unsigned` with the reason when it could not sign one. A model call whose answer was not streamed carries only the receipt's id. Empty from a server that sends none. The transcript keeps each receipt's id with its answer. |

## Outcomes

| `outcome` | What happened |
|---|---|
| `ChatOutcome.COMPLETED` (`"completed"`) | The turn ended normally. |
| `ChatOutcome.PROMPT_BLOCKED` (`"prompt_blocked"`) | An input check refused the prompt. Nothing of it reached a model. |
| `ChatOutcome.RESPONSE_BLOCKED` (`"response_blocked"`) | An output check stopped the answer. Tool calls in it never run. |
| `ChatOutcome.TOOL_DENIED` (`"tool_denied"`) | At least one tool call was refused: by the tool mode, by the user, or by the server. The answer may still be complete. |
| `ChatOutcome.RATE_LIMITED` (`"rate_limited"`) | A limit of the server stopped the turn (429). The notice carries the server's message. |
| `ChatOutcome.AGENT_DISABLED` (`"agent_disabled"`) | The organisation turned the agent off (403 `agent_disabled`). The turn ended at once, or was refused without a request; the notice says "Your organisation turned this agent off." See [stop everything and the off-switch](stop-everything.md). |

`ChatOutcome` is a `StrEnum`, so an outcome compares equal to its string.

When a turn has both a refusal and a denied tool call, `prompt_blocked` or `response_blocked` wins over
`tool_denied`.

A refused prompt is never sent to the model again. Of an answer the server stopped, only the question stays in the
history that later requests carry. A turn that was rate limited or over budget is left out of later requests as well,
so the user can send the message again.

## Notices

A notice tells the user about a refusal or a limit. Notices arrive as `NoticeRaised` events (`type` is `"notice"`)
during the turn and are collected in `result.notices`:

| Field | What it is |
|---|---|
| `outcome` | What it is about: `prompt_blocked`, `response_blocked`, `tool_denied`, `rate_limited`, `round_limit`, `empty_answer`, or another value the server sends. A plain `str`. |
| `message` | What to tell the user. For a policy, this is the administrator's message. |
| `stage` | Where it happened: `input`, `output` or `tool`. Optional. |
| `category` | The kind of rule, for example `mode` when the tool mode hid a tool. Optional. |
| `decision_id` | The id auditors and support find the decision by. Optional. |
| `request_id` | The server's id for the request. Optional. |
| `retry_after` | For a limit (429): when to try again, as a `timedelta`, if the server said. Optional. |

A `round_limit` notice means the agent stopped calling tools after the most model calls a turn may make
(`use_max_rounds`, 16 by default). The turn's outcome is still `completed` or `tool_denied`. The model is asked once
more first, without tools and in the `off` mode, for a short account of what it did, what worked, what failed and what
is left; that account is the turn's text, and a call it makes then is never run. The note that asks for it goes with
that request only.

A call that fails again with the same arguments in one turn (the same tool, the same arguments hash) gets a line at the
end of its result from the second failure on: "[Note from the app: this call has now failed 2 times with the same
arguments. Change the arguments or the approach; do not send it again unchanged.]". The same call twice in one
round counts once. Log events 2032 (the account asked for) and 2033 (a repeated failure).

An `empty_answer` notice means a model call ended with no text and no tool call, and was not refused or stopped: the
user would otherwise see nothing. Its `category` is `length` when the model used up its length first, often while
thinking (finish reason `length`). The outcome stays what it was. Offer the user a retry, as for a failed turn.

```python
result = await session.send("Delete pages 3 to 5.")
if result.outcome != "completed":
    for notice in result.notices:
        show_notice(notice.message, notice.decision_id)
```

## Errors

Errors are raised only when a turn cannot run or cannot finish: the server cannot be reached, the sign-in is gone,
the server answered with an error that is not a refusal, or the answer broke off. A turn that fails is recorded with
the status `error` and left out of later requests. `stream` yields no `TurnCompleted` for it: it ends with the error,
after the events before it.

All the SDK's errors derive from `FadenstackError`:

| Error | When |
|---|---|
| `FadenstackSignInRequiredError` | The agent's sign-in is gone: never made, expired or revoked. Sign in again. |
| `FadenstackUnreachableError` | No answer at all: the address is wrong, the server is down, or its certificate is not trusted. `__cause__` is the transport's error. Only a network failure of the transport (`httpx2.TransportError`, a timeout included) counts. |
| `FadenstackApiError` | The server answered with an error. `status` is the HTTP status, and `code`, `type` and `param` are the error's fields. |
| `FadenstackAuthenticationError` | A `FadenstackApiError` for 401. The client has already retried once with a renewed token. |
| `FadenstackPermissionError` | A `FadenstackApiError` for 403: the user may not do this, for example without a grant for the agent or when the agent is retired. |
| `FadenstackRateLimitedError` | A `FadenstackApiError` for 429. `retry_after` (a `timedelta`) says when to try again, if the server said, and `code` which limit applied. In an agent's turn this becomes the outcome `rate_limited` instead. |
| `FadenstackStreamError` | An answer that had started broke off, and the server said so. `code` is the server's code. |
| `BodyTooLargeError` | An answer the SDK reads whole was over 32 MiB (`SERVER_MAX_BODY_BYTES`). A declared `Content-Length` over the limit is refused before reading. The message is "The server's answer was larger than the SDK accepts." It derives from `FadenstackError`, so code that handles that error needs no change. Streamed answers have their own limits. MCP connections over HTTP have no SDK limit. |
| `FadenstackError` | Also raised on its own, for example when the server did not answer within `timeout` (5 minutes by default), when the agent's profile requires a module the builder does not have, or when your own transport raised something other than a network failure (its error is the `__cause__`). |

When you stop a turn, the task is cancelled and `asyncio.CancelledError` is raised. `is_cancelled_error(error)` from
`fadenstack.client` is true for it, so code that catches broadly can tell a stop from a failure. Do not swallow it: let it go on.

Mistakes in your code raise Python's own errors: `FadenstackHttpsRequiredError` (a `ValueError`) for an address that is
not an `https://` URL (unless you allowed `http://`), a `ValueError` for other values that are not allowed, a `TypeError`
for an argument that is missing or of the wrong kind, and a `RuntimeError` for a second turn while one runs or an
incomplete builder.

```python
import asyncio

from fadenstack.client import (
    FadenstackApiError,
    FadenstackSignInRequiredError,
    FadenstackUnreachableError,
)


async def ask(text: str) -> None:
    try:
        show_result(await session.send(text))
    except asyncio.CancelledError:
        raise  # the user stopped it: not a failure, and not to be swallowed
    except FadenstackSignInRequiredError:
        show_sign_in()
    except FadenstackUnreachableError:
        show_offline()
    except FadenstackApiError as error:
        show_error(f"{error.status}: {error.message}")
```

## Errors in your tools

An error raised by your tool does not end the turn. The model gets `Error:` and the message as the tool's result, the
`ToolCallCompleted` event has the outcome `error`, and the model decides what to do next. The same goes for a tool the
model names that does not exist, and for arguments that fail the checks. See
[Tools and approvals](tools.md#arguments-are-checked-first).
