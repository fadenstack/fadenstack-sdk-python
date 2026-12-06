"""The server's marking policy, tightened by the integrator's local options. TypeScript: `@fadenstack/provenance` `policy.ts`.

PARITY: TypeScript's `Required<ProvenancePolicy>` is a `ProvenancePolicy` with every field set here; `ResolvedPolicy` is the same
policy with its fields typed as set (`resolved_policy` fills a field a policy leaves out from the contract's defaults).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from fadenstack.client import DEFAULT_PROVENANCE_POLICY, EditKind, ProvenancePolicy
from fadenstack.client.provenance import OnMissing

__all__ = ["ResolvedPolicy", "resolved_policy", "tighten_policy"]


@dataclass(frozen=True, slots=True)
class ResolvedPolicy:
    """A marking policy with every field set. TypeScript: `Required<ProvenancePolicy>`."""

    on_missing: OnMissing
    short_text_tokens: int
    exempt_edit_kinds: tuple[EditKind, ...]
    internal_technical: bool
    visible_label: bool
    output_log: bool


def resolved_policy(policy: ProvenancePolicy) -> ResolvedPolicy:
    """`policy` with every field set: what it leaves out is the contract's default."""
    d = DEFAULT_PROVENANCE_POLICY
    on_missing = policy.on_missing if policy.on_missing is not None else d.on_missing
    tokens = policy.short_text_tokens if policy.short_text_tokens is not None else d.short_text_tokens
    kinds = policy.exempt_edit_kinds if policy.exempt_edit_kinds is not None else d.exempt_edit_kinds
    internal = policy.internal_technical if policy.internal_technical is not None else d.internal_technical
    label = policy.visible_label if policy.visible_label is not None else d.visible_label
    log = policy.output_log if policy.output_log is not None else d.output_log
    return ResolvedPolicy(
        on_missing=on_missing if on_missing is not None else OnMissing.RECORD,
        short_text_tokens=tokens if tokens is not None else 200,
        exempt_edit_kinds=_known_kinds(kinds) if kinds is not None else (),
        internal_technical=bool(internal),
        visible_label=bool(label),
        output_log=bool(log),
    )


def _known_kinds(kinds: Iterable[str]) -> tuple[EditKind, ...]:
    """The edit kinds this SDK knows; a kind it does not know is ignored, as TypeScript's lookup of one matches nothing."""
    known = {str(k) for k in EditKind}
    return tuple(EditKind(k) for k in kinds if str(k) in known)


def tighten_policy(
    server: ProvenancePolicy, local: ProvenancePolicy | None, ignored: Callable[[str], None] | None = None
) -> ProvenancePolicy:
    """The server's policy, tightened by the integrator's local options: a local option may only make marking stricter
    (refuse rather than record, a lower short-text threshold, fewer exempt edit kinds, a visible label). What would loosen it
    is ignored, and `ignored` is told what. TypeScript: `tightenPolicy`."""
    if local is None:
        return server
    say = ignored if ignored is not None else _nothing
    base = resolved_policy(server)
    on_missing = base.on_missing
    tokens = base.short_text_tokens
    kinds = base.exempt_edit_kinds
    internal = base.internal_technical
    label = base.visible_label
    log = base.output_log
    if local.on_missing == OnMissing.REFUSE:
        on_missing = OnMissing.REFUSE
    elif local.on_missing == OnMissing.RECORD and base.on_missing == OnMissing.REFUSE:
        say("on_missing 'record': the server's policy refuses.")
    if local.short_text_tokens is not None:
        if local.short_text_tokens <= base.short_text_tokens:
            tokens = max(0, local.short_text_tokens)
        else:
            say(f"short_text_tokens {local.short_text_tokens}: the server's threshold is {base.short_text_tokens}.")
    if local.exempt_edit_kinds is not None:
        wanted = tuple(str(k) for k in local.exempt_edit_kinds)  # a kind this SDK does not know is one the server marks
        looser = [k for k in wanted if k not in base.exempt_edit_kinds]
        if looser:
            say(f"exempt_edit_kinds {', '.join(looser)}: the server's policy marks them.")
        kinds = tuple(k for k in base.exempt_edit_kinds if k in wanted)
    if local.internal_technical is False:
        internal = False
    elif local.internal_technical is True and not base.internal_technical:
        say("internal_technical: only the server's policy can set it.")
    if local.visible_label is True:
        label = True
    elif local.visible_label is False and base.visible_label:
        say("visible_label false: the server's policy asks for a label.")
    if local.output_log is True:
        log = True
    elif local.output_log is False and base.output_log:
        say("output_log false: the server's policy keeps the output log.")
    return server.model_copy(
        update={
            "on_missing": on_missing,
            "short_text_tokens": tokens,
            "exempt_edit_kinds": kinds,
            "internal_technical": internal,
            "visible_label": label,
            "output_log": log,
        }
    )


def _nothing(message: str) -> None:
    return None
