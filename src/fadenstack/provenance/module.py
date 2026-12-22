"""The provenance module (`provenance`): marks content an agent's tools place, as made with AI. TypeScript:
`@fadenstack/provenance` `module.ts`. .NET: `Fadenstack.Provenance` (`ProvenanceModule`, `UseLocalBackend`).

It keeps each turn's receipts (a chat stage), gives tools `place()` (the `PROVENANCE` tool service), and checks after each tool
that declares content (`output`) that it went through `place()` (a tool stage at `StageOrder.PROVENANCE`).

Python adaptations: `ProvenanceOptions` is the keyword-only parameters of `provenance_module`; `localBackend` is
`local_backend`; the tool service's key is `PROVENANCE` and its Protocol is `Provenance` (TypeScript has one name for both),
and `provenance_of` is `provenanceOf`. PARITY: TypeScript's one-time `console.warn` for a local policy option that would loosen
the server's is a warning of the `fadenstack.provenance` logger (a Python warning would fail a test run that turns warnings into
errors). The local backend's context has no principal: the device's key and records are the standalone user's for the person's
own AI, and for an agent of a server that an app passes the device backend for, those of the person the server signed in
(`LocalProvenanceBackend.for_person`), as in .NET.
`Provenance.policy()` returns the policy with every field set, as a `ProvenancePolicy`. A call that has no `signal` is stopped
by cancelling its task; a policy read or a copy that fails is as TypeScript's.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Protocol, TypeVar, cast

from fadenstack.agents.answer_copy import AnswerCopy, AnswerCopyHost, MarkedCopy
from fadenstack.agents.approvals import js_trim
from fadenstack.agents.backend import AgentConnection
from fadenstack.agents.builder import AgentBuilder
from fadenstack.agents.stages import (
    FadenstackModule,
    StageOrder,
    ToolInvocation,
    ToolInvoker,
    ToolServiceCall,
)
from fadenstack.agents.tools import ToolCallContext, ToolOutput, ToolServiceKey, output_edit_kind, tool_service_key
from fadenstack.client import (
    DEFAULT_PROVENANCE_POLICY,
    SDK_VERSION,
    ChatMessage,
    ChatOptions,
    ChatStreamer,
    ChatUpdate,
    EditKind,
    EndpointMarking,
    EndpointServer,
    PlacementReport,
    ProvenancePolicy,
    ReceiptNote,
    RecordRequest,
    SignedRecord,
)
from fadenstack.client.chat import EndpointMarkingUpdate, ReceiptUpdate, ToolCallsUpdate
from fadenstack.client.provenance.contract import SystemInfo
from fadenstack.provenance.backend import ServerBackend
from fadenstack.provenance.content import is_code, is_label, length_class, tokens_of
from fadenstack.provenance.kept_policies import FileKeptPolicies, KeptPolicies, MemoryKeptPolicies, policy_server_key
from fadenstack.provenance.local_backend import LocalProvenanceBackend, LocalProvenanceOptions
from fadenstack.provenance.markers.html_attribute import HtmlAttributeMarker
from fadenstack.provenance.markers.http_header import HttpHeaderMarker
from fadenstack.provenance.markers.image_guard import ImageProvenanceGuard
from fadenstack.provenance.markers.key_value import KeyValueMarker
from fadenstack.provenance.markers.markdown_front_matter import MarkdownFrontMatterMarker
from fadenstack.provenance.markers.server_signed import ServerSignedMarker
from fadenstack.provenance.markers.sidecar import SidecarMarker
from fadenstack.provenance.markers.visible_label import VisibleLabelMarker
from fadenstack.provenance.markers.watermark_status import WatermarkStatus
from fadenstack.provenance.pipeline import (
    Insert,
    PipelineSettings,
    PlaceContext,
    ProvenanceEntryTypes,
    ProvenanceRefusedError,
    ProvenanceUnmarkedError,
    marking_switched_off,
    place_content,
)
from fadenstack.provenance.policy import tighten_policy
from fadenstack.provenance.titles import MarkStringsOption
from fadenstack.provenance.types import (
    Carriers,
    ContentMarker,
    EditClassifier,
    EndpointLayer,
    MarkableContent,
    Placement,
    PlacementObserver,
    PlaceRequest,
    ProvenanceBackend,
    RecordEnricher,
    SinkInfo,
)

__all__ = [
    "PROVENANCE",
    "PROVENANCE_MODULE",
    "Provenance",
    "built_in_markers",
    "provenance_module",
    "provenance_of",
]

T = TypeVar("T")

PROVENANCE_MODULE: Final = "provenance"
"""The module's name, as an agent profile's `required_client_modules` names it."""


class Provenance(Protocol):
    """What a tool gets from the provenance module for its call: `context.services.get(PROVENANCE)`, or `provenance_of`."""

    async def place(self, request: PlaceRequest, insert: Insert[T]) -> Placement[T]:
        """Places content through the marking pipeline: `insert` is the host's own insert, given the content as the markers
        prepared it. Returns where it went and which layers held; raises `ProvenanceRefusedError` when the policy refuses."""
        ...

    async def policy(self) -> ProvenancePolicy:
        """The marking policy in force: the server's, tightened by the module's options (every field set)."""
        ...

    @property
    def receipt(self) -> ReceiptNote | None:
        """The receipt of the answer that made this call, if the server sent one."""
        ...


PROVENANCE: Final[ToolServiceKey[Provenance]] = tool_service_key(PROVENANCE_MODULE)
"""The key of the provenance module's tool service. TypeScript: `Provenance` (a value and a type of the same name)."""


def provenance_of(context: ToolCallContext) -> Provenance:
    """The call's `Provenance`; raises when the module is not added to the builder. TypeScript: `provenanceOf`."""
    provenance = context.services.get(PROVENANCE)
    if provenance is None:
        raise RuntimeError("The provenance module is not added: builder.use(provenance_module()).")
    return provenance


def built_in_markers(*, strings: MarkStringsOption | None = None) -> list[ContentMarker]:
    """The markers every placement may use, as both SDKs order them: the server's record (`server-record`), the picture guard
    (`image-guard`), the watermark status (`watermark-status`), HTML (`html-attribute`), Markdown front matter (`front-matter`),
    key-value, sidecar, HTTP header. Each applies only where the sink carries what it needs; a placement runs them by layer
    (metadata, watermark, fingerprint, label), in this order within a layer. The visible label is not among them: it applies
    while the policy asks for one. TypeScript: `builtInMarkers`."""
    return [
        ServerSignedMarker(),
        ImageProvenanceGuard(),
        WatermarkStatus(),
        HtmlAttributeMarker(strings=strings),
        MarkdownFrontMatterMarker(),
        KeyValueMarker(),
        SidecarMarker(),
        HttpHeaderMarker(),
    ]


def provenance_module(
    *,
    markers: Sequence[ContentMarker] = (),
    classifier: EditClassifier | None = None,
    enrichers: Sequence[RecordEnricher] = (),
    observers: Sequence[PlacementObserver] = (),
    backend: ProvenanceBackend | None = None,
    local_backend: LocalProvenanceOptions | None = None,
    policy: ProvenancePolicy | None = None,
    kept_policies: KeptPolicies | None = None,
    development: bool = False,
    tokenizer: Callable[[str], int] | None = None,
    strings: MarkStringsOption | None = None,
) -> FadenstackModule:
    """The provenance module (`provenance`): marks content an agent's tools place, as made with AI. TypeScript:
    `provenanceModule(options)`; the options are keyword-only parameters.

    `markers`: markers for your hosts, after the built-in ones; one with a built-in's name replaces it. A label marker given here
    (`VisibleLabelMarker`) is always used; without one, the built-in label is used while the policy asks for a label.
    `classifier`: decides the edit kind for your domain (`similarity_classifier()`). `enrichers`: add your own non-personal facts
    to the records. `observers`: see every placement. `backend`: where policies, signatures and reports go; by default the
    agent's server, or the device for an agent without one (a standalone agent: `LocalProvenanceBackend`); a
    `LocalProvenanceBackend` given here for an agent of a server keeps that agent's records and key in the folder of the person
    the server signed in (`for_person`), and signs nothing while the server names no person. `local_backend`: how
    the device's own backend works for an agent without a server: the time-stamp authority, or none; the log's size. The
    machine policy may switch time-stamping off. .NET: `UseLocalBackend`. `policy`: local policy: it can only tighten the
    server's (refuse, a lower threshold, fewer exempt kinds, a label). `kept_policies`: where the last marking rule each server
    gave is kept, for when it cannot be read (056); by default a file in the signed-in person's folder, or memory for a server
    that names no person; a store given here is the host's: "Remove my data" calls its `clear()` where it has one. 0.3.4.
    TypeScript: `keptPolicies`. `development`: a tool that declares content (`output`) and
    does not place it through `place()` fails, instead of only being recorded; off by default (a marker that raises is recorded,
    `failed: <error>`, in either mode). `tokenizer`: counts a text's tokens for the short-text threshold; four characters a token
    without one. `strings`: the texts the built-in markers write (the HTML title, the visible label), in the user's language."""
    return _ProvenanceModule(
        _Options(
            markers=tuple(markers),
            classifier=classifier,
            enrichers=tuple(enrichers),
            observers=tuple(observers),
            backend=backend,
            local_backend=local_backend,
            policy=policy,
            kept_policies=kept_policies,
            development=development,
            tokenizer=tokenizer,
            strings=strings,
        )
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class _Options:
    markers: tuple[ContentMarker, ...]
    classifier: EditClassifier | None
    enrichers: tuple[RecordEnricher, ...]
    observers: tuple[PlacementObserver, ...]
    backend: ProvenanceBackend | None
    local_backend: LocalProvenanceOptions | None
    policy: ProvenancePolicy | None
    kept_policies: KeptPolicies | None
    development: bool
    tokenizer: Callable[[str], int] | None
    strings: MarkStringsOption | None


class _ProvenanceModule:
    name: str = PROVENANCE_MODULE

    def __init__(self, options: _Options) -> None:
        self._options = options

    def configure(self, builder: AgentBuilder) -> None:
        state = _ModuleState(self._options)
        builder.add_chat_stage(StageOrder.PROVENANCE, lambda inner: _ReceiptStage(inner, state.receipts))
        builder.add_tool_stage(StageOrder.PROVENANCE, _CheckingStage())
        builder.add_tool_service(PROVENANCE, lambda call: _CallProvenance(state, call))
        builder.use_answer_copy_marker(lambda host: _CopyMarker(state, host))
        # "Remove my data" took the person's kept rules with their folder: what the module holds of them in memory goes too.
        builder.add_my_data_removal(lambda _scope: state.forget())


_POLICY_TTL: Final = 5 * 60.0
_POLICY_RETRY: Final = 30.0
_POLICY_TIMEOUT: Final = 10.0
_REPORT_TIMEOUT: Final = 10.0
_KEPT_TURNS: Final = 32

_LOG: Final = logging.getLogger("fadenstack.provenance")
_WARNED: Final[set[str]] = set()


def _warn_once(message: str) -> None:
    """Local policy options that would loosen the server's are ignored, and said so once."""
    if message in _WARNED:
        return
    _WARNED.add(message)
    _LOG.warning("The provenance module ignores a local policy option that would loosen the server's: %s", message)


class _ModuleState:
    """One agent's module: its pipeline, policy and receipts."""

    def __init__(self, options: _Options) -> None:
        self.options = options
        self.receipts = _TurnReceipts()
        own = options.markers
        built_ins = [next((o for o in own if o.name == m.name), m) for m in built_in_markers(strings=options.strings)]
        added = [m for m in own if not any(m is b for b in built_ins)]
        self.settings = PipelineSettings(
            markers=[*built_ins, *added],
            policy_labels=[VisibleLabelMarker(strings=options.strings)],
            classifier=options.classifier,
            enrichers=options.enrichers,
            observers=options.observers,
            tokenizer=options.tokenizer,
            development=options.development,
        )
        self.last_report_error: BaseException | None = None
        self.policy_unread = False
        """The rule could not be read, and none was kept for this server: the contract's defaults apply, with the signed record
        required (056)."""
        self._backend: ProvenanceBackend | None = None
        self._policy: _Rule | None = None
        self._loading: asyncio.Task[ProvenancePolicy] | None = None
        self._kept: tuple[KeptPolicies, str] | None = None
        """The kept rules of the person signed in, and that person."""
        self._person: str | None = None
        """The person the state is for (tenant and user); None before the first call."""

    async def forget(self) -> None:
        """After "Remove my data": the rule in use goes, and the kept rules: the module's went with the person's folder; a host's
        own store is cleared where it can be (`clear`), else it stays the host's. The backend the module made goes too; a host's
        own backend stays the host's. TypeScript: `ModuleState.forget`."""
        self._drop_person()
        clear = getattr(self.options.kept_policies, "clear", None)
        if clear is not None:
            await clear()

    def _drop_person(self) -> None:
        """What belongs to the person signed in: the rule in use, the backend the module made or took for them, the kept rules'
        store."""
        self._backend = None
        self._policy = None
        self.policy_unread = False
        if self._kept is not None:
            _close(self._kept[0])
        self._kept = None

    def _settle_person(self, call: ToolServiceCall) -> None:
        """Another person signed in (the profile's principal changed): nothing of the last one's is used for them. ASVS 5.0
        V8.2.2 (data per user)."""
        person = _person_of(call)
        if self._person is not None and self._person != person:
            self._drop_person()
        self._person = person

    def _kept_policies(self, call: ToolServiceCall) -> KeptPolicies:
        """The kept rules of the person signed in: a file in their own folder; memory for a server that names no person."""
        if self.options.kept_policies is not None:
            return self.options.kept_policies
        person = _person_of(call)
        if self._kept is None or self._kept[1] != person:
            if self._kept is not None:
                _close(self._kept[0])
            principal = call.agent.profile.principal
            policies: KeptPolicies = (
                FileKeptPolicies(principal.user_id) if principal is not None and principal.user_id else MemoryKeptPolicies()
            )
            self._kept = (policies, person)
        return self._kept[0]

    def backend(self, call: ToolServiceCall) -> ProvenanceBackend:
        self._settle_person(call)
        if self._backend is None:
            given = self.options.backend
            if isinstance(given, LocalProvenanceBackend) and call.agent.connection != AgentConnection.STANDALONE:
                # The device backend for an agent of a server: its records and key go to the folder of the person the server
                # signed in, never into the standalone person's. ASVS 5.0 V8.2.2 (data per user).
                principal = call.agent.profile.principal
                if principal is None or not principal.user_id:
                    return _NoPerson(given)  # not kept: the server may name the person later
                self._backend = given.for_person(principal.user_id)
            elif given is not None:
                self._backend = given
            elif call.agent.connection == AgentConnection.STANDALONE:
                self._backend = self._local(call)
            else:
                self._backend = ServerBackend(call.agent.client, call.agent.route)
        return self._backend

    def _local(self, call: ToolServiceCall) -> LocalProvenanceBackend:
        agent = call.agent
        return LocalProvenanceBackend(self.options.local_backend, _LocalContext(agent))

    async def policy(self, call: ToolServiceCall) -> ProvenancePolicy:
        self._settle_person(call)
        if self._policy is not None and time.monotonic() < self._policy.until:
            return self._policy.value
        if self._loading is None:
            self._loading = asyncio.ensure_future(self._load(call))
        loading = self._loading
        try:
            return await asyncio.shield(loading)
        finally:
            if loading.done() and self._loading is loading:
                self._loading = None

    async def _load(self, call: ToolServiceCall) -> ProvenancePolicy:
        backend = self.backend(call)
        # Kept per server (the agent's server and agent); an agent without a server reads its rule on the device.
        standalone = call.agent.connection == AgentConnection.STANDALONE
        server = None if standalone or self.options.backend is not None else policy_server_key(call.agent.server_client)
        try:
            async with asyncio.timeout(_POLICY_TIMEOUT):
                read = await backend.policy()
        except Exception as error:
            return await self._unread(call, backend, server, error)
        value = tighten_policy(read, self.options.policy, _warn_once)
        self._policy = _Rule(value, time.monotonic() + _POLICY_TTL, known=True)
        self.policy_unread = False
        if server is not None:
            with contextlib.suppress(Exception):  # not kept: the rule in use is still the one read
                await self._kept_policies(call).keep(server, read)
        return value

    async def _unread(
        self, call: ToolServiceCall, backend: ProvenanceBackend, server: str | None, error: Exception
    ) -> ProvenancePolicy:
        """The rule could not be read. ASVS 5.0 V2.3 (business logic): the organisation's rule never falls back to the defaults
        in silence."""
        defaults = tighten_policy(DEFAULT_PROVENANCE_POLICY, self.options.policy, _warn_once)
        # Marking switched off on the server the person signed in to: no rule to keep to; placements go without the mark and say
        # so.
        if marking_switched_off(backend, error):
            self._policy = _Rule(defaults, time.monotonic() + _POLICY_RETRY, known=False)
            self.policy_unread = False
            return defaults
        # Any other fault, a 404 too: the last rule this server gave, read in this run or kept from an earlier one. Without one
        # the defaults apply, the signed record stays required, and placements tell the app (056).
        known = self._policy.value if self._policy is not None and self._policy.known else None
        if known is None and server is not None:
            try:
                kept = await self._kept_policies(call).read(server)
            except Exception:
                kept = None  # nothing kept can be read: as if none was kept
            if kept is not None:
                known = tighten_policy(kept, self.options.policy, _warn_once)
        self.policy_unread = known is None
        value = known if known is not None else defaults
        self._policy = _Rule(value, time.monotonic() + _POLICY_RETRY, known=known is not None)
        return value


@dataclass(frozen=True, slots=True)
class _Rule:
    """The rule in use, until when, and whether it is the server's (read now, or kept), not the contract's defaults."""

    value: ProvenancePolicy
    until: float
    known: bool


def _person_of(call: ToolServiceCall) -> str:
    principal = call.agent.profile.principal
    return f"{principal.tenant_id}\n{principal.user_id}" if principal is not None else ""


def _close(policies: KeptPolicies) -> None:
    close = getattr(policies, "close", None)
    if close is not None:
        close()


class _NoPerson:
    """The device backend for an agent of a server that names no person yet (not started, or an older server): the device's
    rule, and no record and no log, since no person's folder can take them; the policy then decides as for any missing record.
    .NET: `LocalProvenanceBackend.For` (`InvalidOperationException`)."""

    def __init__(self, device: LocalProvenanceBackend) -> None:
        self._device = device

    async def policy(self) -> ProvenancePolicy:
        return await self._device.policy()

    async def sign_record(self, request: RecordRequest) -> SignedRecord:
        raise RuntimeError(_NO_PERSON)

    async def report_placement(self, report: PlacementReport) -> None:
        raise RuntimeError(_NO_PERSON)


_NO_PERSON: Final = "The agent's server has named no person yet, so its provenance records have no folder to go to."


class _LocalContext:
    """What the module tells the local backend about the agent it serves."""

    def __init__(self, agent: object) -> None:
        self._agent = agent

    def system(self) -> SystemInfo:
        app = getattr(self._agent, "app", None)
        name = getattr(app, "name", None)
        version = getattr(app, "version", None)
        return SystemInfo(name=name or "Fadenstack SDK", version=version or SDK_VERSION)

    def timestamping(self):
        return getattr(self._agent, "machine_policy").timestamping  # noqa: B009


class _TurnReceipts:
    """The receipts of recent turns, per tool call by the answer that made the call: a call from an answer without a receipt
    (tool calls only) gets none, never an earlier answer's."""

    def __init__(self) -> None:
        self._turns: dict[str, dict[str, ReceiptNote | None]] = {}
        self._answers: dict[str, ReceiptNote | None] = {}
        self._markings: dict[str, EndpointMarking] = {}

    @staticmethod
    def _answer_of(notes: Sequence[ReceiptNote]) -> ReceiptNote | None:
        signed = next((n for n in reversed(notes) if n.status == "signed"), None)
        return signed if signed is not None else (notes[-1] if notes else None)

    def keep(self, turn_id: str, notes: Sequence[ReceiptNote], call_ids: Sequence[str]) -> None:
        turn = self._turns.get(turn_id)
        if turn is None:
            turn = {}
            self._turns[turn_id] = turn
            while len(self._turns) > _KEPT_TURNS:
                del self._turns[next(iter(self._turns))]
        answer = self._answer_of(notes)
        for call_id in call_ids:
            turn[call_id] = answer

    def for_call(self, turn_id: str, call_id: str) -> ReceiptNote | None:
        return self._turns.get(turn_id, {}).get(call_id)

    def keep_answer(self, turn_id: str, notes: Sequence[ReceiptNote]) -> None:
        """The receipt of the turn's latest model call (an answer with no receipt leaves none), for what is copied out of the
        answer."""
        self._answers.pop(turn_id, None)
        self._answers[turn_id] = self._answer_of(notes)
        while len(self._answers) > _KEPT_TURNS:
            del self._answers[next(iter(self._answers))]

    def answer_of(self, turn_id: str) -> ReceiptNote | None:
        return self._answers.get(turn_id)

    def keep_marking(self, turn_id: str, marking: EndpointMarking) -> None:
        """A person's own endpoint said what it did about its watermark for the turn's latest model call."""
        self._markings.pop(turn_id, None)
        self._markings[turn_id] = marking
        while len(self._markings) > _KEPT_TURNS:
            del self._markings[next(iter(self._markings))]

    def latest_marking(self, turn_id: str) -> EndpointMarking | None:
        return self._markings.get(turn_id)


class _ReceiptStage:
    """Keeps the receipts a model call's answer ends with, with the tool calls the answer made."""

    def __init__(self, inner: ChatStreamer, receipts: _TurnReceipts) -> None:
        self._inner = inner
        self._receipts = receipts

    async def stream(self, messages: Sequence[ChatMessage], options: ChatOptions | None = None) -> AsyncIterator[ChatUpdate]:
        notes: list[ReceiptNote] = []
        calls: list[str] = []
        turn_id = options.turn_id if options is not None else None
        try:
            async for update in self._inner.stream(messages, options):
                if isinstance(update, ReceiptUpdate):
                    notes.append(update.receipt)
                elif isinstance(update, EndpointMarkingUpdate) and turn_id:
                    self._receipts.keep_marking(turn_id, update.marking)
                elif isinstance(update, ToolCallsUpdate):
                    calls.extend(c.id for c in update.calls)
                yield update
        finally:
            if turn_id and calls:
                self._receipts.keep(turn_id, notes, calls)
            if turn_id:
                self._receipts.keep_answer(turn_id, notes)


class _CheckingStage:
    """After a tool that declares content for people ran: did the content go through `place()`? A call its declaration says
    writes no content (`edit` returned None) is not checked."""

    async def invoke(self, invocation: ToolInvocation, next: ToolInvoker) -> object:
        result = await next(invocation)
        output = invocation.tool.output
        if output is None or output_edit_kind(output, invocation.arguments) is None:
            return result
        value = invocation.arguments.get(output.argument)
        empty = (
            value is None
            or (isinstance(value, str) and js_trim(value) == "")
            or (isinstance(value, list) and len(cast("list[object]", value)) == 0)
        )
        if empty:
            return result
        provenance = invocation.context.services.get(PROVENANCE)
        if isinstance(provenance, _CallProvenance) and provenance.placements == 0:
            await provenance.unmarked(output, invocation.arguments)
        return result


class _CallProvenance:
    """One call's `Provenance`."""

    def __init__(self, state: _ModuleState, call: ToolServiceCall, of_answer: bool = False) -> None:
        """`of_answer`: a copy out of the chat, not a tool call: the receipt is the one of the turn's answer."""
        self.placements = 0
        self._state = state
        self._call = call
        self._of_answer = of_answer

    @property
    def receipt(self) -> ReceiptNote | None:
        receipts = self._state.receipts
        if self._of_answer:
            return receipts.answer_of(self._call.turn_id)
        return receipts.for_call(self._call.turn_id, self._call.call_id)

    async def policy(self) -> ProvenancePolicy:
        return await self._state.policy(self._call)

    async def place(self, request: PlaceRequest, insert: Insert[T]) -> Placement[T]:
        self.placements += 1
        call = self._call
        output = call.tool.output
        receipt = self.receipt
        connection = call.agent.endpoint_watermark
        endpoint = (
            EndpointLayer(
                connection=connection,
                server=_server_name(call.agent.endpoint_server),
                answer=self._state.receipts.latest_marking(call.turn_id),
            )
            if connection
            else None
        )
        model = call.agent.profile.model
        declared = output_edit_kind(output, dict(call.arguments)) if output is not None else None
        backend = self._state.backend(call)
        context = PlaceContext(
            tool=call.tool.name,
            call_id=call.call_id,
            argument=output.argument if output is not None else None,
            declared_edit_kind=declared,
            declares_no_content=output is not None and declared is None,
            receipt=receipt,
            endpoint=endpoint,
            model=model or None,
            policy=self.policy,
            policy_unread=lambda: self._state.policy_unread,
            backend=backend,
            own_ai=call.agent.connection == AgentConnection.STANDALONE and isinstance(backend, LocalProvenanceBackend),
            record=call.record,
            notice=call.notice,
            report_failed=self._report_failed,
        )
        return await place_content(self._state.settings, request, insert, context)

    def _report_failed(self, error: BaseException) -> None:
        self._state.last_report_error = error

    async def unmarked(self, output: ToolOutput, args: Mapping[str, object]) -> None:
        """Records declared content that did not go through `place()` and reports it without a record (`sink_kind` `unmarked`,
        no layers); in development, fails. Content exempt from marking (the policy's internal switch, an exempt edit kind, code,
        a label) is left alone."""
        policy = await self.policy()
        edit_kind = output_edit_kind(output, dict(args))
        if edit_kind is None:
            return  # the declaration says this call writes no content
        value = args.get(output.argument)
        text = value if isinstance(value, str) else _json_text(value)
        exempt_kinds = policy.exempt_edit_kinds or ()
        if (
            policy.internal_technical
            or edit_kind in exempt_kinds
            or is_code(output.media_type)
            or (isinstance(value, str) and is_label(value, output.media_type))
        ):
            return
        report = PlacementReport(
            tool=self._call.tool.name,
            sink_kind="unmarked",
            media_type=output.media_type,
            edit_kind=edit_kind,
            length_class=length_class(text, tokens_of(text, self._state.options.tokenizer), policy),
            layers=[],
        )
        reported = True
        try:
            async with asyncio.timeout(_REPORT_TIMEOUT):
                await self._state.backend(self._call).report_placement(report)
        except Exception as error:
            reported = False
            self._state.last_report_error = error
        await self._call.record(
            ProvenanceEntryTypes.UNMARKED,
            {
                "call_id": self._call.call_id,
                "tool": self._call.tool.name,
                "argument": output.argument,
                "media_type": output.media_type,
                "edit_kind": edit_kind,
                "length_class": report.length_class,
                "reported": reported,
            },
        )
        if self._state.settings.development:
            raise ProvenanceUnmarkedError(
                f"'{self._call.tool.name}' declares content for people in '{output.argument}' and did not "
                "place it through place(), so it is not marked. Place it with provenance_of(context).place(...) in the tool."
            )


def _json_text(value: object) -> str:
    """JavaScript's `JSON.stringify(value) ?? ""`."""
    import json  # noqa: PLC0415

    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return ""


_CLIPBOARD: Final = "clipboard"
"""The sink a copy out of the chat goes to (`clipboard`, carrying the HTML attribute only)."""
_FILE: Final = "file"
"""A saved export (`file`, front matter)."""


@dataclass
class _Landed:
    content: str | None = field(default=None)


class _CopyMarker:
    """Marks what the person copies out of a chat (`agent.mark_copy`), through the same pipeline a tool places content with
    (`place_content`): one placement per copy, outside a tool call, with the tool named `copy` in the report and in the
    transcript's `provenance.placed` entry (never the content). The sink is `clipboard`, which keeps `html-attribute` only: the
    HTML gets its mark, the plain text stays as it is. Without HTML the copy is Markdown text with no carrier: the record is
    signed and reported, and the text is the person's. Code and what the policy exempts are recorded as exempt and copied as they
    are.
    A copy whose signed record cannot be made comes back `refused`, whatever the policy says (0.3.4), except where the server
    adds no marks (`marking_off`) or on the person's own AI (`unsigned`); with the policy `refuse`, so does one that cannot get
    another layer it needs. A saved export (`file`) goes to the sink `file`, which carries `front-matter`; a file of another type
    than Markdown (a table as CSV, `AnswerCopy.media_type`) carries no mark in it and goes as it is, with its signed record.
    ASVS 5.0 V16 (security logging): the report and the transcript hold names, ids and outcomes, never what was copied. .NET:
    `AnswerCopyMarker`."""

    def __init__(self, state: _ModuleState, host: AnswerCopyHost) -> None:
        self._state = state
        self._host = host

    async def mark(self, copy: AnswerCopy) -> MarkedCopy:
        provenance = _CallProvenance(self._state, self._host.call(copy), True)
        html = not copy.file and copy.html is not None and copy.html != ""
        # A file of another type than Markdown (a table as CSV) cannot carry the mark: it goes as it is, with its signed record.
        plain_file = copy.file and copy.media_type is not None and copy.media_type != "text/markdown"
        landed = _Landed()

        def read_back() -> str | None:
            return landed.content

        if plain_file:
            sink = SinkInfo(kind=_FILE, carries=[], container=False, read_back=read_back)
        elif copy.file:
            sink = SinkInfo(kind=_FILE, carries=[Carriers.FRONT_MATTER], container=True, read_back=read_back)
        else:
            sink = SinkInfo(kind=_CLIPBOARD, carries=[Carriers.HTML_ATTRIBUTE], container=html, read_back=read_back)
        if plain_file and copy.media_type is not None:
            media_type = copy.media_type
        else:
            media_type = "text/x-code" if copy.code else ("text/html" if html else "text/markdown")
        original = (copy.html or "") if html else copy.text

        def insert(marked: MarkableContent) -> str:
            landed.content = marked.content if isinstance(marked.content, str) else ""
            return landed.content

        try:
            placement = await provenance.place(
                PlaceRequest(content=original, media_type=media_type, sink=sink, edit_kind=EditKind.GENERATED),
                insert,
            )
        except ProvenanceRefusedError:
            return MarkedCopy(text=copy.text, marked=False, refused=True)
        marks = not placement.exempt and placement.signed and placement.result != original
        exempt_because = placement.exempt_because.value if placement.exempt and placement.exempt_because is not None else None
        record_id = placement.record_id or None
        marking_off = placement.marking_off
        unsigned = placement.unsigned and not marking_off
        if plain_file:
            return MarkedCopy(
                text=copy.text,
                marked=False,
                record_id=record_id,
                exempt_because=exempt_because,
                marking_off=marking_off,
                unsigned=unsigned,
            )
        if copy.file:
            return MarkedCopy(
                text=placement.result if marks else copy.text,
                marked=marks,
                record_id=record_id,
                exempt_because=exempt_because,
                marking_off=marking_off,
                unsigned=unsigned,
            )
        return MarkedCopy(
            text=copy.text,
            html=(placement.result if marks else copy.html) if html else None,
            marked=marks and html,
            record_id=record_id,
            exempt_because=exempt_because,
            marking_off=marking_off,
            unsigned=unsigned,
        )


def _server_name(server: EndpointServer | None) -> str:
    """The kind of server behind a standalone agent's endpoint, lower case, for the layer's method (`endpoint-ollama`)."""
    return "unknown" if not server or server == EndpointServer.UNKNOWN else str(server).lower()
