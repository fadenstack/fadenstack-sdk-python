r"""The standalone sample: a script that talks to your own model endpoint, with no Fadenstack server and no account. The Python
counterpart of the TypeScript SDK's web-standalone sample, for a console instead of a browser.

You pick your endpoint (a preset or an address), the sample checks it, then you chat with an agent that has one tool. The tool
saves a note into the sample's own list and asks first (ask mode); content marking is on, so `/copy` marks the last answer as
AI-generated and signs the record on this device; `/stop` is Stop everything; `/export` and `/forget` are "Your data on this
device" (the person's right to a copy and to erasure).

    uv run python samples/standalone/main.py --preset ollama --model qwen3:14b --check
    uv run python samples/standalone/main.py --endpoint http://localhost:1234/v1 --model <the model's id> --key-env MY_KEY

A key never goes on the command line: `--key-env` names the environment variable that holds it, and the SDK never stores or
prints it. Plain http works to this computer; to another machine on your network it needs `--allow-plain-http-in-lan`, after
you have read the warning it prints. As in a real app, the SDK keeps the sessions, the approvals, the record of tool calls, the
marking records and their signing key in the person's own per-user data folder (`%LOCALAPPDATA%\Fadenstack` on Windows,
`~/Library/Application Support/Fadenstack` on macOS, the XDG data folder on Linux), in its `users/standalone` folder.

`--demo` runs the whole thing once against a built-in fake endpoint on this computer, with no model and no input: it asks the
agent to save a note, allows it, copies the answer, exports and removes the data. It needs nothing to be installed.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import io
import os
import shutil
import sys
import tempfile
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

import httpx2
from notes_agent import Notes, build_sample_agent

from fadenstack.agents import (
    AnswerCopy,
    ApprovalDecision,
    ApprovalRequest,
    ChatSession,
    DataScope,
    FadenstackAgent,
    MyDataOptions,
)
from fadenstack.agents.events import NoticeRaised, TextDelta, ToolCallCompleted, ToolCallStarted, TurnCompleted
from fadenstack.client import (
    EndpointCheck,
    EndpointCheckOptions,
    EndpointDialect,
    EndpointPlace,
    EndpointPreset,
    EndpointReport,
    FadenstackError,
    ModelEndpoint,
    StaticTokenProvider,
)
from fadenstack.client.storage import paths
from fadenstack.provenance import DeviceSigner, LocalProvenanceOptions, provenance_module
from fadenstack.testing import OpenAiFake

LAN_WARNING = (
    "This address is on your own network and uses plain http. Anyone on that network can read what you send and what comes back. "
    "Use it only on a network you trust."
)


async def ask_line(prompt: str) -> str | None:
    """One line from the person, or None when the input has ended."""
    try:
        return await asyncio.to_thread(input, prompt)
    except EOFError:
        return None


async def ask_before_writing(request: ApprovalRequest) -> ApprovalDecision:
    """The approval card, as text: what the tool is and what it is given. Anything but `y` says no."""
    print(f"\n  ? Allow {request.tool_name} ({request.tool_class.value})? {request.target or ''}".rstrip())
    for name, value in request.arguments.items():
        print(f"      {name}: {value}")
    answer = ((await ask_line("    [y/N] ")) or "").strip().lower()
    return ApprovalDecision.approve() if answer == "y" else ApprovalDecision.deny()


def describe(report: EndpointReport) -> str:
    tools = {True: "calls tools", False: "no tool calls (it can only talk)", None: "tool calls not known"}[report.tool_calls]
    found = [
        "reachable" if report.reachable else "not reachable",
        "answers" if report.chat is True else "does not answer",
        tools,
        f"context {report.context_length} tokens" if report.context_length is not None else "context unknown",
    ]
    problems = "no problems" if not report.problems else "problems: " + ", ".join(str(p) for p in report.problems)
    return f"Check: {', '.join(found)}; {problems}."


def parse_arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="An agent on your own model endpoint, in a console.")
    parser.add_argument("--preset", default=None, help="one of: " + ", ".join(p.id for p in EndpointPreset.ALL))
    parser.add_argument("--endpoint", default=os.environ.get("FADEN_ENDPOINT"), help="the endpoint's base address, with /v1")
    parser.add_argument("--model", default=os.environ.get("FADEN_MODEL"), help="the model's id on that endpoint")
    parser.add_argument("--key-env", default=None, help="the name of the environment variable that holds the endpoint's key")
    parser.add_argument("--check", action="store_true", help="check the endpoint before the chat")
    parser.add_argument("--allow-plain-http-in-lan", action="store_true", help="allow plain http to a machine on your network")
    parser.add_argument("--demo", action="store_true", help="run once against a fake endpoint, with no model")
    return parser.parse_args(argv)


def endpoint_from(arguments: argparse.Namespace, transport: httpx2.AsyncBaseTransport | None) -> ModelEndpoint | None:
    """The endpoint the person picked: a preset's usual address, or their own. None (with a list) when they gave neither."""
    preset = EndpointPreset.named(arguments.preset) if arguments.preset else None
    address: str | None = arguments.endpoint or (preset.base_url if preset is not None else None)
    if not address or not arguments.model:
        print("Pick your endpoint and its model, for example:  --preset ollama --model qwen3:14b")
        for p in EndpointPreset.ALL:
            print(f"  {p.id:<14} {p.name:<14} {p.base_url or '(your own address)'}{'  (needs a key)' if p.needs_key else ''}")
        return None
    key_name: str | None = arguments.key_env
    key = None
    if key_name is not None:
        value = os.environ.get(key_name)
        if not value:
            print(f"The environment variable {key_name} holds no key.")
            return None
        key = StaticTokenProvider(value)
    if preset is None and arguments.preset:
        print(f"No preset called '{arguments.preset}'.")
        return None
    return ModelEndpoint(
        base_url=address,
        model=arguments.model,
        key=key,
        dialect=preset.dialect if preset is not None else EndpointDialect.OPEN_AI_COMPATIBLE,
        allow_plain_http_in_lan=arguments.allow_plain_http_in_lan,
        transport=transport,
    )


async def say_where_it_goes(endpoint: ModelEndpoint, report: EndpointReport | None) -> None:
    """What the person sees first: where their questions go, which model answers, and what the check found."""
    place = await EndpointCheck.place_of(endpoint.base_url)
    where = {
        EndpointPlace.THIS_COMPUTER: "this computer",
        EndpointPlace.LOCAL_NETWORK: "your local network",
        EndpointPlace.INTERNET: "the internet",
    }.get(place, str(place))
    print(f"Your questions go to {str(endpoint.base_url).split('?')[0]} ({where}), model {endpoint.model}.")
    if place == EndpointPlace.LOCAL_NETWORK and str(endpoint.base_url).startswith("http://"):
        print(f"Warning: {LAN_WARNING}")
    print(describe(report) if report is not None else "Not checked (run with --check).")
    print(f"Notice: you are talking to an AI model ({endpoint.model}).")
    print("Its answers can be wrong; check them before you rely on them.")


async def copy_answer(agent: FadenstackAgent, session: ChatSession, answer: str, turn_id: str) -> None:
    """What the person copies is marked as AI-generated. A console has no clipboard: it prints the record's id."""
    if not answer:
        print("  Nothing to copy yet.")
        return
    page = "<p>" + html.escape(answer).replace("\n", "<br>") + "</p>"
    copied = await agent.mark_copy(AnswerCopy(text=answer, html=page, chat=session.id, turn=turn_id))
    if copied.refused:
        print("  Not copied: this answer could not be marked as AI-generated, and the policy requires it.")
    elif copied.marked:
        print(f"  Copied, marked as AI-generated. Record {copied.record_id}.")
    else:
        print("  Copied, not marked.")


async def export_data(agent: FadenstackAgent, file_name: str) -> None:
    """Your data on this device: everything the SDK keeps for you in a ZIP file, never a key or a sign-in."""
    zipped = io.BytesIO()
    counts = await agent.export_my_data(zipped, MyDataOptions(scope=DataScope.THIS_APP))
    await asyncio.to_thread(Path(file_name).write_bytes, zipped.getvalue())
    print(f"  Written to {file_name}: {counts.sessions} sessions, {counts.approvals} approvals, {counts.audit_entries} records.")


async def forget(agent: FadenstackAgent, notes: Notes) -> None:
    result = await agent.delete_my_data(MyDataOptions(scope=DataScope.THIS_APP))
    print(f"  Removed {result.folders_removed} things from this device; {len(notes.items)} notes are left.")


async def say(session: ChatSession, text: str) -> tuple[str, str]:
    """Sends one message and prints the turn as it goes; the answer's text and the turn's id."""
    answer = ""
    turn_id = ""
    async for event in session.stream(text):
        if isinstance(event, TextDelta):
            print(event.text, end="", flush=True)
        elif isinstance(event, ToolCallStarted):
            print(f"\n  [{event.source}] {event.name} ...")
        elif isinstance(event, ToolCallCompleted):
            print(f"  [{event.source}] {event.name}: {event.outcome.value}")
        elif isinstance(event, NoticeRaised):
            print(f"\n  ! {event.notice.outcome}: {event.notice.message}")
        elif isinstance(event, TurnCompleted):
            turn_id, answer = event.result.turn_id, event.result.text
            print(f"\n  = {event.result.outcome.value}")
    return answer, turn_id


async def chat(agent: FadenstackAgent, notes: Notes) -> None:
    await agent.start()
    print(f"{agent.profile.name} ({agent.connection}) -- tools: {', '.join(t.name for t in agent.tools)}")
    print("Ask me to save a note, for example: Save a note: buy milk")
    print("/notes, /copy, /stop, /export [file], /forget, /quit.")
    session = await agent.start_session()
    answer, turn_id = "", ""
    while True:
        line = await ask_line("> ")
        if line is None or line.strip() == "/quit":
            break
        command, _, rest = line.strip().partition(" ")
        if command == "/notes":
            print("\n".join(f"  {i}. {n}" for i, n in enumerate(notes.items, 1)) or "  No notes yet.")
        elif command == "/copy":
            await copy_answer(agent, session, answer, turn_id)
        elif command == "/stop":
            stopped = await agent.stop_all()
            print(f"Stopped {stopped.turns_stopped} turns and ended {stopped.grants_ended} grants.")
        elif command == "/export":
            await export_data(agent, rest.strip() or "fadenstack-my-data.zip")
        elif command == "/forget":
            if ((await ask_line("  Remove your chats and records from this device? [y/N] ")) or "").strip().lower() == "y":
                await forget(agent, notes)
        elif line.strip():
            answer, turn_id = await say(session, line)
    await session.close()


async def demo(arguments: argparse.Namespace) -> int:
    """The whole sample once, with no model and no input, against the SDK's fake endpoint (nothing leaves this computer)."""
    fake = OpenAiFake()
    fake.answers = [
        OpenAiFake.calls(("call-1", "save_note", '{"text": "buy milk"}')),
        OpenAiFake.text("Done: I saved the note."),
    ]
    arguments.endpoint, arguments.model = "http://localhost:11434/v1", "demo-model"
    endpoint = endpoint_from(arguments, fake.transport)
    assert endpoint is not None  # noqa: S101 -- the demo gave both
    await say_where_it_goes(endpoint, None)
    notes = Notes()

    async def allow(request: ApprovalRequest) -> ApprovalDecision:
        print(f"  ? Allow {request.tool_name}? (the demo allows it)")
        return ApprovalDecision.approve()

    # A throwaway signing key and no time-stamp authority: the demo leaves nothing behind and asks nobody.
    marking = provenance_module(
        local_backend=LocalProvenanceOptions(signer=DeviceSigner.ephemeral(), timestamp_authority=None, timestamping=False)
    )
    agent = build_sample_agent(endpoint=endpoint, report=None, approvals=allow, notes=notes, marking=marking)
    try:
        await agent.start()
        session = await agent.start_session()
        print("> Save a note: buy milk")
        answer, turn_id = await say(session, "Save a note: buy milk")
        print("Notes:", ", ".join(notes.items))
        await copy_answer(agent, session, answer, turn_id)
        with tempfile.TemporaryDirectory(prefix="fadenstack-demo-") as folder:
            await export_data(agent, str(Path(folder) / "my-data.zip"))
        await forget(agent, notes)
        await session.close()
    finally:
        await agent.dispose()
    return 0 if notes.items == () else 1


async def run(arguments: argparse.Namespace) -> int:
    if arguments.demo:
        return await asyncio.wait_for(demo(arguments), timeout=timedelta(minutes=2).total_seconds())
    endpoint = endpoint_from(arguments, None)
    if endpoint is None:
        return 2
    report: EndpointReport | None = None
    try:
        if arguments.check:
            report = await EndpointCheck(endpoint).run(EndpointCheckOptions(required_context_tokens=8000))
        await say_where_it_goes(endpoint, report)
        notes = Notes()
        agent = build_sample_agent(endpoint=endpoint, report=report, approvals=ask_before_writing, notes=notes)
        try:
            await chat(agent, notes)
        finally:
            await agent.dispose()
    except (FadenstackError, ValueError, OSError) as error:
        print(f"Could not go on: {error}", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    arguments = parse_arguments(sys.argv[1:] if argv is None else argv)
    if not arguments.demo:
        try:
            return asyncio.run(run(arguments))
        except KeyboardInterrupt:
            return 130
    # The demo is a check run, so it keeps its files out of the person's folders; an app does not do this.
    temporary = tempfile.mkdtemp(prefix="fadenstack-demo-root-")
    scope = paths.use_root_for_tests(temporary)
    try:
        return asyncio.run(run(arguments))
    except KeyboardInterrupt:
        return 130
    finally:
        scope.close()
        shutil.rmtree(temporary, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
