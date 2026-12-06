"""The chat messages, options and updates. TypeScript: `chat/types.ts`, which has no test file of its own (the chat tests use
them through the client); these cases are written for the port."""

import pytest
from pydantic import TypeAdapter, ValidationError

from fadenstack.client.chat.types import (
    AssistantMessage,
    ChatMessage,
    FadenstackEvent,
    ImageUrl,
    ImageUrlPart,
    JsonSchema,
    TextPart,
    ToolMessage,
    UserMessage,
    WireToolCall,
    WireToolFunction,
    event_kind,
)

MESSAGES: TypeAdapter[ChatMessage] = TypeAdapter(ChatMessage)


def test_a_message_is_read_by_its_role_and_written_without_what_was_not_set() -> None:
    user = MESSAGES.validate_python(
        {"role": "user", "content": [{"type": "text", "text": "hi"}, {"type": "image_url", "image_url": {"url": "data:x"}}]}
    )
    assert isinstance(user, UserMessage)
    assert user.content == [TextPart(type="text", text="hi"), ImageUrlPart(type="image_url", image_url=ImageUrl(url="data:x"))]
    assert user.model_dump(mode="json", exclude_unset=True) == {
        "role": "user",
        "content": [{"type": "text", "text": "hi"}, {"type": "image_url", "image_url": {"url": "data:x"}}],
    }
    assert isinstance(MESSAGES.validate_python({"role": "tool", "content": "r", "tool_call_id": "c"}), ToolMessage)
    with pytest.raises(ValidationError):
        MESSAGES.validate_python({"role": "robot", "content": "x"})


def test_an_assistant_message_may_have_no_text_and_keeps_its_tool_calls() -> None:
    call = WireToolCall(id="c", type="function", function=WireToolFunction(name="n", arguments="{}"))
    message = AssistantMessage(role="assistant", content=None, tool_calls=[call])
    assert message.model_dump(mode="json", exclude_unset=True) == {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": "c", "type": "function", "function": {"name": "n", "arguments": "{}"}}],
    }


def test_a_json_schema_keeps_other_keywords_and_the_wires_names() -> None:
    schema = JsonSchema.model_validate(
        {
            "type": ["string", "null"],
            "oneOf": [{"const": 1}],
            "additionalProperties": {"type": "number"},
            "default": None,
            "minimum": 1,
        }
    )
    assert schema.additional_properties == JsonSchema(type="number")
    assert schema.to_wire() == {
        "type": ["string", "null"],
        "oneOf": [{"const": 1}],
        "additionalProperties": {"type": "number"},
        "default": None,
        "minimum": 1,
    }
    assert JsonSchema.model_validate({"additional_properties": False}).to_wire() == {"additionalProperties": False}


def test_a_custom_event_is_named_by_its_name() -> None:
    assert event_kind(FadenstackEvent("CUSTOM", {}, name="faden.provenance")) == "faden.provenance"
    assert event_kind(FadenstackEvent("CUSTOM", {})) == "CUSTOM"
    assert event_kind(FadenstackEvent("TOOL_CALL_START", {}, name="x")) == "TOOL_CALL_START"
