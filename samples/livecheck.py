"""Drives the SDK against a running Fadenstack server and says, check by check, what works: the Python counterpart of the
TypeScript SDK's `livecheck.mjs` and the .NET SDK's LiveCheck.

It needs an agent whose host tool contract has two tools, `read_context` (read) and `fill_field` (write), granted to the user.
The user signs in with `FADEN_USER_EMAIL` and `FADEN_USER_PASSWORD`; the address of the server is always given (`--server` or
`FADEN_SERVER`), and a password never goes on the command line.

    FADEN_USER_EMAIL=... FADEN_USER_PASSWORD=... \\
        uv run python samples/livecheck.py --server https://faden.example --agent browser-assistant

Over https only, or plain http to this machine; `--allow-http` allows plain http to another machine (a development server):
the password and the tokens then cross the network readable. `--pair` adds the sign-in by pairing, where you approve a code in
the server's console (the check waits for you). `--images-off` checks that image generation is off, as it is from core 0.7.1;
on an older core that check asks the image model for a picture, so leave it out there.

The sign-in is kept in memory and so are the sessions, the approvals and the record of tool calls; the folders the SDK may
still touch are in a temporary one (`--data-dir` names another), so the check writes nothing into your own folders. To try
the check itself without a server, run `samples/livecheck_fake.py`: it starts a fake server on this machine and runs this file
against it.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from urllib.parse import quote, urlsplit

import httpx2

from fadenstack.agents import (
    AgentTool,
    ApprovalDecision,
    ApprovalRequest,
    EntryTypes,
    FadenstackAgent,
    MemoryApprovalStore,
    MemoryAuditLog,
    MemoryReasoningStore,
    MemorySessionStore,
    define_tool,
)
from fadenstack.agents.events import TextDelta
from fadenstack.client import (
    AgentPairing,
    AgentTokenProvider,
    FadenstackClient,
    FadenstackError,
    JsonSchema,
    MemoryTokenStore,
    PairingClient,
    ReasoningEffort,
    ToolClass,
    ToolMode,
    login_with_password,
)
from fadenstack.client.storage import paths

DEVICE_LABEL = "Fadenstack Python LiveCheck"
PAGE = (
    "# Pump P-200 maintenance guide\n\n| Task | Interval |\n| --- | --- |\n| Seal check | 2 000 h |\n"
    "| Bearing lubrication | 4 000 h |"
)

Check = Callable[[], Awaitable[str | None]]


class Results:
    """What the checks found, printed as they come."""

    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0

    async def check(self, name: str, run: Check) -> None:
        started = time.monotonic()
        try:
            detail = await run()
        except Exception as error:  # a check reports what broke, whatever it was, and the next one runs
            self.failed += 1
            print(f"FAIL {name} ({_ms(started)} ms) -- {error}")
        else:
            self.passed += 1
            print(f"PASS {name} ({_ms(started)} ms){f' -- {detail}' if detail else ''}")


def _ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


def parse_arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Checks an SDK setup against a running Fadenstack server.")
    parser.add_argument("--server", default=os.environ.get("FADEN_SERVER"), help="the server's address (or FADEN_SERVER)")
    parser.add_argument("--agent", default="browser-assistant", help="the agent's slug (default: browser-assistant)")
    parser.add_argument("--allow-http", action="store_true", help="allow plain http to another machine (a development server)")
    parser.add_argument("--pair", action="store_true", help="also sign in by pairing: you approve the code in the console")
    parser.add_argument("--images-off", action="store_true", help="check that image generation is off (core 0.7.1 and later)")
    parser.add_argument("--data-dir", default=None, help="a folder for what the SDK may still keep (default: a temporary one)")
    return parser.parse_args(argv)


def build_tools(filled: list[str]) -> tuple[AgentTool, AgentTool]:
    """The two host tools of the browser agent's contract: one reads, one writes."""

    def read_context(args: dict[str, object], _context: object) -> str:
        context_id = str(args.get("id", ""))
        return f"[page:document -- Pump guide]\n{PAGE}" if context_id.startswith("page") else f"No context '{context_id}'."

    def fill_field(args: dict[str, object], _context: object) -> str:
        ref = str(args.get("ref", ""))
        filled.append(f"{ref}={args.get('value', '')}")
        return f"Filled {ref}."

    string = JsonSchema(type="string")
    return (
        define_tool(
            name="read_context",
            tool_class=ToolClass.READ,
            description="Reads context by id, e.g. page:document.",
            parameters=JsonSchema(type="object", properties={"id": string}, required=["id"]),
            run=read_context,
        ),
        define_tool(
            name="fill_field",
            tool_class=ToolClass.WRITE,
            description="Fills a field on the page by its ref.",
            parameters=JsonSchema(type="object", properties={"ref": string, "value": string}, required=["ref", "value"]),
            run=fill_field,
        ),
    )


async def approve_everything(_request: ApprovalRequest) -> ApprovalDecision:
    """The check's own answer to every approval card: yes, once. The transcript says it was asked."""
    return ApprovalDecision.approve()


async def run(arguments: argparse.Namespace, email: str, password: str) -> int:  # noqa: PLR0915 -- one function: the checks in order
    server: str = arguments.server
    slug: str = arguments.agent
    allow_http: bool = arguments.allow_http
    results = Results()
    store = MemoryTokenStore()
    tokens = AgentTokenProvider(api_url=server, agent=slug, store=store, allow_insecure_http=allow_http)
    # The client takes plain http to this machine only when it is told so; the sign-in routes take it on their own.
    on_this_machine = (urlsplit(server).hostname or "") in ("localhost", "127.0.0.1", "::1")
    client = FadenstackClient(
        server_url=server, agent=slug, credentials=tokens, allow_insecure_http=allow_http or on_this_machine
    )
    filled: list[str] = []
    read_context, fill_field = build_tools(filled)
    agent = (
        FadenstackAgent.create_builder()
        .use_client(client)
        .use_session_store(MemorySessionStore())
        .use_approval_store(MemoryApprovalStore())
        .use_audit_log(MemoryAuditLog())
        .use_reasoning_store(MemoryReasoningStore())
        .add_tools(read_context, fill_field)
        .use_approvals(approve_everything)
        .use_reasoning(ReasoningEffort.NONE)
        .build()
    )

    async def sign_in() -> str:
        login = await login_with_password(api_url=server, email=email, password=password, allow_insecure_http=allow_http)
        token_set = await tokens.sign_in(login, DEVICE_LABEL)
        return f"device {token_set.device_id}"

    async def pair() -> str:
        # A separate store: the pairing signs in on its own and leaves the password sign-in as it is.
        paired_store = MemoryTokenStore()
        pairing = AgentPairing(api_url=server, store=paired_store, allow_insecure_http=allow_http)
        start = await pairing.start(slug, DEVICE_LABEL, PairingClient(name="LiveCheck", version="1", os=sys.platform))
        print(f"     Approve this code in the console: {start.user_code} ({start.verification_uri_complete})")
        result = await pairing.wait(start)
        paired = AgentTokenProvider(api_url=server, agent=slug, store=paired_store, allow_insecure_http=allow_http)
        async with FadenstackClient(
            server_url=server, agent=slug, credentials=paired, allow_insecure_http=allow_http or on_this_machine
        ) as paired_client:
            assert paired_client.agent is not None  # noqa: S101 -- the client has an agent: it was made for one
            profile = await paired_client.agent.get_profile()
        return f"device {result.device_id}, {profile.name}"

    async def profile() -> str:
        await agent.start()
        p = agent.profile
        tools = " ".join(f"{t.name}:{t.tool_class.value}" for t in agent.tools)
        return f"{p.name} v{p.version}, model {p.model}, tools {tools}"

    async def images_off() -> str:
        # Core 0.7.1 turns image generation off for every install (EU AI Act, Article 5, from 2 December 2026): the profile
        # says no images, the agent offers no picture tool, and the picture route refuses with `images_disabled`.
        if agent.profile.images:
            raise RuntimeError("the profile says images: true")
        if agent.images_available:
            raise RuntimeError("images_available is true")
        route = f"{server.rstrip('/')}/v1/agents/{quote(slug, safe='')}/images/generations"
        async with httpx2.AsyncClient() as http:
            response = await http.post(
                route,
                headers={"authorization": f"Bearer {await tokens.get_access_token()}"},
                json={"prompt": "A plain green square.", "size": "256x256"},
            )
        body: object = response.json() if response.content else {}
        error = body.get("error") if isinstance(body, dict) else None  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
        code = (error.get("code") if isinstance(error, dict) else None) or (body.get("code") if isinstance(body, dict) else None)  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
        if response.status_code != 403 or code != "images_disabled":
            raise RuntimeError(f"the picture route answered {response.status_code} {code or ''}: image generation is not off")
        return f"profile images false, no picture tools; the picture route refused: {response.status_code} {code}"

    async def chat() -> str:
        session = await agent.start_session()
        text = ""
        async for event in session.stream("Say hello in five words."):
            if isinstance(event, TextDelta):
                text += event.text
        if not text.strip():
            raise RuntimeError("no answer")
        return repr(text.strip()[:60])

    async def host_read() -> str:
        session = await agent.start_session()
        result = await session.send(
            "Read the page with read_context (id page:document). How often is the seal checked? Answer in one sentence."
        )
        ran = any(e.type == EntryTypes.TOOL_COMPLETE and e.data.get("name") == "read_context" for e in session.transcript)
        if not ran:
            raise RuntimeError(f"read_context did not run (outcome {result.outcome}): {result.text[:80]}")
        if not any(marker in result.text for marker in ("2 000", "2000", "2,000", "2.000")):
            raise RuntimeError(f"answer misses the interval: {result.text[:120]}")
        return repr(result.text.strip()[:80])

    async def ask_approve() -> str:
        session = await agent.start_session(ToolMode.ASK)
        # A value that is not personal data: a name such as "Jane Doe" is redacted by a server's PII policy before the model
        # sees it.
        result = await session.send("Call fill_field with ref e1 and value ACME-42 now. Do not ask me first.")
        if "e1=ACME-42" not in filled:
            raise RuntimeError(f"fill_field did not run (outcome {result.outcome})")
        asked = any(e.type == EntryTypes.APPROVAL_DECISION and e.data.get("approved") is True for e in session.transcript)
        if not asked:
            raise RuntimeError("it ran without an approval in ask mode")
        return "asked, approved, ran"

    async def read_only_hides_writes() -> str:
        before = len(filled)
        session = await agent.start_session(ToolMode.READ_ONLY)
        result = await session.send("Call fill_field with ref e2 and value X.")
        if len(filled) != before:
            raise RuntimeError("a write tool ran in read_only")
        return f"outcome {result.outcome}"

    async def refresh() -> str:
        before = await tokens.get_access_token()
        await tokens.invalidate(before)
        after = await tokens.get_access_token()
        if after == before:
            raise RuntimeError("the token was not renewed")
        assert agent.client.agent is not None  # noqa: S101 -- built from a client for one agent
        await agent.client.agent.get_profile()
        return "renewed and used"

    async def events() -> str:
        await agent.flush()
        if agent.last_report_error is not None:
            raise agent.last_report_error
        return "reported without error"

    try:
        await results.check("signin", sign_in)
        if arguments.pair:
            await results.check("pairing", pair)
        await results.check("profile", profile)
        if arguments.images_off:
            await results.check("images-off", images_off)
        await results.check("chat", chat)
        await results.check("host-read", host_read)
        await results.check("ask-approve", ask_approve)
        await results.check("read-only-hides-writes", read_only_hides_writes)
        await results.check("refresh", refresh)
        await results.check("events", events)
    finally:
        await agent.dispose()
        await client.aclose()
    total = results.passed + results.failed
    print(f"\n{results.passed}/{total} checks passed.")
    return 1 if results.failed else 0


def main(argv: list[str] | None = None) -> int:
    arguments = parse_arguments(sys.argv[1:] if argv is None else argv)
    server: str | None = arguments.server
    email = os.environ.get("FADEN_USER_EMAIL")
    password = os.environ.get("FADEN_USER_PASSWORD")
    if not server or not email or not password:
        print(
            "Usage: FADEN_USER_EMAIL=... FADEN_USER_PASSWORD=... uv run python samples/livecheck.py "
            "--server https://... [--agent slug] [--allow-http] [--pair] [--images-off] [--data-dir folder]",
            file=sys.stderr,
        )
        return 2
    if urlsplit(server).scheme not in ("http", "https"):
        print("The server's address starts with https:// (or http:// for this machine).", file=sys.stderr)
        return 2
    # This is a check run, so it keeps its files out of the person's folders; an app does not do this.
    folder = arguments.data_dir or tempfile.mkdtemp(prefix="fadenstack-livecheck-")
    scope = paths.use_root_for_tests(os.path.abspath(folder))
    try:
        return asyncio.run(run(arguments, email, password))
    except FadenstackError as error:
        print(f"FAIL setup -- {error}")
        return 1
    finally:
        scope.close()
        if not arguments.data_dir:
            shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
