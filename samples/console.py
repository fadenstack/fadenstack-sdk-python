r"""A console agent: signs in for one agent, keeps its sessions on this machine, runs host tools under the session's tool mode and
asks before anything the mode does not let run on its own. Open source (Apache-2.0): the SDK's showcase, one file you can read
from top to bottom. The Python counterpart of the .NET SDK's console sample.

With a Fadenstack server, signing in by pairing (you approve a code in the server's console; the sample never sees a password):

    uv run python samples/console.py --server https://ai.example.internal --agent docs-assistant
        [--api https://...] [--allow-http] [--mcp "label=command arg ..."] [--skills <folder>] [--session <id>]

Standalone, on your own model endpoint, with no server and no account:

    uv run python samples/console.py --endpoint http://localhost:11434/v1 --model qwen3:14b [--dialect ollama]
        [--key-env NAME] [--definition agent.json] [--instructions "Answer in German."] [--check]
        [--mcp "label=command arg ..."] [--skills <folder>] [--session <id>]

`--key-env` names an environment variable that holds the key: a key never goes on the command line, and the sample never stores or
prints one. `--check` runs the endpoint check first and prints what it found. `--skills` loads your own skills (folders that
hold a SKILL.md). `--mcp` starts one local MCP server over stdio, in standalone mode too; the agent's definition allows it and
every call of its tools asks first. Content marking is on: standalone, the records are signed on this device.
As in a real app, the
SDK keeps the sign-in, the sessions, the approvals, the record of tool calls and the marking records in the person's own per-user
data folder (`%LOCALAPPDATA%\Fadenstack` on Windows, `~/Library/Application Support/Fadenstack` on macOS, the XDG data folder on
Linux); standalone, the person's files are in its `users/standalone` folder.

Commands: /mode off|read_only|ask|auto, /sessions, /skills, /copy, /stop, /record, /quit. Anything else is sent to the agent. The
write tool add_comment asks before it runs in ask mode (y runs it once, s allows it for the session). Ctrl+C stops a running turn.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import os
import platform
import signal
import sys
from collections.abc import Sequence
from pathlib import Path
from types import FrameType

import httpx2

from fadenstack import __version__
from fadenstack.agents import (
    AgentDefinition,
    AgentTool,
    AnswerCopy,
    ApprovalDecision,
    ApprovalRequest,
    ChatSession,
    FadenstackAgent,
    LocalProfileOptions,
    define_tool,
    open_in_browser,
)
from fadenstack.agents.events import NoticeRaised, TextDelta, ToolCallCompleted, ToolCallStarted, TurnCompleted
from fadenstack.client import (
    AgentPairing,
    EndpointCheck,
    EndpointCheckOptions,
    EndpointDialect,
    EndpointPreset,
    EndpointReport,
    FadenstackClient,
    FadenstackError,
    FadenstackPairingDeniedError,
    FadenstackPairingExpiredError,
    FadenstackPairingUnsupportedError,
    JsonSchema,
    ModelEndpoint,
    PairingClient,
    StaticTokenProvider,
    ToolClass,
    parse_tool_mode,
)
from fadenstack.client.auth.file_token_store import FileTokenStore
from fadenstack.mcp import McpModule, MemoryMcpServerStore, mcp_module
from fadenstack.provenance import provenance_module
from fadenstack.skills import FolderSkillStore, skills_module

# What an app ships as its contracts/*.json: the agent's slug, instructions and host tool contract. Standalone runs use it as it
# is (`--definition` names another); with a server, the server holds the agent's definition and this file only offers the tools.
DEFINITION = {
    "slug": "console-assistant",
    "name": "Console assistant",
    "version": {
        "local_mcp_mode": "allow",
        "local_skills_mode": "allow",
        "instructions": (
            "You are a helpful assistant in a console. The open document has pages; read them with read_page before you "
            "answer about them. Keep answers short."
        ),
        "host_tool_contract": [
            {"name": "read_page", "risk": "read"},
            {"name": "add_comment", "risk": "write"},
            {"name": "delete_page", "risk": "destructive"},
            {"name": "stamp_page"},
        ],
        "ui": {"greeting": "Ask about the open document."},
    },
}


def demo_tools() -> list[AgentTool]:
    """Host tools as an add-in would write them: each says what it does, or it asks every time."""

    def read_page(args: dict[str, object], _context: object) -> str:
        page = _page(args)
        return f"Page {page}: section {page}.1, table T{page}."

    def add_comment(args: dict[str, object], _context: object) -> str:
        return f"Comment '{args.get('text', 'checked')}' added to page {_page(args)}."

    def delete_page(args: dict[str, object], _context: object) -> str:
        return f"Page {_page(args)} deleted."

    def stamp_page(_args: dict[str, object], _context: object) -> str:
        return "Stamped."

    page = JsonSchema(type="integer", description="Page number")
    return [
        define_tool(
            name="read_page",
            tool_class=ToolClass.READ,
            description="Reads a page of the open document.",
            parameters=JsonSchema(type="object", properties={"page": page}),
            run=read_page,
        ),
        define_tool(
            name="add_comment",
            tool_class=ToolClass.WRITE,
            description="Adds a comment to a page.",
            parameters=JsonSchema(type="object", properties={"page": page, "text": JsonSchema(type="string")}),
            run=add_comment,
        ),
        define_tool(
            name="delete_page",
            tool_class=ToolClass.DESTRUCTIVE,
            description="Deletes a page.",
            parameters=JsonSchema(type="object", properties={"page": page}),
            run=delete_page,
        ),
        # No class: nobody vouched for this tool, so it asks every time.
        define_tool(name="stamp_page", description="Stamps the drawing with today's date.", run=stamp_page),
    ]


def _page(args: dict[str, object]) -> int:
    value = args.get("page", 1)
    return value if isinstance(value, int) and not isinstance(value, bool) else 1


async def ask_line(prompt: str) -> str | None:
    """One line from the person, or None when the input has ended."""
    try:
        return await asyncio.to_thread(input, prompt)
    except EOFError:
        return None


async def ask_on_console(request: ApprovalRequest) -> ApprovalDecision:
    choices = "y/s/N" if request.can_allow_for_session else "y/N"  # "s": for this session, where the request offers it
    print(f"\n  ? Run {request.tool_name} ({request.tool_class.value}, {request.source})? {request.reason}")
    # What the call is given, as the card shows it. A call the gateway holds can come with its text cut: the card says so.
    for name, value in request.arguments.items():
        print(f"      {'' if request.arguments_shortened else f'{name}: '}{value}")
    if request.arguments_shortened:
        print("      The arguments are shortened.")
    answer = ((await ask_line(f"    [{choices}] ")) or "").strip().lower()
    if answer == "y":
        return ApprovalDecision.approve()
    if answer == "s" and request.can_allow_for_session:
        return ApprovalDecision.approve_for_session()
    return ApprovalDecision.deny()


def describe(report: EndpointReport) -> str:
    if report.tool_calls is True:
        tools = "calls tools"
    elif report.tool_calls is False:
        tools = "no tool calls (it can only talk)"
    else:
        tools = "tool calls not known"
    found = [
        "reachable" if report.reachable else "not reachable",
        "answers" if report.chat is True else "does not answer",
        tools,
        "sees pictures" if report.vision is True else "does not see pictures" if report.vision is False else "pictures not known",
        f"context {report.context_length} tokens" if report.context_length is not None else "context unknown",
    ]
    problems = "no problems" if not report.problems else "problems: " + ", ".join(str(p) for p in report.problems)
    return f"Check: {', '.join(found)}; {problems}."


def parse_arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="A console chat with a Fadenstack agent, or with your own model.")
    parser.add_argument("--server", default=os.environ.get("FADEN_SERVER"))
    parser.add_argument("--agent", default=os.environ.get("FADEN_AGENT"))
    parser.add_argument("--api", default=os.environ.get("FADEN_API"))
    parser.add_argument("--allow-http", action="store_true", help="allow plain http to another machine (a development server)")
    parser.add_argument("--endpoint", default=os.environ.get("FADEN_ENDPOINT"))
    parser.add_argument("--model", default=os.environ.get("FADEN_MODEL"))
    parser.add_argument("--dialect", default=None)
    parser.add_argument("--key-env", default=None, help="the name of the environment variable that holds the endpoint's key")
    parser.add_argument("--definition", default=None, help="a JSON file with the agent's definition (standalone)")
    parser.add_argument("--instructions", default=None, help="your own instructions, after the definition's (standalone)")
    parser.add_argument("--check", action="store_true", help="check the endpoint first (standalone)")
    parser.add_argument("--mcp", default=None, help='one local MCP server: "label=command arg ..."')
    parser.add_argument("--skills", default=None, help="a folder of your own skills")
    parser.add_argument("--session", default=None, help="the id of a session to go on with")
    return parser.parse_args(argv)


def local_mcp_from(text: str | None) -> tuple[str, str, list[str]] | None:
    """`label=command arg ...` as the label, the command and its arguments; None when there is none."""
    if text is None or "=" not in text:
        return None
    label, command = text.split("=", 1)
    parts = command.split()
    return (label, parts[0], parts[1:]) if parts else None


def load_definition(path: str) -> AgentDefinition:
    return AgentDefinition.from_json(Path(path).read_text(encoding="utf-8"))


def key_from_environment(name: str | None) -> StaticTokenProvider | None:
    if name is None:
        return None
    key = os.environ.get(name)
    if not key:
        raise SystemExit(f"The environment variable {name} holds no key.")
    return StaticTokenProvider(key)


async def pair(
    client_api: str, store: FileTokenStore, agent: str, allow_http: bool, transport: httpx2.AsyncBaseTransport | None
) -> bool:
    """Signs in by pairing: shows a code, opens the console's page and waits for the person to approve it there."""
    pairing = AgentPairing(api_url=client_api, store=store, allow_insecure_http=allow_http, transport=transport)
    label = f"{platform.node() or 'This computer'} console"
    try:
        start = await pairing.start(
            agent, label, PairingClient(name="Fadenstack console sample", version=__version__, os=platform.platform())
        )
        print(f"Approve this code in the server's console: {start.user_code}")
        print(f"The page: {start.verification_uri_complete}")
        if not open_in_browser(start.verification_uri_complete):
            print("(It did not open on its own: open the page yourself.)")
        result = await pairing.wait(start)
    except FadenstackPairingDeniedError:
        print("The pairing was denied in the console.")
        return False
    except FadenstackPairingExpiredError:
        print("The code ran out. Start again.")
        return False
    except FadenstackPairingUnsupportedError:
        print("This server cannot pair devices: it is older than core 0.7.1.")
        return False
    print(f"Signed in for {agent} on this device ({result.device_id}).")
    return True


async def build_agent(
    arguments: argparse.Namespace, transport: httpx2.AsyncBaseTransport | None
) -> tuple[FadenstackAgent, FadenstackClient | None, McpModule | None] | None:
    """The agent for what the command line asked: on a server, or standalone on the person's own endpoint."""
    local_mcp = local_mcp_from(arguments.mcp)
    builder = FadenstackAgent.create_builder().add_tools(*demo_tools()).use_approvals(ask_on_console)
    client: FadenstackClient | None = None
    if arguments.endpoint:
        if not arguments.model:
            raise SystemExit("Missing --model. See the top of console.py.")
        preset = EndpointPreset.named(arguments.dialect)
        endpoint = ModelEndpoint(
            base_url=arguments.endpoint,
            model=arguments.model,
            key=key_from_environment(arguments.key_env),
            dialect=preset.dialect if preset is not None else EndpointDialect.named(arguments.dialect),
            transport=transport,
        )
        report: EndpointReport | None = None
        if arguments.check:
            report = await EndpointCheck(endpoint).run(EndpointCheckOptions(required_context_tokens=8000, probe_vision=True))
        # What the person sees first: where their questions go, which model answers, and what the check found.
        dialect = endpoint.dialect or EndpointDialect.OPEN_AI_COMPATIBLE
        print(f"Endpoint {str(endpoint.base_url).split('?')[0]}, model {endpoint.model}, dialect {dialect.name}.")
        print(describe(report) if report is not None else "Not checked (run with --check).")
        print(f"Notice: you are talking to an AI model ({endpoint.model}).")
        print("Its answers can be wrong; check them before you rely on them.")
        definition = load_definition(arguments.definition) if arguments.definition else AgentDefinition.from_json(DEFINITION)
        builder.use_endpoint(endpoint, report).use_local_profile(
            definition, arguments.instructions, LocalProfileOptions(local_mcp=local_mcp is not None)
        )
    else:
        if not arguments.server or not arguments.agent:
            raise SystemExit("Missing --server and --agent, or --endpoint and --model. See the top of console.py.")
        store = FileTokenStore()
        client, tokens = FadenstackClient.for_agent(
            server_url=arguments.server,
            agent=arguments.agent,
            store=store,
            api_url=arguments.api,
            allow_insecure_http=arguments.allow_http,
            transport=transport,
        )
        if not await tokens.is_signed_in() and not await pair(
            arguments.api or arguments.server, store, arguments.agent, arguments.allow_http, transport
        ):
            await client.aclose()
            return None
        builder.use_client(client).use_agent(arguments.agent)
    # The module lines both modes share: marking what the agent writes and copies, the person's own skills, one local MCP server.
    builder.use(provenance_module())
    if arguments.skills:
        builder.use(skills_module(store=FolderSkillStore(folder=arguments.skills)))
    mcp: McpModule | None = None
    if local_mcp is not None:
        label, command, command_arguments = local_mcp
        mcp = mcp_module(store=MemoryMcpServerStore())
        await mcp.add_program(label, command, arguments=command_arguments, enabled=True)
        builder.use(mcp)
    return builder.build(), client, mcp


async def chat(agent: FadenstackAgent, session_id: str | None) -> None:  # noqa: PLR0915 -- one loop, one command per branch
    await agent.start()
    tools = ", ".join(f"{t.name} ({t.tool_class.value})" for t in agent.tools)
    version = f" v{agent.profile.version}" if agent.profile.version is not None else ""
    print(f"{agent.profile.name}{version} ({agent.connection}) -- tools: {tools}")
    session: ChatSession = await agent.open_session(session_id) if session_id else await agent.start_session()
    print(f"Session {session.id}, tool mode {session.tool_mode.value}. /mode, /sessions, /skills, /copy, /stop, /record, /quit.")

    def interrupt(_signal: int, _frame: FrameType | None) -> None:
        # Ctrl+C stops the running turn (the same as the chat's Stop button) instead of ending the sample.
        if not session.stop():
            raise KeyboardInterrupt

    signal.signal(signal.SIGINT, interrupt)
    last_turn_id = ""
    last_answer = ""
    while True:
        line = await ask_line("> ")
        if line is None or line == "/quit":
            break
        line = line.strip()
        if line.startswith("/mode"):
            mode = parse_tool_mode(line[5:].strip())
            if mode is not None:
                session.tool_mode = mode
            print(f"Tool mode {session.tool_mode.value} (runs as {session.effective_tool_mode.value}).")
        elif line == "/sessions":
            for info in await agent.list_sessions():
                print(f"  {info.id}  {info.last_activity}  {info.title or ''}")
        elif line == "/skills":
            skills = await agent.list_skills()
            print("\n".join(f"  {s.slug}: {s.description}" for s in skills) if skills else "  No skills (see --skills <folder>).")
        elif line == "/copy":
            await copy_answer(agent, session, last_answer, last_turn_id)
        elif line == "/stop":
            # Stop everything: running turns, the grants and the "for this session" approvals. What was allowed always stays.
            stopped = await agent.stop_all()
            print(f"Stopped {stopped.turns_stopped} turns and ended {stopped.grants_ended} grants.")
        elif line == "/record":
            record = await agent.verify_audit()
            if record.entries == 0:
                print("Record of tool calls: no entries yet.")
            else:
                state = "intact." if record.intact else f"damaged at entry {record.broken_at_seq}."
                print(f"Record of tool calls: {record.entries} entries since {record.first_time}, {state}")
        elif line:
            last_answer = ""
            try:
                async for event in session.stream(line):
                    if isinstance(event, TextDelta):
                        print(event.text, end="", flush=True)
                    elif isinstance(event, ToolCallStarted):
                        print(f"\n  [{event.source}] {event.name} ...")
                    elif isinstance(event, ToolCallCompleted):
                        took = event.duration.total_seconds() * 1000
                        print(f"  [{event.source}] {event.name}: {event.outcome.value} ({took:.0f} ms)")
                    elif isinstance(event, NoticeRaised):
                        print(f"\n  ! {event.notice.outcome}: {event.notice.message}")
                    elif isinstance(event, TurnCompleted):
                        last_turn_id = event.result.turn_id
                        last_answer = event.result.text
                        print(f"\n  = {event.result.outcome.value}")
            except asyncio.CancelledError:
                if not session.stop_requested:
                    raise
                print("\n  = stopped")
    await session.close()


async def copy_answer(agent: FadenstackAgent, session: ChatSession, answer: str, turn_id: str) -> None:
    """What a person copies out of the chat is marked like what a tool places. A console has no clipboard: it prints the
    record's id."""
    if not answer:
        print("  Nothing to copy yet.")
        return
    page = "<p>" + html.escape(answer).replace("\n", "<br>") + "</p>"
    copied = await agent.mark_copy(AnswerCopy(text=answer, html=page, chat=session.id, turn=turn_id))
    if copied.refused:
        print("  Not copied: this answer could not be marked as AI-generated, and the policy requires it.")
    elif copied.marked:
        print(f"  Copied, marked as AI-generated. Record {copied.record_id}.")
    elif copied.exempt_because:
        print(f"  Copied, not marked ({copied.exempt_because}).")
    else:
        print("  Copied, not marked.")


async def run(arguments: argparse.Namespace, transport: httpx2.AsyncBaseTransport | None = None) -> int:
    """Runs the sample. `transport` is for tests: the HTTP transport the connections go through (the SDK's fakes)."""
    try:
        built = await build_agent(arguments, transport)
    except (FadenstackError, ValueError, OSError) as error:
        print(f"Could not start: {error}", file=sys.stderr)
        return 1
    if built is None:
        return 1
    agent, client, mcp = built
    try:
        await chat(agent, arguments.session)
    finally:
        await agent.dispose()
        if mcp is not None:
            await mcp.dispose()
        if client is not None:
            await client.aclose()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    arguments = parse_arguments(sys.argv[1:] if argv is None else argv)
    try:
        return asyncio.run(run(arguments))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
