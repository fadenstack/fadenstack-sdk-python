# Stop everything and the off-switch

Two ways an agent ends at once: the person stops it (the emergency stop), or the organisation turns it off. Both need the server of core
0.7.1 or later for the server's part; without it the SDK still does what it can on the device.

## Stop everything

`await agent.stop_all()` (.NET: `StopAllAsync()`) is the emergency stop:

1. Every running turn in every open chat stops the way the chat's own Stop does. The turn ends as stopped (its stream raises
   `asyncio.CancelledError`, the transcript says `cancelled`), a tool call that waits for the person's answer is answered **no** (the transcript and
   the server's record say so, with the reason "Stopped."; a call the gateway holds is told no), and no further tool call of the turn
   runs. One chat alone: `session.stop()` (.NET: `ChatSession.Stop()`), which returns whether a turn ran.
2. Every grant the agent holds for the person ends: the server's grants (for a time, for a stretch of work, plan, Bypass) and each open
   chat's "for this chat" approvals.
3. What the person allowed **always** stays. It is their saved preference, not authority that runs; `await agent.reset_approvals()` forgets it.

The part on the device happens also offline. The server is told after, one grant at a time; a grant it could not be told about is
tried once more and, if that fails, counted: it ended on the device at once (no call runs under it from now on, whatever the server later
says) and ends at its time on the server. The stop does not wait long for a slow server.

`stop_all()` returns a `StopAllResult` with `turns_stopped`, `grants_ended` (the server's grants and the chats' approvals, including those the
server was not told about), `chat_approvals_ended` and `grants_not_told`; `nothing_ran(result)` is true when the stop found nothing to stop. For an
app with several agents, the static method `FadenstackAgent.stop_all_agents(agents)` (.NET: `FadenstackAgent.StopAllAsync(agents)`) stops them all on the device first
and then tells the servers; the result is the sum (`add_stop_results`).

```python
from fadenstack.agents import FadenstackAgent, nothing_ran

result = await FadenstackAgent.stop_all_agents([word_agent, excel_agent])
if nothing_ran(result):
    print("Nothing was running.")
else:
    print(f"Stopped {result.turns_stopped} chats and ended {result.grants_ended} grants.")
```

### The control for a toolbar or tray

The Python SDK has no `StopEverythingViewModel` and no button yet: the .NET and TypeScript SDKs have both. An application draws its own control and calls
`stop_all()` or `stop_all_agents()` from it. The other SDKs show the result as "Stopped 2 chats and ended 3 grants.", "Nothing was running." or "Stopped. The server could not be
told about 1 grant; it ends at its time." There is **no confirmation** there: it is the emergency stop, and a control that asks first is slower than the stop needs to be.

### A refused sign-in ends the turn

When the token provider's refresh is refused during a turn (the sign-in ended, the device was signed out, the grant is gone), the turn ends
at once with `FadenstackSignInRequiredError` (.NET: `FadenstackSignInRequiredException`), and no tool call of that turn runs after the
refusal. Your application then shows the sign-in again (ASVS 5.0 V7, session ending).

### Access tokens are short

Core cuts the agent access token to 300 seconds at most. The SDKs refresh from `expires_in`, 30 seconds ahead, and assume no
lifetime. A device signed out stops within one token's life; an agent turned off, a person deactivated or a sign-in ended stop at the next
request.

## The off-switch

An administrator can **turn an agent off** in the console. From then on every agent route but the profile, the events
and the manifest answers 403 `agent_disabled` ("Your organisation turned this agent off."), for everyone, and the server has ended the
agent's grants (`revoked_by: agent_turned_off`).

- **Client:** `ErrorCodes.AGENT_DISABLED`, `FadenstackApiError.is_agent_disabled`, `is_agent_disabled(error)` (.NET: `ErrorCodes.AgentDisabled`,
  `IsAgentDisabled`); `AgentProfile.enabled` (true when the key is missing, as from an older server); the outcome `ChatOutcome.AGENT_DISABLED`, which is `"agent_disabled"`
  (.NET: `ChatOutcome.AgentDisabled`).
- **Agent:** `agent.turned_off` with `agent.on_turned_off_change(listener)` (.NET: `TurnedOff`, `TurnedOffChanged`); the method returns the function that stops listening. It turns true when the
  profile at start says `enabled: false`, or any agent route answers `agent_disabled`: chat, `tools/check`, approvals, grants, models,
  tools, skills, user, provenance. At once the running turns stop and the grants end here (as in "Stop everything", without asking the
  server), and:
  - a new turn is refused **without a request**, with the outcome `agent_disabled` and the sentence above as its notice
    (`TURNED_OFF_TEXT`);
  - **nothing retries**: no further request goes to any agent route (they fail on the device with the same error), no back-off, no
    reconnect, no background refresh of the profile or the grants;
  - the client events and the manifest are still sent;
  - someone the agent does not let in still gets `agent_not_granted` or `agent_retired`, as before.
- **Try again:** `await agent.check_again()` (.NET: `CheckAgainAsync()`) reads the profile, the one route the server answers for an agent that is
  off, and clears `turned_off` when it says `enabled: true`. It returns the new `turned_off`. The SDK reads it again only at start and on this call.
- **A chat UI.** The Python SDK has no chat panel: your application shows the sentence, offers a "Check again" button that calls `check_again()`, disables its input
  while `turned_off` is true, and says that the grants have ended.
- **Provenance:** a module that asks the server itself goes through the agent's route function, so its calls join the switch too.

## Testing

`FakeGateway` (`fadenstack.testing`) has `turn_off()` and `turn_on()` (.NET: the SDK's own test gateway's `TurnOff()` and `TurnOn()`): every agent route but the
profile, the events and the manifest answers the 403, the profile says `enabled: false`, and the grants end with `revoked_by:
agent_turned_off`. `refused_while_off(from_)` lists the requests that went to a refused route.
