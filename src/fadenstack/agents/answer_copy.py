"""What the person copies out of a chat, and the marker that marks it. TypeScript: `@fadenstack/agents` `answerCopy.ts`. .NET:
`AnswerCopy.cs`.

The fields keep TypeScript's names (`code`, `file`); .NET calls them `IsCode` and `IsFile`. No signal: a call is stopped by
cancelling its task.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from fadenstack.agents.stages import ToolServiceCall

__all__ = ["AnswerCopy", "AnswerCopyHost", "AnswerCopyMarker", "MarkedCopy"]


@dataclass(frozen=True, slots=True, kw_only=True)
class AnswerCopy:
    """An answer the person copies out of the chat: its Markdown as text, and the same as HTML when the host has it. The chat's
    own Copy and an app's own view of answers both hand it to `agent.mark_copy`. .NET: `AnswerCopy`."""

    text: str
    """The answer's Markdown, or a table as tab-separated values."""
    html: str | None = None
    """The same as HTML; None for text only."""
    chat: str | None = None
    """The id of the chat the answer is in, for the transcript entry."""
    turn: str | None = None
    """The id of the turn the answer came from, to link the record to the turn's receipt."""
    code: bool = False
    """The text is code (a code block): code is exempt from marking. .NET: `IsCode`."""
    file: bool = False
    """The text is a Markdown file the person saves (the chat's export), not a copy: it is marked in its front matter, and
    `MarkedCopy.text` is the file with it. `html` is not used. .NET: `IsFile`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class MarkedCopy:
    """What goes on the clipboard: the text as it was, and the HTML with its mark when it was marked. .NET: `MarkedCopy`."""

    text: str
    """The text to copy: the text as it was given (for a `file`, the file with its front matter)."""
    marked: bool
    """The HTML carries the mark."""
    html: str | None = None
    """The HTML to copy, marked when `marked`; None when none was given (or the copy was refused)."""
    record_id: str | None = None
    """The id of the record signed for this copy. TypeScript: `recordId`."""
    refused: bool = False
    """The agent's policy refuses a copy that cannot be marked, and this one could not be: nothing is to be copied, and the chat
    says so."""
    exempt_because: str | None = None
    """Why the copy needs no mark (a short label, code, an exempt kind of edit); None when it was not exempt. TypeScript:
    `exemptBecause`."""


class AnswerCopyHost(Protocol):
    """What a copy marker needs of the agent that made it: a call that is no tool call, to place content with. The tool is
    `copy`, the chat and turn are the copy's, and its transcript entries go into the chat when the agent gave that chat out."""

    def call(self, copy: AnswerCopy) -> ToolServiceCall: ...


class AnswerCopyMarker(Protocol):
    """Marks what is copied out of a chat. `fadenstack.provenance` registers one when its module is on the builder
    (`AgentBuilder.use_answer_copy_marker`). .NET: `IAnswerCopyMarker`."""

    async def mark(self, copy: AnswerCopy) -> MarkedCopy:
        """Marks `copy`, with the same policy, record and report as a tool's placement."""
        ...
