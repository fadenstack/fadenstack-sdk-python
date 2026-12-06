# Server-held grants and Bypass

The server can hold what a person let the agent do for a while without asking: a grant for **a time** for one tool, a
grant for **a stretch of work** in some places, and **Bypass**, which switches approvals off in one conversation. The
SDK offers all three, on the same wire as the .NET SDK.

The profile must advertise `approval_scopes.grant`, provide approval limits and identify the authenticated device.
Older servers offer no time/work permissions. `agent.grants.settings`, `choices` and `bypass_choices` are empty
unless the server says so: an `approvals` block without the feature is not read as grants. Native permissions and the
stricter tool class still apply; a time or work grant does not cover an administrator's approval floor, contract
`approval: always`, or a destructive or unclassified action. Bypass covers the destructive and unclassified calls
the gateway says it covers, in its own conversation, and nothing else that asks every time (see
[Bypass](#bypass)).

## A grant for a time

The shared approval request offers `grant_durations` only for eligible calls: a read or write the agent's limits cover,
within its longest grant. Your approval card draws those choices. A choice enters
**Confirming permission with the server**; it does not claim a grant exists before the response. The SDK reports the
confirmed/narrowed duration or an individual approval with a notice to inspect active grants if the grant cannot be
confirmed. A timed choice applies to that tool across the person's chats on the device; the card should state this scope.
The Python SDK has no card of its own, so the texts are yours.

`agent.grants` exposes `refresh()`, `live` (a property), `find()`, `on_changed()`, `pause()`, `resume()`, `revoke()`, `revoke_all()`
(the marker's Stop) and `extend()`. These use server replies; a failed resume/extension does not create a local
substitute. The `live` countdown is display data, not authority. An uncertain grant creation must be inspected before
another is requested. `revoke_all()` ends every grant this device holds for the agent, one after the other; the grants
are replaced by what the server answers each time.

Only a matching `faden.grant_used` event lets an agent call consider grant coverage. The SDK then reads the current
grant, checks agent/version/device/conversation, status, expiry, budget and scope, and reads it again before native
dispatch. The final already-reserved quota call may report `spent`; that status alone does not authorise an unmarked call.
Duplicate call IDs in a turn cannot reuse a local reservation. Expired, paused, revoked, missing or uncheckable grants
require a fresh individual approval. Central Deny/hidden modes still refuse execution. A grant the SDK cannot read -- a
later kind, status or evidence level -- is left out of a list, and the others stand.

`agent.grants` is replaced, not added to, by every list the server sends: the list a stream starts with
(`faden.grants`) and `refresh()`. A list that is malformed, or holds a grant of another agent version or device,
clears the copy. A chat reopened with `agent.open_session()` reads the grants again first (offline, the copy as it is).

## A grant for a stretch of work

For work grants, the reviewed host contract maps `target_type` and a JSON pointer `target_argument`. Configure
`use_grant_place_resolver()` with native authorised canonical resolution. Without a resolver, work coverage is
unavailable. The Python SDK has no resolver of its own: your application supplies it.

Where a call acts is matched by the gateway on the **text** of the path, which cannot see that a link, a junction or a
mount point on the device leads somewhere else (ASVS 5.0 5.3.2; CWE-59). The SDK does not ask the file system, so the
**host adapter** resolves canonical paths: for a place that names a path on the device (a `document`, a `folder` or an
`app`, with a path such as `/srv/share/a.txt`, `C:\Docs\a.txt` or `\\server\share`) the resolver, an async function from a `GrantPlace` to a `GrantPlace`, must return the path
as the operating system reports it -- every link, junction and mount point resolved, a file that does not exist yet
below the real path of the part that does -- and `None` when it cannot tell. The SDK resolves the call's place and
each of the grant's places the same way and compares the real paths (case as given: a difference of case asks).

- The real place lies in a real place of the grant: the call is covered.
- It does not: the call is **not** covered, the person is asked, the request carries `leads_outside` (where the place
  really leads, for the card to say) and the `approval.decision` entry records `outside_grant: true`.
- The resolver gives `None`: the person is asked, with the class's own reason.

A place that names no path on a device (a site by origin, a desk, an app by name, a document by its URL or id) is
matched by its text, as the gateway does. Not caught: a hard link, and a link that changes between this check and the
tool's own opening of the path. The native adapter must still resolve redirects/junctions and recheck its own access,
scope and exact destination independently before an effect.

Call `agent.grants.grant_work(places, duration, conversation_id, shown_text)` only after a human confirms those canonical
places and actions. Returned scope must fit the confirmed request. Or let the session draw the card:
`await session.offer_work(places, reason)` asks the app's grant handler (`use_grant_handler`; an approval handler with
`request_grant` is used when none is given) with the places, the classes, the durations within the agent's longest
grant and 30 minutes preselected, and makes the grant with the places the person kept. `await session.offer_extension(grant,
more, places)` does the same for an extension, which the server keeps within the agent's longest grant from when the
grant was made (`narrowed` says it cut the time). `grant_for_time()` is similarly explicit; it is not a model tool.

```python
from datetime import timedelta

from fadenstack.agents import GrantPlace

places = [GrantPlace.folder("C:/Docs/Reports", "Reports")]
grant = await session.offer_work(places, "Renaming the quarterly reports")  # the grant handler's card, then the server's grant
```

## Bypass

Bypass is the server's: a person switches approvals off for one conversation for a while, after signing in again in the
browser, where the organisation and the agent allow it. Within that conversation, what the mode would ask about runs --
the destructive and unclassified calls the gateway says the grant covers too -- and the server records every call. It
does not cover an administrator's rule, a tool that asks every time, or the server's own questions, and a person's own
command is asked individually. Only the person starts it, in the app: no tool and no other agent can.

It is offered only where the app can complete the flow, and announced only together with it. An agent built with a
step-up handler (`use_step_up_handler`, or an approval handler with `open` and `report`) sends
`X-Faden-Client-Supports: tool_mode.bypass, bypass.step_up` on every request; the server then adds the profile's
`approvals.bypass` and may offer `bypass` as the agent's highest level. An agent without one announces nothing, so the
server offers no Bypass. `agent.bypass_offered` says whether it is offered now, `agent.ceiling` is `bypass` only then, and
`agent.grants.bypass_choices` are the durations the card may offer (15 minutes up to the server's longest).

```python
from fadenstack.agents import FadenstackAgent, browser_step_up

agent = (
    FadenstackAgent.create_builder()
    .use_client(client)
    .use_approvals(my_cards)  # an object with request(...) that also has request_grant(...) for the Bypass card, and open/report for the sign-in
    .use_step_up_handler(browser_step_up(show_waiting))  # or your own: open the page in the system browser
    .build()
)

session = await agent.start_session()
grant = await session.start_bypass("Renaming 400 drawings")  # card, then second sign-in, then the server's grant
session.bypass                 # the live grant: the marker counts down by agent.grants.server_now
await session.stop_bypass()    # ends it from the next call on; the chat goes back to the mode it had before
```

- **The card comes first.** `start_bypass()` draws the confirmation (a `GrantOffer` with `bypass` set, and `evidence` and the
  durations; 30 minutes preselected, else the longest offered); a card that cannot say what Bypass means answers
  `GrantAnswer.NOT_NOW`. The person's own words (`GrantAnswer.reason`, at most 500 characters, cut at a character's end)
  go with the grant's record. A card cannot widen the offer: the time is within the durations offered.
- **The second sign-in comes after the card's Allow**, not before and not on the model's word (ASVS 5.0 7.5.3). The
  step-up handler's `open(request)` opens `request.link` in the system browser. `browser_step_up()` does it with `open_in_browser()`, which uses the
  system's default browser, accepts only `http` and `https` addresses, and gives `False` where nothing opened. The page must not be shown in an
  embedded frame of the app. `report(request, stage)` shows `browser`, `approved`, `denied`, `timed_out`, `failed` or `cancelled` (a `StepUpStage`). The
  SDK polls the server (`slow_down` makes it wait longer), shows the user code, and refuses a page that is not on the
  API's own origin (scheme, host and port, no user in the address): nothing is opened then.
- **The proof lives in memory only**, in the agent object: not in a transcript, a store, a log, a record or a
  report. One proof serves the parallel chats of the agent for five minutes by the server's clock (less 15 seconds); a
  proof the server no longer takes is dropped and the sign-in asked once more, without a new token.
- **The server's grant is the record.** Bypass holds only once the server answered with a grant of this kind, for this
  conversation, no longer than confirmed; a refusal is raised (`FadenstackApiError`, `bypass_not_allowed`), a sign-in
  that did not happen is a `BypassSignInError` with the `stage`.
- **Under Bypass** the session runs in `bypass` mode (`X-Faden-Tool-Mode: bypass`) while the conversation's grant is
  live; without it, the mode reads as `auto`. A call is covered only when the gateway says so (`faden.grant_used`) and
  the SDK reads the conversation's own, active grant from the server. Another conversation's Bypass covers nothing.
- **The turn is reported.** After a turn in Bypass the calls the device ran without the person's answer go to the
  gateway (`grants.report`), which compares them with its own records. Calls the person was asked about are not in it.
- **When it ends**, the model is told once, in its next request, that tools ask again and that only the person can switch
  Bypass on. `await agent.grants.why_ended(id)` says why a grant ended: `person`, `admin`, `kill_switch`, `limit`, `agent`,
  `expired`, `spent` or `agent_turned_off` (the organisation's off-switch ended it on this device); `None` while it runs, or when the server cannot say.
- **A Bypass grant is not extended.** More time is a new Bypass with the card and the sign-in again.
- **A chat reopened** (`agent.open_session()`) is in Bypass only while its grant lives; else in the mode it had before,
  not from the transcript.
- **The app's end and the next start.** Call `await agent.grants.pause_bypass()` when the app ends (it pauses the device's running
  Bypass grants; their time runs on) and `await agent.grants.resume_bypass()` when it starts: grants paused less than 30
  minutes ago by the server's clock resume without a card or a sign-in -- the server checks that Bypass is still
  allowed -- and the others are ended. It returns those that did not resume, as `NotResumed(grant, why)`, with why: `paused_too_long`, the words of
  `why_ended`, `ended`, or `unavailable` (the server could not check: it stays paused).

`use_permission_mode(PermissionMode.BYPASS)` is the same path, started by the app's code: no card, the longest time, the reason
`PermissionMode.Bypass`, the same second sign-in and the same grant, before the first turn that would ask, never from
`off` or `read_only`. Where Bypass cannot be had -- the server does not offer it, or the app opens no second sign-in --
a session that would ask runs in `auto` instead (never above `use_default_tool_mode` or the ceiling) and the agent warns once.

## The grant lifecycle

A grant the server holds must not run on unattended, whatever app started it. `GrantLifecycle` (`fadenstack.agents`;
.NET's `GrantLifecycle`) keeps the rules for every host, over `agent.grants`, by the server's clock. The host feeds it
what only it knows; it pauses, resumes and ends the device's grants for the agent (a stretch of work and Bypass by
default; `GrantLifecycleOptions.manages` adds others) and says when one is near its end and when one ended.

```python
import asyncio

from fadenstack.agents import GrantLifecycle, GrantLifecycleOptions

life = GrantLifecycle(agent.grants)  # ticks every 15 s by itself, so it needs a running event loop; GrantLifecycleOptions(tick_every=timedelta(0)) and call await life.tick()
life.on_ended(lambda e: show(e.grant.id, e.reason))
life.on_ending_soon(lambda e: offer_more_time(e.grant))

await agent.start()               # signed in
await life.app_started()          # the next start: resume or end what the last run left paused
# ... when the app ends:
await life.app_ending()
```

| The host feeds | What the lifecycle does |
|---|---|
| `await app_ending(within=None)` | Pauses every running grant at the server (waits at most 3 s, `QUIT_WITHIN`). The time runs on. Offline, the grant runs on at the server until its time. |
| `await app_started()` | Reads the server's list, resumes each grant paused **less than 30 minutes** ago by the server's clock -- no card, no second sign-in; the server checks that Bypass is still allowed -- and ends the others (`away`). A grant found running runs on. A refusal (403) ends it with the server's reason; 503 or no connection keeps it paused and tries again at each tick. It returns a `GrantResumeResult(grant, outcome)` for each. |
| `await set_screen_lock(ScreenLockState)` | A stretch of work pauses while the screen is locked and resumes with the unlock; locked for **30 minutes** it ends (`locked`). Bypass is paused by the app's end only. `UNKNOWN` does not pause and does not end, and after a lock it does not resume. |
| `await stop()` | Ends every grant of the device it looks after, a paused one too, and says `stopped`. The result (`GrantStopResult`) says how many ended and whether all did; those left run on at the server until their time. The host stops the running turns itself. |
| `await keep_going(id)` | Adds 30 minutes, within the longest grant from its start (`grant_at_longest` past that); not for Bypass. |

`on_ending_soon` fires once per end time, two minutes before the end (not for Bypass). `on_ended` fires once per grant with
`reason`, a `GrantEndReason`: `TIME`, `STOPPED`, `ELSEWHERE` (the server ended it and cannot say why), `SPENT`, `LOCKED`, `AWAY`, `ADMIN`,
`KILL_SWITCH`, `LIMIT` or `HOST` (`await life.end(id)`), plus `ran` (a `timedelta`) and `calls_used`. `life.waiting` counts the
grants that wait for the server. Call `life.dispose()` when you are done with it. The constants are on the class: `PAUSED_LIMIT`, `LOCKED_FOR`, `ENDING_SOON_BEFORE`, `KEEP_GOING_BY`, `TICK_EVERY`, `REFRESH_EVERY` and `QUIT_WITHIN`.

**What a device host feeds.** A program on a desktop knows when it ends and starts, and often when the screen locks:

- `app_ending()` from the program's exit path (a signal handler, `atexit` cannot await, so use the framework's own shutdown hook). A request started at the end is not guaranteed to finish;
  if it does not, the grant runs on at the server until its time, which is why it should be short.
- `app_started()` once the agent is signed in, at every start.
- `set_screen_lock()` from what the host knows. Python has no portable way to read the lock: a desktop program asks its operating system's session API
  (Windows session notifications, a macOS notification, the Linux login manager). Without that, feed nothing (or `UNKNOWN`): the grants are then bounded by their time only.

The Python SDK has no marker view. Draw the lifecycle in your own UI from `on_changed`, `on_ended` and `on_ending_soon`.

## Stores per signed-in user

Sessions and what was allowed always are kept in the signed-in user's own folders (`users/<user>/sessions` and `users/<user>/approvals` in the data folder), so two people who use one
device never see each other's. The gateway names the user in the profile's `principal`; from one that does
not, the shared folders of an older SDK are used. Unlike the TypeScript SDK, the Python SDK moves what an older SDK kept in the shared folders into
the user's own folder when the agent starts (`adopt_user_data`), as the .NET SDK does, because on a device the shared folders belong to the one OS user. A store you pass (`use_session_store`, `use_approval_store`) is used
as it is, and keeping people apart is then yours. `await agent.list_approvals()` lists what the person allowed always, for a
settings page; `await agent.reset_approvals(tool)` ends it.

## The profile

A session's start or opening reads the profile again when the one held is older than a minute: a ceiling an
administrator lowered, an agent's highest level, or a tool's class or approval reach the next session without a restart.
The agent and the signed-in user must be the same; a change raises an error. When the server cannot be reached, the profile held
stays.

## Names

The public names follow the .NET SDK: `ApprovalSettings`, `BypassSettings`, `StepUpSettings`, `ToolModeSettings`,
`AgentGrants`, `GrantPlace`, `GrantOffer`, `GrantAnswer`, `GrantScope`, `GrantStepUp`, `StepUpProof`, `StepUpRequest`,
`ApprovalDecision.for_time` and `ApprovalDecision.approve_for()`. Python uses snake_case and drops C#'s `Async` suffix.
`GrantPlace.document/folder/site/app/desk` mirror the .NET factories.

Durations are `datetime.timedelta`, the Python equivalent of .NET `TimeSpan`. `AgentGrants.choices`, `remaining()` and `ApprovalRequest.grant_durations` use it. The TypeScript SDK uses milliseconds there. Wire `minutes`, `remaining_s` and
`expires_in` retain the server's units. For example, .NET `TimeSpan.FromMinutes(30)` corresponds to Python
`timedelta(minutes=30)`. `AgentGrant.remaining_s` mirrors .NET `RemainingS`.

Explicit `user_command`/`user_history` paths keep individual approval. The Python SDK has no shared level and work-grant management UI (the cards, the marker, a settings page and their texts): your application draws them.

A call a grant let through is recorded in the transcript with `grant_id`, and for a time grant `grant_minutes` (the time
the person picked) and `grant_confirmed_minutes` (what the server confirmed), the keys the .NET SDK writes and reads;
`outside_grant` says a link led the call's place out of a work grant's places.
