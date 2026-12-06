"""The approval floor, "the never-skip list": what no tool mode skips, not `auto` and not `bypass`. Bypass skips questions,
never rules (owner decision of 16 Nov). This records the rule the SDK and the gateway already follow; it changes no behaviour.
Each name stands for one item, its value is the item's id, and `NEVER_SKIPPED` lists the ids in the order the rule gives
them. Tests per level (ask, auto, bypass) hold each item to it. TypeScript: `@fadenstack/agents` `approvalFloor.ts`
(`ApprovalFloor`). .NET: `Fadenstack.Agents/Approvals/ApprovalFloor.cs`.

OWASP ASVS 5.0 V8 (authorization in a trusted layer) and OWASP Top 10 for LLM Applications 2025, LLM06 (excessive agency):
a rule or a human approval for high-impact actions holds whatever level the person chose.
"""

from __future__ import annotations

from typing import Final

__all__ = ["ApprovalFloor"]


class ApprovalFloor:
    """The approval floor: one id per item that no level skips. Frozen: the class has no instances and its values are
    constants. TypeScript: `ApprovalFloor`."""

    REFUSED: Final = "refused"
    """Deny rules, and hidden or refused tools. They stay hidden or refused at every level: the call does not run and nobody
    is asked. Bypass skips questions, never rules. TypeScript: `refused`."""

    ASK_FIRST_RULE: Final = "ask_first_rule"
    """An administrator's "Ask first" rule. The gateway marks the call `rule: true` (`ApprovalRequest.requiredByRule`); the
    person is asked at every level, whatever they allowed for the chat or always, and under a Bypass grant. TypeScript:
    `askFirstRule`."""

    AUTHOR_ALWAYS: Final = "author_always"
    """The author's `approval: always` in the tool contract. The call asks every time, at every level, like an
    administrator's rule. TypeScript: `authorAlways`."""

    PHYSICAL: Final = "physical"
    """A tool that acts in the physical world: it asks per call, unless an EE administrator allows it for that agent. Not
    marked yet: see `NOT_MARKED_YET`. TypeScript: `physical`."""

    OPEN_WORLD_TAINTED: Final = "open_world_tainted"
    """An open-world tool in a turn that read untrusted content. Not marked yet: see `NOT_MARKED_YET`. TypeScript:
    `openWorldTainted`."""

    MCP_SERVER_QUESTION: Final = "mcp_server_question"
    """A question an MCP server asks the person itself (elicitation). The SDK never answers it itself, at any level. TypeScript's
    MCP client declares no elicitation capability, so a server cannot ask there (.NET passes the question to the app).
    TypeScript: `mcpServerQuestion`."""

    GATEWAY_HELD: Final = "gateway_held"
    """A call the gateway holds for the person, a gateway tool's approval (`faden.approval_required` with an approval id). The
    person is asked at every level; Bypass never answers the gateway, only the server may skip its own question. TypeScript:
    `gatewayHeld`."""

    DESTRUCTIVE_OR_UNCLASSIFIED: Final = "destructive_or_unclassified"
    """Destructive and unclassified calls. Not in `NEVER_SKIPPED`: they ask at every level except `bypass`, which covers them
    only where the tenant allows it, after the second sign-in. A grant for a time or for a stretch of work never covers them.
    TypeScript: `destructiveOrUnclassified`."""

    NOT_MARKED_YET: Final = ("physical", "open_world_tainted")
    """The items the SDK and the gateway have no markers for yet: `physical` and `open_world_tainted`. Until then such a tool
    needs `approval: always` in its contract or an administrator's "Ask first" rule to be held to the floor. TypeScript:
    `notMarkedYet`."""

    NEVER_SKIPPED: Final = (
        "refused",
        "ask_first_rule",
        "author_always",
        "physical",
        "open_world_tainted",
        "mcp_server_question",
        "gateway_held",
    )
    """What no level skips, in the order of the rule. TypeScript: `neverSkipped`."""
