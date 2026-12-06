"""Fakes for testing against the Fadenstack SDK: a Fadenstack server in a box, its grants, and an OpenAI-compatible endpoint.
TypeScript: `@fadenstack/testing` (the fakes of `fakeGateway.ts`, `fakeGrants.ts` and `openAiFake.ts`, and the hand-built tool
calls of `tools.ts`; `provenance.ts` follows with the provenance module).
"""

from fadenstack.testing.fake_gateway import (
    CapturedRequest,
    FakeAgent,
    FakeGateway,
    FakeModel,
    FakeModelRequest,
    FakePairing,
    FakePairingOptions,
    FakeProvenanceOptions,
    FakeReply,
    FakeSignedRecord,
    FakeToolRule,
    FakeUser,
    last_tool_results,
    last_user_text,
)
from fadenstack.testing.fake_grants import (
    DEFAULT_APPROVALS,
    FakeGrantReply,
    FakeGrantRequest,
    FakeGrants,
    FakeGrantsOptions,
)
from fadenstack.testing.open_ai_fake import FakeOpenAiAnswer, OpenAiFake, OpenAiFakeRequest
from fadenstack.testing.tools import ToolServiceEntry, tool_context, tool_services

__all__ = [
    "DEFAULT_APPROVALS",
    "CapturedRequest",
    "FakeAgent",
    "FakeGateway",
    "FakeGrantReply",
    "FakeGrantRequest",
    "FakeGrants",
    "FakeGrantsOptions",
    "FakeModel",
    "FakeModelRequest",
    "FakeOpenAiAnswer",
    "FakePairing",
    "FakePairingOptions",
    "FakeProvenanceOptions",
    "FakeReply",
    "FakeSignedRecord",
    "FakeToolRule",
    "FakeUser",
    "OpenAiFake",
    "OpenAiFakeRequest",
    "ToolServiceEntry",
    "last_tool_results",
    "last_user_text",
    "tool_context",
    "tool_services",
]
