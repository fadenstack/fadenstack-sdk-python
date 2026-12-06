"""What the standalone sample is made of, apart from its console: the agent, its one tool and the note list. No input or output
here, so a test builds the same agent against the testing package's fakes. The Python counterpart of the TypeScript sample's
`sample.ts`, and of the .NET console sample's standalone branch.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fadenstack.agents import (
    AgentDefinition,
    ApprovalDecision,
    ApprovalHandler,
    ApprovalRequest,
    DataScope,
    FadenstackAgent,
    FadenstackModule,
    define_tool,
)
from fadenstack.client import EndpointReport, JsonSchema, ModelEndpoint, ToolClass
from fadenstack.provenance import provenance_module

# The agent's definition: what an app ships as its `contracts/*.json`. The one tool is a write tool, so it asks.
DEFINITION = {
    "slug": "standalone-sample",
    "name": "Notes assistant",
    "version": {
        "instructions": (
            "You are a helpful assistant in a console. When the person asks you to remember or note something, call save_note "
            "with the text. Keep answers short."
        ),
        "host_tool_contract": [{"name": "save_note", "risk": "write"}],
        "ui": {"greeting": "Ask me to save a note.", "suggestions": ["Save a note: buy milk"]},
    },
}

MAX_NOTE_LENGTH = 500
"""The longest note the tool keeps: the model's text is data, and the sample prints it as text."""


class Notes:
    """The sample's own list of notes: the one thing the tool changes."""

    def __init__(self) -> None:
        self._items: list[str] = []

    @property
    def items(self) -> tuple[str, ...]:
        return tuple(self._items)

    def add(self, text: str) -> None:
        self._items.append(text)

    def clear(self) -> int:
        """Empties the list; how many notes there were."""
        count = len(self._items)
        self._items.clear()
        return count


def build_sample_agent(
    *,
    endpoint: ModelEndpoint,
    report: EndpointReport | None,
    approvals: ApprovalHandler | Callable[[ApprovalRequest], Awaitable[ApprovalDecision]],
    notes: Notes,
    marking: FadenstackModule | None = None,
) -> FadenstackAgent:
    """The sample's agent, standalone (no server): the person's own endpoint, the definition above, `save_note` (asks before it
    writes), and content marking on (the records are signed on this device, so Copy marks an answer as AI-generated).
    `marking` is the provenance module to use instead of the default one (a test gives one that signs with a throwaway key)."""

    def save_note(args: dict[str, object], _context: object) -> str:
        note = str(args.get("text", ""))[:MAX_NOTE_LENGTH]
        notes.add(note)
        return f"Saved note {len(notes.items)}."

    def describe(args: dict[str, object]) -> str:
        return f'note "{str(args.get("text", ""))[:60]}" in this sample\'s list'

    tool = define_tool(
        name="save_note",
        tool_class=ToolClass.WRITE,
        description="Saves a note to the sample's list.",
        parameters=JsonSchema(
            type="object",
            properties={"text": JsonSchema(type="string", description="The note")},
            required=["text"],
        ),
        describe=describe,
        run=save_note,
    )

    async def remove_notes(_scope: DataScope) -> int:
        # "Remove my data" takes the sample's own list too: the SDK knows only its own stores.
        return 1 if notes.clear() else 0

    builder = (
        FadenstackAgent.create_builder()
        .use_endpoint(endpoint, report)
        .use_local_profile(AgentDefinition.from_json(DEFINITION))
        .add_tools(tool)
        .use_approvals(approvals)
        .use_host_data(remove_notes)
    )
    return builder.use(marking if marking is not None else provenance_module()).build()
